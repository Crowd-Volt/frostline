"""Error texts that say what to do next (tooling lane, TOOLING-GAP-AUDIT section 7: 14 messages seen 190 times).

Each helper is pure: it takes what the CLI already knows (the session record, a run's phases, an exception) and returns
(message, extra) for a Fail, with `why` and `next`. The good model is relaunch --app's refusal: what is wrong, why, the line
to run."""
import json
import os
import pwd
import re
import shlex
import stat
import sys
import time
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from typing import Any, TypedDict

# a next step as an answer holds it; a key it has not is absent
Said = TypedDict('Said', {'next': str, 'hint': str, 'or': list[str]}, total=False)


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


_PIECE = re.compile(r"""(?P<gap> )|\$'(?P<ansi>(?:[^'\\]|\\.)*)'|'(?P<plain>[^']*)'|"(?P<double>[^"]*)"|(?P<bare>[^\s'"$\\]+)""")
_ANSI = re.compile(r"\\(?:(?P<n>n)|(?P<t>t)|(?P<octal>[0-7]{3}))|(?P<text>[^\\])", re.DOTALL)


def words_of(line: str) -> list[str] | None:
    """the words of a command that shell_word wrote; None for any other line: a sentence with a bracket or a semicolon, two commands, an open quote"""
    words, word, at = [], None, 0
    while at < len(line):
        if not (piece := _PIECE.match(line, at)):
            return None
        at = piece.end()
        if piece['gap']:
            words += [] if word is None else [word]
            word = None
            continue
        said = next((piece[k] for k in ('plain', 'double', 'bare') if piece[k] is not None), None)
        if said is None:
            said = b''.join(b'\n' if m['n'] else b'\t' if m['t'] else bytes([int(m['octal'], 8) & 255]) if m['octal'] else m['text'].encode('utf-8', 'replace')
                            for m in _ANSI.finditer(piece['ansi'])).decode('utf-8', 'replace')
        word = (word or '') + said
    words += [] if word is None else [word]
    return words if words and ' '.join(map(shell_word, words)) == line else None


class Command(str):
    """A command as Step.said wrote it. A plain string under `next` is the text of another hand, and settled() reads it before it goes out."""

    __slots__ = ()

    def renamed(self, old: str, new: str) -> 'Command':
        """the same command with NEW for OLD in its words. A path is put into the words, never into the written line: there it would stand in
        quotes made for the other one, or in none"""
        return Command(' '.join(shell_word(word.replace(old, new)) for word in words_of(self) or [self]))


# What the parser says against a call, its words after `frostline`: None when it takes them. frostline_core puts its parser here. A tool that runs
# without it reads a command only as a shell does.
REFUSED: Callable[[list[str]], str | None] | None = None

# the words that stand in a sentence or in a form, and in no command that runs
_PLACES = frozenset(('NAME', 'APP', 'PATH', 'FILE', 'FILE.yaml', 'DIR', 'FOLDER', 'LABEL', 'PORT', 'TARGET', 'URL', 'TOPIC', 'HEX', 'ID', 'N', 'S', '...'))
_LABEL_VERBS = frozenset(('tap', 'wait', 'expect', 'type', 'long-press'))   # a label may be any word, NAME too
_PROGRAMS = frozenset(('flb', 'chmod'))
_AS_ROOT = frozenset(('frostline', 'bash', 'apt-get', 'systemctl', 'loginctl', 'chmod'))


def harms(call: list[Any]) -> bool:
    """whether CALL, the words after `frostline`, ends or removes what the reader of an answer may not have made: a phone, whichever it is, as no
    answer knows who started it; records or shared caches that gc takes at once; saved data, an app, a member. Go's archtest.harms says the same, and knows one verb more that is the front's alone."""
    verb, _ = _verb_of(call)
    return '--help' not in verb and (verb[:1] == ['down'] or (verb[:1] == ['gc'] and '--yes' in verb) or
                                     verb[:2] in (['state', 'clear'], ['state', 'rm'], ['app', 'remove'], ['team', 'remove']))


