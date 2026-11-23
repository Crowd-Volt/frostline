#!/usr/bin/env python3
"""frostline_client.py (devx DX-0006): `frostline ...` from any account on an installed box.

The CLI itself always runs as the service user (it owns the 0700 state directory, its systemd --user units and the
launch prefixes). This client runs as you and hands each command over with sudo (install.sh adds one NOPASSWD rule for
the installing admin, for exactly /opt/frostline/bin/frostline as the service user). Files stay on your side:

  frostline add PATH        PATH is read with your permissions and streamed over (a .app, .zip or .tar.gz)
  frostline screenshot [P]  the PNG is written by you: P, or ./frostline-HHMMSS.png
  frostline up ...          on a terminal, the first screen is saved next to you the same way

  frostline up --app P / relaunch --app P / test TARGET [--xctestrun F] [--junit OUT]
                            (lab 3 v50) a path the service user cannot read (a mode-750 home) is copied, as you, to
                            /var/tmp/frostline-stage-UID/ first; --junit is written there and copied back to you
  frostline report / record (L4-0189) written into a private stage by the CLI, then copied into your directory by you, so
                            the bundle and the frames are your files (a directory you cannot write is refused up front)
  frostline exec ...        (lab 3 v50) the --map dirs, a host PROGRAM, --report and --diag are staged under
                            /var/tmp/frostline-exec-UID/ (the service user cannot read a mode-750 home), the tool runs
                            with umask 000, and what it wrote comes back into your directories as your own files

  frostline flow F.yaml     (L4-0225) a flow folder the service user cannot read is staged as you; --output comes back as
                            your files; --env-file FILE (yours, mode 600) is read by you and streamed on stdin
  --device NAME / FROSTLINE_DEVICE
                            (L4-0225) passed on as --device on every hand-over (sudo does not keep FROSTLINE_DEVICE on
                            installs before 4.36, and `screenshot PATH --device X` lost it: MEASURED by the build stream)

Everything else is passed through unchanged (stdin, stdout, stderr, exit code), including `frostline mcp`.
sudo is always /usr/bin/sudo (a build system may put a refusing `sudo` first on PATH).
Output: JSON when your stdout is not a terminal or with --json, else plain lines (FROSTLINE_OUTPUT is passed on).
"""
import argparse
import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

ENTRY = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'frostline_client.py')   # the command's entry point: it runs from the bytecode cache

HOME = os.environ.get('FROSTLINE_HOME') or '/opt/frostline'


def _recorded_service_user():
    try:
        return Path('/etc/frostline/user').read_text().strip() or 'frostline'
    except OSError:   # missing, or a record this account cannot read: the name every kit defaults to; `svc` and `job` refuse in that case (they say why)
        return 'frostline'


SVC = os.environ.get('FROSTLINE_SERVICE_USER') or _recorded_service_user()
BIN = os.path.join(HOME, 'bin/frostline')
# lab 3 v50: never whatever `sudo` is first on PATH (swift-build's bin/ has a refusing stub; MEASURED by the build stream)
SUDO = next((s for s in ('/usr/bin/sudo', '/bin/sudo', '/usr/local/bin/sudo') if os.access(s, os.X_OK)), '/usr/bin/sudo')
sys.path.insert(0, os.path.join(HOME, 'stack/tools'))


DEVICE_ARG = None   # lab 4 L4-0225: --device NAME (or FROSTLINE_DEVICE, or saved default device), handed over explicitly on every sudo call


def read_default_device():
    """the device of this caller's agent session (FROSTLINE_SESSION, or the `frostline mcp` connection's own), or None without one.
    B2 (root's ruling 1, 11-20): the default device belongs to a session, never to the account"""
    import frostline_session as SES
    import frostline_users as USERS
    try:
        name = SES.device()
    except SES.SessionError:
        return None
    return None if not name or USERS.device_name_error(name, allow_auto=False) else name


def write_default_device(name):
    """`use NAME`: the session's device becomes NAME (None puts it back to a-<id>); False without a session"""
    import frostline_session as SES
    import frostline_users as USERS
    if name and USERS.device_name_error(name, allow_auto=False):
        return False
    try:
        rec = SES.current()
    except SES.SessionError:
        return False
    return bool(rec) and SES.set_device(rec['id'], name)


def clear_default_device():
    return write_default_device(None)


def use_as_caller(argv, json_out):
    """`frostline use [NAME | --clear]`: show, set or clear the device of this caller's agent session (it needs a session)"""
    import frostline_session as SES
    import frostline_users as USERS
    args = argv[1:]
    try:
        rec = SES.current()
    except SES.SessionError as e:
        return _out_fail('use', json_out, str(e), 'frostline session start', code=2, error='usage')
    if not rec:
        return _out_fail('use', json_out, 'no agent session: the default device belongs to a session, not to the account',
                         'eval $(frostline session start)   (or FROSTLINE_SESSION=ID in the environment, or --device NAME on each call)',
                         code=2, error='usage')
    if not args:
        cur = SES.device()
        out = {'ok': True, 'cmd': 'use', 'default_device': cur, 'session': rec['id']}
        print(json.dumps(out) if json_out else 'Session %s: default device %s' % (rec['id'], cur))
        return 0
    if args == ['--clear']:
        write_default_device(None)
        out = {'ok': True, 'cmd': 'use', 'default_device': SES.device(), 'session': rec['id']}
        print(json.dumps(out) if json_out else '+ Session %s is back on %s' % (rec['id'], SES.device()))
        return 0
    if len(args) != 1 or args[0].startswith('-'):
        return _out_fail('use', json_out, 'usage: frostline use [NAME | --clear]', 'frostline help use', code=2, error='usage')
    name = args[0]
    if problem := USERS.device_name_error(name, allow_auto=False):
        return _out_fail('use', json_out, problem, 'frostline use NAME', code=2, error='usage')
    write_default_device(name)
    out = {'ok': True, 'cmd': 'use', 'default_device': name, 'session': rec['id']}
    print(json.dumps(out) if json_out else '+ Session %s now defaults to device %s  (frostline use --clear: back to %s)' % (rec['id'], name, SES.device_of(rec['id'])))
    return 0


def session_as_caller(argv, json_out):
    """`frostline session [start [--name N] [--keep] [--grace S] | list | end [ID]]`: this caller's agent sessions"""
    import frostline_session as SES
    args = argv[1:]
    verb = args[0] if args else 'show'
    rest = args[1:]
    try:
        if verb == 'start':
            opts = {'name': None, 'keep': False, 'grace': None}
            k = 0
            while k < len(rest):
                if rest[k] == '--keep':
                    opts['keep'] = True
                elif rest[k] in ('--name', '--grace') and k + 1 < len(rest):
                    k += 1
                    opts[rest[k - 1][2:]] = rest[k]
                else:
                    return _out_fail('session', json_out, 'usage: frostline session start [--name NAME] [--keep] [--grace SECONDS]',
                                     'frostline help session', code=2, error='usage')
                k += 1
            grace = int(opts['grace']) if opts['grace'] else None
            rec = SES.start(opts['name'], keep=opts['keep'], grace=grace, kind='cli')
            out = {'ok': True, 'cmd': 'session', 'session': rec['id'], 'device': rec.get('device'),
                   'export': 'export FROSTLINE_SESSION=%s' % rec['id'],
                   'next': 'export FROSTLINE_SESSION=%s   (every call of this agent then goes to device %s)' % (rec['id'], rec['device'])}
            print(json.dumps(out) if json_out else out['export'])
            return 0
        if verb in ('list', 'show'):
            rows = [dict(id=r['id'], device=r.get('device'), kind=r.get('kind'), keep=bool(r.get('keep')),
                         connected=SES.connected(r), gone_at=r.get('gone_at'), created=r.get('created')) for r in SES.listing()]
            mine = os.environ.get(SES.ENV)
            out = {'ok': True, 'cmd': 'session', 'session': mine, 'device': SES.device() if mine else None, 'sessions': rows}
            if json_out:
                print(json.dumps(out))
            else:
                print('This shell: %s' % (('session %s, device %s' % (mine, out['device'])) if mine else 'no session (frostline session start)'))
                for r in rows:
                    print('  %-14s device %-16s %s%s' % (r['id'], r['device'], 'connected' if r['connected'] else ('gone' if r['gone_at'] else r['kind']),
                                                       ', kept' if r['keep'] else ''))
            return 0
        if verb == 'end':
            sid = rest[0] if rest else os.environ.get(SES.ENV)
            if not sid or not SES.valid_id(sid) or not SES.read(sid):
                return _out_fail('session', json_out, 'no such session of yours: %s' % sid, 'frostline session list', code=2, error='usage')
            rec = SES.read(sid)
            with SES.locked(sid):
                # REVIEW-1286 F3: a person ending the session means whatever runs on its device now (no keeper time bound), and
                # the record goes only when that device is down: a down that failed keeps it, says so and exits non-zero
                rc, stopped, answer = SES.teardown(rec, os.path.abspath(ENTRY), why='session end: agent session %s' % sid)
                down_ok = rc == 0 or answer.get('error') == 'no-session'
                if down_ok:
                    SES.end(sid)
            device = rec.get('device') or SES.device_of(sid)
            if not down_ok:
                return _out_fail('session', json_out, 'device %s did not go down (exit %d: %s): session %s is kept; nothing was ended'
                                 % (device, rc, str(answer.get('message') or answer.get('error') or 'no answer')[:200], sid),
                                 'frostline --device %s down   (then frostline session end %s)' % (device, sid), code=1,
                                 error=answer.get('error') or 'down-failed')
            out = {'ok': True, 'cmd': 'session', 'ended': sid, 'device': device, 'down_exit': rc, 'stopped': stopped}
            print(json.dumps(out) if json_out else 'Ended session %s: device %s down%s' % (
                sid, device, (', stopped ' + ', '.join(stopped)) if stopped else ''))
            return 0
    except (SES.SessionError, ValueError) as e:
        return _out_fail('session', json_out, str(e), 'frostline help session', code=2, error='usage')
    return _out_fail('session', json_out, 'usage: frostline session [start | list | end [ID]]', 'frostline help session', code=2, error='usage')


def take_device(argv):
    """(argv without the first --device NAME / --device=NAME, NAME or None); never inside `exec`'s tool arguments or after --"""
    out, dev, k = [], None, 0
    while k < len(argv):
        x = argv[k]
        if x in ('--', 'exec') or argv[k:k + 2] == ['view', 'visitor']:
            return out + argv[k:], dev
        if dev is None and x == '--device' and k + 1 < len(argv):
            dev = argv[k + 1]
            k += 2
            continue
        if dev is None and x.startswith('--device='):
            dev = x.split('=', 1)[1]
            k += 1
            continue
        out.append(x)
        k += 1
    return out, dev


def sudo_argv(args, interactive, device=None):
    base = [SUDO] + ([] if interactive else ['-n']) + ['-u', SVC, '-H', BIN]
    dev = device or (None if take_device(args)[1] else (DEVICE_ARG or os.environ.get('FROSTLINE_DEVICE')))
    # An inner call of a code-mode run reaches only its member's own device, checked by the service at dispatch, so a device
    # that changed hands mid-run or is only shared with the member is refused (goru review finding 4).
    mark = ['--run-owner-only'] if os.environ.get('FROSTLINE_RUN_ID') else []
    return base + mark + (['--device', dev] if dev else []) + list(args)


def strip_device(args):
    return take_device(args)


def device_args(args):
    _, explicit = take_device(args)
    dev = os.environ.get('FROSTLINE_DEVICE')
    return ['--device', dev] if dev and not explicit else []


def env_for(json_out):
    env = dict(os.environ, FROSTLINE_OUTPUT='json' if json_out else 'human',
               FROSTLINE_CALLER=os.environ.get('USER') or os.environ.get('LOGNAME') or '')
    return env


def screenshot_args(args):
    """tooling lane r6 (lab 4 wishlist): (PATH or None, the options) of `screenshot [PATH] [--native] [--scale N]` wherever
    the path stands. `screenshot --native` took `--native` for the path and wrote a file of that name;
    `screenshot --native PATH` was refused."""
    path, extra, k = None, [], 0
    while k < len(args):
        x = args[k]
        if x in ('--scale', '--deadline', '--timeout') and k + 1 < len(args):   # r25 T1: `--deadline 8` took the 8 for the path
            extra += [x, args[k + 1]]
            k += 2
            continue
        if x == '-' or not x.startswith('-'):
            if path is None:
                path = x
            else:
                extra.append(x)   # a second path: the CLI says what is wrong with it
        elif x != '--json':
            extra.append(x)
        k += 1
    return path, extra


def local_png(stem):
    name = '%s-%s.png' % (stem, time.strftime('%H%M%S'))
    for d in (Path.cwd(), Path.home(), Path('/tmp')):
        if os.access(d, os.W_OK):
            return d / name
    return Path('/tmp') / name


def fetch_png(interactive, dest, device=None, extra=()):
    # lab 4 t94: the options after PATH (--native, --scale N) go to the service too; they were dropped, so every installed-route
    # `screenshot PATH --native` since #630 was the 1x presented frame (MEASURED, kit 3f4fdd24a64e: 402x874 from a 3x app)
    p = subprocess.run(sudo_argv(['screenshot', '-'] + list(extra), interactive, device), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       env=env_for(True))
    if p.returncode or not p.stdout.startswith(b'\x89PNG'):
        # L4-0225: the CLI's own JSON error (no session, not your device); r25 T1: all of it, not only its message: the class,
        # the next step and the exit status the service chose (usage 2, no-session 3) are what a caller branches on
        try:
            o = json.loads(p.stdout.decode(errors='replace').strip().splitlines()[-1])
            if isinstance(o, dict) and o.get('ok') is False:
                return None, dict(o, exit=p.returncode or 1)
        except (ValueError, IndexError, AttributeError):
            pass
        last = p.stderr.decode(errors='replace').strip().splitlines()[-1:] or ['the service returned no picture']
        return None, {'ok': False, 'error': 'tool-failed', 'message': last[0], 'next': 'frostline status', 'exit': p.returncode or 1}
    Path(dest).write_bytes(p.stdout)
    return str(dest), None


def wants_expectation(argv):
    """whether this command can end in an unmet expectation: `expect`, or an action with --expect-* (options before a bare --)"""
    if not argv:
        return False
    opts = argv[1:argv.index('--')] if '--' in argv[1:] else argv[1:]
    return argv[0] == 'expect' or any(x.startswith('--expect-') for x in opts)


def evidence_dir():
    for d in (Path.cwd(), Path.home(), Path('/tmp')):
        if os.access(d, os.W_OK):
            return d
    return Path('/tmp')


def fetch_evidence(o, interactive, dest=None):
    """lab 5 r9: an unmet expectation names a screenshot and a tree in the run directory, which is the service user's: the
    caller could not open either (canon on 4.37.5 r1, DOGFOOD-2 #11). Copy both next to the caller and name the copies in
    the result; a file that cannot be fetched keeps no path (never a path the caller cannot read) and says why."""
    dest = Path(dest) if dest else evidence_dir()
    for key in ('screenshot', 'tree'):
        src = o.get(key)
        if not isinstance(src, str):
            continue
        name = os.path.basename(src)
        q = subprocess.run(sudo_argv(['_evidence', name], interactive), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           env=env_for(True))
        good = q.returncode == 0 and (q.stdout.startswith(b'\x89PNG') if key == 'screenshot' else q.stdout[:1] in (b'[', b'{'))
        try:
            if not good:
                raise OSError('the service did not return it')
            out = dest / ('expect-' + name)
            out.write_bytes(q.stdout)
            o[key] = str(out)
        except OSError as e:
            del o[key]
            o.setdefault('evidence_error', '%s not copied to you: %s' % (key, e.strerror or e))
    return o


FLOW_FAILURE_SHOT = re.compile(rb'/[^\s"\\]+/expect/([0-9]{6}-flow-failure\.png)')


def flow_failure_to_caller(data, fetch, dest=None):
    """DOGFOOD-3 F11: a member's failed flow names its failure picture in the run record (the service user's). Fetch it
    (fetch(name) -> PNG bytes or None: the `_evidence` verb, which serves the caller's own session only) and name the
    caller's copy in the output instead; when it cannot be fetched the output keeps the path and says so."""
    m = FLOW_FAILURE_SHOT.search(data)
    if not m:
        return data
    png = fetch(m.group(1).decode())
    if not png or not png.startswith(b'\x89PNG'):
        sys.stderr.write('note: the failure screenshot could not be copied to you: frostline screenshot PATH takes a new one\n')
        return data
    out = Path(dest) if dest else local_png('flow-failure')
    try:
        out.write_bytes(png)
    except OSError as e:
        sys.stderr.write('note: could not write the failure screenshot to %s (%s): frostline screenshot PATH takes a new one\n'
                         % (out, e.strerror or e))
        return data
    return data.replace(m.group(0), str(out).encode())


def copy_test_evidence(result: dict, stage: Path, dest: Path) -> dict:
    """Keep only the result paths that were published for the caller."""
    copies = {}
    for name in ('summary.json', 'junit.xml', 'test.log'):
        source = stage / name
        if source.is_symlink() or not source.is_file():
            continue
        with source.open('rb') as src:
            target = dest / name
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'wb') as dst:
                shutil.copyfileobj(src, dst)
        copies[name] = str(target)
    for key in ('summary', 'junit', 'evidence'):
        path = result.pop(key, None)
        if isinstance(path, str) and Path(path).name in copies:
            result[key] = copies[Path(path).name]
    if copies:
        result['test_dir'] = str(dest)
    else:
        result.pop('test_dir', None)
        result['evidence_error'] = 'No test evidence was published to your account.'
    return result


def test_as_caller(argv: list[str], json_out: bool, interactive: bool, quiet: bool) -> int:
    import tempfile

    try:
        stage = private_stage('test-')
    except OSError as error:
        return _out_fail('test', json_out, str(error), 'frostline help test', code=125, error='stage')
    saved = None
    try:
        def retain(result: dict) -> dict:
            nonlocal saved
            if not result.get('test_dir'):
                return result
            try:
                saved = Path(tempfile.mkdtemp(prefix='frostline-test-', dir=evidence_dir()))
                return copy_test_evidence(result, stage, saved)
            except OSError as error:
                for key in ('summary', 'junit', 'evidence', 'test_dir'):
                    result.pop(key, None)
                result['evidence_error'] = str(error)
                return result

        at = argv.index('--') if '--' in argv else len(argv)
        args = argv[:at] + ['--evidence-dir', str(stage)] + argv[at:]
        return expect_as_caller(args, 'test', json_out, interactive, quiet, transform=retain)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        if saved and not any(saved.iterdir()):
            saved.rmdir()


def expect_as_caller(passthrough, cmd, json_out, interactive, quiet=False, *, transform: Callable[[dict], dict] | None = None):
    """run a command that states an expectation; when it is not met, the evidence is copied to the caller (fetch_evidence)"""
    import frostline_human as H
    p = subprocess.run(sudo_argv(passthrough, interactive), stdout=subprocess.PIPE, env=env_for(True))
    out = p.stdout.decode(errors='replace').strip().splitlines()
    try:
        o = json.loads(out[-1])
        if not isinstance(o, dict):
            raise ValueError
    except (ValueError, IndexError):
        sys.stdout.write(''.join(x + '\n' for x in out))
        return p.returncode
    if o.get('error') == 'expectation':
        o = fetch_evidence(o, interactive)
    if transform is not None:
        o = transform(o)
    if json_out:
        print(json.dumps(o, ensure_ascii=False, separators=(',', ':')))
        return p.returncode
    import frostline_ui as U
    ui = U.UI(json_out=False)
    if o.get('ok', True) is False and o.get('error'):
        sys.stderr.write('\n'.join(H.failure(ui, o.get('cmd') or cmd, o.get('error'), o.get('message'), o)) + '\n')
    elif not quiet:
        lines = H.render(ui, o.get('cmd') or cmd, o)
        if lines:
            print('\n'.join(lines))
    return p.returncode


RUNTIME_PREFIXES = ('/usr/', '/System/', '/bin/', '/sbin/', '/Library/', '/private/', '/Applications/', '/Developer/')


