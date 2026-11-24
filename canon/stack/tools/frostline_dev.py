"""frostline_dev.py (agent-loop lane): `frostline dev` and `frostline project status`.

    frostline project status          what exists here (read only): the project file, the app and whether it is added, the bundle, the
                                      build command (shown, never run), recipes, services and their state, baselines, the device; then `next`
    frostline dev [--build] [--recipe NAME | --no-recipe] [--minutes N] [--build-timeout S] [--dry-run]
                                      one call from a fresh session to "app running, services up, on the screen I work on"

`dev` is a sequence of the verbs that already exist, each run through the installed client as you (`add`, `svc up`, `up`, `recipe`), so
every gate, owner check and message stays theirs. It adds no privilege and starts nothing but what the project file names:
`.frostline/project.yaml` keys `app`, `bundle`, `build`, `default_recipe` and the `services:` section. Nothing is detected or guessed
(no package.json, Makefile or Xcode file is read). `build:` runs only when you pass --build.

Order: project, device, bundle (build, add), services, app, recipe. It never stops what you started and never starts a second device.
A start that stops half way says which stage failed, what is running, and leaves it running (the failing screen is the evidence);
running `dev` again skips what is already satisfied.
"""
import hashlib
import json
import os
import re
import shlex
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

import frostline_backend_origin as BO
import frostline_cliux as CU
import frostline_project as P
import frostline_devsource as DS
import frostline_ext as EXT
import frostline_svc as S

MAX_FILES = 20000
BUILD_JOB = 'dev-build'
RELOAD_JOB = 'dev-reload'


class DevError(Exception):
    def __init__(self, kind, message, **extra):
        super().__init__(message)
        self.kind, self.message, self.extra = kind, message, extra


# Dev owns the project app and stage order. These up options select how that app launches.
UP_VALUE_OPTIONS = ('--variant', '--time-scale', '--scale',
                    '--device-type', '--appearance', '--language', '--locale', '--timezone', '--location', '--device-time',
                    '--cpus', '--slots', '--timeout', '--ui-timeout')
UP_SWITCH_OPTIONS = ('--status-bar-941', '--auto-allow-alerts')


def take_up_option(words, index, launch):
    option, equals, value = words[index].partition('=')
    if option in UP_SWITCH_OPTIONS:
        if equals:
            raise DevError('usage', '%s does not take a value' % option)
        launch.append(option)
        return index + 1
    if option in UP_VALUE_OPTIONS:
        if not equals:
            index += 1
            value = words[index] if index < len(words) else ''
        if not value or (not equals and value.startswith('--')):
            raise DevError('usage', '%s needs a value' % option)
        launch.append('%s=%s' % (option, value))
        return index + 1
    return None


def backend_url(value):
    """a backend for the app: an http(s) URL with a host, no user info and no spaces (a query may carry a token: it is never printed)"""
    try:
        BO.backend_endpoint(value)
    except ValueError:
        raise DevError('usage', '--backend takes an http or https URL with a host, no user name or password and no spaces') from None
    return value


def backend_shown(value):
    parts = urlsplit(value)
    return '%s://%s%s' % (parts.scheme, parts.netloc, parts.path)


def launch_backend(flag: str | None, args: list[str]) -> str | None:
    if not flag:
        return None
    for index in range(len(args) - 1, -1, -1):
        key, sep, value = args[index].partition('=')
        if key == flag:
            return value if sep else (args[index + 1] if index + 1 < len(args) else None)
    return None


def probe_origin(settings: dict, services: dict, *, backend: str | None = None) -> str | None:
    """Resolve the configured base URL without guessing what the app or a service did at run time."""
    flag, env = settings.get('backend_arg'), settings.get('backend_env')
    declared = settings.get('backend_origin')
    if not (flag or env or declared):
        return None
    if backend and flag:
        value, source = backend, 'launch-argument'
    else:
        values = {}
        for d in services.values():   # the first service whose env file names the variable (project order)
            if env and d.get('env_file_abs'):
                try:
                    found, _ = S.read_env_file(d['env_file_abs'])
                except S.SvcError:
                    continue
                if env in found:
                    values = found
                    break
        if env and env in values:
            value, source = values[env], 'service-env-file'
        elif backend and env:
            value, source = backend, 'dev-backend'
        elif env and os.environ.get(env):
            value, source = os.environ[env], 'environment'
        else:
            value, source = declared, 'project'
    if not value:
        return ''
    try:
        return source + '|' + backend_shown(backend_url(value))
    except DevError:
        return ''


def up_args(app, minutes, launch):
    return ['up', app] + (['--minutes', str(minutes)] if minutes else []) + list(launch)


# ------------------------------------------------------------------------------------------------ small facts

def state_file(root):
    base = os.environ.get('XDG_STATE_HOME') or os.path.join(os.path.expanduser('~'), '.local', 'state')
    return Path(base) / 'frostline' / 'dev' / (hashlib.sha256(str(root).encode()).hexdigest()[:12] + '.json')


def read_state(root):
    try:
        return json.loads(state_file(root).read_text())
    except (OSError, ValueError):
        return {}


