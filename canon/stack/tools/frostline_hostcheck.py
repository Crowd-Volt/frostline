"""frostline_hostcheck.py (devx DX-0005): `frostline doctor` with no launch to explain checks this machine instead.

Each check says ok / warn / fail, one line of what it saw, and for anything not ok the exact command that fixes it.
Nothing is changed. Read-only and fast (about 1 s; the kit check hashes the kit's files).
"""
import json
import os
import platform
import shlex
import shutil
import socket
import subprocess
from pathlib import Path


# canon4.37.9 (setup 5): the memory floors of kit/install.sh (FLOOR_MEM_MIB, WARN_MEM_MIB there; tests/test_floors.py compares
# the two files). In MiB of MemTotal: a machine sold as 8 GiB reports about 7.7 GiB, one sold as 12 GiB about 11.6 GiB.
FLOOR_MEM_MIB = 7400    # an 8 GiB machine: below this, fail
WARN_MEM_MIB = 11400    # below a 12 GiB machine: warn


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
        return {'status': 'warn', 'saw': 'no CPU feature list in %s' % cpuinfo, 'fix': None, 'missing_required': [],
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


def launch_namespace_check(cfg):
    nsg = Path(cfg.stack) / 'tools/frostline_nsguard.py'
    if not cfg.installed or not nsg.is_file():
        return None
    import pwd
    svc = pwd.getpwuid(os.geteuid()).pw_name
    try:
        probe = subprocess.run(['/usr/bin/sudo', '-n', '-l', '/usr/bin/python3', '-B', str(nsg),
                                'run', '--', '/usr/bin/env', 'true'], capture_output=True, text=True, timeout=10)
        if probe.returncode == 0:
            return _check('launch namespace', 'ok', 'helper allowed through sudo')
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
    out.append(_check('kernel', 'ok' if (kmaj, kmin) >= (6, 8) else 'fail', k, None if (kmaj, kmin) >= (6, 8) else 'upgrade to a 6.8+ kernel (Ubuntu 24.04 ships one)'))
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
    if ready:
        try:
            m = json.loads((state / 'machine.json').read_text())
            rb = Path(m['runtime_base']['path'])
            ok = (rb / 'receipt.json').is_file()
            out.append(_check('runtime', 'ok' if ok else 'fail', 'iOS 26.5 (23F77) at %s' % rb if ok else 'machine.json names a missing runtime',
                              None if ok else 'frostline setup'))
        except (OSError, ValueError, KeyError) as e:
            out.append(_check('runtime', 'fail', 'machine.json unreadable (%s)' % type(e).__name__, 'frostline setup --derive'))
    else:
        layer = Path(cfg.cache) / 'runtimes' / 'ios-26.5-23F77-arm64'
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
        p = subprocess.run(['sudo', '-n', '-l'], capture_output=True, text=True)
        ok = 'killrun.py' in p.stdout
        out.append(_check('teardown helper', 'ok' if ok else 'warn', 'sudo rule for killrun present' if ok else 'no sudo rule for killrun',
                          None if ok else 'sudo ./install.sh --yes --kit KIT.tar   (writes /etc/sudoers.d/frostline)'))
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