def command_words(line: object) -> list[str] | None:
    """the words of LINE when it is one command that runs as it stands and harms nobody, else None. For text that no Step of this process made"""
    words = words_of(str(line))
    if not words:
        return None
    root = words[0] == 'sudo'
    call = words[1:] if root else words
    if not call or (root and call[0] not in _AS_ROOT):
        return None
    if call[0] != 'frostline':
        return words if (root or call[0] in _PROGRAMS) and not any(w.endswith(',') for w in call) else None
    verb, _ = _verb_of(call[1:])
    if harms(call[1:]) or (verb and verb[0] not in _LABEL_VERBS and any(w in _PLACES or w.endswith(',') for w in verb)):
        return None
    return None if REFUSED is not None and REFUSED(call[1:]) else words


# the commands that take no phone: they are about the machine, the account, its apps or a file (Go's nextstep.AboutNoPhone, the same words).
# `run show` is not among them: without a run's name it shows the last run of the phone of the call
ABOUT_NO_PHONE = frozenset(('app', 'artifacts', 'compare', 'connect', 'context', 'device claim', 'device list', 'device types', 'help', 'login', 'mcp',
                            'record analyze', 'run list', 'serve', 'setup', 'team', 'token', 'update', 'version', 'view', 'doctor', 'gc', 'limits', 'usage'))


class Step:
    """A next step, as Go's nextstep.Step: a command as a list of words, a hint for a person, and further commands that are a way on too.
    Step('wait', label, hint='it comes late', ways=[Step('look')]); Step(hint='ask the administrator') when no command does it. The words are
    quoted here and nowhere else, and settled() puts the phone's name in: the hint names no command, as nothing would put the phone in it."""

    __slots__ = ('commands', 'hint')

    def __init__(self, *words: object, hint: str = '', ways: Iterable['Step'] = (), program: str = 'frostline') -> None:
        self.commands = [[program, *map(str, words)]] if words else []
        hints = [hint]
        for way in ways:
            self.commands += way.commands
            hints.append(way.hint)
        self.hint = '; '.join(h for h in hints if h)

    def said(self, device: str | None = None) -> Said:
        """the step in the answer to a call that named DEVICE: next (one command that runs as it stands), hint, or; without what it has not"""
        lines: list[str] = list(dict.fromkeys(Command(' '.join(map(shell_word, on_phone(c, device)))) for c in self.commands))
        said: Said = {}
        if lines:
            said['next'] = lines[0]
        if self.hint:
            said['hint'] = self.hint
        if lines[1:]:
            said['or'] = lines[1:]
        return said


def see_screen(hint: str = '') -> Step:
    """a picture of the screen, for one whose labels do not say enough (Go's observe.SeeScreen). It goes into the caller's own folder: a fixed
    path under /tmp may be another account's, and a script is not shown a path of the machine"""
    return Step('look', '--out', 'frostline-screen.png', hint=hint)


def update_step(why: str = '') -> Step:
    """`frostline update` (Go's nextstep.Update). It changes the machine for everybody on it, so its words always say who decides it"""
    return Step('update', hint='; '.join(filter(None, (why, 'a person decides this'))))


def start_again(how: str = '', why: str = 'only a new start changes this') -> Step:
    """for what only a new start changes (Go's nextstep.StartAgain). It never names the command that ends the phone: no answer knows who started
    it, and somebody may be at work on it. HOW: the words after `start the app again`"""
    return Step('status', hint=f'{why}: take the device down if you started it, then start the app again' + (how and ' ' + how))


def step_of(answer: Mapping[str, Any]) -> Step | None:
    """the next step that ANSWER, another process's or a stored one, holds as text, as a Step again. A line that is no command by itself, or that
    the parser refuses, is words for a person; None when it names no way on"""
    step = Step(hint=str(answer.get('hint') or ''))
    for line in filter(None, (answer.get('next'), *(answer.get('or') or ()))):
        command, _, remark = str(line).partition('   (')   # in_a_line's form
        if words := command_words(command):
            step.commands.append(words)
            line = remark.removesuffix(')')
        step.hint = '; '.join(filter(None, (step.hint, str(line))))
    return step if step.commands or step.hint else None


