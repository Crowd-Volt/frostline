#!/usr/bin/env python3
"""Root-run finite nonroot POSIX daemon; a listening socket grants no DNS/URLSession credit."""
import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import select
import signal
import stat
import subprocess
import sys
import time

ROOT = Path(os.environ.get('ARM_RUNTIME_OUTPUT_ROOT') or '/run/ios-linux-lab-1000')   # canon4.10 P100: an installed box's state root
GUARD_SHA = '5940a8fcdc28e8b5e67cdc4851eea06ef28dd3343681a58462a9382513e7690c'


def write_new(out, name, text):
    """SEC-H2: OUT/NAME as a new O_EXCL temp renamed over the name. The confined mdnsd can write OUT (--allow-output): a link or FIFO
    it put at either name is replaced, never written through."""
    tmp = out / ('.%s.%s.tmp' % (name, os.urandom(6).hex()))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    with open(fd, 'w') as f:
        f.write(text)
    os.replace(tmp, out / name)


def host_cpus():
    """canon4.11 P118 (fresh-VM K2): the CPU list for helper steps: FROSTLINE_APP_CPUS (run.sh exports launch.py's app set),
    else this process's allowed CPUs. Never a literal: a 4-CPU box has no CPU 4 or 5."""
    v = os.environ.get('FROSTLINE_APP_CPUS', '').strip()
    return v or ','.join(str(c) for c in sorted(os.sched_getaffinity(0)))

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _wait_child(child, timeout):
    """Block in the kernel (pidfd + poll, no 1024 fd limit) instead of CPython Popen.wait(timeout)'s 50 ms poll loop."""
    if child.poll() is not None:
        return child.returncode
    if hasattr(os, 'pidfd_open'):
        try:
            pfd = os.pidfd_open(child.pid)
        except OSError:
            pfd = None
        if pfd is not None:
            try:
                poller = select.poll()
                poller.register(pfd, select.POLLIN | select.POLLHUP | select.POLLERR)
                end = time.monotonic() + max(0.0, float(timeout))
                while True:
                    rem = end - time.monotonic()
                    if rem <= 0:
                        break
                    if poller.poll(max(1, int(rem * 1000.0))):
                        return child.wait()
            finally:
                os.close(pfd)
            if child.poll() is not None:
                return child.returncode
            raise subprocess.TimeoutExpired(child.args, timeout)
    return child.wait(timeout=timeout)


def owned(path):
    assert path.is_absolute() and path.is_relative_to(ROOT) and '..' not in path.parts
    for parent in (path, *path.parents):
        if parent.exists() or parent.is_symlink():
            assert parent.resolve() == parent and parent.stat().st_uid == os.getuid(), str(parent)
        if parent == ROOT:
            break


def preallocated_out_identity(path):
    """Exact private leaf only; no grant to its runs/ parent is needed."""
    owned(path)
    assert path.parent == ROOT / 'arm-dnssd/runs', 'preallocated daemon output outside exact runs leaf'
    s = path.lstat()
    assert s.st_mode == 0o40700 and s.st_uid == os.getuid(), 'daemon output must be a real owned private directory'
    return dict(device=s.st_dev, inode=s.st_ino, uid=s.st_uid, gid=s.st_gid, mode=s.st_mode)


def check_preallocated_out(path, expected, *, empty=True, finished=False):
    assert preallocated_out_identity(path) == expected, 'preallocated daemon output identity changed'
    if empty:
        assert not any(path.iterdir()), 'preallocated daemon output is not empty'
    else:
        allowed = {'stdout.log', 'stderr.log', 'ready.json'} | ({'result.json'} if finished else set())
        actual = {p.name for p in path.iterdir()}
        assert actual <= allowed and (not finished or actual == allowed), 'daemon output inventory changed'
        for p in path.iterdir():
            s = p.lstat()
            assert s.st_mode == 0o100600 and s.st_uid == os.getuid() and s.st_nlink == 1, 'daemon output file type, ownership, mode or alias changed'


