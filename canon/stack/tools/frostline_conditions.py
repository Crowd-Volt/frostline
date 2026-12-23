"""frostline_conditions.py: `keep FOLDER` and `release FOLDER`, the two ends of a device's conditions unit (`frostline device
conditions`; canon/docs/CONDITIONS.md).

The launcher's `enter` starts the kit's Python tools in the account's device namespace and nothing else, so this file is the door:
it becomes the kit's own `frostline-core conditions keep|release FOLDER`, which does the work (go/adapters/conditions).
"""

import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any


def device_conditions(
    state: str | os.PathLike[str], device: str | None, unit: object
) -> dict[str, Any] | None:
    """what the device runs under now (go/adapters/conditions: Folder, Want and Now), for a recording's summary; None: as normal. unit is
    its session's: a record left by an earlier device of the same name says nothing about this one."""
    key = hashlib.sha256(b"device\0" + (device or "").encode()).hexdigest()[:12]
    try:
        folder = Path(state) / "conditions" / key
        now = json.loads((folder / "now.json").read_text())
        preset = now["preset"]
        if json.loads((folder / "want.json").read_text())["unit"] != f"{unit}.service":
            return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(preset, dict):
        return None
    shown = {
        k: preset[k] for k in ("name", "network", "ports", "slower") if k in preset
    }
    return shown | {"seed": now.get("seed")}


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("keep", "release"):
        print("usage: frostline_conditions.py keep|release FOLDER", file=sys.stderr)
        return 2
    core = Path(__file__).resolve().parents[2] / "libexec" / "frostline-core"
    os.execv(core, [str(core), "conditions", *argv])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
