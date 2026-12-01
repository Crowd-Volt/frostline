"""frostline_hostcheck.py (devx DX-0005): `frostline doctor` with no launch to explain checks this machine instead.

Each check says ok / warn / fail, one line of what it saw, and for anything not ok the exact command that fixes it.
Nothing is changed. Read-only and fast (about 1 s; the kit check hashes the kit's files).
"""
import errno
import fcntl
import json
import os
import platform
import shlex
import shutil
import socket
import struct
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any


# canon4.37.9 (setup 5): the memory floors of kit/install.sh (FLOOR_MEM_MIB, WARN_MEM_MIB there; tests/test_floors.py compares
# the two files). In MiB of MemTotal: a machine sold as 8 GiB reports about 7.7 GiB, one sold as 12 GiB about 11.6 GiB.
FLOOR_MEM_MIB = 7400    # an 8 GiB machine: below this, fail
WARN_MEM_MIB = 11400    # below a 12 GiB machine: warn


_RUNTIMES = []


def _runtimes() -> ModuleType:
    """frostline_runtimes.py beside this file (the default runtime, from the runtime descriptors); loaded once."""
    if not _RUNTIMES:
        import importlib.util as _ilu
        spec = _ilu.spec_from_file_location('frostline_runtimes', Path(__file__).resolve().with_name('frostline_runtimes.py'))
        if spec is None or spec.loader is None:
            raise SystemExit("frostline: cannot load the runtime catalog reader")
        m = _ilu.module_from_spec(spec)
        spec.loader.exec_module(m)
        _RUNTIMES.append(m)
    return _RUNTIMES[0]


def _check(name, status, saw, fix=None):
    return {'name': name, 'status': status, 'saw': saw, 'fix': fix}


# gpu trial (2026-11-17, MEASURED on AWS g5g = Graviton2 = Neoverse N1): the CPU must have the instructions the software was
# built with, or every launch dies in 0.2 s with a bare SIGILL (mldr exit -4 at dyld's first `stlur`).
#  - required: `ilrcpc` (RCPC2, ARMv8.4): Frostline's own dyld, libsystem_kernel, libsystem_platform, DisplayHost and Metal
#    layer are built for an Apple M1 baseline and use ldapur/stlur; so do apps Xcode builds for the arm64 simulator.
#    `jscvt` (ARMv8.3): Apple's JavaScriptCore and WebCore use fjcvtzs with no run-time check.
#  - expected (warn): the rest of the M1 baseline an Xcode-built app may use, and corecrypto's SHA3/SHA512 paths.
# Names are the kernel's /proc/cpuinfo "Features" words.
CPU_REQUIRED = (('ilrcpc', 'ARMv8.4 RCPC2 loads and stores (Frostline core, Xcode-built apps)'),
                ('jscvt', 'ARMv8.3 JavaScript conversion (Apple JavaScriptCore, WebKit)'),
                ('atomics', 'ARMv8.1 atomics'), ('asimdrdm', 'ARMv8.1 rounding multiply'), ('lrcpc', 'ARMv8.3 RCPC'))
CPU_EXPECTED = ('flagm', 'fcma', 'asimddp', 'asimdfhm', 'sha3', 'sha512', 'flagm2', 'frint', 'sb')
CPU_PARTS = {('0x41', '0xd08'): 'Cortex-A72 (Raspberry Pi 4)', ('0x41', '0xd0b'): 'Cortex-A76 (Raspberry Pi 5)',
             ('0x41', '0xd0c'): 'Neoverse N1 (AWS Graviton2, Ampere Altra)', ('0x41', '0xd40'): 'Neoverse V1 (AWS Graviton3)',
             ('0x41', '0xd41'): 'Cortex-A78', ('0x41', '0xd42'): 'Cortex-A78AE (NVIDIA Jetson Orin)',
             ('0x41', '0xd49'): 'Neoverse N2 (Azure Cobalt 100)', ('0x41', '0xd4f'): 'Neoverse V2 (AWS Graviton4, NVIDIA Grace, Google Axion)',
             ('0x41', '0xd84'): 'Neoverse V3', ('0x41', '0xd8e'): 'Neoverse N3'}
CPU_FIX = ('this CPU cannot run Frostline: it lacks %s. Use an ARMv8.4-or-newer arm64 machine at Apple M1 feature level: '
           'Neoverse N2/V2 or newer (Azure Dpsv6/Cobalt, AWS Graviton4, Google Axion, NVIDIA Grace). '
           'Neoverse N1 (AWS Graviton2, Ampere Altra) and Cortex-A7x boards do not work.')


