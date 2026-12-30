"""CLI surface helpers for agents (tooling lane, TOOLING-GAP-AUDIT row 14): "did you mean" for guessed
verbs and flags, the --minutes value, and the machine-readable `frostline help --json`.

Why: in 7 days of agent traces 103 usage refusals named nothing to do next. The guessed verbs were ps, list, location, ui,
tap-text and version; the guessed flags --exact, --ms, --text, --focus, --out, --session and `update --json`; `--minutes`
other than 10/23/60 was refused 14 times. Everything here is pure (no device, no state), so the unit tests cover it."""
import argparse
import json
from pathlib import Path
import os
import difflib
import re
from typing import Any

import frostline_errors as ERR
import frostline_names as NAMES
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
    p.add_argument('--cpus', help='CPU budget: share (the device default: the host CPUs shared, less any a --cpus N device holds; pools sized to the fair share), auto (a fair block of the host CPUs; live devices are re-split), '
                   'all, a list like 0-2,5, or a count N (N dedicated CPUs, never '
                   're-split: use it for motion and timing reviews). The JSON states the budget as app_cpus')
    p.add_argument('--slots', type=int, choices=range(1, 65), metavar='N',
                   help='with --cpus auto: split the host into at least N blocks; with share: size the pools for N devices (default: live devices + 1; FROSTLINE_DEVICE_SLOTS)')


def _catalog() -> tuple[dict[str, str], dict[tuple[str, str], str], list[tuple[str, dict]]]:
    """(verb hints, flag hints, front arguments) from the operations' `guesses`, `flag_guesses` and `front` arguments in
    verbs.json (the one catalog; the Go front and the script prelude derive their tables from the same lists)."""
    catalog = NAMES.catalog()
    operations = catalog['operations']
    verbs = {word: guess['cli'] for operation in operations.values() for guess in operation.get('guesses', ())
             if 'cli' in guess for word in guess['words']}
    flags = {(verb, flag): text for verb, operation in operations.items() for flag, text in operation.get('flag_guesses', {}).items()}
    flags.update({('*', flag): text for flag, text in catalog['flag_guesses_any'].items()})
    front = [(verb, arg) for verb, operation in operations.items() for arg in operation.get('args', ()) if arg.get('front')]
    return verbs, flags, front


def catalog_parser(group, path: str, help: str) -> argparse.ArgumentParser:
    """A path verb the Go core serves, parsed from its verbs.json entry (the catalog is its grammar): positionals, value flags
    (append: repeatable, device conditions --port) and switches (device release --note-stdin)."""
    operation = NAMES.catalog()['operations'][path]
    sub = group.add_parser(path.split()[-1], help=help, epilog=operation['cli']['epilog'], formatter_class=argparse.RawDescriptionHelpFormatter)
    for arg in (a for a in operation['args'] if a['action'] in ('store', 'append', 'storetrue') and a['name'] != 'deadline'):
        if arg['action'] == 'storetrue':
            sub.add_argument(*arg['flags'], action='store_true', help=arg['help'])
            continue
        keys = {key: arg[key] for key in ('action', 'choices', 'nargs', 'metavar') if arg[key] is not None}
        keys |= {'required': True} if arg['required'] and arg['flags'] else {}   # a required flag (device ask --why)
        sub.add_argument(*(arg['flags'] or [arg['name']]), type={'int': int, 'float': float}.get(arg['type']), help=arg['help'], **keys)
    return sub


# A guessed verb with no one-to-one verb: the line to run instead. (verb or '*', flag) -> what to pass instead, checked before
# the spelling match.
VERB_HINTS, FLAG_HINTS, FRONT_ARGS = _catalog()


