#!/usr/bin/env python3
"""frostline_client.py (devx DX-0006): `frostline ...` from any account on an installed box.

The CLI itself always runs as the service user (it owns the 0700 state directory, its systemd --user units and the
launch prefixes). This client runs as you and hands each command over with sudo (install.sh adds one NOPASSWD rule for
the installing admin, for exactly /opt/frostline/bin/frostline as the service user). Files stay on your side:

  frostline add PATH        PATH is read with your permissions and streamed over (a .app, .zip or .tar.gz)
  frostline screenshot [P]  the PNG is written by you: P, or ./frostline-HHMMSS.png
  frostline up ...          on a terminal, the first screen is saved next to you the same way

Everything else is passed through unchanged (stdin, stdout, stderr, exit code), including `frostline mcp`.
Output: JSON when your stdout is not a terminal or with --json, else plain lines (FROSTLINE_OUTPUT is passed on).
"""
import json
import os
import subprocess
import sys
import tarfile
import time
from pathlib import Path

HOME = os.environ.get('FROSTLINE_HOME') or '/opt/frostline'
SVC = (Path('/etc/frostline/user').read_text().strip() if Path('/etc/frostline/user').is_file() else 'frostline')
BIN = os.path.join(HOME, 'bin/frostline')
sys.path.insert(0, os.path.join(HOME, 'stack/tools'))


def sudo_argv(args, interactive):
    base = ['sudo'] + ([] if interactive else ['-n']) + ['-u', SVC, '-H', BIN]
    return base + list(args)


def env_for(json_out):
    env = dict(os.environ, FROSTLINE_OUTPUT='json' if json_out else 'human',
               FROSTLINE_CALLER=os.environ.get('USER') or os.environ.get('LOGNAME') or '')
    return env


def local_png(stem):
    name = '%s-%s.png' % (stem, time.strftime('%H%M%S'))
    for d in (Path.cwd(), Path.home(), Path('/tmp')):
        if os.access(d, os.W_OK):
            return d / name
    return Path('/tmp') / name


def fetch_png(interactive, dest):
    p = subprocess.run(sudo_argv(['screenshot', '-'], interactive), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       env=env_for(True))
    if p.returncode or not p.stdout.startswith(b'\x89PNG'):
        return None, p.stderr.decode(errors='replace').strip().splitlines()[-1:] or ['']
    Path(dest).write_bytes(p.stdout)
    return str(dest), None


