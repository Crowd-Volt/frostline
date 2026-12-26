"""Error texts that say what to do next (tooling lane, TOOLING-GAP-AUDIT section 7: 14 messages seen 190 times).

Each helper is pure: it takes what the CLI already knows (the session record, a run's phases, an exception) and returns
(message, extra) for a Fail, with `why` and `next`. The good model is relaunch --app's refusal: what is wrong, why, the line
to run."""
import json
import os
import pwd
import shlex
import stat
import sys
import time
import unicodedata
from collections.abc import Iterable


def _clock(t):
    try:
        return time.strftime('%H:%M', time.gmtime(float(t))) + ' UTC'
    except (TypeError, ValueError):
        return None


def shell_word(text: object) -> str:
    """TEXT as one word of a command that a person or an agent pastes into a shell: shlex.quote, and Go's observe.ShellQuote. A label, an
    app's name and a path are not our words, and quotes written for JSON or for Python are not a shell's. A text with a control character
    is written as $'...', so it stays on one line and none reaches the terminal raw."""
    said = str(text)
    if not any(unicodedata.category(c) == 'Cc' for c in said):
        return shlex.quote(said)
    known = {'\n': '\\n', '\t': '\\t'}
    octal = {c: ''.join(f'\\{b:03o}' for b in c.encode()) for c in said if unicodedata.category(c) == 'Cc' or c in "'\\"}
    return "$'" + ''.join(known.get(c) or octal.get(c, c) for c in said) + "'"


def _app_name(s):
    app = (s or {}).get('app') or {}
    # the name `frostline up` takes: the added app's folder name (apps/Hello.app -> Hello), not its display name
    # (MEASURED on a clean lab: display "helloswiftui", added as "Hello")
    src = os.path.basename(str(app.get('source') or '').rstrip('/'))
    n = src if src.endswith('.app') else (app.get('app_name') or app.get('display') or '')
    return n[:-4] if n.endswith('.app') else n


def _longer(mins, limit=None):
    """the --minutes to suggest after a session ran out: twice as long, at least 60; never a length this kit cannot start
    (limit = frostline_cliux.session_limit(): up to 60, or exactly 1440, until the DNS daemon fix is in the kit)"""
    want = max(60, (mins or 0) * 2)
    if limit and want > limit['max'] and want not in limit['also']:
        want = limit['max'] if (mins or 0) < limit['max'] else limit['also'][0]
    return want


def _up_line(s, device=None, minutes=None):
    name = shlex.quote(_app_name(s) or 'NAME')   # a display name comes from the app's own Info.plist
    return 'frostline %sup %s%s' % ('--device %s ' % shlex.quote(device) if device else '', name, ' --minutes %d' % minutes if minutes else '')


def no_session(s, alive, device=None, limit=None):
    """why nothing is running: never started, stopped by down, ended by --minutes, failed, or its supervisor died"""
    if not s:
        return ('no app is running: nothing has been started on %s' % ('device %s' % device if device else 'this box'),
                {'why': 'never-started', 'next': 'frostline %sup NAME   (frostline app list lists the names)' % ('--device %s ' % device if device else '')})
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
                dict(extra, why='minutes', next=_up_line(s, device, _longer(mins, limit)) + '   (a longer session)'))
    if state == 'failed':
        return ('no app is running: the launch of %s failed%s' % (app, ': ' + reason if reason else ''),
                dict(extra, why='launch-failed', next='frostline autopsy   (explains it from the run record), then ' + _up_line(s, device)))
    if state == 'ended':
        return ('no app is running: the session of %s ended%s%s' % (app, when, ' (%s)' % reason if reason else ''),
                dict(extra, why='ended', next='frostline autopsy   (why it ended), then ' + _up_line(s, device)))
    if not alive:
        return ('no app is running: the session of %s (state %s) lost its supervisor, so the launch crashed or was killed; '
                'its run record is %s' % (app, state, s.get('run')),
                dict(extra, why='supervisor-gone', next='frostline down   (cleans up what is left), then ' + _up_line(s, device)))
    return ('no app is running', dict(extra, next=_up_line(s, device)))