def front_args(sub: argparse._SubParsersAction) -> None:
    """The arguments verbs.json marks `front` are the Go front's: it parses and runs them, and no spec here declares one. This
    parser builds them from the catalog, so `help VERB` lists them and a line that has them parses. Flags only (store, append,
    storetrue) of a verb or a path (test xctest); test_verb_grammar fails on any other."""
    for path, arg in FRONT_ARGS:
        parser: argparse.ArgumentParser | None = None
        for word in path.split():
            verbs = sub if parser is None else next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
            parser = verbs.choices.get(word) if verbs else None
            if parser is None:
                break
        if parser is None:
            continue
        if arg['action'] == 'storetrue':
            parser.add_argument(*arg['flags'], action='store_true', help=arg['help']).front = True
            continue
        kind = {'int': int, 'float': float}.get(arg['type'])
        keys = {key: arg[key] for key in ('action', 'choices', 'metavar', 'help')}
        parser.add_argument(*arg['flags'], type=kind, **keys).front = True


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
                              'minutes, or exactly %d (24 h). A later kit lifts this (frostline update; a person decides this)' % (MINUTES_MAX - 1, MINUTES_MAX)}
            break
        _SESSION_LIMIT[key] = out
    return _SESSION_LIMIT[key]


def session_minutes_refusal(value, limit):
    """(message, next minutes) when --minutes VALUE cannot start on this kit, else None"""
    if not limit or value <= limit['max'] or value in limit['also']:
        return None
    return (f"--minutes {value} cannot start on this kit: {limit['why']}", limit['max'] if value < 6 * 60 else limit['also'][0])


def minutes(value):
    """argparse type of --minutes: any whole number of minutes (it was the enum 10/23/60: 14 refusals in 13 sessions)"""
    try:
        v = int(str(value).strip())
    except ValueError:
        raise argparse.ArgumentTypeError('%r is not a whole number. %s' % (value, MINUTES_WHY))
    if not 1 <= v <= MINUTES_MAX:
        raise argparse.ArgumentTypeError('%d is outside 1..%d. %s' % (v, MINUTES_MAX, MINUTES_WHY))
    return v


# the words of a job that is done elsewhere now, and the command that shows how (canon/go/cli/refusal/refusal.go says the same)
RUN_LOCALLY = 'Run it yourself on your machine: a forward lets the phone reach its port.'
_RUN_LOCALLY = (RUN_LOCALLY, ERR.Step('net', 'forward', '--help'))
_SPAWN_INSTEAD = ('exec is now device spawn: one simulator tool on an up device.', ERR.Step('device', 'spawn', '--help'))
_BUILD_LOCALLY = ('Build on your machine or build service, then upload the app.', ERR.Step('app', 'add', '--help'))
_LOOK_THEN_TAP = ('tap takes a ref that look shows.', ERR.Step('look', '--only', 'buttons', hint='then tap the ref of the button'))
_FLOW_OPTION = ('compare takes a flow file with --flow.', ERR.Step('compare', '--help'))
REMOVED_NAMES = Path(__file__).resolve().with_name('removed_verbs.json')


def removed_name(argv: list[str]) -> 'tuple[str, ERR.Step] | None':
    """-> (message, next) for an old verb or path of removed_verbs.json (the Go front answers it first, with the caller's command
    rewritten: canon/go/cli/refusal), or None"""
    try:
        table = json.loads(REMOVED_NAMES.read_text())['verbs']
    except (OSError, ValueError, KeyError):
        return None
    typed = argv[:argv.index('--')] if '--' in argv else argv
    for key in ([' '.join(typed[:2])] if len(typed) > 1 else []) + typed[:1]:
        row = table.get(key)
        if row is None:
            continue
        use = row.get('use')
        if use:
            return f'{key} is now {use}', ERR.Step(*use.split(), '--help')
        return row.get('note') or f'{key} was removed', ERR.Step('help')
    return None


