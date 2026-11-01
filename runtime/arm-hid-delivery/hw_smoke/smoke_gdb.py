"""Hardware-breakpoint calibration driver for the owned smoke ELF (smoke.c).

Same GDB settings and arming as exit_origin_gdb.py: catch exec, follow the fork child through
stage2 and app execs, then arm ONE hardware breakpoint at the actual ELF symbol
hw_smoke_marker (load base from this process's maps + symbol value), with the live code32
validated against the file both at arming and at every hit. Records which LWPs stop there
(main thread vs new pthread) and w0. A stop whose selected thread no longer exists is
recorded and handled instead of reading registers from it.
"""
import hashlib
import json
from pathlib import Path
import time
import traceback

import gdb

RUN = Path.cwd()
CONFIG = json.loads((RUN / 'gdb-config.json').read_text())
EXEC_CAP, STOP_CAP = 3, 6
RESULT = {'kind': 'hid-exit-origin-hw-smoke', 'diagnostic_only': True, 'exec_stops': [], 'hits': [],
          'other_stops': [], 'exit_code': None, 'software_breakpoints_requested': False,
          'inferior_function_calls_requested': False, 'inferior_memory_writes_requested': False}


def command(text):
    print('HW_SMOKE_GDB_COMMAND ' + text, flush=True)
    return gdb.execute(text, to_string=True)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def on_exit(event):
    if hasattr(event, 'exit_code'):
        RESULT['exit_code'] = event.exit_code


def live_stop():
    """(pid, thread) for a stop with a live selected thread; None when the inferior is gone.
    A stop reported for a thread that has since exited is recorded, not read."""
    inferior = gdb.selected_inferior()
    if not inferior.pid:
        return None
    thread = gdb.selected_thread()
    if thread is None or not thread.is_valid():
        RESULT['other_stops'].append({'kind': 'selected-thread-gone', 'pid': inferior.pid,
                                      'threads': [list(t.ptid) for t in inferior.threads() if t.is_valid()]})
        return inferior.pid, None
    try:
        gdb.selected_frame().read_register('pc')
    except gdb.error as error:
        RESULT['other_stops'].append({'kind': 'registers-unavailable', 'pid': inferior.pid, 'error': str(error)})
        return inferior.pid, None
    return inferior.pid, thread


def marker_address(pid):
    exe = str(Path('/proc/%d/exe' % pid).resolve(strict=True))
    rows = [line.split(None, 5) for line in Path('/proc/%d/maps' % pid).read_text().splitlines()]
    first = [r for r in rows if len(r) == 6 and r[5] == exe and int(r[2], 16) == 0]
    if exe != CONFIG['executable'] or sha(exe) != CONFIG['sha256'] or not first:
        raise RuntimeError('exec identity or load mapping differs')
    base = int(first[0][0].split('-')[0], 16)
    address = base + CONFIG['marker_vaddr']
    text = [r for r in rows if len(r) == 6 and r[5] == exe and 'x' in r[1]]
    if not any(int(r[0].split('-')[0], 16) <= address < int(r[0].split('-')[1], 16) - 32 for r in text):
        raise RuntimeError('marker outside the executable mapping')
    return base, address


def code_matches(address):
    return bytes(gdb.selected_inferior().read_memory(address, 32)).hex() == CONFIG['code32']


def main():
    if CONFIG['run_bound_seconds'] > 20:
        raise RuntimeError('bound above 20 s')
    gdb.events.exited.connect(on_exit)
    before = {p.number for p in (gdb.breakpoints() or [])}
    command('catch exec')
    catch = [p for p in gdb.breakpoints() if p.number not in before]
    if len(catch) != 1:
        raise RuntimeError('exec catchpoint not unique')
    catch = catch[0]
    command('run')
    while True:
        pid = gdb.selected_inferior().pid
        if not pid:
            raise RuntimeError('exited before the app exec')
        argv = Path('/proc/%d/cmdline' % pid).read_bytes().split(b'\0')
        mode = argv[1].decode() if len(argv) > 1 else None
        RESULT['exec_stops'].append({'pid': pid, 'mode': mode, 'catch_hits': catch.hit_count})
        if mode == 'app':
            break
        if len(RESULT['exec_stops']) >= EXEC_CAP:
            raise RuntimeError('app exec not reached')
        command('continue')
    catch.enabled = False
    app = gdb.selected_inferior().pid
    base, address = marker_address(app)
    armed_code = code_matches(address)
    point = gdb.Breakpoint('*' + hex(address), type=gdb.BP_HARDWARE_BREAKPOINT)
    if point.type != gdb.BP_HARDWARE_BREAKPOINT:
        raise RuntimeError('software breakpoint fallback refused')
    point.silent = True
    RESULT['armed'] = {'app_pid': app, 'base': hex(base), 'address': hex(address), 'code32_at_arm': armed_code}
    for _ in range(STOP_CAP):
        command('continue')
        stop = live_stop()
        if stop is None:
            RESULT['status'] = 'app-exited'
            return
        pid, thread = stop
        if thread is None:
            continue
        pc = int(gdb.selected_frame().read_register('pc'))
        if pc != address:
            RESULT['other_stops'].append({'kind': 'unexpected-pc', 'pc': hex(pc), 'ptid': list(thread.ptid)})
            continue
        lwp = thread.ptid[1]
        RESULT['hits'].append({'lwp': lwp, 'main_thread': lwp == pid, 'w0': int(gdb.selected_frame().read_register('x0')) & 0xffffffff,
                               'code32_live_matches': code_matches(address), 'hit_count': point.hit_count})
    RESULT['status'] = 'stop-cap'


try:
    main()
except BaseException as error:
    RESULT.update(status='controller-error', error=repr(error), traceback=traceback.format_exc()[-3000:])
finally:
    hits = RESULT['hits']
    RESULT['main_thread_hit'] = any(h['main_thread'] and h['w0'] == 1 and h['code32_live_matches'] for h in hits)
    RESULT['new_thread_hit'] = any(not h['main_thread'] and h['w0'] == 2 and h['code32_live_matches'] for h in hits)
    RESULT['passed'] = (RESULT['main_thread_hit'] and RESULT['new_thread_hit'] and RESULT.get('status') == 'app-exited'
                        and RESULT['exit_code'] == 0 and bool(RESULT.get('armed', {}).get('code32_at_arm')))
    (RUN / 'gdb-result.json').write_text(json.dumps(RESULT, indent=2) + '\n')
    print('HW_SMOKE_RESULT ' + json.dumps(RESULT, sort_keys=True), flush=True)
