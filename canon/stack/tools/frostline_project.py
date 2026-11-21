"""frostline_project.py (agent-loop lane): the project an agent works in, and the recipes it keeps there.

A recipe is a Maestro-subset flow (`frostline flow`) kept as `.frostline/recipes/NAME.yaml` in the app's repository, so it
travels with the code and is reviewed in pull requests. The first comment line of the file is its description. A box-local
folder, `~/.frostline/recipes/`, holds scratch recipes of one account that no repository owns.

This module only looks. It runs as the caller (the installed `frostline` command is the client, which reads your files as you; the
service user cannot read a mode-750 home), never writes, never follows a link out of the recipe folder, and answers in a few
hundred bytes however large the repository is. What a recipe says is the repository's text, not Frostline's: names and
descriptions are cut to one short printable line each before they reach an agent.
"""
import os
import re
import stat
from pathlib import Path, PurePosixPath

RECIPE_DIR = ('.frostline', 'recipes')
SUFFIXES = ('.yaml', '.yml')
NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
MAX_RECIPES = 50          # more than this in one folder: the list says it was cut
MAX_RECIPE_BYTES = 64 * 1024
MAX_DESCRIPTION = 120
MAX_LEVELS = 24           # how far up from the working folder a project is looked for
HEAD_LINES = 20           # the description is the first comment line within these


