"""CLI surface helpers for agents (tooling lane, TOOLING-GAP-AUDIT row 14): verb aliases, "did you mean" for guessed
verbs and flags, the --minutes value, and the machine-readable `frostline help --json`.

Why: in 7 days of agent traces 103 usage refusals named nothing to do next. The guessed verbs were ps, list, location, ui,
tap-text and version; the guessed flags --exact, --ms, --text, --focus, --out, --session and `update --json`; `--minutes`
other than 10/23/60 was refused 14 times. Everything here is pure (no device, no state), so the unit tests cover it."""
import argparse
import os
import difflib
import re
from collections.abc import Callable
from typing import Any

# L4-0183: the `up` readiness budget. `--timeout` (default 240) is the whole-launch host budget and `--ui-timeout`
# (default 300) is the first-screen wait. The supervisor decides a launch that never shows a first screen at ui_timeout
# (state -> ready with ui=false), so the CLI budget must reach at least ui_timeout, or a larger --ui-timeout is silently
# cut short by the --timeout default (MEASURED canon4.33 build stream: `frostline up Authenticator --ui-timeout 300`
# returned "home not ready within 240 s" at 240 s while the session kept booting in state "launching").
DEFAULT_UP_TIMEOUT = 240.0
DEFAULT_UI_TIMEOUT = 300.0


APP_ARG_URL_ERROR = 'pass URLs with userinfo, a query or a fragment via --secrets and --secret-arg'
_APP_ARG_URL = re.compile(r'(?:^|=)[a-z][a-z0-9+.-]*://([^/?#]*)([^\s]*)', re.IGNORECASE)


def app_arg_exposes_url(value: str) -> bool:
    url = _APP_ARG_URL.search(value)
    return bool(url and ('@' in url[1] or '?' in url[2] or '#' in url[2]))


def argv_exposes_app_url(rest: list[str]) -> bool:
    for index, word in enumerate(rest):
        if word == '--':
            break
        option, eq, value = word.partition('=')
        if option.startswith('--app-a') and '--app-arg'.startswith(option):
            if not eq and index + 1 < len(rest):
                value = rest[index + 1]
            if app_arg_exposes_url(value):
                return True
    return False


def up_readiness_budget(timeout: str | int | float | None, ui_timeout: str | int | float | None) -> float:
    """The host seconds `frostline up` waits for 'ready' given the raw flag values (None = the default)."""
    t = DEFAULT_UP_TIMEOUT if timeout is None else float(timeout)
    u = DEFAULT_UI_TIMEOUT if ui_timeout is None else float(ui_timeout)
    return max(t, u)


def budget_args(p: argparse.ArgumentParser) -> None:
    """lab 4 L4-0100"""
    p.add_argument('--cpus', help='CPU budget: auto (devices: a fair block of the host CPUs; live devices are re-split), share '
                   '(shared CPUs, pools sized to the fair share), all, a list like 0-2,5, or a count N (N dedicated CPUs, never '
                   're-split: use it for motion and timing reviews). The JSON states the budget as app_cpus')
    p.add_argument('--slots', type=int, choices=range(1, 65), metavar='N',
                   help='with --cpus auto: split the host into at least N blocks (default: live devices + 1; FROSTLINE_DEVICE_SLOTS)')


# A guessed verb that means exactly one existing verb and takes the same arguments runs as that verb.
# Only verbs the installed client hands over untouched are aliased (it stages paths for add, up, screenshot, ...).
ALIASES = {'list': 'apps', 'ls': 'apps', 'ui': 'ui-tree', 'tree': 'ui-tree', 'log': 'logs', 'stop': 'down'}

# A guessed verb with no one-to-one verb: the line to run instead.
VERB_HINTS = {
    'tap-text': 'frostline tap --text TEXT   (a ui-tree label first, else OCR)',
    'location': 'there is no location verb: the location is set at launch: frostline up NAME --location LAT,LON   (frostline up --help)',
    'launch': 'frostline up NAME', 'start': 'frostline up NAME', 'open': 'frostline up NAME', 'boot': 'frostline up NAME',
    'install': 'frostline add PATH.app', 'uninstall': 'frostline remove NAME',
    'kill': 'frostline down', 'shutdown': 'frostline down', 'quit': 'frostline down',
    'shot': 'frostline screenshot [PATH]', 'snap': 'frostline screenshot [PATH]',
    'press': 'frostline key NAME   (or: frostline tap X Y)', 'click': 'frostline tap X Y   (or: frostline tap-label TEXT)',
    'scroll': 'frostline swipe X1 Y1 X2 Y2 [MS]', 'input': 'frostline type TEXT', 'text': 'frostline type TEXT',
    'info': 'frostline status', 'state': 'frostline status', 'sessions': 'frostline devices',
    'reload': 'frostline restart-app   (JS reload; native: frostline relaunch)', 'restart': 'frostline relaunch',
    'upgrade': 'frostline update', 'check': 'frostline doctor', 'diagnose': 'frostline doctor',
}

# (verb or '*', flag) -> what to pass instead. Checked before the spelling match.
FLAG_HINTS = {
    ('tap', '--ms'): 'frostline tap X Y --hold MS   (press length; app time)',
    ('swipe', '--ms'): 'frostline swipe X1 Y1 X2 Y2 MS   (or --duration MS; app time)',
    ('wait-stable', '--ms'): 'frostline wait-stable MS   (MS is positional)',
    ('*', '--ms'): 'durations are positional MS or a named option: see frostline %(verb)s --help',
    ('*', '--focus'): 'there is no --focus: tap the field, then type: frostline tap-label LABEL && frostline type TEXT',
    ('screenshot', '--out'): 'frostline screenshot PATH   (the path is positional; - = PNG on stdout)',
    ('screenshot', '--output'): 'frostline screenshot PATH   (the path is positional; - = PNG on stdout)',
    ('record', '--out'): 'frostline record DIR --seconds N   (the folder is positional)',
    ('record', '--output'): 'frostline record DIR --seconds N   (the folder is positional)',
    ('motion', '--out'): 'frostline motion stop DIR   (the folder is positional)',
    ('flow', '--out'): 'frostline flow FILE --output DIR',
    ('*', '--session'): 'sessions are named by device: frostline --device NAME %(verb)s ...   (frostline devices lists them)',
    ('*', '--text'): 'frostline tap --text TEXT   (or: frostline tap-label TEXT; frostline type TEXT types)',
    ('status', '--clear-state'): '--clear-state belongs to up, relaunch and test: frostline relaunch --clear-state',
    ('down', '--clear-state'): '--clear-state belongs to up, relaunch and test: frostline data clear NAME erases saved data',
}

