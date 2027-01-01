"""frostline_hostcheck.py (devx DX-0005): `frostline doctor` with no launch to explain checks this machine instead.

Each check says ok / warn / fail, one line of what it saw, and for anything not ok the exact command that fixes it.
Nothing is changed. Read-only and fast (about 1 s; the kit check hashes the kit's files).
"""
import errno
import fcntl
import json
import os
import platform
import re
import shlex
import shutil
import socket
import struct
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from frostline_config import Config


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


def _get_runtime() -> str:
    """The command that sets up the runtime: on an installed box root's installer (frostline_setup.installer_command: the runtime
    is in the shared store), elsewhere the account's own setup."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import frostline_setup
    return frostline_setup.installer_command() or 'frostline setup'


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
                ('atomics', 'ARMv8.1 atomics'), ('asimdrdm', 'ARMv8.1 rounding multiply'), ('lrcpc', 'ARMv8.3 RCPC'),
                ('sha2', 'ARMv8 SHA-256 instructions (the scene stream\'s image hashes in DisplayHost)'))
CPU_EXPECTED = ('flagm', 'fcma', 'asimddp', 'asimdfhm', 'sha3', 'sha512', 'flagm2', 'frint', 'sb')
CPU_PARTS = {('0x41', '0xd08'): 'Cortex-A72 (Raspberry Pi 4)', ('0x41', '0xd0b'): 'Cortex-A76 (Raspberry Pi 5)',
             ('0x41', '0xd0c'): 'Neoverse N1 (AWS Graviton2, Ampere Altra)', ('0x41', '0xd40'): 'Neoverse V1 (AWS Graviton3)',
             ('0x41', '0xd41'): 'Cortex-A78', ('0x41', '0xd42'): 'Cortex-A78AE (NVIDIA Jetson Orin)',
             ('0x41', '0xd49'): 'Neoverse N2 (Azure Cobalt 100)', ('0x41', '0xd4f'): 'Neoverse V2 (AWS Graviton4, NVIDIA Grace, Google Axion)',
             ('0x41', '0xd84'): 'Neoverse V3', ('0x41', '0xd8e'): 'Neoverse N3'}
CPU_FIX = ('this CPU cannot run Frostline: it lacks %s. Use an ARMv8.4-or-newer arm64 machine at Apple M1 feature level: '
           'Neoverse N2/V2 or newer (Azure Dpsv6/Cobalt, AWS Graviton4, Google Axion, NVIDIA Grace). '
           'Neoverse N1 (AWS Graviton2, Ampere Altra) and Cortex-A7x boards do not work.')


# the kernel floors kit/install.sh raises (its `chk` lines; tests/test_floors.py compares them)
KERNEL_FLOORS = {'fs.inotify.max_user_watches': 262144, 'fs.inotify.max_user_instances': 8192, 'vm.max_map_count': 1048576,
                 'kernel.pid_max': 4194304}


def cpus_check() -> dict[str, Any]:
    """the CPUs the phones may use: those that a limit leaves, on the container or on the phones' own group, when there is one"""
    import frostline_cgroup
    import frostline_config as FC
    cpus, shown = frostline_cgroup.cpus_allowed(phones=FC._unit_cgroup_dir())
    return _check('cpus', 'ok' if cpus >= 4 else 'warn' if shown >= 2 else 'fail',   # a limit makes it slow, not impossible
                  f'{cpus:.4g} usable' + (f' (a CPU limit: {cpus:.4g} of the {shown} this machine shows)' if cpus < shown else ''),
                  None if cpus >= 4 else 'works on 2-3, but launches are faster with 4 or more')


