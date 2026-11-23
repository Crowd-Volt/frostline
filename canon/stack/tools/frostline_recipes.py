"""frostline_recipes.py (agent-loop lane): `frostline recipe list`, `frostline recipe NAME` and `frostline recipe save`.

A recipe is a Maestro-subset flow kept in the app's repository (`.frostline/recipes/NAME.yaml`, see frostline_project.py).
`recipe NAME` is `frostline flow FILE` with the project's app as the default `--app`, and an answer that says, on a failure, which
step of which recipe no longer matches, what it expected, and what is on the screen instead, with the file to edit.
`recipe save NAME --last N` writes the current session's last N recorded actions (its agent-calls journal) as a new recipe.

The flow itself is the existing runner (no change to step semantics). This module only resolves names, builds the flow's
arguments, turns journal rows into steps, and shapes the answers; the installed client calls it as the caller (it can read the
project, the service user cannot).
"""
import json
import os
import re
import secrets as _secrets
import stat
from pathlib import Path

import frostline_project as P

# options `recipe NAME` passes to `flow` unchanged (value options take the next word)
FLOW_VALUE_OPTS = ('-e', '--env', '--env-file', '--app', '--app-id', '--output', '--variant', '--status-bar-time')
FLOW_FLAGS = ('--strict', '--dry-run', '--observe')
RESERVED = ('list', 'save')   # `recipe list` / `recipe save` are commands; such a recipe file is reached by its path with `flow`
MAX_SHOWN = 30         # labels of the screen a failure shows


class RecipeError(Exception):
    def __init__(self, kind, message, **extra):
        super().__init__(message)
        self.kind, self.message, self.extra = kind, message, extra



def check_run_env(row, opts):
    """A run script can override only variables named by the selected flow's header."""
    if not opts:
        return
    import yaml
    try:
        with open(row['file'], encoding='utf-8') as stream:
            contents = stream.read(P.MAX_RECIPE_BYTES + 1)
        if len(contents) > P.MAX_RECIPE_BYTES:
            raise ValueError
        header = next(yaml.safe_load_all(contents), None)
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise RecipeError('usage', 'cannot read the recipe variable declarations') from error
    allowed = header.get('env') if isinstance(header, dict) else None
    if not isinstance(allowed, dict):
        allowed = {}
    for flag, assignment in zip(opts[::2], opts[1::2]):
        if flag != '-e' or assignment.partition('=')[0] not in allowed:
            raise RecipeError('usage', 'run can set only recipe variables declared in env')

def split_args(rest):
    """(name or None, flow options) of the words after `recipe`: the name is the first word that is not an option or an option's value"""
    name, opts, k = None, [], 0
    while k < len(rest):
        word = rest[k]
        opt = word.split('=', 1)[0]
        if opt in FLOW_VALUE_OPTS:
            opts.append(word)
            if '=' not in word and k + 1 < len(rest):
                k += 1
                opts.append(rest[k])
        elif opt in FLOW_FLAGS:
            opts.append(word)
        elif word.startswith('-'):
            raise RecipeError('usage', 'recipe has no option %s' % word, next='frostline help recipe')
        elif name is None:
            name = word
        else:
            raise RecipeError('usage', 'recipe takes one name (got %s and %s)' % (name, word), next='frostline recipe list')
        k += 1
    return name, opts


def listing(sm):
    """the answer of `recipe list`"""
    out = {'ok': True, 'action': 'list', 'project': None, 'recipes': []}
    if sm:
        out.update(P.public(sm))
        out['project'] = sm.get('project')
    rows = out['recipes']
    if rows:
        default = (sm.get('settings') or {}).get('default_recipe')
        out['next'] = 'frostline recipe %s' % (default if default and P.find_recipe(sm, default) else rows[0]['name'])
    else:
        out['message'] = ('no recipes here: a recipe is a Maestro flow in .frostline/recipes/NAME.yaml of the app repository '
                          '(or ~/.frostline/recipes/ for your own scratch ones)')
        out['next'] = 'frostline help loop'
    return out