MINUTES_MAX = 1440
MINUTES_WHY = ('--minutes takes a whole number of wall-clock minutes from 1 to %d (24 h); the session ends then. '
               'At --time-scale N that is minutes/N of app time: at scale 8, 60 wall minutes are 7.5 app minutes' % MINUTES_MAX)


# tooling r8: until the fix for the per-device DNS daemon (#793) is in the kit, a session of 61..1439 minutes fails at start
# ("actual private DNS-SD socket startup failed"): its daemon takes --seconds 1..3620 or 86420 only. The limit is read from
# the kit's own daemon script, so the text and the refusal go away with the kit that fixes it, with no change here.
SESSION_OLD_RANGE = 'range(1, 3621)'
_SESSION_LIMIT = {}


def session_limit(stack):
    """{'max': 60, 'also': [1440], 'why': ...} while this kit's DNS daemon refuses longer sessions, else None. STACK = the
    kit's stack folder (CFG.stack): the script is KIT/frostline/runtime/arm-dnssd/serve.py (in a checkout: runtime/...)."""
    key = str(stack)
    if key not in _SESSION_LIMIT:
        out = None
        base = os.path.dirname(key.rstrip('/'))
        for cand in (os.path.join(base, 'frostline/runtime/arm-dnssd/serve.py'),
                     os.path.join(os.path.dirname(base), 'runtime/arm-dnssd/serve.py')):
            try:
                with open(cand, encoding='utf-8', errors='replace') as f:
                    text = f.read(200000)
            except OSError:
                continue
            if "'--seconds'" in text and SESSION_OLD_RANGE in text:
                out = {'max': 60, 'also': [MINUTES_MAX],
                       'why': 'on this kit a session of 61 to %d minutes fails at start: the per-device DNS daemon takes up to 60 '
                              'minutes, or exactly %d (24 h). A later kit lifts this (frostline update)' % (MINUTES_MAX - 1, MINUTES_MAX)}
            break
        _SESSION_LIMIT[key] = out
    return _SESSION_LIMIT[key]


def session_minutes_refusal(value, limit):
    """(message, next minutes) when --minutes VALUE cannot start on this kit, else None"""
    if not limit or value <= limit['max'] or value in limit['also']:
        return None
    return ('--minutes %d cannot start on this kit: %s' % (value, limit['why']), limit['max'] if value < 6 * 60 else limit['also'][0])


def minutes(value):
    """argparse type of --minutes: any whole number of minutes (it was the enum 10/23/60: 14 refusals in 13 sessions)"""
    try:
        v = int(str(value).strip())
    except ValueError:
        raise argparse.ArgumentTypeError('%r is not a whole number. %s' % (value, MINUTES_WHY))
    if not 1 <= v <= MINUTES_MAX:
        raise argparse.ArgumentTypeError('%d is outside 1..%d. %s' % (v, MINUTES_MAX, MINUTES_WHY))
    return v


def canonical(argv):
    """the first word through ALIASES (`frostline list` = `frostline apps`); everything else untouched"""
    if argv and argv[0] in ALIASES:
        return [ALIASES[argv[0]]] + list(argv[1:])
    return list(argv)


def help_requested(argv):
    """-h / --help / --help-all anywhere before `--`: help wins over positionals (`add --help` was read as a path)"""
    for x in argv:
        if x == '--':
            return False
        if x in ('-h', '--help', '--help-all'):
            return True
    return False


def _sub(p):
    return next((a for a in p._actions if isinstance(a, argparse._SubParsersAction)), None)


def public_verbs(p):
    sub = _sub(p)
    if sub is None:
        return {}
    shown = {ca.dest: ca.help for ca in sub._choices_actions if ca.help is not argparse.SUPPRESS}
    return {n: sp for n, sp in sub.choices.items() if not n.startswith('_') and (n in shown or all(ca.dest != n for ca in sub._choices_actions))}


def _flags(sp, hidden=False):
    return [s for a in sp._actions for s in a.option_strings if (hidden or a.help is not argparse.SUPPRESS) and s.startswith('--')]


def suggest_verb(p, word):
    """(message, next) for an unknown verb, or None"""
    if word in VERB_HINTS:
        hint = VERB_HINTS[word]
        return ('no verb %r' % word, hint)
    verbs = sorted(list(public_verbs(p)) + list(EXTRA_VERBS))
    close = difflib.get_close_matches(word, verbs, n=3, cutoff=0.6)
    if close:
        return ('no verb %r; did you mean %s?' % (word, ' or '.join(close)), 'frostline %s --help' % close[0])
    return ('no verb %r' % word, 'frostline help   (every verb; frostline help --json for agents)')


def suggest_flags(p, verb, unknown):
    """did-you-mean lines for unknown options of VERB: [{flag, hint}]"""
    verbs = public_verbs(p)
    sp = verbs.get(verb)
    own = _flags(sp) if sp is not None else []
    out = []
    for raw in unknown:
        flag = raw.split('=', 1)[0]
        if not flag.startswith('-') or flag in [o['flag'] for o in out]:
            continue
        hint = FLAG_HINTS.get((verb, flag)) or FLAG_HINTS.get(('*', flag))
        if hint:
            hint = hint % {'verb': verb or 'VERB'} if '%(verb)s' in hint else hint
        else:
            close = difflib.get_close_matches(flag, _flags(sp, hidden=True) if sp is not None else [], n=2, cutoff=0.6)
            if close:
                hint = 'did you mean %s?' % ' or '.join(close)
            else:
                owners = sorted(n for n, x in verbs.items() if flag in _flags(x))
                if owners:
                    hint = '%s is an option of: %s' % (flag, ', '.join(owners[:6]))
                elif sp is not None:
                    hint = '%s has no %s; its options: %s' % (verb, flag, ' '.join(own) or '(none)')
        if hint:
            out.append({'flag': flag, 'hint': hint})
    return out


