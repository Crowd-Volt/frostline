#!/usr/bin/env python3
"""Records the answers of the Python autopsy engine (canon/stack/tools/frostline_autopsy.py, removed by the E1 autopsy port) for the
cases under testdata/cases, as testdata/cases/<case>/want.json.

    python3 -I run_cases.py TOOLS_DIR CASES_DIR [CASE...]

A case is a folder: case.json (what to ask), state/ (the box's state folder as it was) and want.json (the recorded answer). The case
describes what a git checkout cannot keep: modification times, symlinks, hard links, sparse files, files stored gzipped.
Set FROSTLINE_AUTOPSY_COVERAGE=1 to print the lines of the Python engine no case reached.
"""
import gzip, json, os, shutil, stat, sys, tempfile
from pathlib import Path

tools, cases_dir = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
only = set(sys.argv[3:])
sys.path.insert(0, str(tools))
sys.dont_write_bytecode = True
import frostline_autopsy as AU  # noqa: E402


def build(case_dir: Path, case: dict, tmp: Path) -> Path:
    state = tmp / "state"
    shutil.copytree(case_dir / "state", state, symlinks=True)
    for dp, _, fn in os.walk(state):
        for n in fn:
            if n.endswith(".fixture.gz"):
                p = Path(dp) / n
                data = gzip.decompress(p.read_bytes())
                p.unlink()
                (Path(dp) / n[: -len(".fixture.gz")]).write_bytes(data)
    for f in case.get("fill") or []:
        (state / f["dir"]).mkdir(parents=True, exist_ok=True)
        for i in range(f["count"]):
            (state / f["dir"] / (f["name"] % i)).write_text(f.get("text", ""))
    for rel, size in (case.get("sparse") or {}).items():
        with open(state / rel, "wb") as f:
            f.truncate(size)
    for rel in case.get("subst") or []:
        p = state / rel
        p.write_text(p.read_text().replace("@STATE@", str(state)))
    for group in case.get("hardlinks") or []:
        first = state / group[0]
        for other in group[1:]:
            (state / other).unlink(missing_ok=True)
            os.link(first, state / other)
    for link in case.get("symlinks") or []:
        p = state / link["path"]
        if p.is_symlink() or p.exists():
            p.unlink()
        p.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(link["target"].replace("@STATE@", str(state)), p)
    for rel, mode in (case.get("modes") or {}).items():
        os.chmod(state / rel, mode)
    for rel, mt in (case.get("mtimes") or {}).items():
        p = state / rel
        if p.exists() and not p.is_symlink():
            os.utime(p, (mt, mt))
    return state


def unstate(obj, state: str):
    if isinstance(obj, str):
        return obj.replace(state, "@STATE@")
    if isinstance(obj, list):
        return [unstate(v, state) for v in obj]
    if isinstance(obj, dict):
        return {unstate(k, state): unstate(v, state) for k, v in obj.items()}
    return obj


def sub(obj, state: str):
    return json.loads(json.dumps(obj).replace("@STATE@", state.replace("\\", "\\\\")))


def ask(case: dict, state: Path):
    run = state / case["run"]
    # the recorded answers are not a matter of speed: only a case that asks for no time at all runs out of it
    AU.ANALYSIS_SECONDS = 0 if case.get("analysis_seconds", 1.5) == 0 else 120
    try:
        if case["via"] == "engine":
            req = sub(case["req"], str(state))
            req.setdefault("run_dir", str(run))
            req.setdefault("state", str(state))
            req.setdefault("runs", str(state / "runs"))
            out = {"result": AU.engine(req)}
            if req.get("human"):
                out["human"] = AU.render_human(out["result"])
            return out
        args = sub(case.get("args") or {}, str(state))
        if "controller_state" in args:
            args["controller_state"] = Path(args["controller_state"])
        result = AU.analyze_run(run, **args)
        out = {"result": result}
        if case.get("human"):
            out["human"] = AU.render_human(result)
        return out
    except PermissionError as e:
        return {"error": "permission", "message": str(e)}
    except FileNotFoundError as e:
        return {"error": "not-found", "message": str(e)}


def normal(out: dict, state: str) -> dict:
    out = unstate(out, state)
    res = out.get("result")
    if isinstance(res, dict):
        res["run"]["elapsed_ms"] = 0
        art = res["artifacts"]
        art["refused_symlinks"] = sorted(art["refused_symlinks"])
        res["artifact_errors"] = dict(sorted(res["artifact_errors"].items()))
    return out


def main():
    for case_dir in sorted(p for p in cases_dir.iterdir() if p.is_dir()):
        if only and case_dir.name not in only:
            continue
        case = json.loads((case_dir / "case.json").read_text())
        with tempfile.TemporaryDirectory(prefix="fl-autopsy-gen-") as t:
            tmp = Path(t)
            state = build(case_dir, case, tmp)
            os.chdir(tmp)
            out = normal(ask(case, state), str(state))
        (case_dir / "want.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
        print("recorded", case_dir.name)


if __name__ == "__main__":
    if os.environ.get("FROSTLINE_AUTOPSY_COVERAGE"):
        import dis, types
        path = AU.__file__
        hit = set()
        def tracer(frame, event, arg):
            if frame.f_code.co_filename != path:
                return None
            def local(frame, event, arg):
                if event == "line":
                    hit.add(frame.f_lineno)
                return local
            hit.add(frame.f_lineno)
            return local
        sys.settrace(tracer)
        main()
        sys.settrace(None)
        want = set()
        def walk(code):
            for _, ln in dis.findlinestarts(code):
                if ln:
                    want.add(ln)
            for c in code.co_consts:
                if isinstance(c, types.CodeType):
                    walk(c)
        walk(compile(open(path).read(), path, "exec"))
        miss = sorted(want - hit)
        src = open(path).read().splitlines()
        # the standalone CLI is out of scope
        miss = [m for m in miss if 444 < m < 3820]
        print("UNCOVERED %d of %d" % (len(miss), len(want)))
        for m in miss:
            print("%5d  %s" % (m, src[m - 1].rstrip()))
    else:
        main()