def resolve(sm, name):
    """(row, flow arguments) of the recipe NAME, or a RecipeError that lists the names that exist"""
    if name is None:
        default = ((sm or {}).get('settings') or {}).get('default_recipe')
        if not default:
            raise RecipeError('usage', 'say which recipe to run (or set default_recipe in .frostline/project.yaml)',
                              next='frostline recipe list', recipes=[r['name'] for r in (sm or {}).get('recipes', [])])
        name = default
    row = P.find_recipe(sm, name)
    if row is None:
        names = [r['name'] for r in (sm or {}).get('recipes', [])]
        close = [n for n in names if name.lower() in n.lower() or n.lower() in name.lower()]
        raise RecipeError('not-found', 'no recipe called %s here%s' % (name, ('; recipes: ' + ', '.join(names)) if names else
                          ' (no .frostline/recipes folder is in reach of this folder or your home)'),
                          next='frostline recipe %s' % (close[0] if close else 'list'), recipes=names)
    return row


def flow_args(row, opts, sm):
    """(`flow FILE` and the options, the project's app when it is to be the default --app else None)"""
    app = ((sm or {}).get('settings') or {}).get('app')
    given = any(o == '--app' or o.startswith('--app=') for o in opts)
    return ['flow', row['file']] + list(opts), (app if app and not given else None)


CHECK_CMDS = ('assertVisible', 'assertNotVisible', 'assertTrue', 'assertWithAI', 'assertNoDefectsWithAI', 'extendedWaitUntil')


def _unchecked(report):
    """Use command counts for a dry run and execution rows for a completed flow."""
    if report.get('dry_run'):
        commands = report.get('commands')
        return isinstance(commands, dict) and bool(commands) and not any(commands.get(cmd) for cmd in CHECK_CMDS)
    steps = report.get('steps')
    return isinstance(steps, list) and bool(steps) and not any(
        st.get('cmd') in CHECK_CMDS for st in steps if isinstance(st, dict))


def _expected(report, step):
    """what the failing step wanted: its command and selector from the flow's own report"""
    for st in report.get('steps') or []:
        if str(st.get('n')) == str(step):
            return {'command': st.get('cmd'), 'target': st.get('arg')}
    return None


def shape(report, row, injected_app=None):
    """add `recipe` to a flow's answer; on a failure say which step, what it expected and what is on screen, and where to edit.
    The flow's own fields (steps, output, device, exit status) stay."""
    if not isinstance(report, dict):
        return report
    info = {'name': row['name'], 'file': row['file'], 'where': row['where']}
    if injected_app:
        info['app'] = injected_app
    out = dict(report, recipe=info)
    if report.get('ok') is not False:
        out['next'] = out.get('next') or ('frostline recipe %s' % row['name'] if out.get('dry_run')
                                          else 'the recipe passed: look   (frostline look)')
        if _unchecked(report):
            out['unchecked'] = True
            out['warning'] = 'no step of this recipe checks the screen (an assertVisible or an extendedWaitUntil): it passes on any screen. End it on an assert of the screen it reaches.'
        return out
    failure = report.get('failure') or {}
    step = failure.get('step')
    if step is None:
        return out
    seen = [x for x in (report.get('visible') or []) if isinstance(x, str)]
    shown = list(dict.fromkeys(seen))[:MAX_SHOWN]
    expected = _expected(report, step)
    info.update(step=step, command=failure.get('cmd'), expected=expected, actual={'visible': shown},
                passed=report.get('passed'))
    if len(set(seen)) > MAX_SHOWN:
        info['actual']['more'] = len(set(seen)) - MAX_SHOWN
    if failure.get('screenshot'):
        info['screenshot'] = failure['screenshot']
    what = str(failure.get('error') or '').split('; visible:')[0].strip()
    out['message'] = 'recipe %s: step %s (%s) no longer matches%s' % (row['name'], step, failure.get('cmd'), ': ' + what if what else '')
    out['next'] = ('step %s (%s) of %s no longer matches this screen: edit that step (or add a step that gets here), then '
                   'frostline recipe %s. What is on screen: frostline look' % (step, failure.get('cmd'), row['file'], row['name']))
    return out