def write_state(root, data):
    f = state_file(root)
    os.makedirs(f.parent, mode=0o700, exist_ok=True)
    tmp = '%s.%d' % (f, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as out:
        json.dump(data, out)
    os.replace(tmp, f)


def fingerprint(path):
    """a hash of the names, sizes and mtimes of a bundle's files (bounded): it changes when a build changes the bundle. Links are not followed"""
    h = hashlib.sha256()
    path = Path(path)
    if path.is_file():
        st = path.stat()
        h.update(('%s %d %d' % (path.name, st.st_size, st.st_mtime_ns)).encode())
        return h.hexdigest()[:16]
    n = 0
    for dirpath, dirs, files in os.walk(path, followlinks=False):
        dirs.sort()
        for f in sorted(files):
            n += 1
            if n > MAX_FILES:
                h.update(b'...more')
                return h.hexdigest()[:16]
            full = os.path.join(dirpath, f)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            h.update(('%s %d %d\n' % (os.path.relpath(full, path), st.st_size, st.st_mtime_ns)).encode())
    return h.hexdigest()[:16]


def inside(root, rel):
    """the absolute path of REL under ROOT, or a DevError when it leaves the project (.., an absolute path, a link out)"""
    base = os.path.realpath(root)
    target = os.path.realpath(os.path.join(base, rel))
    if target != base and not target.startswith(base + os.sep):
        raise DevError('usage', '%s is outside the project (%s)' % (rel, base), next='frostline project status')
    return target


def apps_of(cli):
    """{name: bundle_id} of the apps you can start"""
    rc, o = cli(['apps'])
    out = {}
    for a in (o or {}).get('apps') or []:
        if isinstance(a, dict) and a.get('name'):
            out[a['name']] = a.get('bundle_id')
    return out


def find_app(apps, name):
    for k, v in apps.items():
        if k == name or k.endswith('/' + name):
            return k, v
    return None, None


def session_of(cli):
    rc, o = cli(['status'])
    o = o or {}
    if o.get('state') != 'ready':
        return {'up': False, 'state': o.get('state')}
    app = o.get('app') or {}
    return {'up': True, 'state': 'ready', 'bundle_id': app.get('bundle_id'), 'display': app.get('display'), 'device': o.get('device'),
            'remaining_s': o.get('remaining_s'), 'session': o.get('session')}


def live_jobs():
    return [S.public(j) for n in S.names() for j in [S.current(n)] if j and j.get('state') not in S.TERMINAL]


# ------------------------------------------------------------------------------------------------ project status

def project_status(sm, cli, device=None):
    """the answer of `frostline project status`: every fact with ok, detail and the command that fixes it; never changes anything"""
    if not sm or not sm.get('project'):
        return {'ok': False, 'error': 'no-project', 'message': 'no .frostline folder at or above this folder (or yours)',
                'next': 'create .frostline/project.yaml with `app: NAME` (frostline help loop)', 'recipes': [r['name'] for r in (sm or {}).get('recipes', [])]}
    root, settings = sm['project'], sm.get('settings') or {}
    checks = []

    def add(name, ok, detail, nxt=None, **extra):
        checks.append(dict({'check': name, 'ok': ok, 'detail': detail}, **({'next': nxt} if nxt else {}), **extra))
    problems = sm.get('settings_problems') or []
    add('project file', not problems, '%s%s' % (os.path.join(root, '.frostline', 'project.yaml'), ('; ' + '; '.join(problems)) if problems else
                                                  '' if settings else ' (none: only recipes and services are used)'),
        'fix the line it names in .frostline/project.yaml' if problems else None)
    app = settings.get('app')
    apps = apps_of(cli)
    name, bundle_id = find_app(apps, app) if app else (None, None)
    if not app:
        add('app', False, 'no `app:` in the project file', 'add `app: NAME` to .frostline/project.yaml')
    elif name:
        add('app', True, '%s is added (%s)' % (app, bundle_id))
    else:
        add('app', False, '%s is not added' % app, 'frostline dev' if settings.get('bundle') else 'frostline add PATH --name %s' % app)
    bundle = settings.get('bundle')
    if bundle:
        try:
            path = inside(root, bundle)
            if os.path.exists(path):
                fp = fingerprint(path)
                rec = read_state(root)
                changed = rec.get('bundle_fp') != fp
                add('bundle', True, '%s exists%s' % (bundle, ' and changed since the last `dev` add' if rec.get('bundle_fp') and changed else
                                                      ' (not added by `dev` yet)' if changed else ', as last added'),
                    'frostline dev' if changed else None)
            else:
                add('bundle', False, '%s does not exist' % bundle, 'frostline dev --build' if settings.get('build') else 'build it, then frostline dev')
        except DevError as e:
            add('bundle', False, e.message)
    if settings.get('build'):
        add('build', True, 'would run: %s   (shown, not run; only `frostline dev --build` runs it)' % settings['build'])
    rel = sm.get('reload')
    if rel:
        if rel['kind'] == 'exec':
            add('reload', True, 'kind: exec — would run: %s%s (shown, not run; requires --trust-source COMMIT)' % (
                rel['cmd'], ', ready ' + rel['ready'] if rel.get('ready') else ''))
        else:
            add('reload', True, f"shipped adapter {rel['kind']} requires --trust-source COMMIT",
                None if adapter_available(rel['kind']) else 'this kit ships no %s adapter' % rel['kind'])
    names = [r['name'] for r in sm.get('recipes', [])]
    default = settings.get('default_recipe')
    if default and default not in names:
        add('recipes', False, '%d recipes; default_recipe %s does not exist' % (len(names), default), 'frostline recipe list')
    else:
        add('recipes', True, '%d recipe%s%s' % (len(names), '' if len(names) == 1 else 's', (', default ' + default) if default else ''), recipes=names)
    for sname, d in (sm.get('services') or {}).items():
        cur = S.current(S.scope_key(sname, device, root) if d.get('shared') else S.scope_key(sname, device))
        state = cur['state'] if cur else 'not started'
        up = bool(cur and cur['state'] in ('ready', 'running'))
        add('service ' + sname, up, '%s%s%s' % (state, ' on port %s' % cur['port'] if up and cur.get('port') else '',
                                              ' (shared by the devices that use it)' if d.get('shared') else ''),
            None if up else 'frostline svc up %s' % sname)
    base = Path(root) / '.frostline' / 'baselines'
    bl = sorted(f[:-4] for f in (os.listdir(base) if base.is_dir() else []) if f.endswith('.png'))
    add('baselines', True, ', '.join(bl) if bl else 'none', None, baselines=bl)
    st = session_of(cli)
    if st['up']:
        same = bundle_id is not None and st.get('bundle_id') == bundle_id
        add('device', same or not app, '%s is up%s%s' % (st.get('display') or st.get('bundle_id'), ' (the project app)' if same else '',
                                                       ', %ss left' % int(st['remaining_s']) if st.get('remaining_s') else ''),
            None if same or not app else 'a device is up on another app: frostline down')
    else:
        add('device', False, 'nothing is up', 'frostline dev')
    first = next((c for c in checks if not c['ok'] and c.get('next')), None)
    return {'ok': True, 'cmd': 'project', 'action': 'status', 'project': root, 'checks': checks, 'ready': all(c['ok'] for c in checks if c['check'] != 'baselines'),
            'next': first['next'] if first else 'frostline look'}


def status_lines(out):
    if not out.get('checks'):
        return [out.get('message', ''), 'Next: %s' % out.get('next', '')]
    lines = ['project %s' % out['project']]
    for c in out['checks']:
        lines.append('  %s  %-16s %s' % ('+' if c['ok'] else '!', c['check'], c['detail']))
        if not c['ok'] and c.get('next'):
            lines.append('       -> %s' % c['next'])
    return lines + ['Next: %s' % out['next']]


# ------------------------------------------------------------------------------------------------ dev

DEV_PARTIAL_EXIT = 23   # the class `dev-partial`: some stages ran and one failed (frostline.EXIT carries the same number)


def _check_exec_ready(spec, job_key, cli, timeout_s=30.0):
    """Verify `reload: { kind: exec, ready: ... }` after the reload command exits 0. Returns (ok, error_message_or_None)."""
    kind, arg = S.split_ready(spec)
    if kind == 'log':
        log_path = S.job_dir(job_key) / 'log'
        try:
            with open(log_path, 'rb') as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 262144))
                text = f.read(262144).decode('utf-8', 'replace')
        except OSError:
            text = ''
        if re.search(arg, text):
            return True, None
        return False, 'reload output did not match %s' % spec
    if kind in ('http', 'port'):
        deadline = time.monotonic() + min(float(timeout_s or 30.0), 30.0)
        while True:
            if S.check_ready(spec, None, owned=None):
                return True, None
            if time.monotonic() >= deadline:
                return False, 'reload readiness check timed out: %s' % spec
            time.sleep(0.1)
    label = spec.partition(':')[2].strip() if spec.startswith(('label:', 'visible:')) else spec
    wait_s = max(1, int(min(float(timeout_s or 30.0), 30.0)))
    rc, visible = cli(['wait-for', label, '--timeout', str(wait_s)])
    if rc or not (visible or {}).get('ok'):
        return False, 'reload readiness label not visible: %s' % label
    return True, None


