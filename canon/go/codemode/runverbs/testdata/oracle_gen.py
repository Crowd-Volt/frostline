"""Writes verbs_oracle.json: what the Python broker's verb helpers answer, for the Go port's parity test.

The Python broker is gone since the Go broker replaced it: run this from canon/go/codemode/runverbs of a checkout of main
8644179780 (the last commit with frostline_run.py): python3 testdata/oracle_gen.py (it imports canon/stack/tools). Flags are written in sorted
key order, the order the Go port reads an agent's options in."""

import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parents[3] / "stack" / "tools"
sys.path.insert(0, str(TOOLS))
os.environ.pop("FROSTLINE_SESSION", None)

import frostline_code_mode as CODE  # noqa: E402
import frostline_run as RUN  # noqa: E402
import frostline_run_policy as AUTH  # noqa: E402
import frostline_run_verbs as V  # noqa: E402

ROOT = Path(tempfile.mkdtemp(prefix="fl-oracle-")).resolve()
(ROOT / "in").mkdir()
(ROOT / "in" / "file").write_text("x")
(ROOT / "link").symlink_to("/etc")

RECS = {
    "none": None,
    "admin": {"scopes": ["admin"], "devices": []},
    "member": {"scopes": ["drive"], "devices": [], "name": "m", "hash": "a" * 64},
    "installer": {"scopes": ["install"], "devices": [], "name": "i", "hash": "b" * 64},
    "pinned": {"scopes": ["drive"], "devices": ["d2"], "name": "p", "hash": "c" * 64},
    "pinned-admin": {"scopes": ["admin"], "devices": ["d2"], "name": "q", "hash": "d" * 64},
}

GOOD = {
    "F": [True, False], "N": [5, "7", 2.5, "1.50"], "C": [3, "Label"], "W": ["word"], "T": ["some text"], "T+": [["a", "b"], "one"],
    "W+": [["a"]], "L+": [["--x=1"]], "PI": ["in/file", "/tmp/file"], "PO": ["out/x", "shot.png", "/tmp/motion"], "PO-": ["-", "out/y"],
    "A": ["MyApp", "in/My.app"], "APP": ["MyApp", "owner/App"], "RUN": ["r1"], "J": ['{"a": 1}'],
    "COND": [["ready"], ["run-done", "r1"], ["file", "in/file"]], "N2": [[1, 2]],
}
BAD = {
    "F": ["yes"], "N": [True, "x", "--5"], "C": [None], "W": ["a/b", " . ", "--w"], "T": ["", "a\nb"],
    "T+": [[1], ["a"] * 33], "PI": ["../x", "~/x", "link/passwd", "out", ".code/x"], "PO": ["in/x", "out/../x"], "A": ["../x"],
    "APP": ["a/b/c"], "RUN": ["-r"], "COND": [["nope"], ["run-done"], "ready", []], "N2": [[1], [1, "x"]],
}


def kind_value(kind, good=True):
    base = kind.split(":")[0] if kind.startswith("N:") else kind
    if kind.startswith("N:"):
        bound = float(kind.split(":")[1])
        return [1, bound] if good else [bound + 1, -1]
    return (GOOD if good else BAD).get(base, ["v"] if good else [None])


def outcome(fn):
    try:
        got = fn()
    except V.VerbArgsError as e:
        return {"error": "VerbArgsError", "message": str(e), "record": e.record()}
    except AUTH.Refused as e:
        return {"error": "Refused", "status": e.status, "kind": e.error, "message": e.message, "next": e.next}
    except ValueError as e:
        return {"error": "ValueError", "message": str(e)}
    return {"ok": got}


def scrub(v):
    return json.loads(json.dumps(v).replace(str(ROOT), "ROOT"))


cases = []
SPREAD = (("none", None), ("none", "d2"), ("admin", "d2"), ("member", "d2"), ("member", "d3"), ("installer", None), ("pinned", None),
          ("pinned", "d3"), ("pinned-admin", "d2"))