def wants_retry_without_app(report, injected):
    """the project's app was only a default: when the session that is up was started another way (up --app PATH), the flow
    refuses to switch builds. The recipe then runs on the session as it is."""
    return bool(injected and isinstance(report, dict) and report.get('ok') is False and report.get('error') == 'unsupported'
                and re.search(r'active (app build|session)|another app', str(report.get('message') or '')))


def listing_lines(out):
    """`recipe list` as text"""
    rows = out.get('recipes') or []
    if not rows:
        return [out.get('message', 'no recipes here'), 'Next: %s' % out.get('next', 'frostline help loop')]
    lines = ['%d recipe%s%s:' % (len(rows), '' if len(rows) == 1 else 's', ' in %s' % out['project'] if out.get('project') else '')]
    width = max(len(r['name']) for r in rows)
    lines += ['  %s  %s%s%s' % (r['name'].ljust(width), r.get('description') or '(no description: add "# what it does" as its first line)',
                               '   [yours, on this box]' if r.get('where') == 'box' else '',
                               '   ! no step checks the screen' if r.get('checks') is False else '') for r in rows]
    pf = out.get('project_file') or {}
    if pf:
        lines.append('project file: ' + ', '.join('%s=%s' % kv for kv in sorted(pf.items())))
    for problem in out.get('project_file_problems') or []:
        lines.append('project file problem: ' + problem)
    return lines + ['Next: %s' % out['next']]


def run_lines(out):
    """a `recipe NAME` answer as text"""
    rec = out.get('recipe') or {}
    if out.get('ok') is not False:
        if out.get('dry_run'):
            lines = ['+ recipe %s would run %d step%s' % (rec.get('name'), out['steps'], '' if out['steps'] == 1 else 's')]
            return lines + (['  ! ' + out['warning']] if out.get('warning') else [])
        lines = ['+ recipe %s: %s step%s passed%s' % (rec.get('name'), out.get('passed'), '' if out.get('passed') == 1 else 's',
                                                      ' (%.1f s)' % out['flow_s'] if out.get('flow_s') else '')]
        return lines + (['  ! ' + out['warning']] if out.get('warning') else [])
    lines = ['x %s' % (out.get('message') or 'recipe %s: %s' % (rec.get('name'), out.get('error')))]
    if rec.get('step') is not None:
        exp = rec.get('expected') or {}
        lines += ['  step %s (%s) of %s' % (rec['step'], rec.get('command'), rec.get('file')),
                  '  expected: %s %s' % (exp.get('command'), exp.get('target')),
                  '  on screen: %s%s' % (', '.join((rec.get('actual') or {}).get('visible', [])),
                                         ' and %d more' % rec['actual']['more'] if (rec.get('actual') or {}).get('more') else '')]
        if rec.get('screenshot'):
            lines.append('  screenshot: %s' % rec['screenshot'])
    return lines + ['Next: %s' % out.get('next', 'frostline look')]


# ---------------------------------------------------------------------------
# `frostline recipe save NAME --last N` (tooling r31): the current session journal (agent-calls.jsonl, one row per CLI
# call, written by transcript() in frostline.py) becomes a recipe. The last N successful input actions are the steps, in
# order; read-only inspections (look, ui-tree, screenshot, ...) are skipped (with --include-reads they stay in place as
# comments); an action with no flow step (a rotate, a pinch) is counted and reported, never written. A secret typed with
# `type --secret` is journaled redacted ('<secret: N chars>'), and any text typed into a secure field (into.secure, or
# the keys typed after one) is redacted here too: the step takes a ${SECRET_n} placeholder declared in the header env, so
# the raw text is never written. Same rows in, same bytes out: the file carries no times and no hosts.

SAVE_MARKER = '# saved by frostline recipe save'
SAVE_LAST_DEFAULT = 20
SAVE_LAST_MAX = 500
JOURNAL_TAIL = 8 << 20      # the journal scan reads at most this much of the tail
SECRET_TEXT_RE = re.compile(r'^<secret: \d+ chars>$')

