# SPDX-FileCopyrightText: foundata GmbH <https://foundata.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Inline prompts for SSH terminals, with a numbered, line-oriented fallback."""

import getpass
import os
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib.metadata import version
from typing import TextIO

from prompt_toolkit import Application, PromptSession
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.history import DummyHistory
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.layout import FormattedTextControl, Layout, Window
from prompt_toolkit.output import create_output


@dataclass(frozen=True)
class Row:
    key: str
    label: str
    group: str = ""
    detail: str = ""
    locked: bool = False


def keyboard() -> bool:
    return (
        sys.stdin.isatty()
        and sys.stderr.isatty()
        and os.environ.get("TERM", "") not in ("", "dumb")
    )


def style(text: str, code: str, *, stream: TextIO) -> str:
    if (
        stream.isatty()
        and os.environ.get("TERM") != "dumb"
        and "NO_COLOR" not in os.environ
    ):
        return f"\x1b[{code}m{text}\x1b[0m"
    return text


# The first question starts at the top when there is no preceding output.
_blank_lines = 2


def tell(text: str) -> None:
    global _blank_lines
    print(text, file=sys.stderr, flush=True)
    if text:
        _blank_lines = len(text) - len(text.rstrip("\n"))
    else:
        _blank_lines += 1


def heading(text: str) -> None:
    tell(style(text, "1", stream=sys.stderr))


def _question(label: str, *, followup: bool = False) -> None:
    """Separate new questions by two blank lines and short follow-ups by one."""
    gap = 1 if followup else 2
    for _ in range(gap - _blank_lines):
        tell("")
    heading("? " + label)


def phase(text: str) -> None:
    verb, space, rest = text.partition(" ")
    tell("» " + style(verb, "1;32", stream=sys.stderr) + space + rest)


def problem(text: str) -> None:
    tell(style("! ", "1;33", stream=sys.stderr) + text)


def welcome(*, preview: bool) -> None:
    name = "pve-install-hetzner"
    author = "foundata"
    if (
        keyboard()
        and "NO_COLOR" not in os.environ
        and os.environ.get("TERM") != "linux"
    ):

        def link(label: str, url: str) -> str:
            return f"\x1b]8;;{url}\x1b\\{label}\x1b]8;;\x1b\\"

        name = link(
            name, "https://foundata.com/en/projects/proxmox-pve-installer-hetzner/"
        )
        author = link(author, "https://foundata.com")
    heading(
        f"Welcome to {name} v{version('pve-install-hetzner')} (developed by {author})"
    )
    tell(
        "Preview the installation settings. Missing tools may be installed in rescue. "
        "The server's disks are only inspected."
        if preview
        else "Review the installation plan before you authorize erasing any disks."
    )


def ask(
    label: str, *, default: str = "", hidden: bool = False, followup: bool = False
) -> str:
    """Keep the question on stderr and treat pasted text as one answer."""
    use_editor = keyboard()
    hint = ""
    if not use_editor:
        if hidden:
            hint = " (input is hidden)"
        elif default:
            hint = f" [{default}]"
    _question(label + hint, followup=followup)
    if use_editor:
        prompt: PromptSession[str] = PromptSession(
            output=create_output(stdout=sys.stderr),
            is_password=hidden,
            history=DummyHistory() if hidden else None,
        )
        return prompt.prompt(default=default, reserve_space_for_menu=0)
    if hidden:
        return getpass.getpass("", stream=sys.stderr)
    return input("") or default


