"""Capture every analyze_run/engine call the Python autopsy tests make: the state tree they ran on, the arguments, the answer."""
import sys, os, json, shutil, stat, unittest, tempfile, re
from pathlib import Path
TOOLS = Path(os.path.expanduser("~/lanes/e1-autopsy/canon/stack/tools"))
OUT = Path(sys.argv[1]); OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(TOOLS)); sys.path.insert(0, str(TOOLS / "tests"))
sys.dont_write_bytecode = True
import test_autopsy as T
AU = T.AU
real_analyze = AU.analyze_run
counter = {"n": 0}
current_test = {"name": "x"}

def snapshot(run, kwargs, result, via):
    run = Path(run)
    state = run.parent
    counter["n"] += 1
    name = "%s-%02d" % (current_test["name"], counter["n"])
    name = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    d = OUT / name
    if d.exists(): shutil.rmtree(d)
    d.mkdir()
    dst = d / "state"
    # whole tmp tree, links kept
    shutil.copytree(state, dst, symlinks=True, copy_function=shutil.copy2)
    st_root = str(state)
    desc = {"name": name, "run": run.name, "via": via}
    mt = {}; hard = {}; links = []; modes = {}
    for dp, dn, fn in os.walk(state, followlinks=False):
        for n in dn + fn:
            p = Path(dp) / n
            rel = str(p.relative_to(state))
            s = os.lstat(p)
            if stat.S_ISLNK(s.st_mode):
                tgt = os.readlink(p)
                links.append({"path": rel, "target": tgt.replace(st_root, "@STATE@")})
            elif stat.S_ISREG(s.st_mode):
                mt[rel] = s.st_mtime
                modes[rel] = stat.S_IMODE(s.st_mode)
                if s.st_nlink > 1: hard.setdefault((s.st_dev, s.st_ino), []).append(rel)
            else:
                modes[rel] = stat.S_IMODE(s.st_mode)
    # text that names the state folder becomes a placeholder; big files are stored gzipped, zeros as sparse
    subst = []; sparse = {}
    import gzip
    for rel in list(mt):
        p = dst / rel
        data = p.read_bytes()
        if len(data) > (1 << 20) and not any(data[i:i+4096].strip(b"\0") for i in range(0, min(len(data), 1 << 16), 4096)) and not data.strip(b"\0"):
            sparse[rel] = len(data); p.unlink(); continue
        if st_root.encode() in data:
            p.write_bytes(data.replace(st_root.encode(), b"@STATE@")); subst.append(rel)
        if len(data) > 32768:
            p.write_bytes(gzip.compress(p.read_bytes(), 9, mtime=0)); p.rename(str(p) + ".fixture.gz")
    desc["subst"] = subst
    if sparse: desc["sparse"] = sparse
    desc["modes"] = {r: m for r, m in modes.items() if m not in (0o644, 0o755)}
    desc["mtimes"] = mt
    desc["symlinks"] = links
    desc["hardlinks"] = [sorted(v) for v in hard.values() if len(v) > 1]
    def rel_or_none(x):
        if x is None: return None
        x = str(x)
        return x.replace(st_root, "@STATE@")
    if via == "analyze":
        a = {}
        if kwargs.get("device") is not None: a["device"] = kwargs["device"]
        if kwargs.get("session") is not None: a["session"] = json.loads(json.dumps(kwargs["session"]).replace(st_root, "@STATE@"))
        if kwargs.get("extra_roots"): a["extra_roots"] = {k: rel_or_none(v) for k, v in kwargs["extra_roots"].items()}
        if kwargs.get("controller_state") is not None: a["controller_state"] = rel_or_none(kwargs["controller_state"])
        sec = [s.decode() if isinstance(s, bytes) else s for s in (kwargs.get("secrets") or ())]
        if sec: a["secrets"] = sec
        desc["args"] = a
    else:
        desc["req"] = json.loads(json.dumps(kwargs).replace(st_root, "@STATE@"))
    desc["analysis_seconds"] = AU.ANALYSIS_SECONDS
    (d / "case.json").write_text(json.dumps(desc, indent=1, sort_keys=True))
    (d / "want.raw.json").write_text(json.dumps(result, indent=1, ensure_ascii=False))

depth = {"engine": 0}
real_engine = AU.engine
def wrap_engine(req):
    depth["engine"] += 1
    try:
        return real_engine(req)
    finally:
        depth["engine"] -= 1
AU.engine = wrap_engine
def wrap_analyze(run, **kw):
    if depth["engine"]:
        return real_analyze(run, **kw)
    try:
        res = real_analyze(run, **kw)
    except BaseException as e:
        raise
    # only snapshot real (unmocked) calls
    snapshot(run, kw, res, "analyze")
    return res
AU.analyze_run = wrap_analyze
suite = unittest.defaultTestLoader.loadTestsFromModule(T)
class R(unittest.TextTestResult):
    def startTest(self, t):
        current_test["name"] = t._testMethodName.replace("test_", "")[:40]; counter["n"] = 0
        super().startTest(t)
unittest.TextTestRunner(resultclass=R, verbosity=0).run(suite)
