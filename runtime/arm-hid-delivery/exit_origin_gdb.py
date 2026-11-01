"""Hardware-only exit-origin diagnostic for the app under the HID transport-refusal host.

Loaded by GDB as the own ancestor of the unchanged DisplayHost argv (run.py
--hid-exit-origin-trace). follow-fork child with detach-on-fork follows stage one -> the
provider stage-two exec -> the app exec; the provider is detached unchanged. At the app's
exec of the pinned mldr, two hardware breakpoints are armed in the pinned BackBoardServices
(3e8daebe) at the base observed in prior per-run maps; nothing counts until the live mapping
(exact path, device/inode, r-xp range, file offset 0), the file SHA and the live code32
validate at the stop:

  anchor  0x53554  -[BKSHIDEventDeliveryManager _initWithConnectionFactory:forTesting:] entry
                   (validation only: proves the mapping was live and the method entered)
  exit    0x5b188  bl _exit in _initWithConnectionFactory:forTesting: _block_invoke.93
                   ("delivery manager invalidated - backboardd must have unloaded, exiting")

At the exit site w0 and a bounded 12-frame x29 frame-record chain are captured (every read
inside one readable mapping, each return address resolved to its mapped image + offset).
No software breakpoints, syscall catchpoints, inferior calls, memory/register writes or
signal-disposition changes in the target: every signal passes through as delivered. A hit
proves this exit path only, not why the BoardServices handshake failed. A validated anchor
without an exit hit leaves other exit origins open; ptrace overhead can make absence
inconclusive.
"""
import hashlib
import json
import os
from pathlib import Path
import time
import traceback

import gdb

RUN = Path.cwd()
CONFIG = json.loads((RUN / 'gdb-config.json').read_text())
SITES = {'init-entry-anchor': 0x53554, 'invalidation-exit-call': 0x5b188}
CODE32 = {'init-entry-anchor': 'ffc303d1fa670aa9f85f0ba9f6570ca9f44f0da9fd7b0ea9fd830391f60303aa',
          'invalidation-exit-call': '448c0094f44fbea9fd7b01a9fd430091e80300d0086142f91f0500b101010054'}
IMAGE_SHA = '3e8daebef2f1dc470543210f9c4f60d71849da81afc03bc89abf37a0a891b5ab'
BASE, END = 0x65e000000, 0x65e0b0000
FRAMES = 12
EXEC_CAP = 3
STOP_CAP = 8
FRESH = not any((RUN / p).exists() for p in ('exit-origin-events.jsonl', 'gdb-result.json'))
COUNTS = dict.fromkeys(SITES, 0)
SEEN = dict.fromkeys(SITES, 0)
RESULT = {'kind': 'hid-exit-origin-hardware-diagnostic', 'diagnostic_only': True,
          'ui_passed': False, 'actual_input': False, 'peer_acceptance_passed': False,
          'inferior_function_calls_requested': False, 'inferior_memory_writes_requested': False,
          'software_code_breakpoints_requested': False, 'syscall_catchpoints_requested': False,
          'signal_disposition': 'all signals nostop noprint pass (genuine handlers and emulation unchanged)',
          'expected_base': hex(BASE), 'sites': {k: hex(v) for k, v in SITES.items()},
          'mapping_validated': False, 'exec_stops': [], 'observations': [], 'app_exit_code': None,
          'claim_scope': 'A hit proves this exit call only; it does not establish why the handshake failed.'}


def emit(kind, **fields):
    row = dict(kind=kind, monotonic=time.monotonic(), **fields)
    with (RUN / 'exit-origin-events.jsonl').open('a') as out:
        out.write(json.dumps(row, sort_keys=True) + '\n')
    print('HID_EXIT_ORIGIN ' + json.dumps(row, sort_keys=True), flush=True)


def command(text):
    print('HID_EXIT_ORIGIN_GDB_COMMAND ' + text, flush=True)
    return gdb.execute(text, to_string=True)


