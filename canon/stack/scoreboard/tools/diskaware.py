"""Disk-aware scheduling for the scoreboard (lab 4 turn 32, L4-0128).

Turns 30-31: at N = 4 on lab 4's StandardSSD (E20: ~500 IOPS baseline, credit burst to 600) the runs saturated the disk
themselves: 353 ms per write, first UI 54-154 s instead of 6-14 s, and 14-18/29 usable against 21/29 on a quiet disk. A
cold launch (`frostline up`: device boot, dyld cache map, the app's first frames) is the IO-heavy part of an attempt; the
flow steps after first UI are mostly CPU and IPC. So:

  ColdGate   at most `cold_max` cold launches at once, and a new one is admitted only when /proc/pressure/io
             'some avg10' <= `io_some_max` (bounded by `wait_max_s`, then admitted and flagged). A slot is released when
             `up` returns, or after `hold_max_s` (a launch that hangs to its timeout must not stall every other device).
  order_apps long flows first, so later cold launches overlap earlier apps' flow steps rather than each other.
  IOSampler  1 Hz: PSI, the root disk's reads/writes per second, write latency and how many launches are cold, into
             OUT/<ts>/io.jsonl, so every run carries the disk evidence its scores depend on.

Generic: no app knowledge; the gate only sees `up` calls. Off by default (cold_max 0) so a run without the flags is the
old scheduler.
"""
import json
import os
import threading
import time
from pathlib import Path


def psi_io():
    """/proc/pressure/io as {'some10', 'some60', 'full10', 'full60'} (percent), or {} where PSI is missing."""
    out = {}
    try:
        for line in Path('/proc/pressure/io').read_text().splitlines():
            kind, *kv = line.split()
            d = dict(x.split('=') for x in kv)
            out[kind + '10'] = float(d['avg10'])
            out[kind + '60'] = float(d['avg60'])
    except (OSError, ValueError, KeyError):
        pass
    return out


def root_disk():
    """The whole-disk name behind / (e.g. sda for /dev/sda1), from /proc/self/mountinfo and /sys/class/block."""
    try:
        for line in Path('/proc/self/mountinfo').read_text().splitlines():
            f = line.split()
            if f[4] == '/':
                major, minor = f[2].split(':')
                real = Path(os.path.realpath('/sys/dev/block/%s:%s' % (major, minor)))
                if not real.exists():
                    return None
                return real.parent.name if (real / 'partition').exists() else real.name
    except (OSError, IndexError, ValueError):
        pass
    return None


def diskstats(dev):
    """(reads, read_ms, writes, sectors_written, write_ms, discards) completed so far for DEV, or None."""
    try:
        for line in Path('/proc/diskstats').read_text().splitlines():
            f = line.split()
            if f[2] == dev:
                n = [int(x) for x in f[3:]]
                return (n[0], n[3], n[4], n[6], n[7], n[11] if len(n) > 11 else 0)
    except (OSError, ValueError, IndexError):
        pass
    return None


class ColdGate:
    """Admission control for cold launches. admit() blocks and returns a ticket; ticket() releases (idempotent)."""

    def __init__(self, cold_max=0, io_some_max=None, wait_max_s=180, hold_max_s=60, poll_s=1.0, gate_down=False):
        self.cold_max, self.io_some_max, self.gate_down = cold_max, io_some_max, gate_down
        self.wait_max_s, self.hold_max_s, self.poll_s = wait_max_s, hold_max_s, poll_s
        self.cv = threading.Condition()
        self.cold = 0
        self.events = []   # (t, 'admit'|'release', dev, app, extra)

    @property
    def on(self):
        return self.cold_max > 0

    def admit(self, dev, app):
        t0 = time.time()
        if not self.on:
            return _Ticket(None), {}
        forced = None
        with self.cv:
            while True:
                waited = time.time() - t0
                if self.cold < self.cold_max:
                    p = psi_io()
                    io_ok = self.io_some_max is None or p.get('some10') is None or p['some10'] <= self.io_some_max
                    if io_ok or waited >= self.wait_max_s:
                        forced = None if io_ok else 'io wait cap'
                        break
                self.cv.wait(self.poll_s)
            self.cold += 1
            info = {'cold_wait_s': round(time.time() - t0, 1), 'io_at_admit': p, 'cold_now': self.cold}
            if forced:
                info['admit_forced'] = forced
            self.events.append((round(time.time(), 1), 'admit', dev, app, info))
        ticket = _Ticket(self)
        ticket.timer = threading.Timer(self.hold_max_s, ticket.release, kwargs={'why': 'hold cap'})
        ticket.timer.daemon = True
        ticket.timer.start()
        ticket.dev, ticket.app = dev, app
        return ticket, info

    def _release(self, ticket, why):
        with self.cv:
            self.cold -= 1
            self.events.append((round(time.time(), 1), 'release', ticket.dev, ticket.app, {'why': why}))
            self.cv.notify_all()