def removed_box_command(argv: list[str]) -> 'tuple[str, ERR.Step] | None':
    """(message, next) for a call whose job is done elsewhere now, or None"""
    if not argv:
        return None
    verb = argv[0]
    if (named := removed_name(argv)) is not None:
        return named
    flags = {word.partition('=')[0] for word in argv[1:]}
    typed = argv[1:argv.index('--')] if '--' in argv else argv[1:]
    if verb in ('tap', 'type') and any(word.partition('=')[0] == '--locate' for word in typed):
        return _LOOK_THEN_TAP
    if verb == 'exec':
        return _SPAWN_INSTEAD
    if verb in ('svc', 'job') or (verb in ('dev', 'compare') and '--backend' in flags):
        return _RUN_LOCALLY
    if verb == 'wait':
        condition = next((argv[i + 1] if word == '--for' and i + 1 < len(argv) else word[6:]
                          for i, word in enumerate(argv[1:], 1) if word == '--for' or word.startswith('--for=')), '')
        if condition == 'job' or condition.startswith('job:'):
            return _RUN_LOCALLY
    if verb in ('dev', 'flb', 'project') or (verb == 'down' and '--purge' in flags):
        return _BUILD_LOCALLY
    if verb == 'compare' and flags & {'--base', '--head', '--repo', '--trust-source'}:
        return _BUILD_LOCALLY
    if verb == 'compare' and '--recipe' in flags:
        return _FLOW_OPTION
    if argv[:2] == ['net', 'probe'] and flags & {'--app-origin', '--project-origin'}:
        return _RUN_LOCALLY
    return None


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


EVERY_VERB = ERR.Step('help', hint='every verb; with --json for agents')


def _without_our_name(text: str) -> str:
    """a line of the catalog as words for a person: a command in a hint would be one that nobody puts a phone in"""
    return re.sub(r'\bfrostline (?=-|[a-z])', '', text)


def _guessed(p: argparse.ArgumentParser, line: str) -> 'ERR.Step':
    """the catalog's line for a guessed verb as a next step: the command when it is whole, else the help of its verb, with the line as the hint"""
    command, _, remark = line.partition('   (')
    words = command.split()[1:] if command.startswith('frostline ') else []
    path: list[str] = []
    verb, choices = p, dict(public_verbs(p))
    while len(path) < len(words) and (deeper := choices.get(words[len(path)])):
        path.append(words[len(path)])
        verb = deeper
        choices = next((dict(a.choices) for a in verb._actions if isinstance(a, argparse._SubParsersAction)), {})
    if not path:
        return ERR.Step('help', hint=_without_our_name(line))
    if path == words and path != ['down'] and not any(a.required for a in verb._actions):   # a guess never ends a device
        return ERR.Step(*path, hint=_without_our_name(remark.removesuffix(')')))
    return ERR.Step(*path, '--help', hint=_without_our_name(line))


def suggest_verb(p: argparse.ArgumentParser, word: str | None) -> 'tuple[str, ERR.Step]':
    """(message, next) for an unknown verb"""
    word = word or ''
    if word in VERB_HINTS:
        return ('no verb %r' % word, _guessed(p, VERB_HINTS[word]))
    verbs = sorted(list(public_verbs(p)) + list(EXTRA_VERBS))
    close = difflib.get_close_matches(word, verbs, n=3, cutoff=0.6)
    if close:
        return ('no verb %r; did you mean %s?' % (word, ' or '.join(close)), ERR.Step(*close[0].split(), '--help'))
    return ('no verb %r' % word, EVERY_VERB)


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


# the verbs that work on one device and take no word of their own (canon/go/cli/argparse onOneDevice): `gc all` means no device
ON_ONE_DEVICE = ('autopsy', 'down', 'logs', 'relaunch', 'report', 'status')


def _name_after_verb(p: argparse.ArgumentParser, verb: str, name: str) -> dict[str, Any]:
    """`frostline down phone1`: what was meant (canon/go/cli/argparse nameAfterVerb). `down all` is the verb's own option, no device called all"""
    for action in public_verbs(p)[verb]._actions:
        if f'--{name}' in action.option_strings and action.help is not argparse.SUPPRESS:
            whole = action.nargs == 0 and verb != 'down'   # no guess ends the devices that others may work on (down --all)
            return {'message': f'{verb} takes no name ({name}): did you mean --{name}?',
                    'next': ERR.Step(verb, f'--{name}' if whole else '--help')}
    return {'message': f'{verb} takes no name ({name}): a device is named before the verb. `frostline {verb}` alone means the one you started '
                       'without a name', 'next': ERR.Step('--device', name, verb)}