def up_not_found_next(target, names):
    """DOGFOOD-3 F18: what to run after `up TARGET` found no such app. Derived from TARGET: the added app whose name is
    close to it, else the list (the old hint was the first app by name, whatever was asked for)."""
    import difflib
    if not names:
        return f'frostline app add {shell_word(target)}.app   (no apps are added yet)'
    low = {n.lower(): n for n in names}
    close = difflib.get_close_matches(str(target).lower(), list(low), 1, 0.6)
    if close:
        n = low[close[0]]
        return 'frostline up %s   (the added app with the closest name)' % shlex.quote(n)
    return ('frostline app list   (the added apps; none is called %s). An app built with flb is not added: flb run %s starts it'
            % (target, shell_word(target)))


def flow_no_app_next(flow_file, app=None, app_id=None):
    """DOGFOOD-3 F10: a flow whose first device step found nothing running and that never ran launchApp. The hint names
    the flow's own app (--app, else its appId), never the app of an earlier session."""
    what = ' --app %s' % shell_word(app) if app else ''
    return ('add `- launchApp` as the first step of %s (a flow starts its own app%s), then: frostline test flow %s%s'
            % (flow_file, ': %s' % (app or app_id) if (app or app_id) else '', shell_word(flow_file), what))


FLOW_UNSUPPORTED_NEXT = ('frostline test flow --help   (the commands and keys this kit runs; the message above lists the supported '
                         'ones for this step)')   # DOGFOOD-3 F19: was `frostline update`, also on the newest kit