def exec_staged(raw, json_out, interactive):
    """lab 3 v50: `frostline exec` for a caller who is not the service user. The tool runs as the service user, which
    cannot read a mode-750 home and whose files the caller could not remove (MEASURED by the build stream on
    canon4.22.1: exit 127, a PermissionError traceback, outputs owned by frostline). So: each --map dir, a host PROGRAM,
    --report and --diag are staged into a private dir the service user can use, the tool runs there with umask 000, and
    afterwards every file it created, changed or removed is applied to the caller's own directory by the caller, then
    the stage is removed. Exit status: the tool's (125 with one line if staging or copying back fails)."""
    import shutil
    import signal
    import tempfile

    import frostline_exec as E
    i = raw.index('exec')
    pre, rest = raw[:i], raw[i + 1:]

    def fail(msg):
        sys.stderr.write('frostline exec: %s\n' % msg)
        if json_out or '--json' in rest:
            sys.stderr.write(json.dumps({'ok': False, 'cmd': 'exec', 'error': msg, 'exit': 125}) + '\n')
        return 125
    try:
        a = E.parse(rest)
    except SystemExit as e:
        return 0 if not e.code else 125
    if a.check or a.cleanup or not (a.map or a.report or a.diag or (a.program and not a.program.startswith('{'))):
        return subprocess.call(sudo_argv(raw, interactive), env=env_for(json_out))
    root = Path('/var/tmp/frostline-exec-%d' % os.getuid())
    try:
        root.mkdir(mode=0o711, exist_ok=True)
        st_root = os.lstat(root)
        if st_root.st_uid != os.getuid() or not os.path.isdir(root) or os.path.islink(root):
            return fail('%s is not yours; remove it and retry' % root)
        os.chmod(root, 0o711)
        stage = Path(tempfile.mkdtemp(prefix='x', dir=str(root)))
        share(stage, True)   # L4-0228: you and the service user only (was 0777)
    except OSError as e:
        return fail('cannot make a staging dir under /var/tmp: %s' % e)

    def open_up(top):
        share_tree(top, True)

    def snap(top):
        out = {}
        for r, ds, fs in os.walk(top):
            for n in ds + fs:
                q = os.path.join(r, n)
                s = os.lstat(q)
                out[os.path.relpath(q, top)] = (s.st_mode, s.st_size, s.st_mtime_ns)
        return out
    maps, plan = [], []
    program_stage = None
    rc = 125
    try:
        for k, spec in enumerate(a.map):
            host, guest = E.split_map(spec)
            hp = Path(host).expanduser().resolve()
            if not hp.is_dir():
                return fail('--map host directory %s does not exist' % hp)
            m = stage / ('m%d' % k)
            try:
                team = team_member()   # L4-0233 (#438 second review N9): never your home, never owner-only files on a shared box
                if team:
                    no_home(hp)
                shutil.copytree(hp, m, symlinks=True, ignore=_private_file if team else None)
                if team:
                    snapshot_archive(m)
                    share(m.with_name(m.name + '.fl-input.tar'), False)
                open_up(m)
            except (OSError, shutil.Error) as e:
                return fail('cannot stage --map %s: %s' % (hp, e))
            maps.append('%s:%s' % (m, guest) if guest else str(m))
            plan.append((hp, m, snap(m)))
        prog = a.program
        if prog and not prog.startswith('{') and not (prog.startswith('/') and prog.startswith(RUNTIME_PREFIXES)):
            pp = Path(prog).expanduser().resolve()
            inside = next(((m, pp.relative_to(hp)) for hp, m, _ in plan if pp == hp or hp in pp.parents), None)
            if inside:
                prog = str(inside[0] / inside[1])
            elif caller_can_see(pp) and pp.is_file():
                (stage / 'prog').mkdir(mode=0o700)
                shutil.copy2(pp, stage / 'prog' / pp.name)
                os.chmod(stage / 'prog' / pp.name, 0o755)
                share_tree(stage / 'prog', False)
                prog = str(stage / 'prog' / pp.name)
        if team_member() and prog and os.path.isabs(prog) and not prog.startswith(RUNTIME_PREFIXES):
            prog, program_stage = stage_copy(prog)
            prog = str(prog)
        argv = []
        for x in maps:
            argv += ['--map', x]
        for x in a.env:
            argv += ['--env', x]
        if a.timeout:
            argv += ['--timeout', repr(a.timeout)]
        if a.cwd:
            argv += ['--cwd', a.cwd]
        if a.up:
            argv += ['--up', a.up]
        for flag, on in (('--json', a.json), ('--tls-guard', a.tls_guard), ('--no-subst', a.no_subst)):
            if on:
                argv.append(flag)
        if a.report:
            argv += ['--report', str(stage / 'report.json')]
        if a.diag:
            argv += ['--diag', str(stage / 'darling.log')]
        argv += ['--umask', '000', '--', prog] + list(a.args)
        child = subprocess.Popen(sudo_argv(pre + ['exec'] + argv, interactive), env=env_for(json_out))
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
            signal.signal(sig, lambda n, _f: child.send_signal(n))
        rc = child.wait()
        problems = []
        for hp, m, before in plan:   # apply what the tool did, as the caller
            after = snap(m)
            for rel in sorted(after):
                src, dst = m / rel, hp / rel
                mode = after[rel][0]
                try:
                    if os.path.isdir(src) and not os.path.islink(src):
                        if rel not in before:
                            dst.mkdir(exist_ok=True)
                    elif rel not in before or before[rel][1:] != after[rel][1:] or before[rel][0] != mode:
                        if os.path.islink(src):
                            if os.path.lexists(dst):
                                dst.unlink()
                            os.symlink(os.readlink(src), dst)
                        else:
                            tmp = dst.with_name('.%s.frostline-exec' % dst.name)
                            shutil.copyfile(src, tmp)
                            os.chmod(tmp, (0o666 | (0o111 if mode & 0o111 else 0)) & ~CALLER_UMASK)
                            os.replace(tmp, dst)
                except OSError as e:
                    problems.append('%s: %s' % (dst, e))
            for rel in sorted(set(before) - set(after), reverse=True):   # removed by the tool
                dst = hp / rel
                try:
                    if os.path.isdir(dst) and not os.path.islink(dst):
                        os.rmdir(dst)
                    else:
                        dst.unlink()
                except OSError as e:
                    problems.append('%s: %s' % (dst, e))
        for name, want in (('report.json', a.report), ('darling.log', a.diag)):
            if want and (stage / name).exists():
                try:
                    shutil.copyfile(stage / name, Path(want).expanduser())
                except OSError as e:
                    problems.append('%s: %s' % (want, e))
        if problems:
            sys.stderr.write('frostline exec: could not copy back %d item(s): %s\n' % (len(problems), '; '.join(problems[:3])))
            if rc == 0:
                rc = 125
        return rc
    finally:
        if program_stage is not None:
            shutil.rmtree(program_stage, ignore_errors=True)
        shutil.rmtree(stage, ignore_errors=True)
        if stage.exists():   # something the tool made with its own restrictive mode: the service user removes it
            subprocess.call(sudo_argv(['exec', '--cleanup', str(stage)], False), env=env_for(True),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            shutil.rmtree(stage, ignore_errors=True)


CALLER_UMASK = os.umask(0o022)
os.umask(CALLER_UMASK)


def others_can_read(path):
    """the service user (not you, not your group) can reach and read PATH: every ancestor o+x, PATH o+r (o+x for a dir)"""
    try:
        p = Path(path).resolve()
        for d in reversed(p.parents):
            if not os.stat(d).st_mode & 0o001:
                return False
        m = os.stat(p).st_mode
        return bool(m & 0o004) and (not os.path.isdir(p) or bool(m & 0o001))
    except OSError:
        return False


def others_can_read_tree(path, limit=200000):
    """lab 3 v58 (L3-0321): others_can_read for PATH and everything below it (a test products folder with one 0600 file inside,
    e.g. a Core Data store, was handed over unstaged and the service user's copy failed: MEASURED by the build stream, Simplenote)"""
    if not others_can_read(path):
        return False
    p = Path(path).resolve()
    if not p.is_dir():
        return True
    n = 0
    for r, ds, fs in os.walk(p):
        for x in ds + fs:
            q = os.path.join(r, x)
            n += 1
            if n > limit:
                return False   # too large to check: stage it
            try:
                st = os.lstat(q)
            except OSError:
                return False
            if os.path.islink(q):
                continue
            if not st.st_mode & 0o004 or (os.path.isdir(q) and not st.st_mode & 0o001):
                return False
    return True


def caller_can_see(path):
    """lab 3 v51: whether PATH exists for you. os.path.exists() reports a path you may not read as missing, so it was handed
    to the service user, which failed on it (rc 1, "PermissionError", MEASURED on a real install). A permission error is
    raised instead; main() turns it into one clean exit-125 line."""
    try:
        os.stat(os.path.expanduser(str(path)))
    except PermissionError:
        raise
    except OSError:
        return False
    return True


# lab 4 L4-0228 (#438 review H3/M1/M2): a stage is private to you and the service user. Stages used to be world-readable
# (inputs 0755/0644) or world-writable (outputs 0777) under a 0711 root, and their paths are in the sudo argv (ps): any account
# on the box could read a staged flow folder (mode-600 files and all) or plant files and links in an output stage. Now every
# stage folder is 0700 with a POSIX ACL that gives the service user (and, by default ACL, you) access; files the service user
# writes there inherit it. A filesystem without ACLs falls back to the old modes, with one warning, and private files are
# still never staged for a flow.
ACL_ACCESS, ACL_DEFAULT = 'system.posix_acl_access', 'system.posix_acl_default'
_ACL = {}


def caller_app_exists(value):
    """An inaccessible cwd cannot resolve a bare registry name. Explicit paths still require access."""
    try:
        return caller_can_see(value)
    except PermissionError:
        if '/' in value or value.startswith('~') or value in ('.', '..'):
            raise
        return False


def _svc_uid():
    if 'svc' not in _ACL:
        try:
            import pwd
            _ACL['svc'] = pwd.getpwnam(SVC).pw_uid
        except (KeyError, ImportError):
            _ACL['svc'] = None
    return _ACL['svc']


def _acl_bytes(entries):
    import struct
    return struct.pack('<I', 2) + b''.join(struct.pack('<HHI', t, perm, i) for t, perm, i in sorted(entries))


def share(path, write=True):
    """PATH (yours; a folder or file in a stage) for you and the service user only. True when an ACL did it."""
    st = os.lstat(path)
    if os.path.islink(path):
        return True
    import stat as st_
    is_dir = st_.S_ISDIR(st.st_mode)
    x = 1 if (is_dir or st.st_mode & 0o111) else 0
    me, svc, undef = os.getuid(), _svc_uid(), 0xFFFFFFFF
    own = 6 | x
    if svc is None or svc == me:
        os.chmod(path, 0o700 if is_dir else (0o600 | (0o100 if x else 0)))
        return True
    sp = (6 if write or is_dir else 4) | x
    try:
        os.setxattr(path, ACL_ACCESS, _acl_bytes([(1, own, undef), (2, sp, svc), (4, 0, undef), (0x10, sp, undef),
                                                  (0x20, 0, undef)]), follow_symlinks=False)
        if is_dir:
            os.setxattr(path, ACL_DEFAULT, _acl_bytes([(1, 7, undef), (2, 7, me), (2, 7, svc), (4, 0, undef), (0x10, 7, undef),
                                                       (0x20, 0, undef)]), follow_symlinks=False)
        return True
    except OSError as e:
        if team_member():   # lab 4 L4-0233 (#438 second review N11): on a shared box, no ACL means no stage (never 0777)
            raise OSError(e.errno or 95, '%s has no POSIX ACLs, so it cannot be staged for the service user alone on a shared box '
                          '(ask an admin to mount /var/tmp with ACL support)' % path)
        if not _ACL.get('warned'):
            _ACL['warned'] = True
            sys.stderr.write('frostline: %s has no POSIX ACLs: staged files fall back to modes other accounts can read\n' % path)
        os.chmod(path, (0o777 if write else 0o755) if is_dir else ((0o666 if write else 0o644) | (0o111 if x else 0)))
        return False


def share_tree(top, write=True):
    """share() TOP and everything under it (symlinks are left alone)"""
    share(top, write)
    if os.path.isdir(top) and not os.path.islink(top):
        for r, ds, fs in os.walk(top):
            for n in ds + fs:
                share(os.path.join(r, n), write)


def not_service_user():
    """lab 4 DOGFOOD-1 #2: any account other than the service user (a member, an admin, or anyone on a box without the users
    group): the commands run as the service user, and what they write for you must land where you can read it"""
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_name != SVC
    except (KeyError, ImportError):
        return False


def team_member():
    """whether this box is a shared one (group frostline-users) and you are not its service user"""
    try:
        import grp
        import pwd
        grp.getgrnam('frostline-users')
        return pwd.getpwuid(os.getuid()).pw_name != SVC
    except (KeyError, ImportError):
        return False


def must_stage(path):
    """lab 4 L4-0233 (#438 second review N3/N6): on a shared box the CLI reads a member's input paths only from their stage
    (through a stage fd), so every input is staged; on a single-user box only what the service user cannot read"""
    return team_member() or not others_can_read_tree(path)


def take_session_args(passthrough):
    """the words `frostline mcp` takes for the agent session (the server behind it never sees them): --session ID resumes one,
    --name NAME names a new one, --keep, --grace SECONDS. -> (the words without them, {option: value})"""
    if 'mcp' not in passthrough:
        return passthrough, {}
    i = passthrough.index('mcp') + 1
    head, tail, opts, k = passthrough[:i], passthrough[i:], {}, 0
    keep = []
    while k < len(tail):
        word = tail[k]
        flag, eq, value = word.partition('=')
        if flag in ('--session', '--name', '--grace'):
            if not eq:
                k += 1
                value = tail[k] if k < len(tail) else ''
            opts[flag[2:]] = value
        elif word == '--keep':
            opts['keep'] = True
        else:
            keep.append(word)
        k += 1
    return head + keep, opts


def mcp_staged(passthrough, interactive=False, json_out=False):
    import frostline_mcp as MCP
    import frostline_session as SES
    passthrough, opts = take_session_args(passthrough)
    args = MCP.options(passthrough[passthrough.index('mcp') + 1:])
    if args.list_tools:
        print(MCP.dumps(MCP.list_tools_report()))
        return 0
    try:
        grace = int(opts['grace']) if opts.get('grace') else None
        rec = SES.start(opts.get('session') or opts.get('name') or os.environ.get(SES.ENV) or None, keep=bool(opts.get('keep')), grace=grace,
                        kind='mcp', pid=os.getpid())
    except (SES.SessionError, ValueError) as e:
        sys.stderr.write('frostline mcp: %s\n' % e)
        return 2
    os.environ[SES.ENV] = rec['id']   # the calls this connection makes (and their children) are this session's
    if not rec.get('keep'):
        try:   # the keeper takes the session's device down when the connection has been gone for the grace
            SES.ensure_keeper(rec['id'], os.path.abspath(ENTRY))
        except Exception as e:   # noqa: BLE001 - a connection without a keeper still works; it just does not leave by itself
            sys.stderr.write('frostline mcp: no keeper for session %s (%s): its device stays up after a disconnect; frostline session end %s ends it\n'
                             % (rec['id'], e, rec['id']))

    def invoke(args, input_data=None):
        source = {'stdin': subprocess.DEVNULL} if input_data is None else {'input': input_data}
        return subprocess.run([sys.executable, '-B', ENTRY, *args], env=env_for(True),
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1800, **source)

    def device():
        return args.device or DEVICE_ARG or read_default_device()
    instructions = MCP.INSTRUCTIONS + (
        '\nAgent session %s uses device %s. Reconnect with frostline mcp --session %s.'
        % (rec['id'], device(), rec['id']))
    try:
        MCP.serve(invoke, sys.stdin.buffer, sys.stdout.buffer, device, instructions, files='client' if args.client_files else 'local')
    finally:
        with contextlib.suppress(OSError, SES.SessionError):
            SES.mark_left(rec['id'], os.getpid())
    return 0


def private_stage(prefix='out-'):
    """a fresh stage folder (yours, the service user may write it)"""
    import tempfile
    d = Path(tempfile.mkdtemp(prefix=prefix, dir=str(stage_root())))
    try:
        share(d, True)
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    return d


def _private_file(dirpath, name):
    """copytree ignore: files only their owner can read (secrets: an env file, keys) are never staged"""
    out = []
    for n in name:
        try:
            st = os.lstat(os.path.join(dirpath, n))
        except OSError:
            continue
        if not (st.st_mode & 0o044) and not os.path.isdir(os.path.join(dirpath, n)):
            out.append(n)
            if not SKIPPED:
                sys.stderr.write('frostline: owner-only files (mode 600, e.g. %s) are never staged on a shared box: every member\'s '
                                 'code could read them there (chmod g+r a file the tool needs)\n' % os.path.join(dirpath, n))
            SKIPPED.append(n)
    return out


SKIPPED = []


def no_home(src):
    """lab 4 L4-0228/L4-0233: your home itself (or / or above) is never copied whole into a stage"""
    src = Path(src).resolve()
    home = Path.home().resolve()
    if src.is_dir() and (src == Path('/') or src == home or src in home.parents):
        raise PermissionError(13, 'will not copy %s (your home or above) into a stage: use a folder of its own' % src)


def caller_stage_path():
    return Path('/var/tmp/frostline-stage-%d' % os.getuid())


def stage_root():
    root = caller_stage_path()
    root.mkdir(mode=0o711, exist_ok=True)
    if os.lstat(root).st_uid != os.getuid() or os.path.islink(root):
        raise OSError('%s is not yours; remove it and retry' % root)
    os.chmod(root, 0o711)
    now = time.time()
    for old in root.glob('keep-*'):   # relaunch --app stages, kept for the running device: pruned after 6 h
        try:
            if now - os.lstat(old).st_mtime > 6 * 3600:
                import shutil
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass
    return root


class StageBusy(OSError):
    """another input of this account is being staged (a second staged call at the same time)"""


def stage_failure(e):
    """r25 T8: the (error class, exit status) of a staging failure: a path that is not there is a usage error (as `flow FILE` answers it),
    a second staged call at once is `busy`, anything else is `stage` (exit 125, which `help --json` now documents)"""
    if isinstance(e, StageBusy):
        return 'busy', 4
    if isinstance(e, FileNotFoundError):
        return 'usage', 2
    return 'stage', 125


def claim_app_input_slot(root):
    """Bound concurrent app staging by independent CLI processes for this member."""
    import fcntl

    lock = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if os.fstat(lock).st_uid != os.getuid():
            raise OSError('app staging directory is not yours')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise StageBusy('another app input is being staged for this account; retry after it finishes') from e
    except BaseException:
        os.close(lock)
        raise
    return lock


_APP_INPUT_SLOTS = {}


APP_STAGE_MAX_AGE_S = 6 * 3600


def reap_app_stages(root, now=None):
    """Called under the caller's app staging lock. Only abandoned temporary app inputs are eligible."""
    cutoff = (time.time() if now is None else now) - APP_STAGE_MAX_AGE_S
    removed = 0
    for stage in root.glob('app-*'):
        try:
            entry = stage.lstat()
            if stat.S_ISDIR(entry.st_mode) and entry.st_uid == os.getuid() and entry.st_mtime < cutoff:
                shutil.rmtree(stage)
                removed += 1
        except OSError:
            continue
    return removed


def gc_caller_app_stages():
    root = caller_stage_path()
    try:
        lock = claim_app_input_slot(root)
    except OSError:
        return 0
    try:
        return reap_app_stages(root)
    finally:
        os.close(lock)


APP_SLOT_WAIT_S = 120


def reserve_app_input(root, wait=APP_SLOT_WAIT_S):
    """Take the account's app staging slot (one staging copy at a time: the byte budget below is read under it). A second
    device of the same account that stages at the same moment queues up to WAIT seconds instead of failing."""
    if root not in _APP_INPUT_SLOTS:
        import atexit
        deadline = time.monotonic() + wait
        while True:
            try:
                lock = claim_app_input_slot(root)
                break
            except OSError as e:
                if 'another app input' not in str(e) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        _APP_INPUT_SLOTS[root] = lock
        atexit.register(release_app_input, root)
        reap_app_stages(root)


def release_app_input(root):
    """Give the slot back as soon as the staging copy is on disk. The copy keeps counting against the budget (it is read
    from the stage folder), so the bound does not need the slot held through the whole `up`, which made a second device of
    the account wait for the first one's launch to end."""
    lock = _APP_INPUT_SLOTS.pop(root, None)
    if lock is not None:
        with contextlib.suppress(OSError):
            os.close(lock)


def app_stage_remaining(root):
    """Count retained bundles and sidecars while the caller holds the app staging lock."""
    import stat

    import frostline_human as H

    remaining = 2 * H.APP_ARCHIVE_BYTES
    for stage in root.iterdir():
        if not stage.name.startswith(('app-', 'keep-')) or not stat.S_ISDIR(stage.lstat().st_mode):
            continue
        for directory, _, files in os.walk(stage, followlinks=False):
            for name in files:
                info = (Path(directory) / name).lstat()
                if stat.S_ISREG(info.st_mode):
                    remaining -= info.st_size
                    if remaining <= 0:
                        return 0
    return remaining


def snapshot_archive(path, *, wire_limit=None):
    """Write a bounded member snapshot before exposing it to the service."""
    import frostline_human as H

    archive = path.with_name(path.name + '.fl-input.tar')
    root_fd = open_source(path.absolute())
    try:
        with archive.open('xb') as stream:
            write_input_tar(root_fd, path.name, stream, preserve_links=False, wire_limit=wire_limit)
    except H.AddError as e:
        raise OSError(str(e)) from e
    finally:
        os.close(root_fd)


FLOW_STAGE_BYTES = 64 * 1024 * 1024
FLOW_STAGE_FILES = 10000


def _copy_bounded_tree(src, dst, *, byte_limit, entry_limit, depth_limit, kind, preserve_mode=False):
    """Copy pinned regular files and directories into a private stage."""
    import errno
    import stat
    budget = [0, 0]

    def copy(fd, target, depth=0):
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            if depth > depth_limit:
                raise OSError('%s staging depth exceeds %d' % (kind, depth_limit))
            target.mkdir(mode=0o700)
            with os.scandir(fd) as children:
                for entry in children:
                    budget[1] += 1
                    if budget[1] > entry_limit:
                        raise OSError('%s staging exceeds file limit' % kind)
                    child_path = target / entry.name
                    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
                    try:
                        child = os.open(entry.name, flags | os.O_NOFOLLOW, dir_fd=fd)
                    except OSError as e:
                        if kind != 'app' or e.errno != errno.ELOOP:
                            raise
                        import frostline_users as USERS
                        child = USERS.open_beneath(root_fd, child_path.relative_to(dst), flags, follow_links=True)
                    try:
                        copy(child, child_path, depth + 1)
                    finally:
                        os.close(child)
        elif stat.S_ISREG(st.st_mode):
            if not st.st_mode & 0o044:
                if kind == 'app':
                    raise OSError('app staging will not copy an owner-only file')
                return
            with target.open('xb') as out:
                while True:
                    block = os.read(fd, min(1024 * 1024, byte_limit - budget[0] + 1))
                    if not block:
                        break
                    budget[0] += len(block)
                    if budget[0] > byte_limit:
                        raise OSError('%s staging exceeds %d MiB' % (kind, byte_limit >> 20))
                    out.write(block)
                if preserve_mode:
                    os.fchmod(out.fileno(), 0o644 | (st.st_mode & 0o111))
            after = os.fstat(fd)
            if not after.st_mode & 0o044 or (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (st.st_size, st.st_mtime_ns, st.st_ctime_ns):
                raise OSError('%s source changed during staging' % kind)
        else:
            raise OSError('%s staging accepts only regular files and directories' % kind)

    root_fd = open_source(src)
    try:
        copy(root_fd, dst)
    finally:
        os.close(root_fd)
    return budget[0]


def open_source(src):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    parent_flags = os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC
    fd = os.open('/', parent_flags)
    try:
        if '..' in src.parts:
            raise OSError('source path must not contain ..')
        for part in src.parts[1:-1]:
            child = os.open(part, parent_flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.open(src.name or '.', flags, dir_fd=fd)
    finally:
        os.close(fd)


def _copy_flow_tree(src, dst):
    _copy_bounded_tree(src, dst, byte_limit=FLOW_STAGE_BYTES, entry_limit=FLOW_STAGE_FILES,
                       depth_limit=32, kind='flow', preserve_mode=True)


def write_input_tar(root_fd, name, stream, *, preserve_links, wire_limit=None):
    """Serialize a bounded tree of pinned inputs with the caller's credentials."""
    import stat

    import frostline_human as H
    import frostline_users as USERS

    max_wire_bytes = H.APP_ARCHIVE_BYTES + (128 << 20) if preserve_links else H.APP_ARCHIVE_BYTES
    if wire_limit is not None:
        max_wire_bytes = min(max_wire_bytes, wire_limit)
    total, count = 0, 0

    class LimitedWriter:
        remaining = max_wire_bytes

        def write(self, block):
            self.remaining -= len(block)
            if self.remaining < 0:
                raise H.AddError('The serialized app input exceeds the archive byte limit')
            return stream.write(block)

    with tarfile.open(fileobj=LimitedWriter(), mode='w|') as tar:
        def add(fd, rel):
            nonlocal total, count
            st = os.fstat(fd)
            count += 1
            H.check_archive_entry(str(rel), count, total)
            item = tarfile.TarInfo(str(rel))
            if stat.S_ISDIR(st.st_mode):
                item.type, item.mode = tarfile.DIRTYPE, 0o755
                tar.addfile(item)
                with os.scandir(fd) as children:
                    for entry in children:
                        path = rel / entry.name
                        if preserve_links and (entry.name.startswith('._') or entry.name == '.DS_Store'):
                            continue
                        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC
                        if entry.is_symlink():
                            if preserve_links:
                                target = os.readlink(entry.name, dir_fd=fd)
                                resolved = Path(os.path.normpath(path.parent / target))
                                if Path(target).is_absolute() or not resolved.is_relative_to(name):
                                    raise H.AddError('The bundle link %s must stay inside the app.' % path)
                                count += 1
                                H.check_archive_entry(str(path), count, total)
                                link = tarfile.TarInfo(str(path))
                                link.type, link.linkname = tarfile.SYMTYPE, target
                                tar.addfile(link)
                                continue
                            child = USERS.open_beneath(root_fd, path.relative_to(name), flags, follow_links=True)
                        else:
                            child = os.open(entry.name, flags | os.O_NOFOLLOW, dir_fd=fd)
                        try:
                            add(child, path)
                        finally:
                            os.close(child)
                return
            if not stat.S_ISREG(st.st_mode) or not st.st_mode & 0o044:
                raise H.AddError('The input contains a special or owner-only file: %s' % rel)
            total += st.st_size
            H.check_archive_entry(str(rel), count, total)
            item.size, item.mode = st.st_size, 0o644 | (st.st_mode & 0o111)
            with os.fdopen(os.dup(fd), 'rb') as body:
                tar.addfile(item, body)
            after = os.fstat(fd)
            if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (st.st_size, st.st_mtime_ns, st.st_ctime_ns):
                raise H.AddError('The input changed during staging: %s' % rel)

        add(root_fd, Path(name))


def write_app_source(src, stream, *, wire_limit=None, sign=True):
    """Stage a member-selected app or archive and return its signature for add's unchanged check."""
    import errno
    import hashlib
    import stat

    import frostline_human as H

    try:
        fd = open_source(src.absolute())
    except PermissionError:
        raise H.AddError('Ask the owner for a copy your account can read, then add that copy.') from None
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.ENOTDIR):
            raise H.AddError('Select the physical app or archive using a path without symbolic links.') from None
        raise
    try:
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            no_home(src)
            signature = H.source_sig(src) if sign else None
            write_input_tar(fd, src.name, stream, preserve_links=True, wire_limit=wire_limit)
            return signature
        if stat.S_ISREG(st.st_mode):
            # This explicitly selected archive was opened by the caller and is streamed from the same fd.
            # Directory walks still refuse owner-only files that the caller did not select individually.
            if not st.st_mode & 0o044 and st.st_uid != os.geteuid():
                raise H.AddError('This private app archive belongs to another user. Add an archive you own or ask them for a readable copy.')
            digest = hashlib.sha256() if sign else None
            with os.fdopen(os.dup(fd), 'rb') as body:
                size = 0
                while block := body.read(1 << 20):
                    size += len(block)
                    H.check_archive_entry(src.name, 1, size)
                    if wire_limit is not None and size > wire_limit:
                        raise H.AddError('The account has no remaining app staging space for this archive')
                    stream.write(block)
                    if digest is not None:
                        digest.update(block)
            after = os.fstat(fd)
            if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (st.st_size, st.st_mtime_ns, st.st_ctime_ns):
                raise H.AddError('The app archive changed during staging')
            return 'archive:' + digest.hexdigest()[:32] if digest is not None else None
        else:
            raise H.AddError('App input must be a regular file or directory')
    finally:
        os.close(fd)


def stage_copy(src, keep=False, skip_private=False, app_snapshot=False):
    """copy SRC (a dir or a file) as you into a fresh dir under /var/tmp/frostline-stage-UID/, for you and the service user
    (L4-0228: share_tree); returns (the staged path, the stage dir to remove afterwards or None to keep). SKIP_PRIVATE (a
    flow's folder): files only you can read are left out, and your home itself (or /) is never copied whole."""
    import shutil
    import tempfile
    flow_snapshot = skip_private
    src = Path(src).absolute() if flow_snapshot or app_snapshot else Path(src).resolve()
    skip_private = skip_private or team_member()   # L4-0233 (#438 second review N9): test products, recordings, every tree
    if skip_private:
        no_home(src)
    root = stage_root()
    if app_snapshot:
        reserve_app_input(root)
        remaining = app_stage_remaining(root)
        if not remaining:
            release_app_input(root)
            raise OSError('the account has no remaining app staging space')
    prefix = 'keep-' if keep else ('app-' if app_snapshot else 'x')
    d = Path(tempfile.mkdtemp(prefix=prefix, dir=str(root)))
    dst = d / src.name
    try:
        if app_snapshot:
            import frostline_human as H
            copied = _copy_bounded_tree(src, dst, byte_limit=min(remaining, H.APP_ARCHIVE_BYTES),
                                        entry_limit=H.APP_ARCHIVE_ENTRIES, depth_limit=H.APP_ARCHIVE_DEPTH,
                                        kind='app', preserve_mode=True)
        elif flow_snapshot:
            _copy_flow_tree(src, dst)
        elif src.is_dir():
            shutil.copytree(src, dst, symlinks=not team_member(), ignore=_private_file if skip_private else None)
        else:
            shutil.copy2(src, dst)
        if app_snapshot:
            snapshot_archive(dst, wire_limit=remaining - copied)
        elif team_member():
            snapshot_archive(dst)
        if app_snapshot or team_member():
            share(dst.with_name(dst.name + '.fl-input.tar'), False)
        share_tree(dst, False)
        share(d, False)
        return dst, (None if keep else d)
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise
    finally:
        if app_snapshot:
            release_app_input(root)


def stage_member_input_args(raw, argv):
    """Stage the path-valued inputs of commands that do not use staged_paths(): always on a shared box; on a single-user
    box when the service user cannot read them (lab 4 t100: `trust add-root ~/.cache/.../ca.pem` failed with EACCES and
    `push-file /run/<0700>/X.app FILE` and `data clear /run/<0700>/X.app` answered permission, so the scoreboard's
    conduwuit and labfiles flows could not start an app). An added app's name is never staged."""
    if not argv:
        return raw
    index = None
    if argv[:2] == ['trust', 'add-root'] or argv[:2] == ['data', 'clear']:
        index = 2
    elif argv[0] == 'push-file':
        index = 1
    if index is None or len(argv) <= index:
        return raw
    value = argv[index]
    if argv[0] != 'trust' and not caller_app_exists(value):
        return raw  # an added app name, not an input path
    app_snapshot = argv[0] == 'push-file'
    if not app_snapshot and not team_member() and not must_stage(Path(value).expanduser()):
        return raw  # single-user box: the service user reads it in place
    staged, directory = stage_copy(Path(value).expanduser(), app_snapshot=app_snapshot)
    import atexit
    import shutil
    atexit.register(shutil.rmtree, directory, True)
    STAGED.append(True)
    result = list(raw)
    position = result.index(value, result.index(argv[0]) + 1)
    result[position] = str(staged)
    argv[index] = str(staged)
    return result


STAGED = []   # lab 3 v50: set when an argument was staged: the hand-over then runs (not execs) so cleanup runs at exit


def journal_service_env(env):
    """The caller owns the journal. Never hand its path to the service."""
    import frostline_errors as ERR
    env = dict(env)
    env.pop(ERR.JOURNAL_ENV, None)
    env[ERR.JOURNAL_VIA_ENV] = env.get(ERR.JOURNAL_VIA_ENV) or 'client'
    return env


def handover(argv, interactive, env, *, journal=False):
    caller_writes = False
    if journal:
        import frostline_errors as ERR
        caller_writes = bool(ERR.journal_path()) and not env.get(ERR.JOURNAL_VIA_ENV)
        env = journal_service_env(env)
    if STAGED or caller_writes:
        sys.exit(subprocess.call(sudo_argv(argv, interactive), env=env))
    os.execve(SUDO, sudo_argv(argv, interactive), env)


def staged_paths(raw, json_out, interactive):
    """lab 3 v50: up --app, relaunch --app and test read caller paths as the service user (MEASURED by the build stream on
    canon4.22.1: a mode-750 home fails). A path the service user cannot read is copied as you first; --junit is written
    into a stage and copied back. Returns the command's exit status, or None when nothing needed staging."""
    import shutil
    argv, _ = __import__('frostline_human').strip_global_flags(list(raw))
    cmd = argv[0] if argv else ''
    i = raw.index(cmd)
    head, rest = raw[:i + 1], raw[i + 1:]
    out, stages, copy_back, changed = [], [], [], False
    value_opts = {'up': {'--app'}, 'relaunch': {'--app'}, 'test': {'--xctestrun', '--junit'}}[cmd]
    effective_app = max((k for k, opt, _ in _parse_rest(rest, value_opts) if opt == '--app'), default=None)
    k = 0
    target_done = False
    see_path = caller_can_see if cmd == 'test' else caller_app_exists
    try:
        while k < len(rest):
            tok = rest[k]
            opt, eq, val = tok.partition('=')
            if opt in value_opts and (eq or k + 1 < len(rest)):
                if not eq:
                    k += 1
                    val = rest[k]
                if cmd == 'test' and opt == '--junit':
                    jd = private_stage('x')
                    stages.append(jd)
                    copy_back.append((jd / 'junit.xml', Path(val).expanduser()))
                    out += [opt, str(jd / 'junit.xml')]
                    changed = True
                elif opt == '--app' and k != effective_app:
                    pass   # argparse uses the last --app
                elif see_path(val) and (cmd in ('up', 'relaunch') or must_stage(os.path.expanduser(val))):
                    staged, d = stage_copy(os.path.expanduser(val), keep=(cmd == 'relaunch'), app_snapshot=cmd in ('up', 'relaunch'))
                    if d:
                        stages.append(d)
                    out += [opt, str(staged)]
                    changed = True
                else:
                    out += [opt, val] if not eq else [tok]
            elif (not tok.startswith('-') and not target_done and
                  ((cmd == 'test') or (cmd == 'up' and effective_app is None and tok.endswith('.app'))) and see_path(tok)):
                target_done = True
                src = Path(tok).expanduser().absolute()
                # L4-0228 (#438 review C3): on a shared box a test's products are always staged (exec maps only your stage)
                if cmd != 'up' and not must_stage(src):
                    out.append(tok)
                else:
                    # a test target is read with what sits next to it (the .xctestrun and its products): stage the folder
                    base = src if (cmd == 'up' or (src.is_dir() and any(src.glob('*.xctestrun')))) else src.parent
                    staged, d = stage_copy(base, app_snapshot=cmd == 'up')
                    stages.append(d)
                    out.append(str(staged if base == src else staged / src.name))
                    if cmd == 'test':   # lab 3 v58: the products keep their original path inside the device (identity map)
                        out += ['--path-alias', '%s=%s' % (base, staged)]
                    changed = True
            else:
                out.append(tok)
            k += 1
    except OSError as e:
        for d in stages:
            shutil.rmtree(d, ignore_errors=True)
        sys.stderr.write('frostline %s: could not stage a path as you: %s\n' % (cmd, e))
        kind, code = stage_failure(e)
        if json_out:   # lab 3 v51: the one JSON line a --json caller parses
            print(json.dumps({'ok': False, 'cmd': cmd, 'error': 'permission' if isinstance(e, PermissionError) else kind,
                              'message': 'could not stage a path as you: %s' % e, 'exit': 125 if isinstance(e, PermissionError) else code,
                              'next': 'frostline help %s' % cmd}))
        sys.exit(125 if isinstance(e, PermissionError) else code)
    if not changed:
        return raw

    def finish():
        for src, dst in copy_back:
            try:
                if src.exists():
                    shutil.copyfile(src, dst)
            except OSError as e:
                sys.stderr.write('frostline %s: could not copy %s back: %s\n' % (cmd, dst, e))
        for d in stages:
            shutil.rmtree(d, ignore_errors=True)
    import atexit
    atexit.register(finish)
    STAGED.append(True)
    return head + out


def stream_sources(argv2, sources, flags, interactive):
    """canon4.26 (push-file, photos add): read SOURCES as you and stream them to the service user as one tar on stdin, as `add`
    does (the service user cannot read a mode-750 home). Returns the exit status; the command's output is passed through."""
    for src in sources:
        if not caller_can_see(src):
            # r25 T2: a typed answer whenever stdout is not a terminal (as every other verb); the path is looked for on the machine
            # frostline runs on, which is not necessarily the one the agent is typing on
            nxt = 'give a path that exists on the machine frostline runs on (frostline help %s); copy the file there first' % argv2[0]
            return _out_fail(argv2[0], __import__('frostline_human').wants_json(flags['json']),
                             'no file or folder at %s on this machine' % src, nxt, code=2, error='usage')
    tail = (['--json'] if flags['json'] else []) + (['-q'] if flags['quiet'] else []) + (['-v'] if flags['verbose'] else [])
    p = subprocess.Popen(sudo_argv(argv2 + tail, False), stdin=subprocess.PIPE, env=env_for(__import__('frostline_human').wants_json(flags['json'])))
    try:
        with tarfile.open(fileobj=p.stdin, mode='w|') as t:
            for src in sources:
                sp = Path(src).expanduser()
                t.add(str(sp), arcname=sp.name, filter=lambda ti: None if Path(ti.name).name.startswith('._') or not (ti.isfile() or ti.isdir()) else ti)
        p.stdin.close()
    except BrokenPipeError:
        pass
    except OSError as e:
        p.kill()
        p.wait()
        return _out_fail(argv2[0], __import__('frostline_human').wants_json(flags['json']),
                         'could not read a source: %s' % (e.strerror or 'read failed'), 'frostline help %s' % argv2[0])
    return p.wait()


OUTPUT_OPTS = {'snapshot': {'--timeout', '--out'},
               'report': {'--run', '--out', '--max-mb', '--shots', '--redact'},
               'doctor': {'--out', '--redact', '--deadline', '--max-launches'},   # only `doctor --bundle` writes a file (below)
               'record': {'--seconds', '--region', '--scale', '--max-mb', '--slowmo', '--strip-every', '--strip-count',
                          '--motion-timeout', '--min-frames', '--owner', '--element', '--rect', '--fps', '--quality', '--every',
                          '--video-format', '--trim-idle'},
               'strip': {'--out', '--every', '--count', '--from', '--to', '--cols', '--crop', '--element', '--motion', '--name'},
               'motion': {'--element', '--channel', '--plot', '--every', '--fields', '--top', '--target-fps', '--layers',
                          '--frames', '--mb', '--max-mb'},
               'audio': {'--out', '--mux', '--fps', '--window'},
               # lab 5 r14: explore writes its sheet and pictures into --out (diff only reads: handed over as is)
               'explore': {'--out', '--screens', '--depth', '--minutes', '--per-screen', '--scale', '--device-type', '--skip', '--only', '--alerts', '--names'}}
STAGE_MARK = '.frostline-stage'
STILL_EXIT = 17   # frostline.py EXIT['still']


def _parse_rest(rest, value_opts):
    """[(index, option or None, value)] for the tokens after the command: options with values, and positionals (option None)"""
    out, k = [], 0
    while k < len(rest):
        tok = rest[k]
        opt, eq, val = tok.partition('=')
        if opt in value_opts:
            if eq:
                out.append((k, opt, val))
            elif k + 1 < len(rest):
                out.append((k + 1, opt, rest[k + 1]))
                k += 1
        elif not tok.startswith('-') or tok == '-':
            out.append((k, None, tok))
        k += 1
    return out


def _set_value(rest, idx, opt, new):
    rest = list(rest)
    tok = rest[idx]
    rest[idx] = '%s=%s' % (opt, new) if opt and tok.startswith(opt + '=') else new
    return rest


def service_reason(data, rc=None):
    """what the service itself said when a call failed: `error: message` from its last JSON line (bounded, one line), else its exit code.
    Without rc: the bracketed form 4.37.8.3 shipped (canon composition of #962 over it: one name, the callers pass rc)"""
    if rc is None:
        return _service_reason_bracketed(data)
    try:
        text = data.decode('utf-8', 'replace') if isinstance(data, (bytes, bytearray)) else str(data or '')
        last = json.loads(text.strip().splitlines()[-1])
        said = ' '.join(str(x) for x in (last.get('error'), last.get('message')) if x)
        if said:
            return ' '.join(said.split())[:200]
    except (ValueError, IndexError, AttributeError):
        pass
    return 'exit status %s with no message' % rc


def _out_fail(cmd, json_out, msg, nxt, code=2, error='permission', recovery=None):
    sys.stderr.write('x %s\n  Next:  %s\n' % (msg[0].upper() + msg[1:], nxt))
    if json_out:
        print(json.dumps({'ok': False, 'cmd': cmd, 'error': error, 'message': msg, 'next': nxt, 'exit': code, **({'recovery': recovery} if recovery else {})}))
    return code


def _record_already_ended(target, status, json_out):
    """`record --stop DIR` / `--status DIR` on a directory that is not a staged take: the result of the ended take in it
    (its completion marker commits summary.json), else that DIR holds no recording. Returns the exit status."""
    import hashlib
    target = Path(target)
    nxt = 'frostline record DIR --background ..., then frostline record --stop DIR'

    def read(name):
        fd = os.open(target / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, 'rb') as f:
            return f.read(4 << 20)
    try:
        summary_raw = read('summary.json')
        marker = json.loads(read('recording-complete.json'))
        assert all(marker[n] == hashlib.sha256(summary_raw if n == 'summary.json' else read(n)).hexdigest()
                   for n in ('summary.json', 'recorder-identity.json'))
        summary = json.loads(summary_raw)
        assert isinstance(summary, dict)
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        return _out_fail('record', json_out, 'no recording at %s (no running take of yours, no finished one)' % target, nxt,
                         error='not-found')
    if status:
        try:
            live = json.loads(read('live.json'))
        except (OSError, ValueError):
            live = {'state': 'done'}
        out = dict(live, ok=True, cmd='record', out=str(target), already_ended=True)
        print(json.dumps(out) if json_out else 'frostline record: %s  %s' % (out.get('state'), target))
        return 0
    failure = summary.get('failure') or {}
    ok = not failure and not summary.get('error') and summary.get('encode_status') != 'failed' and summary.get('kept', 0) > 0
    out = dict(summary, ok=ok, cmd='record', out=str(target), already_ended=True,
               note='this recording had already ended; this is its result (nothing was stopped)')
    if failure:
        out.update(error=failure.get('kind'), message=failure.get('message'))
    if json_out:
        print(json.dumps(out))
    else:
        (sys.stdout if ok else sys.stderr).write('frostline record: already ended  %s frames kept  %s%s\n' % (
            summary.get('kept', 0), target, '' if ok else '\n  %s' % (failure.get('message') or summary.get('error') or 'the take failed')))
    return 0 if ok else STILL_EXIT if failure.get('kind') == 'still' else 1


def _copy_nofollow(src, dst):
    """copy the regular file SRC to DST without following a link at SRC (O_NOFOLLOW, and the opened file must be regular)"""
    import stat as st_
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if not st_.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(22, 'not a regular file')
        with os.fdopen(os.dup(fd), 'rb') as f, open(dst, 'wb') as g:
            shutil.copyfileobj(f, g)
    finally:
        os.close(fd)


class OutputDirectory:
    """Pin every destination component before dispatch and keep it through publication.

    Relative paths and missing directories are supported. Symlink components and
    '..' are refused: callers must supply the physical directory path instead.
    Descriptors prevent redirected writes; validation detects renamed/replaced
    components without reopening or adopting their replacements.
    """
    def __init__(self, target):
        self.fds, self.edges = [], []
        flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            path = Path(target).absolute()
            if '..' in path.parts:
                raise OSError(22, 'output path must not contain ..')
            self.fds.append(os.open('/', flags))
            for name in path.parts[1:]:
                parent = self.fds[-1]
                try:
                    os.mkdir(name, dir_fd=parent)
                except FileExistsError:
                    pass
                expected = os.stat(name, dir_fd=parent, follow_symlinks=False)
                fd = os.open(name, flags, dir_fd=parent)
                self.fds.append(fd)
                actual = os.fstat(fd)
                if (expected.st_dev, expected.st_ino) != (actual.st_dev, actual.st_ino):
                    raise OSError(116, "output directory changed while opening")
                self.edges.append((parent, name, fd))
            self.fd = self.fds[-1]
            self.validate()
        except BaseException:
            self.close()
            raise

    def validate(self):
        for parent, name, fd in self.edges:
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            pinned = os.fstat(fd)
            if (current.st_dev, current.st_ino) != (pinned.st_dev, pinned.st_ino):
                raise OSError(116, 'output directory identity changed; stage retained')

    def close(self):
        for fd in reversed(self.fds):
            os.close(fd)
        self.fds = []


def recovery_records(data):
    records = []
    for line in data.splitlines():
        try:
            obj = json.loads(line)
            if isinstance(obj, dict) and isinstance(obj.get('recovery'), list):
                records.extend(obj['recovery'])
        except (ValueError, UnicodeError):
            pass
    return records


def translate_output(data, source, target):
    """Translate output paths, preserving structured recovery records verbatim.

    Service stdout is JSON lines even when the client renders human output.
    Non-JSON lines retain their original diagnostic paths.
    """
    lines = []
    for line in data.splitlines(keepends=True):
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError('not an object')
        except (ValueError, UnicodeError):
            lines.append(line)
            continue
        recovery = obj.pop('recovery', None)
        def translate(value):
            if isinstance(value, str):
                return value.replace(str(source), str(target))
            if isinstance(value, list):
                return [translate(v) for v in value]
            if isinstance(value, dict):
                return {k: translate(v) for k, v in value.items()}
            return value
        obj = translate(obj)
        if recovery is not None:
            obj['recovery'] = recovery
        lines.append(json.dumps(obj).encode() + b'\n')
    return b''.join(lines)


def copy_back(stage, target, destination=None):
    """Copy through directory descriptors; any unreadable or unsafe entry fails.

    Keep the source intact on partial failure so the caller can recover it.
    """
    import stat
    import uuid
    problems = []
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK

    def copy_dir(src, dst, rel, edges=()):
        def validate():
            destination.validate()
            for parent, name, fd in edges:
                current, pinned = os.stat(name, dir_fd=parent, follow_symlinks=False), os.fstat(fd)
                if (current.st_dev, current.st_ino) != (pinned.st_dev, pinned.st_ino):
                    raise OSError(116, "output subtree identity changed")
        validate()
        for name in os.listdir(src):
            validate()
            if not rel.parts and name == STAGE_MARK:
                continue
            child = rel / name
            try:
                fd = os.open(name, flags, dir_fd=src)
                try:
                    st = os.fstat(fd)
                    if stat.S_ISDIR(st.st_mode):
                        try:
                            os.mkdir(name, dir_fd=dst)
                        except FileExistsError:
                            pass
                        expected = os.stat(name, dir_fd=dst, follow_symlinks=False)
                        sub = os.open(name, flags | os.O_DIRECTORY, dir_fd=dst)
                        try:
                            actual = os.fstat(sub)
                            if (expected.st_dev, expected.st_ino) != (actual.st_dev, actual.st_ino):
                                raise OSError(116, 'output subtree changed while opening')
                            copy_dir(fd, sub, child, edges + ((dst, name, sub),))
                        finally:
                            os.close(sub)
                    elif stat.S_ISREG(st.st_mode):
                        tmp = '.frostline-out-' + uuid.uuid4().hex
                        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                      0o600, dir_fd=dst)
                        identity = os.fstat(out)
                        try:
                            with os.fdopen(os.dup(fd), 'rb') as f, os.fdopen(os.dup(out), 'wb') as g:
                                shutil.copyfileobj(f, g)
                            os.fchmod(out, (0o666 | (0o111 if st.st_mode & 0o111 else 0)) & ~CALLER_UMASK)
                            validate()
                            current = os.stat(tmp, dir_fd=dst, follow_symlinks=False)
                            if (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
                                raise OSError(116, 'output temporary identity changed; stage retained')
                            os.replace(tmp, name, src_dir_fd=dst, dst_dir_fd=dst)
                            published = os.stat(name, dir_fd=dst, follow_symlinks=False)
                            if (published.st_dev, published.st_ino) != (identity.st_dev, identity.st_ino):
                                raise OSError(116, 'published output identity changed; stage retained')
                            validate()
                        finally:
                            os.close(out)
                            try:
                                current = os.stat(tmp, dir_fd=dst, follow_symlinks=False)
                                if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
                                    os.unlink(tmp, dir_fd=dst)
                            except FileNotFoundError:
                                pass
                    else:
                        raise OSError(22, 'not a regular output file or directory')
                finally:
                    os.close(fd)
            except OSError as e:
                problems.append('%s: %s' % (stage / child, e.strerror or e))

    owned = destination is None
    try:
        if owned:
            destination = OutputDirectory(target)
        destination.validate()
        src = os.open(stage, flags | os.O_DIRECTORY)
        try:
            copy_dir(src, destination.fd, Path())
            destination.validate()
        finally:
            os.close(src)
    except OSError as e:
        problems.append('%s: %s' % (stage, e.strerror or e))
    finally:
        if owned and destination is not None:
            destination.close()
    return problems


def _unlink_at(destination, name):
    try:
        destination.validate()
        os.unlink(name, dir_fd=destination.fd)
    except OSError:
        pass


def cleanup_output_stage(stage, identity, *, empty_only=False):
    """Remove only the stage inode created/opened for this invocation."""
    fd = None
    try:
        fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) != identity or st.st_uid != os.getuid():
            raise OSError(13, 'stage identity changed; cleanup refused')
        names = os.listdir(fd)
        if empty_only and names:
            return ['stage contains output']
        for name in names:
            import stat
            if stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                shutil.rmtree(name, dir_fd=fd)
            else:
                os.unlink(name, dir_fd=fd)
        current = os.stat(stage, follow_symlinks=False)
        if (current.st_dev, current.st_ino) != identity:
            raise OSError(13, 'stage identity changed; cleanup refused')
        os.rmdir(stage)
    except OSError as e:
        return ['cleanup %s: %s' % (stage, e.strerror or e)]
    finally:
        if fd is not None:
            os.close(fd)
    return []


def outputs_as_caller(raw, cmd, json_out, interactive):
    from contextlib import ExitStack
    with ExitStack() as resources:
        return _outputs_as_caller(raw, cmd, json_out, interactive, resources)


def _outputs_as_caller(raw, cmd, json_out, interactive, resources):
    """lab 4 L4-0189 (dogfood 4.34 #1/#2/#3): `report` and `record` write files. The CLI runs as the service user, which cannot
    write your home (a bare PermissionError(13)) and whose files you cannot remove from a sticky /tmp (MEASURED dogfood VM on
    4.34). So the output goes to a private stage under /var/tmp/frostline-stage-UID/ (the CLI writes it with umask 000), and
    this client, as you, copies it into the directory you named and removes the stage: the files are yours. A directory you
    cannot write is refused up front with the path and a next step. `record --background` keeps its stage until
    `record --stop DIR` (DIR/.frostline-stage says where it is). Returns the exit status, or None to hand the command over as is."""
    import signal
    from contextlib import ExitStack
    i = raw.index(cmd)
    head, rest = raw[:i + 1], raw[i + 1:]
    if any(x in ('-h', '--help', '--help-all') for x in rest):
        return None
    toks = _parse_rest(rest, OUTPUT_OPTS[cmd])
    opts = {o: (k, v) for k, o, v in toks if o}
    pos = [(k, v) for k, o, v in toks if o is None]
    status = cmd == 'record' and '--status' in rest   # lab 5 r6: read a staged take's live.json; copy and remove nothing
    stop = cmd == 'record' and ('--stop' in rest or status)   # both name a take this client staged
    background = cmd == 'record' and '--background' in rest
    if cmd == 'audio':
        return audio_as_caller(head, rest, opts, json_out, interactive)
    if cmd == 'snapshot' and '--out' not in opts:
        return None
    if cmd in ('report', 'doctor', 'snapshot'):
        idx, val = opts.get('--out', (None, '.'))
        target = Path(val).expanduser().absolute()
        nxt = 'frostline artifacts list' if cmd == 'snapshot' else 'frostline report --out /tmp'
    elif cmd == 'motion':   # lab 4 L4-0196: only `motion stop DIR` writes (the other actions read)
        if len(pos) >= 2 and pos[0][1] in ('timeline', 'analyze', 'stutter', 'list'):
            return motion_read_as_caller(head, rest, pos, opts, json_out, interactive)   # L4-0225
        if len(pos) < 2 or pos[0][1] != 'stop':
            return None
        idx, val = pos[1]
        target = Path(val).expanduser().absolute()
        nxt = 'frostline motion stop /tmp/motion'
    elif cmd == 'explore':
        if not pos or pos[0][1] == 'diff' or '--out' not in opts:
            return None   # diff reads two crawls; a missing --out is the CLI's own usage error
        idx, val = opts['--out']
        target = Path(val).expanduser().absolute()
        nxt = 'frostline explore APP --out /tmp/explore'
    elif cmd == 'strip':   # lab 4 L4-0197: strip.png into --out, else into the recording
        if not pos:
            return None
        idx, val = opts.get('--out', (None, pos[0][1]))
        target = Path(val).expanduser().absolute()
        nxt = 'frostline strip DIR --out /tmp'
    else:
        if not pos:
            return None   # the CLI's own usage error
        idx, val = pos[0]
        target = Path(val).expanduser().absolute()
        nxt = 'frostline record /tmp/take ...'
    try:
        destination = OutputDirectory(target)
        resources.callback(destination.close)
    except OSError as e:
        # S1 (eval run 1, t18/t22): a folder of the agent's own machine does not exist here; say where paths are and what to do, not
        # an exception text or a permission the caller does not have to ask for
        what = 'is not a folder you can create' if isinstance(e, (PermissionError, FileNotFoundError)) else (e.strerror or 'is not usable')
        return _out_fail(cmd, json_out, 'cannot use %s as the output folder on the Frostline machine (%s). Paths are on the machine that runs '
                         'frostline, not on yours: pick a folder there (for example /tmp/take), or keep a recording in code mode and read it through frostline artifacts' % (target, what), nxt)
    stage = None
    prep = resources.enter_context(ExitStack())
    if stop:
        mark = target / STAGE_MARK
        try:
            destination.validate()
            marker = os.open(STAGE_MARK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=destination.fd)
            with os.fdopen(marker) as f:
                stage = Path(f.read(4096).strip())
            destination.validate()
        except OSError:
            # lab 5 r11: no stage marker. The take was already stopped and copied here (or DIR never was a recording). The
            # service user cannot write DIR/stop in your directory, so the hand-over answered "ownership ... Permission
            # denied: DIR/stop" (lab 4 on sealed 4.37.5). Answer from the directory itself, as you.
            return _record_already_ended(target, status, json_out)
        if not str(stage).startswith(str(stage_root()) + '/') or not stage.is_dir():
            return _out_fail(cmd, json_out, '%s does not name a recording stage of yours' % mark, 'frostline record --stop DIR')
    else:
        probe = target if target.exists() else target.parent
        if cmd in ('report', 'doctor') and not target.is_dir():
            return _out_fail(cmd, json_out, 'no directory at %s' % target, nxt, error='usage')
        if not os.access(probe, os.W_OK | os.X_OK):
            return _out_fail(cmd, json_out, 'cannot write into %s as you (permission denied)' % probe, nxt)
        try:
            stage = private_stage()
            prep.callback(shutil.rmtree, stage, ignore_errors=True)
        except OSError as e:
            return _out_fail(cmd, json_out, 'cannot make a staging dir under /var/tmp: %s' % e, nxt, code=125, error='stage')
        if background:
            # goru re-review finding 5: the marker is published BEFORE the service can spawn the detached recorder, so
            # `record --stop DIR` reaches the take whatever happens to this process or the start reply (was: published only
            # after a clean reply, and an interrupted start left a recorder that no stop could address)
            try:
                destination.validate()
                marker = os.open(STAGE_MARK, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=destination.fd)
                with os.fdopen(marker, 'w') as f:
                    f.write(str(stage) + '\n')
                    f.flush()
                    os.fsync(f.fileno())
                prep.callback(_unlink_at, destination, STAGE_MARK)
                destination.validate()
            except OSError as e:
                return _out_fail(cmd, json_out, 'cannot publish the recording marker %s before the start (%s)' % (
                                 target / STAGE_MARK, e.strerror or e), 'frostline record NEW_DIR --background ...', code=125,
                                 error='publication')
    stage_stat = stage.lstat()
    stage_identity = (stage_stat.st_dev, stage_stat.st_ino)
    new_rest = _set_value(rest, idx, '--out' if cmd in ('report', 'doctor', 'strip', 'explore', 'snapshot') else None, str(stage)) if idx is not None else \
        rest + ['--out', str(stage)]
    in_stage = None
    if cmd == 'strip':   # L4-0225: the recording it reads, from a folder the service user cannot read, is staged as you
        rk, rv = pos[0]
        rp = Path(rv).expanduser()
        if not caller_can_see(rp):
            return _out_fail(cmd, json_out, 'no recording at %s' % rp, 'frostline record /tmp/take --seconds 5, then frostline strip /tmp/take',
                             error='usage')
        if rp.is_dir() and must_stage(rp):
            try:
                staged, in_stage = stage_copy(rp)
                resources.callback(shutil.rmtree, in_stage, ignore_errors=True)
                new_rest = _set_value(new_rest, rk, None, str(staged))
            except OSError as e:
                return _out_fail(cmd, json_out, 'cannot read %s as you (%s)' % (rp, e.strerror or e), 'frostline strip', code=125)
    if cmd in ('report', 'doctor') and '--redact' in opts:   # read as you, like every other input path
        k, rv = opts['--redact']
        rp = Path(rv).expanduser()
        if caller_can_see(rp):
            try:
                shutil.copyfile(rp, stage / '.redact.json')
                share(stage / '.redact.json', False)
                new_rest = _set_value(new_rest, k, '--redact', str(stage / '.redact.json'))
            except OSError as e:
                return _out_fail(cmd, json_out, 'cannot read %s as you (%s)' % (rp, e.strerror or e), 'frostline report', code=125)
    if status:
        done = subprocess.run(sudo_argv(head + new_rest, interactive), stdout=subprocess.PIPE, env=env_for(json_out))
        sys.stdout.buffer.write(translate_output(done.stdout, stage, target))
        sys.stdout.flush()
        return done.returncode
    child = subprocess.Popen(sudo_argv(head + new_rest, interactive), stdout=subprocess.PIPE, env=env_for(json_out))
    prep.pop_all()  # from here, an unfinished output is a recovery artifact
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):   # the child ends the recording; this process copies back after
        signal.signal(sig, lambda n, _f: child.send_signal(n))
    data = child.stdout.read()
    rc = child.wait()
    input_cleanup = []
    if in_stage is not None:
        try:
            shutil.rmtree(in_stage)
        except OSError as e:
            input_cleanup.append('cleanup %s: %s' % (in_stage, e.strerror or e))
    rep = (json.dumps(str(target))[1:-1] if json_out else str(target)).encode()
    data = translate_output(data, stage, target)
    (stage / '.redact.json').unlink(missing_ok=True)
    if cmd == 'record' and not stop and rc == 2 and not cleanup_output_stage(stage, stage_identity, empty_only=True):
        # A usage refusal before the recorder started has no output to recover.
        if background:
            _unlink_at(destination, STAGE_MARK)
        sys.stdout.buffer.write(data)
        sys.stdout.flush()
        return rc
    if background:
        # the marker is already published; any other answer than a clean start leaves the take's state unknown (a detached
        # recorder may run): keep stage and marker so `record --stop DIR` ends it, and copy nothing while it may still write
        if rc == 0:
            sys.stdout.buffer.write(data)
            sys.stdout.flush()
            return rc
        return _out_fail(cmd, json_out, 'the recording start did not answer cleanly (%s); a recorder may be running: its stage '
                         'is kept at %s' % (service_reason(data, rc), stage), 'frostline record --stop %s' % target,
                         code=rc if rc > 0 else 125, error='uncertain-start',
                         recovery=recovery_records(data) + [{'path': str(stage), 'role': 'client-stage', 'target': str(target),
                                   'state': 'start-uncertain; stop with record --stop', 'authorization': 'caller'}])
    problems = copy_back(stage, target, destination)
    sys.stdout.buffer.write(data)
    sys.stdout.flush()
    if problems:
        sys.stderr.write('frostline %s: could not copy %d item(s) into %s: %s (everything is still in %s)\n' % (
            cmd, len(problems), target, '; '.join(problems[:3]), stage))
        import frostline_errors as ERR  # tooling lane: a line that finishes the copy without sudo
        return _out_fail(cmd, json_out, 'output copy incomplete; stage retained at %s' % stage,
                         ERR.copy_back(cmd, len(problems), target, problems[0], stage)[1], code=rc or 125, error='publication',
                         recovery=recovery_records(data) + [{'path': str(stage), 'role': 'client-stage', 'target': str(target),
                                    'state': 'copy-failed; target may be partial', 'authorization': 'caller'}])
    # lab 5 r6: exit 17 (`still`: the screen never changed) is the take's verdict, not a service failure: the take is whole,
    # it was copied, and the stage goes like any finished take's
    complete = rc == 0 or (cmd == 'record' and rc == STILL_EXIT)
    cleanup = input_cleanup + (cleanup_output_stage(stage, stage_identity) if complete else [])
    if not complete:
        return _out_fail(cmd, json_out, 'the service failed (%s), so nothing was published; what it wrote is kept at %s%s' % (
                             service_reason(data, rc), stage, '; ' + '; '.join(cleanup) if cleanup else ''),
                         'inspect partial destination and retained recovery sources before retrying', code=rc,
                         error='publication', recovery=recovery_records(data) + [
                             {'path': str(stage), 'role': 'client-stage', 'target': str(target),
                              'state': 'service-failed; target may be partial', 'authorization': 'caller'}])
    if cleanup:
        return _out_fail(cmd, json_out, '; '.join(cleanup), 'inspect the retained stage', code=125, error='cleanup',
                         recovery=recovery_records(data) + [{'path': str(stage), 'role': 'client-cleanup',
                                     'authorization': 'caller', 'state': 'cleanup-failed; inspect remaining contents'}])
    if stop:
        destination.validate()
        try:
            os.unlink(STAGE_MARK, dir_fd=destination.fd)
        except FileNotFoundError:
            pass
    return rc