def usage_extra(p, argv, message):
    """extra fields for a usage error: {'did_you_mean': [...], 'next': '...', 'message': better text}. Never raises."""
    try:
        verb = next((x for x in argv if not x.startswith('-')), None)
        if 'invalid choice' in message and message.startswith('argument cmd:'):
            word = message.split("'")[1] if "'" in message else verb
            msg, nxt = suggest_verb(p, word)
            return {'message': msg, 'next': nxt}
        if message.startswith('unrecognized arguments:'):
            unknown = [x for x in message.split(':', 1)[1].split() if x.startswith('-')]
            hints = suggest_flags(p, verb, unknown)
            if hints:
                return {'did_you_mean': hints, 'next': hints[0]['hint'],
                        'message': '%s: %s' % (message, '; '.join(h['hint'] for h in hints))}
            return {'next': 'frostline %s --help' % verb if verb in public_verbs(p) else 'frostline help'}
        if message == 'the following arguments are required: cmd':
            return {'message': 'no verb given', 'next': 'frostline help   (every verb; frostline help --json for agents)'}
    except Exception:   # noqa: BLE001 - a hint must never replace the usage error itself
        pass
    return {}


# ---------------------------------------------------------------------------------------------------- help --json

# verbs handled before the argparse parser (their own programs); listed so an agent sees the whole surface
EXTRA_VERBS = {
    'setup': 'the iOS runtime, once: frostline setup [--status|--verify|--derive]   (frostline setup --help)',
    'update': 'move to a fixed kit in one command, or roll back   (frostline update --help)',
    'exec': 'run a command-line tool headless inside the device   (frostline exec --help)',
    'mcp': 'the tools over MCP stdio   (frostline mcp --connect prints the line for Claude Code)',
    'view': 'watch and touch the devices in a browser',
    'skill': 'the agent cheat sheet (docs/agent/SKILL.md); --install for Claude Code',
    'client': 'the laptop client in one command: frostline client prints it, --script is the installer   (no repo checkout)',
    'version': 'the kit version and source offer (also --version)',
}

# tooling lane r3: an example for every verb. A verb whose parser carries its own examples keeps them; the rest get these
# (`frostline VERB --help` and `help --json`). test_surface.py parses every one with the CLI's own parser.
EXAMPLES = {
    'help': ['frostline help up', 'frostline help --all', 'frostline help --json', 'frostline help time', 'frostline help first-hour'],
    'test': ['frostline test path/to/test-products --list', 'frostline test path/to/test-products --junit out.xml'],
    'selftest': ['frostline selftest --json'],
    'snapshot': ['frostline snapshot', 'frostline snapshot save NAME APP', 'frostline snapshot save NAME APP --force   (replace)',
                 'frostline snapshot list   (yours, and your quota)', 'frostline snapshot rm NAME',
                 'frostline --device TARGET snapshot restore NAME', 'frostline --device TARGET up --from NAME'],
    'status': ['frostline status --json'],
    'control': ['frostline control status', 'frostline control take', 'frostline control give'],
    'devices': ['frostline devices', 'frostline devices types', 'frostline --device d2 up MyApp'],
    'audio': ['frostline audio --window 0.5 --per-window', 'frostline audio --out sound.wav'],
    'ocr': ['frostline ocr --json', 'frostline ocr --text "Continue" --contains'],
    'double-tap': ['frostline double-tap 201 437'],
    'pinch': ['frostline pinch 201 437 1.5', 'frostline pinch 201 437 0.5 800'],
    'multitouch': ['frostline multitouch paths.json'],
    'wait-stable': ['frostline wait-stable 500 --timeout 15', 'frostline wait-stable 500 --or-after 5',
                    'frostline wait-stable 500 --ignore 0,100,402,300'],
    'wait-home': ['frostline wait-home --timeout 60'],
    'back': ['frostline back', 'frostline back --expect-visible "Home"'],
    'restart-app': ['frostline restart-app'],
    'relaunch': ['frostline relaunch', 'frostline relaunch --clear-state'],
    'ls-prep': ['frostline ls-prep MyApp'],
    'setup': ['frostline setup --status --json', 'frostline setup --derive --xctest-platform /var/tmp/Xcode.app'],
    'update': ['frostline update --list', 'frostline update --from ./frostline-kit.tar --sha256 HEX', 'frostline update --rollback'],
    'exec': ['frostline exec --check', 'frostline exec /usr/bin/defaults read -g AppleLanguages'],
    'mcp': ['frostline mcp --connect', 'claude mcp add frostline -- ssh USER@BOX frostline mcp'],
    'view': ['frostline view', 'frostline view --new-token'],
    'skill': ['frostline skill', 'frostline skill --install'],
    'client': ['frostline client', 'ssh you@box frostline client --script | sh -s ssh://you@box'],
    'version': ['frostline --version'],
}

# The release a verb or flag first shipped in, for the ones added from 4.37.5 on: `help --json` carries it as `since`, and
# the agent docs mark the same verbs. An agent on an older kit sees from `frostline --version` what it does not have yet.
# The first-hour path, kept once: `frostline help first-hour` prints it, it includes code-mode examples, and the agent
# docs show the same commands (tests/test_first_hour.py holds the three together). Each step: what it is for, the command,
# the MCP tool with arguments that fit its schema, and how to tell it worked.
FIRST_HOUR = [{'goal': 'check the machine',
  'cli': 'frostline doctor --host --json',
  'ok_when': 'ok is true; otherwise do what next says and run it again'},
 {'goal': 'add your build (once per build: .app, .zip or .tar.gz)',
  'cli': 'frostline add MyApp.app',
  'ok_when': 'the result names the app; frostline apps lists it'},
 {'goal': 'launch it',
  'cli': 'frostline up MyApp --minutes 60 --json',
  'ok_when': 'state is ready (it returns at the first screen); remaining_s in status says how long the session has left',
  'tool': 'execute',
  'arguments': {'script': 'console.log(d.up({app: "MyApp", minutes: 60}));'}},
 {'goal': 'see the screen',
  'cli': 'frostline look --json',
  'ok_when': 'verdict is ok and labels lists what is on screen; blank or unchanged says so',
  'tool': 'execute',
  'arguments': {'script': 'console.log(d.look({labels: 20}));'}},
 {'goal': 'act on a label',
  'cli': 'frostline tap-label "Sign in" --wait 5',
  'ok_when': 'ok is true; a missing label fails with what is visible instead',
  'tool': 'execute',
  'arguments': {'script': 'console.log(d.tap({label: "Sign in", wait: 5}));'}},
 {'goal': 'wait on a condition, never on a clock',
  'cli': 'frostline wait-for "Loading" --gone --timeout 20',
  'ok_when': 'ok is true before the timeout; error "expectation" = it stopped early for an error alert or a fail_if label '
             '(--fail-if "Error loading app"): read alerts',
  'tool': 'execute',
  'arguments': {'script': 'console.log(d.wait({label: "Loading", gone: true, timeout: 20}));'}},
 {'goal': 'check that the step did what you assumed',
  'cli': 'frostline expect --visible "Welcome" --step signed-in',
  'ok_when': 'ok is true; a failure (exit 16) names the step and says what is on screen instead',
  'tool': 'execute',
  'arguments': {'script': 'console.log(d.wait({label: "Welcome", timeout: 5}));'}},
 {'goal': 'measure: frame rate, memory, CPU',
  'cli': 'frostline stats --seconds 5 --json',
  'ok_when': 'the numbers are there; app_fps is null with a reason for apps that do not draw with Metal'},
 {'goal': 'record a clip',
  'cli': 'frostline record /tmp/take --seconds 5 --video --min-frames 1',
  'ok_when': 'the summary counts frames and names the video; still: true means nothing moved while it recorded'},
 {'goal': 'clean up',
  'cli': 'frostline down --all --wait',
  'ok_when': 'every device of yours is stopped and nothing is left over'},
 {'goal': 'afterwards: what the run was and how it ended',
  'cli': 'frostline run show --json',
  'ok_when': 'state is ended and end.cause is down; logs with run "last" has its lines'}]