WAY_OF_THE_FINGER = 'the way the finger goes: up scrolls down'


def _side_meant(p: argparse.ArgumentParser, argv: list[str]) -> str:
    """the side of the screen in `frostline swipe up`, which `d.swipe("up")` takes in a script: '' where the first word is none that --toward takes"""
    given = [x for x in argv if not x.startswith('-')]
    sides = [x for a in public_verbs(p)['swipe']._actions if '--toward' in a.option_strings for x in a.choices or ()]
    return given[1] if len(given) > 1 and given[1] in sides else ''


def usage_extra(p, argv, message):
    """extra fields for a usage error: {'did_you_mean': [...], 'next': '...', 'message': better text}. Never raises."""
    try:
        verb = next((x for x in argv if not x.startswith('-')), None)
        if 'invalid choice' in message and message.startswith('argument cmd:'):
            word = message.split("'")[1] if "'" in message else verb
            msg, nxt = suggest_verb(p, word)
            return {'message': msg, 'next': nxt}
        if verb == 'swipe' and message.startswith('argument x1: ') and (side := _side_meant(p, argv)):
            return {'message': f'swipe takes points, and a side as an option: did you mean --toward {side}?',
                    'next': ERR.Step('swipe', '--toward', side, hint=WAY_OF_THE_FINGER)}
        if message.startswith('unrecognized arguments:'):
            unexpected = message.partition(': ')[2]
            if verb == 'look' and (
                (unexpected in argv[1:] and not unexpected.startswith('-'))
                or (unexpected.startswith('-- ') and argv[-2:] == ['--', unexpected[3:]])
            ):
                return {
                    'message': 'look saves a file only with --out: `frostline look --out PATH` (or `look --image` for inline JSON)',
                    'next': ERR.see_screen(),
                }
            if verb in ON_ONE_DEVICE and [x for x in argv if not x.startswith('-')] == [verb, unexpected] and re.fullmatch(NAMES.DEVICE_RE, unexpected):
                return _name_after_verb(p, verb, unexpected)
            unknown = [x for x in unexpected.split() if x.startswith('-')]
            hints = suggest_flags(p, verb, unknown)
            if hints:
                return {'did_you_mean': hints, 'next': ERR.Step(*([verb] if verb in public_verbs(p) else []), '--help', hint=_without_our_name(hints[0]['hint'])),
                        'message': '%s: %s' % (message, '; '.join(h['hint'] for h in hints))}
            return {'next': ERR.Step(verb, '--help') if verb in public_verbs(p) else ERR.Step('help')}
        if message == 'the following arguments are required: cmd':
            return {'message': 'no verb given', 'next': EVERY_VERB}
    except Exception:   # noqa: BLE001 - a hint must never replace the usage error itself
        pass
    return {}


# ---------------------------------------------------------------------------------------------------- help --json

# verbs handled before the argparse parser (their own programs); listed so an agent sees the whole surface
EXTRA_VERBS = {
    'setup': 'the iOS runtime, once: frostline setup [--status|--verify|--derive]   (frostline setup --help)',
    'update': 'move to the newest release or a kit you name, or roll back   (frostline update --help)',
    'mcp': 'the tools over MCP stdio   (frostline mcp --connect prints the command that adds them to your agents; frostline mcp skill installs the agent skill)',
}