def app_gone(s, device=None, scrub=None):
    """the session is up but the app process is not. scrub (the log scrubber) lets the message quote the app's last words"""
    app = _app_name(s) or 'the app'
    try:   # dj-field B14: a kill of ours names itself in the failing step
        import frostline_runs as FRU
        gone = FRU.app_gone(s, scrub=scrub) if s else None
    except Exception:
        gone = None
    reason = ((gone or {}).get('app_exit') or {}).get('abort_reason')
    if gone and gone.get('killed_by'):   # the watchdog's line first, and an abort the app's log also has with it (SEC-2571 N2)
        return (f"{app} is not running: {gone['what']} (run record {(s or {}).get('run')})",
                {'why': 'app-exited', 'killed_by': gone['killed_by'], 'run': (s or {}).get('run'), 'next': gone['next'], 'abort_reason': reason})
    if reason:   # density-5: the abort's reason, bounded and scrubbed, instead of "frostline autopsy" to find it
        return ('%s is not running: %s (run record %s)' % (app, FRU.aborted_text(reason), (s or {}).get('run')),
                {'why': 'app-exited', 'abort_reason': reason, 'run': (s or {}).get('run'),
                 'next': 'frostline autopsy   (the whole log), then frostline relaunch'})
    return ('%s is not running: its process exited while the session stayed up (run record %s)' % (app, (s or {}).get('run')),
            {'why': 'app-exited', 'run': (s or {}).get('run'),
             'next': 'frostline autopsy   (why it exited; frostline logs --native --tail 40 shows its last lines), '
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
        extra['next'] = ('chmod -R a+rX %s   (the service user must be able to read it), then run it again' % shell_word(src)) if src and words[0] in ('cp', 'rsync', 'tar') \
            else 'frostline doctor   (the service user could not read or write a path the helper needs: the line above names it)'
    elif 'no space left' in low:
        extra['next'] = 'frostline gc --dry-run   (what can be removed), then run it again'
    elif words[0] in ('mount', 'umount', 'frostline_mount.py') or 'mount' in low:
        extra['next'] = 'frostline down   (a device left over from a killed run can hold the mount), then run it again; frostline device list shows what is left'
    else:
        extra['next'] = 'frostline doctor   (checks the host tools this helper needs); run it again after fixing what it names'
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
        nxt = 'chmod a+rX %s   (or copy it under /var/tmp), then: frostline %s ...' % (shell_word(path), cmd)
    else:
        nxt = 'use a folder %s can write, for example /var/tmp: frostline %s ... /var/tmp/out' % (me, cmd)
    extra['next'] = nxt
    return ('cannot access %s: permission denied%s' % (path, detail), extra)


PHASE_WORDS = (   # the launcher's phases.jsonl names, in boot order, as a sentence fragment
    ('home', 'the home screen is drawn'), ('first-ui', 'the app drew its first frame'), ('app-main', 'the app process started'),
    ('app-spawn', 'the app process was spawned'), ('launch-returned', 'iOS was started'), ('launch-start', 'the device services are starting'),
    ('prepare', 'launch inputs are being prepared'))
IOS_BEGAN = {name for name, _ in PHASE_WORDS} - {'prepare', 'launch-start'}   # launch-start: the launcher may still wait for a place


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
        nxt = 'frostline wait --still --timeout 60   (the app is drawing; then frostline look --image)'
    elif slow or name in ('app-main', 'app-spawn'):
        nxt = 'frostline wait --for first-ui --timeout 300   (still starting: wait), or frostline down to stop it'
    else:
        nxt = 'frostline status   (state and stage); frostline wait --for first-ui --timeout 300 to keep waiting, frostline down to stop it'
    return (msg, {'stage': name, 'stage_age_s': age, 'shared_cache_state': cache_state, 'session_state': state, 'next': nxt,
                  'next_options': ['frostline down   (stop this launch)', 'frostline autopsy   (if it never gets there)']})


# `frostline _prewarm` says this on its error output while it waits for a person's phone; setup passes the line on (frostline_setup.overheard)
OWN_PHONE_FIRST = 'your own phone (%s) started first'

# A runner step that refuses before iOS starts (result.json `steps`): what it means, and what to run (dogfood 12-14: a launch that
# ended in 2.5 s was reported as "home not ready within 300 s ... Reached: cleanup-done").
PREP_STEP_WORDS = {'runtime-before': ('the installed iOS runtime does not match its manifest, so every launch is refused before iOS '
                                      'starts', 'frostline doctor   (its "runtime tree" row says how to put it right)')}


def variant_unknown(unknown: list[str], known: Iterable[str], saved_for: str | None = None) -> tuple[str, dict]:
    """--variant words that no launcher of this kit takes: which, a near one, all there are, and the way on"""
    import difflib
    words = sorted(known)
    near = [n[0] for w in unknown if (n := difflib.get_close_matches(w, words, 1, 0.7))]
    msg = f"this kit has no --variant word {', '.join(repr(w[:60]) for w in unknown[:5])}"
    msg += f" (did you mean {', '.join(near)}?)" if near else ''
    nxt = 'the same command with --variant WORD+WORD   (or without --variant)'
    if saved_for:
        msg += '; it comes from the settings saved for this app at an earlier start'
        nxt = f'frostline up {shlex.quote(saved_for)} --no-recipe   (a --variant of your own replaces the saved one)'
    return msg, {'why': f"The words: {', '.join(words)}. Some options write words of their own form: --language, --scale and others.",
                 'unknown': unknown, 'words': words, 'next': nxt}


def launch_ended_early(result: object, reason: str | None = None) -> tuple[str, dict]:
    """an ended launch's cause from its native run's result.json (read through the guest door) or the session's REASON"""
    try:
        r = result if isinstance(result, dict) else {}
        step = str([x for x in r['steps'] if x.get('exit') not in (0, None)][-1]['name'])[:60] if r.get('steps') else None
        error = str(r['error'])[:200] if r.get('error') else None
    except (ValueError, AttributeError, TypeError, IndexError, KeyError):
        step = error = None
    words, nxt = PREP_STEP_WORDS.get(step or '', (None, 'frostline autopsy   (what went wrong)'))
    why = words or reason or ('its step %s failed' % step if step else error) or 'no reason was recorded'
    return ('the launch ended before the home screen: %s' % why, {'why': 'ended-early', 'step': step, 'next': nxt,
            'next_options': ['frostline logs --launcher   (the launch\'s own lines)']})


# ------------------------------------------------------------------ tooling round 8: the line that says why, in the error

LOADER_NEXT = (
    ('code signature invalid', 'the app copy is damaged or was changed after it was signed: export the build again and '
                               'frostline app add --force it (a file longer or shorter than its signature never loads)'),
    ('image not found', 'the build lacks a library it links: add the complete .app from Build/Products'),
    ('no such file', 'the build lacks a library it links: add the complete .app from Build/Products'),
    ('Symbol not found', 'the build expects a newer or different SDK than this runtime: frostline version names the runtime; '
                         'build against that SDK'),
    ('incompatible platform', 'this is not an arm64 iOS simulator build: xcodebuild -sdk iphonesimulator -arch arm64'),
)


def loader_line(text, cap=520):
    """the loader's own words when an app dies before its first screen: dyld's first complaint in the app's stderr (the line and
    its indented continuation lines, joined), cut to CAP with the reason in parentheses kept. -> (line, next) or (None, None).
    MEASURED lab 4 t102 (Bitwarden): `up` said "app exited before first UI" while this line said "code signature invalid"."""
    import re
    lines = (text or '').splitlines()
    for i, l in enumerate(lines):
        m = re.match(r'\s*dyld(?:\[\d+\])?: (.+)', l)
        if not m:
            continue
        parts = [m.group(1).strip()]
        for more in lines[i + 1:i + 8]:
            if not more[:1].isspace() or not more.strip():
                break
            parts.append(more.strip())
        whole = re.sub(r'\s+', ' ', ' '.join(parts))
        nxt = next((n for k, n in LOADER_NEXT if k.lower() in whole.lower()), None)
        if len(whole) > cap:
            # keep the head (what failed to load) and the reason in parentheses that names why (the middle is search paths)
            why = None
            for k, _n in LOADER_NEXT:
                j = whole.lower().find(k.lower())
                if j >= 0:
                    a = whole.rfind('(', 0, j)
                    b = whole.find(')', j)
                    why = whole[a if a >= 0 else j:(b + 1) if b >= 0 else j + 160][:200]
                    break
            head = whole[:cap - (len(why) + 5 if why else 4)]
            whole = '%s ... %s' % (head, why) if why else head + ' ...'
        return 'dyld: ' + whole, nxt
    return None, None


KIT_ROW = 'frostline-kit-row refused: '   # runtime/arm-genuine-ca/cached_images.h fl_cached_refuse writes it, monitor.py marks it


def kit_row_line(text: str | None) -> tuple[str | None, str | None]:
    """The first check of the display host that one of this kit's rows refused, on an iOS build whose frameworks lie only in Apple's library cache.
    -> (line, next) or (None, None). It is the kit's own fault, and no start of that iOS on it draws a picture."""
    for line in (text or '').splitlines():
        if KIT_ROW in line:
            return ("this kit has a wrong entry for this iOS, so it stopped before it drew anything: " + line.split(KIT_ROW, 1)[1].strip()[:400],
                    'frostline down, then the same command without --runtime: the iOS that Frostline starts by itself is not touched by this. '
                    'Please report the line; a later kit mends it')
    return None, None


def no_first_ui(s: dict, said: str | None) -> str:
    """Why the session S has no first picture. SAID: the loader's own words when the app is gone, the kit's (kit_row_line) while it runs."""
    if s.get('app_exited_before_ui'):
        return 'app exited before first UI' + (': runner: ' + s['runner_error'] if s.get('runner_error') else '') + (': ' + said if said else '')
    return 'no first UI: ' + said if said else f"no first UI within {s['ui_timeout']:.0f} s"


def loader_says(s: dict) -> dict[str, str]:
    """What `up` answers of the line that said why, and what to do: the loader's when the app is gone, else the kit's (the message has that line)."""
    if not s.get('app_exited_before_ui'):
        return {'why': 'kit', 'next': s['loader_next']}
    return {'why': 'loader', 'loader': s['loader_line'], 'next': s['loader_next'] + '; then frostline down'}


def helper_stderr_line(folder, error='', cap=320, skip=('stderr.log', 'app.stderr')):
    """a launch failed in a helper daemon: the daemon's OWN last stderr line, with its file. The >60-minute case printed
    "DNS-SD socket startup failed: the daemon did not report why; see .../stderr.log" (a file that does not exist) while
    dns-sd.stderr in the launch record held the daemon's argparse error. Looks at FOLDER/*.stderr (not the app's own log);
    a helper the error names (DNS-SD -> dns-sd.stderr) comes first. -> 'dns-sd.stderr: <line>' or None."""
    import re
    try:
        files = sorted(p for p in os.listdir(folder) if p.endswith('.stderr') and p not in skip)
    except OSError:
        return None
    flat = re.sub(r'[^a-z0-9]', '', (error or '').lower())
    files.sort(key=lambda n: 0 if re.sub(r'[^a-z0-9]', '', n[:-len('.stderr')].lower()) in flat else 1)
    looks = re.compile(r'error|usage:|traceback|refus|denied|failed|cannot|invalid|no such|not found|exception', re.I)
    import frostline_runs as FRU  # the app run is a guest write root: no link (SEC-2516 F2), no FIFO, bounded
    for i, name in enumerate(files):
        path = os.path.join(folder, name)
        tail = FRU.read_guest_file(path, 65536, tail=True).decode('utf-8', 'replace')
        rows = [l.strip() for l in tail.splitlines() if l.strip()]
        if not rows:
            continue
        named = re.sub(r'[^a-z0-9]', '', name[:-len('.stderr')].lower()) in flat
        pick = next((l for l in reversed(rows) if looks.search(l)), rows[-1] if named else None)
        if pick:
            return '%s: %s' % (path, pick if len(pick) <= cap else pick[:cap] + ' ...')
    return None


# DJ trace audit 2026-11-18 (section 4 rows 5, 8, 9): `up` failed with "...; see /var/lib/frostline/arm-dnssd/runs/.../stderr.log",
# the member ran `cat` on it and got "Permission denied". An error never sends its reader to a file they cannot open.
_PATH_IN_TEXT = None


def _cannot_read(path, access=os.access, stat_fn=os.stat):
    """'denied' (exists or may exist, not readable by this account), 'missing', or None (readable)"""
    try:
        stat_fn(path)
    except PermissionError:
        return 'denied'
    except FileNotFoundError:
        parent = os.path.dirname(path.rstrip('/'))
        while parent and parent != '/':
            try:
                stat_fn(parent)
            except PermissionError:
                return 'denied'
            except OSError:
                parent = os.path.dirname(parent)
                continue
            return 'denied' if not access(parent, os.R_OK | os.X_OK) else 'missing'
        return 'missing'
    except OSError:
        return None
    return None if access(path, os.R_OK) else 'denied'


def typed_paths(argv: Iterable[object] | None) -> set[str]:
    """the absolute paths of the caller's own command line (an argument, or a word in one such as a --step text): theirs to read about"""
    import shlex
    out = set()
    for arg in argv or ():
        if not isinstance(arg, str) or len(arg) > 4096:
            continue
        try:
            words = shlex.split(arg)
        except ValueError:
            words = arg.split()
        out.update(w for w in [arg, *words] if w.startswith('/') and '\n' not in w)
    return out


def caller_readable(text, access=os.access, stat_fn=os.stat, root=None, typed: Iterable[str] = ()):
    """-> (text without pointers to files this account cannot read, [those paths]). "see PATH" goes; a path elsewhere in
    the sentence becomes "a log only the administrator can read". A missing file is only removed after "see". root
    (uid 0) reads everything: unchanged. TYPED are the paths of the caller's own command line (typed_paths): never hidden."""
    global _PATH_IN_TEXT
    import re
    if not text or not isinstance(text, str) or (os.geteuid() == 0 if root is None else root):
        return text, []
    if _PATH_IN_TEXT is None:
        _PATH_IN_TEXT = re.compile(r"(?P<see>(?:[;,]\s*|\s+|\()?see\s+)?(?P<path>/(?:var|run|opt|srv|etc|home|root|usr)/[^\s'\"),;]+)")
    hidden = []

    def swap(m):
        path = m.group('path').rstrip('.:')
        tail = m.group('path')[len(path):]
        if path in typed:
            return m.group(0)
        why = _cannot_read(path, access, stat_fn)
        if why is None or (why == 'missing' and not m.group('see')):
            return m.group(0)
        hidden.append(path)
        if m.group('see'):
            return ('' if not m.group('see').startswith('(') else '(see the run record') + tail.replace(':', '')
        return 'a log only the administrator can read' + tail
    out = _PATH_IN_TEXT.sub(swap, text)
    return out, hidden


def launch_failed_state(s):
    """what `up` reports as state when it fails: never "ready" beside ok:false (trace row 5: ok:false, state:"ready",
    error:"launch-failed"). The session file keeps its own state (a kept session still answers logs and doctor)."""
    if s.get('app_exited_before_ui'):
        return 'app-exited'
    return 'no-ui' if s.get('ui') is False else (s.get('state') or 'failed')


def unexpected(exc, cmd):
    """(message, extra) for an exception no one expected: never the bare repr (`KeyError('still_region')` told an agent nothing: eval run
    1, S4). Says which command, what went wrong in words, that it is a Frostline fault and not the caller's input, and how to report it."""
    kind = type(exc).__name__
    detail = str(exc.args[0]) if exc.args and isinstance(exc, KeyError) else str(exc)
    detail = ' '.join(detail.split())[:240]
    what = {'KeyError': 'a value was missing: %s' % (detail or 'unnamed'), 'AttributeError': 'an unexpected value: %s' % detail,
            'TypeError': 'a value of the wrong kind: %s' % detail, 'IndexError': 'a list was shorter than expected: %s' % detail,
            'ValueError': 'a value was not accepted: %s' % detail}.get(kind, '%s: %s' % (kind, detail) if detail else kind)
    message = ('frostline %s hit an internal error (%s). This is a Frostline fault, not your input: nothing else was changed by it' % (
        cmd or 'command', what))
    return message, {'internal': kind, 'next': 'frostline report --out /tmp   (a bundle to attach), then repeat the call without the newest option if you can'}


# ------------------------------------------------------------------------------------------------------------------ error classes and the call journal
# Direction rule 2 and rule 8, and the eval lane's asks: every error an agent can see has a class
# from ONE list, and every call leaves one line in a journal the agent cannot rewrite from inside the tool result. The list is a registry: a
# test (tests/test_error_classes.py) scans the tools for every class a result can carry and fails on one that is not here, and on more
# generic `error` results than it counted when this list was made.
ERROR_CLASSES = frozenset((
    'forward-start', 'removed', 'type',
    'stale-ref', 'rows-unavailable', 'capture', 'capture-start', 'no-frames', 'clock', 'tracking', 'action-failed',
    'apparmor', 'call-limit', 'disabled', 'missing', 'protocol-error', 'run-stopped', 'sandbox-unavailable',
    'source', 'source-limit', 'untrusted-source', 'artifact', 'changed', 'person-driving',
    'usage', 'timeout', 'permission', 'scope', 'busy', 'full', 'not-found', 'unsupported', 'no-first-frame', 'no-session', 'verify', 'gone', 'stage', 'publication',
    'expectation', 'occluded', 'launch-failed', 'ownership', 'no-effect', 'invalid-result', 'filtered', 'test-failed', 'cleanup', 'no-json',
    'cleanup-failed', 'mismatch', 'not-navigated', 'not-running', 'member-cli', 'stopped', 'budget', 'disk', 'ambiguous', 'selection-changed', 'not-drawn',
    'metal-mismatch', 'app-differs', 'session', 'flow-failed', 'missed-frames', 'cancelled', 'recording-not-ready', 'not-in-kit', 'update-refused',
    'internal', 'audit', 'still', 'not-ready', 'skipped', 'step-failed', 'unknown-tool', 'app-exited', 'covered',
    'not-hittable', 'device-failed', 'evidence-unavailable', 'tool-failed', 'script-error', 'cpu-limit', 'image-budget', 'scheme-not-registered',
    'session-ended', 'recorder-gone', 'uncertain-start', 'no-project', 'dev-partial', 'native-rebuild-needed',
    'relaunch-abandoned', 'outcome-unknown', 'stale-session',   # look and screenshot (Go observation): their verb's `errors` table in verbs.json
    # agent check files
    'file-not-found', 'file-too-large', 'file-not-text', 'file-kind', 'file-not-resolved', 'file-outside', 'flow-header-missing', 'flow-invalid',
    'use-execute-file'))   # the recorder's two (#907 on main, #958) and dev's (#936, #1091); no generic class: every result names what went wrong (rule 2)
GENERIC_ERROR_SITES = 0   # result sites with the generic class `error`: none, and the build test keeps it so

JOURNAL_ENV, EVAL_RUN_ENV, JOURNAL_VIA_ENV = 'FROSTLINE_JOURNAL', 'FROSTLINE_EVAL_RUN', 'FROSTLINE_JOURNAL_VIA'


def error_class(record):
    """the class of a result record: None when it succeeded, else its `error` when that is on the list, else 'other'"""
    if not isinstance(record, dict) or record.get('ok') is not False:
        return None
    err = record.get('error')
    if isinstance(err, str) and err.startswith('unknown tool'):
        return 'unknown-tool'
    return err if err in ERROR_CLASSES else 'other'


def journal_path(env=None):
    path = (env if env is not None else os.environ).get(JOURNAL_ENV)
    return path if path and os.path.isabs(path) else None


JOURNAL_FIELD_MAX = 64   # a journal line is about 350 bytes: no field is whatever a caller sent
CLASS_BY_EXIT = {2: 'usage', 3: 'no-session', 4: 'busy', 5: 'timeout', 6: 'gone', 7: 'not-found', 8: 'launch-failed', 9: 'disk', 10: 'verify', 11: 'flow-failed',
                 12: 'unsupported', 13: 'ambiguous', 14: 'audit', 15: 'not-navigated', 16: 'expectation', 17: 'still', 18: 'no-effect',
                 20: 'device-failed', 21: 'tool-failed', 22: 'internal', 125: 'publication'}   # a CLI call outside MCP: its exit code is its class (1 = other)


def _field(value):
    return value[:JOURNAL_FIELD_MAX] if isinstance(value, str) else None


def journal_entry(verb, caller, t0_mono, t0_utc, wall_ms, record, result_bytes=0, images=0, device=None, env=None, exit_code=None):
    """one journal line (a dict): what was called, when, how long (wall and device ms), what came back (bytes, images), its error class, whether
    it said what to run next, who called, which session and which eval run"""
    env = env if env is not None else os.environ
    record = record if isinstance(record, dict) else {}
    nxt = record.get('next')
    end_mono = t0_mono + wall_ms / 1000.0
    entry = {'verb': _field(verb), 'start_mono': round(t0_mono, 3), 'start_utc': time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(t0_utc)) + '.%03dZ' % int(t0_utc % 1 * 1000),
            'end_mono': round(end_mono, 3), 'wall_ms': round(wall_ms, 1), 'device_ms': record.get('app_ms', record.get('ms')),
            'result_bytes': result_bytes, 'images': images, 'error_class': error_class(record),
            'next': isinstance(nxt, (str, dict)) and bool(nxt), 'caller': caller, 'session': _field(record.get('session')), 'device': _field(device),
            'run': _field(env.get(EVAL_RUN_ENV)) or None}
    if exit_code is not None:
        entry['exit'] = exit_code
    return entry


def journal_write(entry, env=None):
    """append the line (one write on an O_APPEND descriptor, so two writers never interleave a line); a journal that cannot be written never
    fails the call"""
    path = journal_path(env)
    if not path:
        return False
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, (json_dumps(entry) + '\n').encode())
        finally:
            os.close(fd)
        return True
    except OSError:
        return False