def dns_input(path=Path('/etc/resolv.conf')):
    try:
        data = path.read_bytes()
    except OSError as error:   # a machine without one: the daemon runs without DNS servers, and the device has no internet names
        return {'path': str(path), 'missing': errno.errorcode.get(error.errno, 'unread'), 'edited': False}
    assert len(data) <= 65536
    return {'path': str(path), 'resolved_path': str(path.resolve()), 'sha256': hashlib.sha256(data).hexdigest(),
            'bytes': len(data), 'edited': False}


def multicast_listeners(port=5353, proc=Path('/proc')):
    result = []
    for name in ('udp', 'udp6'):
        path = proc / 'net' / name
        if path.exists():
            for line in path.read_text().splitlines()[1:]:
                fields = line.split()
                if len(fields) > 9 and int(fields[1].rsplit(':', 1)[1], 16) == port:
                    result.append({'table': name, 'local_address': fields[1], 'uid': fields[7], 'inode': fields[9]})
    return result


def describe_listener(x):
    """canon4.24: {'address', 'who'} for a /proc/net/udp(6) row: the local address in words, the owning user, and the process
    holding the socket inode when it is this uid's (another uid's /proc/PID/fd is not readable)."""
    import pwd, socket as _s
    host, port = x['local_address'].rsplit(':', 1)
    try:
        raw = bytes.fromhex(host)
        if len(raw) == 4:
            addr = _s.inet_ntop(_s.AF_INET, raw[::-1])
        else:
            addr = '[' + _s.inet_ntop(_s.AF_INET6, b''.join(raw[i:i + 4][::-1] for i in range(0, 16, 4))) + ']'
    except (ValueError, OSError):
        addr = host
    try:
        user = pwd.getpwuid(int(x['uid'])).pw_name
    except (KeyError, ValueError):
        user = 'uid %s' % x['uid']
    who = 'user %s' % user
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        try:
            for fd in os.listdir('/proc/%s/fd' % pid):
                if os.readlink('/proc/%s/fd/%s' % (pid, fd)) == 'socket:[%s]' % x['inode']:
                    who += ', pid %s %s' % (pid, Path('/proc/%s/comm' % pid).read_text().strip())
                    raise StopIteration
        except StopIteration:
            break
        except OSError:
            continue
    return {'address': '%s:%d' % (addr, int(port, 16)), 'who': who}


MDNSD_ARGV0 = re.compile(r'(?:/[^/\0]+)+/arm-dnssd/task7-dn-[0-9a-f]{8}/product/bin/mdnsd')


def frostline_mdnsd_daemons(proc=Path('/proc')):
    """-> (sockets, uids): the other Frostline DNS-SD daemons on this host, which share UDP/5353 with this one.

    sockets {inode: pid}: the sockets of each daemon whose /proc/PID/fd this process can read (lab 4 L4-0097: concurrent
    devices of this uid; mDNSPosix binds UDP/5353 so that the kernel shares it).
    uids {uid}: the uids running a daemon whose sockets cannot be named, so a UDP/5353 listener of that uid counts as theirs:
      - another uid (canon4.23: the installed route's service user and the lab user coexist; MEASURED both bind 0.0.0.0:5353);
      - this uid in a sibling device tree. Since #1467 every launch tree is its own Landlock domain, and Landlock's ptrace
        rule refuses /proc/PID/fd and /proc/PID/exe of a process in another domain (EACCES, same uid). A background cache
        device's daemon then looked foreign and the foreground launch refused to start (canary RED-20261125T021049Z).
    A daemon is recognised by its argv, which stays readable across uids and domains: a per-launch build
    .../arm-dnssd/task7-dn-<8 hex>/product/bin/mdnsd -debug, exec'd by the source guard; or, for this uid, by its executable
    ROOT/arm-dnssd/task7-dn-<8 hex>/product/bin/mdnsd. Anything else holding UDP/5353 stays a foreign responder."""
    own_exe = re.compile(re.escape(str(ROOT)) + r'/arm-dnssd/task7-dn-[0-9a-f]{8}/product/bin/mdnsd')
    me = os.getuid()
    sockets, uids = {}, set()
    for pid in os.listdir(proc):
        if not pid.isdigit():
            continue
        d = proc / pid
        try:
            uid = d.stat().st_uid
            argv = (d / 'cmdline').read_bytes().split(b'\0')
        except OSError:
            continue
        daemon = len(argv) >= 2 and argv[1] == b'-debug' and MDNSD_ARGV0.fullmatch(os.fsdecode(argv[0])) is not None
        if uid == me and not daemon:
            try:
                daemon = own_exe.fullmatch(os.readlink(d / 'exe')) is not None
            except OSError:
                pass
        if not daemon:
            continue
        if uid == me:
            try:
                for fd in os.listdir(d / 'fd'):
                    link = os.readlink(d / 'fd' / fd)
                    if link.startswith('socket:['):
                        sockets[link[8:-1]] = int(pid)
                continue
            except PermissionError:
                pass   # a sibling device's daemon (its own Landlock domain): its uid stands in for its sockets
            except OSError:
                continue   # exited
        uids.add(uid)
    return sockets, uids


