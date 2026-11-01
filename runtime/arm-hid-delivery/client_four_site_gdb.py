"""Client-side four-site HID transport diagnostic for the app under the HID transport-refusal host.

Root plan root-four-site-plan.json (17b8881b). GDB is the own ancestor of the unchanged DisplayHost
argv and follows stage one -> provider -> app exec of the pinned mldr; the provider is detached
unchanged. Positive same-run lane anchors arm in sequence, each only after this process's live
mapping and code32 validate (calibrated by hw-marker-20261101T043557Z-e8a7b3):

  checkpoint 1  mldr start_thread (ELF base from this process's maps); there the app Mach-O is
                mapped and its actual slide is read.
  checkpoint 2  the app's LC_MAIN entry at that slide; dyld has bound the closure, so BoardServices
                and BackBoardServices must be mapped (exact path, device/inode, r-xp range, offset 0,
                file SHA). A missing image is a named stage, never a guessed base.

Both checkpoints are deleted before the final four hardware sites are armed:

  BS+0x588c8   client_completed_named_endpoint  x0 endpoint, x19 MachName, x20 service, x21 instance,
               byte sp+0xf type, u32 endpoint+0x18 send name. HID only when x19/x20 equal the live
               BackBoardServices literal objects (base+0xb8d10 / base+0xbd1f0, ADRP+ADD grounded).
  BS+0x4e434   client_root_xpc_created  x0 xpc connection, x20 BS self, x24 endpoint, x23 wrapper.
               HID only when x24 is the matched HID endpoint.
  BS+0x53324   client_transport_error  x0 BS self, x1 error, w2 notYetLocked. HID only when x0 is the
               matched HID root self; x1 is classified against the live BS GOT slots.
  BKS+0x5b188  bks_invalidation_exit_call  w0 and a bounded 12-frame chain; the exit then proceeds.

Matched events are taken once per site; unmatched coverage is bounded per site; a global hit cap
disables every site. Only the listed registers and bounded bytes are read. No software
breakpoints, syscall catchpoints, inferior calls, target writes or signal-disposition changes.
Observation only: no activation, presentation or input claim; unrelated UIS traffic is not HID.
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
FRAMES, EXEC_CAP, COVERAGE_CAP, GLOBAL_HIT_CAP = 12, 3, 6, 64
FRESH = not any((RUN / p).exists() for p in ('client-four-site-events.jsonl', 'gdb-result.json'))
RESULT = {'kind': 'hid-client-four-site-diagnostic', 'diagnostic_only': True, 'plan_sha256': CONFIG['plan_sha256'],
          'ui_passed': False, 'actual_input': False, 'peer_acceptance_passed': False, 'stage': 'start',
          'software_code_breakpoints_requested': False, 'syscall_catchpoints_requested': False,
          'inferior_function_calls_requested': False, 'inferior_memory_writes_requested': False,
          'signal_disposition': 'all signals nostop noprint pass', 'exec_stops': [], 'lane_anchor': {},
          'armed': None, 'matched': {}, 'coverage': {}, 'site_hits': {}, 'other_stops': [], 'app_exit_code': None,
          'claim_scope': 'Client transport observation only; absence is scoped to the proven armed interval.'}


def emit(kind, **fields):
    row = dict(kind=kind, monotonic=time.monotonic(), **fields)
    with (RUN / 'client-four-site-events.jsonl').open('a') as out:
        out.write(json.dumps(row, sort_keys=True) + '\n')
    print('HID_CLIENT_FOUR_SITE ' + json.dumps(row, sort_keys=True), flush=True)


def command(text):
    print('HID_CLIENT_FOUR_SITE_GDB_COMMAND ' + text, flush=True)
    return gdb.execute(text, to_string=True)


def sha(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as source:
        for block in iter(lambda: source.read(1048576), b''):
            digest.update(block)
    return digest.hexdigest()


def reg(name):
    return int(gdb.selected_frame().read_register(name))


def maps(pid):
    return [line.split(None, 5) for line in Path('/proc/%d/maps' % pid).read_text().splitlines()]


def read(address, size, rows):
    for row in rows:
        lo, hi = (int(v, 16) for v in row[0].split('-'))
        if lo <= address and address + size <= hi and 'r' in row[1]:
            return bytes(gdb.selected_inferior().read_memory(address, size))
    return None


def resolve(address, rows):
    for row in rows:
        lo, hi = (int(v, 16) for v in row[0].split('-'))
        if lo <= address < hi:
            return {'address': hex(address), 'image': (row[5] if len(row) == 6 else '[anonymous]').rsplit('/', 1)[-1],
                    'offset': hex(address - lo + int(row[2], 16))}
    return {'address': hex(address), 'image': None}


def frame_chain(rows):
    chain = [dict(resolve(reg('pc'), rows), frame=0)]
    fp, seen = reg('x29'), set()
    while len(chain) < FRAMES and fp and fp not in seen and fp % 16 == 0:
        seen.add(fp)
        record = read(fp, 16, rows)
        if record is None:
            chain.append({'frame': len(chain), 'stop': 'frame record outside readable mapping', 'fp': hex(fp)})
            break
        previous, lr = int.from_bytes(record[:8], 'little'), int.from_bytes(record[8:], 'little')
        if not lr:
            break
        chain.append(dict(resolve(lr, rows), frame=len(chain)))
        if previous <= fp:
            break
        fp = previous
    return chain


def offset0(rows, path):
    first = [r for r in rows if len(r) == 6 and r[5] == path and int(r[2], 16) == 0]
    return int(first[0][0].split('-')[0], 16) if first else None


def executable_range(rows, path):
    return [tuple(int(v, 16) for v in r[0].split('-')) for r in rows if len(r) == 6 and r[5] == path and 'x' in r[1]]


def live_code(address, ranges, expected):
    if not any(lo <= address and address + 32 <= hi for lo, hi in ranges):
        return False
    return bytes(gdb.selected_inferior().read_memory(address, 32)).hex() == expected


def image_binding(rows, name):
    """Exact live mapping of a pinned framework image; returns its base or raises naming the image."""
    pin = CONFIG['images'][name]
    path = Path(pin['path'])
    st = path.stat()
    candidates = [r for r in rows if len(r) == 6 and r[5] == str(path) and 'x' in r[1]]
    if len(candidates) != 1:
        raise LookupError('image-not-mapped-at-app-entry:' + name)
    row = candidates[0]
    start, end = (int(v, 16) for v in row[0].split('-'))
    if row[1] != 'r-xp' or int(row[2], 16) != 0 or end - start != pin['text_size']:
        raise RuntimeError('mapping range/permissions/offset differs: ' + name)
    if tuple(int(v, 16) for v in row[3].split(':')) != (os.major(st.st_dev), os.minor(st.st_dev)) or int(row[4]) != st.st_ino:
        raise RuntimeError('device/inode differs: ' + name)
    if sha(path) != pin['sha256']:
        raise RuntimeError('file SHA differs: ' + name)
    return start, end


def hardware(address):
    point = gdb.Breakpoint('*' + hex(address), type=gdb.BP_HARDWARE_BREAKPOINT)
    if point.type != gdb.BP_HARDWARE_BREAKPOINT:
        raise RuntimeError('software breakpoint fallback refused')
    point.silent = True
    return point


def live_stop():
    inferior = gdb.selected_inferior()
    if not inferior.pid:
        return None
    thread = gdb.selected_thread()
    if thread is None or not thread.is_valid():
        RESULT['other_stops'].append({'kind': 'selected-thread-gone', 'pid': inferior.pid})
        return inferior.pid, None
    try:
        gdb.selected_frame().read_register('pc')
    except gdb.error as error:
        RESULT['other_stops'].append({'kind': 'registers-unavailable', 'error': str(error)})
        return inferior.pid, None
    return inferior.pid, thread


def on_exit(event):
    if hasattr(event, 'exit_code'):
        RESULT['app_exit_code'] = event.exit_code


def continue_to(address):
    """Continue until the single armed checkpoint stops; None if the app exits first."""
    for _ in range(8):
        command('continue')
        stop = live_stop()
        if stop is None:
            return None
        pid, thread = stop
        if thread is not None and reg('pc') == address:
            return pid, thread
        if thread is not None:
            RESULT['other_stops'].append({'kind': 'unexpected-pc-before-checkpoint', 'pc': hex(reg('pc'))})
    raise RuntimeError('checkpoint stop cap')


def main():
    if not FRESH or CONFIG['run_bound_seconds'] != 90:
        raise RuntimeError('unexpected or nonfresh bounded configuration')
    gdb.events.exited.connect(on_exit)
    mldr, app = CONFIG['mldr'], CONFIG['app']
    before = {p.number for p in (gdb.breakpoints() or [])}
    command('catch exec')
    catch = [p for p in gdb.breakpoints() if p.number not in before]
    if len(catch) != 1:
        raise RuntimeError('exec catchpoint not unique')
    catch = catch[0]
    RESULT['stage'] = 'exec'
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
        if exe != mldr['path'] or sha(exe) != mldr['sha256']:
            raise RuntimeError('exec did not reach the pinned mldr')
        if stop['argv1'] == app['path']:
            break
        if len(RESULT['exec_stops']) >= EXEC_CAP:
            raise RuntimeError('app exec not reached within the exec cap')
        command('continue')
    catch.delete()
    app_pid = gdb.selected_inferior().pid

    RESULT['stage'] = 'mldr-checkpoint-arm'
    rows = maps(app_pid)
    mldr_base = offset0(rows, mldr['path'])
    if mldr_base is None:
        raise RuntimeError('mldr load mapping absent at the app exec')
    cp1_address = mldr_base + mldr['start_thread_vaddr']
    if not live_code(cp1_address, executable_range(rows, mldr['path']), mldr['start_thread_code32']):
        raise RuntimeError('mldr start_thread live code32 differs at arming')
    cp1 = hardware(cp1_address)
    RESULT['lane_anchor']['mldr_start_thread'] = {'address': hex(cp1_address), 'mldr_base': hex(mldr_base), 'armed': True, 'hit': False}
    RESULT['stage'] = 'mldr-checkpoint-wait'
    stop = continue_to(cp1_address)
    if stop is None:
        RESULT['stage'] = 'exited-before-mldr-checkpoint'
        return
    rows = maps(app_pid)
    app_base = offset0(rows, app['path'])
    if app_base is None:
        raise RuntimeError('app Mach-O not mapped at mldr start_thread')
    slide = app_base - app['text_vmaddr']
    cp2_address = app['entry_vmaddr'] + slide
    RESULT['lane_anchor']['mldr_start_thread'].update(hit=True, lwp=stop[1].ptid[1], main_thread=stop[1].ptid[1] == app_pid,
        code32_live_matches=live_code(cp1_address, executable_range(rows, mldr['path']), mldr['start_thread_code32']),
        app_base=hex(app_base), app_slide=hex(slide))
    cp1.delete()

    RESULT['stage'] = 'app-entry-arm'
    if not live_code(cp2_address, executable_range(rows, app['path']), app['entry_code32']):
        raise RuntimeError('app LC_MAIN entry live code32 differs at arming')
    cp2 = hardware(cp2_address)
    RESULT['lane_anchor']['app_entry'] = {'address': hex(cp2_address), 'armed': True, 'hit': False}
    RESULT['stage'] = 'app-entry-wait'
    stop = continue_to(cp2_address)
    if stop is None:
        RESULT['stage'] = 'exited-before-app-entry'
        return
    rows = maps(app_pid)
    RESULT['lane_anchor']['app_entry'].update(hit=True, lwp=stop[1].ptid[1], main_thread=stop[1].ptid[1] == app_pid,
        code32_live_matches=live_code(cp2_address, executable_range(rows, app['path']), app['entry_code32']))
    cp2.delete()

    RESULT['stage'] = 'final-sites-validate'
    bases = {}
    for name in ('BoardServices', 'BackBoardServices'):
        try:
            bases[name] = image_binding(rows, name)
        except LookupError as missing:
            RESULT['stage'] = str(missing)
            RESULT['images_at_app_entry'] = {n: (hex(b[0]) if b else None) for n, b in bases.items()}
            return
    sites = {}
    for site in CONFIG['sites']:
        base, end = bases[site['image']]
        address = base + site['offset']
        if not live_code(address, [(base, end)], site['code32']):
            raise RuntimeError('live code32 differs at arming: ' + site['id'])
        sites[site['id']] = dict(site, address=address, range=(base, end))
    bks = bases['BackBoardServices'][0]
    bs = bases['BoardServices'][0]
    literal = {'machname': bks + CONFIG['literals']['machname_offset'], 'service': bks + CONFIG['literals']['service_offset']}
    points = {k: hardware(v['address']) for k, v in sites.items()}
    RESULT['armed'] = {'boundary': 'app LC_MAIN entry', 'bases': {n: hex(b[0]) for n, b in bases.items()},
                       'sites': {k: hex(v['address']) for k, v in sites.items()},
                       'literal_objects': {k: hex(v) for k, v in literal.items()}, 'checkpoints_deleted': True}
    emit('armed', **RESULT['armed'])

    hid_endpoint = hid_self = None
    seen = {k: 0 for k in points}
    hits = 0
    RESULT['stage'] = 'armed'
    while True:
        command('continue')
        stop = live_stop()
        if stop is None:
            RESULT['stage'] = 'app-exited-after-arming'
            return
        pid, thread = stop
        if thread is None:
            continue
        pc = reg('pc')
        label = next((k for k, v in sites.items() if v['address'] == pc and points[k].hit_count > seen[k]), None)
        if label is None:
            RESULT['other_stops'].append({'kind': 'unexpected-pc', 'pc': hex(pc)})
            continue
        seen[label] = points[label].hit_count
        hits += 1
        RESULT['site_hits'][label] = RESULT['site_hits'].get(label, 0) + 1
        rows = maps(pid)
        lwp = thread.ptid[1]
        event = {'site': label, 'lwp': lwp, 'main_thread': lwp == pid}
        matched = False
        if label == 'client_completed_named_endpoint':
            x0, x19, x20 = reg('x0'), reg('x19'), reg('x20')
            event.update(x0=hex(x0), x19=hex(x19), x20=hex(x20), x21=hex(reg('x21')), x22=hex(reg('x22')))
            raw = read(reg('sp') + 0xf, 1, rows)
            event['type_byte'] = raw[0] if raw is not None else None
            if x0:
                name = read(x0 + 0x18, 4, rows)
                event['endpoint_send_name'] = int.from_bytes(name, 'little') if name is not None else None
            matched = hid_endpoint is None and x19 == literal['machname'] and x20 == literal['service']
            if matched:
                hid_endpoint = x0
                chain = frame_chain(rows)
                event['frames'] = chain
                event['bks_factory_return_in_chain'] = any(f.get('image') == 'BackBoardServices' and
                    f.get('offset') == hex(CONFIG['bks_factory_return_offset']) for f in chain)
        elif label == 'client_root_xpc_created':
            x24 = reg('x24')
            event.update(x0=hex(reg('x0')), x20=hex(reg('x20')), x23=hex(reg('x23')), x24=hex(x24))
            matched = hid_endpoint is not None and hid_self is None and x24 == hid_endpoint
            if matched:
                hid_self = reg('x20')
        elif label == 'client_transport_error':
            x0, x1 = reg('x0'), reg('x1')
            event.update(x0=hex(x0), x1=hex(x1), w2=reg('x2') & 0xffffffff)
            matched = hid_self is not None and x0 == hid_self
            if matched:
                classes = {}
                for kind, offset in CONFIG['got'].items():
                    slot = read(bs + offset, 8, rows)
                    classes[kind] = slot is not None and int.from_bytes(slot, 'little') == x1
                event['error_class'] = [k for k, v in classes.items() if v] or ['unclassified']
                event['frames'] = frame_chain(rows)
        else:
            event.update(w0=reg('x0') & 0xffffffff, frames=frame_chain(rows))
            matched = True
        if matched:
            event['code32_live_matches'] = live_code(pc, [sites[label]['range']], sites[label]['code32'])
            RESULT['matched'][label] = event
            points[label].enabled = False
            emit('matched', **event)
        else:
            bucket = RESULT['coverage'].setdefault(label, [])
            if len(bucket) < COVERAGE_CAP:
                bucket.append(event)
        if hits >= GLOBAL_HIT_CAP:
            RESULT['global_hit_cap_reached'] = True
            for point in points.values():
                point.enabled = False


try:
    main()
except BaseException as error:
    RESULT.update(error=repr(error), traceback=traceback.format_exc()[-5000:])
finally:
    anchor = RESULT['lane_anchor']
    RESULT['armed_interval_proven'] = bool(RESULT['armed'] and anchor.get('app_entry', {}).get('hit')
                                           and anchor.get('app_entry', {}).get('code32_live_matches'))
    matched = RESULT['matched']
    RESULT['summary'] = {
        'hid_endpoint': matched.get('client_completed_named_endpoint', {}).get('type_byte'),
        'hid_root_created': 'client_root_xpc_created' in matched,
        'hid_error': matched.get('client_transport_error', {}).get('error_class'),
        'exit_w0': matched.get('bks_invalidation_exit_call', {}).get('w0'),
        'absence_scope': 'within proven armed interval (app entry to app exit)' if RESULT['armed_interval_proven']
                         else 'inconclusive: no proven armed interval'}
    if FRESH:
        (RUN / 'gdb-result.json').write_text(json.dumps(RESULT, indent=2) + '\n')
    print('HID_CLIENT_FOUR_SITE_RESULT ' + json.dumps(RESULT, sort_keys=True), flush=True)