def kernel_limits_check(root: str = '/proc/sys') -> dict[str, Any]:
    """The floors in force now. The installer persists them, but a line another file loads later (a runner image's
    /etc/sysctl.conf) lowers one again at the next boot: this is where that shows."""
    low = {}
    hosts = False   # in an unprivileged container these belong to the machine around it: the kernel shows them as somebody else's files
    for key, floor in KERNEL_FLOORS.items():
        path = Path(root, *key.split('.'))
        try:
            value, owner = int(path.read_text()), path.stat().st_uid
        except (OSError, ValueError):
            continue
        if value < floor:
            low[key] = (value, floor)
            hosts = hosts or owner != 0
    if not low:
        return _check('kernel limits', 'ok', 'inotify, map count and pid floors met')
    raised = ' '.join(f'{key}={floor}' for key, (_, floor) in low.items())
    return _check('kernel limits', 'warn', ', '.join(f'{key} is {value} (needs {floor})' for key, (value, floor) in low.items()),
                  ('on the machine that runs this container: ' if hosts else '') + f'sudo sysctl -w {raised}   (and raise or remove the lower line in /etc/sysctl.conf or /etc/sysctl.d, or it returns at boot)')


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
# v6.10 has neither). This probe asks the running kernel and never decides by version; a probe that cannot answer is a
# warning, since doctor's `kernel` row already fails below 6.12 (Landlock ABI 6), which implies 6.11.
PROCMAP_QUERY = 0xC0686611   # _IOWR('f', 17, struct procmap_query), 104 bytes
PROCMAP_QUERY_COVERING_OR_NEXT_VMA = 0x10
# Ubuntu 24.04 (archive, 2026-11-20): GA linux-generic and the -lts-24.04 cloud kernels are 6.8; HWE and the rolling
# cloud kernels are 7.0. The fix is the newer kernel for the flavour this machine boots.
KERNEL_PACKAGES = {'azure': 'linux-azure', 'aws': 'linux-aws', 'gcp': 'linux-gcp', 'oracle': 'linux-oracle'}


def kernel_package(release, ubuntu_major: int = 24):
    """the Ubuntu package that brings a new enough kernel for this flavour (uname -r suffix)"""
    generic = 'linux-generic-hwe-24.04' if ubuntu_major < 26 else 'linux-generic'
    return KERNEL_PACKAGES.get(release.rsplit('-', 1)[-1] if '-' in release else '', generic)


def os_release(path: str = '/etc/os-release') -> dict[str, str]:
    """/etc/os-release as a dict ({} when it cannot be read)"""
    found = {}
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            for line in f:
                key, eq, value = line.strip().partition('=')
                if eq:
                    found[key] = value.strip().strip('"\'')
    except OSError:
        pass
    return found


def kernel_upgrade(release: str, osr: dict[str, str] | None = None) -> str:
    """How this distribution gets a Linux 6.13+ kernel; install.sh's kfix is the same table. MEASURED 12-18 on fresh VMs: Ubuntu
    22.04's newest kernel (HWE and linux-aws) is 6.8, so no package fixes it; Debian 13's stock 6.12 meets the version floor and
    its backports kernel adds PIDFD_GET_INFO (neither has CONFIG_ANON_VMA_NAME: vma_name_check)."""
    osr = os_release() if osr is None else osr
    def clean(key: str) -> str:   # printed: only [A-Za-z0-9._-] (SEC-3442 F5; install.sh keeps the same)
        return re.sub(r'[^A-Za-z0-9._-]', '', osr.get(key, ''))
    dist, version = osr.get('ID', ''), clean('VERSION_ID')
    head = version.split('.')[0]
    major = int(head) if head.isdigit() else 0
    if dist == 'ubuntu':
        if major >= 24:
            return f'sudo apt-get install -y {kernel_package(release, major)} && sudo reboot'
        return f'upgrade to Ubuntu 24.04 or newer (no kernel for Ubuntu {version} is new enough)'
    if dist == 'debian':
        if major >= 13:
            suite = (clean('VERSION_CODENAME') or 'trixie') + '-backports'
            image = 'linux-image-cloud-arm64' if 'cloud' in release else 'linux-image-arm64'
            return f'add {suite} to the apt sources, then sudo apt-get install -y -t {suite} {image} && sudo reboot'
        return 'upgrade to Debian 13 or newer'
    return 'boot Linux 6.13 or newer from your distribution (untested here: docs/install.md)'


def kernel_fix(release, osr: dict[str, str] | None = None):
    return ('%s   (this kernel lacks the PROCMAP_QUERY ioctl, Linux 6.11+; on Ubuntu 24.04 the 6.8 GA and -lts-24.04 kernels '
            'lack it, the HWE and current cloud kernels have it)' % kernel_upgrade(release, osr))


