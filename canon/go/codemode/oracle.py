"""Print what the Python Code Mode modules render, one JSON object per line, for the Go parity test."""

import json
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[2] / "stack" / "tools"
sys.path.insert(0, str(TOOLS))

import frostline_code_mode as CODE  # noqa: E402
import frostline_run as RUN  # noqa: E402

SCRIPTS = ["return 1", "", "await d.look()\nreturn 2", "// comment"]
MANIFEST = json.loads((TOOLS / "verbs.json").read_text(encoding="utf-8"))


def main():
    print(json.dumps({"kind": "fl.d.ts", "text": (TOOLS / "fl.d.ts").read_text(encoding="utf-8")}))
    for caps in ((), ("network-tape",)):
        CODE.kit_capabilities = lambda caps=caps: caps
        print(json.dumps({"kind": "surface", "caps": list(caps), "entries": list(CODE.entries()),
                          "execute": CODE.execute_description(), "types": CODE.render_types(MANIFEST, caps),
                          "prelude": RUN.goru_prelude(started_ms=1700000000123.9)}))
    for script in SCRIPTS:
        print(json.dumps({"kind": "guest", "text": script, "body": RUN.guest_body(script)}))


if __name__ == "__main__":
    main()