# Before step 1, on a laptop (Mac or Linux): the client, so every step below runs from there with laptop paths (no ssh, no
# scp in your hands). `frostline client` on the box prints this line with your account and the box's name filled in.
FIRST_HOUR_LAPTOP = {'goal': 'from a laptop: install the client once (python3 + your ssh access; no repo checkout)',
                     'cli': 'ssh you@box frostline client --script | sh -s ssh://you@box',
                     'then': 'every step below runs on the laptop; add and up take a local .app (uploaded, resumable)'}
FIRST_HOUR_RULES = [
    'Wait on a condition (wait-for, find --wait, tap-label --wait, wait-stable, wait --for ...), never on a clock and never '
    'in a loop around ui-tree, status or a process list.',
    'Check, do not guess: put --expect-visible / --expect-gone / --expect-change / --expect-navigated on the action or run '
    'expect after it.',
    'Ask the command, not the files: status, ps, run show, logs --run last, doctor, gc --dry-run. Every failure has error, '
    'message and next (what to run next).',
]


def session_limit_line(limit):
    return 'Session length: --minutes 1 to %d, or exactly %s; %s.' % (limit['max'], ' or '.join(str(x) for x in limit['also']), limit['why'])


# React Native and Expo from a laptop. Read with `frostline help react-native`.
REACT_NATIVE = {'what': 'Develop a React Native / Expo app on a Frostline box from your laptop: the source and Metro stay on the laptop, the '
         'app runs on your device on the box, and nothing needs a shell on the box.',
 'needs': ['the laptop client `frostline` (canon/remote/frostline: one Python file, no install) with a context: frostline '
           'context add box ssh://you@box',
           "on the laptop: use the Node version in the project's package.json engines.node, then install its packages "
           '(npm/yarn/pnpm)',
           "flb selects Node from the project's engines.node and installs CocoaPods for a build on the box"],
 'steps': [{'goal': 'a dev-client build of the app, once per NATIVE change (a JavaScript change never needs this step)',
            'cli': 'frostline flb build ./apps/mobile',
            'or': 'frostline add https://ci.example/MyApp-simulator.tar.gz --name MyApp   (a simulator .app from CI or EAS: eas '
                  'build --profile development --platform ios with "simulator": true; or a local file: frostline add '
                  './MyApp.app)',
            'note': "flb build sends only what the build needs (git's file list, .gitignore applied; in a monorepo the app and "
                    'the workspace packages it depends on), only what changed since the last time, and resumes if cut off. Its '
                    'last line is the .app path on the box: frostline add THAT_PATH --name MyApp'},
           {'goal': 'Metro on the laptop, next to the source',
            'cli': 'npx expo start --dev-client --host localhost --port 8081',
            'note': 'plain React Native: npx react-native start --port 8081. Leave it running. Any port works: use the same '
                    'number in the next steps.'},
           {'goal': 'let the laptop carry connections to Metro (once per laptop)',
            'cli': 'frostline forward allow localhost:8081'},
           {'goal': 'your device reaches Metro through the laptop',
            'cli': 'frostline forward 8081',
            'ok_when': 'the answer has reach (ADDRESS:8081): the address only your device can use. It can be run before `up`.'},
           {'goal': 'launch the dev client straight at Metro (ADDRESS:8081 = the reach from the step before)',
            'cli': 'frostline up MyApp --metro-url ADDRESS:8081 --minutes 60',
            'ok_when': 'frostline wait-for "<a label of your first screen>" --timeout 180   (the first bundle is the slow one: a '
                       'cold Metro cache can take minutes for a big app). The answer has metro: {route, answering}; a warning '
                       'there means Metro did not answer, with the command to run',
            'note': 'If the build links react-native-skia, add --variant indiummetal. On a shared box, members can reach Metro '
                    "on the box's 127.0.0.1. The laptop forward is scoped to your device. By hand in the dev launcher, on a kit "
                    'before 4.37.7: frostline tap-label "Enter URL manually" --wait 20 && frostline tap-label "exp://" && '
                    'frostline type "http://ADDRESS:8081" && frostline tap-label "Connect" (tap the field first: type needs a '
                    'focused field)'},
           {'goal': 'edit a .js/.ts file on the laptop',
            'cli': '(save the file)',
            'ok_when': 'Fast Refresh shows it on the device in about a second: frostline wait-for "<the new text>" --timeout 20. '
                       'No copy, no build, no relaunch.'},
           {'goal': 'a backend only the laptop can reach (VPN, tailnet, localhost)',
            'cli': 'frostline forward allow api.internal.example:443 && frostline forward api.internal.example:443',
            'note': "NAME:PORT: on your device, and only there, the backend's own name resolves to the forward, so the app keeps "
                    'its https://api.internal.example URL and the certificate matches (TLS stays between the app and the '
                    'backend). A local stand-in for it: frostline forward 443 --as api.internal.example --to 127.0.0.1:9443, '
                    'with a certificate for that name from a root you added (frostline trust add-root). A port below 1024 needs '
                    'nftables on the box.'},
           {'goal': 'see what is forwarded',
            'cli': 'frostline forward ls',
            'ok_when': 'connections, bytes and refused peers per forward; frostline status and ps list them too. They end at '
                       'frostline down.'}],
 'rules': ['A JavaScript or TypeScript change needs no source copy and no native build: save the file, Metro on the laptop does '
           'the rest.',
           'A native change (a new native module, a config plugin, the Podfile) needs step 1 again, then frostline relaunch '
           '--app PATH or up.',
           'Do not start Metro on the box and do not copy the repository there by hand; do not open tunnels by hand (ssh -R, a '
           'relay): forward is the tunnel, it admits only your device, and the laptop decides what may be reached (forward '
           'allow).',
           'Expo on a box (not the laptop) needs EXPO_UNSTABLE_BONJOUR=0: with Bonjour on, the Expo CLI holds UDP 5353 and '
           'frostline up refuses to start.']}