def failure_fields(step: Step, device: str | None) -> dict[str, Any]:
    """STEP as the session's record holds it after a failed launch: failure_next (which `status` says), failure_hint, failure_or"""
    return {'failure_' + key: value for key, value in step.said(device).items()}


def failure_step(record: Mapping[str, Any]) -> Step | None:
    """failure_fields read back; None when the record names no way on"""
    return step_of({key: record.get('failure_' + key) for key in ('next', 'hint', 'or')})


def in_a_line(said: Said) -> str:
    """a next step as one line for a person, where an answer has one field for it (a check's `fix`): the command, then the words"""
    command, hint = said.get('next', ''), said.get('hint', '')
    return f'{command}   ({hint})' if command and hint else command or hint


def about_no_phone(words: list[str]) -> bool:
    """whether a command, its words after `frostline`, takes no phone"""
    return not words or words[0] in ABOUT_NO_PHONE or ' '.join(words[:2]) in ABOUT_NO_PHONE or '--help' in words or '-h' in words


def on_phone(command: list[str], device: str | None) -> list[str]:
    """COMMAND with the phone's name behind `frostline`, where it is about a phone and names none itself"""
    if not device or device == 'solo' or command[0] != 'frostline':   # solo is how an answer names the session without a name
        return command
    verb, names = _verb_of(command[1:])
    if names or about_no_phone(verb) or (device == 'auto' and verb[0] != 'up'):
        return command
    return ['frostline', '--device', device, *command[1:]]


def _verb_of(words: list[Any]) -> tuple[list[Any], bool]:
    """a call from its verb on, without the options before it, and whether those or its own name the phone"""
    options = words[:words.index('--')] if '--' in words else words
    names, i = '--device' in options or '--solo' in options, 0
    while i < len(words):
        if words[i] in ('--context', '--session', '--device'):
            i += 1   # an option with its value
        elif not str(words[i]).startswith('-'):
            return words[i:], names
        i += 1
    return [], names


def settled(answer: Any, device: str | None = None) -> Any:   # noqa: ANN401 - whatever an answer holds
    """ANSWER with each Step under `next`, in it and in the objects and lists it holds, written for the phone its call named. The one gate of a
    finished answer: a text under `next` that no Step wrote is read here, and stays only where it is one command that runs (else it is a hint)"""
    if isinstance(answer, dict):
        step = answer.get('next')
        if isinstance(step, str) and not isinstance(step, Command) and (answer.get('ok') is False or step.startswith('frostline ')):
            step = step_of(answer)
            answer.pop('next')
        # next_options: 0.2.0's name for `or`, in the four refusals that had it (a full box, a home that is not ready in time, a launch that ended
        # early, a kit that differs from its manifest). It stands beside `or` for ONE release, so that a script of 0.2.0 goes on; the version
        # after that one has it no more. docs/agents.md says so to whoever reads it; no new refusal gets it (tests/test_next_gate.py)
        if isinstance(options := answer.get('next_options'), Step):
            answer['next_options'] = commands_of(options.said(device))
        if isinstance(step, Step):
            for key in ('next', 'hint', 'or'):
                answer.pop(key, None)
            answer.update(step.said(device))
        for value in list(answer.values()):
            settled(value, device)
    elif isinstance(answer, list):
        for value in answer:
            if isinstance(value, (dict, list)):
                settled(value, device)
    return answer


def commands_of(said: Mapping[str, Any]) -> list[str]:
    """every command of an answer's next step, the first way on first"""
    return [*filter(None, (said.get('next'), *(said.get('or') or ())))]


def renamed(answer: Any, old: str, new: str) -> Any:   # noqa: ANN401 - whatever an answer holds
    """ANSWER with NEW for OLD in every text of it: the caller's own path for the private one that a step of the core worked on"""
    if isinstance(answer, Command):
        return answer.renamed(old, new)
    if isinstance(answer, str):
        return answer.replace(old, new)
    if isinstance(answer, list):
        return [renamed(v, old, new) for v in answer]
    if isinstance(answer, dict):
        return {k: renamed(v, old, new) for k, v in answer.items()}
    return answer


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