def _service_reason_bracketed(data):
    """the service's own last error (error kind and message) from the output it printed: a failed command used to end in
    "service failed" with the reason only in a line above it (the founder's agent saw "Service failed; output stage retained"
    and an empty folder, with no cause)"""
    try:
        for line in reversed((data or b'').decode('utf-8', 'replace').strip().splitlines()):
            if line.lstrip().startswith('{'):
                o = json.loads(line)
                if isinstance(o, dict) and o.get('ok') is False and (o.get('message') or o.get('error')):
                    return ' (%s: %s)' % (o.get('error') or 'error', ' '.join(str(o.get('message') or '').split())[:300])
                break
    except (ValueError, TypeError):
        pass
    return ''


def motion_read_as_caller(head, rest, pos, opts, json_out, interactive):
    """lab 4 L4-0225: `motion timeline|analyze|stutter|list DIR [--plot PNG]`: DIR (an export `motion stop` copied into your
    home) is read by the service user, which cannot read a mode-750 home: it is staged as you; --plot is written into the stage
    and copied to PNG by you."""
    k, dv = pos[1]
    dp = Path(dv).expanduser()
    plot = Path(opts['--plot'][1]).expanduser().absolute() if '--plot' in opts else None
    if (not caller_can_see(dp) or not must_stage(dp)) and plot is None:
        return None
    stage = staged = None
    new_rest = list(rest)
    try:
        try:
            if caller_can_see(dp) and must_stage(dp):
                staged, stage = stage_copy(dp)
                new_rest = _set_value(new_rest, k, None, str(staged))
            if plot is not None:
                if not os.access(plot.parent, os.W_OK | os.X_OK):
                    return _out_fail('motion', json_out, 'cannot write into %s as you (permission denied)' % plot.parent, 'frostline motion analyze DIR --plot /tmp/curve.png')
                if stage is None:
                    stage = private_stage()
                share(stage, True)   # L4-0228: the service user writes the plot here (was 0777)
                new_rest = _set_value(new_rest, opts['--plot'][0], '--plot', str(stage / plot.name))
        except OSError as e:
            return _out_fail('motion', json_out, 'could not stage a path as you: %s' % e, 'frostline motion', code=125, error='stage')
        p = subprocess.run(sudo_argv(head + new_rest, interactive), stdout=subprocess.PIPE, env=env_for(json_out))
        data = p.stdout
        if plot is not None and os.path.lexists(stage / plot.name):
            try:
                tmp = plot.with_name('.%s.frostline-out' % plot.name)
                _copy_nofollow(stage / plot.name, tmp)   # L4-0228 (#438 review M1): never through a link planted in the stage
                os.chmod(tmp, 0o666 & ~CALLER_UMASK)
                os.replace(tmp, plot)
            except OSError as e:
                sys.stderr.write('frostline motion: could not copy %s (%s)\n' % (plot, e.strerror or e))
            data = translate_output(data, stage / plot.name, plot)
        if stage is not None:
            # lab 5 r6 (dogfood 1 item 14): the staged copy is STAGE/<name>; mapping STAGE alone onto DIR printed DIR/<name>
            # ("no motion export in ~/takes/anim1/anim1")
            if staged is not None:
                data = translate_output(data, staged, dp)
            data = translate_output(data, stage, dp)
        sys.stdout.buffer.write(data)
        sys.stdout.flush()
        return p.returncode
    finally:
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)


