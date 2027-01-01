"""Is a newer release out? `frostline_newer.py KIT STATE`, once a day from frostline-gc.service.

It asks the kit's own get.sh (--look: the newest release's signed list of files, nothing of the kit itself) and writes
STATE/newer-release.json when that release is newer than KIT. `frostline up` says it then, once a day
(canon/go/cli/newer/newer.go). It never updates: the kit is the whole machine's and every phone has to be down for it, so a person
runs `frostline update`. The request names nothing about this machine or its account.

A kit that is no release is not asked for, and /etc/frostline/update-look with the word `off` turns it off for the machine.
Run: python3 -IB frostline_newer.py /opt/frostline ~/.local/state/frostline"""

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import frostline_update as FU  # noqa: E402

NEWER = "newer-release.json"  # canon/go/cli/newer reads it
OFF = Path("/etc/frostline/update-look")


def turned_off() -> bool:
    try:
        return OFF.read_text().strip() == "off"
    except OSError:
        return False


def look(kit: str, state: Path) -> dict[str, str] | None:
    """the newest release when it is newer than KIT, else None; STATE/newer-release.json says the same afterwards"""
    have = (FU.kit_release(kit) or "").removeprefix("canon ")
    found = None
    if have and not turned_off():
        work = tempfile.mkdtemp(prefix=".update-look-", dir=state)
        try:
            _, new, tag, _ = FU._get_sh(kit, "--look", {"FROSTLINE_DIR": work})
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if FU.version_parts(new) > FU.version_parts(have):
            found = {"have": have, "kit": new, "tag": tag}
    path = state / NEWER
    if found is None:
        path.unlink(missing_ok=True)
        return None
    part = path.with_suffix(".part")
    part.write_text(json.dumps(found) + "\n")
    os.replace(part, path)
    return found


def main(argv: list[str]) -> int:
    kit, state = argv
    if not Path(state).is_dir():  # an account that never started a phone
        return 0
    try:
        look(kit, Path(state))
    except (
        FU.UpdateError,
        OSError,
        ValueError,
    ) as e:  # no network today: what the last look found stays
        print(f"frostline: could not look for a newer release: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