def runtime_words(s: Mapping[str, Any]) -> tuple[str, ...]:
    """--runtime 27.2 where session S runs another iOS than the default one, else nothing: an `up` of its app without it starts the default
    iOS. As RuntimeWords in canon/go/domain/lifecycle/runtime.go."""
    key = next((w[8:] for w in str(s.get('variant') or '').split('+') if w.startswith('runtime.')), '')
    version = re.match(r'ios-([0-9]+(?:\.[0-9]+)+(?:-[a-z]+)?)-', key)
    return ('--runtime', version[1] if version else key) if key else ()


def _up_again(s: Mapping[str, Any], minutes: int | None = None, hint: str = '') -> Step:
    """the start of the app of an ended session, on the iOS it ran"""
    if not (name := _app_name(s)):
        return Step('app', 'list', hint=hint or 'up starts one of these names')
    return Step('up', name, *runtime_words(s), *(('--minutes', minutes) if minutes else ()), hint=hint)


def no_session(s, alive, device=None, limit=None):
    """why no session answers: never started, stopped by down, ended by --minutes or after its app, failed, its supervisor died, or not ready yet"""
    if not s:
        return ('no app is running: nothing has been started on %s' % ('device %s' % device if device else 'this box'),
                {'why': 'never-started', 'next': Step('app', 'list', hint='up starts one of these names')})
    state, reason, app = s.get('state'), s.get('reason') or '', _app_name(s) or 'the app'
    last = {k: v for k, v in (('session', s.get('id')), ('app', _app_name(s) or None), ('state', state), ('reason', reason or None),
                              ('ended', _clock(s.get('ended'))), ('run', s.get('run'))) if v}
    extra = {'state': state, 'last_session': last}
    when = (' at %s' % last['ended']) if last.get('ended') else ''
    mins = int(round((s.get('app_seconds') or 0) / 60.0)) or None
    if state == 'ended' and reason == 'down':
        return ('no app is running: %s was stopped (down)%s' % (app, when),
                dict(extra, why='down', next=_up_again(s)))
    spare = bool(s.get('standby')) and not s['standby'].get('claimed_at')   # the pool's, and no app of the caller's ran on it
    if spare and (not alive or state in ('ended', 'failed')):
        return 'no app is running: the spare phone that was kept here for the next up has ended', dict(
            extra, why='standby', next=Step('app', 'list', hint='up starts one of these names'))
    if state == 'ended' and reason == 'app bound reached':
        return ('no app is running: the session of %s ended%s because its --minutes%s ran out'
                % (app, when, ' (%d)' % mins if mins else ''),
                dict(extra, why='minutes', next=_up_again(s, _longer(mins, limit), 'a longer session')))
    if state == 'ended' and reason == 'app exited' and s.get('app_exit'):
        import frostline_runs as FRU
        exit_ = s['app_exit']
        at = f" at {str(exit_['observed_at'])[11:19]} UTC" if FRU.seen_at(exit_) is not None else ''
        return (f'no app is running: {app} ended{at}{FRU.exit_words(exit_)}; {FRU.put_away_text(s)}',
                dict(extra, why='app-ended', app_exit=exit_, next=Step('autopsy', hint='it says why the app ended', ways=[_up_again(s)])))
    if state == 'failed':
        return ('no app is running: the launch of %s failed%s' % (app, ': ' + reason if reason else ''),
                dict(extra, why='launch-failed', next=Step('autopsy', hint='it explains the failure from the run record; then start the app again', ways=[_up_again(s)])))
    if state == 'ended':
        return ('no app is running: the session of %s ended%s%s' % (app, when, ' (%s)' % reason if reason else ''),
                dict(extra, why='ended', next=Step('autopsy', hint='it says why the session ended; then start the app again', ways=[_up_again(s)])))
    if not alive:
        return ('no app is running: the session of %s (state %s) lost its supervisor, so the launch crashed or was killed; '
                'its run record is %s' % (app, state, s.get('run')),
                dict(extra, why='supervisor-gone', next=_up_again(s, hint='the new start cleans up what is left of this one')))
    if spare:
        return 'no app is running: the phone here is a spare that the next up takes', dict(
            extra, why='standby', next=Step('app', 'list', hint='up starts one of these names'))
    if state == 'relaunching' and s.get('relaunch_abandoned'):
        return 'the device relaunch was abandoned; nothing is finishing it', dict(
            extra, why='relaunch-abandoned', next=Step('relaunch', hint='or take the device down if you started it'))
    if state != 'ready':   # its supervisor lives: the start or the relaunch goes on
        said = 'the device is relaunching' if state == 'relaunching' else f'the start of {app} is not done yet (state {state})'
        return said, dict(extra, why='relaunching' if state == 'relaunching' else 'starting',
                          next=Step('wait', '--for', 'ready', hint='then try again'))
    return 'the device was not ready a moment ago', dict(extra, next=Step('wait', '--for', 'ready', hint='then try again'))


