# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Verify release selection and trust boundaries without fetching an ISO."""

import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

from pve_install_hetzner import media


def test_supported_builds_are_ordered_numerically() -> None:
    versions = ["9.10-1", "9.3-12", "9.3-2"]
    assert sorted(versions, key=media.build_number, reverse=True) == versions
    assert (
        media.resolve(None, None)
        == media.resolve("latest", None)
        == media.CATALOG[media.LATEST]
    )


@pytest.mark.parametrize(
    "version",
    [
        "9.0-1",
        "9.1-0",
        "9.1-2",
        "10.0-1",
        "9.4",
        "9.4-beta1",
        "9.4-1-arm64",
        "../9.4-1",
        "9.04-1",
    ],
)
def test_reject_unsupported_build_before_lookup(version: str) -> None:
    with (
        patch.object(media, "fetch_metadata", side_effect=AssertionError),
        pytest.raises(ValueError),
    ):
        media.resolve(version, None)


@pytest.mark.skipif(
    shutil.which("sqv") is None, reason="requires Debian sqv or sequoia-sqv"
)
@pytest.mark.parametrize(
    "case",
    [
        "published",
        "manifest changed",
        "bad signature",
        "wrong key",
        "not listed",
        "wrong ISO",
    ],
)
def test_new_build_uses_signed_upstream_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    fixtures = Path(__file__).parent / "fixtures/iso-manifest"
    key = fixtures / "test-key.asc"
    monkeypatch.setattr(media, "TRIXIE_KEY_SHA256", media.file_digest(key))
    monkeypatch.setenv(media.ISO_BASE_URL_ENV, "https://mirror.example.org")
    sources = {
        media.KEY_URL: key,
        f"{media.UPSTREAM}/SHA256SUMS": fixtures / "SHA256SUMS",
        f"{media.UPSTREAM}/SHA256SUMS.asc": fixtures / "SHA256SUMS.asc",
    }

    def fetch(url: str, path: Path) -> None:
        contents = sources[url].read_bytes()
        if case == "manifest changed" and path.name == "SHA256SUMS":
            contents = contents.replace(b"9.10-2", b"9.10-3")
        if case == "bad signature" and path.suffix == ".asc":
            contents = b"invalid signature"
        if case == "wrong key" and url == media.KEY_URL:
            contents += b"changed key"
        path.write_bytes(contents)

    monkeypatch.setattr(media, "fetch_metadata", fetch)
    local = tmp_path / "renamed.iso"
    local.write_bytes(b"tampered" if case == "wrong ISO" else b"newer ISO")
    if case == "published":
        release = media.resolve("9.10-2", None)
        assert media.resolve("9.10-2", local) == release
        assert release.filename == "proxmox-ve_9.10-2.iso"
        assert release.sha256 == media.file_digest(local)
    else:
        errors = {
            "manifest changed": "manifest signature",
            "bad signature": "manifest signature",
            "wrong key": "signing key",
            "not listed": "found 0",
            "wrong ISO": "unexpected SHA-256",
        }
        with pytest.raises(ValueError, match=errors[case]):
            media.resolve("9.10-3" if case == "not listed" else "9.10-2", local)