def json_dumps(obj):
    import json
    return json.dumps(obj, separators=(',', ':'), ensure_ascii=False)


# ------------------------------------------------------------------------------------------------------ flow files
class FlowSpecError(Exception):
    """a flow that cannot run as written (frostline.FlowSpecError)"""


class FlowInvalid(FlowSpecError):
    """a flow file that is not valid YAML: the message names the line and column"""
    kind = 'flow-invalid'

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.extra = {'next': 'fix the YAML at the line the message names, then run the flow again'}


class FlowHeaderMissing(FlowSpecError):
    """a flow without its `appId:` + `---` header: the check cannot say which app it tests. `fix` is the exact text to add
    """
    kind = 'flow-header-missing'

    def __init__(self, name: str, bundle: str | None) -> None:
        shown = bundle or '<bundle id>'
        super().__init__(f'{name} has no header: a flow starts with appId: {bundle or "<bundle id of the app>"} and a --- line, '
                         'then its steps')
        self.fix = f'appId: {shown}\n---\n'
        hint = '' if bundle else ' (frostline app list lists bundle ids)'
        self.extra = {'fix': self.fix, 'next': f'add these two lines at the top of {name}: appId: {shown}, then ---{hint}'}


def flow_read_error(path: str, e: OSError) -> 'FlowSpecError':
    """the flow file PATH could not be opened (OSError E): where flow paths live, and how a file on the agent's machine runs"""
    from pathlib import Path
    why = ('no such file' if isinstance(e, FileNotFoundError) else 'no such file, or not readable by you'
           if getattr(e, 'errno', None) in (None, 1, 13) else e.strerror or type(e).__name__)
    return FlowSpecError(f'cannot read flow {Path(path).name}: {why} (a flow path is a file on the Frostline machine, in your own '
                         'folder when the box is shared; to run a check file on your machine: frostline run FILE, or MCP '
                         'execute({file: PATH}))')


