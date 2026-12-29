#!/usr/bin/env python3
"""Timeline + CPU monitor for one Frostline launch.

Read-only on the observed processes (perf_event_open only). Writes only its own
output directory. UI detection starts only after the app logs
evaluateJavaScript: an unknown (non-launcher/non-splash) frame that then stays
unchanged for 15 s ends the monitor.
"""
import hashlib
import json
import os
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


if __name__ == '__main__':
    from frostline_resident import protect_dumpability

    protect_dumpability()


def _resume_record():
    """go-device-worker r4 (DESIGN 9.2): the record the Go worker hands back when it execs this monitor again (same PID)."""
    if '--resume-fd' not in sys.argv:
        return None
    import frostline_resident as FR
    i = sys.argv.index('--resume-fd')
    rec = FR.read_sealed(int(sys.argv[i + 1]), sys.argv[i + 3], 'monitor-resume')
    del sys.argv[i:i + 4]
    if rec.get('handoff_fd') is not None:   # the worker refused our record: it comes back whole
        event = 'terminate' if rec.get('event') == 'terminate' else 'stay'   # a SIGTERM came while it refused
        rec = dict(FR.read_sealed(int(rec['handoff_fd']), rec['handoff_sha256'], 'monitor'), event=event, why=rec.get('why'))
    for fd in rec.get('keep_fds') or ():
        if fd != rec.get('stderr_fd'):
            try:
                os.close(fd)
            except OSError:
                pass
    print('frostline-resident: monitor resumed (%s%s)' % (rec.get('event'), ': ' + rec['why'] if rec.get('why') else ''),
          file=sys.stderr, flush=True)
    return rec


RESUME = _resume_record()
import frostline_config as FC   # noqa: E402
import frostline_watch as FW    # noqa: E402
ROOT = FC.resolve(export=False).state   # canon4.11 H13: one resolver
PREFIX = Path(sys.argv[1])
OUT = Path(sys.argv[2])
BOUND = float(sys.argv[3]) if len(sys.argv) > 3 and not sys.argv[3].startswith('--') else 600.0
OUT.mkdir(parents=True, exist_ok=True)
T0 = time.time()
if RESUME is None:   # a stop signals this monitor by the pid and pidfs inode it names here (an exec keeps both)
    import frostline_sessions as SS  # noqa: E402

    SS.write_identity(OUT)


if RESUME is not None:
    T0 = RESUME['state']['t0']
LOG = (OUT / 'timeline.jsonl').open('a')


class _Stop(Exception):
    pass


_stop = False
_waiting = False   # True only while the loop sleeps between passes: the one place a SIGTERM may cut in


def _on_term():
    """active density r2 review: SIGTERM no longer exits in the middle of a pass. It ends the loop at the next safe point (at once
    when the loop is only waiting); the final stderr drain and monitor-end below still run."""
    global _stop
    _stop = True
    if _waiting:
        raise _Stop


if OUT.name == 'run' and os.environ.get('FROSTLINE_DEVICE') != 'bgcache':
    signal.signal(signal.SIGTERM, lambda *_: _on_term())
    if RESUME is not None and RESUME.get('event') == 'terminate':   # SIGTERM reached the parked monitor
        _on_term()
if RESUME is not None:   # r4: a SIGTERM held across the exec back is delivered now, to the handler above
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})


def supervisor_gone() -> bool:
    """the process that started this run was killed (FROSTLINE_SUPERVISOR: its pid and pidfs inode; an exec keeps both). It ends its
    run itself and waits for that, so it is gone only when nothing did. A run nobody supervises, and a kernel that cannot tell two
    processes of one number apart (inode 0), are never judged."""
    pid, _, ino = os.environ.get('FROSTLINE_SUPERVISOR', '').partition(' ')
    if not (pid.isdigit() and ino.isdigit() and int(ino)):
        return False
    import frostline_sessions as SESSIONS
    return not SESSIONS.runs(int(pid), int(ino))


CLK = os.sysconf('SC_CLK_TCK')
BTIME = next(int(l.split()[1]) for l in open('/proc/stat') if l.startswith('btime '))
# canon4.2 H04: copy of lab 2's waitfix3 monitor.py (shared, unchanged) for the canon4.2 screen:
# FRAME_BYTES = 402 x 874 x 4 (frostline runtime/arm-display/screen_geometry.h); KNOWN gains the 402x874 splash frames.
def _resolve_frame_size():
    """device-sizes step 1: resolve (w, h) from FROSTLINE_SCREEN_PT, CANON3_VARIANT devicetype.<id>, or default 402x874."""
    env_pt = os.environ.get('FROSTLINE_SCREEN_PT', '')
    if ',' in env_pt:
        try:
            a, b = [int(v.strip()) for v in env_pt.split(',', 1)]
            if 200 <= a <= 2000 and 200 <= b <= 3000:
                return a, b
        except ValueError:
            pass
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import frostline_devices as DEV
        return DEV.screen_size({'variant': os.environ.get('CANON3_VARIANT') or ''})
    except Exception:
        return 402, 874