def react_native(version=None):
    return dict(REACT_NATIVE, ok=True, cmd='help', topic='react-native', version=version,
                steps=[dict(step=i + 1, **st) for i, st in enumerate(REACT_NATIVE['steps'])])


def react_native_lines():
    out = ['React Native / Expo from your laptop', '', REACT_NATIVE['what'], '', 'You need:']
    out += ['  - ' + x for x in REACT_NATIVE['needs']] + ['', 'In order:']
    for i, st in enumerate(REACT_NATIVE['steps']):
        out += ['', '  %d  %s' % (i + 1, st['goal']), '       ' + st['cli']]
        for k, lead in (('or', 'or:   '), ('ok_when', 'ok:   '), ('note', 'note: ')):
            if st.get(k):
                out.append('       %s%s' % (lead, st[k]))
    out += ['', 'Rules:'] + ['  - ' + r for r in REACT_NATIVE['rules']]
    out += ['', 'As JSON: frostline help react-native --json  ']
    return out


def first_hour(version=None, limit=None, *, mcp_install='frostline mcp install --client claude --device you'):
    """the first-hour path as one object (frostline help first-hour --json; MCP first_hour). limit = session_limit()"""
    out = {'ok': True, 'cmd': 'help', 'topic': 'first-hour', 'version': version, 'laptop': dict(FIRST_HOUR_LAPTOP, mcp_install=mcp_install),
           'steps': [dict(step=i + 1, **st) for i, st in enumerate(FIRST_HOUR)], 'rules': list(FIRST_HOUR_RULES),
           'branches': {'react-native': 'a React Native / Expo project on your laptop (Metro, forward, the one native build): '
                                        'frostline help react-native  '},
           'more': 'frostline help --json   (every verb, option and example)',
           'then': 'help loop: the loop and the one-call form of the sequences you will repeat'}
    if limit:   # tooling r8: say the limit where an agent reads first, not at the failed launch
        out['limits'] = {'session_minutes': {'max': limit['max'], 'also': limit['also'], 'why': limit['why']}}
        out['rules'].append(session_limit_line(limit))
    return out


def first_hour_lines(limit=None, *, mcp_install='frostline mcp install --client claude --device you'):
    w = max(len(st['cli']) for st in FIRST_HOUR)
    out = ['From a laptop, once: %s' % FIRST_HOUR_LAPTOP['cli'], '  (%s)' % FIRST_HOUR_LAPTOP['then'],
           'Add Claude Code and the Frostline skill: %s' % mcp_install, '', 'The first hour, in order:', '']
    out += ['  %2d  %s   %s' % (i + 1, st['cli'].ljust(w), st['goal']) for i, st in enumerate(FIRST_HOUR)]
    out += ['', 'Three rules:'] + ['  - ' + r for r in FIRST_HOUR_RULES]
    if limit:
        out += ['', session_limit_line(limit)]
    out += ['', 'A React Native / Expo project on your laptop: frostline help react-native']
    out += ['', 'As JSON, with code-mode examples where available: frostline help first-hour --json',
            'Then the loop, and the one-call form of what you will repeat: frostline help loop']
    return out


# The loop an agent repeats on an app, and the one-call forms of sequences agents wrote by hand (a measured
# audit of real sessions: 8 to 12 times a day each, none of them through `do`, `flow` or `expect`). Kept once, like the first
# hour: `frostline help loop` prints it, `help loop --json` returns it, and the agent page
# shows the same commands (tests/test_loop.py holds the four together).
LOOP = [
    {'goal': 'put the build on the device and start it', 'cli': 'frostline up MyApp --minutes 60',
     'note': 'edit loop: frostline up MyApp --dev, then frostline relaunch --app ./MyApp.app for each new build'},
    {'goal': 'reach the screen you work on in one call, with the recipes this project keeps',
     'cli': 'frostline recipe NAME',
     'note': 'frostline recipe list names them (up and status too: "recipes here: ..."). It stops at the first step that no longer matches and says which step, '
             'what it expected and what is on screen'},
    {'goal': 'act and check in the same call, no wait and no second look',
     'cli': 'frostline tap-label "Open" --expect-visible "Details"',
     'note': 'an input waits until the screen has changed and is still again; exit 16 says what is on screen instead'},
    {'goal': 'see what changed since your last look', 'cli': 'frostline look --diff --json',
     'note': 'the changed region arrives inline at 1x, or the answer says no visible change. Use screenshot for an artifact and --mask status-bar to ignore the clock.'},
    {'goal': 'keep what you will do again as a recipe: a file in the app repository',
     'cli': 'frostline recipe NAME --dry-run',
     'note': 'write the file, check it against the supported steps; its first line "# what it does" is the description the next agent reads'},
    {'goal': 'or keep what you just did: the session\'s last recorded actions as the recipe',
     'cli': 'frostline recipe save NAME --last 8',
     'note': 'writes .frostline/recipes/NAME.yaml (looks are skipped, a typed secret becomes ${SECRET_1}); edit it and end it on an assertVisible, then frostline recipe NAME --dry-run'},
    {'goal': 'from a fresh session to app running, services up, on the screen you work on: what the project file names, in one call',
     'cli': 'frostline dev',
     'note': 'frostline project status first says what exists and what is missing; dev adds the changed bundle, starts the services, the app and the default recipe, skips what is done, '
             'leaves what started running when a stage fails, and runs the project\'s `build:` only with --build'},
    {'goal': 'start what the app needs around it (a backend, a tunnel) detached, and wait for a build',
     'cli': 'frostline svc up backend --port auto --ready http://127.0.0.1:${PORT}/health -- ./run-backend.sh',
     'note': 'runs as you with its own log; svc status, svc logs, svc down; job run NAME -- COMMAND then wait --for job:NAME gives the exit code. A project file can name services'},
]
LOOP_FORMS = [{'name': 'say: tap a field, type, send',
  'cli': 'frostline type "hello" --into "Message" --submit',
  'instead_of': 'tap-label, type, key return (20 times in two days of one agent)',
  'tool': 'execute',
  'arguments': {'script': 'd.type({text: "hello", target: "Message", submit: "return"}); console.log(d.look());'}},
 {'name': 'act, settle and look once',
  'cli': 'frostline tap-label "Open" --expect-change && frostline look --diff',
  'instead_of': 'wait-stable, look, look and comparing the two by eye',
  'tool': 'execute',
  'arguments': {'script': 'd.tap({label: "Open"}); console.log(d.look());'}},
 {'name': 'tap a ref, wait for a late tab, return only buttons',
  'cli': 'frostline do --only buttons - < steps.json',
  'instead_of': 'multiple calls and a tree filter. Use a ref from the current filtered look',
  'tool': 'execute',
  'arguments': {'script': 'd.tap({ref: "@e1~s42"}); d.tap({label: "Past", wait: 30}); console.log(d.rows({only: "buttons"}));'}},
 {'name': 'reach a screen after launch: the dev launcher, a menu, sign-in',
  'cli': 'frostline up MyApp && frostline recipe open-dev',
  'instead_of': 'up, tap-label, wait-for, tap, wait-for and a shell script',
  'tool': 'execute',
  'arguments': {'script': 'd.up({app: "MyApp"}); console.log(d.recipe({name: "open-dev"}));'}}]