for name, route in sorted(V.routes().items()):
    pos = [kind_value(k)[0] for k in route["pos"][: max(route.get("min_pos", 0), len(route["pos"]))]]
    if route.get("choices"):
        for i, choices in enumerate(route["choices"]):
            pos[i] = choices[0]
    flags = {f[2:]: kind_value(k)[0] for f, k in sorted(route["flags"].items())}
    variants = [{"pos": pos}, {"pos": pos[: route.get("min_pos", 0)]}, {"pos": pos, "flags": flags}]
    for flag, kind in sorted(route["flags"].items()):
        for v in kind_value(kind)[1:] + kind_value(kind, good=False):
            variants.append({"pos": pos[: route.get("min_pos", 0)], "flags": {flag[2:]: v}})
    for i, kind in enumerate(route["pos"]):
        for v in kind_value(kind)[1:] + kind_value(kind, good=False):
            p = list(pos) + [kind_value(k)[0] for k in route["pos"][len(pos):i]]
            p = p[:i] + [v] + p[i + 1:]
            variants.append({"pos": p})
    for flag in sorted(route.get("admin_flags", {})):
        variants.append({"pos": pos, "flags": {flag[2:]: kind_value(route["admin_flags"][flag])[0]}})
    variants += [
        {"pos": pos, "flags": {"bogus": 1}}, {"pos": pos, "bogusFlag": 1}, {"pos": pos + ["extra"] * 4},
        {"pos": "lone"}, {"pos": 7}, ["a", "b"], "word", 5, True, None, {"pos": pos, "flags": [1]},
        {"pos": pos, "flags": {}, "opts": {}}, {"pos": pos, "image": True}, {"pos": pos, "image": "yes"}, {"pos": {"a": 1}},
    ]
    if route["flags"]:
        first = sorted(route["flags"])[0][2:]
        camel = "".join(w.capitalize() if i else w for i, w in enumerate(first.split("-")))
        variants += [{"pos": pos, "flags": {camel: kind_value(route["flags"]["--" + first])[0]}},
                     {"pos": pos, "flags": {first: kind_value(route["flags"]["--" + first])[0]}, camel: 1},
                     {"pos": pos, "options": {first.replace("-", "_"): kind_value(route["flags"]["--" + first])[0]}}]
    wide = 3 + len(route.get("admin_flags", {}))
    for n, args in enumerate(variants):
        every = n < 3 or args in variants[-len(route.get("admin_flags", {})) or len(variants):]
        for rec_name, rec in RECS.items():
            for device in (None, "d2", "d3"):
                if (rec_name, device) not in (SPREAD if every else (("none", None), ("pinned", "d2"))):
                    continue
                cases.append({"name": name, "args": args, "rec": rec_name, "device": device,
                              "normalized": scrub(outcome(lambda: V.normalized(name, args, admin=rec is None or AUTH.is_admin(rec)))),
                              "translate": scrub(outcome(lambda: V.translate(name, args, ROOT, rec, device)[1]))})
for name in ("nope", "taap", 5, None):
    for rec_name in ("none", "member"):
        cases.append({"name": name, "args": {}, "rec": rec_name, "device": None,
                      "normalized": outcome(lambda: V.normalized(name, {}, admin=True)),
                      "translate": outcome(lambda: V.translate(name, {}, ROOT, RECS[rec_name], None)[1])})

# pinned_refusal over every serve_pinned rule's words
ops = CODE.catalog()["operations"]
pinned_cases = []
SPREAD = (("none", None), ("none", "d2"), ("admin", "d2"), ("member", "d2"), ("member", "d3"), ("installer", None), ("pinned", None),
          ("pinned", "d3"), ("pinned-admin", "d2"))
for verb, op in ops.items():
    rule = op.get("guard", {}).get("serve_pinned")
    if not rule:
        continue
    words = verb.split()
    tails = [[], ["x"], ["--", "x"], ["--json"]]
    for flag in [*rule.get("flags", ()), *rule.get("values", {}), *rule.get("unprivileged_values", {})]:
        tails += [[flag], [flag, "x"], [flag + "=x"], [flag[:-1]], [flag[:-1] + "=x"], ["--", flag], ["x", "--", flag[:-2]]]
        for start in [*rule.get("values", {}).get(flag, ()), *rule.get("unprivileged_values", {}).get(flag, ())]:
            tails += [[flag, start, "x"], [flag + "=" + start], [flag, start], [flag, "ready"], [flag + "=" + start + ":x"]]
    for tail in tails:
        for rec_name, rec in RECS.items():
            if rec is None:
                continue
            pinned_cases.append({"argv": words + tail, "rec": rec_name, "want": V.pinned_refusal(rec, words + tail)})
for argv in (["record", "analyze", "--for"], ["device", "list", "--all"], ["wait"], ["--"], ["wait", "--", "--for", "x"]):
    for rec_name in ("pinned", "member", "admin"):
        pinned_cases.append({"argv": argv, "rec": rec_name, "want": V.pinned_refusal(RECS[rec_name], argv)})