def adapter_available(kind: str) -> bool:
    pinned = EXT.resolve_shipped_adapter(kind, Path(__file__).resolve().parents[2])
    if pinned is None:
        return False
    os.close(pinned[1])
    return True


ADAPTER_TIMEOUT_S = {'up': 600, 'reload': 180}


def run_adapter(config: dict, device: str | None, request: dict) -> dict:
    """run the kit's shipped adapter for config['kind'] as the caller: it reads one JSON request on stdin (action up or
    reload, the adapter's own config, the app, launch options and the ports of the project's ready services) and answers
    one JSON receipt. An adapter's `up` may leave its own session process running past dev (it ends with the device)."""
    pinned = EXT.resolve_shipped_adapter(config['kind'], Path(__file__).resolve().parents[2])
    if pinned is None:
        return {'ok': False, 'message': 'the selected adapter is not shipped by this kit'}
    path, fd = pinned
    try:
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(('LD_', 'PYTHON', 'FROSTLINE_')) and key not in ('ENV', 'BASH_ENV')}
        env.update(PATH='/usr/bin:/bin', FROSTLINE_BIN='/usr/local/bin/frostline')
        if device:
            env['FROSTLINE_DEVICE'] = device
        payload = dict(request, kind=config['kind'], config=config.get('config') or {})
        result = subprocess.run([str(path)], executable=f'/proc/self/fd/{fd}', pass_fds=(fd,),
                                input=json.dumps(payload).encode(), env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=ADAPTER_TIMEOUT_S.get(request.get('action'), 60))
        receipt = json.loads(result.stdout.splitlines()[-1]) if result.stdout.strip() else None
        if isinstance(receipt, dict) and result.returncode == 0:
            return receipt
        if isinstance(receipt, dict) and receipt.get('message'):
            return dict(receipt, ok=False)
        return {'ok': False, 'message': 'the shipped adapter refused the %s' % request.get('action', 'request')}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {'ok': False, 'message': 'the shipped adapter returned no valid result'}
    finally:
        os.close(fd)