def up_not_found_next(target: object, names: list[str]) -> Step:
    """DOGFOOD-3 F18: what to run after `up TARGET` found no such app. Derived from TARGET: the added app whose name is
    close to it, else the list (the old hint was the first app by name, whatever was asked for)."""
    import difflib
    if not names:
        return Step('app', 'add', '--help', hint='no apps are added yet: app add takes the path of a built .app')
    low = {n.lower(): n for n in names}
    close = difflib.get_close_matches(str(target).lower(), list(low), 1, 0.6)
    if close:
        n = low[close[0]]
        return Step('up', n, hint='the added app with the closest name')
    return Step('app', 'list', hint=f'the added apps; none is called {target}. An app built with flb is not added: flb run starts it')


def flow_no_app_next(flow_file: str, app: str | None = None, app_id: str | None = None) -> Step:
    """DOGFOOD-3 F10: a flow whose first device step found nothing running and that never ran launchApp. The hint names
    the flow's own app (--app, else its appId), never the app of an earlier session."""
    own = f': {app or app_id}' if app or app_id else ''
    return Step('test', 'flow', flow_file, *(('--app', app) if app else ()),
                hint=f'first add `- launchApp` as the first step of the file: a flow starts its own app{own}')


# DOGFOOD-3 F19: was `frostline update`, also on the newest kit
FLOW_UNSUPPORTED_NEXT = Step('test', 'flow', '--help', hint='the commands and keys this kit runs; the message lists the supported ones for this step')