def audio_as_caller(head, rest, opts, json_out, interactive):
    """L4-0189: `audio --out FILE` (the WAV, or with --mux the MP4) is written into a stage and copied to FILE by you;
    a --mux frame capture the service user cannot read (your home) is staged as you first."""
    if '--out' not in opts and '--mux' not in opts:
        return None
    stage = None
    new_rest = list(rest)
    dst = None
    try:
        try:
            if '--mux' in opts:
                k, mv = opts['--mux']
                mp = Path(mv).expanduser()
                if caller_can_see(mp) and must_stage(mp):
                    staged, d = stage_copy(mp)
                    stage = d
                    new_rest = _set_value(new_rest, k, '--mux', str(staged))
            if '--out' in opts:
                k, ov = opts['--out']
                dst = Path(ov).expanduser().absolute()
                if not os.access(dst.parent, os.W_OK | os.X_OK):
                    return _out_fail('audio', json_out, 'cannot write into %s as you (permission denied)' % dst.parent,
                                     'frostline audio --out /tmp/%s' % dst.name)
                if stage is None:
                    stage = private_stage()
                share(stage, True)   # L4-0228 (was 0777)
                new_rest = _set_value(new_rest, k, '--out', str(stage / dst.name))
        except OSError as e:
            return _out_fail('audio', json_out, 'could not stage a path as you: %s' % e, 'frostline audio', code=125, error='stage')
        p = subprocess.run(sudo_argv(head + new_rest, interactive), stdout=subprocess.PIPE, env=env_for(json_out))
        data = p.stdout
        problems = []
        if dst is not None:
            src = stage / dst.name
            data = translate_output(data, src, dst)
            if os.path.lexists(src):
                try:
                    tmp = dst.with_name('.%s.frostline-out' % dst.name)
                    _copy_nofollow(src, tmp)
                    os.chmod(tmp, 0o666 & ~CALLER_UMASK)
                    os.replace(tmp, dst)
                except OSError as e:
                    problems.append('%s: %s' % (dst, e.strerror or e))
        sys.stdout.buffer.write(data)
        sys.stdout.flush()
        if problems:
            sys.stderr.write('frostline audio: could not copy %s (it is still in %s)\n' % (problems[0], stage))
            stage = None   # the caller was given the recovery path
            return p.returncode or 125
        return p.returncode
    finally:
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)


def secrets_over_stdin(raw, interactive, json_out):
    """canon4.26 goal 2: `up/relaunch --secrets FILE`: FILE (a JSON object of name -> value, e.g. a fixture's 0600 secrets.json)
    is read as you and handed over on stdin (`--secrets -`), never on a command line or in the environment."""
    out, data, k = [], None, 0
    while k < len(raw):
        tok = raw[k]
        if tok == '--secrets' and k + 1 < len(raw) or tok.startswith('--secrets='):
            val = tok.split('=', 1)[1] if '=' in tok else raw[k + 1]
            k += 1 if '=' in tok else 2
            if val != '-':
                try:
                    data = Path(val).expanduser().read_bytes()
                except OSError as e:
                    sys.stderr.write('x Cannot read the secrets file (%s).\n' % e.strerror)
                    return 2
            out += ['--secrets', '-']
            continue
        out.append(tok)
        k += 1
    if data is None:
        data = sys.stdin.buffer.read()
    p = subprocess.run(sudo_argv(out + (['--json'] if json_out and '--json' not in out else []), False), input=data,
                       stdout=subprocess.PIPE if json_out else None, env=env_for(json_out))
    if json_out and p.stdout:
        text = p.stdout.decode(errors='replace')
        sys.stdout.write(text)
        sys.stdout.flush()
        if p.returncode == 0 and out and out[0] == 'up':
            try:
                o = json.loads(text.rstrip('\n').split('\n')[-1])
                if isinstance(o, dict) and o.get('ok') and o.get('device'):
                    write_default_device(o['device'])
            except (ValueError, IndexError):
                pass
    return p.returncode


def yaml_flow_as_caller(raw, argv, json_out, interactive):
    from contextlib import ExitStack
    with ExitStack() as resources:
        return _yaml_flow_as_caller(raw, argv, json_out, interactive, resources)