def dev(sm, cli, *, build=False, build_timeout=1800, recipe=None, no_recipe=False, minutes=None, dry_run=False,
        multi_user=False, say=None, device=None, live=None, reload=False, expect_visible=None, launch=(), app_name=None,
        backend=None, source_changed=False, prepare_reset=False, native_changed=(), trust_source=None, source_commit=None,
        restricted_route: str | None = None):
    """run the stages; returns (exit code, answer). A refusal before anything started is exit 2; a stage that failed exits with its own code"""
    t0 = time.monotonic()
    previous_stage = t0
    stages = []
    plan = []
    backend_note = None
    backend_receipt = None
    prepared = False   # a prepare step that writes under node_modules ran this time: what a running service loaded from there is out of date
    cold_start = False
    exec_commit = None

    def done(stage, ok, detail, rc=0, skipped=False, **extra):
        nonlocal previous_stage
        now = time.monotonic()
        stages.append(dict({'stage': stage, 'ok': ok, 'took_s': round(now - previous_stage, 3), 'detail': detail},
                           **({'skipped': True} if skipped else {}), **extra))
        previous_stage = now
        return ok

    def result(ok, rc=0, **extra):
        out = dict({'ok': ok, 'cmd': 'dev', 'stages': stages, 'took_s': round(time.monotonic() - t0, 3),
                    'timings': {x['stage']: x['took_s'] for x in stages}}, **extra)
        if backend_note:
            out['backend'] = backend_note
        if backend_receipt is not None:
            out['backend_probe'] = backend_receipt
        if not dry_run:
            out['running'] = {'services': live_jobs(), 'device': session_of(cli)}
            if ok and cold_start and source_commit and sm and sm.get('project'):
                sess = (out['running'].get('device') or {}).get('session')
                st_data = read_state(sm['project'])
                st_data['applied_commit'] = source_commit
                st_data['applied_session'] = sess
                st_data.pop('reload_pending_commit', None)
                st_data.pop('reload_pending_session', None)
                write_state(sm['project'], st_data)
        if not ok and 'error' not in out:
            out['error'] = 'dev-partial'
            out['stage_exit'] = rc   # r25 T5: one exit status per class (23); the failing stage's own status stays visible here
            rc = DEV_PARTIAL_EXIT
        return rc, out

    def refuse(stage, message, nxt, **extra):
        done(stage, False, message)
        return result(False, 2, error='usage', message=message, next=nxt, stopped_at=stage, **extra)

    if not sm or not sm.get('project'):
        return 2, {'ok': False, 'cmd': 'dev', 'error': 'no-project', 'message': 'no .frostline folder here: dev reads .frostline/project.yaml',
                   'next': 'frostline project status'}
    root, settings = sm['project'], sm.get('settings') or {}
    if say and settings.keys() & {'backend_env', 'backend_arg', 'backend_origin'}:
        say('frostline: project backend keys are deprecated. Set the endpoint in your app and use frostline forward PORT.')
    problems = sm.get('settings_problems') or []
    app = app_name or settings.get('app')   # --app NAME: an app already added on this box
    if problems or not app:
        return refuse('project', ('the project file has problems: ' + '; '.join(problems)) if problems else 'no `app:` in .frostline/project.yaml',
                      'frostline project status')
    reload_cfg = sm.get('reload')
    is_exec = bool(reload_cfg and reload_cfg.get('kind') == 'exec')
    is_adapter = bool(reload_cfg and not is_exec)
    if reload and not (is_exec or is_adapter):
        return refuse('reload', 'reload needs a reload: section in .frostline/project.yaml (kind: exec or a shipped adapter kind)',
                      'frostline help dev')
    if (sm.get('services') or {} or build or reload or reload_cfg or recipe or settings.get('default_recipe')) and not dry_run:   # the repository's commands start as you: only from a file nobody else can change
        unsafe = P.unsafe_project_file(root)
        if unsafe:
            return refuse('project', 'dev will not start the services of this project: ' + unsafe, 'frostline project status')
    if is_exec and reload and not dry_run:
        exec_commit, committed_reload, why = DS.resolve_trusted_exec_reload(root, trust_source)
        if why:
            done('reload', False, why)
            return result(False, 2, error='untrusted-source', message=why, stopped_at='reload',
                          **({'commit': exec_commit} if exec_commit else {}),
                          next=('frostline dev --reload --trust-source %s' % exec_commit) if exec_commit else 'frostline help dev')
        reload_cfg = committed_reload
    if is_adapter and not dry_run:
        if restricted_route:
            return result(False, 2, error='scope', stopped_at='reload',
                          message=f'The {restricted_route} route cannot run project adapters. Run dev from an unrestricted caller.',
                          next='frostline help dev')
        adapter_kind = reload_cfg['kind']
        if any(key in os.environ for key in ('SSH_ORIGINAL_COMMAND', 'FROSTLINE_SERVE_CHILD', 'FROSTLINE_RUN_ID',
                                             'FROSTLINE_MCP_RUN_AUTH', 'FROSTLINE_JOURNAL_VIA', 'FROSTLINE_GATED')):
            return refuse('reload', 'project adapters require a direct shell', 'frostline help dev')
        exec_commit, verified, why = DS.resolve_trusted_exec_reload(root, trust_source, kind=adapter_kind)
        if why:
            done('reload', False, why)
            return result(False, 2, error='untrusted-source', message=why, stopped_at='reload',
                          **({'commit': exec_commit} if exec_commit else {}),
                          next=('frostline dev --trust-source %s' % exec_commit) if exec_commit else 'frostline help dev')
        if not adapter_available(adapter_kind):
            return refuse('reload', 'the selected adapter is not shipped by this kit', 'frostline help dev')
        reload_cfg = verified
    bk_env, bk_arg = settings.get('backend_env'), settings.get('backend_arg')
    if is_adapter and backend and bk_arg and CU.app_arg_exposes_url(backend):
        return refuse('backend', 'a shipped adapter launch takes no secret launch argument: give the backend without a query, '
                      'or through backend_env', 'frostline help dev')
    if backend and not (bk_env or bk_arg):
        return refuse('backend', 'the project file does not say how the app is told its backend: --backend needs backend_env or backend_arg',
                      'add `backend_env: NAME` (an environment variable of the commands dev starts) or '
                      '`backend_arg: --flag` (a launch argument of the app) to .frostline/project.yaml')
    done('project', True, '%s, app %s%s' % (root, app, ', backend %s via %s' % (
        backend_shown(backend), ' and '.join(x for x in (bk_env and 'environment ' + bk_env, bk_arg and 'launch argument ' + bk_arg) if x)) if backend else ''))
    backend_note = None if not backend else {'url': backend_shown(backend), 'env': bk_env, 'arg': bk_arg}
    backend_env = {bk_env: backend} if backend and bk_env else None
    if dry_run and backend:
        plan.append('backend %s: %s' % (backend_shown(backend), ' and '.join(x for x in (
            bk_env and 'the environment of the commands dev starts (%s)' % bk_env, bk_arg and 'a launch argument of the app (%s)' % bk_arg) if x)))
    apps, st = apps_of(cli), session_of(cli)
    name, bundle_id = find_app(apps, app)
    app_up = bool(st['up'] and name and st.get('bundle_id') == bundle_id)
    if st['up'] and not app_up:
        return refuse('device', 'a device is up on %s, not %s: dev never stops what you started' % (st.get('display') or st.get('bundle_id'), app),
                      'frostline down   (then frostline dev)')
    if backend and bk_arg and app_up and read_state(root).get('backend_arg_url') != backend:
        return refuse('backend', 'the running app was launched with another backend: a launch argument is fixed for the session',
                      'frostline down   (then frostline dev --backend ...)')
    shown_native = ', '.join(native_changed[:4]) + (' …' if len(native_changed) > 4 else '')
    if native_changed and not build:   # r11 (c): a native: change is not a JavaScript reload
        if dry_run:
            plan.append('native paths changed (%s): --build rebuilds the bundle; a reload is not enough' % shown_native)
        else:
            done('native', False, 'the switched source changes native paths (%s): the added bundle is stale' % shown_native)
            return result(False, 2, error='native-rebuild-needed',
                          message='the switched source changes native paths (%s): a JavaScript reload would not pick them up, rebuild with --build'
                                  % shown_native,
                          next='frostline down   (then frostline dev --build)', stopped_at='native', native_paths=list(native_changed))
    pending_exec_reload = False
    if app_up and (is_exec or is_adapter) and not dry_run:
        saved_state = read_state(root)
        cur_session = st.get('session')
        pending_commit = saved_state.get('reload_pending_commit')
        pending_session = saved_state.get('reload_pending_session')
        applied_commit = saved_state.get('applied_commit')
        applied_session = saved_state.get('applied_session')
        same_pending_session = (pending_session is None or cur_session is None or pending_session == cur_session)
        same_applied_session = (applied_session is None or cur_session is None or applied_session == cur_session)
        pending_exec_reload = bool(
            (pending_commit and same_pending_session) or
            (source_commit and applied_commit and same_applied_session and applied_commit != source_commit)
        )
        if source_changed or pending_exec_reload:
            saved_state['reload_pending_commit'] = source_commit or pending_commit or 'pending'
            saved_state['reload_pending_session'] = cur_session
            write_state(root, saved_state)
    if (source_changed or pending_exec_reload) and app_up and not reload and not dry_run:
        if is_adapter:
            reload = True   # the checkout moved to another commit: reload through the shipped adapter
        elif is_exec:
            exec_commit, committed_reload, why = DS.resolve_trusted_exec_reload(root, trust_source)
            if why:
                done('reload', False, why)
                return result(False, 2, error='untrusted-source', message=why, stopped_at='reload',
                              **({'commit': exec_commit} if exec_commit else {}),
                              next=('frostline dev --reload --trust-source %s' % exec_commit) if exec_commit else 'frostline help dev')
            reload_cfg = committed_reload
            reload = True
    if app_up and launch:
        wanted = ', '.join(word.partition('=')[0] for word in launch)
        return refuse('device', 'the project app is already up: launch options require a new session (%s)' % wanted,
                      'frostline down   (then frostline dev)')
    done('device', True, 'the project app is already up' if app_up else 'no device is up', skipped=app_up)
    root_path = Path(root).resolve()
    project_file = root_path.joinpath(*P.PROJECT_FILE)
    if project_file.is_file() and not P.unsafe_project_file(root) and 'prepare:' in DS.project_text(project_file):
        entries = DS.prepare_entries(project_file)
        if entries and say:
            say('frostline: project prepare is deprecated on the box. Prepare and build on your machine, then use frostline add PATH.')
        receipt = read_state(root)
        saved = {} if prepare_reset else receipt.get('prepare', {})
        if prepare_reset and 'prepare' in receipt:   # the kept checkout's lockfile changed: no receipt matches, run again
            del receipt['prepare']
            write_state(root, receipt)
        prior = []
        for i, entry in enumerate(entries, 1):
            stage = f'prepare {i}'
            argv = entry['run']
            shown = {'command': shlex.join(argv), 'cwd': root}
            if dry_run:
                plan.append(f'{stage}: {shown["command"]}')
                continue
            key, products, skip = DS.preparation(root_path, entry, prior, saved.get(str(i)))
            if skip:
                done(stage, True, 'inputs, tool and outputs match the last successful run', skipped=True, **shown)
            else:
                saved.pop(str(i), None)
                receipt['prepare'] = saved
                write_state(root, receipt)
                if say:
                    say('dev: %s: %s (in %s)' % (stage, shown['command'], root))
                job = 'dev-prepare-' + hashlib.sha256(root.encode()).hexdigest()[:12]
                S.start(job, argv, kind='job', cwd=root, ttl_s=build_timeout + 60, device=device, extra_env=backend_env)
                try:
                    got = S.wait(S.scope_key(job, device), build_timeout)
                except S.SvcError:
                    S.stop(S.scope_key(job, device), 'prepare-timeout')
                    raise
                if not got['ok']:
                    done(stage, False, 'prepare command failed', tail=got.get('tail'), **shown)
                    return result(False, 1, stopped_at=stage, next='frostline job logs ' + job)
                products = DS.digest_paths(root_path, entry.get('outputs', [])) if entry.get('outputs') else None
                if entry.get('outputs') and not products:
                    done(stage, False, 'a declared output is missing or cannot be fingerprinted', **shown)
                    return result(False, 1, stopped_at=stage)
                saved[str(i)] = {'key': key, 'outputs': products}
                write_state(root, receipt)
                prepared = prepared or any('node_modules' in Path(path).parts for path in entry.get('outputs', []))
                done(stage, True, 'ran because a matching input and output receipt was unavailable', **shown)
            prior.append([key, products])
    # ---- the bundle
    bundle = settings.get('bundle')
    path = None
    try:
        path = inside(root, bundle) if bundle else None
    except DevError as e:
        return refuse('bundle', e.message, e.extra.get('next', 'frostline project status'))
    if build and not settings.get('build'):
        return refuse('build', '--build, but the project file has no `build:`', 'add `build: COMMAND` to .frostline/project.yaml')
    if dry_run:
        plan.append('build: run `%s` as a job' % settings['build'] if build else 'build: not run (no --build)')
    elif build:
        t = time.time()
        try:
            if say:
                say('dev: build: %s (in %s)' % (settings['build'], root))
            S.start(BUILD_JOB, shlex.split(settings['build']), kind='job', cwd=root, ttl_s=build_timeout + 60, device=device,
                    extra_env=backend_env)
            got = S.wait(S.scope_key(BUILD_JOB, device), build_timeout)
        except S.SvcError as e:
            if e.kind == 'timeout':
                S.stop(S.scope_key(BUILD_JOB, device), 'build-timeout')
            done('build', False, 'the build command %s: %s' % ('did not finish in %g s' % build_timeout if e.kind == 'timeout' else 'did not start', e.message),
                 tail=(e.extra.get('job') or {}).get('tail'))
            return result(False, 1, stopped_at='build', next='frostline job logs %s' % BUILD_JOB)
        if not got['ok']:
            done('build', False, 'the build command exited %s' % got.get('exit_code'), tail=got.get('tail'))
            return result(False, 1, stopped_at='build', next='frostline job logs %s' % BUILD_JOB)
        done('build', True, 'ran `%s` (%.0f s)' % (settings['build'], time.time() - t))
    else:
        done('build', True, 'not run (only --build runs the project\'s build command)', skipped=True)
    need_add, reason = False, None
    if path:
        if os.path.exists(path):
            fp = fingerprint(path)
            rec = read_state(root)
            need_add = not name or rec.get('bundle_fp') != fp or rec.get('app') != app
            reason = 'not added yet' if not name else 'changed since the last add' if need_add else None
        elif not name:
            return refuse('bundle', '%s does not exist and %s is not added' % (bundle, app),
                          'frostline dev --build' if settings.get('build') else 'build it, then frostline dev')
    elif not name:
        return refuse('bundle', '%s is not added and the project file names no bundle' % app, 'frostline add PATH --name %s' % app)
    if dry_run:
        plan.append('add %s as %s (%s)' % (bundle, app, reason) if need_add else 'bundle: nothing to add')
    elif need_add:
        if app_up:
            return refuse('bundle', 'the bundle changed while %s is up: dev does not replace a running build' % app, 'frostline down   (then frostline dev)')
        t = time.time()
        rc, o = cli(['add', path, '--name', app])
        if rc or not (o or {}).get('ok', rc == 0):
            done('bundle', False, 'add failed: %s' % ((o or {}).get('message') or 'exit %s' % rc), rc=rc)
            return result(False, rc or 1, stopped_at='bundle', next=(o or {}).get('next') or 'frostline help add')
        write_state(root, dict(read_state(root), bundle_fp=fingerprint(path), app=app, added_at=time.time()))
        done('bundle', True, 'added %s as %s (%s)' % (bundle, app, reason))
    else:
        done('bundle', True, 'nothing to add: %s is already added%s' % (app, ', bundle as last added' if path else ''), skipped=True)
    # ---- the services
    defs = dict(sm.get('services') or {})
    ports = {}   # the ready services' ports, for a shipped adapter
    for sname, d in defs.items():
        shared = bool(d.get('shared'))
        key = S.scope_key(sname, device, root if shared else None)
        cur = S.current(key)
        if cur and cur['state'] in ('ready', 'running'):
            want = shlex.split(d['run'])
            have = [a.replace(str(cur.get('port')), '${PORT}') if cur.get('port') else a for a in cur.get('argv') or []]
            if have != want and (cur.get('argv') or []) != want:
                return refuse('service ' + sname, '%s is already running another command (%s): dev never takes over a process it did not start' %
                              (sname, ' '.join(cur.get('argv') or [])), 'frostline svc down %s   (then frostline dev)' % sname)
            if prepared and not dry_run and cur.get('cwd') == d.get('cwd_abs', root):
                # an install just replaced the files this service had read (node_modules): it starts again, on the same port
                # so what is connected to it keeps its address
                port_before = cur.get('port')
                if say:
                    say('dev: restarting service %s: prepare changed the files it reads' % sname)
                S.stop(key, 'prepare-changed')
                if port_before:
                    defs[sname] = d = dict(d, port=port_before)
                cur = None
        if cur and cur['state'] in ('ready', 'running'):
            if backend_env and read_state(root).get('backend_env_url') != backend:
                return refuse('service ' + sname, '%s is running without this backend: a service reads its environment when it starts' % sname,
                              'frostline svc down %s   (then frostline dev --backend ...)' % sname)
            if shared and not dry_run:   # this device now uses it too: the service stops when the last device goes down
                S.join_shared(key, device or 'default', live)
            if cur.get('port') and cur.get('state') == 'ready':
                ports[sname] = {'port': cur['port']}
            done('service ' + sname, True, 'already %s%s%s' % (cur['state'], ' on port %s' % cur['port'] if cur.get('port') else '',
                                                              ' (shared: this device now uses it)' if shared else ''), skipped=True)
            continue
        if dry_run:
            plan.append('service %s: start `%s`%s' % (sname, d['run'], ', ready ' + d['ready'] if d.get('ready') else ''))
            continue
        t = time.time()
        shown = {'command': d['run'], 'cwd': d.get('cwd_abs') or root}
        if say:
            say('dev: starting service %s: %s   (in %s, from %s)' % (sname, d['run'], shown['cwd'], Path(root).joinpath(*P.PROJECT_FILE)))
        try:
            out = S.run('svc', ['up', sname], project={'services': defs, 'root': root, 'env': backend_env}, multi_user=multi_user,
                        device=device, live=live)
        except S.SvcError as e:
            job = e.extra.get('job') or {}
            done('service ' + sname, False, e.message, tail=job.get('tail'), **shown)
            return result(False, 1, stopped_at='service ' + sname, next='frostline svc logs %s' % sname)
        j = out['jobs'][0]
        if backend_env:
            write_state(root, dict(read_state(root), backend_env_url=backend))
        if j.get('port') and j.get('state') == 'ready':
            ports[sname] = {'port': j['port']}
        done('service ' + sname, True, '%s%s in %.1f s' % (j['state'], ' on port %s' % j['port'] if j.get('port') else '', time.time() - t),
             **shown, **({'warnings': [j[k] for k in ('exposed', 'shared_port') if j.get(k)]} if j.get('exposed') or j.get('shared_port') else {}))
    origin = probe_origin(settings, defs, backend=backend)
    # ---- the app
    if dry_run and reload:
        if is_exec:
            plan.append('reload (exec): run `%s`%s' % (reload_cfg['cmd'], ', ready ' + reload_cfg['ready'] if reload_cfg.get('ready') else ''))
        elif is_adapter:
            plan.append(f"reload using the shipped {reload_cfg['kind']} adapter")
    cold_start = not app_up and not dry_run
    if app_up and reload and not dry_run:
        if is_adapter:
            response = run_adapter(reload_cfg, device, {'action': 'reload', 'app': name or app, 'expect_visible': expect_visible,
                                                        'services': ports})
            if not response.get('ok'):
                done('reload', False, response.get('message') or 'the shipped adapter could not reload the app',
                     route=reload_cfg['kind'], receipt=response)
                return result(False, 1, stopped_at='reload', next=response.get('next') or 'frostline logs')
            if exec_commit:
                st_data = read_state(root)
                st_data.update(applied_commit=exec_commit, applied_session=st.get('session'))
                st_data.pop('reload_pending_commit', None)
                st_data.pop('reload_pending_session', None)
                write_state(root, st_data)
            done('reload', True, 'shipped adapter reloaded the app', route=reload_cfg['kind'], receipt=response)
        elif is_exec:
            reload_timeout = float(reload_cfg.get('timeout_s') or 60.0)
            reload_cwd = reload_cfg.get('cwd_abs') or root
            shown = {'command': reload_cfg['cmd'], 'cwd': reload_cwd}
            if say:
                say('dev: reload: %s (in %s)' % (reload_cfg['cmd'], reload_cwd))
            rkey = S.scope_key(RELOAD_JOB, device)
            try:
                S.start(RELOAD_JOB, reload_cfg['argv'], kind='job', cwd=reload_cwd, ttl_s=reload_timeout + 60,
                        device=device, extra_env=backend_env)
                got = S.wait(rkey, reload_timeout)
            except S.SvcError as e:
                if e.kind == 'timeout':
                    S.stop(rkey, 'reload-timeout')
                done('reload', False, 'the reload command %s: %s' % ('did not finish in %g s' % reload_timeout if e.kind == 'timeout' else 'did not start', e.message),
                     route='exec', tail=(e.extra.get('job') or {}).get('tail'), **shown)
                return result(False, 1, stopped_at='reload', next='frostline job logs %s' % RELOAD_JOB)
            if not got['ok']:
                done('reload', False, 'the reload command exited %s' % got.get('exit_code'), route='exec', tail=got.get('tail'), **shown)
                return result(False, 1, stopped_at='reload', next='frostline job logs %s' % RELOAD_JOB)
            ready_spec = reload_cfg.get('ready')
            if ready_spec:
                ok_ready, ready_err = _check_exec_ready(ready_spec, rkey, cli, reload_timeout)
                if not ok_ready:
                    done('reload', False, ready_err, route='exec', ready=ready_spec, **shown)
                    return result(False, 1, stopped_at='reload', next='frostline job logs %s' % RELOAD_JOB)
            if expect_visible and expect_visible != ready_spec:
                ok_vis, vis_err = _check_exec_ready('label:' + expect_visible, rkey, cli, reload_timeout)
                if not ok_vis:
                    done('reload', False, vis_err, route='exec', **shown)
                    return result(False, 1, stopped_at='reload')
            if exec_commit:
                st_data = read_state(root)
                st_data['applied_commit'] = exec_commit
                st_data['applied_session'] = st.get('session')
                st_data.pop('reload_pending_commit', None)
                st_data.pop('reload_pending_session', None)
                write_state(root, st_data)
            done('reload', True, 'exec', route='exec', **shown, **({'ready': ready_spec} if ready_spec else {}))
    elif app_up:
        done('app', True, '%s is already up' % app, skipped=True)
    elif dry_run:
        if is_adapter:
            plan.append(f"launch {app} using the shipped {reload_cfg['kind']} adapter")
        else:
            plan.append(shlex.join(up_args(app, minutes, list(launch) + (['--app-arg=' + bk_arg, '--app-arg=' + backend_shown(backend)] if backend and bk_arg else []))))
        if origin is not None:
            plan.append('backend probe: check the configured URL from inside the device')
    else:
        t = time.time()
        options: list[str] = list(launch)
        launch_io = {}
        if backend and bk_arg:
            options.append('--app-arg=' + bk_arg)
            if CU.app_arg_exposes_url(backend):
                options.extend(('--secrets=-', '--secret-arg=frostline.backend'))
                launch_io['input_data'] = json.dumps({'frostline.backend': backend}).encode()
            else:
                options.append('--app-arg=' + backend)
        if origin is not None:
            options.append('--project-origin=' + origin)
        if is_adapter:
            o = run_adapter(reload_cfg, device, {'action': 'up', 'app': name or app, 'minutes': minutes, 'launch': options,
                                                 'expect_visible': expect_visible, 'services': ports})
            rc = 0 if o.get('ok') else 1
        else:
            rc, o = cli(up_args(name or app, minutes, options), **launch_io)
        backend_receipt = (o or {}).get('backend_probe')
        if rc or (o or {}).get('state') != 'ready':
            done('app', False, (o or {}).get('message') or 'up did not reach a ready screen (exit %s)' % rc)
            return result(False, rc or 1, stopped_at='app', next=(o or {}).get('next') or 'frostline doctor')
        if backend and bk_arg:
            write_state(root, dict(read_state(root), backend_arg_url=backend))
        done('app', True, '%s up in %.1f s' % (app, time.time() - t))
    # ---- the recipe
    rname = recipe or settings.get('default_recipe')
    if origin is not None and not dry_run and backend_receipt is None:
        _, backend_receipt = cli(['net', 'probe', '--app-origin', '--project-origin=' + origin])
        if backend_receipt is None:
            backend_receipt = {'ok': False, 'message': 'The device did not return a backend probe result.'}
    if backend_receipt is not None:
        done('backend probe', bool(backend_receipt.get('ok')), backend_receipt.get('message') or
             f"HTTP {backend_receipt.get('http_status')}", advisory=True)
    if no_recipe or not rname:
        done('recipe', True, 'none asked for' if no_recipe else 'no default_recipe in the project file', skipped=True)
    elif dry_run:
        plan.append('recipe %s' % rname)
    else:
        t = time.time()
        if say:
            say('dev: frostline recipe %s (in %s)' % (rname, root))
        rc, o = cli(['recipe', rname])
        o = o or {}
        if rc or o.get('ok') is False:
            rec = o.get('recipe') or {}
            done('recipe', False, o.get('message') or 'recipe %s failed (exit %s)' % (rname, rc),
                 **{k: rec[k] for k in ('step', 'command', 'expected', 'actual', 'screenshot') if rec.get(k) is not None})
            return result(False, rc or 1, stopped_at='recipe', next=o.get('next') or 'frostline recipe list')
        done('recipe', True, 'recipe %s passed%s' % (rname, ' (no step checks the screen)' if o.get('unchecked') else ''))
    if dry_run:
        return 0, {'ok': True, 'cmd': 'dev', 'action': 'dry-run', 'stages': stages, 'would': plan, 'next': 'the same command without --dry-run'}
    return result(True, 0, next='frostline look')


