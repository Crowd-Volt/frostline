"""Record the live argparse help and usage errors without invoking a command handler."""

import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[3] / "stack/tools"


def arguments(parser: argparse.ArgumentParser) -> list[list[str]]:
    cases = [["--definitely-unknown"], []]
    for action in parser._actions:
        if not action.option_strings:
            if (
                isinstance(action, argparse._SubParsersAction)
                or action.choices
                or action.type
            ):
                cases.append(["not-a-value"])
            continue
        for flag in action.option_strings:
            if action.nargs != 0:
                cases.append([flag])
                if action.choices or action.type:
                    cases.append([flag, "not-a-value"])
            else:
                cases.append([flag + "=not-a-value"])
    for group in parser._mutually_exclusive_groups:
        for first, second in zip(
            group._group_actions, group._group_actions[1:], strict=False
        ):
            if first.option_strings and second.option_strings:
                pair = []
                for action in (first, second):
                    pair.append(action.option_strings[0])
                    if action.nargs != 0:
                        pair.append(
                            str(next(iter(action.choices))) if action.choices else "1"
                        )
                cases.append(pair)
    return cases


def records() -> None:
    import frostline_core as core

    for columns in (40, 80, 100, 120, 200):
        os.environ["COLUMNS"] = str(columns)
        for advanced in (False, True):
            core.ADVANCED = advanced
            p = core.parser()
            sub = next(
                a for a in p._actions if isinstance(a, argparse._SubParsersAction)
            )
            for name, command in [("", p), *sub.choices.items()]:
                print(
                    json.dumps(
                        {
                            "columns": columns,
                            "advanced": advanced,
                            "name": name,
                            "help": command.format_help(),
                        }
                    )
                )
                if advanced or not name:
                    continue
                for tail in arguments(command):
                    argv = [name, *tail]
                    for human in (False, True):
                        core.ARGV = argv
                        core.HUMAN = human
                        core.UIO.color = human
                        core.UIO.uni = human
                        out, err = io.StringIO(), io.StringIO()
                        with (
                            contextlib.redirect_stdout(out),
                            contextlib.redirect_stderr(err),
                        ):
                            try:
                                p.parse_args(argv)
                            except SystemExit as exit_code:
                                code = exit_code.code
                            else:
                                continue
                        if code == 2:
                            print(
                                json.dumps(
                                    {
                                        "columns": columns,
                                        "args": argv,
                                        "human": human,
                                        "error": err.getvalue()
                                        if human
                                        else out.getvalue(),
                                    }
                                )
                            )


def main() -> None:
    sys.path.insert(0, str(TOOLS))
    with tempfile.TemporaryDirectory() as state:
        os.environ.update(FROSTLINE_HOME=str(TOOLS.parent), FROSTLINE_STATE=state)

        records()


if __name__ == "__main__":
    main()