def _clean(text, limit):
    """one printable line, cut at `limit` characters"""
    text = ''.join(c if c.isprintable() else ' ' for c in text).strip()
    text = re.sub(r'\s+', ' ', text)
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def description_of(path):
    """the first comment line of a recipe file ('' when it has none): `# open the dev bundle and hide the overlay`"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ''
    try:
        with os.fdopen(fd, 'rb') as f:
            head = f.read(4096).decode('utf-8', 'replace')
    except OSError:
        return ''
    for line in head.splitlines()[:HEAD_LINES]:
        line = line.strip()
        if line.startswith('#'):
            return _clean(line.lstrip('#').strip(), MAX_DESCRIPTION)
    return ''


def _owned(st, uid):
    return st.st_uid in (uid, 0)


def unsafe_project_file(root, uid=None):
    """why `services:` commands of this project's file must not be started on its say-so, or '' when they may: the file and its folder
    must be yours and not writable by your group or others (anyone who can change the file chooses what runs as you)"""
    uid = os.getuid() if uid is None else uid
    for path, what in ((Path(root).joinpath(*PROJECT_FILE), 'the project file'), (Path(root).joinpath(PROJECT_FILE[0]), 'its .frostline folder')):
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if st.st_uid != uid:
            return '%s (%s) is not yours (owner uid %d): the commands in it would run as you on its owner\'s say-so' % (what, path, st.st_uid)
        if st.st_mode & 0o022:
            return '%s (%s) can be changed by others (mode %o): chmod go-w %s' % (what, path, stat.S_IMODE(st.st_mode), path)
    return ''


def find_root(start=None, uid=None):
    """the nearest folder at or above `start` that has a `.frostline` folder of its own (or root's): None when there is none.
    A `.frostline` another account made (a shared /tmp) is not a project of yours."""
    uid = os.getuid() if uid is None else uid
    here = Path(start or os.getcwd()).absolute()
    for level, folder in enumerate([here] + list(here.parents)):
        if level > MAX_LEVELS:
            break
        try:
            st = os.lstat(folder / RECIPE_DIR[0])
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode) and _owned(st, uid):
            return folder
    return None


CHECK_RE = re.compile(r'(?m)^\s*-?\s*(assert\w+|extendedWaitUntil)\s*:')


def has_check(path):
    """whether the recipe file has a step that checks the screen (an assert or an extendedWaitUntil): a recipe of taps alone passes on any screen"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as f:
            return CHECK_RE.search(f.read(MAX_RECIPE_BYTES).decode('utf-8', 'replace')) is not None
    except OSError:
        return False


def recipes_in(folder, where, uid=None):
    """[{name, description, where, file}] for the recipe files directly in `folder` (sorted by name), and whether the list was cut.
    A link, a folder, a file larger than MAX_RECIPE_BYTES and a name that is not a plain word are left out."""
    uid = os.getuid() if uid is None else uid
    rows, cut = [], False
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return rows, cut
    seen = set()
    for entry in names:
        stem, suffix = os.path.splitext(entry)
        if suffix not in SUFFIXES or not NAME_RE.match(stem) or stem in seen:
            continue
        path = os.path.join(folder, entry)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_RECIPE_BYTES or not _owned(st, uid):
            continue
        if len(rows) >= MAX_RECIPES:
            cut = True
            break
        seen.add(stem)
        rows.append({'name': stem, 'description': description_of(path), 'where': where, 'file': path, 'checks': has_check(path)})
    return rows, cut


def recipe_folder(root):
    return Path(root).joinpath(*RECIPE_DIR)


def box_folder(home=None):
    return Path(home or os.path.expanduser('~')).joinpath(*RECIPE_DIR)


def summary(start=None, home=None, uid=None):
    """What a new agent should be told about the folder it works in, or None when there is nothing to tell:
    {'project': ROOT or None, 'recipes': [{name, description, where, file}], 'cut': bool}. A name in both places is the
    project's (its repository wins over the account's scratch folder)."""
    root = find_root(start, uid)
    rows, cut = [], False
    seen_dirs = set()
    sources = []
    if root is not None:
        sources.append((recipe_folder(root), 'project'))
    sources.append((box_folder(home), 'box'))
    names = set()
    for folder, where in sources:
        try:
            real = os.path.realpath(folder)
        except OSError:
            continue
        if real in seen_dirs or os.path.islink(folder):
            continue
        seen_dirs.add(real)
        got, more = recipes_in(folder, where, uid)
        cut = cut or more
        for row in got:
            if row['name'] not in names:
                names.add(row['name'])
                rows.append(row)
    if root is None and not rows:
        return None
    settings, problems = read_project_file(root, uid) if root is not None else ({}, [])
    services, service_problems = read_services(root, uid) if root is not None else ({}, [])
    native, native_problems = read_native(root, uid) if root is not None else ([], [])
    reload_cfg, reload_problems = read_reload(root, settings, uid) if root is not None else (None, [])
    return {'project': str(root) if root is not None else None, 'recipes': rows, 'cut': cut,
            'settings': settings, 'settings_problems': problems + service_problems + native_problems + reload_problems,
            'services': services, 'native': native, 'reload': reload_cfg}


PROJECT_FILE = ('.frostline', 'project.yaml')
MAX_PROJECT_BYTES = 8 * 1024
PROJECT_KEYS = ('app', 'default_recipe', 'bundle', 'build', 'metro_service', 'ready_label', 'backend_env', 'backend_arg', 'reload_settle_s', 'visual_parity', 'surprise_mask')
_ENV_RE = re.compile(r'^[A-Z_][A-Z0-9_]{0,63}$')
_ARG_RE = re.compile(r'^--?[A-Za-z][A-Za-z0-9_.-]{0,62}$')
BUNDLE_SUFFIXES = ('.app', '.zip', '.tar.gz', '.tgz')
_APP_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._ -]{0,63}$')