def procmap_query_check(release=None, maps='/proc/self/maps', ioctl=fcntl.ioctl):
    """{'status', 'saw', 'fix'}: whether this kernel answers PROCMAP_QUERY on a /proc/<pid>/maps descriptor"""
    release = release or platform.release()
    try:
        fd = os.open(maps, os.O_RDONLY | os.O_CLOEXEC)
    except OSError as e:
        return {'status': 'warn', 'saw': 'cannot open %s (%s)' % (maps, e.strerror),
                'fix': f'check that {maps} is readable, then rerun frostline doctor'}
    try:
        query = bytearray(struct.pack('<QQQ', 104, PROCMAP_QUERY_COVERING_OR_NEXT_VMA, 0) + bytes(80))
        ioctl(fd, PROCMAP_QUERY, query, True)
        return {'status': 'ok', 'saw': 'PROCMAP_QUERY answered (%s)' % release, 'fix': None}
    except OSError as e:
        if e.errno in (errno.ENOTTY, errno.EINVAL, errno.EOPNOTSUPP):
            return {'status': 'fail', 'saw': '%s has no PROCMAP_QUERY ioctl (%s): no app can start' % (release, errno.errorcode.get(e.errno, e.errno)),
                    'fix': kernel_fix(release)}
        return {'status': 'warn', 'saw': 'PROCMAP_QUERY probe failed: %s' % e.strerror,
                'fix': 'ask the box admin to check PROCMAP_QUERY access, then rerun frostline doctor'}
    finally:
        os.close(fd)


# The headless listener (frostline_tree.refusal) knows its caller only by the kernel's PIDFD_GET_INFO answer about the
# caller's pidfd: Linux 6.13 (v6.13 fs/pidfs.c pidfd_info). A kernel without it refuses every headless XCTest run and
# `device spawn`; launches and every other verb work, so this check warns and never fails the machine.
PIDFD_GET_INFO = 0xC040FF0B   # _IOWR(0xFF, 11, struct pidfd_info), 64 bytes (PIDFD_INFO_SIZE_VER0)
PIDFD_INFO_CREDS_CGROUPID = 0x6


def pidfd_info_check(release=None, ioctl=fcntl.ioctl):
    """{'status', 'saw', 'fix'}: whether this kernel answers PIDFD_GET_INFO on a pidfd of this process"""
    release = release or platform.release()
    try:
        fd = os.pidfd_open(os.getpid())
    except OSError as e:
        return {'status': 'warn', 'saw': 'cannot open a pidfd (%s)' % e.strerror,
                'fix': 'ask the box admin why pidfd_open fails, then rerun frostline doctor'}
    try:
        ioctl(fd, PIDFD_GET_INFO, bytearray(struct.pack('=QQ12I', PIDFD_INFO_CREDS_CGROUPID, 0, *[0] * 12)), True)
        return {'status': 'ok', 'saw': 'PIDFD_GET_INFO answered (%s)' % release, 'fix': None}
    except OSError as e:
        if e.errno in (errno.ENOTTY, errno.EINVAL, errno.EOPNOTSUPP):
            return {'status': 'warn',
                    'saw': '%s has no PIDFD_GET_INFO ioctl (%s): headless XCTest (`frostline test ... --headless`) and '
                           '`device spawn` refuse; launches and the other verbs work' % (release, errno.errorcode.get(e.errno, e.errno)),
                    'fix': '%s   (Linux 6.13+ has PIDFD_GET_INFO; the current Ubuntu 24.04 HWE and cloud kernels have it)'
                           % kernel_upgrade(release)}
        return {'status': 'warn', 'saw': 'PIDFD_GET_INFO probe failed: %s' % e.strerror,
                'fix': 'ask the box admin to check PIDFD_GET_INFO access, then rerun frostline doctor'}
    finally:
        os.close(fd)