def regular_uid(uid):
    """a regular account's uid (login.defs UID_MIN and up, directory-service ranges too), not root's, a system service's,
    nobody's or a systemd DynamicUser's (61184..65519)"""
    return uid >= 1000 and not 61184 <= uid <= 65519 and uid != 65534 and uid < 0xFFFFFFFF


def proc_hides(proc):
    """whether the procfs mounted last at /proc (this tree's own, over the host's) hides other processes (hidepid set, not 0/off)"""
    opts = ''
    for line in (proc / 'self/mountinfo').read_text().splitlines():
        head, _, tail = line.partition(' - ')
        fields, rest = head.split(), tail.split()
        if len(fields) > 4 and fields[4] == '/proc' and rest[:1] == ['proc']:
            opts = rest[2] if len(rest) > 2 else ''
    return re.search(r'(?:^|,)hidepid=(?!0(?:,|$)|off(?:,|$))', opts) is not None


def shared_port_check(listeners, proc=Path('/proc')):
    """-> (foreign listeners, record fields). lab 4 L4-0097: other devices' Frostline daemons share UDP/5353; canon4.23: the
    installed and lab routes share it too; #1467: so do sibling device trees (frostline_mdnsd_daemons). Anything else is
    refused as before."""
    ours, others = frostline_mdnsd_daemons(proc) if listeners else ({}, set())
    foreign = [x for x in listeners if x['inode'] not in ours and int(x['uid']) not in others]
    if foreign and proc_hides(proc):
        # #2134 (a device's own /proc is hidepid=invisible): no other device's daemon is visible, so a listener of this account or
        # of another regular account (a team member's device) cannot be named and is kept in the record; root's or a system
        # service's (avahi, resolved: /proc/net/udp still names its uid) stays foreign. An exclusive holder still makes mdnsd's bind fail.
        unnamed = [x for x in foreign if int(x['uid']) == os.getuid() or regular_uid(int(x['uid']))]
        foreign = [x for x in foreign if x not in unnamed]
        if not foreign:
            return [], {'host_udp5353_unattributed': unnamed}
    return foreign, {'host_udp5353_frostline_daemons': sorted({ours[x['inode']] for x in listeners if x['inode'] in ours}),
                     'host_udp5353_frostline_uids': sorted({int(x['uid']) for x in listeners
                                                            if x['inode'] not in ours and int(x['uid']) in others})}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-record', type=Path, required=True)
    parser.add_argument('--build-sha256', required=True)
    parser.add_argument('--source-guard', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--preallocated-out-identity', type=json.loads,
                        help='Default-off exact empty output directory identity from the confined parent; never accepts a parent-tree grant.')
    # canon4.6: 60-minute sessions; canon4.25: the exec-host device (24 h); lab 4 t102: every bound the launcher may ask for
    # (run.py: the session's 60..86400 s + 20). It was 1..3620 or exactly 86420, so `up --minutes 61..1439` lost its daemon at start
    # ("DNS-SD socket startup failed", founder-reported 11-18). The lifetime stays finite and is enforced below (root-owned rule).
    parser.add_argument('--seconds', type=int, default=90, choices=range(1, 86421), metavar='1..86420')
    parser.add_argument('--resume-fd', type=int, help=argparse.SUPPRESS)   # go-device-worker: back from the parked wait
    parser.add_argument('--resume-sha256', help=argparse.SUPPRESS)
    args = parser.parse_args()
    assert platform.system() == 'Linux' and platform.machine() == 'aarch64' and os.getuid() != 0   # canon4.11 P118 (K1)
    if args.resume_fd is not None:
        return _resume(args)
    assert ROOT.resolve() == ROOT and stat.S_IMODE(ROOT.stat().st_mode) == 0o700
    assert sha(args.build_record) == args.build_sha256 and sha(args.source_guard) == GUARD_SHA
    build = json.loads(args.build_record.read_text())
    assert build['passed'] and build['status'] == 'Linux-built-not-executed' and not build['daemon_started']
    binary = Path(build['binary']['path'])
    assert sha(binary) == build['binary']['sha256']
    prefix = Path(build['prefix'])
    socket_path, pid_path = Path(build['physical_uds']), Path(build['pid_file'])
    assert socket_path == prefix / 'var/run/mDNSResponder' and pid_path == prefix / 'var/run/mdnsd.pid'
    assert len(os.fsencode(socket_path)) <= 107
    for path in (args.out, prefix, socket_path, pid_path):
        owned(path)
    if args.preallocated_out_identity is None:
        assert args.out.is_relative_to(ROOT / 'arm-dnssd') and not args.out.exists()
    else:
        guard = Path(__file__).resolve().parent.parent / 'arm-cpu-query/source_guard.py'
        assert args.source_guard == guard and guard.resolve(strict=True) == guard, 'preallocated mode requires the same-export canonical pinned guard'
        check_preallocated_out(args.out, args.preallocated_out_identity)
    assert not socket_path.exists() and not socket_path.is_symlink()
    assert not pid_path.exists() and not pid_path.is_symlink()
    if args.preallocated_out_identity is None:
        args.out.mkdir(parents=True, mode=0o700)
    record = {'kind': 'finite-owned-POSIX-DNS-SD-daemon-lifecycle', 'passed': False,
              'native_DNS_SD_compatibility': False, 'NSURLSession_qualified': False, 'network_parity': False,
              'build_record': str(args.build_record), 'build_sha256': args.build_sha256,
              'prefix': str(prefix), 'physical_uds': str(socket_path), 'pid_file': str(pid_path),
              'network_namespace_isolation': False, 'no_host_install': True, 'seconds_bound': args.seconds,
              'source_guard': {'path': str(args.source_guard), 'sha256': GUARD_SHA}, 'errors': []}
    if args.preallocated_out_identity is not None:
        record['preallocated_out_identity'] = args.preallocated_out_identity
    child = None
    before = dns_input()
    signal.signal(signal.SIGTERM, _on_sigterm)   # go-device-worker r3: down's SIGTERM ends here with result.json
    try:
        listeners = multicast_listeners()
        record['host_udp5353_before'] = listeners
        # lab 4 L4-0097: other devices' Frostline daemons share UDP/5353 (SO_REUSEPORT); anything else is refused as before
        foreign, shared = shared_port_check(listeners)
        record.update(shared)
        if foreign:
            # canon4.24 (wave 4): name the listeners (address, uid/user, and the process when this uid can see it)
            record['host_udp5353_foreign'] = [dict(x, **describe_listener(x)) for x in foreign]
            raise RuntimeError('UDP port 5353 (mDNS) is held by another program, so the device\'s private DNS-SD daemon cannot start: %s. '
                               'Stop it (or bind it to loopback only), then launch again' % ', '.join(
                                   '%s (%s)' % (d['address'], d['who']) for d in record['host_udp5353_foreign'][:4]))
        (prefix / 'var/run').mkdir(parents=True, mode=0o700, exist_ok=True)
        argv = ['taskset', '-c', host_cpus(), 'prlimit', '--as=8589934592', '--', 'nice', '-n', '10',
                sys.executable, '-B', '-I', str(args.source_guard), '--allow-output', str(args.out),
                '--allow-output', str(prefix / 'var/run'), '--', str(binary), '-debug']
        record.update(argv=argv, host_dns_before=before)
        with (args.out / 'stdout.log').open('xb') as out, (args.out / 'stderr.log').open('xb') as err:
            child = subprocess.Popen(argv, env={'PATH': '/usr/bin:/bin', 'LANG': 'C', 'LC_ALL': 'C',
                                     'PYTHONDONTWRITEBYTECODE': '1'}, stdin=subprocess.DEVNULL,
                                     stdout=out, stderr=err, start_new_session=True)
            record['pid'] = child.pid
            start = time.monotonic()
            startup = start + min(10, args.seconds)
            while not socket_path.exists():
                if child.poll() is not None or time.monotonic() >= startup:
                    raise RuntimeError('daemon did not create its actual owned Unix socket before startup deadline')
                time.sleep(0.05)
            socket_stat = socket_path.lstat()
            assert stat.S_ISSOCK(socket_stat.st_mode) and socket_stat.st_uid == os.getuid()   # canon4.11 P118 (K1)
            record.update(socket_ready=True, socket_identity={'device': socket_stat.st_dev, 'inode': socket_stat.st_ino,
                          'mode': stat.S_IMODE(socket_stat.st_mode), 'uid': socket_stat.st_uid})
            # canon4.23: written whole, then renamed: the runner polls for ready.json and reads it at once (it read an empty
            # file once: c423r1-sb1 horizoncamera first try, JSONDecodeError, the launch died before first UI)
            write_new(args.out, 'ready.json', json.dumps({'socket_ready': True, 'network_qualified': False,
                      'pid': child.pid, 'physical_uds': str(socket_path)}, indent=2) + '\n')
            _park(args, record, child, start, before, binary, socket_path, pid_path)   # returns only when not parked
            try:
                record['exit'] = _wait_child(child, max(0.1, start + args.seconds - time.monotonic()))
                record['exited_before_deadline'] = True
            except subprocess.TimeoutExpired:
                record['owned_deadline_reached'] = True
    except BaseException as error:
        record['errors'].append(repr(error))
    finally:
        _finish(args, record, child, before, binary, build, socket_path, pid_path)
    return 0 if record['lifecycle_complete'] else 1