# tooling lane r3: an example for every verb. A verb whose parser carries its own examples keeps them; the rest get these
# (`frostline VERB --help` and `help --json`). test_surface.py parses every one with the CLI's own parser.
EXAMPLES = {
    'help': ['frostline help up', 'frostline help --all', 'frostline help --json', 'frostline help time', 'frostline help first-hour'],
    'test': ['frostline test path/to/test-products --list', 'frostline test path/to/test-products --junit out.xml'],
    'doctor': ['frostline doctor --json'],
    'state': ['frostline state list   (your apps\' data, your snapshots and your quota)', 'frostline state save NAME --app APP',
              'frostline state save NAME --app APP --replace   (replace)', 'frostline state rm NAME',
              'frostline --device TARGET state restore NAME', 'frostline --device TARGET up --from NAME'],
    'app': ['frostline app add MyApp.app', 'frostline app list', 'frostline app remove MyApp'],
    'status': ['frostline status --json'],
    'device': ['frostline device list', 'frostline device types', 'frostline --device d2 up MyApp'],
    'gesture': ['frostline gesture pinch 201 437 1.5', 'frostline gesture pinch 201 437 0.5 --ms 800',
                'frostline gesture drag 105 165 186 110 --hold-ms 800', 'frostline gesture rotate 201 437 90',
                'frostline gesture multitouch paths.json'],
    'key': ['frostline key return', 'frostline key back', 'frostline key back --expect-visible "Home"'],
    'relaunch': ['frostline relaunch', 'frostline relaunch --clear-state'],
    'setup': ['frostline setup --status --json', 'frostline setup --verify'],
    'update': ['frostline update', 'frostline update --list', 'frostline update --from ./frostline-kit.tar --sha256 HEX', 'frostline update --rollback'],
    'mcp': ['frostline mcp --connect', 'claude mcp add frostline -- ssh USER@BOX frostline mcp'],
    'version': ['frostline --version'],
}