# item 7 (MEASURED 2026-12-19 on Debian 13's 6.12.122+deb13-cloud-arm64, kit 4.38.47): mldr names every Mach VM_PROT_NONE
# reservation with prctl(PR_SET_VMA, PR_SET_VMA_ANON_NAME) and finds it again by that name (vm_guard_reserve_none, darling
# series 0059). A kernel built without CONFIG_ANON_VMA_NAME answers EINVAL; the guard fails closed and the first guest
# (DisplayHost) aborts about 0.4 ms after exec, so no app can start. No kernel version implies the option: it is a build
# choice (Ubuntu's aws and azure kernels have it; every Debian 13 arm64 kernel, 6.12 and trixie-backports 7.3, leaves it off).
# PR_SET_VMA is "SVMA" as a big-endian word (include/uapi/linux/prctl.h). Ask the running kernel: name one anonymous page, then look for the name in /proc/self/maps. install.sh's `vma name row` runs
# this same text (test_vma_name_check compares them); anything but "ok" refuses there, as Landlock's row does.
VMA_NAME_PROBE = (
    'import ctypes,mmap,os\n'
    'l=ctypes.CDLL(None,use_errno=True); l.mmap.restype=ctypes.c_void_p\n'
    'l.mmap.argtypes=[ctypes.c_void_p,ctypes.c_size_t,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_long]\n'
    'n=os.sysconf("SC_PAGE_SIZE"); a=l.mmap(None,n,0,mmap.MAP_PRIVATE|mmap.MAP_ANONYMOUS,-1,0)\n'
    'if a is None or a==ctypes.c_void_p(-1).value: raise SystemExit("error:mmap "+os.strerror(ctypes.get_errno()))\n'
    'r=l.prctl(int.from_bytes(b"SVMA","big"),0,ctypes.c_ulong(a),ctypes.c_ulong(n),b"frostline-probe"); e=ctypes.get_errno()\n'
    'named=any(x.rstrip().endswith("[anon:frostline-probe]") for x in open("/proc/self/maps"))\n'
    'print("ok" if r==0 and named else "missing:"+os.strerror(e) if r and e==22 else "error:"+(os.strerror(e) if r else "name not in maps"))')
VMA_NAME_FIX = ('boot a kernel built with CONFIG_ANON_VMA_NAME=y: the Ubuntu 24.04 and 26.04 cloud kernels have it (MEASURED on '
                'linux-aws and linux-azure); no Debian 13 kernel does (6.12 and trixie-backports 7.3 leave it off), so on Debian '
                'use Ubuntu 24.04 or newer, or build your own kernel with it')


def _vma_name_probe() -> str:
    """VMA_NAME_PROBE's answer, run in a fresh interpreter so the named page never lives in doctor's own process"""
    p = subprocess.run([sys.executable, '-I', '-c', VMA_NAME_PROBE], capture_output=True, text=True, timeout=30)
    return p.stdout.strip() or (p.stderr.strip().splitlines() or ['no answer'])[-1]


def vma_name_check(release: str | None = None, probe: Callable[[], str] = _vma_name_probe) -> dict[str, Any]:
    """{'status', 'saw', 'fix'}: whether this kernel names anonymous memory (CONFIG_ANON_VMA_NAME), which mldr's VM guard needs"""
    release = release or platform.release()
    try:
        got = probe()
    except (OSError, subprocess.SubprocessError) as e:
        got = f'error:{e}'
    got = re.sub(r'[^ -~]', '', got)[:200]
    if got == 'ok':
        return {'status': 'ok', 'saw': f'names anonymous memory ({release})', 'fix': None}
    if got.startswith('missing:'):
        return {'status': 'fail', 'saw': f'{release} cannot name anonymous memory (prctl PR_SET_VMA_ANON_NAME: {got[8:]}): this '
                "kernel was built without CONFIG_ANON_VMA_NAME, mldr's VM guard fails closed and every app aborts at start",
                'fix': VMA_NAME_FIX}
    return {'status': 'fail', 'saw': f"could not ask {release} whether it names anonymous memory ({got.removeprefix('error:')}); "
            "mldr's VM guard needs CONFIG_ANON_VMA_NAME", 'fix': 'put that right, or ' + VMA_NAME_FIX}