def cpu_features(cpuinfo='/proc/cpuinfo'):
    """The first CPU's feature words and a readable model name from /proc/cpuinfo (arm64 layout)."""
    feats, impl, part = set(), None, None
    try:
        for line in open(cpuinfo, errors='replace'):
            key, _, val = line.partition(':')
            key, val = key.strip(), val.strip()
            if key == 'Features' and not feats:
                feats = set(val.split())
            elif key == 'CPU implementer' and impl is None:
                impl = val.lower()
            elif key == 'CPU part' and part is None:
                part = val.lower()
    except OSError:
        pass
    model = CPU_PARTS.get((impl, part)) or ('implementer %s part %s' % (impl, part) if impl or part else 'unknown CPU')
    return feats, model


def cpu_check(cpuinfo='/proc/cpuinfo'):
    """{'status': ok|warn|fail, 'saw', 'fix', 'missing_required', 'missing_expected', 'model'}. No Features line (not arm64
    Linux, or an unreadable file) is a warn, never a fail: the arch check speaks for a wrong architecture."""
    feats, model = cpu_features(cpuinfo)
    if not feats:
        return {'status': 'warn', 'saw': 'no CPU feature list in %s' % cpuinfo,
                'fix': 'no action needed: this probe could not verify which CPU features are available', 'missing_required': [],
                'missing_expected': [], 'model': model}
    req = [n for n, _ in CPU_REQUIRED if n not in feats]
    exp = [n for n in CPU_EXPECTED if n not in feats]
    if req:
        why = dict(CPU_REQUIRED)
        return {'status': 'fail', 'saw': '%s: missing %s' % (model, ', '.join(req)),
                'fix': CPU_FIX % '; '.join('%s = %s' % (n, why[n]) for n in req), 'missing_required': req, 'missing_expected': exp, 'model': model}
    if exp:
        return {'status': 'warn', 'saw': '%s: has the required features; lacks %s' % (model, ', '.join(exp)),
                'fix': 'apps built by Xcode for Apple-silicon simulators may use these instructions and would stop with an illegal instruction',
                'missing_required': [], 'missing_expected': exp, 'model': model}
    return {'status': 'ok', 'saw': '%s (Apple M1 feature level)' % model, 'fix': None, 'missing_required': [], 'missing_expected': [], 'model': model}


# lab 3 v161 (MEASURED on Ubuntu 24.04's 6.8.0-1073-azure, k4432): no app ever draws on a kernel without the PROCMAP_QUERY
# ioctl. Every Darwin mprotect goes through mldr's VM guard and the TPIDRRO emulation binds its sites with it; both fail
# closed without it. Linux added it in 6.11 (v6.11 include/uapi/linux/fs.h:402, fs/proc/task_mmu.c procfs_procmap_ioctl;
# v6.10 has neither). The check asks the running kernel, so a backport passes and a version number never decides.
PROCMAP_QUERY = 0xC0686611   # _IOWR('f', 17, struct procmap_query), 104 bytes
PROCMAP_QUERY_COVERING_OR_NEXT_VMA = 0x10
# Ubuntu 24.04 (archive, 2026-11-20): GA linux-generic and the -lts-24.04 cloud kernels are 6.8; HWE and the rolling
# cloud kernels are 7.0. The fix is the newer kernel for the flavour this machine boots.
KERNEL_PACKAGES = {'azure': 'linux-azure', 'aws': 'linux-aws', 'gcp': 'linux-gcp', 'oracle': 'linux-oracle'}


def kernel_package(release):
    """the Ubuntu 24.04 package that brings a PROCMAP_QUERY kernel for this flavour (uname -r suffix)"""
    return KERNEL_PACKAGES.get(release.rsplit('-', 1)[-1] if '-' in release else '', 'linux-generic-hwe-24.04')


def kernel_fix(release):
    return ('sudo apt-get install -y %s && sudo reboot   (this kernel lacks the PROCMAP_QUERY ioctl, Linux 6.11+; on Ubuntu '
            '24.04 the 6.8 GA and -lts-24.04 kernels lack it, the HWE and current cloud kernels have it)' % kernel_package(release))