# The release a verb or flag first shipped in, for the ones added from 4.37.5 on: `help --json` carries it as `since`, and
# the agent docs mark the same verbs. An agent on an older kit sees from `frostline --version` what it does not have yet.
# The first-hour path, kept once: `frostline help first-hour` prints it, it includes code-mode examples, and the agent
# docs show the same commands (tests/test_first_hour.py holds the three together). Each step: what it is for, the command,
# the MCP tool with arguments that fit its schema, and how to tell it worked.
FIRST_HOUR = [{'goal': 'check the machine',
  'cli': 'frostline doctor --json',
  'ok_when': 'ok is true; otherwise do what next says and run it again'},
 {'goal': 'add your build (once per build: .app, .zip or .tar.gz)',
  'cli': 'frostline app add MyApp.app',
  'ok_when': 'the result names the app; frostline app list lists it'},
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
  'cli': 'frostline tap "Sign in" --wait 5',
  'ok_when': 'ok is true; a missing label fails with what is visible instead',
  'tool': 'execute',
  'arguments': {'script': 'console.log(d.tap({label: "Sign in", wait: 5}));'}},
 {'goal': 'wait on a condition, never on a clock',
  'cli': 'frostline wait "Loading" --gone --timeout 20',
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
  'cli': 'frostline frame stats --seconds 5 --json',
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
# Before step 1, on a laptop (Mac or Linux): log in once with the invite your admin made (`sudo frostline team add NAME`
# on the box prints the install line, which logs in), so every step below runs from there with laptop paths (no ssh, no scp in your hands).
FIRST_HOUR_LAPTOP = {'goal': 'from a laptop: log in once with the invite your admin made (no ssh, no repo checkout)',
                     'cli': 'curl -q -fsS --pinnedpubkey sha256//PIN -k https://BOX:PORT/i/XXXX-XXXX | sh   (the install line your admin gave you)',
                     'then': 'app add and up take a local .app (uploaded). doctor, frame stats and run show are box-only: run those over ssh'}
FIRST_HOUR_RULES = [
    'Wait on a condition (wait LABEL, tap --wait, wait --still, wait --for ...), never on a clock and never '
    'in a loop around look, status or a device list.',
    'Check, do not guess: put --expect-visible on the action (tap also takes --expect-gone and --expect-change) or run '
    'expect after it.',
    'Ask the command, not the files: status, device list, run show, logs --run last, doctor, gc --dry-run. Every failure has error, '
    'message and next (what to run next).',
]


def session_limit_line(limit):
    return 'Session length: --minutes 1 to %d, or exactly %s; %s.' % (limit['max'], ' or '.join(str(x) for x in limit['also']), limit['why'])


def first_hour(version=None, limit=None, *, mcp_install='frostline mcp install --device you'):
    """the first-hour path as one object (frostline help first-hour --json; MCP first_hour). limit = session_limit()"""
    out = {'ok': True, 'cmd': 'help', 'topic': 'first-hour', 'version': version, 'laptop': dict(FIRST_HOUR_LAPTOP, mcp_install=mcp_install),
           'steps': [dict(step=i + 1, **st) for i, st in enumerate(FIRST_HOUR)], 'rules': list(FIRST_HOUR_RULES),
           'more': 'frostline help --json   (every verb, option and example)',
           'then': 'help loop: the loop and the one-call form of the sequences you will repeat'}
    if limit:   # tooling r8: say the limit where an agent reads first, not at the failed launch
        out['limits'] = {'session_minutes': {'max': limit['max'], 'also': limit['also'], 'why': limit['why']}}
        out['rules'].append(session_limit_line(limit))
    return out


def first_hour_lines(limit=None, *, mcp_install='frostline mcp install --device you'):
    w = max(len(st['cli']) for st in FIRST_HOUR)
    out = ['From a laptop, once: %s' % FIRST_HOUR_LAPTOP['cli'], '  (%s)' % FIRST_HOUR_LAPTOP['then'],
           'Add Frostline to your agents (Claude Code, Codex, Cursor): %s' % mcp_install, '', 'The first hour, in order:', '']
    out += ['  %2d  %s   %s' % (i + 1, st['cli'].ljust(w), st['goal']) for i, st in enumerate(FIRST_HOUR)]
    out += ['', 'Three rules:'] + ['  - ' + r for r in FIRST_HOUR_RULES]
    if limit:
        out += ['', session_limit_line(limit)]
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
    {'goal': 'reach the screen you work on', 'cli': 'frostline test flow open-dev.yaml',
     'note': 'the local client sends the flow and its dependencies to the selected device'},
    {'goal': 'act and check in the same call, no wait and no second look',
     'cli': 'frostline tap "Open" --expect-visible "Details"',
     'note': 'with --expect-* the call waits and checks; exit 16 says what is on screen instead. Without it an action returns when it took effect and the next look or action waits for the screen to settle'},
    {'goal': 'validate the flow from your repository', 'cli': 'frostline test flow open-dev.yaml --dry-run',
     'note': 'check it against the supported steps before driving the device'},
    {'goal': 'connect your running backend', 'cli': 'frostline net forward 8081',
     'note': 'start the backend in your terminal or CI job and a forward you start is the consent; targets stay on your loopback'},
]
LOOP_FORMS = [{'name': 'say: tap a field, type, send',
  'cli': 'frostline type "hello" --into "Message" --submit',
  'instead_of': 'tap, type, key return (20 times in two days of one agent)',
  'tool': 'execute',
  'arguments': {'script': 'd.type({text: "hello", target: "Message", submit: "return"}); console.log(d.look());'}},
 {'name': 'act, settle and look once',
  'cli': 'frostline tap "Open" --expect-change && frostline look',
  'instead_of': 'wait --still, look, look and comparing the two by eye',
  'tool': 'execute',
  'arguments': {'script': 'd.tap({label: "Open"}); console.log(d.look());'}},
 {'name': 'tap a ref, wait for a late tab, return only buttons',
  'cli': 'frostline run check.ts',
  'instead_of': 'multiple calls and a tree filter. Use a ref from the current filtered look',
  'tool': 'execute',
  'arguments': {'script': 'd.tap({ref: "@e1~s42"}); d.tap({label: "Past", wait: 30}); console.log(d.look({only: "buttons"}));'}},
 {'name': 'reach a screen after launch: the dev launcher, a menu, sign-in',
  'cli': 'frostline up MyApp && frostline test flow open-dev.yaml',
  'instead_of': 'up, tap, wait, tap, wait and a shell script',
  'tool': 'execute',
  'arguments': {'script': 'd.up({app: "MyApp"}); console.log(d.status());'}}]