def read_project_file(root, uid=None):
    """the minimal project file, `.frostline/project.yaml`: flat `key: value` lines, no nesting.
        app: MyApp                 # the added app's name: recipes run on it when no --app is given
        default_recipe: open-dev   # what `frostline recipe` with no name runs
        bundle: build/MyApp.app    # the built app (.app, .zip, .tar.gz) inside the project: `frostline dev` adds it when it changed
        build: ./scripts/build-sim.sh   # the project's own command that makes the bundle: `frostline dev --build` runs it, nothing else does
        backend_env: EXPO_PUBLIC_API_URL   # how `frostline dev --backend URL` tells the app: an environment variable of the commands dev starts
        backend_arg: --api-url             # or a launch argument of the app, given before the URL (either or both)
        reload_settle_s: 20                # seconds `frostline dev` keeps between a reload's app-ready and the next reload (0 to 300; default 20)
    Returns ({key: value}, [problems]); an unreadable, oversized or foreign file is a problem and reads as empty. Unknown keys
    are ignored (a later release may read them)."""
    uid = os.getuid() if uid is None else uid
    path = Path(root).joinpath(*PROJECT_FILE)
    try:
        st = os.lstat(path)
    except OSError:
        return {}, []
    if not stat.S_ISREG(st.st_mode) or not _owned(st, uid):
        return {}, ['%s is not a plain file of yours' % path]
    if st.st_size > MAX_PROJECT_BYTES:
        return {}, ['%s is larger than %d bytes' % (path, MAX_PROJECT_BYTES)]
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as f:
            text = f.read(MAX_PROJECT_BYTES + 1).decode('utf-8', 'replace')
    except OSError as e:
        return {}, ['cannot read %s: %s' % (path, e.strerror or e)]
    out, problems = {}, []
    for n, raw in enumerate(text.splitlines(), 1):
        if raw[:1] in (' ', '\t'):   # a nested line belongs to a section (services:), not to a top-level key
            continue
        line = re.sub(r'\s+#.*$', '', raw).strip()
        if not line or line.startswith('#') or line == '---':
            continue
        key, sep, value = line.partition(':')
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '\'"':   # one pair of surrounding quotes, not every quote at an end
            value = value[1:-1]
        if not sep or not key:
            problems.append('line %d is not "key: value"' % n)
            continue
        if key not in PROJECT_KEYS:
            continue
        if key == 'visual_parity' and value not in ('true', 'false'):
            problems.append('line %d: visual_parity takes true or false' % n)
        elif key == 'surprise_mask' and len(value) > 512:
            problems.append('line %d: surprise_mask is too long' % n)
        elif key == 'app' and not _APP_RE.match(value):
            problems.append('line %d: app must be the name of an added app (letters, digits, . _ - and spaces)' % n)
        elif key in ('default_recipe', 'metro_service') and not NAME_RE.fullmatch(value):
            problems.append('line %d: %s must be a name' % (n, key))
        elif key == 'bundle' and (not value.endswith(BUNDLE_SUFFIXES) or value.startswith(('/', '~')) or '..' in Path(value).parts or len(value) > 200):
            problems.append('line %d: bundle is a built .app, .zip or .tar.gz inside the project (a relative path without ..)' % n)
        elif key == 'backend_env' and not _ENV_RE.fullmatch(value):
            problems.append('line %d: backend_env is an environment variable name (CAPITALS, digits, _)' % n)
        elif key == 'backend_arg' and not _ARG_RE.fullmatch(value):
            problems.append('line %d: backend_arg is a launch argument such as --api-url' % n)
        elif key == 'reload_settle_s' and not (re.fullmatch(r'[0-9]{1,3}', value) and 0 <= int(value) <= 300):
            problems.append('line %d: reload_settle_s is a whole number of seconds, 0 to 300' % n)
        elif key == 'build' and (not value or len(value) > 400 or any(not c.isprintable() for c in value)):
            problems.append('line %d: build is one line, at most 400 characters' % n)
        else:
            out[key] = value if key == 'build' else _clean(value, 64 if key != 'bundle' else 200)
    return out, problems


SERVICE_KEYS = ('run', 'ready', 'port', 'ttl', 'env_file', 'cwd')
MAX_SERVICES = 20
MAX_NATIVE = 20