def _yaml_flow_as_caller(raw, argv, json_out, interactive, resources):
    """lab 4 L4-0225: `frostline flow F.yaml` runs as the service user, which cannot read a mode-750 home (the flow and the
    subflows next to it), nor a caller's mode-600 --env-file, and wrote --output as itself. So: the flow's folder is copied as
    you into a stage when the service user cannot read it, every --env-file is read by you (it must be yours and mode 600)
    and streamed on stdin (--env-file -), and --output goes to a private stage that you copy back (your files)."""
    import signal
    i = raw.index('flow')
    head, rest = raw[:i + 1], raw[i + 1:]
    toks = _parse_rest(rest, {'--output', '--env-file', '-e', '--env', '--app', '--secrets', '--variant', '--app-id', '--status-bar-time'})
    pos = [(k, v) for k, o, v in toks if o is None]
    if not pos or not pos[0][1].endswith(('.yaml', '.yml')):
        return subprocess.call(sudo_argv(raw, interactive), env=env_for(json_out))
    stages, env_text, new = [], [], []
    flow_alias = None
    input_stages, cleanup = [], []
    target, od = None, None
    def cleanup_inputs():
        # Inputs have no recovery role. Own them before starting the child, so
        # setup failures and exceptional exits cannot leak staged app bundles.
        while input_stages:
            d = input_stages.pop()
            try:
                shutil.rmtree(d)
            except OSError as e:
                cleanup.append('cleanup %s: %s' % (d, e.strerror or e))
    resources.callback(cleanup_inputs)
    try:
        drop = set()
        for k, o, v in toks:
            if o == '--env-file':
                ep = Path(v).expanduser()
                st = os.stat(ep)
                if st.st_mode & 0o077 or st.st_uid != os.getuid():
                    return _out_fail('flow', json_out, 'env file %s must be yours and mode 600 (chmod 600 %s): it holds secrets' % (ep, ep),
                                     'chmod 600 %s' % ep, error='usage')
                env_text.append(ep.read_text())
                drop.add(k)
                if not rest[k].startswith('--env-file='):
                    drop.add(k - 1)
        apps = [(k, o, v) for k, o, v in toks if o == '--app']
        for k, o, _ in apps[:-1]:
            drop.add(k)
            if not rest[k].startswith('--app='):
                drop.add(k - 1)
        for k, o, v in apps[-1:]:
            if caller_app_exists(v):
                staged, d = stage_copy(os.path.expanduser(v), app_snapshot=True)
                if d:
                    stages.append(d)
                    input_stages.append(d)
                rest = _set_value(rest, k, o, str(staged))
        k0, fv = pos[0]
        fp = Path(fv).expanduser()
        if caller_can_see(fp) and must_stage(fp.parent.resolve()):
            source = fp.resolve()
            root = next((p for p in source.parents if p.name == '.maestro'), source.parent)
            home = Path.home().resolve()
            if root == Path('/') or root == home or root in home.parents:
                # DOGFOOD-1 #10: a flow file directly in your home (or above): the folder is never copied, the one file is
                st = os.stat(source)
                if not st.st_mode & 0o044:
                    return _out_fail('flow', json_out, '%s is readable only by you (mode %o), and a flow is run by the service account'
                                     % (source, __import__('stat').S_IMODE(st.st_mode)), 'chmod 644 %s   (a flow holds no secrets: those go in --env-file)' % source,
                                     error='stage')
                staged, d = stage_copy(source, skip_private=True)
                stages.append(d)
                input_stages.append(d)
                rest = _set_value(rest, k0, None, str(staged))
                flow_alias = (str(staged), str(source))   # results name your file, not the copy
                sys.stderr.write('note: took only %s (it sits directly in %s); a flow that runs other files (runFlow: file) '
                                 'needs a folder of its own\n' % (source.name, root))
            else:
                staged, d = stage_copy(root, skip_private=True)   # never secrets, never your home
                stages.append(d)
                input_stages.append(d)
                rest = _set_value(rest, k0, None, str(staged / source.relative_to(root)))
        target = None
        out_idx = next(((k, v) for k, o, v in toks if o == '--output'), None)
        if out_idx:
            target = Path(out_idx[1]).expanduser().absolute()
            destination = OutputDirectory(target)
            resources.callback(destination.close)
            probe = target if target.exists() else target.parent
            if not os.access(probe, os.W_OK | os.X_OK):
                return _out_fail('flow', json_out, 'cannot write into %s as you (permission denied)' % probe, 'frostline flow F.yaml --output /tmp/flow')
            od = private_stage()
            stages.append(od)
            st = od.lstat()
            output_identity = (st.st_dev, st.st_ino)
            rest = _set_value(rest, out_idx[0], '--output', str(od))
        new = [x for j, x in enumerate(rest) if j not in drop] + (['--env-file', '-'] if env_text else [])
        fail_stage = None
        if target is None and '--dry-run' not in rest and not team_member():
            # DOGFOOD-1 #23: without --output the failure picture stays in the run record (the service account's); ask for a
            # copy in a folder of yours and hand it over next to you
            fail_stage = private_stage('fail-')
            resources.callback(shutil.rmtree, str(fail_stage), True)   # gone on every way out, a child that never starts included
            fail_as = local_png('flow-failure')
            new += ['--failure-copy', str(fail_stage), '--failure-as', str(fail_as)]
    except OSError as e:
        cleanup_inputs()
        if od is not None:
            shutil.rmtree(od, ignore_errors=True)
        return _out_fail('flow', json_out, 'could not stage the flow as you: %s' % e,
                         'put the flow in a folder of its own: mkdir -p ~/flows && cp %s ~/flows/ && frostline flow ~/flows/%s'
                         % (pos[0][1], Path(pos[0][1]).name), code=125, error='stage')
    child = subprocess.Popen(sudo_argv(head + new, interactive), stdin=subprocess.PIPE if env_text else None,
                             stdout=subprocess.PIPE, env=env_for(json_out))
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda n, _f: child.send_signal(n))
    if env_text:
        try:
            child.stdin.write('\n'.join(env_text).encode())
            child.stdin.close()
        except BrokenPipeError:
            pass
    data = child.stdout.read()
    rc = child.wait()
    problems = []
    if flow_alias:
        data = data.replace(flow_alias[0].encode(), flow_alias[1].encode())
    if fail_stage is None and target is None and rc == 11:   # a member's flow: the picture comes through `_evidence`
        def _fetch(name):
            q = subprocess.run(sudo_argv(['_evidence', name], interactive), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env_for(True))
            return q.stdout if q.returncode == 0 else None
        data = flow_failure_to_caller(data, _fetch)
    if fail_stage is not None:
        shot = fail_stage / 'failure.png'
        try:
            if shot.is_file() and not shot.is_symlink():
                _copy_nofollow(str(shot), str(fail_as))
        except OSError as e:
            sys.stderr.write('note: could not write the failure screenshot to %s (%s): frostline screenshot PATH takes a new one\n'
                             % (fail_as, e.strerror or e))
    if target is not None:
        od = stages[-1]
        rep_ = (json.dumps(str(target))[1:-1] if json_out else str(target)).encode()
        data = translate_output(data, od, target)
        problems = copy_back(od, target, destination)
    cleanup_inputs()
    # a flow whose step failed (exit 11) ran to its report: the outputs (report.json, failure.png) are complete and copied, so
    # the stage goes and the flow's own error is the only one (it used to add "service failed; output stage retained")
    step_failed = rc == 11
    if target is not None and not problems and (rc == 0 or step_failed):
        cleanup.extend(cleanup_output_stage(od, output_identity))
    sys.stdout.buffer.write(data)
    sys.stdout.flush()
    if problems:
        sys.stderr.write('frostline flow: could not copy %d item(s) into %s: %s (everything is still in %s)\n' % (
            len(problems), target, '; '.join(problems[:3]), stages[-1]))
        import frostline_errors as ERR  # tooling lane: a line that finishes the copy without sudo
        return _out_fail('flow', json_out, 'output copy incomplete; stage retained at %s' % stages[-1],
                         ERR.copy_back('flow', len(problems), target, problems[0], stages[-1])[1], code=rc or 125, error='publication',
                         recovery=recovery_records(data) + [{'path': str(od), 'role': 'client-stage', 'target': str(target),
                                    'state': 'copy-failed; target may be partial', 'authorization': 'caller'}])
    if rc != 0 and target is not None and not (step_failed and not cleanup):
        return _out_fail('flow', json_out, 'the service failed (%s), so nothing was published; what it wrote is kept at %s%s' % (
                             service_reason(data, rc), od, '; ' + '; '.join(cleanup) if cleanup else ''),
                         'inspect partial destination and retained recovery sources before retrying', code=rc,
                         error='publication', recovery=recovery_records(data) + [
                             {'path': str(od), 'role': 'client-stage', 'target': str(target),
                              'state': 'service-failed; target may be partial', 'authorization': 'caller'}])
    if cleanup:
        return _out_fail('flow', json_out, '; '.join(cleanup), 'inspect the retained stage', code=125, error='cleanup',
                         recovery=recovery_records(data) + [{'path': str(d), 'role': 'client-cleanup',
                                     'authorization': 'caller', 'state': 'cleanup-failed; inspect remaining contents'}
                                    for d in stages])
    return rc


def project_note():
    """agent-loop lane: what the folder you are in keeps for an agent (its recipes), read as you: the service user cannot
    read a mode-750 home. None when there is nothing to tell. A note never stops a command."""
    try:
        import frostline_project as P
        return P.summary()
    except Exception:   # noqa: BLE001 - a missing module, an unreadable folder: say nothing
        return None


def dev_source_line(checkout):
    """the `status` line about a dev source checkout; a kept (cached) one says since when and how it goes away"""
    kept = checkout.get('kept') or {}
    when = time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(kept['at'])) if kept.get('at') else None
    return '  Dev source  %s (%s, %d bytes%s)' % (checkout['path'], checkout['commit'], checkout['size_bytes'],
                                                  ', kept %s, frostline down --purge removes it' % when if when else '')


def run_with_project(passthrough, sm, json_out, interactive, *, journal=False, default_device=None, show_default=False, checkout=None):
    """run the command through the service user, then add the recipes line / fields, (optionally) default_device and the dev source checkout.
    The command's own output, errors and exit status are unchanged."""
    import frostline_project as P
    env = env_for(json_out)
    if journal:
        env = journal_service_env(env)
    p = subprocess.run(sudo_argv(passthrough, interactive), stdout=subprocess.PIPE, env=env)
    text = p.stdout.decode(errors='replace')
    if json_out:
        lines = text.rstrip('\n').split('\n')
        try:
            o = json.loads(lines[-1])
        except (ValueError, IndexError):
            o = None
        if isinstance(o, dict):
            extra = {}
            if sm and 'recipes' not in o:
                extra.update(P.public(sm))
            if checkout:
                extra['source_checkout'] = checkout
            if show_default:
                extra['default_device'] = default_device
                if os.environ.get('FROSTLINE_SESSION'):
                    extra['agent_session'] = os.environ['FROSTLINE_SESSION']
            if extra:
                lines[-1] = json.dumps(dict(o, **extra))
                text = '\n'.join(lines) + '\n'
    else:
        sys.stdout.write(text)
        extra_lines = []
        if show_default:
            extra_lines.append('  Default device  %s' % (default_device or 'none'))
        if sm and (line := P.line(sm)):
            extra_lines.append(line)
        if checkout:
            extra_lines.append(dev_source_line(checkout))
        text = ('\n'.join(extra_lines) + '\n') if extra_lines else ''
    sys.stdout.write(text)
    sys.stdout.flush()
    return p.returncode


class _Capture:
    """a stand-in for sys.stdout that keeps the bytes, so a command's answer can be shaped before it is printed"""

    def __init__(self):
        import io
        self.buffer = io.BytesIO()

    def write(self, text):
        self.buffer.write(text.encode() if isinstance(text, str) else text)
        return len(text)

    def flush(self):
        pass

    def isatty(self):
        return False


def _capture_flow(args, json_out, interactive):
    import contextlib
    cap = _Capture()
    with contextlib.redirect_stdout(cap):
        rc = yaml_flow_as_caller(list(args) + ['--json'], list(args), True, interactive)
    return rc, cap.buffer.getvalue().decode(errors='replace')


def recipe_save_as_caller(argv, json_out, interactive):
    """`frostline recipe save NAME --last N` (tooling r31): the service turns this session's journal into step rows
    (`recipe save --emit-steps`, nothing written there), and the file is written as you into your repository or scratch
    folder (the service user cannot read or write them)."""
    import frostline_project as P
    import frostline_recipes as RC
    try:
        name, opts = RC.split_save_args(argv[2:])
    except RC.RecipeError as e:
        return _out_fail('recipe', json_out, e.message, e.extra.get('next', 'frostline recipe save NAME --last 20'), code=2, error=e.kind)
    args = ['recipe', 'save', '--emit-steps', '--last', str(opts['last'])]
    if opts.get('include_reads'):
        args.append('--include-reads')
    if opts.get('app_id'):
        args += ['--app-id', opts['app_id']]
    p = subprocess.run(sudo_argv(args + ['--json'], interactive), stdout=subprocess.PIPE, env=env_for(True))
    text = p.stdout.decode(errors='replace')
    lines = text.rstrip('\n').split('\n') if text.strip() else []
    try:
        payload = json.loads(lines[-1])
    except (ValueError, IndexError):
        payload = None
    if not isinstance(payload, dict) or p.returncode != 0 or payload.get('ok') is not True:
        sys.stdout.write(text)
        return p.returncode or 1
    try:
        dest, where = RC.save_dest(P.summary(), name, opts.get('out'))
        doc = RC.recipe_document(payload.get('app_id'), payload.get('items') or [], payload.get('secrets') or [])
        RC.write_recipe(dest, doc)
    except RC.RecipeError as e:
        return _out_fail('recipe', json_out, e.message, e.extra.get('next', 'frostline recipe save NAME --last 20'), code=2, error=e.kind)
    out = RC.save_answer(name, dest, where, payload, payload.get('app_id'))
    if json_out:
        print(json.dumps(out))
    else:
        print('\n'.join(RC.saved_lines(out)))
    sys.stdout.flush()
    return 0


def recipe_as_caller(argv, json_out, interactive):
    """agent-loop lane: `frostline recipe list` and `frostline recipe NAME`, read as you (the service user cannot read your
    repository) and run as `frostline flow FILE`; a failure says which step of which recipe, what it expected, what is on screen"""
    import frostline_project as P
    import frostline_recipes as RC
    if argv[1:2] == ['save']:   # tooling r31: the journal is the service's, the recipe file is yours
        return recipe_save_as_caller(argv, json_out, interactive)
    try:
        name, opts = RC.split_args(argv[1:])
        sm = P.summary()
        if name == 'list':
            out = dict(RC.listing(sm), cmd='recipe')
            if json_out:
                print(json.dumps(out))
            else:
                print('\n'.join(RC.listing_lines(out)))
            return 0
        row = RC.resolve(sm, name)
        if os.environ.get('FROSTLINE_RUN_ID'):
            RC.check_run_env(row, opts)
    except RC.RecipeError as e:
        return _out_fail('recipe', json_out, e.message, e.extra.get('next', 'frostline recipe list'), code=2, error=e.kind)
    base, injected = RC.flow_args(row, opts, sm)

    def run(app):
        rc, text = _capture_flow(base + (['--app', app] if app else []), json_out, interactive)
        lines = text.rstrip('\n').split('\n') if text.strip() else []
        try:
            report = json.loads(lines[-1])
        except (ValueError, IndexError):
            report = None
        return rc, text, lines, report

    rc, text, lines, report = run(injected)
    if RC.wants_retry_without_app(report, injected):
        rc, text, lines, report = run(None)
        injected = None
    if not isinstance(report, dict):
        sys.stdout.write(text)
        return rc or 1
    shaped = dict(RC.shape(report, row, injected), cmd='recipe')
    if json_out:
        sys.stdout.write('\n'.join(lines[:-1] + [json.dumps(shaped)]) + '\n')
    else:
        sys.stdout.write('\n'.join(RC.run_lines(shaped)) + '\n')
    sys.stdout.flush()
    return rc


SVC_EXIT = {'usage': 2, 'not-found': 2, 'running': 2, 'no-session': 2, 'timeout': 5, 'permission': 125}


def scope_device():
    """the device a caller's services and jobs belong to: --device / FROSTLINE_DEVICE, else the default device (your own name on a
    shared box, `default` alone). Two agents that both omit it share it"""
    import frostline_users as USERS
    if DEVICE_ARG and DEVICE_ARG != 'auto':
        return DEVICE_ARG
    if USERS.multi_user():
        import pwd
        return USERS.default_device(pwd.getpwuid(os.getuid()).pw_name)
    return 'default'


def live_device_names():
    """the names of the devices of this account that are up, or None when the table cannot be read. Read only when a shared
    service's users are counted"""
    import pwd

    import frostline_users as USERS
    account = pwd.getpwuid(os.getuid()).pw_name
    multi = bool(USERS.multi_user())
    try:
        if multi:
            query = subprocess.run(sudo_argv(['devices', '--all', '--json'], False), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   stdin=subprocess.DEVNULL, env=env_for(True), timeout=10)
        else:
            query = subprocess.run([sys.executable, '-B', os.path.abspath(ENTRY), 'devices', '--json'], stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=env_for(True), timeout=10)
        table = json.loads(query.stdout.decode(errors='replace').strip().splitlines()[-1]) if not query.returncode else None
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None
    if not isinstance(table, dict):
        return None
    default = USERS.default_device(account) if multi else 'default'
    return {row.get('device') or default for row in table.get('devices', [])
            if isinstance(row, dict) and not row.get('internal') and row.get('owner') in (None, account)
            and row.get('state') not in ('ended', 'failed', 'orphaned')}


def session_info(interactive):
    """(device key, seconds left) of the session that is up, as the service says; None when none is ready"""
    try:
        p = subprocess.run(sudo_argv(['status', '--json'], interactive), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env_for(True), timeout=60)
        o = json.loads(p.stdout.decode(errors='replace').strip().splitlines()[-1])
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return None
    if o.get('state') != 'ready':
        return None
    return (o.get('device') or DEVICE_ARG or 'default', float(o.get('remaining_s') or 0))


def svc_as_caller(argv, json_out, interactive):
    """agent-loop lane: `frostline svc ...` and `frostline job ...`, as you: your own processes, your own state folder"""
    import frostline_project as P
    import frostline_svc as S
    import frostline_users as USERS
    verb = argv[0]
    try:
        S.refuse_service_account()   # root or the service account (read from the install's record) never starts a member's command
        sm = P.summary()
        defs = P.read_services(sm['project'])[0] if sm and sm.get('project') else {}
        session = session_info(interactive) if '--session' in argv else None
        multi = bool(USERS.multi_user())
        out = S.run(verb, argv[1:], session=session, multi_user=multi, project={'services': defs, 'root': (sm or {}).get('project')},
                    device=scope_device(), live=live_device_names)
    except S.SvcError as e:
        body = dict(e.extra, ok=False, cmd=verb, error=e.kind, message=e.message)
        if json_out:
            print(json.dumps(body))
        else:
            sys.stderr.write('x %s\n' % e.message)
            for t in ((e.extra.get('job') or {}).get('tail') or [])[-8:]:
                sys.stderr.write('    | %s\n' % t)
            sys.stderr.write('  Next:  %s\n' % e.extra.get('next', 'frostline help %s' % verb))
        return SVC_EXIT.get(e.kind, 1)
    out['cmd'] = verb
    if json_out:
        print(json.dumps(out))
    else:
        print('\n'.join(S.lines_of(out)))
    return 0


def wait_job_as_caller(argv, json_out):
    """`wait --for job:NAME` when NAME is one of your jobs (a Frostline run of that name is the service's); None when it is not"""
    import frostline_svc as S
    words = [x for x in argv[argv.index('--for') + 1:argv.index('--for') + 3] if not x.startswith('-')]
    name = None
    if words and words[0].startswith('job:'):
        name = words[0][4:]
    elif len(words) > 1 and words[0] == 'job':
        name = words[1]
    if not name or not S.NAME_RE.match(name):
        return None
    import frostline_project as P
    sm = P.summary()
    key = S.find_key(name, scope_device(), (sm or {}).get('project'))
    if S.current(key) is None:
        return None
    shown, name = name, key
    timeout = 300.0
    for i, x in enumerate(argv):
        try:
            if x == '--timeout' and i + 1 < len(argv):
                timeout = float(argv[i + 1])
            elif x.startswith('--timeout='):
                timeout = float(x.split('=', 1)[1])
        except ValueError:
            pass
    try:
        out = dict(S.wait(name, timeout), cmd='wait', condition='job')
    except S.SvcError as e:
        body = dict(e.extra, ok=False, cmd='wait', error=e.kind, message=e.message)
        print(json.dumps(body)) if json_out else sys.stderr.write('x %s\n  Next:  %s\n' % (e.message, e.extra.get('next', '')))
        return SVC_EXIT.get(e.kind, 1)
    if not out['ok']:
        out['error'] = 'job-failed'
        out['message'] = 'job %s %s%s' % (shown, out['state'], ' with exit code %s' % out['exit_code'] if out.get('exit_code') is not None else '')
        out['next'] = 'frostline svc logs %s' % shown
    if json_out:
        print(json.dumps(out))
    else:
        print(('+ job %s %s' % (shown, out['state'])) if out['ok'] else 'x ' + out['message'])
        for t in (out.get('tail') or [])[-8:] if not out['ok'] else []:
            print('    | ' + t)
    return 0 if out['ok'] else 1


def run_ps_with_jobs(passthrough, json_out, interactive):
    """`frostline ps`: the service's answer, then your own services and jobs (the service cannot read your job table)"""
    import frostline_svc as S
    p = subprocess.run(sudo_argv(passthrough, interactive), stdout=subprocess.PIPE, env=env_for(json_out))
    text = p.stdout.decode(errors='replace')
    every = [(S.public(j), j) for n in S.names() for j in [S.current(n)] if j]
    live = [r for r, j in every if r['state'] not in S.TERMINAL]
    left = [dict(r, leftover=len(S.tree_members(j))) for r, j in every if r['state'] in S.TERMINAL and S.tree_members(j)]
    rows = live + left   # what is up, and what ended but left processes behind; the rest of the table is `svc status`
    ended = len(every) - len(rows)
    if json_out:
        lines = text.rstrip('\n').split('\n')
        try:
            o = json.loads(lines[-1])
        except (ValueError, IndexError):
            o = None
        if isinstance(o, dict):
            lines[-1] = json.dumps(dict(o, jobs=rows, jobs_live=len(live), jobs_ended=ended))
            text = '\n'.join(lines) + '\n'
    else:
        sys.stdout.write(text)
        text = ('services and jobs of yours (%d running%s):\n  %s\n' % (len(live), ', %d ended: frostline svc status' % ended if ended else '',
                                                                       '\n  '.join(S.lines_of({'jobs': rows})))) if rows else ''
    sys.stdout.write(text)
    sys.stdout.flush()
    return p.returncode