# journal verbs that watch but never change the screen: skipped unless --include-reads (then kept as comments)
SAVE_READS = {'look', 'ui-tree', 'screenshot', 'status', 'find', 'ocr', 'locate', 'apps', 'devices', 'ps', 'logs',
              'expect', 'compare', 'motion', 'stats', 'doctor', 'report', 'wait-for', 'view', 'watch', 'listen',
              'version', 'help', 'run', 'project', 'skill', 'check'}
# session and tooling verbs around the actions (the recipe's appId header replaces the launch): silently not steps
SAVE_SESSION = {'up', 'down', 'relaunch', 'restart-app', 'stop', 'add', 'remove', 'use', 'dev', 'svc', 'job', 'wait',
                'gc', 'update', 'client', 'mcp', 'flow', 'recipe', 'do', 'explore', 'record', 'take', 'sandbox',
                'boot', 'erase', 'mount', 'unmount', 'services', 'cache', 'pr_check'}


def _save_point(x, y):
    return '%g,%g' % (round(float(x), 1), round(float(y), 1))


SECURE_FIELD_LABEL = '<secure field>'
SECURE_DOTS = frozenset('\u2022\u25cf\u25aa*')


def _is_bullet_field(val):
    return isinstance(val, str) and bool(val) and set(val) <= SECURE_DOTS


def _is_secure_label(label):
    return isinstance(label, str) and label.strip().lower() == SECURE_FIELD_LABEL


def _tap_target(result):
    """a label selector when the call named one (a secure field uses its point when available), else the tapped point"""
    label = result.get('label')
    if not label and result.get('via') == 'label':   # tap --text: the matched node's own label
        label = result.get('text')
    x, y = result.get('x'), result.get('y')
    if x is None:
        point = result.get('tap') or result.get('at')   # tap-label / hold report [x, y]
        x, y = (point + [None])[:2] if isinstance(point, list) else (None, None)
    if label and not (_is_secure_label(label) and x is not None and y is not None):
        return label
    return {'point': _save_point(x, y)} if x is not None and y is not None else (label or None)


def _secret_step(secrets):
    name = 'SECRET_%d' % (len(secrets) + 1)
    secrets.append(name)
    return {'inputText': '${%s}' % name}


def _type_steps(result, secrets, focus=None):
    """type [--into LABEL] [--replace] [--submit KEY]: the focus tap (only if it happened), the text, the submit key.
    Fail-closed (tooling r32): literal text is emitted ONLY when the receipt explicitly records field_secure is False
    with no secure evidence. True, 'unknown', missing field_secure, observer text without classification, missing tree,
    and --last windows omitting an earlier tap all emit ${SECRET_n}."""
    text = result.get('text')
    if not isinstance(text, str):
        return None
    steps = []
    into = result.get('into') or {}
    fs = result.get('field_secure')
    has_secure_evidence = (
        SECRET_TEXT_RE.match(text) is not None
        or fs is True
        or bool(into.get('secure'))
        or _is_secure_label(into.get('label'))
        or result.get('compare') in ('hash', 'length')
        or _is_bullet_field(result.get('field'))
        or (not into and bool(focus and focus.get('secure')))
    )
    proved_plain = (fs is False) and not has_secure_evidence
    secure = not proved_plain
    if focus is not None:
        focus['secure'] = secure
    if into.get('tapped'):
        label = into.get('label')
        c = into.get('c')
        has_pt = isinstance(c, list) and len(c) == 2 and c[0] is not None and c[1] is not None
        if (_is_secure_label(label) or (into.get('secure') and not label)) and has_pt:
            steps.append({'tapOn': {'point': _save_point(c[0], c[1])}})
        elif label:
            steps.append({'tapOn': label})
        elif has_pt:
            steps.append({'tapOn': {'point': _save_point(c[0], c[1])}})
    if result.get('replaced'):
        steps.append({'eraseText': {'charactersToErase': 100}})
    if proved_plain:
        steps.append({'inputText': text})
    else:
        steps.append(_secret_step(secrets))
    submit = result.get('submit') or {}
    if submit.get('key'):
        steps.append({'pressKey': str(submit['key'])})
    return steps


