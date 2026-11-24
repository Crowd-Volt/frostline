"""Render the typed catalog and snapshot helpers as ambient declarations."""

import json
from pathlib import Path
from frostline_code_mode import render_types as render

TOOLS = Path(__file__).resolve().parent


if __name__ == "__main__":
    manifest = json.loads((TOOLS / "verbs.json").read_text(encoding="utf-8"))
    (TOOLS / "fl.d.ts").write_text(render(manifest), encoding="utf-8")
