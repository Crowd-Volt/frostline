#!/usr/bin/env python3
"""Run one flow with the evidence a review bundle needs (FORMAT.md), on the machine that runs the device.

  capture.py FLOW.yaml --out DIR [--fps 30] [-- extra test-flow args]

It starts a native recording, runs `frostline test flow FLOW --observe --output DIR/flow`, stamps each step's end on
the monotonic clock as its line arrives on stderr (DIR/steps.jsonl), and stops the recording (DIR/rec). Name the states
a reviewer should see with `takeScreenshot: <name>` steps. pack.py turns DIR into a bundle. Stdlib only; it never
changes the device runtime.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def frostline(*args, check=True, timeout=120):
    return subprocess.run(['frostline', *args], check=check, timeout=timeout, capture_output=True, text=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('flow', type=Path)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--fps', type=int, default=30)
    ap.add_argument('--no-record', action='store_true', help='steps and stills only (no clips)')
    ap.add_argument('--timeout', type=float, default=900)
    ap.add_argument('--record-seconds', type=int, default=40, help='the longest take: 1x native frames, at most 3840 MB (about 45 s at 60 presents/s)')
    a, rest = ap.parse_known_args(argv)
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / 'flow.yaml').write_bytes(a.flow.read_bytes())
    rec = out / ('rec-%d' % time.time_ns())   # the recorder refuses a path it recorded into before, even once deleted
    meta = {'started_unix': time.time(), 'started_mono_ns': time.monotonic_ns(), 'flow': a.flow.name}
    recording = False

    def start_recording():
        # After the launch step: a relaunch ends a take that was started on the app before it (bet3 12-15: 2 frames).
        # 1x frames: a native take budgets 60 presents/s of raw frames (3x: 12.6 MB each), and the recorder caps a take at 3840 MB
        r = frostline('record', str(rec), '--native', '--video', '--background', '--fps', str(a.fps), '--scale', '1',
                      '--seconds', str(a.record_seconds), '--max-mb', '3840', '--quiet', check=False)
        meta['record'] = {'ok': r.returncode == 0, 'rc': r.returncode, 'err': ((r.stderr or '') + (r.stdout or ''))[-600:],
                          'started_mono_ns': time.monotonic_ns()}
        return r.returncode == 0
    rest = [x for x in rest if x != '--']
    cmd = ['frostline', 'test', 'flow', str(a.flow), '--observe', '--output', str(out / 'flow'), *rest]
    stamps = open(out / 'steps.jsonl', 'w')
    # stdout straight to its file: read only after the exit, a pipe fills (64 KB) and the flow never exits (probe 12-16)
    with open(out / 'flow.stdout', 'w') as so:
        proc = subprocess.Popen(cmd, stdout=so, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + a.timeout
    log = []
    assert proc.stderr is not None
    for line in proc.stderr:
        now = time.monotonic_ns()
        log.append(line)
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and 'step' in row:
            row['end_mono_ns'] = now
            stamps.write(json.dumps(row) + '\n')
            stamps.flush()
            if not a.no_record and 'record' not in meta and row.get('step') == '1':
                recording = start_recording()
        if time.monotonic() > deadline:
            proc.kill()
            break
    rc = proc.wait(timeout=60)
    stamps.close()
    (out / 'flow.stderr').write_text(''.join(log)[-200_000:])
    meta['flow_rc'] = rc
    if recording:
        time.sleep(0.6)   # the last transition settles into the recording
        r = frostline('record', '--stop', str(rec), check=False, timeout=300)
        meta['record']['stop_rc'] = r.returncode
        meta['record']['stop_err'] = (r.stderr or '')[-400:]
    v = frostline('--version', check=False)
    meta['frostline_version'] = (v.stdout or v.stderr).strip()[:300]
    st = frostline('status', '--json', check=False)
    try:
        meta['status'] = json.loads(st.stdout)
    except ValueError:
        meta['status'] = None
    meta['ended_mono_ns'] = time.monotonic_ns()
    (out / 'capture.json').write_text(json.dumps(meta, indent=1))
    print(out)
    return rc


if __name__ == '__main__':
    os.environ.setdefault('OS_ACTIVITY_MODE', 'disable')
    sys.exit(main())