def read_native(root, uid=None):
    """the `native:` section of `.frostline/project.yaml`: tracked paths or globs inside the project whose change between two
    source commits needs a native rebuild instead of a JavaScript reload:
        native:
          - ios/**
          - native/src
    Glob semantics: patterns are case-sensitive, additive (leading `!` exclusions are rejected), and relative to the project
    root without `..`. `**/` matches zero or more directory segments; `*` uses fnmatch semantics and crosses `/`. A literal
    path without wildcards (`*`, `?`, `[`) matches itself and all descendants. Untracked or generated files not committed to
    Git (such as `node_modules/`, CocoaPods `Pods/`, or local build outputs) are out of scope; use `--build` when untracked
    native inputs change. Returns ([patterns], [problems])."""
    uid = os.getuid() if uid is None else uid
    path = Path(root).joinpath(*PROJECT_FILE)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            mark = os.fstat(stream.fileno())
            if not stat.S_ISREG(mark.st_mode) or not _owned(mark, uid):
                return [], ['native: project file is not a regular file of yours']
            data = stream.read(MAX_PROJECT_BYTES + 1)
    except FileNotFoundError:
        return [], []
    except OSError:
        return [], ['native: cannot read the project file']
    if len(data) > MAX_PROJECT_BYTES:
        return [], ['native: project file exceeds %d bytes' % MAX_PROJECT_BYTES]
    return parse_native(data.decode('utf-8', 'replace'))


def parse_native(text):
    if not re.search(r'''(?m)^(?:native|"native"|'native')\s*:''', text):
        return [], []
    try:
        import yaml
        data = yaml.safe_load(text)
    except ImportError:
        return [], ['native: needs PyYAML (sudo apt install python3-yaml)']
    except Exception as e:   # noqa: BLE001 - a YAML syntax error is the file's problem, not a crash
        return [], ['native: %s' % str(e).splitlines()[0][:120]]
    block = data.get('native') if isinstance(data, dict) else None
    if block is None:
        return [], []
    if not isinstance(block, list) or len(block) > MAX_NATIVE:
        return [], ['native: must be a list of at most %d paths or globs' % MAX_NATIVE]
    out, problems = [], []
    for n, pattern in enumerate(block, 1):
        if isinstance(pattern, str) and pattern.startswith('!'):
            problems.append('native: entry %d must not start with ! (exclusion patterns are not supported)' % n)
            continue
        if isinstance(pattern, str):
            while pattern.startswith('./'):
                pattern = pattern[2:]
        if isinstance(pattern, str) and pattern.startswith('!'):
            problems.append('native: entry %d must not start with ! (exclusion patterns are not supported)' % n)
            continue
        if (not isinstance(pattern, str) or not pattern or '\0' in pattern or len(pattern) > 200
                or not all(c.isprintable() for c in pattern) or pattern.startswith(('/', '~'))
                or not PurePosixPath(pattern).parts or '..' in PurePosixPath(pattern).parts):
            problems.append('native: entry %d must be a relative path or glob inside the project (at most 200 characters)' % n)
            continue
        out.append(pattern)
    return out, problems


def native_hits(paths, patterns, *, submodules=()):
    """the changed paths the native: list covers: case-sensitive and additive (no `!` negations). A wildcard pattern uses
    fnmatch (`*` crosses `/`, `**/` matches zero or more directories); a literal path without `*?[` matches itself and any
    descendant (`native/src` covers `native/src/one.m`). A changed submodule gitlink in `submodules` matches any pattern
    covering its mount path or descendants under that mount path, reporting the mount path."""
    from fnmatch import translate

    globs, prefixes = [], []
    for pattern in patterns:
        if any(c in pattern for c in '*?['):
            # NUL cannot appear in a validated pattern. Substitute the optional directory
            # prefix after fnmatch translates the remaining glob syntax.
            optional = re.sub(r'(?<![^/])\*\*/', lambda _: '\0', pattern)
            globs.append((pattern, re.compile(translate(optional).replace('\0', '(?:.*/)?'))))
        else:
            prefixes.append(PurePosixPath(pattern).as_posix())
    sub_set = set(submodules)
    hits = []
    for path in paths:
        if any(rx.fullmatch(path) for _, rx in globs) or any(path == prefix or path.startswith(prefix + '/') for prefix in prefixes):
            hits.append(path)
        elif path in sub_set and (
                any(rx.fullmatch(path + '/') or pat.startswith(path + '/') for pat, rx in globs)
                or any(prefix.startswith(path + '/') for prefix in prefixes)):
            hits.append(path)
    return hits