class Terminated(BaseException):
    """SIGTERM (frostline down, run.sh's cleanup). go-device-worker r3: it ended this process with no result.json (r1: 15 of
    16 run folders); now the wait ends like an interrupt: the daemon is stopped, post-checked and the record written."""


def _on_sigterm(signum, frame):
    signal.signal(signal.SIGTERM, _late_sigterm)   # once: a second SIGTERM must not cut the cleanup short (SIGKILL still can)
    raise Terminated()


_LATE_TERM = []


def _late_sigterm(signum, frame):
    _LATE_TERM.append(round(time.time(), 3))


def _hold_sigterm():
    """#1212 review 5: from here on a SIGTERM never interrupts the end (child stop, post-check, result.json): it is noted
    in the record (sigterm_during_finish) instead; SIGKILL still ends the process."""
    signal.signal(signal.SIGTERM, _late_sigterm)


def _finish(args, record, child, before, binary, build, socket_path, pid_path):
    """The end of the daemon's lifetime: stop it, post-check, write result.json (also after the parked wait, see _resume)."""
    _hold_sigterm()
    if child is not None and child.poll() is None:
        os.killpg(child.pid, signal.SIGTERM)
        try:
            record['exit'] = _wait_child(child, 5)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            record.update(exit=_wait_child(child, 5), required_sigkill=True)
    try:
        record['host_dns_after'] = dns_input()
        record['host_dns_unchanged'] = record['host_dns_after'] == before
        assert sha(binary) == build['binary']['sha256']   # the machine may change its DNS servers meanwhile: recorded, no error
        assert sha(args.build_record) == args.build_sha256 and sha(args.source_guard) == GUARD_SHA
    except BaseException as error:
        record['errors'].append('postcheck: ' + repr(error))
    # #1184 review 1: after a refused handoff the paths are unknown (None): they count as not left behind only when known
    record.update(socket_remains=socket_path.exists() if socket_path else None, pid_file_remains=pid_path.exists() if pid_path else None,
                  lifecycle_complete=record.get('socket_ready') is True and record.get('owned_deadline_reached') is True
                  and record.get('exit') in (0, 4) and not record['errors'] and not record.get('required_sigkill'))
    for name in ('stdout.log', 'stderr.log'):
        if (args.out / name).is_file():
            record[name + '_sha256'] = sha(args.out / name)
    if args.preallocated_out_identity is not None:
        check_preallocated_out(args.out, args.preallocated_out_identity, empty=False)
    if _LATE_TERM:
        record['sigterm_during_finish'] = list(_LATE_TERM)
    result = args.out / 'result.json'
    write_new(args.out, 'result.json', json.dumps(record, indent=2) + '\n')
    print(json.dumps({'record': str(result), 'sha256': sha(result), 'lifecycle_complete': record['lifecycle_complete'],
                      'native_DNS_SD_compatibility': False}), flush=True)