def app_exited_next() -> Step:
    """the way on after an app that ended while its phone stayed up (Go's inputverbs.tapGoneNext)"""
    return Step('autopsy', hint='autopsy says why it exited, logs shows its last lines; then relaunch starts it again',
                ways=[Step('logs', '--native', '--tail', 40), Step('relaunch')])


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
                 'next': Step('autopsy', hint='the whole log; then relaunch starts the app again', ways=[Step('relaunch')])})
    return ('%s is not running: its process exited while the session stayed up (run record %s)' % (app, (s or {}).get('run')),
            {'why': 'app-exited', 'run': (s or {}).get('run'),
             'next': app_exited_next()})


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
                  'next': Step('doctor', hint='the full list. A rollback goes back to the previous kit, setup --derive makes the runtime again when the '
                                              'problem is there and not in the kit, and update --from TARBALL --force-derive installs this kit again',
                               ways=[Step('update', '--rollback'), Step('setup', '--derive')]),
                  'next_options': Step('setup', '--derive', ways=[Step('doctor')])})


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
        extra['next'] = Step('-R', 'a+rX', src, program='chmod', hint='the service user must be able to read it; then run it again') if src and words[0] in ('cp', 'rsync', 'tar') \
            else Step('doctor', hint='the service user could not read or write a path the helper needs: the message names it')
    elif 'no space left' in low:
        extra['next'] = Step('gc', '--dry-run', hint='what can be removed; then run it again')
    elif words[0] in ('mount', 'umount', 'frostline_mount.py') or 'mount' in low:
        extra['next'] = Step('device', 'list', hint='a device left over from a killed run can hold the mount: take that one down, then run it again')
    else:
        extra['next'] = Step('doctor', hint='it checks the host tools this helper needs; run it again after fixing what it names')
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
        return ('permission denied (%s runs as %s)' % (cmd, me), {'why': 'permission', 'user': me, 'next': Step('doctor')})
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
        nxt = Step(hint=f"run it through the installed command: Frostline's state belongs to the service user {service_user}, and a direct call as {me} cannot write it")
    elif in_state:
        nxt = Step('doctor', hint='the state directory has a file the service user cannot use: it lists it')
    elif st is not None and probe == path:
        nxt = Step('a+rX', path, program='chmod', hint='or copy it under /var/tmp; then repeat the call')
    else:
        nxt = Step(hint=f'repeat the call with a folder {me} can write, for example /var/tmp/out')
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
        nxt = Step('wait', '--still', '--timeout', 60, hint='the app is drawing: wait, then look')
    elif slow or name in ('app-main', 'app-spawn'):
        nxt = Step('wait', '--for', 'first-ui', '--timeout', 300, hint='it is still starting: wait')
    else:
        nxt = Step('status', hint='the state and the stage; wait goes on waiting', ways=[Step('wait', '--for', 'first-ui', '--timeout', 300)])
    others = Step('down', ways=[Step('autopsy')])   # (this launch is the caller's own: `up` started it and waited for it)
    nxt = Step(*nxt.commands[0][1:], hint=nxt.hint + '. down stops this launch, autopsy says more if it never gets there',
               ways=[*(Step(*way[1:]) for way in nxt.commands[1:]), others])
    return (msg, {'stage': name, 'stage_age_s': age, 'shared_cache_state': cache_state, 'session_state': state, 'next': nxt, 'next_options': others})


# `frostline _prewarm` says this on its error output while it waits for a person's phone; setup passes the line on (frostline_setup.overheard)
OWN_PHONE_FIRST = 'your own phone (%s) started first'

# A runner step that refuses before iOS starts (result.json `steps`): what it means, and what to run (dogfood 12-14: a launch that
# ended in 2.5 s was reported as "home not ready within 300 s ... Reached: cleanup-done").
PREP_STEP_WORDS = {'runtime-before': ('the installed iOS runtime does not match its manifest, so every launch is refused before iOS '
                                      'starts', Step('doctor', hint='its "runtime tree" row says how to put it right'))}


HELD_5353 = re.compile(r'UDP/5353 still held by this user:(?:[^\n]*?users:\(\("([\w.-]{1,40})",pid=(\d+))?')


def bonjour_port_held(detail: str) -> tuple[str, Step] | None:
    """runner/run.sh refuses a device without a name while a program of this user holds Bonjour's port, as the packager of a JavaScript app
    may by default. -> (what happened, the way on); None for any other end. The first words are the constant held5353 in Go."""
    if not (held := HELD_5353.search(detail)):
        return None
    who = f'{held[1]} (pid {held[2]})' if held[2] else 'a program'
    return (f"UDP/5353 still held by this user: {who} has Bonjour's port, and a device without a name needs it for itself",
            Step(hint='type the same line again with --device NAME: such a device starts beside it. Or end that program first, or start it '
                      'without Bonjour (the packager of a JavaScript app has a switch for it)'))


def variant_unknown(unknown: list[str], known: Iterable[str], saved_for: str | None = None) -> tuple[str, dict]:
    """--variant words that no launcher of this kit takes: which, a near one, all there are, and the way on"""
    import difflib
    words = sorted(known)
    near = [n[0] for w in unknown if (n := difflib.get_close_matches(w, words, 1, 0.7))]
    msg = f"this kit has no --variant word {', '.join(repr(w[:60]) for w in unknown[:5])}"
    msg += f" (did you mean {', '.join(near)}?)" if near else ''
    nxt = Step(hint='the same command with --variant and words of that list (WORD+WORD), or without --variant')
    if saved_for:
        msg += '; it comes from the settings saved for this app at an earlier start'
        nxt = Step('up', saved_for, '--no-recipe', hint='a --variant of your own replaces the saved one')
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
    words, nxt = PREP_STEP_WORDS.get(step or '', (None, Step('autopsy', hint='what went wrong')))
    why = words or reason or ('its step %s failed' % step if step else error) or 'no reason was recorded'
    return ('the launch ended before the home screen: %s' % why, {'why': 'ended-early', 'step': step, 'next':
            Step(*nxt.commands[0][1:], hint=nxt.hint + "; logs --launcher has the launch's own lines", ways=[Step('logs', '--launcher')]),
            'next_options': Step('logs', '--launcher')})


