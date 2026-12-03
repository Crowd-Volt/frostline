"""Regenerate the command reference in the shipped Frostline skill from verbs.json (the one catalog)."""

import argparse
import json
from pathlib import Path

from frostline_commands.reference import write_skill

EXAMPLES = ("status", "tap", "up")


class Example:
    """What the skill's example line reads of an operation: its first example, else the bare command."""

    def __init__(self, name: str, operation: dict) -> None:
        self.name = name
        self.summary = None
        self.examples = tuple(operation.get("examples", ()))[:1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    tools = Path(__file__).resolve().parent
    operations = json.loads((tools / "verbs.json").read_text(encoding="utf-8"))[
        "operations"
    ]
    skill = tools.parents[1] / "docs/agent/SKILL.md"
    if write_skill(
        skill, [Example(name, operations[name]) for name in EXAMPLES], check=args.check
    ):
        return 0
    print(
        "Frostline skill reference is stale. Run canon/stack/tools/generate_cli_reference.py."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