def launch_namespace_check(cfg):
    """The Landlock guard of a device tree: the namespace service applies it (frostline_nsd.py), the kernel's ABI bounds it."""
    import importlib.util

    nsg = Path(cfg.stack) / 'tools/frostline_nsguard.py'
    if not cfg.installed or not nsg.is_file():
        return None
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
    except Exception:   # noqa: BLE001 - reported
        return _check('launch namespace', 'fail', 'cannot load the installed namespace helper', 'reinstall the kit')
    if abi < 6:   # frostline_nsd.py prepare_tree refuses every device below ABI 6 (MEASURED 12-18 on 6.8: "Landlock ABI 4 cannot scope ...")
        return _check('launch namespace', 'fail', f"Landlock ABI {abi}: every device refuses, because ABI 6 (Linux 6.12) is what stops "
                      "a device from signalling, or reaching the abstract sockets of, processes outside it", kernel_upgrade(platform.release()))
    return _check('launch namespace', 'ok', f"the account's own namespace (no capability in a device tree). Landlock ABI {abi} scopes signals.")


NFT = '/usr/sbin/nft'
WALLS = {'local-wall.why': "this machine's local services (databases, dev servers, debug ports), though it asked for a localhost of its own",   # frostline_nsd.py LOCAL_WHY
         'cloud-guard.why': "the addresses where a cloud answers with this machine's identity"}      # CLOUD_WHY


def device_walls_check(cfg: 'Config', run: str = '/run/frostline-nsd') -> dict[str, Any] | None:
    """Whether the namespace service keeps the devices from what is the machine's own (frostline_forward_lease.py LocalWall, CloudGuard), and
    whose localhost this account's devices have."""
    if not cfg.installed:
        return None
    import frostline_config as FC
    if not os.access(NFT, os.X_OK):
        return _check('device walls', 'warn', f'nftables is not installed: a device can reach {WALLS["cloud-guard.why"]}, and up --own-localhost starts nothing',
                      'sudo apt install nftables   (then start the devices again)')
    broken = {}
    for name in WALLS:
        try:
            broken[name] = Path(run, name).read_text().strip()
        except OSError:   # never written: nothing has failed
            continue
    broken = {name: why for name, why in broken.items() if why}
    if broken:
        return _check('device walls', 'warn', '; '.join(f'a device can reach {WALLS[name]}: {why[:300]}' for name, why in broken.items()),
                      'journalctl -u frostline-nsd; put the reason right, then start the devices again')
    whose = (f'your account gives every launch a localhost of its own ({FC.OWN_LOCALHOST_FILE})' if FC.account_own_localhost() else
             "an app's localhost is this machine, as in Apple's simulator (frostline up --own-localhost gives one launch a localhost of its own)")
    return _check('device walls', 'ok', "a device does not reach a cloud's metadata addresses; " + whose)


TEAM_JSON = '/etc/frostline/team.json'
# servebox/team.go: AccountRE and the member port range. ReadTeam refuses a whole record with an entry outside them, so serve does
# not start on it; doctor skips such an entry and says the record is damaged, and never prints its name (it goes into advice an
# administrator pastes after sudo: SEC-3439 FU-1).
ACCOUNT_RE = re.compile(r'[a-z_][a-z0-9_-]{0,31}')
MEMBER_PORTS = range(7401, 7500)


def read_team(team_path: str = TEAM_JSON) -> tuple[dict[str, Any] | None, str | None]:
    """(team.json's valid members, what is wrong with the record). (None, None): no team.json, a personal box. (members, None):
    a record serve reads. Otherwise the second item says why serve would refuse it (unreadable, not JSON, the wrong shape, an
    entry outside servebox's rules), and the first holds the valid entries, if any. The members' serve ports live here
    (servebox/team.go ReadTeam: {"v": 1, "box_slots": N, "members": {NAME: {"uid", "port", ...}}}); the old
    /etc/frostline/serve-ports map is gone, and reading it left both checks below silent on every box."""
    path = Path(team_path)
    if not os.path.lexists(path):
        return None, None
    if path.is_symlink():
        return None, 'is a symlink'
    try:
        data = json.loads(path.read_text())
    except OSError as e:
        return None, f'cannot be read ({e.strerror or e})'
    except ValueError:
        return None, 'is not JSON'
    if not isinstance(data, dict):
        return None, 'is not a team record'
    members = data.get('members')
    if members is None:
        return {}, None
    if not isinstance(members, dict):
        return None, 'is not a team record'
    valid = {
        name: entry
        for name, entry in members.items()
        if ACCOUNT_RE.fullmatch(name)
        and isinstance(entry, dict)
        and type(entry.get('uid')) is int
        and entry['uid'] >= 1
        and type(entry.get('port')) is int
        and entry['port'] in MEMBER_PORTS
    }
    bad = len(members) - len(valid)
    return valid, (f'has {bad} member entr{"y" if bad == 1 else "ies"} serve refuses (a name, uid or port out of its rules)' if bad else None)