def read_services(root, uid=None):
    """the `services:` section of `.frostline/project.yaml`, as {name: {run, ready, port, ttl, env_file_abs, cwd_abs}}:
        services:
          backend:
            run: ./run-backend.sh --port ${PORT}
            ready: http://127.0.0.1:${PORT}/health     # or port:N, or log:REGEX
            port: auto
            shared: true                               # one for every device of yours that uses this project (a Metro); default: one per device
            kind: metro                               # optional: start Expo with Bonjour disabled by default
            env_file: .env.local                       # KEY=VALUE, mode 600: never printed, never in the log
    Needs PyYAML (the flow runner needs it too). A file or entry that does not fit is left out; the problems are returned too."""
    uid = os.getuid() if uid is None else uid
    path = Path(root).joinpath(*PROJECT_FILE)
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or not _owned(st, uid) or st.st_size > MAX_PROJECT_BYTES:
            return {}, []
        text = path.read_text(errors='replace')
    except OSError:
        return {}, []
    if 'services:' not in text:
        return {}, []
    try:
        import yaml
        data = yaml.safe_load(text)
    except ImportError:
        return {}, ['services: need PyYAML (sudo apt install python3-yaml)']
    except Exception as e:   # noqa: BLE001 - a YAML syntax error is the file's problem, not a crash
        return {}, ['services: %s' % str(e).splitlines()[0][:120]]
    block = data.get('services') if isinstance(data, dict) else None
    if not isinstance(block, dict):
        return {}, ['services: is not a list of named services'] if block is not None else []
    out, problems = {}, []
    base = Path(root).resolve()

    def inside(rel, what):
        target = (base / str(rel)).resolve()
        if base != target and base not in target.parents:
            problems.append('%s: %s points outside the project' % (what, rel))
            return None
        return str(target)
    for name, d in list(block.items())[:MAX_SERVICES]:
        if not isinstance(name, str) or not NAME_RE.match(name) or not isinstance(d, dict) or not isinstance(d.get('run'), str) or not d['run'].strip():
            problems.append('services: %r needs a name like a word and a `run:` command' % (name,))
            continue
        entry = {'run': d['run'].strip()[:1024]}
        if d.get('kind') is not None:
            if d['kind'] not in ('metro', 'service'):
                problems.append('services: %s kind must be metro or service' % name)
                continue
            entry['kind'] = d['kind']
        for key in ('ready', 'port'):
            if d.get(key) is not None:
                entry[key] = str(d[key])
        if d.get('ttl') is not None:
            try:
                entry['ttl'] = float(d['ttl'])
            except (TypeError, ValueError):
                problems.append('services: %s ttl is a number of seconds' % name)
        if d.get('shared') is not None:
            if isinstance(d['shared'], bool):
                if d['shared']:
                    entry['shared'] = True
            else:
                problems.append('services: %s shared is true or false' % name)
        if d.get('env_file'):
            entry['env_file_abs'] = inside(d['env_file'], '%s env_file' % name)
        entry['cwd_abs'] = inside(d.get('cwd') or '.', '%s cwd' % name)
        if entry['cwd_abs'] is None or ('env_file' in d and d.get('env_file') and entry.get('env_file_abs') is None):
            continue
        out[name] = entry
    return out, problems


RELOAD_KINDS = ('exec', 'metro')
RELOAD_MAX_CMD_BYTES = 400
RELOAD_MAX_ARGV = 64
RELOAD_MAX_ARGV_BYTES = 1024
RELOAD_MAX_READY_BYTES = 200
_READY_SCHEME_RE = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]*:')