def run_down_with_jobs(passthrough, argv, json_out, interactive, *, explicit_device=None):
    """`frostline down`: the service's answer, then the jobs tied to that session stopped too (and named in the answer).
    --purge is answered here and never reaches the service."""
    import frostline_devsource as DS
    import frostline_svc as S
    passthrough = [x for x in passthrough if x != '--purge']
    # a session's device name is what the service calls it: your own name on a shared box, `default` alone. Asked before the down, which ends it.
    key = DEVICE_ARG
    has_jobs = False
    try:
        has_jobs = bool(S.names())
    except Exception:   # noqa: BLE001
        has_jobs = False
    if has_jobs and not key and '--all' not in argv and any(j and j.get('state') not in S.TERMINAL and j.get('session') for j in (S.current(n) for n in S.names())):
        info = session_info(interactive)
        key = info[0] if info else None
    target_dev = None if '--all' in argv else (key or dev_source_device())
    dev_snap = DS.snapshot(target_dev)
    prior_jobs = {}
    if has_jobs:
        for n in S.names():
            j = S.current(n)
            if j and j.get('state') not in S.TERMINAL:
                prior_jobs[n] = (j.get('created'), j.get('token'))
    p = subprocess.run(sudo_argv(passthrough, interactive), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env_for(json_out))
    text = p.stdout.decode(errors='replace')
    err_text = (p.stderr or b'').decode(errors='replace')
    tied = [n for n in (S.names() if has_jobs else ()) for j in [S.current(n)] if j and j.get('state') not in S.TERMINAL and j.get('session')
            and n in prior_jobs and (j.get('created'), j.get('token')) == prior_jobs[n]
            and j.get('scope') != 'shared' and ('--all' in argv or j['session'] == (key or 'default'))]
    shared = [n for n in (S.names() if has_jobs else ()) for j in [S.current(n)] if j and j.get('state') not in S.TERMINAL and j.get('scope') == 'shared'
              and n in prior_jobs and (j.get('created'), j.get('token')) == prior_jobs[n]
              and ('--all' in argv or (key or scope_device()) in [u['device'] for u in S.read_users(n)])]
    answer = None
    try:
        answer = json.loads(text.rstrip('\n').split('\n')[-1]) if json_out else None
    except (ValueError, IndexError):
        pass
    no_session = bool(answer and answer.get('error') in ('no-session', 'gone', 'not-ready')) if json_out else bool(
        p.returncode in (3, 6) or re.search(r'\b(no[- ]session|no frostline session|session is .* not ready)\b', text + '\n' + err_text, re.I))
    ok_down = (p.returncode == 0) or no_session
    # down-by-session: a down that names its session (--session / --started-before) and finds another one on the device stopped
    # nothing (not_current), or one whose session ended during its wait while a newer one began there (superseded_by): the jobs,
    # shared services and dev checkout of that device belong to the newer session and stay (REVIEW-1286 F5)
    addressed = any(x in ('--session', '--unclaimed') or x.startswith(('--session=', '--started-before')) for x in argv)
    left_alone = bool(answer.get('not_current') or answer.get('superseded_by')) if json_out and answer else bool(
        (addressed and re.search(r'\bnothing was stopped\b', text)) or re.search(r'\bruns a newer session\b', text))
    # down --all: the devices whose listed session was gone and a newer one runs there now (started_meanwhile) keep theirs
    newer = set(answer.get('started_meanwhile') or []) if json_out and answer and '--all' in argv else set()
    if '--all' in argv and not json_out and re.search(r'\bstarted meanwhile\b', text):
        newer = {m for m in re.findall(r'started meanwhile on ([\w.-]+)', text)} or {None}   # human: named per device
    if left_alone:
        tied, shared = [], []
    if newer:
        tied = [n for n in tied if (S.current(n) or {}).get('session') not in newer]
    if not ok_down:
        tied = []   # the service's own down failed (permission, busy, timeout): the session is still there, so its jobs stay
    if p.returncode and not no_session:
        shared = []
    stopped = [S.public(x) for n in tied for x in [S.stop(n, 'session')] if x]
    for n in shared:   # the shared services this device used: the last device out stops them
        who = [u['device'] for u in S.read_users(n)] if '--all' in argv else [key or scope_device()]
        for device in who:
            if device in newer:
                continue
            got, did = S.release_shared(n, device, live_device_names)
            if did:
                stopped.append(S.public(got))
    if not ok_down or left_alone or None in newer:
        outcomes = []
    elif newer:   # down --all with devices left to a newer session: each other device's checkout, never one of those
        outcomes = [r for row in (answer.get('stopped') or []) if row.get('device') not in newer
                    for r in DS.remove(row.get('device') or 'default', purge='--purge' in argv, generations=dev_snap)]
    else:
        outcomes = DS.remove(target_dev, purge='--purge' in argv, generations=dev_snap)
    skipped_leased = [r for r in outcomes if r.get('skipped_leased')]
    removed_rows = [r for r in outcomes if not r.get('kept') and not r.get('evicted') and not r.get('skipped_leased')]
    purge_failed = '--purge' in argv and not ok_down
    purge_leased = '--purge' in argv and bool(skipped_leased)
    purged_only = '--purge' in argv and p.returncode != 0 and no_session and bool(removed_rows) and not purge_leased
    if purged_only:
        if json_out:
            out_obj = {'ok': True, 'cmd': 'down', 'state': 'no-session', 'dev_source_purged': True,
                       'dev_source_removed': [r['stage'] for r in removed_rows]}
            if stopped:
                out_obj['jobs_stopped'] = [x['name'] for x in stopped]
            text = json.dumps(out_obj) + '\n'
        else:
            extra_lines = []
            if stopped:
                extra_lines.append('stopped with the session: %s' % ', '.join(x['name'] for x in stopped))
            extra_lines.append('purged %d kept dev source checkout(s)' % len(removed_rows))
            text = '\n'.join(extra_lines) + '\n'
        sys.stdout.write(text)
        sys.stdout.flush()
        return 0
    if err_text:
        sys.stderr.write(err_text)
        sys.stderr.flush()
    exit_code = p.returncode
    if purge_leased:
        exit_code = p.returncode if p.returncode else 4
    if json_out:
        lines = text.rstrip('\n').split('\n')
        try:
            o = json.loads(lines[-1])
        except (ValueError, IndexError):
            o = None
        if isinstance(o, dict) and (stopped or outcomes or purge_failed or purge_leased):
            extra = {}
            if purge_failed or purge_leased:
                extra['dev_source_purged'] = False
            if purge_leased:
                extra['ok'] = False
                extra['error'] = 'busy'
                extra['dev_source_in_use'] = [r['stage'] for r in skipped_leased]
                extra['message'] = 'dev source checkout was not purged because another dev command holds its lease'
            if stopped:
                extra['jobs_stopped'] = [x['name'] for x in stopped]
            if outcomes:
                kept = [r for r in outcomes if r.get('kept')]
                evicted = [r for r in outcomes if r.get('evicted')]
                if kept:
                    extra['dev_source_kept'] = kept
                if evicted:
                    extra['dev_source_evicted'] = [r['stage'] for r in evicted]
            lines[-1] = json.dumps(dict(o, **extra))
            text = '\n'.join(lines) + '\n'
    else:
        sys.stdout.write(text)
        extra_lines = []
        if purge_failed:
            extra_lines.append('dev source checkout was not purged because down failed')
        if purge_leased:
            extra_lines.append('dev source checkout was not purged because another dev command is using it (%s)'
                               % ', '.join(r['stage'] for r in skipped_leased))
        if stopped:
            extra_lines.append('stopped with the session: %s' % ', '.join(x['name'] for x in stopped))
        for row in (r for r in outcomes if r.get('kept')):
            extra_lines.append('kept the dev source checkout (%s, %d bytes) for the next dev; down --purge removes it'
                               % (row['commit'][:12], row['size_bytes']))
        for row in (r for r in outcomes if r.get('evicted')):
            extra_lines.append('evicted a kept checkout past the age or size limit (%s)' % row['stage'])
        text = ('\n'.join(extra_lines) + '\n') if extra_lines else ''
    sys.stdout.write(text)
    sys.stdout.flush()
    return exit_code


def take_look_options(passthrough, argv):
    """(passthrough, argv, options) of `look` without --diff [last|baseline:NAME], --save-baseline NAME and --mask NAME, which the client answers"""
    opts, out_p, out_a = {}, [], []
    for target, source in ((out_p, passthrough), (out_a, argv)):
        found = {}
        k = 0
        while k < len(source):
            x = source[k]
            name, eq, val = x.partition('=')
            if name == '--diff':
                if not eq and k + 1 < len(source) and (source[k + 1] == 'last' or source[k + 1].startswith('baseline:')):
                    k += 1
                    val = source[k]
                found['diff'] = val or 'last'
            elif name == '--save-baseline':
                if not eq and k + 1 < len(source):
                    k += 1
                    val = source[k]
                found['save_baseline'] = val
            elif name == '--mask':
                if not eq and k + 1 < len(source):
                    k += 1
                    val = source[k]
                found.setdefault('mask', []).append(val)
            else:
                target.append(x)
            k += 1
        opts = opts or found   # the same words are in both lists: read them once
    return out_p, out_a, opts


def look_diff_as_caller(o, opts, keep):
    """add `diff` / `baseline` to a look's answer, as you; the picture and labels are the service's, the files are yours"""
    import base64

    import frostline_lookdiff as LD
    try:
        import frostline_config as FC
        kit = FC.kit_release(Path(HOME))
    except Exception:   # noqa: BLE001 - the kit name is only a label on the comparison
        kit = None
    app = None
    try:   # the app that is up: a look of another app is not a baseline of this one
        p = subprocess.run(sudo_argv(['status', '--json'], False), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env_for(True), timeout=30,
                           stdin=subprocess.DEVNULL)
        st = json.loads(p.stdout.decode(errors='replace').strip().splitlines()[-1])
        app = (st.get('app') or {}).get('bundle_id')
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        pass
    try:
        png = base64.b64decode(o['png_b64'])
        LD.apply(o, png, opts, DEVICE_ARG or os.environ.get('FROSTLINE_DEVICE') or 'default', kit=kit, app=app)
    except (LD.DiffError, OSError, ValueError, MemoryError) as e:
        o['diff'] = {'against': opts.get('diff'), 'comparable': False, 'reason': str(getattr(e, 'message', e)), 'sentence': str(getattr(e, 'message', e))}
    if keep is not None and isinstance(o.get('labels'), list) and len(o['labels']) > keep:
        o['labels'] = o['labels'][:keep]
        o['labels_note'] = '%d of %d labels shown. Pass --all-labels to see all.' % (keep, o.get('labels_total', keep))
    return o


def _self_cli(args, timeout=1800, *, input_data: bytes | None = None):
    """one frostline command through this same client (as you, with the device you chose), its JSON answer: (exit code, object or None).
    Progress on stderr reaches your terminal."""
    try:
        p = subprocess.run([sys.executable, '-B', os.path.abspath(ENTRY)] + list(args) + ['--json'], stdout=subprocess.PIPE,
                           stdin=subprocess.DEVNULL if input_data is None else None, input=input_data,
                           env=env_for(True), timeout=timeout)
    except subprocess.TimeoutExpired:
        return 5, {'ok': False, 'error': 'timeout', 'message': 'frostline %s did not finish in %d s' % (args[0], timeout)}
    try:
        return p.returncode, json.loads(p.stdout.decode(errors='replace').strip().splitlines()[-1])
    except (ValueError, IndexError):
        return p.returncode, None


def dev_source_device():
    import frostline_users as users
    if DEVICE_ARG:
        return DEVICE_ARG
    caller = os.environ.get('USER') or os.environ.get('LOGNAME')
    return users.default_device(caller) if caller and users.multi_user() else 'default'


def dev_from_source(options, say, multi_user):
    import hashlib
    from contextlib import chdir
    from pathlib import Path

    import frostline_dev as dev
    import frostline_devsource as source
    import frostline_project as project
    import frostline_svc as services

    path, repository, ref = (options.pop(key, None) for key in ('source', 'repo', 'ref'))
    trust = options.pop('trust_source', None)   # None: no flag; '': the flag without a commit; else the commit it names
    limit = int(options.pop('source_limit_mib', 2048)) << 20
    if limit < 1 << 20 or limit > 32 << 30:
        raise source.SourceError('--source-limit-mib takes 1 to 32768')
    fetched_stage = source.stage_of(path) if path else None   # --source pointed at a checkout this tool fetched
    if repository and not ref:
        raise source.SourceError('--repo needs --ref REF (a branch, a full commit id or a pull request number)')
    if path and (repository or ref):
        raise source.SourceError('choose --source PATH, or --ref REF (of --repo REPOSITORY, else of this folder\'s own repository)')
    if trust is not None and not ref and not fetched_stage:
        local_root = Path(path).expanduser().resolve() if path else Path.cwd()
        local_sm = project.summary(local_root) if local_root.is_dir() else None
        local_reload = (local_sm or {}).get('reload')
        if not (local_reload and local_reload.get('kind') == 'exec'):
            raise source.SourceError('choose --source PATH, or --ref REF (of --repo REPOSITORY, else of this folder\'s own repository)')
    receipt = None
    begin = time.monotonic()
    device = dev_source_device()
    if ref and not repository:
        repository = source.default_repo()
    if device == 'auto' and repository:
        raise source.SourceError('pick a named device before fetching a source')
    fetched = None
    stale_stage = source.checkout_at(device) if repository else fetched_stage
    my_identity = None
    with contextlib.ExitStack() as stack:
        with source.lock():   # the fetch and the claim only: a long dev never holds it, so down is never kept waiting
            if repository:
                def gate(commit):   # a switch changes the worktree that services run from: it needs the commit named first, even for --dry-run
                    why = source.trust_refusal({'commit': commit}, trust)
                    return why and why + ' (a switch changes the checkout your services are running from: nothing was changed)'
                try:
                    path, receipt, reused = source.checkout(device, repository, ref, limit, say, gate=gate)
                except source.Untrusted as e:
                    return 2, {'ok': False, 'error': 'untrusted-source', 'source_checkout': source.visible(device), 'commit': e.commit,
                               'previous_commit': e.details.get('previous_commit'), 'message': str(e),
                               'stages': [dict(stage='fetch', ok=True, took_s=round(time.monotonic() - begin, 3), detail='fetched, not checked out')]}
                fetched = dict(stage='fetch', ok=True, took_s=round(time.monotonic() - begin, 3), skipped=reused,
                               detail='reused pinned checkout' if reused else
                               ('switched %s to %s' % (receipt['switched_from'][:12], receipt['commit'][:12]) if receipt.get('switched_from')
                                else 'fetched pinned commit'))
            elif fetched_stage:
                receipt = source.claim(fetched_stage)
                if not receipt:
                    raise source.SourceError('no receipt for this checkout: it is not one this tool fetched')
                fetched = dict(stage='fetch', ok=True, took_s=0, detail='an existing pinned checkout', skipped=True)
            if receipt and not options['dry_run'] and not receipt.get('switched_from'):
                why = source.trust_refusal(receipt, trust)
                if why:
                    return 2, {'ok': False, 'error': 'untrusted-source', 'source_checkout': source.visible(device),
                               'commit': receipt['commit'], 'stages': [fetched], 'message': why}
            if receipt and stale_stage:
                my_identity = source.stage_identity(receipt)
                if receipt.pop('prepare_stale', None):
                    source.write(stale_stage / 'receipt.json', receipt)   # the flag was stored with the receipt; consume it here
                    options['prepare_reset'] = True
                    if fetched:
                        fetched['detail'] += '; a lockfile changed while it was kept: prepare runs again'
                stack.enter_context(source.stage_lease(stale_stage))
        root = Path(path).expanduser().resolve() if path else Path.cwd()
        if not root.is_dir():
            raise source.SourceError('source must be an existing project directory')
        options['source_changed'] = bool(receipt and receipt.get('switched_from'))
        options['source_commit'] = receipt.get('commit') if receipt else None
        options['app_name'] = options.pop('app', None)
        options['trust_source'] = trust
        options['native_changed'] = []
        with chdir(root):
            sm = project.summary()
            if path and not options['dry_run'] and sm and (unsafe := project.unsafe_project_file(sm['project'])):
                raise source.SourceError(unsafe)
            app = options['app_name'] or ((sm or {}).get('settings') or {}).get('app')
            current_native = list((sm or {}).get('native') or [])
            if receipt and app and (sm or {}).get('project'):
                worktree = Path(receipt['path'])
                project_root = Path(sm['project'])
                if project_root.is_relative_to(worktree):
                    with source.lock():
                        if source.read(stale_stage / 'receipt.json').get('commit') != receipt['commit']:
                            raise source.SourceError('the source checkout changed during dev; retry with the desired ref')
                        baseline, saved_patterns = source.native_baseline(receipt, app, current_native)
                        if baseline != receipt['commit'] and not options['build']:
                            relative = project_root.relative_to(worktree)
                            if saved_patterns is None:
                                project_file = relative.joinpath(*project.PROJECT_FILE).as_posix()
                                old_patterns, problems = source.baseline_project(worktree, receipt, baseline, project_file, limit, say)
                                sm['settings_problems'].extend(problems)
                            else:
                                old_patterns = saved_patterns
                            patterns = set(old_patterns) | set(current_native)
                            if patterns and not sm['settings_problems']:
                                source.ensure_baseline_commit(worktree, receipt, baseline, limit, say)
                                paths, submodules = source.changed_paths_detail(worktree, baseline, receipt['commit'], limit, say)
                                prefix = relative.as_posix() + '/' if relative.parts else ''
                                paths = [name[len(prefix):] for name in paths if name.startswith(prefix)]
                                submodules = {name[len(prefix):] for name in submodules if name.startswith(prefix)}
                                options['native_changed'] = project.native_hits(paths, patterns, submodules=submodules)
            rc, out = dev.dev(sm, _self_cli, multi_user=multi_user, say=say, **options)
        if receipt:
            out.setdefault('stages', []).insert(0, fetched)
            out['took_s'] = round(time.monotonic() - begin, 3)
            out['timings'] = dict({x['stage']: x['took_s'] for x in out['stages'] if 'took_s' in x}, total=out['took_s'])
            live = (out.get('running') or {}).get('device') or {}
            with source.lock():
                build_ok = any(stage['stage'] == 'build' and stage['ok'] and not stage.get('skipped') for stage in out['stages'])
                bundle_ok = any(stage['stage'] == 'bundle' and stage['ok'] for stage in out['stages'])
                if app and options['build'] and not options['dry_run'] and build_ok and bundle_ok:
                    current_receipt = source.read(stale_stage / 'receipt.json')
                    if current_receipt.get('commit') == receipt['commit'] and source.stage_identity(current_receipt) == my_identity:
                        source.native_built(receipt, app, current_native)
                current = source.measure(device) or receipt
                if source.stage_identity(current) == my_identity and live.get('up') and live.get('session') and not current.get('session'):
                    current['session'] = live['session']
                    source.write(source.checkout_at(device) / 'receipt.json', current)
                    # Wait under the caller's existing service supervisor, one reaper per session (a second dev in the same session
                    # finds it running). The down path also removes immediately.
                    tag = 'dev-source-%s-%s' % (source.checkout_at(device).name[:12], hashlib.sha256(live['session'].encode()).hexdigest()[:8])
                    held = services.current(services.scope_key(tag, device))
                    if not held or held.get('state') in services.TERMINAL:
                        services.start(tag, [sys.executable, '-B', source.__file__, '_reap', os.path.abspath(ENTRY), device,
                                             live['session']], kind='job', device=device,
                                       ttl_s=min(services.MAX_TTL_S, (live.get('remaining_s') or 1380) + 90))
            out['source_checkout'] = source.visible(device)
    return rc, out


DEV_SWITCHES = ('--build', '--no-recipe', '--dry-run', '--reload')
DEV_VALUES = ('--recipe', '--minutes', '--build-timeout', '--source', '--repo', '--ref', '--source-limit-mib', '--expect-visible', '--app', '--backend')


def dev_options(rest):
    """the options of `frostline dev` from the words after it; DevError('usage') names what is wrong"""
    import frostline_dev as DV
    import frostline_devsource as DS
    import frostline_project as P
    opts = {'build': False, 'no_recipe': False, 'dry_run': False, 'recipe': None, 'minutes': None, 'build_timeout': 1800, 'launch': []}
    k = 0
    while k < len(rest):
        name, eq, val = rest[k].partition('=')
        if name in DEV_SWITCHES:
            if eq:
                raise DV.DevError('usage', '%s does not take a value' % name)
            opts[name[2:].replace('-', '_')] = True
        elif name == '--trust-source':
            # trust names the commit it covers: --trust-source COMMIT. Bare, it is a refusal that prints the commit.
            if not eq and k + 1 < len(rest) and not rest[k + 1].startswith('--'):
                k += 1
                val = rest[k]
            if (eq or val) and not DS.COMMIT_WORD.fullmatch(val):
                raise DV.DevError('usage', '--trust-source takes the commit id (7 to 64 hex digits) that dev printed, not %r' % val)
            opts['trust_source'] = val.lower()
        elif name in DEV_VALUES:
            if not eq:
                k += 1
                val = rest[k] if k < len(rest) else ''
            if not val:
                raise DV.DevError('usage', name + ' requires a value')
            if name == '--app' and not P._APP_RE.match(val):
                raise DV.DevError('usage', '--app takes the name of an added app (frostline apps)')
            opts[name[2:].replace('-', '_')] = DV.backend_url(val) if name == '--backend' else val
        else:
            next_index = DV.take_up_option(rest, k, opts['launch'])
            if next_index is None:
                raise DV.DevError('usage', 'dev has no option %s' % name)
            k = next_index
            continue
        k += 1
    return opts


def dev_as_caller(argv, json_out, interactive):
    """agent-loop lane: `frostline dev` and `frostline project status`, as you (frostline_dev.py)"""
    import frostline_dev as DV
    import frostline_devsource as DS
    import frostline_project as P
    import frostline_svc as S
    import frostline_users as USERS
    verb, rest = argv[0], argv[1:]
    sm = P.summary()
    try:
        S.refuse_service_account()
        if verb == 'project':
            if rest[:1] not in (['status'], []) or len(rest) > 1:
                return _out_fail('project', json_out, 'project takes status', 'frostline project status', code=2, error='usage')
            out = DV.project_status(sm, _self_cli, device=scope_device())
            out['cmd'] = 'project'
            rc = 0 if out.get('ok') else 2
        else:
            opts = dev_options(rest)
            try:
                import math
                opts['build_timeout'] = float(opts['build_timeout'])
                if not math.isfinite(opts['build_timeout']) or opts['build_timeout'] <= 0:
                    raise ValueError
                if 'source_limit_mib' in opts:
                    opts['source_limit_mib'] = int(opts['source_limit_mib'])
                if opts['minutes'] is not None and not str(opts['minutes']).isdigit():
                    raise ValueError
            except ValueError:
                return _out_fail('dev', json_out, '--minutes and --build-timeout take numbers', 'frostline help dev', code=2, error='usage')
            if opts['minutes'] is not None:   # r25 T5: refused before any stage runs, as `up` does (1..1440)
                import argparse as _ap

                import frostline_cliux as CU
                try:
                    opts['minutes'] = CU.minutes(opts['minutes'])
                except _ap.ArgumentTypeError as e:
                    return _out_fail('dev', json_out, '--minutes: %s' % e, 'frostline help dev', code=2, error='usage')
            opts.update(device=scope_device(), live=live_device_names)
            rc, out = dev_from_source(opts, lambda line: print(line, file=sys.stderr, flush=True), bool(USERS.multi_user()))
            out['cmd'] = 'dev'
    except DS.SourceError as e:
        if json_out:
            print(json.dumps(dict(ok=False, cmd=verb, error='source', message=str(e), **e.details)))
        else:
            print(str(e), file=sys.stderr)
        return 2
    except (DV.DevError, S.SvcError) as e:
        return _out_fail(verb, json_out, e.message, e.extra.get('next', 'frostline help %s' % verb), code=2, error=e.kind)
    if json_out:
        print(json.dumps(out))
    else:
        print('\n'.join(DV.status_lines(out) if verb == 'project' else DV.lines_of(out)))
    return rc


def compare_as_caller(argv, json_out, interactive):
    """r28: `frostline compare` (frostline_compare.py), as you: the passes are `dev --ref`, `relaunch --clear-state` and `recipe` through this client"""
    import frostline_compare as CMP
    import frostline_devsource as DS
    import frostline_svc as S
    def cli(args):
        rc, out = _self_cli(args)
        return rc, out or {}
    def say(line):
        print(line, file=sys.stderr, flush=True)
    try:
        S.refuse_service_account()
        o = CMP.parse(argv[1:])
        code, res = CMP.compare(o, cli, say)
    except CMP.CompareError as e:
        return _out_fail('compare', json_out, e.message, e.extra.get('next', 'frostline help compare'), code=e.code, error=e.kind)
    except S.SvcError as e:
        return _out_fail('compare', json_out, e.message, e.extra.get('next', 'frostline help compare'), code=2, error=e.kind)
    except DS.SourceError as e:
        return _out_fail('compare', json_out, str(e), 'frostline help compare', code=2, error='source')
    if json_out:
        print(json.dumps({k: v for k, v in res.items() if k != 'steps'} | {'steps': [{k: v for k, v in s.items() if k != 'pixels'} | {'pixels': s.get('pixels')} for s in res.get('steps', [])]}))
    else:
        print('\n'.join(res['report']))
    return code


def run_device(device, cli):
    """A team code-mode run pins a device owned by the invoking account."""
    import pwd

    import frostline_users as users

    account = pwd.getpwuid(os.getuid()).pw_name
    fallback = users.default_device(account)
    chosen = device or fallback
    if chosen == 'auto':
        raise ValueError('run needs one named device. Your default is %s' % fallback)
    inventory = cli()
    if not inventory.get('ok'):
        raise ValueError('could not verify device ownership for run')
    record = next((row for row in inventory.get('devices', []) if row.get('device') == chosen), None)
    if record is not None:
        owned = record.get('owner') == account and not record.get('internal')
    else:
        owned = (chosen in users.own_devices(account) or chosen == users.tool_device(account)
                 or chosen == read_default_device() and re.fullmatch(users.SESSION_DEVICE_RE, chosen) is not None)
    if not owned:
        raise ValueError('run needs a device owned by %s. Use %s or check frostline devices' % (account, fallback))
    return chosen