def team_members(team_path: str = TEAM_JSON) -> dict[str, Any] | None:
    """team.json's valid members (name -> entry), or None off a team box or when the record cannot be read."""
    return read_team(team_path)[0]


def team_record_check(team_path: str = TEAM_JSON) -> dict[str, Any] | None:
    """a team.json that exists but serve would refuse: doctor names the file instead of staying silent."""
    _, problem = read_team(team_path)
    if not problem:
        return None
    return _check('team record', 'warn', f"{team_path} {problem}: every member's serve refuses to start on it",
                  f'look at it with sudo ls -l {shlex.quote(str(team_path))}: it must be root\'s, a regular file, mode 0644, written by sudo frostline team')


def serve_port_check(
    team_path: str = TEAM_JSON,
    tcp_files: tuple[str, ...] = ('/proc/net/tcp', '/proc/net/tcp6'),
) -> dict[str, Any] | None:
    """W2-serve (REVIEW-1684b A4): a member's port in team.json only reserves it among cooperating serves. Another account can
    still listen on a member's port first; the member's serve then cannot start (a squatter never sees a token or an invite
    code: clients pin the serve's key). This names that case, by the uid team.json lists for the member (the uid serve must run
    as: servebox MemberPort). Only a team box has member ports (no team.json, or no members, returns None). A port nobody
    listens on is not this check's business (the unit's state is)."""
    members = team_members(team_path)
    if not members:
        return None
    ports = {member: (entry['uid'], entry['port']) for member, entry in members.items()}
    if not ports:
        return None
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
    for member, (own, port) in sorted(ports.items()):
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
        f"find the listener with: sudo ss -ltnp 'sport = :{port}', stop it by its pid, then "
        f"sudo systemctl --machine={first}@.host --user restart frostline-serve.service",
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


def lending_check() -> dict[str, Any] | None:
    """root 12-09: a team box whose shared-memory bounds do not hold (frostline_arbiter.unbounded) lends nothing past a share, and its
    shared cache builds within the member's share: one warning that names the bound that does not hold (`slot.status` lending_off;
    another member's runtime folder is not named). None where it lends, on a personal box, or with no arbiter to ask."""
    import frostline_memshare as MS
    why = (MS.slot_status() or {}).get('lending_off')
    if not why:
        return None
    return _check('memory lending', 'warn', 'off: %s: nothing is lent past your share, and the shared cache builds within it' % why,
                  'an administrator runs install.sh --team again: its terminal says what bounds each shared tmpfs')


