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

Everything else is passed through unchanged (stdin, stdout, stderr, exit code), including `frostline mcp`.
sudo is always /usr/bin/sudo (a build system may put a refusing `sudo` first on PATH).
Output: JSON when your stdout is not a terminal or with --json, else plain lines (FROSTLINE_OUTPUT is passed on).
"""
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

HOME = os.environ.get('FROSTLINE_HOME') or '/opt/frostline'
SVC = os.environ.get('FROSTLINE_SERVICE_USER') or \
    (Path('/etc/frostline/user').read_text().strip() if Path('/etc/frostline/user').is_file() else 'frostline')
BIN = os.path.join(HOME, 'bin/frostline')
# lab 3 v50: never whatever `sudo` is first on PATH (swift-build's bin/ has a refusing stub; MEASURED by the build stream)
SUDO = next((s for s in ('/usr/bin/sudo', '/bin/sudo', '/usr/local/bin/sudo') if os.access(s, os.X_OK)), '/usr/bin/sudo')
sys.path.insert(0, os.path.join(HOME, 'stack/tools'))


def sudo_argv(args, interactive):
    base = [SUDO] + ([] if interactive else ['-n']) + ['-u', SVC, '-H', BIN]
    return base + device_args(args) + list(args)


def strip_device(args):
    """canon4.35.1 (build stream, team box): (args without --device NAME / --device=NAME, NAME or None). The client decides
    by the command word and reads positions (screenshot PATH, record DIR, --out), so a --device before the command handed
    `screenshot ~/x.png` to the service user raw (it tried to write the caller's home) and one after the path broke the
    screenshot branch (ok:false). main() strips it once and sets FROSTLINE_DEVICE; sudo_argv puts it back as --device."""
    out, dev, i = [], None, 0
    while i < len(args):
        a = args[i]
        if a == '--device' and i + 1 < len(args):
            dev, i = args[i + 1], i + 2
            continue
        if a.startswith('--device='):
            dev, i = a.split('=', 1)[1], i + 1
            continue
        out.append(a)
        i += 1
    return out, dev


def device_args(args):
    """canon4.35.1 (build stream, team box): FROSTLINE_DEVICE reaches the service user as --device NAME, so it works even where
    the sudoers drop-in predates FROSTLINE_DEVICE in env_keep (a box moved up with `frostline update` keeps its old drop-in).
    An explicit --device on the command line wins."""
    dev = os.environ.get('FROSTLINE_DEVICE')
    if not dev or any(a == '--device' or str(a).startswith('--device=') for a in args):
        return []
    return ['--device', dev]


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
        os.chmod(stage, 0o777)
    except OSError as e:
        return fail('cannot make a staging dir under /var/tmp: %s' % e)

    def open_up(top):
        for r, ds, fs in os.walk(top):
            os.chmod(r, 0o777)
            for f in fs:
                q = os.path.join(r, f)
                if not os.path.islink(q):
                    m = os.lstat(q).st_mode
                    os.chmod(q, 0o666 | (0o111 if m & 0o111 else 0))

    def snap(top):
        out = {}
        for r, ds, fs in os.walk(top):
            for n in ds + fs:
                q = os.path.join(r, n)
                s = os.lstat(q)
                out[os.path.relpath(q, top)] = (s.st_mode, s.st_size, s.st_mtime_ns)
        return out
    maps, plan = [], []
    rc = 125
    try:
        for k, spec in enumerate(a.map):
            host, guest = E.split_map(spec)
            hp = Path(host).expanduser().resolve()
            if not hp.is_dir():
                return fail('--map host directory %s does not exist' % hp)
            m = stage / ('m%d' % k)
            try:
                shutil.copytree(hp, m, symlinks=True)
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
                (stage / 'prog').mkdir(mode=0o777)
                os.chmod(stage / 'prog', 0o777)
                shutil.copy2(pp, stage / 'prog' / pp.name)
                os.chmod(stage / 'prog' / pp.name, 0o755)
                prog = str(stage / 'prog' / pp.name)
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


def stage_root():
    root = Path('/var/tmp/frostline-stage-%d' % os.getuid())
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


def stage_copy(src, keep=False):
    """copy SRC (a dir or a file) as you into a fresh dir under /var/tmp/frostline-stage-UID/, readable by everyone;
    returns (the staged path, the stage dir to remove afterwards or None to keep)"""
    import shutil
    import tempfile
    src = Path(src).resolve()
    d = Path(tempfile.mkdtemp(prefix='keep-' if keep else 'x', dir=str(stage_root())))
    os.chmod(d, 0o755)
    dst = d / src.name
    if src.is_dir():
        shutil.copytree(src, dst, symlinks=True)
        for r, ds, fs in os.walk(dst):
            os.chmod(r, 0o755)
            for f in fs:
                q = os.path.join(r, f)
                if not os.path.islink(q):
                    os.chmod(q, 0o755 if os.lstat(q).st_mode & 0o111 else 0o644)
    else:
        shutil.copy2(src, dst)
        os.chmod(dst, 0o755 if os.stat(dst).st_mode & 0o111 else 0o644)
    return dst, (None if keep else d)


STAGED = []   # lab 3 v50: set when an argument was staged: the hand-over then runs (not execs) so cleanup runs at exit


def handover(argv, interactive, env):
    if STAGED:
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
    k = 0
    target_done = False
    try:
        while k < len(rest):
            tok = rest[k]
            opt, eq, val = tok.partition('=')
            if opt in value_opts and (eq or k + 1 < len(rest)):
                if not eq:
                    k += 1
                    val = rest[k]
                if cmd == 'test' and opt == '--junit':
                    jd = Path(__import__('tempfile').mkdtemp(prefix='x', dir=str(stage_root())))
                    os.chmod(jd, 0o777)
                    stages.append(jd)
                    copy_back.append((jd / 'junit.xml', Path(val).expanduser()))
                    out += [opt, str(jd / 'junit.xml')]
                    changed = True
                elif caller_can_see(val) and not others_can_read(os.path.expanduser(val)):
                    staged, d = stage_copy(os.path.expanduser(val), keep=(cmd == 'relaunch'))
                    if d:
                        stages.append(d)
                    out += [opt, str(staged)]
                    changed = True
                else:
                    out += [opt, val] if not eq else [tok]
            elif (not tok.startswith('-') and not target_done and
                  ((cmd == 'test') or (cmd == 'up' and tok.endswith('.app'))) and caller_can_see(tok)):
                target_done = True
                src = Path(tok).expanduser().resolve()
                if (others_can_read_tree(src) if cmd == 'test' else others_can_read(src)):
                    out.append(tok)
                else:
                    # a test target is read with what sits next to it (the .xctestrun and its products): stage the folder
                    base = src if (cmd == 'up' or (src.is_dir() and any(src.glob('*.xctestrun')))) else src.parent
                    staged, d = stage_copy(base)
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
        if json_out:   # lab 3 v51: the one JSON line a --json caller parses
            print(json.dumps({'ok': False, 'cmd': cmd, 'error': 'permission' if isinstance(e, PermissionError) else 'stage',
                              'message': 'could not stage a path as you: %s' % e, 'exit': 125}))
        sys.exit(125)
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
            sys.stderr.write('x No file or folder at %s.\n' % src)
            if flags['json']:
                print(json.dumps({'ok': False, 'cmd': argv2[0], 'error': 'usage', 'message': 'no file or folder at %s' % src}))
            return 2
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
    except PermissionError as e:
        p.kill()
        sys.stderr.write('x You cannot read a source (%s).\n' % e.strerror)
        return 2
    return p.wait()


OUTPUT_OPTS = {'report': {'--run', '--out', '--max-mb', '--shots', '--redact'},
               'record': {'--seconds', '--region', '--scale', '--max-mb'},
               'audio': {'--out', '--mux', '--fps', '--window'}}
STAGE_MARK = '.frostline-stage'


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


def _out_fail(cmd, json_out, msg, nxt, code=2, error='permission'):
    sys.stderr.write('x %s\n  Next:  %s\n' % (msg[0].upper() + msg[1:], nxt))
    if json_out:
        print(json.dumps({'ok': False, 'cmd': cmd, 'error': error, 'message': msg, 'next': nxt, 'exit': code}))
    return code


def copy_back(stage, target):
    """every file and directory under STAGE into TARGET, written by you (so they are yours: you can read, move and remove them).
    Returns a list of problems."""
    problems = []
    target.mkdir(parents=True, exist_ok=True)
    for r, ds, fs in os.walk(stage):
        rel = Path(r).relative_to(stage)
        for d in ds:
            try:
                (target / rel / d).mkdir(exist_ok=True)
            except OSError as e:
                problems.append('%s: %s' % (target / rel / d, e.strerror or e))
        for f in fs:
            if rel == Path('.') and f == STAGE_MARK:
                continue
            src, dst = Path(r) / f, target / rel / f
            try:
                if src.is_symlink():
                    continue
                tmp = dst.with_name('.%s.frostline-out' % dst.name)
                shutil.copyfile(src, tmp)
                os.chmod(tmp, (0o666 | (0o111 if os.stat(src).st_mode & 0o111 else 0)) & ~CALLER_UMASK)
                os.replace(tmp, dst)
            except OSError as e:
                problems.append('%s: %s' % (dst, e.strerror or e))
    return problems


def outputs_as_caller(raw, cmd, json_out, interactive):
    """lab 4 L4-0189 (dogfood 4.34 #1/#2/#3): `report` and `record` write files. The CLI runs as the service user, which cannot
    write your home (a bare PermissionError(13)) and whose files you cannot remove from a sticky /tmp (MEASURED dogfood VM on
    4.34). So the output goes to a private stage under /var/tmp/frostline-stage-UID/ (the CLI writes it with umask 000), and
    this client, as you, copies it into the directory you named and removes the stage: the files are yours. A directory you
    cannot write is refused up front with the path and a next step. `record --background` keeps its stage until
    `record --stop DIR` (DIR/.frostline-stage says where it is). Returns the exit status, or None to hand the command over as is."""
    import signal
    import tempfile
    i = raw.index(cmd)
    head, rest = raw[:i + 1], raw[i + 1:]
    if any(x in ('-h', '--help', '--help-all') for x in rest):
        return None
    toks = _parse_rest(rest, OUTPUT_OPTS[cmd])
    opts = {o: (k, v) for k, o, v in toks if o}
    pos = [(k, v) for k, o, v in toks if o is None]
    stop = cmd == 'record' and '--stop' in rest
    background = cmd == 'record' and '--background' in rest
    if cmd == 'audio':
        return audio_as_caller(head, rest, opts, json_out, interactive)
    if cmd == 'report':
        idx, val = opts.get('--out', (None, '.'))
        target = Path(val).expanduser().absolute()
        nxt = 'frostline report --out /tmp'
    else:
        if not pos:
            return None   # the CLI's own usage error
        idx, val = pos[0]
        target = Path(val).expanduser().absolute()
        nxt = 'frostline record /tmp/take ...'
    stage = None
    if stop:
        mark = target / STAGE_MARK
        try:
            stage = Path(mark.read_text().strip())
        except OSError:
            return None   # not a recording this client staged: as before
        if not str(stage).startswith(str(stage_root()) + '/') or not stage.is_dir():
            return _out_fail(cmd, json_out, '%s does not name a recording stage of yours' % mark, 'frostline record --stop DIR')
    else:
        probe = target if target.exists() else target.parent
        if cmd == 'report' and not target.is_dir():
            return _out_fail(cmd, json_out, 'no directory at %s' % target, nxt, error='usage')
        if not os.access(probe, os.W_OK | os.X_OK):
            return _out_fail(cmd, json_out, 'cannot write into %s as you (permission denied)' % probe, nxt)
        try:
            stage = Path(tempfile.mkdtemp(prefix='out-', dir=str(stage_root())))
            os.chmod(stage, 0o777)
        except OSError as e:
            return _out_fail(cmd, json_out, 'cannot make a staging dir under /var/tmp: %s' % e, nxt, code=125, error='stage')
    new_rest = _set_value(rest, idx, '--out' if cmd == 'report' else None, str(stage)) if idx is not None else \
        rest + ['--out', str(stage)]
    if cmd == 'report' and '--redact' in opts:   # read as you, like every other input path
        k, rv = opts['--redact']
        rp = Path(rv).expanduser()
        if caller_can_see(rp) and not others_can_read(rp):
            try:
                shutil.copyfile(rp, stage / '.redact.json')
                os.chmod(stage / '.redact.json', 0o644)
                new_rest = _set_value(new_rest, k, '--redact', str(stage / '.redact.json'))
            except OSError as e:
                return _out_fail(cmd, json_out, 'cannot read %s as you (%s)' % (rp, e.strerror or e), 'frostline report', code=125)
    child = subprocess.Popen(sudo_argv(head + new_rest, interactive), stdout=subprocess.PIPE, env=env_for(json_out))
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):   # the child ends the recording; this process copies back after
        signal.signal(sig, lambda n, _f: child.send_signal(n))
    data = child.stdout.read()
    rc = child.wait()
    rep = (json.dumps(str(target))[1:-1] if json_out else str(target)).encode()
    data = data.replace(str(stage).encode(), rep)
    (stage / '.redact.json').unlink(missing_ok=True)
    if background and rc == 0:
        try:
            target.mkdir(parents=True, exist_ok=True)
            (target / STAGE_MARK).write_text(str(stage) + '\n')
        except OSError as e:
            sys.stderr.write('frostline record: cannot write %s: %s (the recording is in %s)\n' % (target / STAGE_MARK, e.strerror, stage))
        sys.stdout.buffer.write(data)
        sys.stdout.flush()
        return rc
    problems = copy_back(stage, target) if any(stage.iterdir()) else []
    sys.stdout.buffer.write(data)
    sys.stdout.flush()
    if problems:
        sys.stderr.write('frostline %s: could not copy %d item(s) into %s: %s (everything is still in %s)\n' % (
            cmd, len(problems), target, '; '.join(problems[:3]), stage))
        return rc or 125
    shutil.rmtree(stage, ignore_errors=True)
    if stop:
        (target / STAGE_MARK).unlink(missing_ok=True)
    return rc


def audio_as_caller(head, rest, opts, json_out, interactive):
    """L4-0189: `audio --out FILE` (the WAV, or with --mux the MP4) is written into a stage and copied to FILE by you;
    a --mux frame capture the service user cannot read (your home) is staged as you first."""
    import tempfile
    if '--out' not in opts and '--mux' not in opts:
        return None
    stage = None
    new_rest = list(rest)
    dst = None
    try:
        if '--mux' in opts:
            k, mv = opts['--mux']
            mp = Path(mv).expanduser()
            if caller_can_see(mp) and not others_can_read_tree(mp):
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
                stage = Path(tempfile.mkdtemp(prefix='out-', dir=str(stage_root())))
            os.chmod(stage, 0o777)
            new_rest = _set_value(new_rest, k, '--out', str(stage / dst.name))
    except OSError as e:
        if stage:
            shutil.rmtree(stage, ignore_errors=True)
        return _out_fail('audio', json_out, 'could not stage a path as you: %s' % e, 'frostline audio', code=125, error='stage')
    p = subprocess.run(sudo_argv(head + new_rest, interactive), stdout=subprocess.PIPE, env=env_for(json_out))
    data = p.stdout
    problems = []
    if dst is not None:
        src = stage / dst.name
        rep = (json.dumps(str(dst))[1:-1] if json_out else str(dst)).encode()
        data = data.replace(str(src).encode(), rep)
        if src.is_file():
            try:
                tmp = dst.with_name('.%s.frostline-out' % dst.name)
                shutil.copyfile(src, tmp)
                os.chmod(tmp, 0o666 & ~CALLER_UMASK)
                os.replace(tmp, dst)
            except OSError as e:
                problems.append('%s: %s' % (dst, e.strerror or e))
    sys.stdout.buffer.write(data)
    sys.stdout.flush()
    if problems:
        sys.stderr.write('frostline audio: could not copy %s (it is still in %s)\n' % (problems[0], stage))
        return p.returncode or 125
    shutil.rmtree(stage, ignore_errors=True)
    return p.returncode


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
    return subprocess.run(sudo_argv(out + (['--json'] if json_out and '--json' not in out else []), False), input=data,
                          env=env_for(json_out)).returncode


def main():
    import frostline_human as H
    argv, flags = H.strip_global_flags(sys.argv[1:])
    json_out = H.wants_json(flags['json'])
    interactive = sys.stdin.isatty()
    passthrough = list(sys.argv[1:])
    passthrough, dev_flag = strip_device(passthrough)   # canon4.35.1: one place for --device (sudo_argv adds it back)
    argv, _ = strip_device(argv)
    if dev_flag:
        os.environ['FROSTLINE_DEVICE'] = dev_flag
    if argv and argv[0] == 'flow' and '-h' not in argv and '--help' not in argv:
        # lab 4 L4-0151: a scoreboard flow (.json) runs as you: its fixtures (local servers) and the runner are yours, its
        # files are read with your permissions, and each step is one `frostline ...` call handed over like any other
        dev = os.environ.get('FROSTLINE_DEVICE') or None
        sb = H.scoreboard_flow(argv, os.environ.get('FROSTLINE_CLI') or shutil.which('frostline') or BIN, dev)
        if sb and sb.get('error'):
            print(json.dumps({'ok': False, 'cmd': 'flow', 'error': sb['error'], 'message': sb['message']})) if json_out else \
                sys.stderr.write('x %s\n' % sb['message'])
            sys.exit(12)
        if sb:
            os.execv(sb['argv'][0], sb['argv'])
    if argv and argv[0] == 'skill':   # the agent cheat sheet: read from the kit and installed as you, not the service user
        import frostline_skill
        sys.exit(frostline_skill.run(argv[1:], json_out=json_out))
    if argv and argv[0] == 'exec':   # lab 3 v50: staged for the service user, outputs back as the caller's files
        sys.exit(exec_staged(passthrough, json_out, interactive))
    if argv and argv[0] in ('up', 'relaunch', 'test'):
        passthrough = staged_paths(passthrough, json_out, interactive)   # lab 3 v50: caller paths read as the caller
    if argv and argv[0] == 'push-file' and len(argv) > 2 and argv[2] != '-':   # canon4.26: SRC is read as you, streamed as a tar
        sys.exit(stream_sources(['push-file', argv[1], '-'] + argv[3:], [argv[2]], flags, interactive))
    if argv and argv[:2] == ['photos', 'add'] and len(argv) > 2 and '-' not in argv[2:]:   # canon4.26: images read as you
        imgs = [x for x in argv[2:] if not x.startswith('-')]
        sys.exit(stream_sources(['photos', 'add', '-'] + [x for x in argv[2:] if x.startswith('-')], imgs, flags, interactive))
    if argv and argv[0] in OUTPUT_OPTS:   # lab 4 L4-0189: report/record outputs are written as yours
        rc = outputs_as_caller(passthrough, argv[0], json_out, interactive)
        if rc is not None:
            sys.exit(rc)
    if argv and argv[0] == 'up' and any(x == '--secrets' or x.startswith('--secrets=') for x in argv):
        sys.exit(secrets_over_stdin(passthrough, interactive, json_out))
    if not argv or argv[0] not in ('add', 'screenshot', 'up'):
        handover(passthrough, interactive, env_for(json_out))
    cmd = argv[0]
    if cmd == 'add' and len(argv) > 1 and argv[1] != '-':
        src = Path(argv[1]).expanduser()
        rest = argv[2:]
        if not caller_can_see(src):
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
            os.execve(SUDO, sudo_argv(passthrough, interactive), env_for(True))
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
    handover(passthrough, interactive, env_for(json_out))


if __name__ == '__main__':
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
