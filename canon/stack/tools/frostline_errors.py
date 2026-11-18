"""Error texts that say what to do next (tooling lane, TOOLING-GAP-AUDIT section 7: 14 messages seen 190 times).

Each helper is pure: it takes what the CLI already knows (the session record, a run's phases, an exception) and returns
(message, extra) for a Fail, with `why` and `next`. The good model is relaunch --app's refusal: what is wrong, why, the line
to run."""
import os
import pwd
import stat
import time


def _clock(t):
    try:
        return time.strftime('%H:%M', time.gmtime(float(t))) + ' UTC'
    except (TypeError, ValueError):
        return None


def _app_name(s):
    app = (s or {}).get('app') or {}
    # the name `frostline up` takes: the added app's folder name (apps/Hello.app -> Hello), not its display name
    # (MEASURED on lab-clean1: display "helloswiftui", added as "Hello")
    src = os.path.basename(str(app.get('source') or '').rstrip('/'))
    n = src if src.endswith('.app') else (app.get('app_name') or app.get('display') or '')
    return n[:-4] if n.endswith('.app') else n


def _up_line(s, device=None, minutes=None):
    name = _app_name(s) or 'NAME'
    if ' ' in name:
        name = '"%s"' % name
    return 'frostline %sup %s%s' % ('--device %s ' % device if device else '', name, ' --minutes %d' % minutes if minutes else '')


def no_session(s, alive, device=None):
    """why nothing is running: never started, stopped by down, ended by --minutes, failed, or its supervisor died"""
    if not s:
        return ('no app is running: nothing has been started on %s' % ('device %s' % device if device else 'this box'),
                {'why': 'never-started', 'next': 'frostline %sup NAME   (frostline apps lists the names)' % ('--device %s ' % device if device else '')})
    state, reason, app = s.get('state'), s.get('reason') or '', _app_name(s) or 'the app'
    last = {k: v for k, v in (('session', s.get('id')), ('app', _app_name(s) or None), ('state', state), ('reason', reason or None),
                              ('ended', _clock(s.get('ended'))), ('run', s.get('run'))) if v}
    extra = {'state': state, 'last_session': last}
    when = (' at %s' % last['ended']) if last.get('ended') else ''
    mins = int(round((s.get('app_seconds') or 0) / 60.0)) or None
    if state == 'ended' and reason == 'down':
        return ('no app is running: %s was stopped by `frostline down`%s' % (app, when),
                dict(extra, why='down', next=_up_line(s, device)))
    if state == 'ended' and reason == 'app bound reached':
        return ('no app is running: the session of %s ended%s because its --minutes%s ran out'
                % (app, when, ' (%d)' % mins if mins else ''),
                dict(extra, why='minutes', next=_up_line(s, device, max(60, (mins or 0) * 2)) + '   (a longer session)'))
    if state == 'failed':
        return ('no app is running: the launch of %s failed%s' % (app, ': ' + reason if reason else ''),
                dict(extra, why='launch-failed', next='frostline doctor --last   (explains it from the run record), then ' + _up_line(s, device)))
    if state == 'ended':
        return ('no app is running: the session of %s ended%s%s' % (app, when, ' (%s)' % reason if reason else ''),
                dict(extra, why='ended', next='frostline doctor --last   (why it ended), then ' + _up_line(s, device)))
    if not alive:
        return ('no app is running: the session of %s (state %s) lost its supervisor, so the launch crashed or was killed; '
                'its run record is %s' % (app, state, s.get('run')),
                dict(extra, why='supervisor-gone', next='frostline down   (cleans up what is left), then ' + _up_line(s, device)))
    return ('no app is running', dict(extra, next=_up_line(s, device)))


def app_gone(s, device=None):
    """the session is up but the app process is not"""
    app = _app_name(s) or 'the app'
    return ('%s is not running: its process exited while the session stayed up (run record %s)' % (app, (s or {}).get('run')),
            {'why': 'app-exited', 'run': (s or {}).get('run'),
             'next': 'frostline doctor --last   (why it exited; frostline logs --native --tail 40 shows its last lines), '
                     'then frostline relaunch'})


