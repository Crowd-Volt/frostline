"""Print what the Python Code Mode modules render, one JSON object per line, for the Go parity test."""

import json
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[3] / "stack" / "tools"
sys.path.insert(0, str(TOOLS))

import frostline_code_mode as CODE  # noqa: E402
import frostline_mcp as MCP  # noqa: E402
import frostline_run as RUN  # noqa: E402

QUERIES = [
    "", "tap", "look", "wait", "type", "record", "screenshot", "take", "motion", "frame step", "net", "forward",
    "state", "device", "test", "label", "TAP", "swipe back", "scroll", "keyboard", "artifacts", "clock", "rows",
    "tree", "relaunch", "logs", "expect", "find", "ocr", "hold", "pinch", "rotate", "appearance", "posture",
    "push file", "snapshot", "stutter", "advanced", "no such words", "d.motion",
]
QUERIES += ["\ufb01", "\u00df", "tap\u001fpoint", "TAP\u00a0point", "watch =>", "caf\u00e9"]
SEARCHES = [json.dumps({"query": q}) for q in QUERIES] + [json.dumps(a) for a in (
    "tap", {"namespace": "motion"}, {"namespace": "frame", "limit": 2}, {"query": "a", "limit": 3, "offset": 2},
    {"query": "e", "limit": 50, "offset": 1000}, {"limit": 0}, {"limit": 51}, {"limit": True}, {"limit": 2.0},
    {"offset": -1}, {"namespace": "nope"}, {"query": 5}, {"query": "x" * 121}, {"bogus": 1}, [], {"offset": 10**30},
)] + [
    # Raw caller JSON: Python's json.loads keeps the last of repeated keys.
    '{"limit": 0, "limit": 3}', '{"query": "tap", "query": "look", "limit": 2}', '{"query": "watch"}',
]
SCRIPTS = ["return 1", "", "await d.look()\nreturn 2", "// comment"]
MANIFEST = json.loads((TOOLS / "verbs.json").read_text(encoding="utf-8"))


def main():
    print(json.dumps({"kind": "fl.d.ts", "text": (TOOLS / "fl.d.ts").read_text(encoding="utf-8")}))
    for caps in ((), ("network-tape",)):
        CODE.kit_capabilities = lambda caps=caps: caps
        print(json.dumps({"kind": "surface", "caps": list(caps), "entries": list(CODE.entries()),
                          "execute": CODE.execute_description(), "types": CODE.render_types(MANIFEST, caps),
                          "prelude": RUN.goru_prelude(started_ms=1700000000123.9),
                          "tools_mcp": MCP.dumps(MCP.listed_tools()),
                          "tools_sorted": json.dumps(MCP.listed_tools(), sort_keys=True, separators=(",", ":")),
                          "tool_sizes": {t["name"]: len(MCP.dumps(t).encode()) for t in MCP.listed_tools()}}))
        for raw in SEARCHES:
            try:
                page = CODE.search(json.loads(raw))
                result = {"page": page, "default": json.dumps(page),
                          "mcp": json.dumps(page, ensure_ascii=False, separators=(",", ":"))}
            except ValueError as error:
                result = {"error": str(error)}
            print(json.dumps({"kind": "search", "caps": list(caps), "args": raw, **result}))
    for script in SCRIPTS:
        print(json.dumps({"kind": "guest", "text": script, "body": RUN.guest_body(script)}))


if __name__ == "__main__":
    main()
