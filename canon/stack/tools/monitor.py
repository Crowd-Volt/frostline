#!/usr/bin/env python3
"""Timeline + CPU + perf monitor for one Frostline launch.

Read-only on the observed processes (perf_event_open only). Writes only its own
output directory. UI detection starts only after the app logs
evaluateJavaScript: an unknown (non-launcher/non-splash) frame that then stays
unchanged for 15 s ends the monitor.
"""
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import frostline_config as FC   # noqa: E402
ROOT = FC.resolve(export=False).state   # canon4.11 H13: one resolver
PREFIX = Path(sys.argv[1])
OUT = Path(sys.argv[2])
BOUND = float(sys.argv[3]) if len(sys.argv) > 3 else 600.0
OUT.mkdir(parents=True, exist_ok=True)
T0 = time.time()
LOG = (OUT / 'timeline.jsonl').open('a')
CLK = os.sysconf('SC_CLK_TCK')
BTIME = next(int(l.split()[1]) for l in open('/proc/stat') if l.startswith('btime '))
# canon4.2 H04: copy of /run/ios-linux-lab-1000/lab2-waitfix3/monitor.py (shared, unchanged) for the canon4.2 screen:
# FRAME_BYTES = 402 x 874 x 4 (frostline runtime/arm-display/screen_geometry.h); KNOWN gains the 402x874 splash frames.
FRAME_BYTES = 402 * 874 * 4
# canon4.11 H13: only the generic blank frame here; an app fixture (the lab DemoApp product: run.sh FROSTLINE_FIXTURE)
# adds its launcher/splash frames (stack/harness/demoapp.py MONITOR_KNOWN).
KNOWN = {'ff135e97aad8136253f1654eaded79f837404ac81719065c910e63faf8626c62': 'blank-402'}
FIXTURE = None
if os.environ.get('FROSTLINE_FIXTURE'):
    import importlib.util
    _spec = importlib.util.spec_from_file_location('frostline_fixture', os.environ['FROSTLINE_FIXTURE'])
    FIXTURE = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(FIXTURE)
    KNOWN.update(FIXTURE.MONITOR_KNOWN)
# lab 2 wave 1 (H11): FROSTLINE_UI_MARKER names the stderr marker that opens UI detection for apps without a JS
# evaluation (default: RN's evaluateJavaScript). The P75 observer's milestone lines become markers "ms:<name>".
UI_MARKER = os.environ.get('FROSTLINE_UI_MARKER') or 'evaluateJavaScript'
MS_RX = __import__('re').compile(rb'frostline-milestone name=([a-z-]+)[ \n]')
# lab 4 L4-0129: what the monitor keeps of each new unique frame. Detection only needs the frame hashes (timeline rows), so the
# default writes no frame files. Before, every unique frame was saved raw (1.4 MB each, up to 200 per launch): MEASURED lab 4
# turn 33, 6-34 frames (8-48 MB) in a launch plus 20 s on its first screen, ~134 MB per scoreboard session in turn 32; read
# back by nothing but valtools (arttl, c4stats: run them with monframes).
# Variant tokens (CANON3_VARIANT, from drive.py): monframes = the raw frame-NN.rgba files as before; monpng = frame-NN.png
# (zlib level 1, about 3-10% of raw). FROSTLINE_MONITOR_FRAMES=raw|png|off overrides the tokens.
_TOKENS = set((os.environ.get('CANON3_VARIANT') or '').split('+'))
FRAME_FILES = os.environ.get('FROSTLINE_MONITOR_FRAMES') or ('raw' if 'monframes' in _TOKENS else 'png' if 'monpng' in _TOKENS else 'off')


def png_bytes(raw, width=402, height=874):
    import struct
    import zlib
    row = width * 4
    rows = b''.join(b'\x00' + raw[y * row:(y + 1) * row] for y in range(height))

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(rows, 1)) + chunk(b'IEND', b''))


