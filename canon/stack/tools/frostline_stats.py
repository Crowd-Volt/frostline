"""`frostline stats`: is it smooth, is it leaking, in one call (tooling lane, TOOLING-GAP-AUDIT row 8).

Why: 15 hand-written sampler scripts in a week, and a wrong fps figure reached release notes because a compositor
counter was read as the app's frame rate. This verb measures one window and names every rate by what it counts:

  app_fps     the APP's own frames. Only one source can say that today: the Metal layer's frame statistics (the interval
              between the app's presents), which the Metal layer writes in every launch (a device started before this kit, or with
              FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_FRAMESTATS=0, has none).
              No such lines in the window -> fps is null and `why` says which of the three reasons it is. Never estimated
              from the screen.
  display     what the SCREEN did: changed frames shown per second, and frames the compositor rendered per second. A still
              screen shows 0 whatever the app does; a compositor can render more or fewer frames than the app made.
  processes   memory (resident, at the end and the peak in the window) and CPU of every process of the device.
  app         the app's process: CPU, its main thread's CPU (a main thread near 100 % is a busy main thread), and the
              busiest threads.

Everything is per wall second; under `--time-scale N` the result also carries the time scale (app time runs N times slower).
Nothing here needs a debugger or a helper in the app: /proc, the display's present record, and the app's own log."""
import os
import re
import struct
import time

FRAMESTATS_RX = re.compile(rb'framestats mode=(\S+) frames=(\d+) interval_ms p50=([\d.]+) p90=([\d.]+) mean=([\d.]+) fps=([\d.]+)')
FRAMESTATS_ENV = 'FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_FRAMESTATS'
FRAMESTATS_WINDOW = 30          # presents per statistics line (a line every half second at 60 fps)
METAL_RX = re.compile(rb'FLIndiumMetal')
LOG_CAP = 8 << 20
_PRESENT = struct.Struct('<IIQQ')
_COMPOSED = struct.Struct('<IIQQQ')


def read_present(path):
    """the display's count of changed frames shown (FRAMES/display.present), or None: no record or a torn read"""
    try:
        with open(path, 'rb', buffering=0) as f:
            a = f.read(_PRESENT.size)
        magic, version, seq, count = _PRESENT.unpack(a)
        if (magic, version) != (0x52504c46, 1) or seq & 1:
            return None
        return count
    except (OSError, struct.error):
        return None


def read_composed(path):
    """the compositor's count of rendered frames, changed or not (display.present byte 64), or None on a kit without it"""
    try:
        with open(path, 'rb', buffering=0) as f:
            f.seek(64)
            a = f.read(_COMPOSED.size)
            f.seek(64)
            b = f.read(_COMPOSED.size)
        if len(a) != _COMPOSED.size or a != b:
            return None
        magic, version, seq, count, _ns = _COMPOSED.unpack(a)
        return count if (magic, version) == (0x4f434c46, 1) and not seq & 1 else None
    except (OSError, struct.error):
        return None


def _stable(read, path, tries=5, sleep=time.sleep):
    for _ in range(tries):
        v = read(path)
        if v is not None:
            return v
        sleep(0.002)
    return None


