#!/usr/bin/env python3
"""Records what Python's json.loads and json.dumps do with mutated JSON texts, as testdata/json_oracle.json: the Go reader must accept
and refuse the same texts and write the same values (value_test.go).

    python3 -I json_oracle_gen.py > json_oracle.json
"""
import json, random

seeds = ['{"a":1,"b":[true,false,null],"c":{"d":"e\\u00e9\\n"}}', '[1,2.5,-3e2,0,-0,1E+2,"x\\"y"]', '{"nodes":[{"type":"Button","frame":[0,0,10,10.5]}]}',
         '"\\ud83d\\ude00 and \\u0041"', '12345678901234567890', '[NaN,Infinity,-Infinity]', '{"a":{"b":{"c":[]}}}', ' \n\t{"k" : "v" } ',
         '{"pid":4242,"exception":{"codes":"0x1, 0x18","signal":"SIGSEGV"}}', '[{"a":1},{"a":2}]']
alphabet = list('{}[],:"\\ \n\t0123456789.-+eEtfnNIu')
rng = random.Random(7)
out = []
seen = set()
while len(out) < 1500:
    s = rng.choice(seeds)
    for _ in range(rng.randrange(0, 4)):
        i = rng.randrange(len(s) + 1)
        op = rng.randrange(3)
        if op == 0 and s:
            s = s[:i] + s[i + 1:]
        elif op == 1:
            s = s[:i] + rng.choice(alphabet) + s[i:]
        elif s:
            s = s[:i] + rng.choice(alphabet) + s[i + 1:]
    if s in seen:
        continue
    seen.add(s)
    try:
        v = json.loads(s)
        text = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
        text.encode()  # a lone surrogate is something Python holds and a Go string cannot: no case
        out.append({"in": s, "ok": True, "out": text})
    except UnicodeEncodeError:
        continue
    except (ValueError, RecursionError):
        out.append({"in": s, "ok": False})
print(json.dumps(out, ensure_ascii=False, indent=0))
