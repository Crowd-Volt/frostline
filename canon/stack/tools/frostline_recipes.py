"""frostline_recipes.py (agent-loop lane): `frostline recipe list` and `frostline recipe NAME`.

A recipe is a Maestro-subset flow kept in the app's repository (`.frostline/recipes/NAME.yaml`, see frostline_project.py).
`recipe NAME` is `frostline flow FILE` with the project's app as the default `--app`, and an answer that says, on a failure, which
step of which recipe no longer matches, what it expected, and what is on the screen instead, with the file to edit.

The flow itself is the existing runner (no change to step semantics). This module only resolves names, builds the flow's
arguments, and shapes the answer; the installed client calls it as the caller (it can read the project, the service user cannot).
"""
import re

import frostline_project as P

# options `recipe NAME` passes to `flow` unchanged (value options take the next word)
FLOW_VALUE_OPTS = ('-e', '--env', '--env-file', '--app', '--app-id', '--output', '--variant')
FLOW_FLAGS = ('--strict', '--dry-run', '--observe')
RESERVED = ('list',)   # `recipe list` lists; a recipe file named list.yaml is reached by its path with `flow`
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