def flow_yaml_error(path: str, e: Exception) -> 'FlowInvalid':
    """the flow file PATH is not valid YAML (yaml.YAMLError E): only the place is reported, never the offending text"""
    from pathlib import Path
    mark = getattr(e, 'problem_mark', None)
    where = f' (line {mark.line + 1}, column {mark.column + 1})' if mark is not None else ''
    return FlowInvalid(f'cannot read flow {Path(path).name}: not valid YAML{where}')


# ------------------------------------------------------------------------------------------------------ one gate for every error result
# Rule 2 (no error path returns an exception name alone, a generic class, or nothing to act on) as code, not a count: EVERY error result passes check_result()
# on its way out (Fail, emit, the MCP error builder), whatever built it, so a class passed through a variable is seen too. In production an unlisted class is
# reported as `internal` with the original in `original_error` (the caller still gets an answer); under FROSTLINE_STRICT_ERRORS (the test suite sets it,
# tests/_scratch.py) it raises, so a new path with a bad class or an empty message fails the test that reaches it.
STRICT_ENV = 'FROSTLINE_STRICT_ERRORS'
GENERIC_TEXT = {'', 'error', 'failed', 'failure', 'internal error', 'unknown error', 'exception', 'something went wrong'}


class BadErrorResult(AssertionError):
    pass