LOOP_FLOW = [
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
    'Keep shared flows in your app repository and review them like code.',
    'End each flow with an assertion about the screen it reaches.',
    'Put passwords, tokens and keys in a mode-600 --env-file and reference them with ${NAME}.',
]


def loop(version=None):
    """the loop as one object (frostline help loop --json)"""
    return {'ok': True, 'cmd': 'help', 'topic': 'loop', 'version': version, 'steps': [dict(step=i + 1, **st) for i, st in enumerate(LOOP)],
            'one_call_forms': [dict(f) for f in LOOP_FORMS], 'flow_example': list(LOOP_FLOW), 'flow_notes': list(LOOP_FLOW_NOTES), 'rules': list(LOOP_RULES),
            'more': 'frostline help first-hour   (the first hour)   frostline help --json   (every verb, option and example)'}


LOOP_FLOW_NOTES = [
    'appId is the bundle id of the app on the device.',
    'Pass ${DEV_URL} with frostline test flow open-dev.yaml -e DEV_URL=... for nonsecret values.',
    'Wait for a condition with extendedWaitUntil and finish with assertVisible.',
]


def loop_lines():
    out = ['The loop: change code, get it on the device, reach the screen, act, check, repeat.',
           'Do the repeated parts in one call, with no model turn between them.', '']
    out += ['  %d  %s   %s' % (i + 1, st['cli'], st['goal']) for i, st in enumerate(LOOP)]
    out += ['', 'Common sequences and their one-call forms:']
    for f in LOOP_FORMS:
        out += ['', '  %s' % f['name'], '    (instead of %s)' % f['instead_of']] + ['    ' + l for l in f['cli'].splitlines()]
    out += ['', 'A Maestro flow file (open-dev.yaml):'] + ['    ' + l for l in LOOP_FLOW]
    out += ['  (%s)' % n for n in LOOP_FLOW_NOTES]
    out += [''] + ['  - ' + r for r in LOOP_RULES]
    return out + ['', 'First hour: frostline help first-hour    Every verb: frostline help --json']


SINCE = {
    'expect': '4.37.5', 'help': '4.37.5',
    'wait': '4.37.6', 'look': '4.37.6', 'gc': '4.37.6', 'run': '4.37.6',
}
SINCE_FLAGS = {   # (verb, flag): release
    ('up', '--minutes'): '4.37.5',          # any whole number of minutes
    ('record', '--native'): '4.37.5',
    ('tap', '--expect-visible'): '4.37.5',  # and the other --expect-* options, on every input verb
    ('down', '--all'): '4.37.6', ('logs', '--run'): '4.37.6', ('logs', '--service'): '4.37.6',
    ('record', '--status'): '4.37.6', ('record', '--start-on-motion'): '4.37.6', ('expect', '--pixel'): '4.37.6',
    ('tap', '--strict'): '4.37.6',
    ('up', '--timezone'): '4.37.6',
}


def fill_examples(p):
    """give every verb without its own examples the ones in EXAMPLES (shown by --help and help --json)"""
    for name, sp in public_verbs(p).items():
        if name in EXAMPLES and not (sp.epilog and sp.epilog.startswith('examples:')):
            sp.formatter_class = argparse.RawDescriptionHelpFormatter
            sp.epilog = 'examples:\n' + '\n'.join('  ' + l for l in EXAMPLES[name])