LOOP_RECIPE = [
    '# open the dev bundle and hide the dev overlay',
    'appId: com.example.MyApp',
    '---',
    '- tapOn: "Enter URL manually"',
    '- tapOn: "http://"',
    '- inputText: "${DEV_URL}"',
    '- tapOn: "Connect"',
    '- extendedWaitUntil: {visible: "Home", timeout: 30000}',
    '- assertVisible: "Home"',
]
LOOP_RULES = [
    'A recipe lives in the app repository, `.frostline/recipes/NAME.yaml`, so the next agent has it: it is reviewed like code. '
    'Scratch recipes of your own go in `~/.frostline/recipes/`.',
    'Every recipe ends with an assert of the screen it reaches. A recipe that passes on the wrong screen is worse than none.',
    'Never put a password, token or key in a recipe or on a command line: use ${NAME} with --env-file (mode 600).',
]


def loop(version=None):
    """the loop as one object (frostline help loop --json)"""
    return {'ok': True, 'cmd': 'help', 'topic': 'loop', 'version': version, 'steps': [dict(step=i + 1, **st) for i, st in enumerate(LOOP)],
            'one_call_forms': [dict(f) for f in LOOP_FORMS], 'recipe_example': list(LOOP_RECIPE), 'recipe_notes': list(LOOP_RECIPE_NOTES), 'rules': list(LOOP_RULES),
            'more': 'frostline help first-hour   (the first hour)   frostline help --json   (every verb, option and example)'}


LOOP_RECIPE_NOTES = ['appId is the bundle id of the app that is up; the first comment line is what up and status show next to the name',
                     '${DEV_URL} is a value: frostline recipe open-dev -e DEV_URL=... (secrets: --env-file FILE, mode 600)',
                     'wait on a condition (extendedWaitUntil), never a sleep; end on an assertVisible of the screen you reach (a recipe with no check passes on any screen)',
                     'a ${NAME} you do not pass with -e is read from your environment: read a recipe from a clone before you run it']


def loop_lines():
    out = ['The loop: change code, get it on the device, reach the screen, act, check, repeat.',
           'Do the repeated parts in one call, with no model turn between them.', '']
    out += ['  %d  %s   %s' % (i + 1, st['cli'], st['goal']) for i, st in enumerate(LOOP)]
    out += ['', 'Common sequences and their one-call forms:']
    for f in LOOP_FORMS:
        out += ['', '  %s' % f['name'], '    (instead of %s)' % f['instead_of']] + ['    ' + l for l in f['cli'].splitlines()]
    out += ['', 'A recipe file (.frostline/recipes/open-dev.yaml):'] + ['    ' + l for l in LOOP_RECIPE]
    out += ['  (%s)' % n for n in LOOP_RECIPE_NOTES]
    out += [''] + ['  - ' + r for r in LOOP_RULES]
    return out + ['', 'First hour: frostline help first-hour    Every verb: frostline help --json']


SINCE = {
    'client': '4.37.7',
    'expect': '4.37.5', 'help': '4.37.5',
    'wait': '4.37.6', 'look': '4.37.6', 'stats': '4.37.6', 'ps': '4.37.6', 'gc': '4.37.6', 'run': '4.37.6',
    'capture': '4.37.6',
}
SINCE_FLAGS = {   # (verb, flag): release
    ('up', '--minutes'): '4.37.5',          # any whole number of minutes
    ('record', '--native'): '4.37.5',
    ('tap', '--expect-visible'): '4.37.5',  # and the other --expect-* options, on every input verb
    ('down', '--all'): '4.37.6', ('logs', '--run'): '4.37.6', ('logs', '--service'): '4.37.6',
    ('ui-tree', '--text'): '4.37.6', ('up', '--framestats'): '4.37.6',
    ('record', '--status'): '4.37.6', ('record', '--start-on-motion'): '4.37.6', ('expect', '--pixel'): '4.37.6',
    ('flow', '--strict'): '4.37.6', ('tap-label', '--strict'): '4.37.6',   # and --strict / --no-wait on the other input verbs
    ('wait-stable', '--or-after'): '4.37.6', ('up', '--timezone'): '4.37.6',
}


def fill_examples(p):
    """give every verb without its own examples the ones in EXAMPLES (shown by --help and help --json)"""
    for name, sp in public_verbs(p).items():
        if name in EXAMPLES and not (sp.epilog and sp.epilog.startswith('examples:')):
            sp.formatter_class = argparse.RawDescriptionHelpFormatter
            sp.epilog = 'examples:\n' + '\n'.join('  ' + l for l in EXAMPLES[name])


