#!/usr/bin/env python3
"""The kit build's one inputs file (format frostline-kit-inputs-1): what kit/build.sh, make_kit412.py and seal.py read
besides the tree they run from.

  kit_inputs.py check FILE              refuse FILE if it breaks a rule below (exit 2), else print nothing
  kit_inputs.py get FILE KEY            print one value of a checked FILE
  kit_inputs.py write FILE KEY=VALUE..  write a checked FILE (format is filled in)

  {
    "format":   "frostline-kit-inputs-1",
    "runtime":  "/abs/RuntimeRoot",          the RuntimeRoot of the runtime `frostline setup` sealed (the folder above holds
                                             its receipt.json), the one the derived trees were made from (yours)
    "sdk":      "/abs/iPhoneSimulator.sdk",  optional: your simulator SDK, needed with "xct": "build"
    "xct":      "build" | "omit",            a kit with or without the XCTest helper
    "derived":  "/abs/derived",              derive_inputs.py derive's output folder, never edited by hand
    "core":     "/abs/core",                 the core folder: core.json, fastloop-build-receipt.json, and for a tree build
                                             core-public.json (core_public.py build's record of the Darling source)
    "cache":    "/abs/cache",                pinned upstream archives, rnskia/ (fetch_rnskia.py) and canvaskit/ (fetch_canvaskit.py), checked on every use
    "work":     "/abs/work",                 the build's own folders (kit-native-home)
    "record":   "/abs/record",               optional: the recorded prebuilt store (the folder build.sh --record-prebuilt
                                             --record DIR wrote); every kit but a --bootstrap one needs it
    "download": "/abs/download-setup",       optional: layouts/ and manifests/ of a kit with the download route; without it
                                             the build makes the import-only kit
    "infra":    "/abs/lab",                  optional: a lab's root folder, for the lab recipe and its launch infrastructure
                                             (seal.py); without it the infrastructure is the tree's
    "harness":  "/abs/harness-runtime",      with "infra" only, and then required: the lab's harness folder (its arm-hello/
                                             and arm-bootstrap/), the one the lab's launch inputs pin; without "infra" the
                                             kit ships the tree's runtime/arm-hello and runtime/arm-bootstrap
    "additions_xct": "/abs/additions-xct",   optional, with "xct": "build": the XCTest additions tree frostline setup
                                             --derive --xctest-platform made from your Xcode; seal.py pins it for
                                             `frostline test` on the lab route (a kit derives its own on each machine)
    "darling_tools": "/abs/canon/darling"    optional: the folder of tpidrro_rows.py, when the tree's darling/ is the Darling
                                             source and not the repository's canon/darling
  }

Every path is absolute and must exist. An unknown key, a missing required key and a missing path are refused, and the
refusal names the key. No folder outside the tree has a default.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

FORMAT = "frostline-kit-inputs-1"
REQUIRED = ("format", "runtime", "xct", "derived", "core", "cache", "work")
OPTIONAL = ("sdk", "record", "download", "infra", "harness", "additions_xct", "darling_tools")
PATHS = (
    "runtime",
    "sdk",
    "derived",
    "core",
    "cache",
    "work",
    "record",
    "download",
    "infra",
    "harness",
    "additions_xct",
    "darling_tools",
)
XCT = ("build", "omit")


class InputsError(Exception):
    """A refusal of an inputs file: the message names the key."""


def check(data: object, where: str = "the inputs file") -> dict[str, str]:
    """DATA as a checked inputs record, or InputsError naming the first key that breaks a rule."""
    if not isinstance(data, dict):
        raise InputsError(f"{where} is not a JSON object")
    unknown = sorted(set(data) - set(REQUIRED) - set(OPTIONAL))
    if unknown:
        raise InputsError(
            f"{where}: unknown key {unknown[0]!r} (keys: {', '.join(REQUIRED + OPTIONAL)})"
        )
    for key in REQUIRED:
        if key not in data:
            raise InputsError(f"{where}: missing key {key!r}")
    if data["format"] != FORMAT:
        raise InputsError(
            f"{where}: key 'format' is {data['format']!r}, this build reads {FORMAT!r}"
        )
    if data["xct"] not in XCT:
        raise InputsError(
            f"{where}: key 'xct' is {data['xct']!r}, it must be 'build' or 'omit'"
        )
    if data["xct"] == "build" and "sdk" not in data:
        raise InputsError(
            f"{where}: missing key 'sdk' (the XCTest helper needs your simulator SDK; or set 'xct' to 'omit')"
        )
    if "additions_xct" in data and data["xct"] != "build":
        raise InputsError(
            f"{where}: key 'additions_xct' needs 'xct': 'build' (the XCTest additions run with the XCTest helper)"
        )
    if "infra" in data and "harness" not in data:
        raise InputsError(
            f"{where}: missing key 'harness' (a lab build ships the lab's harness, the one its launch inputs pin)"
        )
    if "harness" in data and "infra" not in data:
        raise InputsError(
            f"{where}: key 'harness' needs key 'infra' (a tree build ships the tree's own harness)"
        )
    for key in PATHS:
        if key not in data:
            continue
        value = data[key]
        if not isinstance(value, str) or not os.path.isabs(value):
            raise InputsError(
                f"{where}: key {key!r} is not an absolute path: {value!r}"
            )
        if not Path(value).is_dir():
            raise InputsError(f"{where}: key {key!r} names no folder: {value}")
    return {str(k): str(v) for k, v in data.items()}


def load(path: str | Path) -> dict[str, str]:
    """The checked inputs file at PATH."""
    p = Path(path)
    try:
        data = json.loads(p.read_text())
    except OSError as e:
        raise InputsError(f"cannot read the inputs file {p}: {e.strerror}") from None
    except ValueError as e:
        raise InputsError(f"the inputs file {p} is not JSON: {e}") from None
    return check(data, str(p))


def write(path: str | Path, pairs: list[str]) -> dict[str, str]:
    """Write the inputs file at PATH from KEY=VALUE pairs, checked first."""
    data: dict[str, str] = {"format": FORMAT}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep:
            raise InputsError(f"{pair!r} is not KEY=VALUE")
        if key in data:
            raise InputsError(f"key {key!r} is given twice")
        data[key] = value
    checked = check(data, str(path))
    Path(path).write_text(json.dumps(checked, indent=1, sort_keys=True) + "\n")
    return checked


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        if len(args) == 2 and args[0] == "check":
            load(args[1])
            return 0
        if len(args) == 3 and args[0] == "get":
            inputs = load(args[1])
            if args[2] not in inputs:
                raise InputsError(f"{args[1]}: no key {args[2]!r}")
            print(inputs[args[2]])
            return 0
        if len(args) >= 2 and args[0] == "write":
            write(args[1], args[2:])
            return 0
    except InputsError as e:
        print(f"kit inputs refused: {e}", file=sys.stderr)
        return 2
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