def member_devices_up(inventory, account):
    """How many devices this account has up (the ceiling on its concurrent runs); at least one. A device without an owner
    record (a single-owner install) is the account's own."""
    count = 0
    for row in inventory.get('devices', []) if isinstance(inventory, dict) else []:
        if (isinstance(row, dict) and not row.get('internal') and row.get('owner') in (None, account)
                and row.get('state') not in ('ended', 'failed', 'orphaned')):
            count += 1
    return max(1, count)


def _json_usage_parser(verb: str, description: str | None = None) -> argparse.ArgumentParser:
    """An argparse parser for a caller verb that answers a bad option as the CLI does: one JSON usage error, exit 2."""

    class Parser(argparse.ArgumentParser):
        def error(self, message: str) -> NoReturn:
            print(json.dumps({'ok': False, 'cmd': verb, 'error': 'usage', 'message': message,
                              'next': 'frostline %s --help' % verb}, ensure_ascii=False))
            sys.exit(2)

    return Parser(prog='frostline ' + verb, description=description)


def watch_as_caller(argv, interactive):
    import argparse
    from contextlib import redirect_stdout
    from io import StringIO

    import frostline_region_record as region
    from frostline_run_verbs import routes

    parser = _json_usage_parser('watch', description='Observe a region while a JSON plan acts.')
    region.add_watch_arguments(parser)
    args = parser.parse_args(argv)

    def reply(value):
        print(json.dumps(value, ensure_ascii=False, separators=(',', ':')))
        return 0 if value.get('ok') else 2

    try:
        if args.during == '-':
            data = sys.stdin.buffer.read(32769)
        else:
            with open(args.during, 'rb') as source:
                data = source.read(32769)
        steps = json.loads(data) if len(data) <= 32768 else None
        if not isinstance(steps, list) or not 1 <= len(steps) <= 12 or any(
                not isinstance(step, dict) or step.keys() - {'name', 'args'}
                or not isinstance(step.get('name'), str) or step['name'] not in routes()
                or not isinstance(step.get('args', {}), dict) for step in steps):
            raise ValueError('during needs 1 to 12 declared verb calls in at most 32 KiB')
        locator = dict(zip(('x', 'y', 'w', 'h'), region.point_rect(args.rect), strict=True)) if args.rect else args.element
        region.target_args(locator)
        options = json.dumps({'target': locator, 'frames': args.frames,
                              'scale': 'native' if args.scale == 'native' else 1})
    except (ValueError, OSError, UnicodeError) as error:
        return reply({'ok': False, 'error': 'usage', 'message': str(error)[:200]})
    script = (
        'const actions=[];const result=d.watch({...' + options + ',during:()=>{for (const step of '
        + json.dumps(steps) + ') {const action=d.verb(step.name,step.args);'
        'actions.push({ok:action.ok,error:action.error});if(!action.ok) break;}}});'
        'console.log(JSON.stringify({...result,actions}));'
    )
    out = StringIO()
    with redirect_stdout(out):
        run_as_caller(['run', '-c', script, '--mcp-images'], True, interactive)
    try:
        run_receipt = json.loads(out.getvalue())
        observation = json.loads(run_receipt['stdout'])
        observation['run'] = run_receipt.get('run_id')
        observation['_images'] = run_receipt.get('_images', [])
        observation['ok'] = observation['ok'] and all(action['ok'] for action in observation['actions'])
        return reply(observation)
    except (ValueError, KeyError):
        return reply({'ok': False, 'error': 'capture', 'message': 'watch returned no observation'})


def artifacts_as_caller(argv):
    import frostline_artifacts as ART
    import frostline_run as RUN
    import frostline_serve_policy as auth
    from frostline_run_verbs import artifact_root

    try:
        raw = os.environ.get(auth.MCP_AUTH_ENV)
        policy = auth.mcp_run_auth(raw, os.getuid()) if raw is not None else None
        reply = ART.cli(artifact_root(policy, RUN.state_dir()), argv, parser=_json_usage_parser('artifacts'))
    except (OSError, ValueError):
        reply = {'ok': False, 'error': 'permission', 'message': 'could not resolve the caller artifact area'}
    print(json.dumps(reply))
    return 0 if reply.get('ok') else 2