# ------------------------------------------------------------------ tooling round 8: the line that says why, in the error

LOADER_HINTS = (   # what the loader says -> what to do about it, for a person
    ('code signature invalid', 'the app copy is damaged or was changed after it was signed: export the build again and add it '
                               'with app add --force (a file longer or shorter than its signature never loads)'),
    ('image not found', 'the build lacks a library it links: add the complete .app from Build/Products'),
    ('no such file', 'the build lacks a library it links: add the complete .app from Build/Products'),
    ('Symbol not found', 'the build expects a newer or different SDK than this runtime: `version` names the runtime; build against that SDK'),
    ('incompatible platform', 'this is not an arm64 iOS simulator build: xcodebuild -sdk iphonesimulator -arch arm64'),
)


def own_check_text(own: str) -> str:
    """in words that Frostline's own check of the files a phone starts from ended a start; OWN is what the check found"""
    return 'Frostline ended it: its own check of the files a phone starts from failed: ' + own


def own_check_ended(s: dict) -> dict:
    """what `up` answers beside the words when Frostline's own check of the files a phone starts from ended the start; {} for any other"""
    return {'why': 'own-check', 'own_check': s['own_check'],
            # this `up` started the phone, so its step may end it (as loader_says)
            'next': Step('down', hint='then give the same command again; if it ends so again, doctor looks at the files',
                         ways=[Step('doctor')])} if s.get('own_check') else {}


def loader_line(text, cap=520):
    """the loader's own words when an app dies before its first screen: dyld's first complaint in the app's stderr (the line and
    its indented continuation lines, joined), cut to CAP with the reason in parentheses kept. -> (line, hint) or (None, None).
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
        hint = next((n for k, n in LOADER_HINTS if k.lower() in whole.lower()), None)
        if len(whole) > cap:
            # keep the head (what failed to load) and the reason in parentheses that names why (the middle is search paths)
            why = None
            for k, _n in LOADER_HINTS:
                j = whole.lower().find(k.lower())
                if j >= 0:
                    a = whole.rfind('(', 0, j)
                    b = whole.find(')', j)
                    why = whole[a if a >= 0 else j:(b + 1) if b >= 0 else j + 160][:200]
                    break
            head = whole[:cap - (len(why) + 5 if why else 4)]
            whole = '%s ... %s' % (head, why) if why else head + ' ...'
        return 'dyld: ' + whole, hint
    return None, None


KIT_ROW = 'frostline-kit-row refused: '   # runtime/arm-genuine-ca/cached_images.h fl_cached_refuse writes it, monitor.py marks it


def kit_row_line(text: str | None) -> tuple[str | None, str | None]:
    """The first check of the display host that one of this kit's rows refused, on an iOS build whose frameworks lie only in Apple's library cache.
    -> (line, next) or (None, None). It is the kit's own fault, and no start of that iOS on it draws a picture."""
    for line in (text or '').splitlines():
        if KIT_ROW in line:
            return ("this kit has a wrong entry for this iOS, so it stopped before it drew anything: " + line.split(KIT_ROW, 1)[1].strip()[:400],
                    'take the device down and give the same command without --runtime: the iOS that Frostline starts by itself is not touched by '
                    'this. Please report the line; a later kit mends it')
    return None, None