FRAME_W, FRAME_H = _resolve_frame_size()
FRAME_BYTES = FRAME_W * FRAME_H * 4
# canon4.11 H13: only the generic blank frame here; an app fixture (the lab's fixture app: run.sh FROSTLINE_FIXTURE)
# adds its launcher/splash frames (its MONITOR_KNOWN).
KNOWN = {'ff135e97aad8136253f1654eaded79f837404ac81719065c910e63faf8626c62': 'blank-402'}
FIXTURE = None
if os.environ.get('FROSTLINE_FIXTURE'):
    import importlib.util
    _spec = importlib.util.spec_from_file_location('frostline_fixture', os.environ['FROSTLINE_FIXTURE'])
    FIXTURE = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(FIXTURE)
    KNOWN.update(FIXTURE.MONITOR_KNOWN)
# lab 2 wave 1 (H11): FROSTLINE_UI_MARKER names the stderr marker that opens UI detection for apps without a JS
# evaluation (default: evaluateJavaScript, the script bundle's first evaluation). The P75 observer's milestone lines become markers "ms:<name>".
UI_MARKER = os.environ.get('FROSTLINE_UI_MARKER') or 'evaluateJavaScript'
MS_RX = __import__('re').compile(rb'frostline-milestone name=([a-z-]+)[ \n]')
# lab 4 L4-0129: what the monitor keeps of each new unique frame. Detection only needs the frame hashes (timeline rows), so the
# default keeps only the launch's first presentation for readiness. Before, every unique frame was saved raw
# (1.4 MB each, up to 200 per launch): MEASURED lab 4
# turn 33, 6-34 frames (8-48 MB) in a launch plus 20 s on its first screen, ~134 MB per scoreboard session in turn 32; read
# back by nothing but lab tools (c4stats: run it with FROSTLINE_MONITOR_FRAMES=raw).
# FROSTLINE_MONITOR_FRAMES=raw keeps the raw frame-NN.rgba files as before; png = frame-NN.png (zlib level 1, about 3-10% of raw).
FRAME_FILES = os.environ.get('FROSTLINE_MONITOR_FRAMES') or 'off'


def png_bytes(raw, width=None, height=None):
    from frostline_record import png
    return png(raw, width or FRAME_W, height or FRAME_H)


def keep_frame(idx, raw, width=None, height=None):
    if FRAME_FILES == 'raw':
        (OUT / ('frame-%02d.rgba' % idx)).write_bytes(raw)
    elif FRAME_FILES == 'png':
        (OUT / ('frame-%02d.png' % idx)).write_bytes(png_bytes(raw, width=width, height=height))
first_frame = None
MARKERS = {
    b'[RCTMultipartDataTask] GET http://127.0.0.1:18083': 'bundle-GET',
    b'evaluateJavaScript() with JS bundle': 'evaluateJavaScript',
    b'frostline-kit-row refused: ': 'kit-row',   # frostline_errors.KIT_ROW
}
TRACK_COMM = {'mldr', 'darlingserver', 'DisplayHost'}


def emit(**kw):
    kw['t'] = round(time.time() - T0, 3)
    kw['wall'] = round(time.time(), 4)
    LOG.write(json.dumps(kw, sort_keys=True) + '\n')
    LOG.flush()


def read_stat(pid):
    try:
        raw = Path('/proc/%d/stat' % pid).read_text()
    except OSError:
        return None
    rest = raw.rsplit(')', 1)[-1].split()
    try:
        cmdline = Path('/proc/%d/cmdline' % pid).read_bytes().replace(b'\0', b' ').decode('latin-1')[:300]
    except OSError:
        cmdline = ''
    return {'comm': raw.split('(', 1)[1].rsplit(')', 1)[0],
            'state': rest[0], 'utime': int(rest[11]), 'stime': int(rest[12]),
            'start': BTIME + int(rest[19]) / CLK, 'cmdline': cmdline}


# lab 4 L4-0242: which processes are this launch's own. Before, every mldr/darlingserver/DisplayHost on the box was tracked, so
# with N devices each monitor followed (and wrote a cpu row every second for) every device's processes: O(N^2) work, and other
# devices' processes in this run's timeline and doctor (MEASURED lab 4 t80 d3: other members' exec tools in its timeline). Own =
# the command line names this PREFIX (darlingserver, DisplayHost, the prefix's daemons), or the process is in one of the systemd
# units this launch named in RUN/launch.stdout (the app unit, observer units): the app and daemons run from shared paths.
YOUNG_S = 3.0   # a process this young may still exec into mldr: its comm is read again (fork + exec keeps the pid)


