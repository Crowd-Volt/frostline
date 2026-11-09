#!/usr/bin/env python3
"""Where a scoreboard run's disk load came from (lab 4 turn 32, L4-0128).

  iophase.py RUN.json [RUN.json ...]

Joins run.py's 1 Hz disk samples (OUT/<ts>/io.jsonl) with each attempt's phases: cold (t0 .. t0 + up_s), teardown (the
last down_s seconds) and flow (between). Prints, per run, the disk's ops/s, write latency and IO pressure grouped by how
many devices were cold and tearing down in that second, plus first-UI and launch times. Read-only; JSON out."""
import json
import sys
from pathlib import Path


def phases(rows):
    out = []
    for r in rows:
        t0, up, sec = r.get('t0'), r.get('up_s'), r.get('seconds')
        if t0 is None or sec is None:
            continue
        up = up or 0
        down = r.get('down_s') or 0
        out.append((t0, t0 + up, t0 + sec - down, t0 + sec))
    return out


def analyse(run_json):
    d = json.loads(Path(run_json).read_text())
    io = Path(run_json).with_suffix('') / 'io.jsonl'
    if not io.exists():
        io = Path(run_json).parent / d['ts'] / 'io.jsonl'
    samples = [json.loads(x) for x in io.read_text().splitlines() if x.strip()] if io.exists() else []
    ph = phases(d.get('attempts') or [])
    groups = {}
    for s in samples:
        if 'w_s' not in s:
            continue
        t = s['t']
        cold = sum(1 for a, b, c, e in ph if a <= t < b)
        down = sum(1 for a, b, c, e in ph if c <= t < e and c > b)
        flow = sum(1 for a, b, c, e in ph if b <= t < c)
        k = 'cold%d+down%d' % (cold, down)
        g = groups.setdefault(k, {'s': 0, 'ops': 0, 'w': 0, 'd': 0, 'aw': 0.0, 'some': 0.0, 'flow': 0})
        g['s'] += 1
        g['ops'] += s['w_s'] + s['r_s'] + s.get('d_s', 0)
        g['w'] += s['w_s']
        g['d'] += s.get('d_s', 0)
        g['aw'] += s.get('w_await_ms', 0)
        g['some'] += (s.get('psi') or {}).get('some10', 0)
        g['flow'] += flow
    table = {k: {'seconds': g['s'], 'ops_s': round(g['ops'] / g['s']), 'writes_s': round(g['w'] / g['s']),
                 'discards_s': round(g['d'] / g['s']), 'w_await_ms': round(g['aw'] / g['s']),
                 'psi_some10': round(g['some'] / g['s'], 1), 'flows_mean': round(g['flow'] / g['s'], 1)}
             for k, g in sorted(groups.items())}
    fin = d.get('final') or []
    fu = sorted(r['first_ui_s'] for r in fin if r.get('first_ui_s'))
    med = lambda v: v[len(v) // 2] if v else None   # noqa: E731
    return {'run': d['ts'], 'devices': d.get('devices'), 'wall_s': d.get('wall_s'),
            'usable': (d.get('summary') or {}).get('usable'), 'core': (d.get('summary') or {}).get('core_pass'),
            'first_ui_median_s': med(fu), 'first_ui_max_s': fu[-1] if fu else None,
            'launch_timeouts': sum(1 for r in d.get('attempts') or [] if r.get('launch') == 'timeout'),
            'cold_wait_s_total': round(sum((r.get('cold_gate') or {}).get('cold_wait_s', 0) for r in d.get('attempts') or []), 1),
            'io': d.get('io'), 'by_phase': table}


def main():
    for p in sys.argv[1:]:
        print(json.dumps(analyse(p), indent=1))


if __name__ == '__main__':
    main()