def _save_step(verb, result, secrets, focus=None, argv=None):
    """the flow steps for one successful journal row, [] for a verb that is no step, None for one that cannot be saved.
    `focus` ({'secure': bool}) carries, oldest row first, whether the last tapped/typed field was a secure one."""
    if focus is not None and verb != 'key' and verb != 'type':
        focus['secure'] = False   # a tap, swipe or back moves the focus: the next keys are not known to be secret
    if verb in ('tap', 'tap-label', 'double-tap', 'hold'):
        if verb == 'hold' and result.get('to'):
            return None   # a drag: no flow step
        if focus is not None:
            tapped_secure = (bool(result.get('secure'))
                             or _is_secure_label(result.get('label'))
                             or (isinstance(argv, list) and any(_is_secure_label(w) for w in argv[1:])))
            focus['secure'] = tapped_secure
        target = _tap_target(result)
        if target is None:
            return None
        cmd = {'tap': 'tapOn', 'tap-label': 'tapOn', 'double-tap': 'doubleTapOn', 'hold': 'longPressOn'}[verb]
        return [{cmd: target}]
    if verb == 'type':
        steps = _type_steps(result, secrets, focus)
        return steps if steps else None
    if verb == 'key':
        if result.get('timeline') or result.get('state'):
            return None   # --timeline / --down / --up: no single flow step
        key = result.get('key')
        if key and len(str(key)) == 1 and ((focus and focus.get('secure')) or result.get('secure')
                                           or (result.get('into') or {}).get('secure')):
            return [_secret_step(secrets)]   # a character typed into a secure field is never written
        return [{'pressKey': str(key)}] if key else None
    if verb == 'back':
        return [{'back': None}]
    if verb == 'scroll':
        return [{'scroll': None}]
    if verb == 'swipe':
        start, end = result.get('from'), result.get('to')
        if not (isinstance(start, list) and isinstance(end, list) and len(start) == len(end) == 2):
            return None
        step = {'start': _save_point(*start), 'end': _save_point(*end)}
        if result.get('duration_ms'):
            step['duration'] = int(result['duration_ms'])
        return [{'swipe': step}]
    return None


def rows_from_journal(path, tail=JOURNAL_TAIL):
    """(rows newest-first, scanned bytes, complete) of a session's agent-calls journal; a row is {'argv', 'result', ...}"""
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as stream:
            stream.seek(max(0, size - tail))
            data = stream.read()
    except OSError:
        return [], 0, True
    lines = data.splitlines()
    if size > len(data):
        lines = lines[1:]   # the first line of a tail read is partial
    rows = []
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get('result'), dict):
            rows.append(row)
    return rows, len(data), size <= len(data)


def steps_from_rows(rows, last, include_reads=False):
    """the save payload of journal rows (newest first): {'items': [['step', {...}] | ['read', verb], ...] oldest first,
    'secrets': [...], 'skipped': {...}}. The last `last` successful input actions are the steps; a failed call and a
    session verb are never a step. The rows are converted oldest first so a secure field's focus is known to the keys
    typed after it, and the ${SECRET_n} numbers follow the order of the recipe."""
    secrets = []
    skipped = {'read_only': 0, 'session': 0, 'unsupported': {}}
    actions = 0
    picked = []   # newest first: ['read', verb] | ['act', verb, result]
    for row in rows:
        if actions >= last:
            break
        result = row['result']
        verb = result.get('cmd')
        if result.get('ok') is not True and result.get('injector') != 'done':
            continue   # only successful calls are saved
        if verb in SAVE_READS:
            skipped['read_only'] += 1
            if include_reads:
                picked.append(['read', verb])
            continue
        if verb in SAVE_SESSION:
            skipped['session'] += 1
            continue
        actions += 1
        picked.append(['act', verb, result, row.get('argv')])
    items, focus = [], {'secure': False}
    for entry in reversed(picked):
        if entry[0] == 'read':
            items.append(['read', entry[1]])
            continue
        steps = _save_step(entry[1], entry[2], secrets, focus, entry[3])
        if steps is None:
            skipped['unsupported'][entry[1]] = skipped['unsupported'].get(entry[1], 0) + 1
            continue
        items.extend(['step', st] for st in steps)
    out = {'items': items, 'secrets': secrets,
           'skipped': {k: v for k, v in skipped.items() if v}}
    if actions < last:
        out['actions_found'] = actions
    return out