class _Ticket:
    def __init__(self, gate):
        self.gate, self.done, self.timer, self.lock = gate, False, None, threading.Lock()
        self.released_by = None

    def release(self, why='up returned'):
        with self.lock:
            if self.done or self.gate is None:
                self.done = True
                return
            self.done = True
            self.released_by = why
        if self.timer and why != 'hold cap':
            self.timer.cancel()
        self.gate._release(self, why)


def order_apps(registry, flows, prior=None):
    """Long flows first. The flow length is the previous run's time after first UI for that app (PRIOR: a run.py result
    JSON), else 8 s per declared core step; launch-only apps go last. Ties keep the registry order."""
    prev = {}
    for r in (prior or {}).get('final', []):
        if r.get('seconds') is not None and r.get('up_s') is not None:
            prev[r['app']] = max(0.0, r['seconds'] - r['up_s'])

    def flow_s(a):
        if a['name'] in prev:
            return prev[a['name']]
        return 8.0 * len(((flows.get(a['name']) or {}).get('core') or {}).get('steps') or [])
    return sorted(registry, key=lambda a: -flow_s(a))


class IOSampler(threading.Thread):
    """1 Hz disk samples to PATH (JSON lines), until stop(). Cheap: three small /proc reads per second, buffered writes."""

    def __init__(self, path, gate=None, period_s=1.0):
        super().__init__(daemon=True)
        self.path, self.gate, self.period_s = Path(path), gate, period_s
        self.dev = root_disk()
        self._halt = threading.Event()
        self.summary = {}

    def stop(self):
        self._halt.set()
        self.join(timeout=5)
        return self.summary

    def run(self):
        last = diskstats(self.dev) if self.dev else None
        tl = time.time()
        n, w_tot, r_tot, peaks, full60_max, some10_sum = 0, 0, 0, [], 0.0, 0.0
        sat = 0   # seconds with PSI full avg10 >= 50
        with open(self.path, 'a', buffering=1) as f:   # line-buffered: tail it during a run
            while not self._halt.wait(self.period_s):
                now, cur, p = time.time(), diskstats(self.dev) if self.dev else None, psi_io()
                dt = max(1e-3, now - tl)
                rec = {'t': round(now, 1), 'psi': p}
                if cur and last:
                    dw, dr = cur[2] - last[2], cur[0] - last[0]
                    rec.update(w_s=round(dw / dt), r_s=round(dr / dt), wkb_s=round((cur[3] - last[3]) / 2 / dt),
                               w_await_ms=round((cur[4] - last[4]) / dw, 1) if dw else 0, d_s=round((cur[5] - last[5]) / dt))
                    w_tot += dw
                    r_tot += dr
                    peaks.append(rec['w_s'] + rec['r_s'])
                if self.gate is not None and self.gate.on:
                    rec['cold'] = self.gate.cold
                f.write(json.dumps(rec) + '\n')
                n += 1
                full60_max = max(full60_max, p.get('full60', 0.0))
                some10_sum += p.get('some10', 0.0)
                sat += p.get('full10', 0.0) >= 50
                last, tl = cur, now
        peaks.sort()
        self.summary = {'disk': self.dev, 'samples': n, 'writes': w_tot, 'reads': r_tot,
                        'iops_mean': round((w_tot + r_tot) / n, 1) if n else None,
                        'iops_p95': peaks[int(0.95 * (len(peaks) - 1))] if peaks else None,
                        'psi_some10_mean': round(some10_sum / n, 1) if n else None,
                        'psi_full60_max': full60_max, 'saturated_s': int(sat), 'file': self.path.name}