def verify_failed(verifier, output):
    """kit_verify.py prints one `kit verify: PROBLEM` line per file that differs: name the first, and both ways out"""
    lines = [l.split('kit verify: ', 1)[1].strip() for l in (output or '').splitlines() if l.startswith('kit verify: ')]
    problems = [l for l in lines if not l.startswith(('OK', 'FAILED'))]
    first = problems[0] if problems else None
    msg = 'the installed kit does not match its manifest' + (': %s' % first if first else ' (%s verify failed)' % verifier)
    if len(problems) > 1:
        msg += ' (and %d more)' % (len(problems) - 1)
    return (msg, {'why': 'a file of the kit or of the derived runtime was edited, replaced or is missing; launches refuse an '
                         'unverified kit',
                  'first_problem': first, 'problems': len(problems),
                  'next': 'frostline update --rollback   (back to the previous kit), or reinstall this one: '
                          'frostline update --from <kit tarball> --force-derive',
                  'next_options': ['frostline setup --derive   (if the problem is in the derived runtime, not the kit)',
                                   'frostline doctor   (the full list)']})


def _owner(st):
    try:
        return pwd.getpwuid(st.st_uid).pw_name
    except KeyError:
        return str(st.st_uid)


def helper_failed(e, cmd):
    """wishlist (lab 3, lab 4: a bare "CalledProcessError(1, ['cp', '-a', ...])" over MCP): a helper command that failed, as
    a sentence: which program, its exit status, its own last line, and the fix when the line names one."""
    argv = e.cmd if isinstance(e.cmd, (list, tuple)) else str(e.cmd).split()
    words = [os.path.basename(str(argv[0]))] + [str(x) for x in argv[1:6]] if argv else ['?']
    tail = ''
    for stream in (getattr(e, 'stderr', None), getattr(e, 'output', None)):
        if isinstance(stream, bytes):
            stream = stream.decode('utf-8', 'replace')
        lines = [l.strip() for l in (stream or '').splitlines() if l.strip()]
        if lines:
            tail = lines[-1][:300]
            break
    shown = ' '.join(words)[:200] + (' ...' if len(argv) > 6 else '')
    msg = '%s could not finish: its helper `%s` ended with status %s%s' % (cmd, shown, e.returncode, ': ' + tail if tail else '')
    extra = {'why': 'helper-failed', 'helper': words[0], 'helper_exit': e.returncode}
    low = tail.lower()
    if 'permission denied' in low or 'operation not permitted' in low:
        src = next((str(x) for x in argv[1:] if str(x).startswith('/') and not str(x).startswith(('/var/lib/frostline', '/opt/frostline'))), None)
        extra['next'] = ('chmod -R a+rX %s   (the service user must be able to read it), then run it again' % src) if src and words[0] in ('cp', 'rsync', 'tar') \
            else 'frostline doctor --host   (the service user could not read or write a path the helper needs: the line above names it)'
    elif 'no space left' in low:
        extra['next'] = 'frostline gc --dry-run   (what can be removed), then run it again'
    elif words[0] in ('mount', 'umount', 'frostline_mount.py') or 'mount' in low:
        extra['next'] = 'frostline down   (a device left over from a killed run can hold the mount), then run it again; frostline ps shows what is left'
    else:
        extra['next'] = 'frostline doctor --host   (checks the host tools this helper needs); run it again after fixing what it names'
    return msg, extra


def permission(e, cmd, service_user=None, state_dir=None):
    """a PermissionError as a sentence: the path, its owner and mode, who we are, and the fix. Never the raw exception."""
    path = getattr(e, 'filename', None)
    if isinstance(path, bytes):
        path = path.decode('utf-8', 'replace')
    try:
        me = pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        me = str(os.geteuid())
    if not path:
        return ('permission denied (%s runs as %s)' % (cmd, me), {'why': 'permission', 'user': me, 'next': 'frostline doctor'})
    path = str(path)
    probe, st = path, None
    for _ in range(64):   # the path itself, else the nearest parent that can be read
        try:
            st = os.lstat(probe)
            break
        except OSError:
            parent = os.path.dirname(probe.rstrip('/')) or '/'
            if parent == probe:
                break
            probe = parent
    detail = ''
    extra = {'why': 'permission', 'path': path, 'user': me}
    if st is not None:
        mode = stat.S_IMODE(st.st_mode)
        extra.update(owner=_owner(st), mode='%04o' % mode, checked=probe)
        detail = ' (%s is owned by %s, mode %04o; this command runs as %s)' % (
            'it' if probe == path else probe, extra['owner'], mode, me)
    in_state = bool(state_dir) and os.path.realpath(path).startswith(os.path.realpath(str(state_dir)).rstrip('/') + '/')
    if in_state and service_user and me != service_user:
        nxt = ('run it through the installed command: frostline %s ...   (Frostline\'s state belongs to the service user %s; '
               'a direct call as %s cannot write it)' % (cmd, service_user, me))
    elif in_state:
        nxt = 'frostline doctor   (the state directory has a file the service user cannot use: it lists it)'
    elif st is not None and probe == path:
        nxt = 'chmod a+rX %s   (or copy it under /var/tmp), then: frostline %s ...' % (path, cmd)
    else:
        nxt = 'use a folder %s can write, for example /var/tmp: frostline %s ... /var/tmp/out' % (me, cmd)
    extra['next'] = nxt
    return ('cannot access %s: permission denied%s' % (path, detail), extra)