def split_save_args(rest):
    """(name, opts) of the words after `recipe save`: NAME, --last N, --out PATH, --app-id ID, --include-reads"""
    name, opts, k = None, {'last': SAVE_LAST_DEFAULT}, 0
    while k < len(rest):
        word = rest[k]
        opt = word.split('=', 1)[0]
        if opt in ('--last', '--out', '--app-id'):
            if '=' in word:
                value = word.split('=', 1)[1]
            elif k + 1 < len(rest):
                k += 1
                value = rest[k]
            else:
                raise RecipeError('usage', 'recipe save: %s needs a value' % opt, next='frostline recipe save NAME --last 20')
            opts[opt[2:].replace('-', '_')] = value
        elif opt == '--include-reads':
            opts['include_reads'] = True
        elif word.startswith('-'):
            raise RecipeError('usage', 'recipe save has no option %s' % word, next='frostline recipe save NAME --last 20')
        elif name is None:
            name = word
        else:
            raise RecipeError('usage', 'recipe save takes one name (got %s and %s)' % (name, word))
        k += 1
    if name is None:
        raise RecipeError('usage', 'recipe save needs a name for the recipe', next='frostline recipe save NAME --last 20')
    try:
        opts['last'] = int(opts['last'])
    except (TypeError, ValueError):
        raise RecipeError('usage', '--last is a count of actions (1..%d)' % SAVE_LAST_MAX) from None
    if not 1 <= opts['last'] <= SAVE_LAST_MAX:
        raise RecipeError('usage', '--last is 1..%d' % SAVE_LAST_MAX)
    return name, opts


def save_dest(sm, name, out=None):
    """(path, where) the recipe is written to: --out, else the project's .frostline/recipes/, else the account's scratch folder"""
    if not P.NAME_RE.match(name) or name in RESERVED:
        raise RecipeError('usage', 'a recipe name is 1-64 word characters (got %r)' % name, next='frostline recipe save NAME --last 20')
    if out:
        dest = Path(os.path.expanduser(out))
        if dest.is_dir():
            raise RecipeError('usage', '--out is the file to write, not a folder', next='frostline recipe save %s --out %s' % (name, dest / (name + '.yaml')))
        return dest, 'out'
    if sm and sm.get('project'):
        return P.recipe_folder(sm['project']) / (name + '.yaml'), 'project'
    return P.box_folder() / (name + '.yaml'), 'box'


def recipe_document(app_id, items, secrets):
    """the recipe file's text: marker, header (appId, env placeholders), '---', one line per step. Deterministic."""
    import yaml
    header = {}
    if app_id:
        header['appId'] = app_id
    if secrets:
        header['env'] = {name: '' for name in secrets}
    lines = [SAVE_MARKER]
    if header:
        lines.append(yaml.safe_dump(header, sort_keys=False, allow_unicode=True).rstrip('\n'))
    lines.append('---')
    for kind, payload in items:
        if kind == 'read':
            lines.append('# frostline %s   (read-only: not a recipe step)' % payload)
        else:
            lines.append(yaml.safe_dump([payload], sort_keys=False, default_flow_style=False, allow_unicode=True)
                         .replace(': null\n', '\n').rstrip('\n'))
    return '\n'.join(lines) + '\n'