def main():
    import frostline_human as H
    argv, flags = H.strip_global_flags(sys.argv[1:])
    json_out = H.wants_json(flags['json'])
    interactive = sys.stdin.isatty()
    passthrough = list(sys.argv[1:])
    if not argv or argv[0] not in ('add', 'screenshot', 'up'):
        os.execvpe('sudo', sudo_argv(passthrough, interactive), env_for(json_out))
    cmd = argv[0]
    if cmd == 'add' and len(argv) > 1 and argv[1] != '-':
        src = Path(argv[1]).expanduser()
        rest = argv[2:]
        if not src.exists():
            msg = {'ok': False, 'cmd': 'add', 'error': 'usage', 'message': 'no file or folder at %s' % src, 'next': 'frostline add path/to/MyApp.app'}
            print(json.dumps(msg)) if json_out else sys.stderr.write('x No file or folder at %s.\n  Next:  frostline add path/to/MyApp.app\n' % src)
            sys.exit(2)
        name = None
        if '--name' not in rest:
            name = src.name.split('.app')[0] if src.suffix == '.app' else None
        sig = None if '--force' in rest else H.source_sig(src)   # lab 4 L4-0136: an unchanged build is kept without streaming it
        argv2 = ['add', '-', '--from-name', src.name] + rest + (['--name', name] if name else []) + (['--source-sig', sig] if sig else []) + \
            (['--json'] if flags['json'] else []) + (['-q'] if flags['quiet'] else []) + (['-v'] if flags['verbose'] else [])
        p = subprocess.Popen(sudo_argv(argv2 + ['--json'], False), stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env_for(True))
        try:
            if src.is_dir():
                with tarfile.open(fileobj=p.stdin, mode='w|') as t:
                    t.add(str(src), arcname=src.name, filter=lambda ti: None if Path(ti.name).name.startswith('._') else ti)
            else:
                with open(src, 'rb') as f:
                    while b := f.read(1 << 20):
                        p.stdin.write(b)
            p.stdin.close()
        except BrokenPipeError:
            pass
        except PermissionError as e:
            p.kill()
            sys.stderr.write('x You cannot read %s (%s).\n' % (src, e.strerror))
            sys.exit(2)
        out = p.stdout.read().decode(errors='replace').strip().splitlines()
        rc = p.wait()
        try:
            o = json.loads(out[-1])
        except (ValueError, IndexError):
            sys.stdout.write('\n'.join(out) + '\n')
            sys.exit(rc)
        if json_out:
            print(json.dumps(o))
            sys.exit(rc)
        import frostline_ui as U
        ui = U.UI(json_out=False)
        if o.get('ok'):
            w = o.get('warm') or {}
            if w.get('screenshot'):   # copy the first screen next to you (the state directory is the service user's)
                q = subprocess.run(sudo_argv(['_shot', os.path.basename(w['screenshot'])], interactive), stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, env=env_for(True))
                if q.returncode == 0 and q.stdout.startswith(b'\x89PNG'):
                    dest = local_png(Path(w['screenshot']).stem)
                    dest.write_bytes(q.stdout)
                    w['screenshot'] = str(dest)
            print('\n'.join(H.render(ui, 'add', o)))
        else:
            sys.stderr.write('\n'.join(H.failure(ui, 'add', o.get('error'), o.get('message'), o)) + '\n')
        sys.exit(rc)
    if cmd == 'screenshot' and not json_out or (cmd == 'screenshot' and len(argv) > 1 and argv[1] != '-'):
        dest = Path(argv[1]).expanduser() if len(argv) > 1 and argv[1] != '-' else local_png('frostline')
        if len(argv) > 1 and argv[1] == '-':
            os.execvpe('sudo', sudo_argv(passthrough, interactive), env_for(True))
        path, err = fetch_png(interactive, dest)
        if json_out:
            print(json.dumps({'ok': bool(path), 'cmd': 'screenshot', 'path': path, 'message': err and err[0]}))
        elif path:
            print('+ Saved %s' % path if not sys.stdout.encoding.lower().startswith('utf') else '✓ Saved %s' % path)
        else:
            sys.stderr.write('x No screenshot: %s\n  Next:  frostline status\n' % (err[0] if err else 'no session'))
        sys.exit(0 if path else 3)
    if cmd == 'up' and not json_out:
        # run the launch with JSON on stdout (live progress still draws on your terminal's stderr), then render here
        p = subprocess.run(sudo_argv(passthrough + ['--json'], interactive), stdout=subprocess.PIPE, env=env_for(True))
        out = p.stdout.decode(errors='replace').strip().splitlines()
        try:
            o = json.loads(out[-1])
        except (ValueError, IndexError):
            sys.stdout.write('\n'.join(out) + '\n')
            sys.exit(p.returncode)
        import frostline_ui as U
        ui = U.UI(json_out=False)
        if o.get('ok'):
            stem = ((o.get('app') or {}).get('display') or Path((o.get('app') or {}).get('app_name') or 'app').stem).replace(' ', '-').lower()
            path, _ = fetch_png(interactive, local_png(stem))
            o['screenshot'] = path
            o['mcp'] = H.mcp_line(None)
            print('\n'.join(H.render(ui, 'up', o)))
        else:
            sys.stderr.write('\n'.join(H.failure(ui, 'up', o.get('error'), o.get('message'), o)) + '\n')
        sys.exit(p.returncode)
    os.execvpe('sudo', sudo_argv(passthrough, interactive), env_for(json_out))


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