# one line for the verbs whose parser has no summary (help --json and help --all show every verb with one)
SUMMARIES = {
    'snapshot': 'capture live threads, or save, restore, list and remove named app-data snapshots', 'down': 'stop the app and its device',
    'status': 'is something running, since when, how long it has left, shared-cache state',
    'screenshot': 'save the screen as PNG (PATH, or - for PNG on stdout)', 'tap': 'tap a point, or visible text with --text',
    'swipe': 'swipe from one point to another over MS (app time)', 'record': 'record every presented frame (and a video with --video)',
    'type': 'type text into the focused field', 'hold': 'press and hold a point, optionally drag',
    'key': 'press a key or chord (return, escape, ctrl+left)', 'wait-stable': 'wait until the screen stops changing',
    'wait-home': "wait until the app's first screen is ready", 'logs': "the app's logs: JS console, native stderr, stdout",
    'ui-tree': 'what is on screen: labels, buttons, positions', 'tap-label': 'tap the element with this label',
    'find': 'find the element with this label (like tap-label, without the tap)', 'back': 'go back one screen',
    'restart-app': 'reload the JS bundle (React Native); the native app stays up',
    'relaunch': 'restart the app process on the running device', 'doctor': 'check this machine, or explain the last launch',
}

MCP_HELP = """usage: frostline mcp [--connect] [--device NAME] [--session ID | --name NAME] [--keep] [--grace SECONDS]
       frostline mcp call TOOL [JSON-OBJECT]

Run JavaScript or TypeScript with execute. Search for operations or read the frostline://run/fl.d.ts resource.
The MCP client speaks JSON-RPC on stdin/stdout.

  frostline mcp                    serve the tools on stdio (what the client runs)
  frostline mcp --connect          print the laptop command that adds this box to Claude Code
  frostline mcp install --client claude --device NAME
                                   on the laptop client, register MCP and install the Frostline skill
  frostline mcp --device NAME      every tool call goes to this device unless the call names another
                                   (the same as FROSTLINE_DEVICE=NAME)

One connection is one agent session with its own device, a-ID (a-NAME with --name); calls that name no device go to it. When the
connection ends, the device and its services go down after the grace (--grace SECONDS, 5 to 3600, default 120); --keep opts out.
Reconnect with --session ID within the grace and it is the same session. The agent is told its ID when it connects.

A shell call prints one JSON MCP tool result with content blocks and exits 1
if the tool reports an error. Arguments default to {}.

examples:
  frostline mcp call execute '{"device":"sim-2","script":"console.log(d.inspect())"}'
  claude mcp add frostline -- frostline mcp
  claude mcp add frostline -- ssh USER@BOX frostline mcp
The tools mirror the CLI verbs (up, tap, screenshot, ui_tree, ...); the `help` tool lists every verb and option."""


def help_all(p):
    """every public verb with one line (frostline help --all): the short `frostline help` lists only the common ones"""
    sub = _sub(p)
    summaries = {ca.dest: ca.help for ca in (sub._choices_actions if sub is not None else [])}
    rows = []
    for name in sorted(list(public_verbs(p)) + list(EXTRA_VERBS)):
        s = EXTRA_VERBS.get(name) or summaries.get(name) or SUMMARIES.get(name) or ''
        if s is argparse.SUPPRESS:
            s = SUMMARIES.get(name, '')
        rows.append((name, ' '.join(str(s).split())))
    w = max(len(n) for n, _ in rows)
    lines = ['frostline: every verb (%d). `frostline VERB --help` has options and examples; `frostline help --json` is the same for agents.' % len(rows), '']
    lines += ['  %s  %s' % (n.ljust(w), s[:150]) for n, s in rows]
    lines += ['', 'also: --device NAME anywhere on the line picks the device; --json prints one JSON object.']
    return lines


GLOBAL_FLAGS = [
    {'flags': ['--json'], 'help': 'one JSON object on stdout (the default when stdout is not a terminal)'},
    {'flags': ['--device'], 'value': 'NAME', 'help': 'run the verb against this device (or FROSTLINE_DEVICE); `up --device auto` takes a free one'},
    {'flags': ['-v', '--verbose'], 'help': 'more progress on stderr'},
    {'flags': ['-q', '--quiet'], 'help': 'no progress on stderr'},
    {'flags': ['-h', '--help'], 'help': 'help for the verb, anywhere on the line; --help-all adds diagnostic options'},
]

UNITS = {
    'points': 'x/y are points of the device screen (pixels at 1x; default 402x874), whatever the screen scale',
    'ms': 'durations of input verbs are milliseconds of APP time (under --time-scale N they take N times longer on the wall)',
    'timeout': '--timeout values are seconds; wait-for / wait-stable / find --wait count app time',
    'minutes': 'up --minutes is wall-clock minutes, any whole number 1..%d' % MINUTES_MAX,
}

_UNIT_BY_DEST = {'ms': 'ms (app time)', 'hold': 'ms (app time)', 'duration': 'ms (app time)', 'gap': 'ms (app time)',
                 'timeout': 's', 'ui_timeout': 's', 'wait': 's (app time)', 'minutes': 'min (wall)', 'seconds': 's (app time)',
                 'x': 'pt', 'y': 'pt', 'x1': 'pt', 'y1': 'pt', 'x2': 'pt', 'y2': 'pt', 'since': 's', 'max_mb': 'MB'}


def _type_name(a):
    if isinstance(a, (argparse._StoreTrueAction, argparse._StoreFalseAction)):
        return 'bool'
    t = a.type
    if t is None:
        return 'string'
    return {int: 'int', float: 'number', str: 'string'}.get(t) or ('int' if getattr(t, '__name__', '') == 'minutes' else 'string')


def _arg(a):
    d = {'name': a.dest, 'type': _type_name(a)}
    if a.option_strings:
        d['flags'] = list(a.option_strings)
        if isinstance(a, argparse._AppendAction):
            d['repeatable'] = True
        if a.required:
            d['required'] = True
    else:
        d['positional'] = True
        d['required'] = a.nargs not in ('?', '*')
    if a.choices is not None and not isinstance(a.choices, dict):
        ch = list(a.choices)
        if isinstance(a.choices, range):
            d['min'], d['max'] = ch[0], ch[-1]
        else:
            d['choices'] = ch
    if a.default not in (None, False, argparse.SUPPRESS) and d['type'] != 'bool':
        d['default'] = a.default if isinstance(a.default, (int, float, str, list)) else str(a.default)
    if a.dest == 'minutes':
        d['min'], d['max'] = 1, MINUTES_MAX
    if a.dest in _UNIT_BY_DEST and d['type'] != 'bool':
        d['unit'] = _UNIT_BY_DEST[a.dest]
    if a.help and a.help is not argparse.SUPPRESS:
        d['help'] = ' '.join(a.help.split())
    return d