def old_serve_check(proc: str = '/proc') -> dict[str, Any] | None:
    """`frostline doctor`: warn about a Python serve still running from an older kit; None when there is none."""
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
    team_path: str = TEAM_JSON, scope_path: str = '/proc/sys/kernel/yama/ptrace_scope'
) -> dict[str, Any] | None:
    """REVIEW-1712b S3: on a team box a member's serve and the processes it asks for (the MCP broker's front, Python, the worker)
    run as one uid. With kernel.yama.ptrace_scope 0 a compromised serve could write /proc/PID/mem of those processes, so the
    serve is no longer a different thing from the member. Ubuntu defaults to 1. None off a team box or when the kernel has no Yama."""
    if not team_members(team_path):
        return None
    try:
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
    worker) started as the account that runs this check, which is the account code mode runs as: the core is each account's own
    since the per-user core (#1879), so there is no service account to skip it for (seal audit 12-04). The Go front runs it
    (`_sandbox-check`, cli/coderun.SandboxCheck) and prints the row."""
    del cfg
    front = Path(__file__).resolve().parents[2] / 'libexec/frostline-client/frostline-linux-arm64'
    try:
        done = subprocess.run([str(front), '_sandbox-check'], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors='replace', timeout=60)
        row = json.loads(done.stdout.strip().splitlines()[-1])
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired) as error:
        return _check('code mode sandbox', 'fail', f'the sandbox self-check did not answer: {error}',
                      'frostline report --out /tmp   (attach the bundle to an issue)')
    return row if isinstance(row, dict) else _check('code mode sandbox', 'fail', 'the sandbox self-check answered no row')


def _tree_verifier() -> ModuleType | None:
    """The runtime inputs' own tree verifier (verify_extract.py): the kit's infra copy, or, only in a repository checkout
    (canon/stack/tools), the repository's: in a kit the folder above it is not the kit's. None if absent."""
    here = Path(__file__).resolve()
    repo = [here.parents[3] / 'runtime/arm-inputs'] if here.parents[2].name == 'canon' else []
    for d in (here.parents[2] / 'infra/runtime-verdict10/arm-inputs', *repo):
        f = d / 'verify_extract.py'
        if f.is_file():
            import importlib.util as _ilu
            spec = _ilu.spec_from_file_location('frostline_verify_extract', f)
            if spec is None or spec.loader is None:
                return None
            m = _ilu.module_from_spec(spec)
            spec.loader.exec_module(m)
            return m
    return None


def runtime_tree_check(machine: dict[str, Any], verifier: ModuleType | None = None) -> dict[str, Any] | None:
    """The composed runtime against the manifest derive wrote for it, with the verifier every launch runs first (runtime-before).
    A tree that check refuses fails every launch in about 2 s, so it fails here too, and so does the installer's Self-test
    (dogfood 12-14: a fresh box's tree root took the installer's umask; doctor said ready and every `up` was refused). About
    0.25 s. None: no verifier in this tree, or no derived runtime recorded."""
    verifier = verifier or _tree_verifier()
    path = ((machine.get('derived') or {}).get('runtime') or {}).get('path')
    if verifier is None or not path:
        return None
    fix = 'run the installer again (sudo bash ./install-*.sh --yes): it derives the runtime again and puts the tree right'
    d = Path(path)
    try:
        lines = (d / 'manifest.jsonl').read_text().splitlines()
        entries, trailer = [json.loads(x) for x in lines[1:-1]], json.loads(lines[-1])
        res = verifier.verify_tree(str(d / 'simruntime'), entries, trailer)
    except (OSError, ValueError, KeyError, IndexError) as e:
        return _check('runtime tree', 'fail', f'cannot check {d} ({type(e).__name__}); every launch checks it first', fix)
    if res.get('pass'):
        return _check('runtime tree', 'ok', f'{len(entries)} entries match the manifest')
    unlisted = [{'kind': 'unlisted entry', 'path': p} for p in (res.get('unlisted') or [])[:1]]
    first = (res.get('mismatches') or unlisted or [{}])[0]
    what = '%s of %s' % (first.get('kind', '?'), first.get('path') or 'the tree root')
    n = res.get('mismatch_count', 0) + res.get('unlisted_count', 0)
    return _check('runtime tree', 'fail', f'{n} of {len(entries)} entries differ from the manifest (first: {what}); '
                  'every launch refuses this tree', fix)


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
    new_enough = (kmaj, kmin) >= (6, 12)   # install.sh's floor: devices need Landlock ABI 6 (SEC-3442 F4: the two agree)
    out.append(_check('kernel', 'ok' if new_enough else 'fail', k, None if new_enough else f'needs Linux 6.12 or newer: {kernel_upgrade(k)}'))
    pq = procmap_query_check(k)
    out.append(_check('kernel PROCMAP_QUERY', pq['status'], pq['saw'], pq['fix']))
    vn = vma_name_check(k)
    out.append(_check('kernel VMA names', vn['status'], vn['saw'], vn['fix']))
    pi = pidfd_info_check(k)
    out.append(_check('kernel PIDFD_GET_INFO', pi['status'], pi['saw'], pi['fix']))
    ps = os.sysconf('SC_PAGE_SIZE')
    out.append(_check('page size', 'ok' if ps == 4096 else 'fail', '%d bytes' % ps,
                      None if ps == 4096 else 'boot a 4 KiB-page kernel (16K/64K kernels cannot run Darling arm64)'))
    out.append(cpus_check())
    try:
        mem = int(next(l for l in open('/proc/meminfo') if l.startswith('MemTotal')).split()[1]) / 1048576
    except (OSError, StopIteration, ValueError):
        mem = 0
    out.append(_check('memory', 'ok' if mem * 1024 >= WARN_MEM_MIB else 'warn' if mem * 1024 >= FLOOR_MEM_MIB else 'fail', '%.1f GiB' % mem,
                      None if mem * 1024 >= WARN_MEM_MIB else 'setup and a launch together need about 6 GiB; an 8 GiB machine is the '
                      'floor, 12 GiB or more is recommended, 16 GiB is the tested size'))
    out.append(kernel_limits_check())
    try:
        free = shutil.disk_usage(state if state.exists() else '/').free / 1e9
    except OSError:
        free = 0
    ready = (state / 'machine.json').is_file()
    import frostline_config as FC
    import frostline_gc as GC
    need_free = 40 if not ready else FC.min_free_gb(cfg) if cfg.installed else FC.LAUNCH_FLOOR_GB
    out.append(_check('disk', 'ok' if free >= need_free else 'fail', '%.0f GB free in %s' % (free, state),
                      None if free >= need_free else GC.floor_check(free, need_free)[2] if ready else
                      f'free up space: df -h {state}   (setup needs about 30 GB at its peak)'))
    try:
        GC.pins(state)
    except GC.PinsUnreadable as e:   # said here before the disk is full, as no clean-up removes anything meanwhile
        out.append(_check('kept runs', 'warn', str(e), e.words))
    # tooling lane (audit row 12): free space against the floor launches refuse below (the check above is setup's need)
    try:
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
                              None if ok else _get_runtime()))
            if ok and (tree := runtime_tree_check(m)) is not None:
                out.append(tree)
        except (OSError, ValueError, KeyError) as e:
            out.append(_check('runtime', 'fail', 'machine.json unreadable (%s)' % type(e).__name__, 'frostline setup --derive'))
    else:
        layer = Path(cfg.cache) / 'runtimes' / _runtimes().default_setup_key()
        # the download kit fetches the runtime (frostline_fetch.py beside this file); the import-only kit takes the user's copy
        download = (Path(__file__).resolve().parent / 'frostline_fetch.py').is_file()
        get = _get_runtime() + ('' if download else ' --import-from PATH')
        out.append(_check('runtime', 'fail', 'not set up yet' if not layer.is_dir() else 'set up, launch inputs not prepared',
                          get if not layer.is_dir() else 'frostline setup --derive'))
        if download:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import frostline_fetch
            for host in frostline_fetch.HOSTS:
                try:
                    socket.create_connection((host, 443), timeout=4).close()
                    out.append(_check('network', 'ok', '%s:443 reachable' % host))
                except OSError as e:
                    out.append(_check('network', 'fail', "can't reach %s:443 (%s)" % (host, e.__class__.__name__),
                                      'allow outbound HTTPS to ' + ' and '.join(frostline_fetch.HOSTS)))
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
    out += [check for check in (launch_namespace_check(cfg), device_walls_check(cfg)) if check]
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
                      'Pillow and numpy present' if not miss else 'missing %s: frostline test flow cannot check drawn content' % ' and '.join(miss),
                      None if not miss else 'sudo apt install python3-pil python3-numpy'))
    if cfg.installed:
        try:
            record = team_record_check()
            if record:
                out.append(record)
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
            lending = lending_check()
            if lending:
                out.append(lending)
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
        out.append(_check('last launch', 'warn', 'failed: %s' % (s.get('reason') or '?')[:100], 'frostline autopsy --run %s' % s.get('run')))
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