def strict():
    """on when FROSTLINE_STRICT_ERRORS says so, and by default whenever a test runner is loaded (unittest is imported by no tool): every test of the suite
    that reaches an error path runs it through the gate, whether or not it sets anything. `FROSTLINE_STRICT_ERRORS=` (empty) turns it off."""
    value = os.environ.get(STRICT_ENV)
    if value is None:
        return 'unittest' in sys.modules
    return bool(value)


def check_result(record):
    """the error result RECORD (a dict with ok false) after the gate: its class is on the list, it has a message that says more than the class, and it
    names what to run next. Returns the record, or a corrected copy in production; raises BadErrorResult under STRICT_ENV."""
    if not isinstance(record, dict) or record.get('ok') is not False or 'error' not in record:
        return record
    kind, message = record.get('error'), record.get('message')
    problems = []
    if not isinstance(kind, str) or (kind not in ERROR_CLASSES and not kind.startswith('unknown tool')):
        problems.append('the class %r is not in frostline_errors.ERROR_CLASSES' % (kind,))
    if not isinstance(message, str) or message.strip().lower().rstrip('.') in GENERIC_TEXT or message.strip() == kind or \
            (isinstance(message, str) and message.strip().startswith(('KeyError(', 'ValueError(', 'TypeError(', 'IndexError(', 'AttributeError(', 'OSError('))):
        problems.append('the message %r says nothing the caller can use (an exception text, the class, or empty)' % (message,))
    if not problems:
        return record
    if strict():
        raise BadErrorResult('; '.join(problems) + ' in %s' % json.dumps(record, default=str)[:300])
    fixed = dict(record)
    if not isinstance(kind, str) or (kind not in ERROR_CLASSES and not kind.startswith('unknown tool')):
        fixed['original_error'], fixed['error'] = kind, 'internal'
    if not isinstance(message, str) or not message.strip():
        fixed['message'] = 'frostline %s failed without saying why (%s): this is a Frostline fault' % (record.get('cmd') or 'command', fixed['error'])
    fixed.setdefault('next', 'frostline report --out /tmp   (a bundle to attach)')
    return fixed