def _validate_reload_ready(value):
    """Validate `reload.ready`: loopback http(s), port:N, log:REGEX, label:TEXT, visible:TEXT, or plain UI label."""
    if not isinstance(value, str):
        return None, 'reload: ready must be a string'
    text = value.strip()
    if not text or len(text) > RELOAD_MAX_READY_BYTES or any(not c.isprintable() for c in text):
        return None, 'reload: ready must be a printable string of at most %d characters' % RELOAD_MAX_READY_BYTES
    if text.startswith(('http://', 'https://', 'port:', 'log:')):
        import frostline_svc as S
        try:
            return S.parse_ready(text), None
        except S.SvcError as e:
            return None, 'reload: ' + e.message
    if text.startswith(('label:', 'visible:')):
        label = text.partition(':')[2].strip()
        if not label:
            return None, 'reload: %s needs a label' % text.partition(':')[0]
        return text, None
    if _READY_SCHEME_RE.match(text):
        return None, 'reload: unknown ready check %r (use http://127.0.0.1:PORT/path, port:N, log:REGEX, label:TEXT, or a screen label)' % text[:40]
    return text, None


def normalize_reload(settings=None, reload_cfg=None):
    """Return normalized reload hook dict ({kind: 'exec'|'metro', ...}) or None, preserving legacy top-level keys."""
    if isinstance(reload_cfg, dict) and reload_cfg.get('kind') in RELOAD_KINDS:
        return dict(reload_cfg)
    settings = settings or {}
    if settings.get('metro_service'):
        entry = {'kind': 'metro', 'service': settings['metro_service'], 'legacy': True}
        if settings.get('reload_settle_s') is not None:
            entry['settle_s'] = str(settings['reload_settle_s'])
        if settings.get('ready_label'):
            entry['ready_label'] = settings['ready_label']
        return entry
    return None