def _resident():
    """go-device-worker: the kit's park helper (stack/tools/frostline_resident.py), or None."""
    home = os.environ.get('FROSTLINE_HOME')
    if not home or os.environ.get('FROSTLINE_DEV_OVERLAY_EXPECTED'):
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location('frostline_resident', os.path.join(home, 'stack/tools/frostline_resident.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _park(args, record, child, start, before, binary, socket_path, pid_path):
    """go-device-worker: the wait to the bound goes to the Go worker in this PID (no resident Python); it execs back into
    this script with --resume-fd for _finish. Returns why not when it stays here."""
    try:
        fr = _resident()
    except Exception as error:   # noqa: BLE001 - the wait below is the fallback
        return repr(error)
    if fr is None:
        return 'off'
    rec = {'record': record, 'child_pid': child.pid, 'deadline_monotonic': start + args.seconds, 'before': before,
           'binary': str(binary), 'socket_path': str(socket_path), 'pid_path': str(pid_path)}
    resume = [sys.executable, '-B', '-I', str(Path(__file__).resolve()), *sys.argv[1:]]
    return fr.park('dnssd-hold', rec, resume, tools_dir=os.path.join(os.environ['FROSTLINE_HOME'], 'stack/tools'),
                   hold=(signal.SIGINT, signal.SIGTERM))   # best-effort across exec switches; `down` is the guaranteed cleanup path


def _own_children():
    """#1184 review 1: this PID's live children, from the kernel (no record needed): the private mdnsd and its wrappers."""
    out = []
    try:
        tasks = os.listdir('/proc/self/task')
    except OSError:
        return out
    for tid in tasks:
        try:
            with open('/proc/self/task/%s/children' % tid) as f:
                out += [int(x) for x in f.read().split()]
        except (OSError, ValueError):
            pass
    return sorted(set(out))


def _resume(args):
    """go-device-worker: back from the parked wait (same PID, mdnsd still this process's child). #1184 review 1: the cleanup
    never depends on the record being usable. A 'stay' (the worker refused its record) carries the original sealed record
    back, and the wait goes on here with it as before; when even that cannot be read, the daemon is found among this PID's
    children (kernel) and stopped, and the receipt says why. The build receipt is read inside the cleanup block."""
    record = {'errors': [], 'resume': 'record refused'}
    before = child = binary = socket_path = pid_path = build = None
    try:
        # #1212 review 5: the handler is in place inside the try; the worker execed with SIGINT and SIGTERM blocked, so one
        # sent in the exec window is delivered here (and ends the wait like any other) instead of killing the process
        signal.signal(signal.SIGTERM, _on_sigterm)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT, signal.SIGTERM})
        fr = _resident()
        if fr is None:   # the switch went off between park and resume: the helper is still the kit's
            import importlib.util
            spec = importlib.util.spec_from_file_location('frostline_resident', os.path.join(os.environ['FROSTLINE_HOME'], 'stack/tools/frostline_resident.py'))
            fr = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fr)
        rec = fr.read_sealed(args.resume_fd, args.resume_sha256 or '', 'dnssd-hold-resume')
        event = rec.get('event')
        if event == 'stay':
            why = str(rec.get('why'))[:300]
            print('frostline-resident: dnssd-hold stays in Python: %s' % why, file=sys.stderr, flush=True)
            try:   # the original record, still sealed: it is ours whatever the worker thought of it
                rec = dict(fr.read_sealed(int(rec['handoff_fd']), str(rec['handoff_sha256']), 'dnssd-hold'), event='stay')
            except (KeyError, TypeError, ValueError, OSError) as error:
                record['errors'].append('resume: worker refused its record (%s) and the original is unusable: %r' % (why, error))
                rec = None
        if rec is not None:
            record, before = rec['record'], rec['before']
            child = fr.AdoptedChild(int(rec['child_pid']))
            binary, socket_path, pid_path = Path(rec['binary']), Path(rec['socket_path']), Path(rec['pid_path'])
            if event == 'exited':
                record['exit'] = _wait_child(child, 5)
                record['exited_before_deadline'] = True
            elif event == 'deadline':
                record['owned_deadline_reached'] = True
            elif event == 'interrupt':   # #1184 review 3: SIGINT in the parked wait = KeyboardInterrupt in the Python wait
                record['errors'].append(repr(KeyboardInterrupt()))
            elif event == 'terminate':   # r3: SIGTERM in the parked wait, as in the Python wait
                record['errors'].append(repr(Terminated()))
            else:   # 'stay': wait here as before
                try:
                    record['exit'] = _wait_child(child, max(0.1, float(rec.get('deadline_monotonic', 0)) - time.monotonic()))
                    record['exited_before_deadline'] = True
                except subprocess.TimeoutExpired:
                    record['owned_deadline_reached'] = True
    except BaseException as error:
        record.setdefault('errors', []).append(repr(error))
    finally:
        _hold_sigterm()
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT, signal.SIGTERM})   # also when the try never ran
        if child is None:   # no usable record: every child of this PID is the daemon's (serve.py starts nothing else)
            kids = _own_children()
            record['resume_children'] = kids
            for pid in kids[1:]:
                try:
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
                except OSError:
                    pass
            if kids:
                child = _AdoptedPid(kids[0])
        try:
            build = json.loads(args.build_record.read_text())
        except BaseException as error:   # noqa: BLE001 - recorded; the post-checks then fail
            record.setdefault('errors', []).append('postcheck: build record: ' + repr(error))
        _finish(args, record, child, before, binary, build, socket_path, pid_path)
    return 0 if record['lifecycle_complete'] else 1


class _AdoptedPid:
    """A child this PID started before the exec (Popen is gone), with Popen's poll/wait conventions (no kit helper needed)."""
    def __init__(self, pid):
        self.pid, self.returncode, self.args = pid, None, ['pid', str(pid)]

    def poll(self):
        if self.returncode is None:
            try:
                pid, status = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                self.returncode = 0
                return 0
            if pid == self.pid:
                self.returncode = -os.WTERMSIG(status) if os.WIFSIGNALED(status) else os.WEXITSTATUS(status)
        return self.returncode

    def wait(self, timeout=None):
        end = None if timeout is None else time.monotonic() + timeout
        while self.poll() is None:
            if end is not None and time.monotonic() >= end:
                raise subprocess.TimeoutExpired(self.args, timeout)
            time.sleep(0.02)
        return self.returncode


if __name__ == '__main__':
    raise SystemExit(main())