# ------------------------------------------------------------------------------------------------------ an OSError that says where it happened
def mount_space(path):
    """{path, free_gb, free_pct, inodes_free_pct} of the file system PATH (or its nearest existing parent) is on, or None"""
    p = str(path)
    while p and not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    try:
        st = os.statvfs(p)
    except OSError:
        return None
    return {'path': p, 'free_gb': round(st.f_bavail * st.f_frsize / 1e9, 2),
            'free_pct': round(100.0 * st.f_bavail / st.f_blocks, 1) if st.f_blocks else None,
            'inodes_free_pct': round(100.0 * st.f_favail / st.f_files, 1) if st.f_files else None}


def oserror_where(exc, operation, path=None):
    """(message, extra) for an OSError out of a save or publish path: the operation, the path, the reason in words, and (for a full disk, a quota or a
    read-only mount) how much room that file system has: `[Errno 28] No space left on device` named no file system and sent a caller hunting (lab 4)"""
    path = path or getattr(exc, 'filename', None)
    reason = exc.strerror or type(exc).__name__
    space = mount_space(path) if path else None
    full = getattr(exc, 'errno', None) in (28, 122, 30)   # ENOSPC, EDQUOT, EROFS
    text = 'while %s%s: %s' % (operation, ' %s' % path if path else '', reason)
    if space and (full or getattr(exc, 'errno', None) is None):
        text += ' (%s has %.2f GB free%s)' % (space['path'], space['free_gb'],
                                              ', %s%% of its inodes' % space['inodes_free_pct'] if space['inodes_free_pct'] is not None else '')
    extra = {'operation': operation}
    if path:
        extra['path'] = str(path)
    if space:
        extra['mount'] = space
    return text, extra


def classed(out: dict) -> dict:
    """an ok:false answer names its class: one with none is a device failure (exit 20), whichever verb built it"""
    return dict(out, error='device-failed') if out.get('ok') is False and not (isinstance(out.get('error'), str) and out['error']) else out