def parse_reload_text(text, root, settings=None):
    """Parse and validate the `reload:` section from explicit YAML text (live file or committed Git blob).

    Trust promise for `reload: { kind: exec }`: `--trust-source <40-hex-SHA>` binds the parsed
    `reload:` hook configuration (command, argv, cwd, ready check, timeout) to the immutable commit's
    `.frostline/project.yaml` blob and verifies the live file matches byte-for-byte. Relative scripts
    and repository dependencies invoked by that hook run from the caller-owned checkout tree.
    """
    import shlex
    settings = settings or {}
    if not re.search(r'(?m)^reload\s*:', text):
        return normalize_reload(settings, None), []
    try:
        import yaml
        data = yaml.safe_load(text)
    except ImportError:
        return None, ['reload: need PyYAML (sudo apt install python3-yaml)']
    except Exception as e:   # noqa: BLE001
        return None, ['reload: %s' % str(e).splitlines()[0][:120]]
    block = data.get('reload') if isinstance(data, dict) else None
    if block is None:
        return normalize_reload(settings, None), []
    if not isinstance(block, dict):
        return None, ['reload: must be a mapping with `kind: exec` or `kind: metro`']
    kind = block.get('kind')
    if kind not in RELOAD_KINDS:
        return None, ['reload: kind must be exec or metro (got %r)' % (kind,)]
    problems = []
    if kind == 'metro':
        service = block.get('service') if block.get('service') is not None else block.get('metro_service')
        legacy_svc = settings.get('metro_service')
        if service is not None:
            if not isinstance(service, str) or not NAME_RE.fullmatch(service.strip()):
                problems.append('reload: service must be a service name')
                service = None
            else:
                service = service.strip()
        if service and legacy_svc and service != legacy_svc:
            problems.append('reload: service (%s) conflicts with top-level metro_service (%s)' % (service, legacy_svc))
        service = service or legacy_svc
        settle = block.get('settle_s') if block.get('settle_s') is not None else block.get('reload_settle_s')
        if settle is not None:
            if isinstance(settle, bool) or not (isinstance(settle, int) or (isinstance(settle, str) and re.fullmatch(r'[0-9]{1,3}', settle.strip()))) or not 0 <= int(str(settle).strip()) <= 300:
                problems.append('reload: settle_s must be a whole number of seconds, 0 to 300')
                settle = None
            else:
                settle = str(int(str(settle).strip()))
        else:
            settle = settings.get('reload_settle_s')
        ready = block.get('ready') if block.get('ready') is not None else block.get('ready_label')
        if ready is not None:
            if not isinstance(ready, str) or not ready.strip() or len(ready.strip()) > RELOAD_MAX_READY_BYTES or any(not c.isprintable() for c in ready):
                problems.append('reload: ready must be a printable label string')
                ready = None
            else:
                ready = _clean(ready, RELOAD_MAX_READY_BYTES)
        else:
            ready = settings.get('ready_label')
        if problems:
            return None, problems
        entry = {'kind': 'metro'}
        if service:
            entry['service'] = service
        if settle is not None:
            entry['settle_s'] = settle
        if ready:
            entry['ready_label'] = ready
        return entry, []
    # kind == 'exec'
    raw_cmd = block.get('cmd')
    argv = None
    cmd_text = None
    if isinstance(raw_cmd, str):
        cleaned = raw_cmd.strip()
        if not cleaned or len(cleaned) > RELOAD_MAX_CMD_BYTES or any(not c.isprintable() for c in cleaned):
            problems.append('reload: cmd must be one printable line of at most %d characters' % RELOAD_MAX_CMD_BYTES)
        else:
            try:
                argv = shlex.split(cleaned)
            except ValueError as e:
                problems.append('reload: cmd has invalid quoting: %s' % str(e)[:80])
            else:
                if not argv:
                    problems.append('reload: cmd must not be empty')
                else:
                    cmd_text = cleaned
    elif isinstance(raw_cmd, list):
        if not raw_cmd or len(raw_cmd) > RELOAD_MAX_ARGV or any(
                not isinstance(a, str) or not a or '\0' in a or any(not c.isprintable() for c in a) for a in raw_cmd):
            problems.append('reload: cmd list must be 1 to %d non-empty printable strings' % RELOAD_MAX_ARGV)
        elif sum(len(a) for a in raw_cmd) > RELOAD_MAX_ARGV_BYTES:
            problems.append('reload: cmd list exceeds %d characters' % RELOAD_MAX_ARGV_BYTES)
        else:
            argv = list(raw_cmd)
            cmd_text = shlex.join(argv)
    else:
        problems.append('reload: kind: exec needs a `cmd:` string or argv list')
    ready_spec = None
    if block.get('ready') is not None:
        ready_spec, err = _validate_reload_ready(block['ready'])
        if err:
            problems.append(err)
    timeout_s = 60.0
    if block.get('timeout_s') is not None:
        raw_t = block['timeout_s']
        try:
            import math
            if isinstance(raw_t, bool):
                raise ValueError
            timeout_s = float(raw_t)
            if not math.isfinite(timeout_s) or not 1.0 <= timeout_s <= 600.0:
                raise ValueError
        except (TypeError, ValueError):
            problems.append('reload: timeout_s must be a number of seconds from 1 to 600')
    base = Path(root).resolve()
    raw_cwd = block.get('cwd') or '.'
    cwd_abs = None
    if not isinstance(raw_cwd, str) or Path(raw_cwd).is_absolute() or '..' in Path(raw_cwd).parts:
        problems.append('reload: cwd must be a relative path inside the project')
    else:
        target = (base / raw_cwd).resolve()
        if base != target and base not in target.parents:
            problems.append('reload: cwd %s points outside the project' % raw_cwd)
        else:
            cwd_abs = str(target)
    if problems:
        return None, problems
    entry = {'kind': 'exec', 'cmd': cmd_text, 'argv': argv, 'cwd_abs': cwd_abs, 'timeout_s': timeout_s}
    if ready_spec is not None:
        entry['ready'] = ready_spec
    return entry, []