def keep_frame(idx, raw):
    if FRAME_FILES == 'raw':
        (OUT / ('frame-%02d.rgba' % idx)).write_bytes(raw)
    elif FRAME_FILES == 'png':
        (OUT / ('frame-%02d.png' % idx)).write_bytes(png_bytes(raw))
first_frame = None
MARKERS = {
    b'[RCTMultipartDataTask] GET http://127.0.0.1:18083': 'bundle-GET',
    b'evaluateJavaScript() with JS bundle': 'evaluateJavaScript',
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


def scan_tree():
    found = {}
    for name in os.listdir('/proc'):
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            comm = Path('/proc/%d/comm' % pid).read_text().strip()
        except OSError:
            continue
        if comm in TRACK_COMM:
            st = read_stat(pid)
            if st:
                found[pid] = st
    return found


seen = {}
cpu_last = {}
perf_started = set()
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
    return KNOWN.get(digest) or KNOWN_BODY.get(hashlib.sha256(raw[BODY_ROWS * 402 * 4:]).hexdigest())
stderr = None


def own_stderr():
    """lab 4 L4-0101: RUN/launch.stdout -> controller -> app.stdout (first line) -> the native run's stderr.log, or None"""
    try:
        m = __import__('re').search(r'"controller": "([^"]+)"', (OUT / 'launch.stdout').read_text(errors='replace'))
        run = Path((Path(m.group(1)) / 'app.stdout').read_text(errors='replace').splitlines()[0].strip())
        cand = run / 'stderr.log'
        return cand if cand.is_file() else None
    except (OSError, AttributeError, IndexError, ValueError):
        return None
stderr_offset = 0
stderr_own = False   # canon4.19 r1
pending = b''
diag_total = 0
reply_total = 0
count_pending = b''
last_cpu = 0.0
reason = 'bound'
emit(event='monitor-start', prefix=str(PREFIX), bound=BOUND, frame_files=FRAME_FILES)
# canon4.7 H09: CLOCK_MONOTONIC <-> wall pair, so the runtime's mono_us= stamps (D38/D39/P72) map onto t.
emit(event='clock-pair', mono=time.monotonic(), wall_now=time.time())

while time.time() - T0 < BOUND:
    now = time.monotonic()
    for pid, st in scan_tree().items():
        if pid in seen:
            continue
        seen[pid] = st
        emit(event='proc', pid=pid, comm=st['comm'], started_epoch=round(st['start'], 3),
             since_monitor_s=round(st['start'] - T0, 3), cmdline=st['cmdline'])
        if False:
            perf_started.add(pid)
            tag = 'mldr-%d' % pid if st['comm'] == 'mldr' else 'darlingserver-%d' % pid
            cmd = ['sudo', '-n', '/usr/bin/perf', 'record', '-g', '-F', '99',
                   '-o', str(OUT / ('perf-%s.data' % tag)), '-p', str(pid), '--', 'sleep', '420']
            with (OUT / ('perf-%s.spawn.log' % tag)).open('a') as lf:
                subprocess.Popen(cmd, stdout=lf, stderr=lf, start_new_session=True)
            emit(event='perf-start', comm=st['comm'], pid=pid, tag=tag)
    if now - last_cpu >= 1.0:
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
    try:
        raw = fp.read_bytes()
    except OSError:
        raw = b''
    if len(raw) == FRAME_BYTES:
        digest = hashlib.sha256(raw).hexdigest()
        if digest != frame_last:
            frame_last = digest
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
                emit(event='first-frame', sha256=digest)
            if eval_at is not None and not known_name(digest, raw):
                if ui_first is None:
                    ui_first = time.time()
                    ui_first_hash = digest
                    emit(event='first-ui-frame', sha256=digest, since_eval=round(time.time() - eval_at, 3))
    if ui_first and (OUT / 'release').exists():
        reason = 'explicit-keepalive-release'
        break
    if stderr is None:
        # lab 4 L4-0101: this launch's own native run first: RUN/launch.stdout (launch.py's output, RUN = OUT) names the
        # controller, whose app.stdout names the run (the supervisor's own_app_run). With concurrent devices "the newest
        # run since T0" is often another device's: a DemoApp device then never saw its evaluateJavaScript (no first UI
        # although home was drawn), and a generic app could open UI detection on another app's did-finish-launching.
        # A device (FROSTLINE_DEVICE) uses only its own run; solo falls back to the newest run as before.
        cand = own_stderr()
        if cand is not None:
            stderr = cand.open('rb')
            stderr_own = True
            emit(event='stderr-open', path=str(cand), own=True)
    elif not stderr_own:
        # canon4.19 r1: a run picked by the newest-run fallback below is provisional. MEASURED (valtools/c419/monrace.sh, and the
        # canon4.18 VMs r1/r4/r5): the background cache build's run, named within 2 s of this monitor's start while its own
        # launch.stdout did not exist yet, was adopted for good; that build was generating (empty stderr, then frozen), so this
        # launch never saw a marker (no first UI: Settings 240 s timeout, add's 400 s order recording). As soon as this launch
        # names its own run, switch to it and forget what the other run's lines said.
        cand = own_stderr()
        if cand is not None and str(cand) != stderr.name:
            stderr.close()
            stderr = cand.open('rb')
            stderr_own = True
            stderr_offset = 0; pending = b''; count_pending = b''; diag_total = 0; reply_total = 0
            markers_seen.clear(); eval_at = None; ui_first = None; ui_first_hash = None
            emit(event='stderr-open', path=str(cand), own=True, switched=True)
    if stderr is None and not os.environ.get('FROSTLINE_DEVICE') and not (OUT / 'launch.stdout').is_file():
        # canon4.9 H11: the runner starts after this monitor (run.sh), so its run directory is named at or after T0. The old
        # T0 - 60 s window picked the previous launch's stderr when launches follow each other within a minute (down is
        # ~21 s now): c4.9-1 never saw evaluateJavaScript and reported no first UI although home was drawn.
        cutoff = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(T0 - 2))
        try:
            runs = [p for p in (ROOT / 'demoapp-launch/r').iterdir()
                    if p.is_dir() and p.name[:16] >= cutoff]
        except OSError:
            runs = []
        if runs:
            newest = max(runs, key=lambda p: p.name)
            cand = newest / 'stderr.log'
            if cand.is_file():
                stderr = cand.open('rb')
                emit(event='stderr-open', path=str(cand))
    if stderr is not None:
        try:
            stderr.seek(stderr_offset)
            chunk = stderr.read()
            stderr_offset = stderr.tell()
        except OSError:
            chunk = b''
        if chunk:
            count_data = count_pending + chunk
            lines = count_data.split(b'\n')
            count_pending = lines.pop()
            diag_total += sum(b'bootstrap-reply ' in line and b'service=com.apple.diagnosticd ' in line for line in lines)
            reply_total += sum(b'bootstrap-reply ' in line for line in lines)
            emit(event='bootstrap-count', diagnosticd=diag_total, replies=reply_total, stderr_bytes=stderr_offset)
            data = pending + chunk
            for marker, name in MARKERS.items():
                if marker in data and name not in markers_seen:
                    markers_seen.add(name)
                    if name == UI_MARKER and eval_at is None:
                        eval_at = time.time()
                    emit(event='marker', marker=name)
            for m in MS_RX.finditer(data):
                name = 'ms:' + m.group(1).decode()
                if name not in markers_seen:
                    markers_seen.add(name)
                    if name == UI_MARKER and eval_at is None:
                        eval_at = time.time()
                    emit(event='marker', marker=name)
            pending = data[-4096:]
    time.sleep(0.08)

emit(event='monitor-end', reason=reason, unique_frames=len(unique_frames),
     eval_seen=eval_at is not None, ui_hash=ui_first_hash,
     ui_before_ui_s=round(ui_first - eval_at, 3) if ui_first and eval_at else None)