def no_first_ui(s: dict, said: str | None) -> str:
    """Why the session S has no first picture. SAID: the loader's own words when the app is gone, the kit's (kit_row_line) while it runs."""
    if s.get('app_exited_before_ui'):
        own = own_check_text(s['own_check']) if s.get('own_check') else None
        words = (own, 'runner: ' + s['runner_error'] if s.get('runner_error') else None, said)   # nothing the app says explains the first
        return ': '.join(('app exited before first UI', *filter(None, words)))
    return 'no first UI: ' + said if said else f"no first UI within {s['ui_timeout']:.0f} s"


def loader_says(s: dict) -> dict[str, Any]:
    """What `up` answers of the line that said why, and what to do: the loader's when the app is gone, else the kit's (the message has that line).
    This `up` started the phone, so its step may end it."""
    if not s.get('app_exited_before_ui'):
        return {'why': 'kit', 'next': Step('down', hint=s['loader_next'])}
    return {'why': 'loader', 'loader': s['loader_line'], 'next': Step('down', hint=s['loader_next'] + '; then start the app again')}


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


def without_private_files(answer: dict[str, Any], typed: Iterable[str] = (), **reads: Any) -> list[str]:   # noqa: ANN401 - caller_readable's own
    """takes the commands out of ANSWER that name a file this account cannot read: they do not run as they stand, and words in place of the path
    make no command. -> those paths"""
    hidden, kept = [], []
    for command in commands_of(answer):
        more = caller_readable(command, typed=typed, **reads)[1]
        hidden += more
        kept += [] if more else [command]
    if hidden:
        for key in ('next', 'or'):
            answer.pop(key, None)
        if kept:
            answer['next'] = kept[0]
        if kept[1:]:
            answer['or'] = kept[1:]
        if isinstance(options := answer.get('next_options'), list):
            answer['next_options'] = [o for o in options if o in kept]
        if not kept and not answer.get('hint'):
            answer['hint'] = 'the way on needs a file that only the administrator can read'
    return hidden


def no_touch(s: dict) -> dict:
    """why a start failed whose app shows its picture and hears no touch, and what helps (frostline_runs.deaf_app); {} for any other"""
    return {'why': 'no-touch', 'next': Step('relaunch', hint='a new start of the app asks again')} if s.get('touch_refused') else {}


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
    if getattr(exc, 'unreachable', False):   # frostline-core gave no answer: too busy, or not running. Asked again it mostly answers
        slow = isinstance(getattr(exc.__cause__, '__cause__', None), TimeoutError)
        said = ('did not answer in time. It runs: a machine or a disk with much to do makes it slow' if slow else
                'took no call: it is starting again, it has too much to do, or it has stopped')
        return f"frostline {cmd or 'command'} stopped, because frostline-core, the service that keeps your devices, {said} ({what})", {
            'internal': kind, 'next': Step('status', hint='when it answers, type the same line again; when it does not, doctor says why', ways=[Step('doctor')])}
    message = ('frostline %s hit an internal error (%s). This is a Frostline fault, not your input: nothing else was changed by it' % (
        cmd or 'command', what))
    return message, {'internal': kind, 'next': Step('report', '--out', '/tmp', hint='one file to attach; then repeat the call without the newest option if you can')}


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
        self.extra = {'next': Step(hint='fix the YAML at the line the message names, then run the flow again')}


class FlowHeaderMissing(FlowSpecError):
    """a flow without its `appId:` + `---` header: the check cannot say which app it tests. `fix` is the exact text to add
    """
    kind = 'flow-header-missing'

    def __init__(self, name: str, bundle: str | None) -> None:
        shown = bundle or '<bundle id>'
        super().__init__(f'{name} has no header: a flow starts with appId: {bundle or "<bundle id of the app>"} and a --- line, '
                         'then its steps')
        self.fix = f'appId: {shown}\n---\n'
        lines = f'add these two lines at the top of {name}: appId: {shown}, then ---'
        self.extra = {'fix': self.fix, 'next': Step(hint=lines) if bundle else Step('app', 'list', hint=f'it lists the bundle ids; {lines}')}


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
    if not fixed.keys() & {'next', 'hint'}:
        fixed.update(Step('report', '--out', '/tmp', hint='one file to attach to a bug report').said())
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