def sha(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for block in iter(lambda: source.read(1048576), b''):
            digest.update(block)
    return digest.hexdigest()


def reg(name):
    return int(gdb.selected_frame().read_register(name))


def maps():
    text = Path('/proc/%d/maps' % gdb.selected_inferior().pid).read_text()
    return text, [line.split(None, 5) for line in text.splitlines()]


def read(address, size, rows):
    """Bounded read entirely inside one readable mapping; never follows an unmapped pointer."""
    for row in rows:
        lo, hi = (int(v, 16) for v in row[0].split('-'))
        if lo <= address and address + size <= hi and 'r' in row[1]:
            return bytes(gdb.selected_inferior().read_memory(address, size))
    return None


def resolve(address, rows):
    for row in rows:
        lo, hi = (int(v, 16) for v in row[0].split('-'))
        if lo <= address < hi:
            name = row[5] if len(row) == 6 else '[anonymous]'
            return {'address': hex(address), 'image': name.rsplit('/', 1)[-1], 'perm': row[1],
                    'offset': hex(address - lo + int(row[2], 16))}
    return {'address': hex(address), 'image': None}


def binding(rows):
    """Exact live mapping, file and code32 of the pinned image; raises on any difference."""
    path = Path(CONFIG['backboardservices']['path'])
    st = path.stat()
    candidates = [r for r in rows if len(r) == 6 and r[5] == str(path) and 'x' in r[1]]
    if len(candidates) != 1:
        raise RuntimeError('expected one executable BackBoardServices mapping, found %d' % len(candidates))
    row = candidates[0]
    start, end = (int(v, 16) for v in row[0].split('-'))
    if (start, end, row[1], int(row[2], 16)) != (BASE, END, 'r-xp', 0):
        raise RuntimeError('BackBoardServices mapping differs: ' + ' '.join(row))
    if tuple(int(v, 16) for v in row[3].split(':')) != (os.major(st.st_dev), os.minor(st.st_dev)) or int(row[4]) != st.st_ino:
        raise RuntimeError('BackBoardServices device/inode differs')
    if sha(path) != IMAGE_SHA or CONFIG['backboardservices']['sha256'] != IMAGE_SHA:
        raise RuntimeError('BackBoardServices file SHA differs')
    code = {}
    with path.open('rb') as source:
        for label, offset in SITES.items():
            source.seek(offset)
            expected = source.read(32)
            live = bytes(gdb.selected_inferior().read_memory(BASE + offset, 32))
            if expected.hex() != CODE32[label] or live != expected:
                raise RuntimeError('file/live code32 differs at ' + label)
            code[label] = {'pc': hex(BASE + offset), 'code32_hex': live.hex()}
    RESULT['mapping_validated'] = True
    return {'mapping': row, 'sha256': IMAGE_SHA, 'sites': code}


def frame_chain(rows):
    """Frame 0 is pc; then up to 11 AArch64 frame records {fp, lr} from x29, bounded and checked."""
    chain = [dict(resolve(reg('pc'), rows), frame=0, source='pc')]
    fp, seen = reg('x29'), set()
    while len(chain) < FRAMES and fp and fp not in seen and fp % 16 == 0:
        seen.add(fp)
        record = read(fp, 16, rows)
        if record is None:
            chain.append({'frame': len(chain), 'stop': 'frame record outside readable mapping', 'fp': hex(fp)})
            break
        previous = int.from_bytes(record[:8], 'little')
        lr = int.from_bytes(record[8:], 'little')
        if not lr:
            break
        chain.append(dict(resolve(lr, rows), frame=len(chain), source='frame-record', fp=hex(fp)))
        if previous <= fp:
            break
        fp = previous
    return chain


def wait_provider():
    """Bounded wait (<=20 s) for the detached provider stage to finish its own teardown records."""
    path = Path(CONFIG['provider_stage_pid_file'])
    deadline = time.monotonic() + 20
    try:
        pid = int(path.read_text().strip())
    except (OSError, ValueError):
        return {'pid': None, 'note': 'provider stage pid file unreadable'}
    while time.monotonic() < deadline:
        try:
            state = Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()[0]
        except OSError:
            return {'pid': pid, 'exited': True}
        if state == 'Z':
            return {'pid': pid, 'exited': True, 'zombie': True}
        time.sleep(0.1)
    return {'pid': pid, 'exited': False, 'note': 'still running at bounded wait end'}


def live_stop():
    """(pid, thread) for a stop with a live selected thread; None once the app is gone. A stop
    reported for a thread that has since exited (ctl34: the leader LWP gone while the process
    was being torn down) is recorded instead of reading its registers."""
    inferior = gdb.selected_inferior()
    if not inferior.pid:
        return None
    thread = gdb.selected_thread()
    if thread is None or not thread.is_valid():
        RESULT.setdefault('stops_without_live_thread', []).append(
            {'kind': 'selected-thread-gone', 'pid': inferior.pid,
             'threads': [list(t.ptid) for t in inferior.threads() if t.is_valid()]})
        return inferior.pid, None
    try:
        gdb.selected_frame().read_register('pc')
    except gdb.error as error:
        RESULT.setdefault('stops_without_live_thread', []).append(
            {'kind': 'registers-unavailable', 'pid': inferior.pid, 'error': str(error)})
        return inferior.pid, None
    return inferior.pid, thread


def on_exit(event):
    if hasattr(event, 'exit_code'):
        RESULT['app_exit_code'] = event.exit_code


def main():
    if not FRESH or CONFIG['run_bound_seconds'] != 90:
        raise RuntimeError('unexpected or nonfresh bounded configuration')
    gdb.events.exited.connect(on_exit)
    before = {p.number for p in (gdb.breakpoints() or [])}
    command('catch exec')
    created = [p for p in gdb.breakpoints() if p.number not in before]
    if len(created) != 1:
        raise RuntimeError('exec catchpoint not unique')
    catch = created[0]
    command('run')
    while True:
        pid = gdb.selected_inferior().pid
        if not pid:
            raise RuntimeError('inferior exited before the app exec')
        exe = str(Path('/proc/%d/exe' % pid).resolve(strict=True))
        argv = Path('/proc/%d/cmdline' % pid).read_bytes().split(b'\0')
        stop = {'pid': pid, 'exe': exe, 'argv1': argv[1].decode('utf-8', 'replace') if len(argv) > 1 else None,
                'catch_hits': catch.hit_count}
        RESULT['exec_stops'].append(stop)
        if exe != CONFIG['mldr']['path'] or sha(exe) != CONFIG['mldr']['sha256']:
            raise RuntimeError('exec did not reach the pinned mldr')
        if stop['argv1'] == CONFIG['app_executable']:
            break
        if len(RESULT['exec_stops']) >= EXEC_CAP:
            raise RuntimeError('app exec not reached within the exec cap')
        command('continue')
    catch.enabled = False
    points = {}
    for label, offset in SITES.items():
        point = gdb.Breakpoint('*' + hex(BASE + offset), type=gdb.BP_HARDWARE_BREAKPOINT)
        if point.type != gdb.BP_HARDWARE_BREAKPOINT:
            raise RuntimeError('software breakpoint fallback refused')
        point.silent = True
        points[label] = point
    RESULT['hardware_breakpoints'] = {k: {'number': p.number, 'pc': hex(BASE + SITES[k])} for k, p in points.items()}
    emit('armed', app_pid=gdb.selected_inferior().pid, **RESULT['hardware_breakpoints'])
    for _ in range(STOP_CAP):
        command('continue')
        stop = live_stop()
        if stop is None:
            RESULT['status'] = 'app-exited'
            return
        if stop[1] is None:
            continue
        pc = reg('pc')
        hits = [k for k, p in points.items() if pc == BASE + SITES[k] and p.hit_count > SEEN[k]]
        if len(hits) != 1:
            RESULT.update(status='other-stop', stop_description=command('info program')[:1500])
            return
        label = hits[0]
        SEEN[label] = points[label].hit_count
        text, rows = maps()
        bound = binding(rows)
        COUNTS[label] += 1
        observation = {'site': label, 'count': COUNTS[label], 'ptid': list(gdb.selected_thread().ptid),
                       'registers': {n: hex(reg(n)) for n in ('pc', 'x29', 'x30', 'sp')}, 'binding': bound}
        if label == 'invalidation-exit-call':
            observation['w0'] = reg('x0') & 0xffffffff
            observation['frames'] = frame_chain(rows)
            (RUN / 'exit-site-maps.txt').write_text(text)
        else:
            observation['frames'] = frame_chain(rows)[:4]
        RESULT['observations'].append(observation)
        emit('site-hit', **observation)
        # Each site records once; the genuine exit then proceeds unchanged.
        points[label].enabled = False
    RESULT['status'] = 'stop-cap'


try:
    main()
except BaseException as error:
    RESULT.update(status='controller-error-or-interrupt', error=repr(error), traceback=traceback.format_exc()[-5000:])
finally:
    RESULT['counts'] = COUNTS
    exit_hit = COUNTS['invalidation-exit-call'] > 0
    RESULT['exit_origin'] = (
        'hit: BackBoardServices 0x5b188 bl _exit (delivery manager invalidation) with validated mapping/code'
        if exit_hit else
        'not hit within window after validated anchor; other exit origins remain open (ptrace overhead may affect timing)'
        if RESULT['mapping_validated'] else
        'inconclusive: no validated live mapping/code stop')
    try:
        if gdb.selected_inferior().pid:
            RESULT['final_stop_description'] = command('info program')[:1500]
    except BaseException as error:
        RESULT['final_capture_error'] = repr(error)
    RESULT['provider_after_app'] = wait_provider()
    if FRESH:
        (RUN / 'gdb-result.json').write_text(json.dumps(RESULT, indent=2) + '\n')
    print('HID_EXIT_ORIGIN_RESULT ' + json.dumps(RESULT, sort_keys=True), flush=True)
