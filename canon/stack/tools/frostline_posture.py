"""CLI parsing of `device appearance`. (A foldable's posture: `up --posture` at launch, `device posture` live, served by the Go core.)"""

import argparse
from collections.abc import Callable
from typing import Any


def add_appearance_parser(
    group: argparse._SubParsersAction,
    ex: Callable[..., dict[str, Any]],
    dur_syntax: Callable[[str], float | int | str],
) -> None:
    ap_ = group.add_parser(
        "appearance",
        help="switch the running device to light or dark, like simctl ui appearance; it survives relaunch",
        **ex(
            "frostline device appearance dark",
            "frostline device appearance light --wait 5",
        ),
    )
    ap_.add_argument("style", help="light or dark")
    ap_.add_argument(
        "--wait",
        type=dur_syntax,
        default=3.0,
        help="app seconds to wait for the app to apply it and the screen to settle (default 3)",
    )
