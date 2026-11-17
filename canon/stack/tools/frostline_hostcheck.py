"""frostline_hostcheck.py (devx DX-0005): `frostline doctor` with no launch to explain checks this machine instead.

Each check says ok / warn / fail, one line of what it saw, and for anything not ok the exact command that fixes it.
Nothing is changed. Read-only and fast (about 1 s; the kit check hashes the kit's files).
"""
import json
import os
import platform
import shutil
import socket
import subprocess
from pathlib import Path


def _check(name, status, saw, fix=None):
    return {'name': name, 'status': status, 'saw': saw, 'fix': fix}


def run(cfg, read_session=None):
    out = []
    state = Path(cfg.state)
    svc = os.environ.get('USER') or 'frostline'
    arch = platform.machine()
    out.append(_check('arch', 'ok' if arch == 'aarch64' else 'fail', arch,
                      None if arch == 'aarch64' else 'Frostline runs on arm64 Linux only (for example Azure Dpsv6, AWS Graviton).'))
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
    out.append(_check('memory', 'ok' if mem >= 15 else 'warn' if mem >= 8 else 'fail', '%.1f GiB' % mem,
                      None if mem >= 15 else 'setup and a launch together need about 6 GiB; 15+ GiB is the tested size'))
    try:
        free = shutil.disk_usage(state if state.exists() else '/').free / 1e9
    except OSError:
        free = 0
    ready = (state / 'machine.json').is_file()
    need_free = 10 if ready else 40
    out.append(_check('disk', 'ok' if free >= need_free else 'fail', '%.0f GB free in %s' % (free, state),
                      None if free >= need_free else 'free up space: %s (setup needs about 30 GB at its peak, launches about 5 GB)' %
                      ('sudo journalctl --vacuum-size=200M; frostline down' if ready else 'df -h %s' % state)))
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
    worst = 'fail' if any(c['status'] == 'fail' for c in out) else 'warn' if any(c['status'] == 'warn' for c in out) else 'ok'
    return {'ok': worst != 'fail', 'status': worst, 'checks': out}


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