def _first_line_of(dest):
    """the first line of an existing recipe file, None when there is none. A symlink (a dangling one too) or anything
    that is not a plain file is refused, never followed: the writer is the caller's, the repo may not be theirs."""
    try:
        st = os.lstat(dest)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise RecipeError('usage', 'cannot inspect %s (%s)' % (dest, error.strerror or 'error')) from None
    if stat.S_ISLNK(st.st_mode):
        raise RecipeError('exists', '%s is a symlink: it is kept, never written through' % dest,
                          next='frostline recipe save NAME --out OTHER.yaml   (or remove the link)')
    if not stat.S_ISREG(st.st_mode):
        raise RecipeError('exists', '%s exists and is not a plain file: it is kept' % dest,
                          next='frostline recipe save NAME --out OTHER.yaml')
    try:
        fd = os.open(dest, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise RecipeError('exists', 'cannot read %s (%s): it is kept' % (dest, error.strerror or 'error')) from None
    try:
        return os.read(fd, 512).decode('utf-8', errors='replace').split('\n', 1)[0]
    finally:
        os.close(fd)


def write_recipe(dest, text):
    """write the file (folders made as needed). A hand-written recipe of the same name is never overwritten: only a file
    this command wrote before (its first line is the marker) is replaced. A symlink at the file, at its folder or at the
    project's .frostline folder is refused; the write goes to a temporary file in the same folder and is renamed in."""
    data = text.encode('utf-8')
    if len(data) > P.MAX_RECIPE_BYTES:
        raise RecipeError('usage', 'the recipe would be %d bytes (a recipe loads up to %d): save fewer actions'
                          % (len(data), P.MAX_RECIPE_BYTES), next='frostline recipe save NAME --last %d' % SAVE_LAST_DEFAULT)
    dest = Path(dest)
    parents = [dest.parent] + ([dest.parent.parent] if dest.parent.name == 'recipes' else [])
    for folder in parents:
        if folder.is_symlink():
            raise RecipeError('exists', '%s is a symlink: a recipe is never written through it' % folder,
                              next='frostline recipe save NAME --out OTHER.yaml')
    first = _first_line_of(dest)
    if first is not None and first.rstrip('\r') != SAVE_MARKER:
        raise RecipeError('exists', '%s exists and is not a saved recipe: it is kept' % dest,
                          next='frostline recipe save NAME --out OTHER.yaml   (or edit %s)' % dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / ('.%s.%s.tmp' % (dest.name, _secrets.token_hex(6)))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666)   # the umask decides, as write_text did
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return len(data)


def save_answer(name, dest, where, payload, app_id):
    """the `recipe save` answer (the payload is steps_from_rows' or the service's save-steps answer)"""
    items = payload.get('items') or []
    steps = [p for kind, p in items if kind == 'step']
    secrets = payload.get('secrets') or []
    out = {'ok': True, 'cmd': 'recipe', 'action': 'save',
           'recipe': {'name': name, 'file': str(dest), 'where': where}, 'steps': len(steps)}
    if app_id:
        out['recipe']['appId'] = app_id
    if payload.get('skipped'):
        out['skipped'] = payload['skipped']
    if payload.get('actions_found') is not None:
        out['actions_found'] = payload['actions_found']
    if payload.get('journal'):
        out['journal'] = payload['journal']
    if secrets:
        out['secrets'] = secrets
        out['note'] = ('%s hold%s a typed secret: set %s when you run it (-e %s=..., or --env-file)'
                       % (', '.join('${%s}' % s for s in secrets), 's' if len(secrets) != 1 else '',
                          'it' if len(secrets) == 1 else 'them', secrets[0]))
    if not any(cmd in st for st in steps for cmd in CHECK_CMDS):
        out['unchecked'] = True
        out['warning'] = ('no step of this recipe checks the screen (an assertVisible or an extendedWaitUntil): it passes on '
                          'any screen. End it on an assert of the screen it reaches. Typed text is saved as typed: read the file before you '
                       'commit it.')
    out['next'] = 'frostline recipe %s --dry-run   (then: frostline recipe %s)' % (name, name)
    return out


def saved_lines(out):
    """a `recipe save` answer as text"""
    rec = out.get('recipe') or {}
    lines = ['+ saved recipe %s: %d step%s -> %s' % (rec.get('name'), out.get('steps', 0), '' if out.get('steps') == 1 else 's',
                                                     rec.get('file'))]
    skipped = out.get('skipped') or {}
    parts = (['%d read-only' % skipped['read_only']] if skipped.get('read_only') else []) + \
            ['%d %s (no flow step)' % (n, verb) for verb, n in sorted((skipped.get('unsupported') or {}).items())]
    if parts:
        lines.append('  skipped: ' + ', '.join(parts))
    if out.get('warning'):
        lines.append('  ! ' + out['warning'])
    if out.get('note'):
        lines.append('  ! ' + out['note'])
    return lines + ['Next: %s' % out.get('next', 'frostline recipe list')]