def proc_sample(pid, proc='/proc', threads=False):
    """{ticks, rss_kb, name, threads: {tid: (ticks, name)}} of one process, or None when it is gone"""
    d = os.path.join(proc, str(pid))
    try:
        with open(os.path.join(d, 'stat'), 'rb') as f:
            stat = f.read().decode('utf-8', 'replace')
        rest = stat[stat.rfind(')') + 2:].split()
        ticks = int(rest[11]) + int(rest[12])
        with open(os.path.join(d, 'statm')) as f:
            rss_kb = int(f.read().split()[1]) * (os.sysconf('SC_PAGE_SIZE') // 1024)
    except (OSError, ValueError, IndexError):
        return None
    out = {'ticks': ticks, 'rss_kb': rss_kb, 'comm': stat[stat.find('(') + 1:stat.rfind(')')], 'nthreads': 0}
    try:
        tids = os.listdir(os.path.join(d, 'task'))
        out['nthreads'] = len(tids)
    except OSError:
        tids = []
    if threads:
        th = {}
        for tid in tids:
            try:
                with open(os.path.join(d, 'task', tid, 'stat'), 'rb') as f:
                    s = f.read().decode('utf-8', 'replace')
                r = s[s.rfind(')') + 2:].split()
                th[int(tid)] = (int(r[11]) + int(r[12]), s[s.find('(') + 1:s.rfind(')')])
            except (OSError, ValueError, IndexError):
                continue
        out['threads'] = th
    return out


def proc_name(pid, comm, proc='/proc'):
    """a readable name: the program the loader runs (every device process is named after the loader), else the kernel's name"""
    try:
        with open(os.path.join(proc, str(pid), 'cmdline'), 'rb') as f:
            words = [w.decode('utf-8', 'replace') for w in f.read(8192).split(b'\0') if w]
    except OSError:
        return comm
    for w in words:
        base = os.path.basename(w.rstrip('/'))
        if base and base not in ('mldr', 'mldr32', comm) and not w.startswith('-'):
            return base[:60]
    return comm


def framestats(log_path, start, end=None):
    """the Metal layer's frame statistics lines written to the app's log between byte START and END.
    -> {'fps', 'frames', 'lines', 'interval_ms_p50', 'interval_ms_p90', 'metal_seen'} (fps None when there is no line)"""
    try:
        with open(log_path, 'rb') as f:
            f.seek(max(0, start))
            data = f.read(LOG_CAP if end is None else max(0, min(LOG_CAP, end - start)))
    except OSError:
        return {'fps': None, 'frames': 0, 'lines': 0, 'metal_seen': False, 'log': False}
    rows = [(int(m.group(2)), float(m.group(3)), float(m.group(4)), float(m.group(5))) for m in FRAMESTATS_RX.finditer(data)]
    frames = sum(r[0] for r in rows)
    total_ms = sum(r[0] * r[3] for r in rows)
    out = {'fps': round(1000.0 * frames / total_ms, 1) if total_ms > 0 else None, 'frames': frames, 'lines': len(rows),
           'metal_seen': bool(METAL_RX.search(data)), 'log': True}
    if rows:
        out['interval_ms_p50'] = sorted(r[1] for r in rows)[len(rows) // 2]
        out['interval_ms_p90'] = max(r[2] for r in rows)
    return out


def app_fps(win, earlier, enabled, seconds, app_name='NAME'):
    """the app_fps object. win = framestats() of the window, earlier = framestats() of the log before it, enabled = whether
    this session was started with frame statistics"""
    base = {'source': 'the Metal layer\'s frame statistics (interval between the app\'s own presents)'}
    if win.get('fps') is not None:
        return dict(base, fps=win['fps'], frames=win['frames'], interval_ms_p50=win.get('interval_ms_p50'),
                    interval_ms_p90_worst=win.get('interval_ms_p90'), statistics_lines=win['lines'])
    how = 'frostline down; frostline up %s; frostline stats --seconds %g' % (app_name, seconds)
    metal = earlier.get('metal_seen') or win.get('metal_seen')
    if enabled and not metal and not earlier.get('lines'):
        return dict(base, fps=None, why='frame statistics are on, but this app has not drawn with Metal (no Metal layer line in its '
                    'log): a UIKit / SwiftUI app has no frame counter here. display.screen_changes_per_s below is what the screen '
                    'showed, not the app\'s frame rate',
                    how='frostline record --motion DIR, then frostline motion stutter DIR   (the app\'s display-link rate)')
    if enabled or earlier.get('lines'):
        return dict(base, fps=None, why='frame statistics are on, but the app presented fewer than %d Metal frames in these %g s '
                    '(under %.1f a second): a still or very slow scene' % (FRAMESTATS_WINDOW, seconds, FRAMESTATS_WINDOW / max(seconds, 0.001)),
                    how='frostline stats --seconds %g   (a longer window), or move the scene' % max(30, seconds * 4))
    if metal:
        return dict(base, fps=None, why='this app draws with Metal, but this device was started without frame statistics (an older kit, or '
                    'FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_FRAMESTATS=0)', how=how)
    return dict(base, fps=None, why='no Metal layer in this app\'s log: a UIKit / SwiftUI app has no frame counter here. '
                'display.screen_changes_per_s below is what the screen showed, not the app\'s frame rate',
                how='frostline record --motion DIR, then frostline motion stutter DIR   (the app\'s display-link rate)')


def rates(a, b, seconds):
    return None if a is None or b is None or b < a or seconds <= 0 else round((b - a) / seconds, 1)


def measure(session, pids, app_pid, seconds, frames_dir, log_path, enabled=False, proc='/proc', clock=time.time, sleep=time.sleep,
            step=1.0):
    """one window of SECONDS wall seconds over the device's processes PIDS (app_pid among them)"""
    hz = os.sysconf('SC_CLK_TCK') if hasattr(os, 'sysconf') else 100
    present = os.path.join(str(frames_dir), 'display.present')
    try:
        log0 = os.path.getsize(log_path) if log_path else 0
    except OSError:
        log0 = 0
    t0 = clock()
    p0, c0 = _stable(read_present, present, sleep=sleep), _stable(read_composed, present, sleep=sleep)
    first = {pid: proc_sample(pid, proc, threads=(pid == app_pid)) for pid in pids}
    peak = {pid: (s or {}).get('rss_kb', 0) for pid, s in first.items()}
    end = t0 + seconds
    while True:
        left = end - clock()
        if left <= 0:
            break
        sleep(min(step, left))
        for pid in pids:   # the peak between the two ends (a spike that is gone by the end still counts)
            s = proc_sample(pid, proc)
            if s:
                peak[pid] = max(peak[pid], s['rss_kb'])
    t1 = clock()
    wall = max(t1 - t0, 1e-6)
    p1, c1 = _stable(read_present, present, sleep=sleep), _stable(read_composed, present, sleep=sleep)
    rows, gone = [], []
    app = None
    for pid in pids:
        a, b = first.get(pid), proc_sample(pid, proc, threads=(pid == app_pid))
        if not a or not b:
            gone.append(pid)
            continue
        row = {'pid': pid, 'name': proc_name(pid, b['comm'], proc), 'rss_mb': round(b['rss_kb'] / 1024.0, 1),
               'rss_peak_mb': round(max(peak[pid], b['rss_kb']) / 1024.0, 1), 'rss_change_mb': round((b['rss_kb'] - a['rss_kb']) / 1024.0, 1),
               'cpu_pct': round(100.0 * (b['ticks'] - a['ticks']) / hz / wall, 1), 'threads': b['nthreads']}
        rows.append(row)
        if pid == app_pid:
            th = []
            for tid, (ticks, name) in (b.get('threads') or {}).items():
                before = (a.get('threads') or {}).get(tid)
                if before:
                    # the runtime's threads carry the loader's name: say 'main' for the first one, the name only when it is one
                    label = 'main' if tid == pid else name if name != b['comm'] else 'thread %d' % tid
                    th.append({'tid': tid, 'name': label, 'cpu_pct': round(100.0 * (ticks - before[0]) / hz / wall, 1)})
            th.sort(key=lambda x: -x['cpu_pct'])
            main = next((x for x in th if x['tid'] == pid), None)
            app = {'pid': pid, 'name': row['name'], 'cpu_pct': row['cpu_pct'], 'rss_mb': row['rss_mb'],
                   'main_thread_cpu_pct': main['cpu_pct'] if main else None,
                   'main_thread_note': 'the process\'s first thread (thread id = pid); 100 means it never waited in this window',
                   'busiest_threads': [x for x in th[:5] if x['cpu_pct'] > 0]}
    rows.sort(key=lambda r: -r['rss_mb'])
    win = framestats(log_path, log0) if log_path else {'fps': None, 'frames': 0, 'lines': 0, 'metal_seen': False}
    earlier = framestats(log_path, max(0, log0 - LOG_CAP), log0) if log_path else {'lines': 0, 'metal_seen': False}
    ts = int(((session.get('time_scale') or {}).get('n')) or 1)
    name = os.path.basename(str((session.get('app') or {}).get('source') or 'NAME').rstrip('/'))
    name = name[:-4] if name.endswith('.app') else name
    out = {'ok': True, 'seconds': round(wall, 2), 'time_scale': ts,
           'app_fps': app_fps(win, earlier, enabled, seconds, name or 'NAME'),
           'display': {'screen_changes_per_s': rates(p0, p1, wall), 'compositor_frames_per_s': rates(c0, c1, wall),
                       'screen_changes': None if p0 is None or p1 is None else p1 - p0,
                       'note': 'what the screen showed and what the compositor rendered: NOT the app\'s frame rate '
                               '(a still screen is 0 whatever the app does)'},
           'app': app, 'processes': rows, 'total_rss_mb': round(sum(r['rss_mb'] for r in rows), 1),
           'total_cpu_pct': round(sum(r['cpu_pct'] for r in rows), 1)}
    if ts != 1:
        out['time_note'] = 'rates are per wall second; the app\'s clock runs %d times slower (app-time rates are %d times these)' % (ts, ts)
    if gone:
        out['ended_in_window'] = gone
    if app is None:
        out['app_note'] = 'the app\'s process was not found (it exited, or the device has no app yet)'
    return out


def render(o):
    """readable lines for a terminal"""
    af, d = o['app_fps'], o['display']
    lines = ['%g s window%s' % (o['seconds'], '' if o.get('time_scale', 1) == 1 else ', time scale %d (rates per wall second)' % o['time_scale'])]
    if af.get('fps') is not None:
        lines.append('app frames     %.1f a second  (Metal layer, %d frames; interval p50 %.1f ms, worst p90 %.1f ms)'
                     % (af['fps'], af['frames'], af.get('interval_ms_p50') or 0, af.get('interval_ms_p90_worst') or 0))
    else:
        lines.append('app frames     not measured: %s' % af['why'])
        lines.append('               %s' % af['how'])
    lines.append('screen         %s changed frames a second shown, %s rendered by the compositor  (not the app\'s frame rate)'
                 % (d['screen_changes_per_s'], d['compositor_frames_per_s']))
    a = o.get('app')
    if a:
        lines.append('app process    %s  cpu %.1f %%, main thread %s %%, memory %.1f MB'
                     % (a['name'], a['cpu_pct'], a['main_thread_cpu_pct'], a['rss_mb']))
        for t in a['busiest_threads'][:3]:
            lines.append('                 thread %-24s %5.1f %%' % (t['name'][:24], t['cpu_pct']))
    lines.append('device         %d processes, %.1f MB, cpu %.1f %%' % (len(o['processes']), o['total_rss_mb'], o['total_cpu_pct']))
    for r in o['processes'][:8]:
        lines.append('  %-28s %8.1f MB (peak %.1f, %+.1f)  cpu %5.1f %%' % (r['name'][:28], r['rss_mb'], r['rss_peak_mb'], r['rss_change_mb'], r['cpu_pct']))
    if len(o['processes']) > 8:
        lines.append('  ... %d more (--json for all)' % (len(o['processes']) - 8))
    return lines
