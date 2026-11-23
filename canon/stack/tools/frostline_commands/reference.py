"""Render registry documentation and code-mode declarations."""

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

START = "<!-- cli -->"
END = "<!-- /cli -->"


class Reference(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def summary(self) -> str | None: ...
    @property
    def examples(self) -> tuple[str, ...]: ...


def skill_section(commands: Sequence[Reference]) -> str:
    examples = []
    for command in commands:
        example = (
            command.examples[0] if command.examples else f"frostline {command.name}"
        )
        examples.append(f"`{example.split('   ', 1)[0]}`")
    return "\n".join((START, "Examples: " + ", ".join(examples) + ".", END))


def update_skill(text: str, section: str) -> str:
    if START not in text and END not in text:
        return f"{text.rstrip()}\n\n{section}\n"
    before, start, remainder = text.partition(START)
    _, end, after = remainder.partition(END)
    if not (start and end) or START in after or END in after:
        raise ValueError("skill command reference has invalid markers")
    return before + section + after


def write_skill(path: Path, commands: Sequence[Reference], *, check: bool) -> bool:
    previous = path.read_text(encoding="utf-8")
    generated = update_skill(previous, skill_section(commands))
    if generated == previous:
        return True
    if check:
        return False
    path.write_text(generated, encoding="utf-8")
    return True
