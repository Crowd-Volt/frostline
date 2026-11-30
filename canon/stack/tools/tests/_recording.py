"""What a finished take's folder says about itself, for the tests of the recorder (the host's reader of it is the Go core's)."""

import hashlib
import json
from pathlib import Path


def completed(out: str | Path) -> bool:
    """True when recording-complete.json commits this summary.json and recorder-identity.json (frostline_record.complete_identity)"""
    out = Path(out)
    try:
        value = json.loads((out / "recording-complete.json").read_text())
        return all(
            value[name] == hashlib.sha256((out / name).read_bytes()).hexdigest()
            for name in ("summary.json", "recorder-identity.json")
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False