def read_reload(root, settings=None, uid=None):
    """Read and normalize the `reload:` section of `.frostline/project.yaml`.

    Stack-agnostic schema:
        reload:
          kind: exec
          cmd: ./scripts/hot-reload.sh    # string or argv list; gated by --trust-source <40-hex-SHA>
          ready: log:Reloaded             # optional: http://127.0.0.1:.../path, port:N, log:REGEX, label:TEXT, or screen label
          cwd: .                          # optional relative directory inside project
          timeout_s: 60                   # optional 1..600

        reload:
          kind: metro                     # opt-in RN/Expo adapter
          service: metro                  # service name in `services:` (or legacy top-level `metro_service:`)
          settle_s: 20                    # optional 0..300 (or legacy top-level `reload_settle_s:`)
          ready: Home                     # optional ready label (or legacy top-level `ready_label:`)

    Legacy files with top-level `metro_service:` (and optional `reload_settle_s:`/`ready_label:`) normalize to `kind: metro`.
    """
    uid = os.getuid() if uid is None else uid
    settings = settings or {}
    path = Path(root).joinpath(*PROJECT_FILE)
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or not _owned(st, uid) or st.st_size > MAX_PROJECT_BYTES:
            return normalize_reload(settings, None), []
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as f:
            text = f.read(MAX_PROJECT_BYTES + 1).decode('utf-8', 'replace')
    except OSError:
        return normalize_reload(settings, None), []
    return parse_reload_text(text, root, settings)


def find_recipe(sm, name):
    """the recipe called NAME in a summary (project first), or None"""
    for row in (sm or {}).get('recipes', []):
        if row['name'] == name:
            return row
    return None


def public(sm):
    """the part of a summary an agent is told: a list of {name, description, where, file} and the project folder"""
    if not sm:
        return None
    out = {'recipes': [dict({k: r[k] for k in ('name', 'description', 'where', 'file') if r.get(k) or k == 'name'},
                            **({'checks': False} if r.get('checks') is False else {})) for r in sm['recipes']]}
    if sm.get('project'):
        out['project'] = sm['project']
    if sm.get('cut'):
        out['recipes_cut'] = MAX_RECIPES
    if sm.get('services'):
        out['services'] = sorted(sm['services'])
    if sm.get('native'):
        out['native_paths'] = list(sm['native'])
    if sm.get('settings'):
        out['project_file'] = dict(sm['settings'])
    if sm.get('reload'):
        rel = {'kind': sm['reload']['kind']}
        if sm['reload'].get('service'):
            rel['service'] = sm['reload']['service']
        if sm['reload'].get('ready'):
            rel['ready'] = sm['reload']['ready']
        out['reload'] = rel
    if sm.get('settings_problems'):
        out['project_file_problems'] = list(sm['settings_problems'])
    return out


def line(sm):
    """one sentence for a human or an agent: 'recipes here: open-dj, hide-dev   (run one: frostline recipe open-dj)'"""
    if sm and sm.get('services') and not sm.get('recipes'):
        return 'services here: %s   (start one: frostline svc up %s)' % (', '.join(sorted(sm['services'])), sorted(sm['services'])[0])
    if not sm or not sm.get('recipes'):
        return ''
    rows = sm['recipes']
    names = [r['name'] for r in rows]
    shown = ', '.join(names[:8]) + (' and %d more' % (len(names) - 8) if len(names) > 8 else '')
    text = 'recipes here: %s   (run one: frostline recipe %s)' % (shown, rows[0]['name'])
    if sm.get('services'):
        text += '\nservices here: %s   (start one: frostline svc up %s)' % (', '.join(sorted(sm['services'])), sorted(sm['services'])[0])
    return text