def run_as_caller(argv, json_out, interactive):
    """Run a code-mode script as the calling member."""
    import frostline_run as RUN
    import frostline_svc as S
    import frostline_users as USERS
    if argv[1:] == ['--types']:
        sys.stdout.write(RUN.typescript_declaration())
        return 0
    rest = argv[1:]
    code_inline, stdin_script, timeout, out_tokens, wait = None, False, RUN.DEFAULT_TIMEOUT_S, RUN.DEFAULT_OUT_TOKENS, 0
    lang, source_path, capture_images, source_name = None, None, False, None

    def fail(error, message, next_step='frostline help run'):
        result = RUN.cap_result(dict(ok=False, cmd='run', error=error, message=message, next=next_step, exit=2),
                                RUN.output_budget(out_tokens) or RUN.DEFAULT_OUT_TOKENS)
        print(RUN.format_run_human(result), file=sys.stderr)
        if result.get('next'):
            print('  Next:  ' + result['next'], file=sys.stderr)
        if json_out:
            print(json.dumps(result, ensure_ascii=False, separators=(',', ':')))
        return result['exit']

    k = 0
    while k < len(rest):
        tok = rest[k]
        if tok == '-c' and k + 1 < len(rest) and code_inline is None and not stdin_script:
            code_inline = rest[k + 1]
            k += 2
        elif tok == '-' and code_inline is None and not stdin_script:
            stdin_script = True
            k += 1
        elif tok == '--timeout' and k + 1 < len(rest):
            timeout = rest[k + 1]
            k += 2
        elif tok.startswith('--timeout='):
            timeout = tok.split('=', 1)[1]
            k += 1
        elif tok == '--out-tokens' and k + 1 < len(rest):
            out_tokens = rest[k + 1]
            k += 2
        elif tok.startswith('--out-tokens='):
            out_tokens = tok.split('=', 1)[1]
            k += 1
        elif tok == '--wait' and k + 1 < len(rest):
            wait = rest[k + 1]
            k += 2
        elif tok.startswith('--wait='):
            wait = tok.split('=', 1)[1]
            k += 1
        elif tok == '--mcp-images' and json_out:
            capture_images = True
            k += 1
        elif tok == '--lang' and k + 1 < len(rest):
            lang = rest[k + 1]
            k += 2
        elif tok.startswith('--lang='):
            lang = tok.split('=', 1)[1]
            k += 1
        elif tok.startswith('--source='):
            source_name = tok.split('=', 1)[1]
            k += 1
        elif not tok.startswith('-') and source_path is None:
            source_path = tok
            k += 1
        else:
            return fail('usage', 'run takes a check file (.ts, .js or a .yaml flow), stdin (-), or an inline script (-c SCRIPT)')
    if lang is not None and lang not in ('js', 'ts', 'flow'):
        return fail('usage', '--lang is js, ts or flow')
    if source_name is not None and (not source_name or len(source_name) > 120 or '/' in source_name or '\0' in source_name):
        return fail('usage', '--source is the check file\'s name')
    try:
        S.refuse_service_account()
    except S.SvcError as error:
        return fail(error.kind, error.message, error.extra.get('next', 'frostline help run'))
    if source_path is not None:
        import frostline_mcp as MCP
        if code_inline is not None or stdin_script or lang is not None or source_name is not None:
            return fail('usage', 'a check file sets its own kind and name: give only the file')
        try:   # this process runs where the caller is: the same reader as MCP execute({file})
            resolved = MCP.agent_file(source_path)
        except MCP.AgentFileError as error:
            return check_file_fail(error.record, json_out)
        script, lang, source_name = resolved['script'], resolved['lang'], resolved['source']
    elif code_inline is not None:
        script = code_inline
    elif stdin_script:
        script = sys.stdin.read(RUN.MAX_SCRIPT_BYTES + 1)
    else:
        return fail('usage', 'provide - for stdin, -c SCRIPT, or a .js or .ts file')

    try:
        run_seconds = float(timeout)
    except (ValueError, TypeError):
        run_seconds = 0.0
    deadline = [time.monotonic() + run_seconds]   # restarted when the run gets its device (after a --wait queue)

    def run_started():
        deadline[0] = time.monotonic() + run_seconds

    def _exec_cli(cli_args, run_id, cleanup=False, *, max_seconds: float | None = None, input_data=None):
        """one inner call as the member, within a wall budget (the run's deadline, at most RUN.MAX_CALL_S) and a byte budget on
        its reply, both enforced while it runs; the teardown of a run has its own budget past the run's deadline"""
        env = dict(env_for(True), FROSTLINE_RUN_ID=run_id)
        remaining = RUN.CLEANUP_BUDGET_S if cleanup else min(RUN.MAX_CALL_S, deadline[0] - time.monotonic())
        call_limited = max_seconds is not None and max_seconds < remaining
        if call_limited:
            remaining = max_seconds
        if remaining <= 0:
            return {'ok': False, 'error': 'timeout', 'message': 'run deadline reached before the inner call'}
        try:
            # a timeout gives sudo a chance to forward SIGTERM to the service-side command before the kill
            source = {'input_data': input_data} if input_data is not None else {}
            stdout, code, status = RUN.run_capped([sys.executable, '-B', os.path.abspath(ENTRY)] + list(cli_args), env=env,
                                                  timeout=remaining, **source)
        except OSError as error:
            return {'ok': False, 'error': 'cli', 'message': 'inner call could not start: %s' % (error.strerror or error)}
        if status == 'timeout':
            return {'ok': False, 'error': 'timeout', 'message': ('inner call reached its wait limit' if call_limited else 'inner call reached the run deadline')}
        if status == 'too-large':
            return {'ok': False, 'error': 'budget', 'message': 'inner call reply exceeds %d bytes' % RUN.MAX_CALL_REPLY_BYTES}
        try:
            return json.loads(stdout.decode(errors='replace').strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {'ok': False, 'error': 'cli', 'message': 'inner call returned no JSON (exit %d)' % code}

    multi = bool(USERS.multi_user())
    device = DEVICE_ARG
    import pwd
    account = pwd.getpwuid(os.getuid()).pw_name
    seen = {}

    def inventory():
        if 'rows' not in seen:
            try:
                query = subprocess.run(sudo_argv(['devices', '--all', '--json'], False),
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       stdin=subprocess.DEVNULL, env=env_for(True), timeout=10)
                seen['rows'] = json.loads(query.stdout.splitlines()[-1]) if not query.returncode else {}
            except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
                seen['rows'] = {}
        return seen['rows']

    # One policy decision for the whole admission (goru review finding 4): it is read once here and handed to run_script, and
    # on a team box the device is verified as the caller's own whatever that decision says.
    token_policy = None
    import frostline_serve_policy as SERVE
    raw_authority = os.environ.pop(SERVE.MCP_AUTH_ENV, None)
    if raw_authority is not None:
        try:
            token_policy = SERVE.mcp_run_auth(raw_authority, os.getuid())
            device = SERVE.device_for(token_policy, device)
        except (ValueError, SERVE.Refused) as error:
            return fail('permission', getattr(error, 'message', str(error)))
    policy = RUN.policy_status(multi)
    if multi:
        try:
            device = run_device(device, inventory)
        except ValueError as error:
            return fail('permission', str(error), 'frostline devices')
    def devices_up():   # read only when the member's first run slot is taken: a lone run costs no extra call
        if not multi:   # a single-owner install reads its own device table
            try:
                query = subprocess.run([sys.executable, '-B', os.path.abspath(ENTRY), 'devices', '--json'],
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                       env=env_for(True), timeout=10)
                seen['rows'] = json.loads(query.stdout.decode(errors='replace').strip().splitlines()[-1]) if not query.returncode else {}
            except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
                seen['rows'] = {}
        return member_devices_up(inventory() if multi else seen.get('rows') or {}, account)

    if lang == 'flow':
        return flow_text_as_caller(script, source_name, device, token_policy, run_seconds, out_tokens, json_out, fail)
    out = RUN.run_script(script, _exec_cli, multi_user=multi, device=device, timeout=timeout, out_tokens=out_tokens,
                         wait=wait, policy=policy, devices_up=devices_up, on_start=run_started, lang=lang, capture_images=capture_images,
                         cleanup_cli=lambda cli_args, run_id: _exec_cli(cli_args, run_id, cleanup=True), token_policy=token_policy)
    out = dict(out, kind='script', **({'source': source_name} if source_name else {}))
    if json_out:
        print(json.dumps(out, ensure_ascii=False, separators=(',', ':')))
    else:
        print(RUN.format_run_human(out))
    return 0 if out.get('ok') else (5 if out.get('error') == 'timeout' else 1)


def check_file_fail(record: dict, json_out: bool) -> int:
    """a check file that could not be read where the caller is: the typed record (error, path, where, next), exit 2"""
    import frostline_run as RUN
    record = dict(record, cmd='run')
    print(RUN.format_run_human(dict(record, ok=False)), file=sys.stderr)
    if record.get('next'):
        print('  Next:  ' + record['next'], file=sys.stderr)
    if json_out:
        print(json.dumps(record, ensure_ascii=False, separators=(',', ':')))
    return 2


def flow_text_as_caller(text: str, source_name: str | None, device: str | None, token_policy: dict | None, run_seconds: float,
                        out_tokens: int | None, json_out: bool, fail: Callable[[str, str], int]) -> int:
    """`run` of a Maestro flow check (a .yaml file, or `--lang flow` text from MCP execute or the laptop client): the text is
    written as you into a fresh folder of yours and run by `frostline flow` as one call, with the run's deadline. The result
    keeps the run envelope (cmd run, kind flow, source) and names your file, never the copy."""
    import tempfile
    import frostline_run as RUN
    import frostline_serve_policy as SERVE
    name = source_name if source_name and source_name.endswith(('.yaml', '.yml')) else 'check.yaml'
    if len(text.encode('utf-8')) > RUN.MAX_SCRIPT_BYTES:
        return fail('file-too-large', 'the flow is larger than %d KiB' % (RUN.MAX_SCRIPT_BYTES >> 10))
    if token_policy is not None:
        try:
            SERVE.authorize_code_call(token_policy, device, ['flow', name])
        except SERVE.Refused as error:
            return fail('scope', error.message)
    if not 0 < run_seconds <= RUN.MAX_TIMEOUT_S:
        return fail('usage', 'timeout must be between 0.5 and %g s' % RUN.MAX_TIMEOUT_S)
    folder = Path(tempfile.mkdtemp(prefix='frostline-check-'))
    path = folder / name
    t0 = time.monotonic()
    try:
        path.write_text(text)
        os.chmod(path, 0o644)   # a flow holds no secrets; the service account reads the staged copy
        argv = [sys.executable, '-B', os.path.abspath(ENTRY), *(['--device', device] if device else []), 'flow', str(path), '--json']
        try:
            stdout, code, status = RUN.run_capped(argv, env=env_for(True), timeout=run_seconds)
        except OSError as error:
            return fail('cli', 'the flow could not start: %s' % (error.strerror or error))
        if status == 'timeout':
            return fail('timeout', 'the flow ran past the run deadline (%g s); pass --timeout for a longer check' % run_seconds)
        try:
            flow = json.loads(stdout.decode(errors='replace').strip().splitlines()[-1])
        except (ValueError, IndexError):
            flow = None
        if not isinstance(flow, dict):
            return fail('cli', 'frostline flow returned no JSON (exit %d)' % code)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    shown = source_name or 'the flow'
    # the flow names its file by the path it ran from: this folder, or the stage the member front copied it to
    copy = re.compile(r'[^"\s]*' + re.escape(folder.name) + r'/' + re.escape(name))
    flow = json.loads(copy.sub(lambda _m: shown, json.dumps(flow)))
    flow.pop('cmd', None)
    out = RUN.cap_result(dict(flow, ok=bool(flow.get('ok')) and code == 0, cmd='run', kind='flow',
                              **({'source': source_name} if source_name else {}),
                              wall_ms=round((time.monotonic() - t0) * 1000.0, 1)),
                         RUN.output_budget(out_tokens) or RUN.output_budget(RUN.DEFAULT_OUT_TOKENS))
    if json_out:
        print(json.dumps(out, ensure_ascii=False, separators=(',', ':')))
    else:
        print(RUN.format_run_human(out))
    return 0 if out['ok'] else (code or 1)


def surprise_as_caller(passthrough, cmd, json_out, interactive):
    import frostline_human as H
    import frostline_surprise as S
    import frostline_ui as U
    from frostline_lookdiff import DiffError, parse_masks

    argv, keep, key = [], [], None
    words = iter(passthrough)
    for item in words:
        if item == '--':
            argv.extend([item, *words])
            break
        flag, eq, value = item.partition('=')
        if flag not in ('--surprise-key', '--keep-target'):
            argv.append(item)
            continue
        value = value if eq else next(words, '')
        if flag == '--surprise-key':
            key = value
        else:
            keep.append(value)
    if not key or not S.KEY.fullmatch(key) or len(keep) > S.MAX_PINS or any(not label or len(label) > 120 for label in keep):
        return _out_fail(cmd, json_out, 'expected a baseline key and up to %d nonempty target labels' % S.MAX_PINS,
                         'frostline help ' + cmd, code=2, error='usage')
    summary = project_note() or {}
    project = summary.get('project') if not summary.get('settings_problems') else None
    settings = summary.get('settings') or {}
    visual = settings.get('visual_parity') == 'true'
    try:
        masks = [rect for _, rect in parse_masks([settings['surprise_mask']])] if settings.get('surprise_mask') else []
    except DiffError:
        project = None
        masks = []
    if project:
        sep = argv.index('--') if '--' in argv else len(argv)
        argv.insert(sep, '--surprise-config=' + json.dumps({'visual': visual, 'masks': masks, 'keep': keep}))
    done = subprocess.run(sudo_argv(argv, interactive), stdout=subprocess.PIPE, env=env_for(True))
    lines = done.stdout.decode(errors='replace').splitlines()
    try:
        result = json.loads(lines[-1])
        if not isinstance(result, dict):
            raise ValueError
    except (ValueError, IndexError):
        sys.stdout.buffer.write(done.stdout)
        return done.returncode
    if result.get('error') == 'expectation':
        result = fetch_evidence(result, interactive)
    result = S.apply(project if done.returncode == 0 else None, key, visual, result)
    if json_out:
        lines[-1] = json.dumps(result, ensure_ascii=False, separators=(',', ':'))
        print('\n'.join(lines))
    elif result.get('surprise'):
        from frostline_look import format_row
        print('as expected · settled in %d ms' % result['settle_ms'])
        print('\n'.join(format_row(row) for row in result['rows']))
    else:
        ui = U.UI(json_out=False)
        if result.get('ok') is False and result.get('error'):
            print('\n'.join(H.failure(ui, cmd, result['error'], result.get('message'), result)), file=sys.stderr)
        else:
            print('\n'.join(H.render(ui, cmd, result)))
    return done.returncode


RESTRICTED_FORWARD_COMMANDS = frozenset(('forward', action) for action in ('add', 'allow', 'disallow', 'rm', 'agent'))


def restricted_origin() -> bool:
    import frostline_users as USERS

    return any(key in os.environ for key in (
        'SSH_ORIGINAL_COMMAND', 'FROSTLINE_SERVE_CHILD', 'FROSTLINE_RUN_ID',
        'FROSTLINE_MCP_RUN_AUTH', 'FROSTLINE_JOURNAL_VIA', USERS.GATE_ENV,
    ))


def dispatch_extension(raw, env_dev, session):
    import frostline_cliux as CU
    import frostline_ext as EXT
    import frostline_users as USERS

    command = EXT.command(raw)
    if command is None:
        return
    verb, tail, device, json_out = command
    if verb in EXT.PARSER_VERBS or verb in CU.EXTRA_VERBS or verb in CU.ALIASES or verb == 'serve':
        return
    uid = os.getuid()
    if not uid or uid != os.geteuid() or not not_service_user():
        return
    if restricted_origin():
        return
    restricted = team_member()
    kit = Path(__file__).resolve().parents[2]
    resolved = EXT.resolve_open(verb, kit, os.environ.get('PATH', ''), restricted=restricted)
    if resolved is None:
        return
    path, fd = resolved
    try:
        device = device if device is not None else env_dev
        if problem := USERS.device_name_error(device):
            sys.exit(_out_fail(verb, json_out, problem, 'frostline help', error='usage'))
        try:
            EXT.exec_extension(path, tail, device=device, session=session, json_out=json_out,
                               fd=fd, wrapper=os.environ.get('FROSTLINE_WRAPPER'), restricted=restricted)
        except OSError as e:
            sys.exit(_out_fail(verb, json_out, 'cannot run the extension (%s)' % e.strerror,
                               'check that frostline-%s is executable' % verb, code=126))
    finally:
        os.close(fd)


def main():
    global DEVICE_ARG
    import frostline_cliux as CU
    import frostline_human as H
    raw = sys.argv[1:]
    sys.argv[1:], explicit_dev = take_device(raw)
    env_dev = os.environ.get('FROSTLINE_DEVICE') or None
    import frostline_session as SES
    session = os.environ.get(SES.ENV)
    if session and not SES.valid_id(session):
        sys.stderr.write('frostline: FROSTLINE_SESSION is a session id: letters, digits and hyphens, at most 14 characters (frostline session start makes one)\n')
        sys.exit(2)
    dispatch_extension(raw, env_dev, session)
    saved_dev = read_default_device()
    argv, flags = H.strip_global_flags(sys.argv[1:])
    json_out = H.wants_json(flags['json'])
    import frostline_users as USERS
    cmd = argv[0] if argv else ''
    if cmd == 'up' and CU.argv_exposes_app_url(argv[1:]):
        sys.exit(_out_fail(cmd, json_out, CU.APP_ARG_URL_ERROR, 'frostline help up', code=2, error='usage'))
    if cmd.split('=', 1)[0] == '--dev-overlay':
        sys.exit(_out_fail('up', json_out, '--dev-overlay requires the developer UID without sudo', None))
    if cmd == 'use' and not CU.help_requested(argv[1:]):   # Part C (agent-loop lane): set/show/clear the session's default device
        sys.exit(use_as_caller(argv, json_out))
    if cmd == 'session' and not CU.help_requested(argv[1:]):   # r13: agent sessions (frostline_session.py)
        sys.exit(session_as_caller(argv, json_out))
    DEVICE_ARG = explicit_dev or env_dev or (saved_dev if cmd != 'mcp' else None)
    if DEVICE_ARG:
        os.environ['FROSTLINE_DEVICE'] = DEVICE_ARG
    if problem := USERS.device_name_error(DEVICE_ARG, allow_auto=cmd != 'add'):
        sys.exit(_out_fail(cmd, json_out, problem, 'frostline help ' + cmd, error='usage'))
    interactive = sys.stdin.isatty()
    passthrough = list(sys.argv[1:])
    import frostline_guard as G
    G.detach_stdin(argv)   # tooling lane: sudo (use_pty) and the CLI's children no longer eat the caller's stdin
    if argv and argv[0] in CU.ALIASES:   # tooling lane (audit row 14): `frostline list` = `frostline apps`
        k = passthrough.index(argv[0])
        passthrough[k] = argv[0] = CU.ALIASES[argv[0]]
    if argv[:1] == ['report'] and any(len(x) >= 4 and '--usage'.startswith(x) for x in argv[1:]) and not CU.help_requested(argv[1:]):   # --usage, or an abbreviation the parser would take   # the call journal, summed: read as the caller (a 0600 file)
        import frostline_errors as ERR
        opts = {}
        for k, flag in enumerate(argv):
            if flag in ('--journal', '--tag', '--run') and k + 1 < len(argv):
                opts[flag] = argv[k + 1]
        path = opts.get('--journal') or ERR.journal_path()
        path = os.path.expanduser(path) if path else path
        if not path:
            sys.exit(_out_fail('report', json_out, 'no journal: set FROSTLINE_JOURNAL (an absolute path) in the environment of the calls, or pass --journal PATH',
                               'frostline report --usage --journal ~/frostline-journal.jsonl', error='usage'))
        res = ERR.usage_report(path, opts.get('--tag') or opts.get('--run'))   # with --usage, --run names an eval run tag (FROSTLINE_EVAL_RUN)
        print(json.dumps(dict(res, cmd='report')))
        sys.exit(0 if res.get('ok') else 7)
    if cmd == 'watch':
        sys.exit(watch_as_caller(argv[1:], interactive))
    if cmd == 'artifacts':
        sys.exit(artifacts_as_caller(argv[1:]))
    if argv[:2] == ['mcp', 'call'] and not CU.help_requested(argv[2:]):
        from frostline_mcp_member import one_shot

        server = [sys.executable, '-B', ENTRY, 'mcp']
        sys.exit(one_shot(server, env_for(True), argv[2:], sys.stdout.buffer))
    if cmd == 'flow':
        import frostline_flow_shards as shards

        if shards.requested(argv[1:]):
            if DEVICE_ARG:
                sys.exit(_out_fail(cmd, json_out, '--device cannot be combined with flow sharding',
                                   'frostline flow --devices N DIR --app NAME', error='usage'))
            sys.exit(shards.main(argv[1:], json_out, '/usr/local/bin/frostline', SUDO, _copy_flow_tree,
                                 Path(os.environ.get('FROSTLINE_STATE') or '/var/lib/frostline')))
    if argv and argv[0] not in ('exec', 'mcp', 'view') and CU.help_requested(argv[1:]):
        # --help wins over positionals: `frostline add --help` was staged as a path ("no file or folder at --help")
        handover(passthrough, interactive, env_for(json_out))
    if any(arg.partition('=')[0] == '--surprise-key' for arg in argv[1:]):
        from frostline_surprise import configured
        if configured(argv):
            sys.exit(surprise_as_caller(passthrough, cmd, json_out, interactive))
    if tuple(argv[:2]) in RESTRICTED_FORWARD_COMMANDS and restricted_origin():
        sys.exit(_out_fail(cmd, json_out, 'forward changes require a direct shell as your Unix account',
                           'frostline forward ls', error='permission'))
    if argv[:2] == ['forward', 'agent']:
        helper = str(Path(__file__).resolve().with_name('frostline_mount.py'))
        device = ['--device', DEVICE_ARG] if DEVICE_ARG else []
        os.execv(SUDO, [SUDO, '-n', '/usr/bin/python3', '-I', '-B', helper, 'forward-run', *device, *argv[2:]])
    if argv and argv[0] == 'look':
        if '--broker-frame' in argv[1:]:
            handover(passthrough, interactive, env_for(json_out))
        import base64

        import frostline_lookdiff as LD
        import frostline_record as REC

        passthrough, argv, opts = take_look_options(passthrough, argv)
        image = '--image' in argv
        zoom = any(word.partition('=')[0] == '--zoom' for word in argv[1:])
        if sum(bool(v) for v in (image, zoom, opts.get('diff'))) > 1:
            sys.exit(_out_fail('look', json_out, 'choose one of --image, --zoom and --diff', 'frostline help look'))
        p = subprocess.run(sudo_argv([*passthrough, '--perception-wire', '--remember-frame', '--json'], interactive),
                           stdout=subprocess.PIPE, env=env_for(True))
        try:
            out = json.loads(p.stdout.decode(errors='replace').strip().splitlines()[-1])
        except (ValueError, IndexError):
            sys.stdout.write(p.stdout.decode(errors='replace'))
            sys.exit(p.returncode or 1)
        if out.get('ok'):
            device = DEVICE_ARG or 'default'
            history = LD.state_dir(device) / 'presented.rgba'
            previous = LD.presented_history(history)
            current = LD.take_presented(out)
            inline = out.pop('png_b64', None)
            try:
                picture = LD.perceive(out, current, previous, picture=image, diff=opts.get('diff') == 'last',
                                      auto=not (zoom or opts.get('diff')), masks=LD.parse_masks(opts.get('mask')))
            except LD.DiffError as error:
                sys.exit(_out_fail('look', json_out, error.message, 'frostline help look'))
            if current:
                LD.presented_history(history, current)
                if opts.get('save_baseline') or str(opts.get('diff', '')).startswith('baseline:'):
                    out['png_b64'] = base64.b64encode(REC.png(current[4], current[1], current[2], 1)).decode()
                    legacy = dict(opts, diff=None) if opts.get('diff') == 'last' else opts
                    out = look_diff_as_caller(out, legacy, None)
                    out.pop('png_b64', None)
            if inline or picture:
                out['image_b64'] = inline or base64.b64encode(picture).decode()
        if json_out:
            print(json.dumps(out))
        elif out.get('ok'):
            import frostline_ui as U
            print('\n'.join(H.r_look(U.UI(json_out=False), out, None) + LD.lines(out)))
        else:
            sys.stderr.write('x %s\n  Next:  %s\n' % (out.get('message') or out.get('error'), out.get('next') or 'frostline status'))
        sys.exit(p.returncode or (0 if out.get('ok') else 2))
    if argv and argv[0] == 'wait' and '--for' in argv:
        # tooling lane (audit row 3): `wait --for file PATH` looks at the path as you (the service user cannot see your home)
        import frostline_wait as FW
        k = argv.index('--for')
        words = [x for x in argv[k + 1:k + 3] if not x.startswith('-')]
        try:
            cond, arg = FW.parse(words)
        except FW.Usage:
            cond, arg = None, None   # the CLI answers the usage error
        if cond == 'file':
            tmo = FW.DEFAULT_TIMEOUT_S
            for i, x in enumerate(argv):
                if x == '--timeout' and i + 1 < len(argv) or x.startswith('--timeout='):
                    try:
                        tmo = float(argv[i + 1] if x == '--timeout' else x.split('=', 1)[1])
                    except ValueError:
                        pass
            out = dict(FW.wait('file', arg, lambda c, a: FW.check_file(a), tmo), cmd='wait')
            if json_out:
                print(json.dumps(out))
            elif out['ok']:
                print('+ %s is there (%d bytes) after %.1f s' % (arg, out['seen'].get('bytes', 0), out['waited_s']))
            else:
                sys.stderr.write('x %s\n  Next:  %s\n' % (out['message'], out.get('next', '')))
            sys.exit(0 if out['ok'] else 5 if out.get('error') == 'timeout' else 1)
    if argv and argv[0] == 'compare' and not CU.help_requested(argv[1:]):   # r28: the same recipe on two builds
        sys.exit(compare_as_caller(argv, json_out, interactive))
    if argv and argv[0] in ('dev', 'project') and not CU.help_requested(argv[1:]):   # agent-loop lane
        sys.exit(dev_as_caller(argv, json_out, interactive))
    if argv and argv[0] == 'run' and argv[1:2] not in (['show'], ['list']) and not CU.help_requested(argv[1:]):
        sys.exit(run_as_caller(argv, json_out, interactive))
    if argv and argv[0] in ('svc', 'job') and not CU.help_requested(argv[1:]):   # agent-loop lane: your own background processes
        sys.exit(svc_as_caller(argv, json_out, interactive))
    if argv and argv[0] == 'ps' and not CU.help_requested(argv[1:]):   # agent-loop lane: your services and jobs are on the list
        try:
            import frostline_svc as _S
            has_jobs = bool(_S.names())
        except Exception:   # noqa: BLE001
            has_jobs = False
        if has_jobs:
            sys.exit(run_ps_with_jobs(passthrough, json_out, interactive))
    if argv and argv[0] == 'down' and not CU.help_requested(argv[1:]):
        try:
            import frostline_svc as _S
            has_jobs = bool(_S.names())
        except Exception:   # noqa: BLE001
            has_jobs = False
        import frostline_devsource as DS
        if has_jobs or DS.source_root().is_dir() or '--purge' in argv:
            sys.exit(run_down_with_jobs(passthrough, argv, json_out, interactive,
                                        explicit_device=explicit_dev or env_dev))
    if argv and argv[0] == 'wait' and '--for' in argv and not CU.help_requested(argv[1:]):
        try:
            got = wait_job_as_caller(argv, json_out)
        except Exception:   # noqa: BLE001 - a job table that cannot be read leaves the wait to the service
            got = None
        if got is not None:
            sys.exit(got)
    if argv and argv[0] == 'recipe' and not CU.help_requested(argv[1:]):   # agent-loop lane
        sys.exit(recipe_as_caller(argv, json_out, interactive))
    if argv and argv[0] == 'flow' and '-h' not in argv and '--help' not in argv:
        # lab 4 L4-0151: a scoreboard flow (.json) runs as you: its fixtures (local servers) and the runner are yours, its
        # files are read with your permissions, and each step is one `frostline ...` call handed over like any other
        dev = DEVICE_ARG
        sb = H.scoreboard_flow(argv, os.environ.get('FROSTLINE_CLI') or shutil.which('frostline') or BIN, dev)
        if sb and sb.get('error'):
            print(json.dumps({'ok': False, 'cmd': 'flow', 'error': sb['error'], 'message': sb['message']})) if json_out else \
                sys.stderr.write('x %s\n' % sb['message'])
            sys.exit(12)
        if sb:
            os.execv(sb['argv'][0], sb['argv'])
        sys.exit(yaml_flow_as_caller(passthrough, argv, json_out, interactive))
    if argv and argv[0] == 'bench' and not CU.help_requested(argv[1:]):
        # tooling lane: the bench runs as you and times the `frostline` command you use, sudo hand-over included
        import frostline_bench
        sys.exit(frostline_bench.main(argv[1:], [os.environ.get('FROSTLINE_CLI') or shutil.which('frostline') or BIN], json_out=json_out))
    if argv and argv[0] == 'skill':   # the agent cheat sheet: read from the kit and installed as you, not the service user
        import frostline_skill
        sys.exit(frostline_skill.run(argv[1:], json_out=json_out))
    if ((argv[:1] == ['up'] or (argv[:2] == ['net', 'probe'] and '--app-origin' in argv)) and
            not CU.help_requested(argv[1:]) and not any(x.partition('=')[0] == '--project-origin' for x in argv)):
        import frostline_dev as DV
        import frostline_project as P
        if root := P.find_root():
            settings, _ = P.read_project_file(root)
            app_args = []
            if argv[0] == 'up':
                for index, word in enumerate(argv[:-1] if argv[-1] == '--app-arg' else argv):
                    if word == '--':
                        break
                    if word.startswith('--app-arg='):
                        app_args.append(word.split('=', 1)[1])
                    elif word == '--app-arg':
                        app_args.append(argv[index + 1])
            origin = DV.probe_origin(settings, P.read_services(root)[0],
                                     backend=DV.launch_backend(settings.get('backend_arg'), app_args),
                                     metro=(P.read_reload(root)[0] or {}).get('service'))
            if origin is not None:
                at = passthrough.index('--') if '--' in passthrough else len(passthrough)
                passthrough[at:at] = ['--project-origin=' + origin]
    if argv and argv[0] == 'status' and not CU.help_requested(argv[1:]):   # agent-loop lane: recipes + default device + the dev source checkout
        from frostline_devsource import visible
        checkout = visible(dev_source_device()) if not os.environ.get('FROSTLINE_DEV_KEEPER') else None
        sys.exit(run_with_project(passthrough, project_note(), json_out, interactive, journal=True, default_device=saved_dev, show_default=True,
                                  checkout=checkout))
    if argv and argv[0] == 'gc' and '--yes' in argv[1:] and '--dry-run' not in argv[1:]:
        removed = gc_caller_app_stages()
        if removed:
            sys.stderr.write('frostline gc: removed %d abandoned app stage(s) from your account\n' % removed)
    if argv and argv[0] == 'exec':   # lab 3 v50: staged for the service user, outputs back as the caller's files
        sys.exit(exec_staged(passthrough, json_out, interactive))
    if argv[:1] == ['up'] and not CU.help_requested(argv[1:]) and not os.environ.get('FROSTLINE_RUN_ID'):
        import frostline_project as P
        project = P.find_root()
        if project:
            settings, _ = P.read_project_file(project)
            at = passthrough.index('--') if '--' in passthrough else len(passthrough)
            passthrough[at:at] = ['--fixture-route=' + route for route in settings.get('fixture_routes', [])]
    if argv and argv[0] in ('up', 'relaunch', 'test') and (
            argv[0] == 'test' or not os.environ.get('FROSTLINE_RUN_ID') or any(word.startswith('--app=') for word in argv[1:])):
        passthrough = staged_paths(passthrough, json_out, interactive)   # lab 3 v50: caller paths read as the caller
    try:
        passthrough = stage_member_input_args(passthrough, argv)
    except OSError as e:
        sys.exit(_out_fail(argv[0], json_out, str(e), 'frostline help %s' % argv[0], code=125, error='stage'))
    if argv[:1] == ['test'] and not_service_user() and not CU.help_requested(argv[1:]) and '--list' not in argv[1:]:
        sys.exit(test_as_caller(passthrough, json_out, interactive, flags['quiet']))
    if argv and argv[0] == 'push-file' and len(argv) > 2 and argv[2] != '-':   # canon4.26: SRC is read as you, streamed as a tar
        sys.exit(stream_sources(['push-file', argv[1], '-'] + argv[3:], [argv[2]], flags, interactive))
    if argv and argv[:2] == ['photos', 'add'] and len(argv) > 2 and '-' not in argv[2:]:   # canon4.26: images read as you
        imgs = [x for x in argv[2:] if not x.startswith('-')]
        sys.exit(stream_sources(['photos', 'add', '-'] + [x for x in argv[2:] if x.startswith('-')], imgs, flags, interactive))
    if argv and argv[0] == 'multitouch' and len(argv) > 1 and argv[1] != '-' and must_stage(Path(argv[1]).expanduser()):
        # L4-0233: the CLI reads it from your stage. lab 4 t93: also on a single-user box when the service user cannot read it
        # (a path in a mode-750 home): it was handed over as is and failed "PermissionError(13)", so every multitouch step of the
        # scoreboard and diffsmoke run by an admin account played nothing (MEASURED lab 4, t92 and t93 swipe replays).
        try:
            staged, d = stage_copy(Path(argv[1]).expanduser())
        except OSError as e:
            kind, code = stage_failure(e)
            sys.exit(_out_fail('multitouch', json_out, 'could not stage %s as you: %s' % (argv[1], e.strerror or e), 'frostline multitouch FILE',
                               code=code, error=kind))
        k = passthrough.index(argv[1], passthrough.index('multitouch') + 1)
        passthrough[k] = str(staged)
        import atexit
        atexit.register(shutil.rmtree, d, True)
        STAGED.append(True)
    if argv and argv[0] == 'mcp' and '--connect' not in argv and not_service_user() and not CU.help_requested(argv[1:]):
        sys.exit(mcp_staged(argv, interactive, json_out))
    if argv and argv[0] in OUTPUT_OPTS and (argv[0] != 'doctor' or '--bundle' in argv):   # lab 4 L4-0189: report/record outputs are written as yours
        rc = outputs_as_caller(passthrough, argv[0], json_out, interactive)
        if rc is not None:
            sys.exit(rc)
    if argv and argv[0] == 'up' and any(x == '--secrets' or x.startswith('--secrets=') for x in argv):
        sys.exit(secrets_over_stdin(passthrough, interactive, json_out))
    if wants_expectation(argv) and not_service_user():   # lab 5 r9: the evidence of an unmet expectation, readable by you
        sys.exit(expect_as_caller(passthrough, argv[0], json_out, interactive, flags['quiet']))
    if argv and argv[0] in ('status', 'apps'):
        handover(passthrough, interactive, env_for(json_out), journal=True)
    elif not argv or argv[0] not in ('add', 'screenshot', 'up'):
        handover(passthrough, interactive, env_for(json_out))
    cmd = argv[0]
    if cmd == 'add' and len(argv) > 1 and argv[1] != '-':
        import argparse

        src = Path(argv[1]).expanduser()
        rest = argv[2:]
        class MetroOptions(argparse.ArgumentParser):
            def error(self, message):
                # argparse exits directly for ambiguous long options, even with exit_on_error=False.
                raise argparse.ArgumentError(None, message)

        options = MetroOptions(prog='frostline add', add_help=False, allow_abbrev=True, exit_on_error=False)
        options.add_argument('--name')
        options.add_argument('--metro-url')
        options.add_argument('--metro-bundle-sha256')
        options.add_argument('--no-metro', action='store_true')
        try:
            metro, _ = options.parse_known_args(rest)
            alias = src.name.split('.app')[0] if metro.name is None and src.suffix == '.app' else metro.name
            if alias is not None and (problem := USERS.app_name_error(alias)):
                raise H.AddError(problem)
            H.add_metro_settings(metro)
        except (argparse.ArgumentError, H.AddError) as e:
            sys.exit(_out_fail(cmd, json_out, str(e), 'frostline help add', code=2, error='usage'))
        name = None
        if not any(x == '--name' or x.startswith('--name=') for x in rest):
            name = src.name.split('.app')[0] if src.suffix == '.app' else None
        import tempfile
        with tempfile.TemporaryFile() as staged:
            root = None
            try:
                root = stage_root()
                reserve_app_input(root)
                sig = write_app_source(src, staged, wire_limit=app_stage_remaining(root), sign='--force' not in rest)
            except FileNotFoundError:
                sys.exit(_out_fail(cmd, json_out, 'no file or folder at %s' % src, 'frostline add path/to/MyApp.app',
                                   code=2, error='usage'))
            except (H.AddError, OSError) as e:
                kind, code = stage_failure(e)
                sys.exit(_out_fail(cmd, json_out, str(e), 'frostline add PATH' if kind != 'busy' else 'repeat the call when the other staged one has finished',
                                   code=code, error=kind))
            finally:
                if root is not None:
                    release_app_input(root)   # the archive is written: another device's staging need not wait for the upload
            argv2 = ['add', '-', '--from-name', src.name] + rest + (['--name', name] if name else []) + \
                (['--source-sig', sig] if sig else []) + (['--json'] if flags['json'] else []) + \
                (['-q'] if flags['quiet'] else []) + (['-v'] if flags['verbose'] else [])
            staged.seek(0)
            done = subprocess.run(sudo_argv(argv2 + ['--json'], False), stdin=staged, stdout=subprocess.PIPE, env=env_for(True))
        out, rc = done.stdout.decode(errors='replace').strip().splitlines(), done.returncode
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
    if cmd == 'screenshot' and not CU.help_requested(argv[1:]):
        # DOGFOOD-3 F14: also with --json and no path. That case went to the service, which answered with a file in its own
        # state (/var/lib/frostline/runs/...): a path the caller cannot open. Now the picture is always fetched to the caller
        shot_path, shot_extra = screenshot_args(argv[1:])
        dest = Path(shot_path).expanduser() if shot_path not in (None, '-') else local_png('frostline')
        if shot_path == '-':
            os.execve(SUDO, sudo_argv(passthrough, interactive), env_for(True))
        path, err = fetch_png(interactive, dest, extra=shot_extra)
        if path:
            if json_out:
                print(json.dumps({'ok': True, 'cmd': 'screenshot', 'path': path, 'message': None}))
            else:
                print('+ Saved %s' % path if not sys.stdout.encoding.lower().startswith('utf') else '✓ Saved %s' % path)
            sys.exit(0)
        err = err or {'error': 'no-session', 'message': 'no session', 'next': 'frostline status', 'exit': 3}
        code = err.get('exit') or 3
        if json_out:   # r25 T1: the typed answer every other verb gives (class, message, next), and the service's exit status
            print(json.dumps({'ok': False, 'cmd': 'screenshot', 'path': None, 'error': err.get('error') or 'tool-failed',
                              'message': err.get('message') or '', 'next': err.get('next') or 'frostline status', 'exit': code}))
        else:
            sys.stderr.write('x No screenshot: %s\n  Next:  %s\n' % (err.get('message') or 'no session', err.get('next') or 'frostline status'))
        sys.exit(code)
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
            path, _ = fetch_png(interactive, local_png(stem), o.get('device') if DEVICE_ARG == 'auto' else None)
            o['screenshot'] = path
            o['mcp'] = H.mcp_line(None)
            print('\n'.join(H.render(ui, 'up', o)))
            if (sm := project_note()) and (line := __import__('frostline_project').line(sm)):   # agent-loop lane
                print(line)
        else:
            sys.stderr.write('\n'.join(H.failure(ui, 'up', o.get('error'), o.get('message'), o)) + '\n')
        sys.exit(p.returncode)
    if cmd == 'up' and json_out:   # agent-loop lane: name project recipes
        sys.exit(run_with_project(passthrough, project_note(), json_out, interactive))
    handover(passthrough, interactive, env_for(json_out))


def journal_cli(argv, code, t0m: float, t0u: float):
    """direction rule 8 for a CLI call outside MCP on the installed route: the service CLI runs behind sudo, which drops the journal variables, so the
    CLIENT (the member's own process) writes the line, from what it has: the verb, the times and the exit code (1 is `other`). An MCP server's own CLI
    children are not counted twice: FROSTLINE_JOURNAL_VIA is set for them, and `mcp` itself is journaled per call by the proxy."""
    try:
        import frostline_errors as ERR
        if not ERR.journal_path() or os.environ.get(ERR.JOURNAL_VIA_ENV):
            return
        import frostline_human as H
        args, _ = H.strip_global_flags(argv)
        verb = args[0] if args else ''
        if verb == 'mcp':
            return
        import frostline_cliux as CU
        verb = CU.ALIASES.get(verb, verb)
        verb = verb if re.fullmatch(r'[a-z][a-z-]{0,31}', verb) else 'unknown'
        record = {'ok': True} if code == 0 else {'ok': False, 'error': ERR.CLASS_BY_EXIT.get(code, 'other')}
        ERR.journal_write(ERR.journal_entry(verb, 'cli', t0m, t0u, (time.monotonic() - t0m) * 1000.0, record, device=DEVICE_ARG, exit_code=code))
    except Exception:   # noqa: BLE001 - a journal never fails a call
        pass


def _guarded_main() -> None:
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except PermissionError as e:   # lab 3 v51: a path you cannot read is a clean 125, never a traceback
        cmd = next((x for x in sys.argv[1:] if not x.startswith('-')), 'frostline')
        msg = 'cannot read %s as you (%s)' % (e.filename or '?', e.strerror or 'permission denied')
        sys.stderr.write('frostline %s: %s\n' % (cmd, msg))
        if '--json' in sys.argv:
            (sys.stderr if cmd == 'exec' else sys.stdout).write(json.dumps({'ok': False, 'cmd': cmd, 'error': 'permission', 'message': msg, 'exit': 125}) + '\n')
        sys.exit(125)


def entry():
    """what running the command does: frostline_client.py (the entry point) calls it; the call is journaled once the command ends"""
    _t0m, _t0u, _code = time.monotonic(), time.time(), 0
    try:
        _guarded_main()
    except SystemExit as e:
        _code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        raise
    finally:
        journal_cli(sys.argv[1:], _code, _t0m, _t0u)


if __name__ == '__main__':
    entry()