def procmap_query_check(release=None, maps='/proc/self/maps', ioctl=fcntl.ioctl):
    """{'status', 'saw', 'fix'}: whether this kernel answers PROCMAP_QUERY on a /proc/<pid>/maps descriptor"""
    release = release or platform.release()
    try:
        fd = os.open(maps, os.O_RDONLY | os.O_CLOEXEC)
    except OSError as e:
        return {'status': 'warn', 'saw': 'cannot open %s (%s)' % (maps, e.strerror),
                'fix': f'check that {maps} is readable, then rerun frostline doctor --host'}
    try:
        query = bytearray(struct.pack('<QQQ', 104, PROCMAP_QUERY_COVERING_OR_NEXT_VMA, 0) + bytes(80))
        ioctl(fd, PROCMAP_QUERY, query, True)
        return {'status': 'ok', 'saw': 'PROCMAP_QUERY answered (%s)' % release, 'fix': None}
    except OSError as e:
        if e.errno in (errno.ENOTTY, errno.EINVAL, errno.EOPNOTSUPP):
            return {'status': 'fail', 'saw': '%s has no PROCMAP_QUERY ioctl (%s): no app can start' % (release, errno.errorcode.get(e.errno, e.errno)),
                    'fix': kernel_fix(release)}
        return {'status': 'warn', 'saw': 'PROCMAP_QUERY probe failed: %s' % e.strerror,
                'fix': 'ask the box admin to check PROCMAP_QUERY access, then rerun frostline doctor --host'}
    finally:
        os.close(fd)


def launch_namespace_check(cfg):
    import importlib.util

    nsg = Path(cfg.stack) / 'tools/frostline_nsguard.py'
    if not cfg.installed or not nsg.is_file():
        return None
    import frostline_config
    if frostline_config.store_trust().active():   # tenancy P2: the account's own namespace (frostline_launch.py): no sudo helper to find
        try:
            spec = importlib.util.spec_from_file_location('frostline_installed_nsguard', nsg)
            if spec is None or spec.loader is None:
                raise ImportError('cannot load the installed namespace helper')
            helper = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(helper)
            abi = helper.landlock_abi(helper.libc())
        except Exception as error:   # noqa: BLE001 - reported
            return _check('launch namespace', 'fail', f'the Landlock guard of the device tree is unavailable: {error}',
                          'boot a Linux kernel with Landlock enabled')
        if abi < 6:
            return _check('launch namespace', 'warn', f"the account's own user namespace is up. Landlock ABI {abi}: signals to processes outside "
                          'the device tree are not blocked', 'boot a Linux kernel with Landlock ABI 6 or later')
        return _check('launch namespace', 'ok', f"the account's own user namespace (no sudo, no capability in a device tree). Landlock ABI {abi} scopes signals.")
    import pwd
    svc = pwd.getpwuid(os.geteuid()).pw_name
    try:
        probe = subprocess.run(['/usr/bin/sudo', '-n', '-l', '/usr/bin/python3', '-B', str(nsg),
                                'run', '--', '/usr/bin/env', 'true'], capture_output=True, text=True, timeout=10)
        if probe.returncode == 0:
            try:
                spec = importlib.util.spec_from_file_location('frostline_installed_nsguard', nsg)
                if spec is None or spec.loader is None:
                    raise ImportError('cannot load the installed namespace helper')
                helper = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(helper)
                try:
                    abi = helper.landlock_abi(helper.libc())
                except helper.Refused as error:
                    return _check('launch namespace', 'fail', str(error), 'boot a Linux kernel with Landlock enabled')
            except Exception:
                return _check('launch namespace', 'fail', 'cannot load the installed namespace helper', 'reinstall the kit')
            if abi < 6:
                return _check('launch namespace', 'warn',
                              f'Landlock ABI {abi} blocks access to private files and memory of processes outside the device tree. '
                              'Signals to those processes are not blocked, and guests can signal DisplayHost and each other. '
                              'Processes in the tree cannot create or change mounts.',
                              'boot a Linux kernel with Landlock ABI 6 or later to block those signals')
            return _check('launch namespace', 'ok', f'helper allowed through sudo. Landlock ABI {abi} scopes signals. '
                          'Processes in the tree cannot create or change mounts.')
        saw = 'sudo does not allow stack/tools/frostline_nsguard.py for %s' % svc
    except (OSError, subprocess.TimeoutExpired):
        saw = 'could not check the namespace helper through sudo for %s' % svc
    args = ['sudo', 'bash', str(Path(cfg.home) / 'install/install.sh'), '--yes',
            '--kit', '/path/to/frostline-kit.tar', '--no-setup']
    for option, path, default in (('--prefix', cfg.home, '/opt/frostline'), ('--state', cfg.state, '/var/lib/frostline'),
                                  ('--user', svc, 'frostline')):
        if str(path) != default:
            args.extend([option, str(path)])
    return _check('launch namespace', 'fail', saw, shlex.join(args))


def _unit_active(name):
    try:
        p = subprocess.run(['systemctl', 'is-active', name], capture_output=True, text=True, timeout=10)
        return (p.stdout or '').strip() or 'unknown'
    except (OSError, subprocess.TimeoutExpired):
        return 'unknown'