def _verb(name, sp, summary):
    args = [_arg(a) for a in sp._actions
            if not isinstance(a, (argparse._HelpAction, argparse._SubParsersAction)) and a.help is not argparse.SUPPRESS]
    v = {'name': name, 'usage': ' '.join(sp.format_usage().replace('usage: ', '', 1).split()), 'args': args}
    if summary and summary is not argparse.SUPPRESS:
        v['summary'] = ' '.join(summary.split())
    elif sp.description:
        v['summary'] = ' '.join(sp.description.split())
    elif name in SUMMARIES:
        v['summary'] = SUMMARIES[name]
    if sp.epilog and sp.epilog.startswith('examples:'):
        v['examples'] = [l.strip() for l in sp.epilog.splitlines()[1:] if l.strip()]
    elif name in EXAMPLES:
        v['examples'] = list(EXAMPLES[name])
    for d in args:
        for fl in d.get('flags', ()):
            if (name, fl) in SINCE_FLAGS:
                d['since'] = SINCE_FLAGS[(name, fl)]
    sub = _sub(sp)
    if sub is not None:
        v['actions'] = sorted(sub.choices)
    return v


def help_json(p, exit_codes=None, version=None, only=None, limit=None):
    """the whole CLI surface as one object: verbs with their options (type, default, choices, unit), examples, global flags,
    units, exit codes and aliases. `only` = one verb."""
    sub = _sub(p)
    summaries = {ca.dest: ca.help for ca in (sub._choices_actions if sub is not None else [])}
    verbs = [_verb(n, sp, summaries.get(n)) for n, sp in public_verbs(p).items()]
    verbs += [{'name': n, 'summary': s, 'args': [], 'own_parser': True, 'examples': list(EXAMPLES.get(n, []))}
              for n, s in EXTRA_VERBS.items()]
    for verb in verbs:
        if verb['name'] in SINCE:
            verb['since'] = SINCE[verb['name']]
    if only:
        only = ALIASES.get(only, only)
        verbs = [v for v in verbs if v['name'] == only]
    out = {'ok': True, 'cmd': 'help', 'verbs': verbs, 'global_flags': GLOBAL_FLAGS, 'units': UNITS,
           'aliases': dict(ALIASES), 'output': 'every verb prints one JSON object on stdout when piped or with --json; '
           'ok=false carries error, message and next (the command to run next)'}
    if exit_codes:
        out['exit_codes'] = {k: v for k, v in sorted(exit_codes.items(), key=lambda kv: kv[1])}
    if version:
        out['version'] = version
    if limit:   # tooling r8
        out['limits'] = {'session_minutes': {'max': limit['max'], 'also': limit['also'], 'why': limit['why']}}
        out['units'] = dict(UNITS, minutes=UNITS['minutes'] + '; ' + session_limit_line(limit))
    return out


DUR_RE = re.compile(r'\s*(?:(app|wall)\s*:\s*)?(\d+(?:\.\d+)?)\s*(ms|s)?\s*')


def dur_syntax(v: str, number: type[float] | type[int] = float) -> float | int | str:
    """argparse type: a duration's spelling is checked at once, its value is resolved against the live session later.
    A plain number stays the number it always was (int ms, float seconds); a value with a unit stays text for dur()."""
    if not DUR_RE.fullmatch(str(v)):
        raise argparse.ArgumentTypeError(f"{v!r}: use a number, 800ms, 1.5s, app:4s or wall:64s")
    try:
        return number(v) if number is float else int(float(v)) if float(v).is_integer() else float(v)
    except ValueError:
        return str(v).strip()


def add_label_selection_args(
    sub: argparse._SubParsersAction, ex: Callable[..., dict[str, Any]], dur_syntax: Callable[[str], Any], scroll_max: int
) -> None:
    for name in ('tap-label', 'find'):
        tl = sub.add_parser(name, **ex(f'frostline {name} "Settings"', f'frostline {name} "Sign" --contains --wait 5'))
        tl.add_argument('label')
        tl.add_argument('--contains', action='store_true')
        tl.add_argument('--exact', action='store_true', help='match the whole label (the default; the opposite of --contains)')
        selection = tl.add_mutually_exclusive_group()
        selection.add_argument('--index', type=int)
        selection.add_argument('--unique', action='store_true', help='require exactly one visible match without scrolling or ranking candidates')
        tl.add_argument('--wait', type=dur_syntax, default=0, help='keep looking up to S app seconds (wall:S = host seconds)')
        tl.add_argument('--hold', type=int, default=80)
        tl.add_argument('--no-settle', action='store_true', help='lab 2 C60: tap the first read (no wait for the screen to settle)')
        tl.add_argument('--drawn', action='store_true', help='lab 4 L4-0138: only matches drawn on screen (ink in the frame, or OCR)')
        tl.add_argument('--allow-occluded', action='store_true', help='canon4.24: also tap a match the keyboard covers (as before)')
        tl.add_argument('--strict-hit', action='store_true', help='lab 2 t115: fail (occluded) when every match is covered by another '
                        'view (hit false), as XCUITest refuses; default: wait, then tap and warn (occluded_tap)')
        tl.add_argument('--scroll', type=int, default=0, metavar='N', help='perf(ax): when no match is on screen, scroll up to N pages '
                        f'(at most {scroll_max}) and look again after each. A default read lists only the visible part of a long list. The largest '
                        'visible scroll view moves, the way its own content offset says (right in any orientation); the search ends at the end of '
                        'that view\'s content or when a page does not move it, not when labels repeat. The view stays where the search '
                        'stops, found or not; the result\'s scroll says where (pages, stopped, offset). Default 0: look at the screen as it is')
        tl.add_argument('--scroll-dir', choices=('down', 'up'), default='down', help='with --scroll: down = later content (the default), '
                        'up = earlier content, along the scroll view\'s own axis')


def selection_candidates(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bounded diagnostics that omit secure field text."""
    return [
        {
            key: str(node[key])[:240] if key in ("label", "cls") else node[key]
            for key in ("i", "label", "cls", "f", "c")
            if key in node and (key != "label" or not (node.get("secure") or node.get("isSecure")))
        }
        for node in hits[:8]
    ]


def same_selection(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Check stable observation and ownership fields after settling."""
    return all(
        before.get(key) == after.get(key)
        for key in ("i", "p", "id", "label", "text", "cls", "process", "pid", "hi", "synthetic", "hosted", "f", "c")
    )