def lines_of(out):
    if out.get('action') == 'dry-run':
        return ['dev would (nothing was done):'] + ['  ' + p for p in out['would']]
    lines = []
    for s in out.get('stages', []):
        lines.append('%s %-18s %s%s' % ('+' if s['ok'] else 'x', s['stage'], s['detail'], '   (%.1f s)' % s['took_s'] if s.get('took_s', 0) >= 0.1 and not s.get('skipped') else ''))
        if s.get('command'):
            lines.append('      $ %s   (in %s)' % (s['command'], s.get('cwd')))
        for t in (s.get('tail') or [])[-6:] if not s['ok'] else []:
            lines.append('      | %s' % t)
        if not s['ok'] and s.get('expected'):
            lines.append('      expected: %s   on screen: %s' % (s['expected'], ', '.join((s.get('actual') or {}).get('visible', [])[:12])))
    if not out.get('ok'):
        run = out.get('running') or {}
        lines.append('stopped at %s. Still running: %s%s' % (out.get('stopped_at'), ', '.join(j['name'] for j in run.get('services', [])) or 'no services',
                                                              '; %s on the device' % (run['device'].get('display') or run['device'].get('bundle_id')) if (run.get('device') or {}).get('up') else '; no device'))
        lines.append('  to stop them: frostline svc down --all; frostline down')
    return lines + ['Next: %s' % out.get('next', 'frostline look')]