def guard_check(cfg):
    """review 16 (lab 5 r24): is the device-address forward guard effective on this box? A host that looks healthy while
    the guard is missing (an admin's flush before the watcher ran, a stopped unit, a removed table) is what this reports.
    Only on an installed kit whose helper has the guard; the rules are read through the guard's own helper, the one
    command the service user may sudo, so an inspection that is not allowed says so instead of guessing."""
    if not getattr(cfg, 'installed', False):
        return None
    import frostline_config
    if frostline_config.store_trust().active():   # tenancy P2: no root forward guard in the account's own namespace
        return None
    mount = Path(cfg.stack) / 'tools' / 'frostline_mount.py'
    try:
        if 'forward-guard' not in mount.read_text(errors='replace'):
            return None
    except OSError:
        return None
    units = {'frostline-forward-guard.service': _unit_active('frostline-forward-guard.service'),
             'frostline-forward-guard-monitor.service': _unit_active('frostline-forward-guard-monitor.service'),
             'frostline-forward-guard.timer': _unit_active('frostline-forward-guard.timer')}
    inactive = [u for u, st in units.items() if st != 'active']
    try:
        p = subprocess.run(['sudo', '-n', '/usr/bin/python3', '-B', str(mount), 'forward-guard', '--check'],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        rules = json.loads(p.stdout.strip().splitlines()[-1]) if p.stdout.strip() else None
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        rules = None
    if not isinstance(rules, dict):
        return _check('forward guard', 'warn', 'the guard rules cannot be inspected (sudo refused the guard helper)',
                      'run frostline doctor as the admin, or check /etc/sudoers.d/frostline has the helper lines')
    if rules.get('ok'):
        if inactive:
            return _check('forward guard', 'warn',
                          'the guard rules are present (%d) but not active: %s' % (rules.get('rules', 0), ', '.join(inactive)),
                          'sudo systemctl enable --now frostline-forward-guard.service frostline-forward-guard-monitor.service frostline-forward-guard.timer')
        return _check('forward guard', 'ok', 'table ip frostline_forward: %d guard rules; unit, monitor and timer active' % rules.get('rules', 0))
    saw = ('no table ip frostline_forward' if not rules.get('table') else
           '%d of %d guard rules in table ip frostline_forward' % (rules.get('rules', 0), rules.get('expected', 3)))
    return _check('forward guard', 'fail', 'the device-address guard is not in force (%s)' % saw,
                  'sudo systemctl restart frostline-forward-guard.service   (or: sudo /usr/bin/python3 -B %s forward-guard)' % mount)


def serve_port_check(
    ports_path: str = '/etc/frostline/serve-ports',
    tcp_files: tuple[str, ...] = ('/proc/net/tcp', '/proc/net/tcp6'),
    uid_of: Callable[[str], int] | None = None,
) -> dict[str, Any] | None:
    """W2-serve (REVIEW-1684b A4): the member-to-port map only reserves a port among cooperating serves. Another account can
    still listen on a member's port first; the member's serve then cannot start (a squatter never sees a token or an invite
    code: clients pin the serve's key). This names that case. Only a team box has member ports (a box with no map returns None).
    A port nobody listens on is not this check's business (the unit's state is)."""
    import pwd

    try:
        ports = json.loads(Path(ports_path).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(ports, dict) or not ports:
        return None
    resolve = uid_of or (lambda name: pwd.getpwnam(name).pw_uid)
    holders: dict[int, set[int]] = {}
    for path in tcp_files:
        try:
            lines = Path(path).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            f = line.split()
            if len(f) > 7 and f[3] == '0A':
                try:
                    holders.setdefault(int(f[1].rsplit(':', 1)[1], 16), set()).add(int(f[7]))
                except ValueError:
                    continue
    taken: list[tuple[str, int, list[int]]] = []
    for member, port in sorted(ports.items()):
        try:
            own = resolve(member)
        except (KeyError, OSError):
            continue
        others = sorted(holders.get(port, set()) - {own})
        if others:
            taken.append((member, port, others))
    name = 'member serve ports'
    if not taken:
        return _check(name, 'ok', f'{len(ports)} member port(s) free or held by their own account')
    saw = '; '.join(f"{n}'s port {p} is held by uid {', '.join(str(u) for u in o)}" for n, p, o in taken)
    first, port, _ = taken[0]
    return _check(
        name,
        'warn',
        f"{saw}: that member's serve cannot start",
        f"find the listener with: sudo ss -ltnp 'sport = :{port}', stop it, then sudo systemctl restart frostline-serve@{first}",
    )


# REVIEW-1712 S2: the Python serve (`frostline_serve.py serve`, which no kit ships any more) had no unit; a member started it by hand
# and it survives a kit upgrade: it still holds its modules, still runs the installed `frostline` as the member and still
# honours tokens that no shipped command can revoke now. Found by EXACT argv words, never by a pattern: the front started it as
# `/usr/bin/python3 -B <a kit>/stack/tools/frostline_serve.py serve ...`. (A pgrep/pkill pattern matches the shell that runs it:
# the pgrep self-match lesson.)
OLD_SERVE_TAIL = '/stack/tools/frostline_serve.py'


def old_python_serves(proc: str = '/proc') -> list[dict[str, Any]]:
    """The running Python serves of an older kit: [{pid, uid, account, argv}], matched by the exact argv words."""
    import pwd
    found = []
    try:
        entries = sorted(e for e in os.listdir(proc) if e.isdigit())
    except OSError:
        return []
    for entry in entries:
        pid = int(entry)
        if pid == os.getpid():
            continue
        try:
            raw = Path(proc, entry, 'cmdline').read_bytes()
            uid = os.stat(Path(proc, entry)).st_uid
        except OSError:
            continue
        words = raw.decode('utf-8', 'replace').split('\0')
        if words and words[-1] == '':
            words.pop()
        if (len(words) >= 4 and words[0] == '/usr/bin/python3' and words[1] == '-B' and words[2].startswith('/')
                and words[2].endswith(OLD_SERVE_TAIL) and words[3] == 'serve'):
            try:
                account = pwd.getpwuid(uid).pw_name
            except KeyError:
                account = f'uid {uid}'
            found.append({'pid': pid, 'uid': uid, 'account': account, 'argv': words})
    return found


def stop_old_python_serves(proc: str = '/proc', kill: Callable[[int, int], None] = os.kill) -> list[dict[str, Any]]:
    """SIGTERM each old Python serve by its exact PID, after reading its argv again (a pid that was reused is left alone).
    Returns the serves it signalled."""
    import signal
    stopped = []
    first = old_python_serves(proc)
    again = {(e['pid'], tuple(e['argv'])) for e in old_python_serves(proc)}
    for entry in first:
        if (entry['pid'], tuple(entry['argv'])) not in again:
            continue
        try:
            kill(entry['pid'], signal.SIGTERM)
        except OSError:
            continue
        stopped.append(entry)
    return stopped


def old_serve_check(proc: str = '/proc') -> dict[str, Any] | None:
    """`frostline doctor --host`: warn about a Python serve still running from an older kit; None when there is none."""
    found = old_python_serves(proc)
    if not found:
        return None
    who = ', '.join(f"{e['account']} (pid {e['pid']})" for e in found)
    pids = ' '.join(str(e['pid']) for e in found)
    return _check(
        'old Python serve', 'warn',
        f'the Python serve of an older kit is still running for {who}: it keeps answering with tokens that cannot be revoked any more',
        f'stop it: sudo kill {pids}   (exact pids; then `frostline token create` on the Go serve gives new tokens, and ~/.config/frostline-serve/ can be deleted)',
    )


PTRACE_FIX = ('echo "kernel.yama.ptrace_scope = 1" | sudo tee /etc/sysctl.d/60-frostline-ptrace.conf && sudo sysctl --system')


def ptrace_scope_check(
    ports_path: str = '/etc/frostline/serve-ports', scope_path: str = '/proc/sys/kernel/yama/ptrace_scope'
) -> dict[str, Any] | None:
    """REVIEW-1712b S3: on a team box a member's serve and the processes it asks for (the MCP broker's front, Python, the worker)
    run as one uid. With kernel.yama.ptrace_scope 0 a compromised serve could write /proc/PID/mem of those processes, so the
    serve is no longer a different thing from the member. Ubuntu defaults to 1. None off a team box or when the kernel has no Yama."""
    try:
        if not json.loads(Path(ports_path).read_text()):
            return None
        scope = Path(scope_path).read_text().strip()
    except (OSError, ValueError):
        return None
    if scope != '0':
        return None
    return _check('ptrace scope', 'warn',
                  'kernel.yama.ptrace_scope is 0: a process of a member (a compromised serve) could read and write the memory of '
                  "the member's other processes (the MCP session's front, Python and worker)", PTRACE_FIX)


def codemode_check(cfg: object) -> dict[str, Any]:
    """Code mode's sandbox self-check: the real worker path (systemd scope, rlimits, no_new_privs, Landlock and seccomp in the
    worker) started as the account that runs this check. An installed kit runs the host check as the service account, which
    never runs code mode: then this row says so, and a member's client puts its own check in its place (merge_check)."""
    import frostline_run as RUN
    if getattr(cfg, 'installed', False):
        return _check(RUN.SANDBOX_CHECK, 'warn', 'not checked as the service account: code mode runs as each member',
                      'frostline doctor --host   (as a member: it starts the contained worker as that member)')
    return RUN.sandbox_check()


def service_group_check(
    svc: str | None = None,
    accounts: list[tuple[str, int]] | None = None,
    group_rows: dict[int, tuple[str, list[str]]] | None = None,
) -> dict[str, Any]:
    """The service's own group must have no person in it (review of #1447, e4e03a5f). The Go core's pinned-directory rule
    accepts a state directory that is group-writable when the group is the service's own, so a person in that group could
    rename or swap the service-owned subdirectories under it. Listed members and accounts whose primary group it is count;
    the service account itself does not. ACCOUNTS are (name, primary gid) and GROUP_ROWS maps a gid to (name, members); both
    default to the machine's passwd and group databases."""
    import grp
    import pwd
    name = 'service group'
    try:
        svc = svc or Path('/etc/frostline/user').read_text().strip() or 'frostline'
    except OSError:
        svc = svc or 'frostline'
    if accounts is None:
        accounts = [(u.pw_name, u.pw_gid) for u in pwd.getpwall()]
    if group_rows is None:
        group_rows = {g.gr_gid: (g.gr_name, list(g.gr_mem)) for g in grp.getgrall()}
    gids = [gid for n, gid in accounts if n == svc]
    if not gids or gids[0] not in group_rows:
        return _check(name, 'ok', 'no service account on this machine', None)
    gid = gids[0]
    group_name, members = group_rows[gid]
    people = {m for m in members if m != svc} | {n for n, g in accounts if g == gid and n != svc}
    if not people:
        return _check(name, 'ok', f'only {svc} is in group {group_name}', None)
    return _check(
        name,
        'warn',
        f"group {group_name} also holds {', '.join(sorted(people))}: a person in the service group can swap the service-owned folders under the state directory",
        f'sudo gpasswd -d NAME {group_name}   (people use frostline through the frostline-users group, not this one)',
    )


def merge_check(r: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """Put ROW in the host-check result R in place of the check of the same name, and recompute the verdict."""
    r['checks'] = [c for c in r['checks'] if c.get('name') != row['name']] + [row]
    worst = 'fail' if any(c['status'] == 'fail' for c in r['checks']) else 'warn' if any(c['status'] == 'warn' for c in r['checks']) else 'ok'
    r.update(ok=worst != 'fail', status=worst)
    return r


def run(cfg, read_session=None):
    out = []
    state = Path(cfg.state)
    svc = os.environ.get('USER') or 'frostline'
    arch = platform.machine()
    out.append(_check('arch', 'ok' if arch == 'aarch64' else 'fail', arch,
                      None if arch == 'aarch64' else 'Frostline runs on arm64 Linux only (for example Azure Dpsv6, AWS Graviton4).'))
    if arch == 'aarch64':
        c = cpu_check()
        out.append(_check('cpu features', c['status'], c['saw'], c['fix']))
    k = platform.release()
    try:
        kmaj, kmin = (int(x) for x in k.split('.')[:2])
    except ValueError:
        kmaj, kmin = 0, 0
    out.append(_check('kernel', 'ok' if (kmaj, kmin) >= (6, 8) else 'fail', k, None if (kmaj, kmin) >= (6, 8) else kernel_fix(k)))
    pq = procmap_query_check(k)
    out.append(_check('kernel PROCMAP_QUERY', pq['status'], pq['saw'], pq['fix']))
    ps = os.sysconf('SC_PAGE_SIZE')
    out.append(_check('page size', 'ok' if ps == 4096 else 'fail', '%d bytes' % ps,
                      None if ps == 4096 else 'boot a 4 KiB-page kernel (16K/64K kernels cannot run Darling arm64)'))
    try:
        cpus = len(os.sched_getaffinity(0))
    except OSError:
        cpus = os.cpu_count() or 1
    out.append(_check('cpus', 'ok' if cpus >= 4 else 'warn' if cpus >= 2 else 'fail', '%d usable' % cpus,
                      None if cpus >= 4 else 'works on 2-3, but launches are faster with 4 or more'))
    try:
        mem = int(next(l for l in open('/proc/meminfo') if l.startswith('MemTotal')).split()[1]) / 1048576
    except (OSError, StopIteration, ValueError):
        mem = 0
    out.append(_check('memory', 'ok' if mem * 1024 >= WARN_MEM_MIB else 'warn' if mem * 1024 >= FLOOR_MEM_MIB else 'fail', '%.1f GiB' % mem,
                      None if mem * 1024 >= WARN_MEM_MIB else 'setup and a launch together need about 6 GiB; an 8 GiB machine is the '
                      'floor, 12 GiB or more is recommended, 16 GiB is the tested size'))
    try:
        free = shutil.disk_usage(state if state.exists() else '/').free / 1e9
    except OSError:
        free = 0
    ready = (state / 'machine.json').is_file()
    need_free = 10 if ready else 40
    out.append(_check('disk', 'ok' if free >= need_free else 'fail', '%.0f GB free in %s' % (free, state),
                      None if free >= need_free else 'free up space: %s (setup needs about 30 GB at its peak, launches about 5 GB)' %
                      ('sudo journalctl --vacuum-size=200M; frostline down' if ready else 'df -h %s' % state)))
    # tooling lane (audit row 12): free space against the floor launches refuse below (the check above is setup's need)
    try:
        import frostline_config as FC
        import frostline_gc as GC
        floor = FC.min_free_gb(cfg) if cfg.installed else 50.0
        st, saw, fix = GC.floor_check(free, floor)
        out.append(_check('disk floor', st, saw, fix))
    except Exception:   # noqa: BLE001 - advisory
        GC = None
    # runtime and kit
    catalog_error = _runtimes().catalog_error()
    if catalog_error:
        out.append(_check('runtime', 'fail', catalog_error, 'reinstall the kit'))
    elif ready:
        try:
            m = json.loads((state / 'machine.json').read_text())
            rb = Path(m['runtime_base']['path'])
            ok = (rb / 'receipt.json').is_file()
            out.append(_check('runtime', 'ok' if ok else 'fail', f"{_runtimes().default_label()} at {rb}" if ok else 'machine.json names a missing runtime',
                              None if ok else 'frostline setup'))
        except (OSError, ValueError, KeyError) as e:
            out.append(_check('runtime', 'fail', 'machine.json unreadable (%s)' % type(e).__name__, 'frostline setup --derive'))
    else:
        layer = Path(cfg.cache) / 'runtimes' / _runtimes().default_setup_key()
        out.append(_check('runtime', 'fail', 'not set up yet' if not layer.is_dir() else 'downloaded, launch inputs not prepared',
                          'frostline setup' if not layer.is_dir() else 'frostline setup --derive'))
        for host in ('gdmf.apple.com', 'updates.cdn-apple.com'):
            try:
                socket.create_connection((host, 443), timeout=4).close()
                out.append(_check('network', 'ok', '%s:443 reachable' % host))
            except OSError as e:
                out.append(_check('network', 'fail', "can't reach %s:443 (%s)" % (host, e.__class__.__name__),
                                  'allow outbound HTTPS to gdmf.apple.com and updates.cdn-apple.com'))
    kv = Path(cfg.stack) / 'tools/kit_verify.py'
    if kv.is_file() and cfg.installed and ready:
        p = subprocess.run(['python3', '-B', str(kv), 'verify'], capture_output=True, text=True, cwd=str(cfg.stack))
        lines = (p.stdout + p.stderr).strip().splitlines()
        bad = [l.replace('kit verify: ', '') for l in lines if 'OK (' not in l and 'FAILED' not in l]
        out.append(_check('kit', 'ok' if p.returncode == 0 else 'fail', lines[-1].replace('kit verify: ', '') if lines else 'no output',
                          None if p.returncode == 0 else ('frostline setup --derive' if any('derive' in b for b in bad) else
                                                          'reinstall the kit: sudo ./install.sh --yes --kit KIT.tar')))
    # services the launch path uses
    env = dict(os.environ)
    env.setdefault('XDG_RUNTIME_DIR', '/run/user/%d' % os.getuid())
    try:
        p = subprocess.run(['systemctl', '--user', 'show-environment'], capture_output=True, text=True, env=env, timeout=10)
        ok = p.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    out.append(_check('systemd --user', 'ok' if ok else 'fail', 'reachable' if ok else 'not reachable for %s' % svc,
                      None if ok else 'sudo loginctl enable-linger %s' % svc))
    namespace = launch_namespace_check(cfg)
    if namespace:
        out.append(namespace)
    # canon4.35.1 (root: team box doctor FAILED "no gcc" on a fresh 4.34 install while launches worked): since canon4.15 the kit
    # carries the DNS-SD daemon prebuilt (prebuilt-dnssd, dnssd_reuse.py --kit-store) and launches use it with no compiler; gcc
    # is only the fallback when the kit template does not fit. The installer adds build-essential after the install.
    cc = shutil.which('gcc') or shutil.which('cc')
    home = Path(os.environ.get('FROSTLINE_HOME') or Path(__file__).resolve().parents[2])
    kit_dns = any((home / 'prebuilt-dnssd').glob('*/template.json'))
    if cc:
        out.append(_check('compiler', 'ok', cc))
    elif kit_dns:
        out.append(_check('compiler', 'ok', 'no gcc; not needed: launches use the kit\'s prebuilt DNS-SD daemon',
                          None))
    else:
        out.append(_check('compiler', 'fail', 'no gcc and no prebuilt DNS-SD daemon in the kit',
                          'sudo apt-get install -y build-essential   (launches build the DNS-SD daemon when the kit has none)'))
    # lab 4 t90: flows check pixels with Pillow and numpy (install.sh adds python3-pil and python3-numpy); launches work without
    import importlib.util
    miss = [m for m in ('PIL', 'numpy') if importlib.util.find_spec(m) is None]
    out.append(_check('flow pixel checks', 'warn' if miss else 'ok',
                      'Pillow and numpy present' if not miss else 'missing %s: frostline flow cannot check drawn content' % ' and '.join(miss),
                      None if not miss else 'sudo apt install python3-pil python3-numpy'))
    if cfg.installed:
        import frostline_config
        if frostline_config.store_trust().active():   # tenancy P2: teardown is this account's own killrun; no sudo rule exists or is needed
            out.append(_check('teardown helper', 'ok', "this account's own processes (killrun.py runs as the account in its namespace)"))
        else:
            p = subprocess.run(['sudo', '-n', '-l'], capture_output=True, text=True)
            ok = 'killrun.py' in p.stdout
            out.append(_check('teardown helper', 'ok' if ok else 'warn', 'sudo rule for killrun present' if ok else 'no sudo rule for killrun',
                              None if ok else 'sudo ./install.sh --yes --kit KIT.tar   (writes /etc/sudoers.d/frostline)'))
        # review 16 (lab 5 r24): the device-address forward guard's effective state (installed kits that ship it)
        try:
            guard = guard_check(cfg)
            if guard:
                out.append(guard)
        except Exception:   # noqa: BLE001 - advisory
            pass
        try:
            ports = serve_port_check()
            if ports:
                out.append(ports)
        except Exception:   # noqa: BLE001 - advisory
            pass
        try:
            old = old_serve_check()
            if old:
                out.append(old)
        except Exception:   # noqa: BLE001 - advisory
            pass
        try:
            ptrace = ptrace_scope_check()
            if ptrace:
                out.append(ptrace)
        except Exception:   # noqa: BLE001 - advisory
            pass
    s = read_session() if read_session else None
    if s and s.get('state') not in ('ended', 'failed'):
        out.append(_check('session', 'ok', '%s is %s' % (s.get('id'), s.get('state'))))
    elif s and s.get('state') == 'failed':
        out.append(_check('last launch', 'warn', 'failed: %s' % (s.get('reason') or '?')[:100], 'frostline doctor %s' % s.get('run')))
    # tooling lane (audit row 15): every host tool a verb needs, with its install line, before the verb is used
    tools = []
    try:
        import frostline_gc as GC
        tools = GC.host_tools()
        missing = [r for r in tools if not r['present']]
        out.append(_check('host tools', 'warn' if missing else 'ok',
                          'all %d present' % len(tools) if not missing else 'missing: ' + '; '.join(
                              '%s (%s)' % (r['tool'], r['needed_by']) for r in missing),
                          GC.install_line(tools)))
    except Exception:   # noqa: BLE001 - advisory
        pass
    worst = 'fail' if any(c['status'] == 'fail' for c in out) else 'warn' if any(c['status'] == 'warn' for c in out) else 'ok'
    return {'ok': worst != 'fail', 'status': worst, 'checks': out, 'host_tools': tools}


def render(ui, r):
    mark = {'ok': 'ok', 'warn': 'warn', 'fail': 'fail'}
    w = max(len(c['name']) for c in r['checks'])
    lines = []
    for c in r['checks']:
        lines.append('%s %s  %s' % (ui.mark(mark[c['status']]), c['name'].ljust(w), c['saw']))
        if c['fix'] and c['status'] != 'ok':
            lines.append('  %s  %s' % (' ' * w, ui.c('1', c['fix'])))
    lines.append('')
    lines.append({'ok': '%s This machine is ready.' % ui.mark('ok'),
                  'warn': '%s Ready, with the warnings above.' % ui.mark('warn'),
                  'fail': '%s Fix the items marked %s, then run frostline doctor again.' % (ui.mark('fail'), ui.mark('fail'))}[r['status']])
    return lines


def _main(argv: list[str]) -> int:
    """`python3 -I frostline_hostcheck.py old-serves [--stop]` (the installer, as root): list the old Python serves, or stop them."""
    if argv[:1] != ['old-serves'] or argv[1:] not in ([], ['--stop']):
        print('usage: frostline_hostcheck.py old-serves [--stop]')
        return 2
    for e in (stop_old_python_serves() if argv[1:] else old_python_serves()):
        verb = 'stopped ' if argv[1:] else ''
        print(f"{verb}{e['account']} pid {e['pid']} ({' '.join(e['argv'][2:3])})")
    return 0


if __name__ == '__main__':
    raise SystemExit(_main(sys.argv[1:]))
