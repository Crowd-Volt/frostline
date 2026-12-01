#!/usr/bin/env python3
"""Adds the real run folders of testdata/cases: what labs left behind, cut down to what the autopsy reads (long logs keep their head
and tail, huge JSON artifacts become stubs), as cases whose answers run_cases.py records.

    python3 -I realcases.py CASES_DIR
"""
import gzip, json, os, shutil, sys
from pathlib import Path

OUT = Path(sys.argv[1])
ORCH = Path.home() / "frostline-orch"
REAL = {
    "real-lab3-xpc-trap": "doctor-scratch/runs/lab3-132/app",
    "real-lab2-displayhost-sigkill": "doctor-scratch/runs/lab2-g89/app",
    "real-app-sigkill-openfoodfacts": "inbox/main/c4372-evidence/board-stalls/r2b1-openfoodfacts-d3-try",
    "real-displayhost-sigkill-ish": "inbox/main/c4372-evidence/board-stalls/r2b1-ish-d3-try",
    "real-exit-code-30": "l2src/t12/runtime/arm-display/observed/20261030T195721Z-f6c2",
    "real-demoapp-request-bound": "l2src/t12/runtime/demoapp-launch/observed/20261030T145240Z-1773",
    "real-demoapp-interface-serial": "l2src/t12/runtime/demoapp-launch/observed/20261030T144410Z-d94f",
    "real-many-anomalies-lab3-161": "doctor-scratch/runs/lab3-161/app",
    "real-many-anomalies-c41": "doctor-scratch/runs/c4.1-4/app",
    "real-quiet-cold-boot": "inbox/lab5/r30/cold-8cpu-4d-1120111918",
    "real-lab4-to-lab2": "inbox/lab4/to-lab2-t89",
    "real-sheet-probe": "inbox/lab3/v128/s1/p1-sheet",
    "real-elementx-stall": "inbox/main/c4372-evidence/board-stalls/r3b3-elementx-d2-retry",
    "real-ish-stall": "inbox/main/c4372-evidence/board-stalls/r3b3-ish-d4-try",
    "real-xpc-mutant-exit": "a private note",
}
TEXT_MAX = 300_000
KEEP_LINES = 3000


def trim_text(data: bytes) -> bytes:
    if len(data) <= TEXT_MAX:
        return data
    lines = data.split(b"\n")
    return b"\n".join(lines[:KEEP_LINES] + lines[-KEEP_LINES:])


def put(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    if len(data) > 32768:
        path = path.with_name(path.name + ".fixture.gz")
        data = gzip.compress(data, 9, mtime=0)
    path.write_bytes(data)


for name, rel in REAL.items():
    src = ORCH / rel
    d = OUT / name
    if d.exists():
        shutil.rmtree(d)
    state = d / "state"
    mt = {}
    for dp, dn, fn in os.walk(src):
        dn[:] = [x for x in dn if x not in ("p", "result", "stallsnap")]
        for f in fn:
            p = Path(dp) / f
            if p.is_symlink() or not p.is_file():
                continue
            r = p.relative_to(src)
            data = p.read_bytes()
            if f.endswith((".json", ".jsonl", ".ips")):
                if len(data) > 60000 and not f.endswith(".ips"):
                    data = b'{"trimmed": true}\n' if f.endswith(".json") else b"\n".join(data.split(b"\n")[:50]) + b"\n"
            elif f.endswith((".png", ".jpg", ".jpeg")):
                data = data[:64]
            else:
                data = trim_text(data)
            put(state / "run-001" / r, data)
            mt["run-001/" + str(r)] = round(p.stat().st_mtime, 3)
    desc = {"name": name, "run": "run-001", "via": "analyze", "analysis_seconds": 1.5, "human": True, "mtimes": mt, "symlinks": [],
            "hardlinks": [], "subst": [], "modes": {}, "args": {}}
    (d / "case.json").write_text(json.dumps(desc, indent=1, sort_keys=True))

# Apple's own crash reports (the Mac oracle's), the way a device's run folder holds one
IPS = {
    "real-ips-fullmoon": "inbox/lab2/t155/ev/mac/S14-fullmoon/fullmoon-2026-11-17-152918.ips",
    "real-ips-avalonia": "inbox/lab2/t155/ev/mac/N3-Avalonia/ControlCatalog.iOS-2026-11-17-152303.ips",
    "real-ips-codeapp-extension": "inbox/lab2/t155/ev/mac/S18-CodeApp/extension-2026-11-17-153257.ips",
    "real-ips-wikipedia": "inbox/lab2/t128/apple-wiki/wikipedia/attachments/B9FAECB1-AF06-495E-A24B-890DAE88BFE6.ips",
}
for name, rel in IPS.items():
    d = OUT / name
    if d.exists():
        shutil.rmtree(d)
    src = ORCH / rel
    put(d / "state" / "run-001" / "crash.ips", src.read_bytes())
    desc = {"name": name, "run": "run-001", "via": "analyze", "analysis_seconds": 1.5, "human": True, "mtimes": {}, "symlinks": [],
            "hardlinks": [], "subst": [], "modes": {}, "args": {}}
    (d / "case.json").write_text(json.dumps(desc, indent=1, sort_keys=True))