def _keyboard_menu(
    rows: Sequence[Row],
    initial: Sequence[str],
    *,
    multiple: bool,
    validate: Callable[[int], None] | None,
) -> list[str] | None:
    """Return keys in selection order. Erase only the active widget on exit."""
    enabled = [i for i, row in enumerate(rows) if not row.locked]
    current = next((i for i in enabled if rows[i].key in initial), enabled[0])
    selected = list(initial)
    message = ""
    bindings = KeyBindings()

    @bindings.add("up")
    @bindings.add("down")
    def move(event: KeyPressEvent) -> None:
        nonlocal current
        step = 1 if event.key_sequence[0].key == "down" else -1
        current = enabled[(enabled.index(current) + step) % len(enabled)]

    @bindings.add(" ")
    def toggle(event: KeyPressEvent) -> None:
        nonlocal message
        if multiple:
            key = rows[current].key
            if key in selected:
                selected.remove(key)
            else:
                selected.append(key)
            message = ""

    @bindings.add("enter")
    def accept(event: KeyPressEvent) -> None:
        nonlocal message
        if validate is not None:
            try:
                validate(len(selected))
            except ValueError as exc:
                message = str(exc)
                return
        event.app.exit(result=selected if multiple else [rows[current].key])

    @bindings.add("escape")
    def back(event: KeyPressEvent) -> None:
        if multiple:
            event.app.exit(result=None)

    @bindings.add("c-c")
    @bindings.add("c-d")
    def stop(event: KeyPressEvent) -> None:
        event.app.exit(exception=KeyboardInterrupt())

    def display() -> StyleAndTextTuples:
        fragments: StyleAndTextTuples = []
        group = ""
        for i, row in enumerate(rows):
            if row.group and row.group != group:
                fragments.append(("", row.group + "\n"))
            group = row.group
            prefix = "> " if i == current else "  "
            if i == current:
                fragments.append(("[SetCursorPosition]", ""))
            if multiple:
                order = str(selected.index(row.key) + 1) if row.key in selected else " "
                prefix += f"[{order}] "
            style = "bold" if i == current and "NO_COLOR" not in os.environ else ""
            fragments.append((style, prefix + row.label + "\n"))
            if i == current and row.detail:
                fragments.append(("", "    " + row.detail + "\n"))
            if i == current and message:
                fragments.append(("", "! " + message + "\n"))
        return fragments

    app: Application[list[str] | None] = Application(
        layout=Layout(
            Window(
                FormattedTextControl(display, focusable=True),
                wrap_lines=True,
                always_hide_cursor=True,
            )
        ),
        key_bindings=bindings,
        output=create_output(stdout=sys.stderr),
        erase_when_done=True,
    )
    return app.run()


def choose(
    label: str, rows: Sequence[Row], default: str, *, followup: bool = False
) -> str:
    """Select one available action or value."""
    _question(label, followup=followup)
    if keyboard():
        tell("↑/↓ move · Enter select")
        result = _keyboard_menu(rows, [default], multiple=False, validate=None)
        assert result
        key = result[0]
    else:
        group = ""
        number_width = len(str(len(rows)))
        for i, row in enumerate(rows, 1):
            if row.group and row.group != group:
                tell(row.group)
            group = row.group
            tell(f"  {i:{number_width}}. {row.label}")
        default_number = next(
            str(i) for i, row in enumerate(rows, 1) if row.key == default
        )
        followup = True
        while True:
            answer = (
                ask("Enter a number", default=default_number, followup=followup)
                .strip()
                .removeprefix("--")
            )
            key = next(
                (
                    row.key
                    for i, row in enumerate(rows, 1)
                    if not row.locked and answer in (str(i), row.key.replace("_", "-"))
                ),
                "",
            )
            if key:
                break
            problem("Choose an available item from the list.")
            followup = False
    tell(next(row.label for row in rows if row.key == key))
    return key


def disks(
    label: str,
    rows: Sequence[Row],
    initial: Sequence[str],
    validate: Callable[[int], None],
) -> list[str] | None:
    _question(label)
    if keyboard():
        tell("↑/↓ move · Space select or remove · Enter review · Esc back")
        return _keyboard_menu(rows, initial, multiple=True, validate=validate)
    for i, row in enumerate(rows, 1):
        tell(f"  {i}. {row.label}\n     {row.detail}")
    default = " ".join(
        str(i) for key in initial for i, row in enumerate(rows, 1) if row.key == key
    )
    followup = True
    while True:
        answer = ask(
            "Enter disk numbers in order (e.g. 2 1 or 2,1), or back",
            default=default,
            followup=followup,
        ).strip()
        followup = False
        if answer.lower() == "back":
            return None
        if re.fullmatch(r"[0-9]+(?:(?:\s*,\s*|\s+)[0-9]+)*", answer):
            numbers = [int(part) for part in re.split(r"[\s,]+", answer)]
            if len(set(numbers)) == len(numbers) and all(
                1 <= n <= len(rows) for n in numbers
            ):
                try:
                    validate(len(numbers))
                except ValueError as exc:
                    problem(str(exc))
                    continue
                return [rows[n - 1].key for n in numbers]
        problem("Choose distinct disk numbers from the list.")