# one line for the verbs whose parser has no summary (help --json and help --all show every verb with one)
SUMMARIES = {
    'down': 'stop the app and its device',
    'status': 'is something running, since when, how long it has left, shared-cache state',
    'tap': 'tap a label, a point, or visible text with --text',
    'swipe': 'swipe from one point to another over MS (app time)', 'record': 'record every presented frame (and a video with --video)',
    'type': 'type text into the focused field',
    'key': 'press a key or chord (return, escape, ctrl+left), or go back with key back', 'gesture': 'pinch, rotate, drag after a hold, or multitouch from a plan',
    'logs': "the app's logs: JS console, native stderr, stdout",
    'relaunch': 'restart the app process on the running device', 'doctor': 'check this machine: kit, namespace service, systemd --user, CPUs, disk',
}


GLOBAL_FLAGS = [
    {'flags': ['--json'], 'help': 'one JSON object on stdout (the default when stdout is not a terminal)'},
    {'flags': ['--device'], 'value': 'NAME', 'help': 'run the verb against this device (or FROSTLINE_DEVICE); `up --device auto` takes a free one; with neither, plain verbs follow the newest live device a plain `up` used; the solo session wins when it is live'},
    {'flags': ['-v', '--verbose'], 'help': 'more progress on stderr'},
    {'flags': ['-q', '--quiet'], 'help': 'no progress on stderr'},
    {'flags': ['-h', '--help'], 'help': 'help for the verb, anywhere on the line; --help-all adds diagnostic options'},
]

UNITS = {
    'points': 'x/y are points of the device screen (pixels at 1x; default 402x874), whatever the screen scale',
    'ms': 'durations of input verbs are milliseconds of APP time (under --time-scale N they take N times longer on the wall)',
    'timeout': '--timeout values are seconds; wait / wait --still count app time',
    'minutes': 'up --minutes is wall-clock minutes, any whole number 1..%d' % MINUTES_MAX,
}

_UNIT_BY_DEST = {'ms': 'ms (app time)', 'hold_ms': 'ms (app time)', 'duration': 'ms (app time)', 'gap': 'ms (app time)',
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
        if not name.count(' '):   # the leaves of a group: `app add` is a verb of its own, with its own options
            sums = {ca.dest: ca.help for ca in sub._choices_actions}
            v['subcommands'] = [dict(_verb('%s %s' % (name, n), sub.choices[n], sums.get(n)), path=[name, n]) for n in sorted(sub.choices)]
    if name == 'up':  # its grammar has no defaults (None = not said, so that the app's recipe can speak): the launch's own
        from frostline_commands.up_plan import UP_DEFAULTS

        defaults = dict(UP_DEFAULTS)
        for d in args:
            if d['name'] in defaults:
                d['default'] = defaults[d['name']]
    return v


def help_json(p, exit_codes=None, version=None, only=None, limit=None):
    """the whole CLI surface as one object: verbs with their options (type, default, choices, unit), examples, global flags,
    units and exit codes. `only` = one verb."""
    import frostline_ext as EXT

    sub = _sub(p)
    summaries = {ca.dest: ca.help for ca in (sub._choices_actions if sub is not None else [])}
    verbs = [_verb(n, sp, summaries.get(n)) for n, sp in public_verbs(p).items()]
    verbs += [{'name': n, 'summary': s, 'args': [], 'own_parser': True, 'examples': list(EXAMPLES.get(n, []))}
              for n, s in EXTRA_VERBS.items()]
    for verb in verbs:
        if verb['name'] in SINCE:
            verb['since'] = SINCE[verb['name']]
    if only:
        verbs = [v for v in verbs if v['name'] == only]
    out = {'ok': True, 'cmd': 'help', 'verbs': verbs, 'global_flags': GLOBAL_FLAGS, 'units': UNITS,
           'output': 'every verb prints one JSON object on stdout when piped or with --json; '
           'ok=false carries error, message and next (the command to run next)'}
    extensions = [row for row in EXT.shipped_extensions() if not only or row['name'] == only]
    if extensions:
        out['extensions'] = extensions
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