PHASE_WORDS = (   # the launcher's phases.jsonl names, in boot order, as a sentence fragment
    ('home', 'the home screen is drawn'), ('first-ui', 'the app drew its first frame'), ('app-main', 'the app process started'),
    ('app-spawn', 'the app process was spawned'), ('launch-start', 'the device services are starting'),
    ('prepare', 'launch inputs are being prepared'))


def boot_stage(ph):
    """(name, words, age_s) of the latest phase a run reached, from phases() ({phase: t})"""
    if not ph:
        return None, 'nothing was logged yet', None
    name, t = max(ph.items(), key=lambda kv: kv[1])
    words = dict(PHASE_WORDS).get(name, name)
    return name, words, round(time.time() - t, 1)


def home_not_ready(budget, ph, cache, state=None):
    """the launch is still going after --timeout: the stage reached, the shared-cache state, and whether to wait or stop"""
    name, words, age = boot_stage(ph)
    cache_state = (cache or {}).get('state') if isinstance(cache, dict) else cache
    slow = cache_state not in (None, 'ready', 'admitted', 'ok')
    msg = 'home not ready within %.0f s; the session keeps booting. Reached: %s%s' % (
        budget, words, ' (%s, %.0f s ago)' % (name, age) if name and age is not None else '')
    if cache_state:
        msg += '; shared cache: %s%s' % (cache_state, ' (a launch without it is several times slower)' if slow else '')
    if name in ('first-ui', 'home'):
        nxt = 'frostline wait-stable --timeout 60   (the app is drawing; then frostline screenshot)'
    elif slow or name in ('app-main', 'app-spawn'):
        nxt = 'frostline wait-home --timeout 300   (still starting: wait), or frostline down to stop it'
    else:
        nxt = 'frostline status   (state and stage); frostline wait-home --timeout 300 to keep waiting, frostline down to stop it'
    return (msg, {'stage': name, 'stage_age_s': age, 'shared_cache_state': cache_state, 'session_state': state, 'next': nxt,
                  'next_options': ['frostline down   (stop this launch)', 'frostline doctor --last   (if it never gets there)']})


def no_audio(frames_dir, run_dir, env_value=None):
    """which of the three it is: capture switched off, the audio server never started a capture, or nothing was played"""
    dirs = [os.path.join(str(d), 'audio') for d in (frames_dir, run_dir) if d]
    have_dir = any(os.path.isdir(d) for d in dirs)
    if env_value == '0':
        return ('no audio capture in this session: FROSTLINE_AUDIO_CAPTURE=0 is set, which turns the capture off',
                {'why': 'capture-off', 'next': 'unset FROSTLINE_AUDIO_CAPTURE; frostline down; frostline up NAME'})
    if have_dir:
        return ('no audio capture in this session yet: the device\'s audio server is on, but the app has not played a sound',
                {'why': 'nothing-played', 'next': 'make the app play something (tap what starts it), then: frostline audio'})
    return ('no audio capture in this session: the device\'s audio server did not start one (no %s). The session was started '
            'without audio, or with FROSTLINE_AUDIO_CAPTURE=0' % (dirs[0] if dirs else 'audio folder'),
            {'why': 'audio-server-off', 'next': 'frostline down; frostline up NAME   (without FROSTLINE_AUDIO_CAPTURE=0), '
                                                'then play a sound and run frostline audio'})


def copy_back(cmd, n, target, first, stage):
    """outputs the client could not move into the caller's folder: a command that finishes the job without sudo"""
    return ('could not copy %d item(s) into %s: %s. Everything is still in %s' % (n, target, first, stage),
            'cp -r --no-preserve=mode,ownership %s/. %s/   (as yourself; items the service user kept private stay behind: '
            'frostline %s again into a folder under /var/tmp gets those)' % (stage, target, cmd))
