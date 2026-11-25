"""The real frostline_runs limit reader on given lines, for the Go parity test. stdin: [{lines: [[file, base64]], ...}];
stdout: [{rows, entries, texts, hits, note, present}]."""
import base64
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
sys.dont_write_bytecode = True
import frostline_runs as FRU  # noqa: E402

out = []
for case in json.load(sys.stdin):
    rows = []
    for name, b64 in case['lines']:
        r = FRU.parse_limit_line(base64.b64decode(b64))
        if r is not None:
            rows.append(dict(r, file=name))
    entries = FRU.limits_hit(rows)
    hits = [e for e in entries if e['hit']]
    out.append({'rows': rows, 'entries': entries, 'texts': [FRU.limit_text(e) for e in entries], 'hits': len(hits),
                'note': '; '.join(FRU.limit_text(e) for e in hits)[:1200] or None, 'present': bool(entries)})
print(json.dumps(out))