def launch_units():
    """its own app unit (FROSTLINE_LAUNCH_UNIT, as the supervisor or run.sh named it) and the observer units
    launch.stdout names, read as the app's stderr.log is"""
    f = _open_guest_stderr(str(OUT / 'launch.stdout'))
    if f is None:
        return set()
    with f:
        text = f.read(64 << 10).decode(errors='replace')
    own = os.environ.get('FROSTLINE_LAUNCH_UNIT')
    units = {own} if own else set()   # run.sh names it before this starts (SEC-2703 N-6): launch.stdout is the device's to write
    for line in text.splitlines():
        f = line.split()
        if len(f) >= 2 and f[0] in ('OBSERVER', 'OWNED_PORTRAIT_FRAME_OBSERVER'):
            units.add(('ios-linux-obs-' if f[0] == 'OBSERVER' else 'ios-linux-opobs85-') + f[1].rstrip('/').rsplit('/', 1)[-1])
    return units


class Scanner:
    """lab 4 L4-0242: new tracked processes of this launch since the last call. Each pid's comm is read once (again while it is
    younger than YOUNG_S), ownership is decided once the launch's units are known; a full re-read every 10 s."""
    def __init__(self):
        self.ignore = {}   # pid -> True (decided: not ours) | start epoch (comm not tracked yet, young)
        self.units = set()
        self.t_units = 0.0
        self.t_full = time.monotonic()

    def owned(self, pid, st):
        if str(PREFIX) in st['cmdline']:
            return True
        if not self.units:
            return None   # undecided: the launch has not named its unit yet
        try:
            cg = Path('/proc/%d/cgroup' % pid).read_text()
        except OSError:
            return False
        return any(('/' + u + '.') in cg or cg.rstrip().endswith('/' + u) for u in self.units)

    def scan(self):
        now = time.monotonic()
        if now - self.t_full > 60:
            self.ignore.clear(); self.t_full = now
        if not self.units and now - self.t_units > 0.5:
            self.t_units = now
            self.units = launch_units()
        found = {}
        try:
            names = os.listdir('/proc')
        except OSError:
            return found
        live = set()
        wall_now = time.time()
        for name in names:
            if not name.isdigit():
                continue
            pid = int(name)
            live.add(pid)
            if pid in seen:
                continue
            ig = self.ignore.get(pid)
            if ig is True or (ig is not None and wall_now - ig > YOUNG_S):
                continue
            try:
                comm = Path('/proc/%d/comm' % pid).read_text().strip()
            except OSError:
                continue
            if comm not in TRACK_COMM:
                try:
                    start_t = os.lstat('/proc/%d' % pid).st_ctime
                except OSError:
                    continue
                self.ignore[pid] = True if wall_now - start_t > YOUNG_S else start_t
                continue
            st = read_stat(pid)
            if not st:
                continue
            own = self.owned(pid, st)
            if own:
                found[pid] = st
            elif own is False:
                self.ignore[pid] = True
        for pid in [p for p in self.ignore if p not in live]:
            del self.ignore[pid]
        return found


scanner = Scanner()


seen = {}
cpu_last = {}
frame_last = None
unique_frames = {}
markers_seen = set()
eval_at = None
ui_first = None
ui_first_hash = None
# canon4.3 H05: sha256 of rows >= 64 of the known 402x874 frames (computed from the c4.2 monitor frames whose full hash
# is in KNOWN). The status bar (P56) draws over rows 0..61 of the splash, so those frames are matched on their body.
BODY_ROWS = 64
KNOWN_BODY = {'24e318e0037a34a18af5ef4efdb342466d4f9fed11d42b28d7fbbfeba296a9aa': 'blank-402'}
if FIXTURE is not None:
    KNOWN_BODY.update(FIXTURE.MONITOR_KNOWN_BODY)


def known_name(digest, raw):
    return KNOWN.get(digest) or (KNOWN_BODY.get(hashlib.sha256(raw[BODY_ROWS * FRAME_W * 4:]).hexdigest()) if FRAME_W == 402 else None)