usage = {name: V.verb_usage(name) for name in V.routes()}
checked = []
for name in sorted(V.routes()):
    for rec_name, rec in RECS.items():
        for device in (None, "d2", "d3", ""):
            checked.append({"name": name, "rec": rec_name, "device": device,
                            "want": outcome(lambda: V.checked_route(name, rec, device)["cli"])})

caller = []
for kind in ("PI", "PO", "PO-", "A", "W"):
    for value in ("/tmp/motion", "/tmp/motion/", "/", "//", "/a/..", "/a/.", "motion", "out/m", "-", "~/x", ".x", "", 5, None):
        caller.append({"kind": kind, "value": value, "want": V.caller_path(kind, value)})

values = []
for kind in ["F", "N", "N:600", "N2", "C", "W", "T", "L", "J", "RUN", "PI", "PO", "PO-", "A", "APP", "COND"]:
    for v in ["5", "1.50", "-0", "007", "1234567890", 3, 2.5, 1e16, 1e15, 0.00001, -0.0, 10 ** 30, 601, True, None, [], "x", "--x", "a\tb",
              "out/a", "in/file", "../x", "MyApp", "r:1", " .", "x" * 4097, "é"]:
        values.append({"kind": kind, "value": v, "want": scrub(outcome(lambda: V.value_for(kind, v, ROOT)))})

methods = CODE.methods()
mism = []
samples = [{}, {"x": 1}, {"name": "return"}, {"name": "return", "expect": {"visible": "R"}}, {"target": "Save"},
           {"target": {"x": 1, "y": 2}}, {"kind": "drag", "fromPoint": {"x": 1, "y": 2}, "to": {"x": 3, "y": 4}},
           {"kind": "pinch", "center": {"x": 1, "y": 2}, "scale": 2}, {"kind": "rotate", "center": {"x": 1, "y": 2}, "degrees": "x"},
           {"for": ["ready"]}, {"for": "ready"}, {"app": "MyApp"}, {"count": 1.5}, {"count": True}, {"seconds": 5}, "x", [1], None,
           {"file": "a.yaml"}, {"label": "x", "timeout": 3}, {"text": "hi", "expect": {"visible": ["a"], "timeout": 2}}]
for path, method in methods.items():
    for sample in samples:
        mism.append({"path": path, "value": sample, "want": CODE.mismatch(sample, method["args"])})

route_args = []
for path, method in methods.items():
    if not method.get("route"):
        continue
    keys = list(method["args"])
    args = {}
    for k in keys:
        name = k.rstrip("?")
        args[name] = {"boolean": True, "integer": 3, "number": 2.5, "string": "s"}.get(method["args"][k], "v") if isinstance(method["args"][k], str) else "v"
    route_args.append({"path": path, "args": args, "want": CODE.route_args(method, args)})
    for k in keys:
        name = k.rstrip("?")
        for v in (False, True, [], ["a", "b"]):
            route_args.append({"path": path, "args": {name: v}, "want": CODE.route_args(method, {name: v})})

projects = []
for result in ({"ok": True, "next": "frostline update --rollback --lab-validation"}, {"next": "frostline status"},
               {"ok": True, "secret": "s", "detail": "token=injected https://example.test/private", "path": "/srv/private",
                "state": "/home/x", "message": "cookie: abc; URL ftp://h/x and éhttp://x/y", "rows": [{"x": 1, "env_x": 2, "a-path": 3}],
                "count": 2.5, "frames": [[[[[[[1]]]]]]], "x": 1},
               {"ok": False, "error": "e", "message": "m" * 70000, "count": 1, "state": "s", "rows": ["x" * 2000] * 40},
               {"ok": True, "rows": [{"k" * 100: 1}], "text": "Token = abc, password:  x;y", "found": None, "url": "HTTP://x.y/z w"}):
    projects.append({"result": result, "want": V.project(result)})

nexts = []
for value in ("frostline up --from x", "frostline status", "--variant=x", "run sudo ls", None, 5):
    for member in (True, False):
        nexts.append({"value": value, "member": member, "want": RUN.safe_next(value, member=member)})

json.dump({"translate": cases, "pinned": pinned_cases, "usage": usage, "checked": checked, "caller": caller, "values": values,
           "mismatch": mism, "route_args": route_args, "project": projects, "next": nexts,
           "declarations": {p: RUN.call_declaration(p) for p in methods},
           "wait_conditions": [json.loads(x) for x in CODE.surface()["types"]["WaitCondition"]],
           "admin_only_flags": sorted(RUN.admin_only_flags())},
          open(HERE / "verbs_oracle.json", "w"), ensure_ascii=False, separators=(",", ":"))
print(len(cases), len(pinned_cases), len(checked), len(values), len(mism), len(route_args))
