# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise rescue preparation with Bash and a disposable APT stand-in."""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from importlib import resources
from pathlib import Path

import pytest

from pve_install_hetzner import cli


def wait_for(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 8
    while not condition():
        if time.monotonic() >= deadline:
            pytest.fail("preparation test subprocess did not reach the expected phase")
        time.sleep(0.01)


@pytest.mark.parametrize(
    "stop", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT, "timeout", "complete"]
)
def test_prepare_owns_its_active_package_worker(
    tmp_path: Path, stop: signal.Signals | str
) -> None:
    # Keep the packaged Bash signal setup and actual update/install commands.
    # Skip host detection. A Debian-only dependency must use the existing sources.
    source = (
        resources.files("pve_install_hetzner").joinpath("prepare-rescue.sh").read_text()
    )
    preamble, _ = source.split("source /etc/os-release\n", 1)
    _, packages = source.split("export DEBIAN_FRONTEND=noninteractive\n", 1)
    (tmp_path / "prepare-rescue.sh").write_text(preamble + packages)
    fake_apt = tmp_path / "apt-get"
    fake_apt.write_text("""#!/bin/bash
set -eu
if [[ " $* " == *" install "* ]]; then
    [[ ${!#} == openssh-client ]]
    : > next-phase
    exit 0
fi
[[ " $* " == *" update "* ]]
trap ': > worker-signalled; exit 3' INT TERM HUP
echo "$PPID $$" > worker
for ((i=0; i<1000; i++)); do
    if [[ -e release ]]; then
        : > finished
        exit 0
    fi
    /bin/sleep .02
done
exit 2
""")
    fake_apt.chmod(0o700)
    # Running the CLI in a separate foreground group also exercises terminal Ctrl-C.
    run = """from pathlib import Path
import sys
from unittest.mock import patch
from pve_install_hetzner import cli
with patch.object(cli.resources, 'files', return_value=Path.cwd()), \\
     patch.object(cli, 'main', lambda: cli.prepare_rescue('openssh-client', timeout=float(sys.argv[1]))):
    cli.entry_point()
"""
    log = tmp_path / "cli.log"
    worker = tmp_path / "worker"
    with (
        log.open("w") as stream,
        subprocess.Popen(
            [sys.executable, "-c", run, "1" if stop == "timeout" else "30"],
            cwd=tmp_path,
            env={
                **os.environ,
                "PATH": str(tmp_path),
                "PYTHONPATH": str(Path(cli.__file__).resolve().parents[1]),
            },
            start_new_session=True,
            stdout=stream,
            stderr=stream,
        ) as driver,
    ):
        try:
            wait_for(lambda: worker.exists() and bool(worker.read_text().strip()))
            shell_pid, worker_pid = map(int, worker.read_text().split())
            assert os.getsid(worker_pid) == shell_pid != driver.pid
            if stop != "complete":
                if isinstance(stop, signal.Signals):
                    os.killpg(driver.pid, stop)
                wait_for(lambda: "Waiting for the current command" in log.read_text())
                os.kill(
                    driver.pid, signal.SIGINT
                )  # a second interruption during cleanup
                assert driver.poll() is None
                assert not (tmp_path / "next-phase").exists()
        finally:
            (tmp_path / "release").touch()
            driver.wait(timeout=8)
    assert (tmp_path / "finished").exists()
    assert not (tmp_path / "worker-signalled").exists()
    assert not Path(f"/proc/{shell_pid}").exists()
    assert not Path(f"/proc/{worker_pid}").exists()
    assert (tmp_path / "next-phase").exists() == (stop == "complete")
    if stop == "complete":
        assert driver.returncode == 0
    else:
        assert driver.returncode != 0
        reason = (
            stop.name if isinstance(stop, signal.Signals) else "1-second time limit"
        )
        assert f"rescue preparation stopped ({reason})" in log.read_text()