def _open_guest_stderr(path: str):  # noqa: ANN202 - returns a binary file object or None; ty infers it from the body
    """Open the app's own stderr.log for the monitor, refusing a guest symlink (O_NOFOLLOW) and never blocking on a guest
    FIFO (O_NONBLOCK); a regular file only. Returns a binary file object (whose .name is `path`, which the resume state
    persists as stderr_path) or None. Self-contained: the monitor runs on the device without pulling frostline_runs'
    imports into its hot loop."""
    import stat as _stat

    def _opener(p: str, flags: int) -> int:
        return os.open(p, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        f = open(path, 'rb', opener=_opener)   # name stays the path (fdopen would make .name the fd number)
    except OSError:
        return None
    try:
        st = os.fstat(f.fileno())
        if not _stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.stat(os.path.dirname(path) or '.').st_uid:   # as adapters/guest
            f.close()
            return None
    except OSError:
        f.close()
        return None
    return f
stderr = None


def own_stderr():
    """lab 4 L4-0101: this launch's own controller -> app.stdout (first line) -> the native run's stderr.log, or None. The controller
    is the one of the unit the supervisor named (FROSTLINE_LAUNCH_UNIT), read through its descriptor, never the
    one RUN/launch.stdout names: launch.stdout must name that one or none (frostline_launch.stdout_names_controller)"""
    import frostline_launch as FLA
    state, unit = FLA.state_root(), os.environ.get('FROSTLINE_LAUNCH_UNIT')
    f = _open_guest_stderr(str(OUT / 'launch.stdout'))   # the launcher's word, only checked against the derived path
    if f is not None:
        with f:
            said = f.read(64 << 10).decode(errors='replace')
        if not FLA.stdout_names_controller(said, state, unit):
            return None
    raw = FLA.read_controller(state, unit, 'app.stdout')
    try:
        run = Path(raw.decode(errors='replace').splitlines()[0].strip()) if raw else None
        cand = run / 'stderr.log' if run else None
        return cand if cand and cand.is_file() else None
    except (OSError, IndexError, ValueError):
        return None
stderr_offset = 0
stderr_own = False   # canon4.19 r1
pending = b''
diag_total = 0
reply_total = 0
count_pending = b''
# A guest writes stderr.log as it likes (a sparse or flooded file): one pass reads at most STDERR_PASS_MAX of it, and an
# unended line is counted by its first LINE_MAX bytes, so the monitor's memory never follows the file's size.
STDERR_PASS_MAX, LINE_MAX, FINAL_PASSES = 8 << 20, 64 << 10, 32
last_cpu = 0.0
last_scan = 0.0
last_full_frame = 0.0
last_change = time.monotonic()   # a frame change or a new process: the loop stays at its fast period for ACTIVE_S. Not new
# stderr: its watch wakes the loop anyway, and an idle device logs about two diagnostic lines a second (it never rested)
frame_key = None
reason = 'bound'
# lab 4 L4-0242 (idle devices) + tooling r32: after the first UI frame and ACTIVE_S without a change, sleep IDLE_SLEEP_S
# (waking immediately via frostline_watch.PathWatch on OUT/release or stderr writes, poll()-based), scan /proc every
# IDLE_SCAN_S, and read the 1.4 MB framebuffer when DisplayHost's present record (FRAMES/display.present) changed,
# when display.rgba's stat changed (independent signal), or every PRESENT_FALLBACK_S (<= 2 s so late frames / visual
# failures are never missed even if display.present freezes). Before the first UI everything is at the fast 0.08 s cadence.
SCAN_S, IDLE_SCAN_S, FULL_FRAME_S, PRESENT_FALLBACK_S, CPU_IDLE_S, CPU_FAST_S, ACTIVE_S, IDLE_SLEEP_S = (
    1.0, 5.0, 1.0, 2.0, 5.0, 60.0, 5.0, 1.0)
PRESENT = PREFIX / 'frames/display.present'
MAX_FRAME_BYTES = 2000 * 3000 * 4   # the largest size frostline_devices accepts
FRESH_EVERY_S = 0.5   # active-density r7: before the first UI frame, at most this often one render of the current tree is asked for
last_fresh = 0.0
# active density r2: after the first UI frame, one loop pass per LOOP_MIN_S at most. Every write to the run's stderr.log wakes
# the watch (IN_MODIFY), and DisplayHost and the app write many short lines while a device animates: MEASURED (a parity lab,
# 4.37.11 + #1169/#1170, strace -c of a device's monitor over 4 Server List/Close tap pairs, 14 s): 2,198 polls, 12,428 reads,
# 2,354 timeline writes (a bootstrap-count row per stderr chunk), ~0.11 core of the device's tap budget. Each pass still
# reads everything written since the last one, so no line, marker or frame change is lost; they are seen up to LOOP_MIN_S
# later. Before the first UI (marker and first-frame detection) nothing changes. FROSTLINE_MONITOR_MIN_PERIOD_S=0: every wake.


def _loop_min_s(raw, default=0.08):
    """The wake floor from FROSTLINE_MONITOR_MIN_PERIOD_S: a finite number of seconds, 0..1 (more is clamped to 1). Anything else
    (unset, empty, text, nan, inf, negative) is the default: a typo must never stop the monitor before the first UI frame."""
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return default
    if v != v or v in (float('inf'), float('-inf')) or v < 0:
        return default
    return min(1.0, v)


LOOP_MIN_S = _loop_min_s(os.environ.get('FROSTLINE_MONITOR_MIN_PERIOD_S'))
_present_fd = None
_present_ino = None
_rgba_sig = None
_WATCH = FW.PathWatch([(OUT, FW.IN_CREATE | FW.IN_MOVED_TO)])


def _watch_stderr(path):
    _WATCH.set_path(1, path, FW.IN_MODIFY)


def _close_present():
    global _present_fd, _present_ino
    if _present_fd is not None:
        try:
            os.close(_present_fd)
        except OSError:
            pass
        _present_fd = None
        _present_ino = None


def rgba_sig(fp):
    try:
        st = os.stat(fp)
        return (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def read_frame(fp: Path) -> bytes:
    """the frame file's bytes, or b'' when it is missing, not a plain file or larger than any frame (never cut short)"""
    import frostline_runs as FRU
    raw = FRU.read_guest_file(fp, MAX_FRAME_BYTES + 1)   # beneath the state root: the guest can replace the prefix itself
    return b'' if len(raw) > MAX_FRAME_BYTES else raw


def present_key():
    """(seq, count) of the present record, or None (no record: older kits, the record not written yet)"""
    global _present_fd, _present_ino
    try:
        st = os.stat(PRESENT)
        if _present_fd is None or st.st_ino != _present_ino:
            _close_present()
            import frostline_runs as FRU
            _present_fd = FRU.open_guest_file(PRESENT)   # frames/ is the app's: the guest-file rules, as for the frame
            if _present_fd is None:
                raise OSError('not a plain guest file')
            _present_ino = os.fstat(_present_fd).st_ino
        b = os.pread(_present_fd, 24, 0)
    except OSError:
        _close_present()
        return None
    if len(b) < 24 or int.from_bytes(b[0:4], 'little') != 0x52504c46 or int.from_bytes(b[4:8], 'little') != 1:
        return None
    return b[8:24]


def drain_stderr() -> bool:
    """Read what the run's stderr.log gained since the last read (at most STDERR_PASS_MAX), count its complete lines and emit
    each marker first seen in it, in file order (the plain markers and the ms: milestones share one offset order). Called every
    pass and, after the loop ends, until nothing is left (at most FINAL_PASSES), so the last bytes written before the monitor's
    end are never left unread (active density r2 review). True when it read something."""
    global stderr_offset, pending, count_pending, diag_total, reply_total, eval_at
    if stderr is None:
        return False
    try:
        stderr.seek(stderr_offset)
        chunk = stderr.read(STDERR_PASS_MAX)
        stderr_offset = stderr.tell()
    except OSError:
        chunk = b''
    if not chunk:
        return False
    count_data = count_pending + chunk
    lines = count_data.split(b'\n')
    count_pending = lines.pop()[:LINE_MAX]
    diag_total += sum(b'bootstrap-reply ' in line and b'service=com.apple.diagnosticd ' in line for line in lines)
    reply_total += sum(b'bootstrap-reply ' in line for line in lines)
    emit(event='bootstrap-count', diagnosticd=diag_total, replies=reply_total, stderr_bytes=stderr_offset)
    data = pending + chunk
    found = []
    for marker, name in MARKERS.items():
        at = data.find(marker)
        if at >= 0:
            found.append((at, name))
    for m in MS_RX.finditer(data):
        found.append((m.start(), 'ms:' + m.group(1).decode()))
    for _at, name in sorted(found, key=lambda f: f[0]):   # stable: ties keep the plain-marker-first order
        if name not in markers_seen:
            markers_seen.add(name)
            if name == UI_MARKER and eval_at is None:
                eval_at = time.time()
            emit(event='marker', marker=name)
    pending = data[-4096:]
    return True


# go-device-worker r4 (DESIGN 9.2): once the first UI frame is seen and this launch's own stderr is open, the loop below
# goes on in the kit's Go worker (frostline-resident monitor, exec in place: same PID, same argv after its own, the
# timeline and stderr descriptors kept). It writes the same rows; the end, SIGTERM and any failure come back here with the
# whole state. Frame files, an app fixture or a missing worker: this loop stays in Python.
_PARK = {'refused': None}
_STATE_KEYS = ('seen', 'cpu_last', 'unique_frames', 'frame_last', 'markers_seen', 'eval_at', 'ui_first', 'ui_first_hash',
               'first_frame', 'stderr_offset', 'diag_total', 'reply_total', 'last_cpu', 'last_scan', 'last_full_frame',
               'last_change', 'reason')


def _b64(b):
    import base64
    return base64.b64encode(b).decode()


def park_state():
    g = globals()
    st = {k: g[k] for k in _STATE_KEYS}
    st.update(t0=T0, bound=BOUND, prefix=str(PREFIX), out=str(OUT), stderr_path=stderr.name,
              seen=[dict(v, pid=k) for k, v in seen.items()],
              cpu_last=[{'pid': k, 'utime': v['utime'], 'stime': v['stime']} for k, v in cpu_last.items()],
              ignore={str(k): (-1.0 if v is True else v) for k, v in scanner.ignore.items()},
              units=sorted(scanner.units), t_units=scanner.t_units, t_full=scanner.t_full,
              markers_seen=sorted(markers_seen), pending=_b64(pending), count_pending=_b64(count_pending),
              frame_key=frame_key.hex() if frame_key is not None else None,
              rgba_sig=list(_rgba_sig) if _rgba_sig is not None else None)
    return st


def park_restore(st):
    import base64
    g = globals()
    for k in _STATE_KEYS:
        g[k] = st[k]
    g['unique_frames'] = st['unique_frames'] or {}
    g['seen'] = {int(r['pid']): {k: v for k, v in r.items() if k != 'pid'} for r in st['seen'] or ()}
    g['cpu_last'] = {int(r['pid']): {'utime': r['utime'], 'stime': r['stime']} for r in st['cpu_last'] or ()}
    g['markers_seen'] = set(st['markers_seen'] or ())
    g['pending'] = base64.b64decode(st['pending'])
    g['count_pending'] = base64.b64decode(st['count_pending'])
    g['frame_key'] = bytes.fromhex(st['frame_key']) if st['frame_key'] is not None else None
    g['_rgba_sig'] = tuple(st['rgba_sig']) if st['rgba_sig'] is not None else None
    scanner.ignore = {int(k): (True if v == -1.0 else v) for k, v in (st['ignore'] or {}).items()}
    scanner.units, scanner.t_units, scanner.t_full = set(st['units'] or ()), st['t_units'], st['t_full']


def park():
    """exec the Go worker when the loop only follows the launch from here on; returns (with the reason logged once) when
    it cannot"""
    if _PARK['refused'] is not None or ui_first is None or eval_at is None or stderr is None or not stderr_own:
        return
    import frostline_resident as FR
    why = None
    if FRAME_FILES != 'off':
        why = 'frame files %s' % FRAME_FILES
    elif FIXTURE is not None:
        why = 'app fixture'
    elif ui_first_hash is None:
        why = 'no first UI hash'
    if why is None:
        try:
            log_fd, err_fd = LOG.fileno(), stderr.fileno()
            os.set_inheritable(log_fd, True)
            os.set_inheritable(err_fd, True)
            rec = {'state': park_state(), 'log_fd': log_fd, 'stderr_fd': err_fd, 'keep_fds': [log_fd, err_fd],
                   'sigterm_back': signal.getsignal(signal.SIGTERM) not in (signal.SIG_DFL, None),
                   'loop_min_s': float(globals().get('LOOP_MIN_S') or 0.0), 'clk': CLK, 'btime': BTIME,
                   'known': KNOWN, 'known_body': KNOWN_BODY, 'ms_rx': MS_RX.pattern.decode(),
                   'markers': [[k.hex(), v] for k, v in MARKERS.items()]}
            _close_present()
            resume = [sys.executable, '-B', str(Path(__file__).resolve()), *sys.argv[1:]]
            tools = os.environ.get('FROSTLINE_RESIDENT_DIR') if os.geteuid() != 0 else None
            why = FR.park('monitor', rec, resume, tools_dir=tools,
                          hold=(signal.SIGTERM,) if rec['sigterm_back'] else ())
        except (OSError, ValueError, TypeError) as error:
            why = str(error)
        for fd in (LOG.fileno(), stderr.fileno()):
            try:
                os.set_inheritable(fd, False)
            except OSError:
                pass
    _PARK['refused'] = why
    print('frostline-resident: monitor stays in Python: %s' % why, file=sys.stderr, flush=True)


if RESUME is None:
    emit(event='monitor-start', prefix=str(PREFIX), bound=BOUND, frame_files=FRAME_FILES)
    # canon4.7 H09: CLOCK_MONOTONIC <-> wall pair, so the runtime's mono_us= stamps (D38/D39/P72) map onto t.
    emit(event='clock-pair', mono=time.monotonic(), wall_now=time.time())
else:
    park_restore(RESUME['state'])
    stderr = os.fdopen(RESUME['stderr_fd'], 'rb')
    stderr_own = True
    _watch_stderr(RESUME['state']['stderr_path'])
    _PARK['refused'] = 'came back from the Go worker (%s)' % RESUME.get('event')

while not (RESUME is not None and RESUME.get('event') == 'end') and time.time() - T0 < BOUND and not _stop:
    _WATCH.drain()
    now = time.monotonic()
    idle = ui_first is not None and now - last_change > ACTIVE_S
    new = {}
    if ui_first is None or now - last_scan >= (IDLE_SCAN_S if idle else SCAN_S):
        last_scan = now
        new = scanner.scan()
    for pid, st in new.items():
        seen[pid] = st
        last_change = now
        emit(event='proc', pid=pid, comm=st['comm'], started_epoch=round(st['start'], 3),
             since_monitor_s=round(st['start'] - T0, 3), cmdline=st['cmdline'])
    if now - last_cpu >= (CPU_IDLE_S if ui_first is not None and time.time() - ui_first > CPU_FAST_S else 1.0):
        last_cpu = now
        for pid in list(seen):
            cur = read_stat(pid)
            if not cur:
                continue
            prev = cpu_last.get(pid)
            if prev:
                du = (cur['utime'] - prev['utime']) / CLK
                ds = (cur['stime'] - prev['stime']) / CLK
                emit(event='cpu', pid=pid, comm=cur['comm'], user=round(du, 3), sys=round(ds, 3),
                     state=cur['state'])
            cpu_last[pid] = cur
    fp = PREFIX / 'frames/display.rgba'
    raw = b''
    key = present_key() if ui_first is not None else None
    cur_rgba_sig = rgba_sig(fp) if ui_first is not None else None
    releasing = bool(ui_first and (OUT / 'release').exists())
    fallback_s = PRESENT_FALLBACK_S if key is not None else FULL_FRAME_S
    if (key is None or key != frame_key or cur_rgba_sig != _rgba_sig
            or releasing or now - last_full_frame >= fallback_s):
        frame_key = key
        _rgba_sig = cur_rgba_sig
        last_full_frame = now
        if ui_first is None and now - last_fresh >= FRESH_EVERY_S:
            # active-density r7: DisplayHost draws no frame while nobody consumes pixels, and the first UI frame may come after a
            # splash it already drew (up --no-wait has no ReadyWatch asking for frames). Until that frame is found, ask for the
            # current tree twice a second; once found the monitor reads what other consumers make DisplayHost draw.
            last_fresh = now
            try:
                import frostline_demand as _DM
                _DM.fresh_frame(fp.parent, timeout=0.5)
            except (ImportError, OSError):
                pass
        try:
            raw = read_frame(fp)
        except OSError:
            raw = b''
    if raw and len(raw) != FRAME_BYTES:
        try:
            import frostline_devices as _DEV
            _ps = _DEV.read_present_size(fp.parent)
            if _ps and len(raw) == _ps[0] * _ps[1] * 4:
                FRAME_W, FRAME_H = _ps
                FRAME_BYTES = FRAME_W * FRAME_H * 4
        except Exception:
            pass
    if len(raw) == FRAME_BYTES:
        digest = hashlib.sha256(raw).hexdigest()
        if digest != frame_last:
            frame_last = digest
            last_change = now
            if digest not in unique_frames and len(unique_frames) < 200:
                idx = len(unique_frames)
                unique_frames[digest] = {'index': idx, 't': round(time.time() - T0, 3),
                                         'known': known_name(digest, raw)}
                keep_frame(idx, raw)
                emit(event='frame', index=idx, sha256=digest, known=known_name(digest, raw),
                     bytes=len(raw), after_eval=eval_at is not None)
            else:
                emit(event='frame-repeat', sha256=digest, known=known_name(digest, raw))
            if first_frame is None and not known_name(digest, raw):
                first_frame = time.time()
                # Preserve the launch's first presentation for readiness readers that attach later.
                baseline = OUT / 'first-presented.rgba'
                try:
                    staged = baseline.with_suffix('.tmp')
                    staged.write_bytes(raw)
                    staged.replace(baseline)
                except OSError:
                    pass   # readiness can use AX when recording the baseline is unavailable
                emit(event='first-frame', sha256=digest)
            if eval_at is not None and not known_name(digest, raw):
                if ui_first is None:
                    ui_first = time.time()
                    ui_first_hash = digest
                    emit(event='first-ui-frame', sha256=digest, since_eval=round(time.time() - eval_at, 3))
    if ui_first and (OUT / 'release').exists():
        reason = 'explicit-keepalive-release'
        break
    if supervisor_gone():
        reason = 'supervisor-gone'
        break
    if stderr is None:
        # lab 4 L4-0101: this launch's own native run first: RUN/launch.stdout (launch.py's output, RUN = OUT) names the
        # controller, whose app.stdout names the run (the supervisor's own_app_run). With concurrent devices "the newest
        # run since T0" is often another device's: a device running a script-driven app then never saw its evaluateJavaScript (no first UI
        # although home was drawn), and a generic app could open UI detection on another app's did-finish-launching.
        # A device (FROSTLINE_DEVICE) uses only its own run; solo falls back to the newest run as before.
        cand = own_stderr()
        if cand is not None:
            stderr = _open_guest_stderr(cand)
            if stderr is not None:
                stderr_own = True
                _watch_stderr(cand)
                emit(event='stderr-open', path=str(cand), own=True)
    elif not stderr_own:
        # canon4.19 r1: a run picked by the newest-run fallback below is provisional. MEASURED (valtools/c419/monrace.sh, and the
        # canon4.18 VMs r1/r4/r5): the background cache build's run, named within 2 s of this monitor's start while its own
        # launch.stdout did not exist yet, was adopted for good; that build was generating (empty stderr, then frozen), so this
        # launch never saw a marker (no first UI: Settings 240 s timeout, add's 400 s order recording). As soon as this launch
        # names its own run, switch to it and forget what the other run's lines said.
        cand = own_stderr()
        if cand is not None and str(cand) != stderr.name:
            new = _open_guest_stderr(cand)
            if new is not None:
                stderr.close()
                stderr = new
                stderr_own = True
                _watch_stderr(cand)
                stderr_offset = 0; pending = b''; count_pending = b''; diag_total = 0; reply_total = 0
                markers_seen.clear(); eval_at = None; ui_first = None; ui_first_hash = None
                emit(event='stderr-open', path=str(cand), own=True, switched=True)
    if stderr is None and not os.environ.get('FROSTLINE_DEVICE') and not (OUT / 'launch.stdout').is_file():
        # canon4.9 H11: the runner starts after this monitor (run.sh), so its run directory is named at or after T0. The old
        # T0 - 60 s window picked the previous launch's stderr when launches follow each other within a minute (down is
        # ~21 s now): c4.9-1 never saw evaluateJavaScript and reported no first UI although home was drawn.
        cutoff = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(T0 - 2))
        try:
            runs = [p for p in (ROOT / 'launch/r').iterdir()
                    if p.is_dir() and p.name[:16] >= cutoff]
        except OSError:
            runs = []
        if runs:
            newest = max(runs, key=lambda p: p.name)
            cand = newest / 'stderr.log'
            stderr = _open_guest_stderr(cand)   # None for a non-regular (guest symlink/FIFO) stderr.log
            if stderr is not None:
                _watch_stderr(cand)
                emit(event='stderr-open', path=str(cand))
    drain_stderr()
    wait_s = IDLE_SLEEP_S if ui_first is not None and now - last_change > ACTIVE_S else 0.08
    if not _stop:
        park()
    # active density r2: the wake floor and the sampling interval share one deadline. The interval is wait_s from the end of
    # this pass, as before the floor existed; the floor only holds the NEXT pass back until LOOP_MIN_S after this one began,
    # inside that same deadline, so a quiet active loop still passes every 0.08 s and an idle one every 1 s.
    deadline = time.monotonic() + wait_s
    _waiting = True
    try:
        if not _stop:
            if ui_first is not None and LOOP_MIN_S:
                rest = now + LOOP_MIN_S - time.monotonic()
                if rest > 0:
                    time.sleep(rest)
            left = max(0.0, deadline - time.monotonic())
            _WATCH.wait(armed_timeout=left, unarmed_timeout=min(left, 0.25))
    except _Stop:
        pass
    finally:
        _waiting = False

# Every byte written to stderr.log before this point is read, whichever way the loop ended (release, the bound, SIGTERM): the
# floor must not leave a late reply or milestone unread. What the run writes after this last read is not part of the timeline.
for _ in range(FINAL_PASSES):
    if not drain_stderr():
        break
if _stop:
    reason = 'terminated'
_close_present()
_WATCH.close()

emit(event='monitor-end', reason=reason, unique_frames=len(unique_frames),
     eval_seen=eval_at is not None, ui_hash=ui_first_hash,
     ui_before_ui_s=round(ui_first - eval_at, 3) if ui_first and eval_at else None)
