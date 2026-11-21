#!/usr/bin/env python3
"""Root-run finite nonroot POSIX daemon; a listening socket grants no DNS/URLSession credit."""
import argparse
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
GUARD_SHA = '46ef8c0dd4acdcf83f76055199f7e98a0a489bee98c89b57c65625c3798e39af'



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


def dns_input():
    path = Path('/etc/resolv.conf')
    data = path.read_bytes()
    assert len(data) <= 65536
    return {'path': str(path), 'resolved_path': str(path.resolve()), 'sha256': hashlib.sha256(data).hexdigest(),
            'bytes': len(data), 'edited': False}


def multicast_listeners():
    result = []
    for name in ('udp', 'udp6'):
        path = Path('/proc/net') / name
        if path.exists():
            for line in path.read_text().splitlines()[1:]:
                fields = line.split()
                if len(fields) > 9 and int(fields[1].rsplit(':', 1)[1], 16) == 5353:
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


def frostline_mdnsd_sockets():
    """lab 4 L4-0097: socket inodes held by other Frostline DNS-SD daemons (this uid's processes whose executable is a
    per-launch build, ROOT/arm-dnssd/task7-dn-<8 hex>/product/bin/mdnsd). With concurrent devices each device's daemon holds
    UDP/5353 (mDNSPosix binds it with SO_REUSEPORT); only a listener outside this set is a foreign responder."""
    out = {}
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        try:
            if os.stat('/proc/' + pid).st_uid != os.getuid():
                continue
            exe = os.readlink('/proc/%s/exe' % pid)
            if not re.fullmatch(re.escape(str(ROOT)) + r'/arm-dnssd/task7-dn-[0-9a-f]{8}/product/bin/mdnsd', exe):
                continue
            for fd in os.listdir('/proc/%s/fd' % pid):
                link = os.readlink('/proc/%s/fd/%s' % (pid, fd))
                if link.startswith('socket:['):
                    out[link[8:-1]] = int(pid)
        except OSError:
            continue
    return out


MDNSD_ARGV0 = re.compile(r'(?:/[^/\0]+)+/arm-dnssd/task7-dn-[0-9a-f]{8}/product/bin/mdnsd')


def frostline_mdnsd_uids():
    """canon4.23: other uids that run a Frostline DNS-SD daemon. The installed route (the frostline service user) and the
    lab route (the lab user) both hold UDP/5353; mDNSPosix binds it with SO_REUSEADDR on Linux, which the kernel shares
    across uids (MEASURED: a frostline-uid and a rowan-uid socket both bind 0.0.0.0:5353), so they coexist like
    concurrent devices do. Another uid's /proc/PID/fd and exe are not readable: its daemon is recognised by its argv
    (a per-launch build .../arm-dnssd/task7-dn-<8 hex>/product/bin/mdnsd -debug, exec'd by the source guard)."""
    out = set()
    for pid in os.listdir('/proc'):
        if not pid.isdigit():
            continue
        try:
            uid = os.stat('/proc/' + pid).st_uid
            if uid == os.getuid():
                continue
            argv = Path('/proc/%s/cmdline' % pid).read_bytes().split(b'\0')
            if len(argv) >= 2 and argv[1] == b'-debug' and MDNSD_ARGV0.fullmatch(os.fsdecode(argv[0])):
                out.add(uid)
        except OSError:
            continue
    return out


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
    args = parser.parse_args()
    assert platform.system() == 'Linux' and platform.machine() == 'aarch64' and os.getuid() != 0   # canon4.11 P118 (K1)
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
    try:
        listeners = multicast_listeners()
        record['host_udp5353_before'] = listeners
        # lab 4 L4-0097: other devices' Frostline daemons share UDP/5353 (SO_REUSEPORT); anything else is refused as before
        ours = frostline_mdnsd_sockets() if listeners else {}
        others = frostline_mdnsd_uids() if listeners else set()   # canon4.23: the installed and lab routes share UDP/5353
        foreign = [x for x in listeners if x['inode'] not in ours and int(x['uid']) not in others]
        record['host_udp5353_frostline_daemons'] = sorted({ours[x['inode']] for x in listeners if x['inode'] in ours})
        record['host_udp5353_frostline_uids'] = sorted({int(x['uid']) for x in listeners if int(x['uid']) in others})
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
            (args.out / '.ready.json.tmp').write_text(json.dumps({'socket_ready': True, 'network_qualified': False,
                 'pid': child.pid, 'physical_uds': str(socket_path)}, indent=2) + '\n')
            os.replace(args.out / '.ready.json.tmp', args.out / 'ready.json')
            try:
                record['exit'] = _wait_child(child, max(0.1, start + args.seconds - time.monotonic()))
                record['exited_before_deadline'] = True
            except subprocess.TimeoutExpired:
                record['owned_deadline_reached'] = True
    except BaseException as error:
        record['errors'].append(repr(error))
    finally:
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
            assert record['host_dns_unchanged'] and sha(binary) == build['binary']['sha256']
            assert sha(args.build_record) == args.build_sha256 and sha(args.source_guard) == GUARD_SHA
        except BaseException as error:
            record['errors'].append('postcheck: ' + repr(error))
        record.update(socket_remains=socket_path.exists(), pid_file_remains=pid_path.exists(),
                      lifecycle_complete=record.get('socket_ready') is True and record.get('owned_deadline_reached') is True
                      and record.get('exit') in (0, 4) and not record['errors'] and not record.get('required_sigkill'))
        for name in ('stdout.log', 'stderr.log'):
            if (args.out / name).is_file():
                record[name + '_sha256'] = sha(args.out / name)
        if args.preallocated_out_identity is not None:
            check_preallocated_out(args.out, args.preallocated_out_identity, empty=False)
        result = args.out / 'result.json'
        result.write_text(json.dumps(record, indent=2) + '\n')
        print(json.dumps({'record': str(result), 'sha256': sha(result), 'lifecycle_complete': record['lifecycle_complete'],
                          'native_DNS_SD_compatibility': False}), flush=True)
    return 0 if record['lifecycle_complete'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
