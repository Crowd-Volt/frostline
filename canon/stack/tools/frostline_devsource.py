"""Caller-owned source checkout and preparation for frostline dev."""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import resource
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_LIMIT = 2 << 30
MAX_FILES = 20000
MAX_HASH_BYTES = 4 << 30
GIT_SECONDS = 180
MAX_PROJECT_FILE = 1 << 20
COMMIT_WORD = re.compile(r'[0-9a-fA-F]{7,64}')


class SourceError(ValueError):
    def __init__(self, message, **details):
        super().__init__(message)
        self.details = details


def source_root():
    state = os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state'
    return Path(state) / 'frostline/dev-source'


def stage_of(path):
    """the stage folder of a path inside a fetched checkout, or None for any other path"""
    try:
        resolved, root = Path(path).expanduser().resolve(), source_root().resolve()
        parts = resolved.relative_to(root).parts
    except (OSError, ValueError):
        return None
    return root / parts[0] if parts and re.fullmatch('[0-9a-f]{20}', parts[0]) else None


@contextlib.contextmanager
def lock():
    root = source_root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    mine = os.lstat(root)
    if not stat.S_ISDIR(mine.st_mode) or mine.st_uid != os.getuid() or mine.st_mode & 0o022:
        raise SourceError(f'{root} must be a folder of yours that others cannot write (a link or another owner is refused)')
    with (root / 'lock').open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(data, f)
            f.flush()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def read(path):
    try:
        with path.open() as stream:
            return json.load(stream)
    except (OSError, ValueError):
        return {}


def bytes_used(path):
    return sum(os.lstat(Path(folder) / child).st_size for folder, dirs, files in os.walk(path)
               for child in files)


def check_size(size, limit):
    if size > limit:
        raise SourceError(f'checkout needs {size} bytes, cap is {limit} bytes; raise --source-limit-mib',
                          size_bytes=size, cap_bytes=limit)


def safe_repo(value):
    path = Path(value).expanduser()
    if path.is_absolute() and path.is_dir():
        return str(path.resolve())
    url = urlsplit(value)
    if (url.scheme not in ('https', 'ssh') or not url.hostname or url.password is not None or url.query
            or url.fragment or (url.scheme == 'https' and url.username) or any(c.isspace() for c in value)):
        raise SourceError('use an absolute local Git path or an HTTPS/SSH URL without embedded credentials')
    return value


def git_env():
    """a caller's GIT_DIR, GIT_WORK_TREE, GIT_CONFIG_* and the rest must not steer these calls into the caller's own repository"""
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    env.update(GIT_TERMINAL_PROMPT='0', GIT_SSH_COMMAND='ssh -o BatchMode=yes')
    return env


def scrub(text):
    """a bounded tail of git's own words, with no user info of a URL in it"""
    text = re.sub(r'(://)[^/@\s]*@', r'\1', text.decode(errors='replace'))
    return ' / '.join(line.strip() for line in text.splitlines()[-4:] if line.strip())[-400:]


def git(root, args, say, *, limit, capture=False):
    command = ['git', '-c', 'core.hooksPath=/dev/null', '-c', 'protocol.ext.allow=never',
               '-c', 'protocol.file.allow=always', '-c', 'gc.auto=0', '-c', 'maintenance.auto=false',
               '-C', str(root), *args]
    say(f'dev: {shlex.join(command)}')
    def file_limit():
        os.umask(0o077)
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out if capture else subprocess.DEVNULL,
                                   stderr=err, env=git_env(), preexec_fn=file_limit)
        started = time.monotonic()
        try:
            while process.poll() is None:
                check_size(bytes_used(root), limit)
                if time.monotonic() - started > GIT_SECONDS:
                    raise SourceError(f'git {args[0]} exceeded {GIT_SECONDS} seconds (a fixed limit)')
                time.sleep(.05)
            check_size(bytes_used(root), limit)
            if process.returncode:
                if process.returncode == -25:
                    check_size(limit + 1, limit)
                err.seek(0)
                raise SourceError(f'git {args[0]} failed (exit {process.returncode}); check the ref, credentials and checkout cap',
                                  git=scrub(err.read(8192)))
            out.seek(0)
            return out.read(limit + 1) if capture else b''
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def checkout_at(device):
    return source_root() / hashlib.sha256(device.encode()).hexdigest()[:20]


def claim(stage):
    """take the checkout for the caller about to use it: a reaper of an earlier session finds no session of its own in the
    receipt and leaves it alone. Called with the lock held."""
    receipt = read(stage / 'receipt.json')
    if receipt:
        receipt['session'] = None
        write(stage / 'receipt.json', receipt)
    return receipt


def checkout(device, repo, ref, limit, say):
    """fetch under the cap (the cap bounds the fetch; what `prepare` installs afterwards is reported, not capped)"""
    repo = safe_repo(repo)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/+-]{0,199}', ref or '') or '..' in ref:
        raise SourceError('give an explicit Git ref or commit')
    stage = checkout_at(device)
    receipt = read(stage / 'receipt.json')
    root = stage / 'worktree'
    if root.is_dir() and receipt.get('repository') == repo and receipt.get('ref') == ref:
        return root, claim(stage), True
    if stage.exists():
        if receipt:
            raise SourceError('this device already has a source checkout; down the existing dev session before switching sources')
        shutil.rmtree(stage)   # a fetch that was killed: no receipt, and the lock says nobody is fetching now
    stage.mkdir(mode=0o700)
    root.mkdir(mode=0o700)
    try:
        git(root, ['init', '--quiet', '--template='], say, limit=limit)
        # a filter driver named by the fetched tree's .gitattributes must not run from the caller's own Git config
        (root / '.git/info').mkdir(exist_ok=True)
        (root / '.git/info/attributes').write_text('* -filter -diff -merge\n')
        git(root, ['fetch', '--depth=1', '--no-tags', '--no-recurse-submodules', '--', repo, ref], say, limit=limit)
        commit = git(root, ['rev-parse', 'FETCH_HEAD^{commit}'], say, limit=limit, capture=True).decode().strip()
        listing = git(root, ['ls-tree', '-r', '-l', '-z', commit], say, limit=limit, capture=True)
        entries = listing.split(b'\0')[:-1]
        if len(entries) > MAX_FILES:
            raise SourceError(f'checkout has {len(entries)} files; the limit is {MAX_FILES}')
        tree_bytes = sum(int(record.split(b'\t', 1)[0].split()[-1]) for record in entries
                         if record.split(b'\t', 1)[0].split()[-1].isdigit())
        check_size(bytes_used(root) + tree_bytes, limit)
        git(root, ['checkout', '--quiet', '--detach', commit], say, limit=limit)
        fetched = bytes_used(root)
        receipt = dict(device=device, repository=repo, ref=ref, commit=commit, path=str(root), cap_bytes=limit,
                       fetched_bytes=fetched, size_bytes=fetched)
        write(stage / 'receipt.json', receipt)
        return root, receipt, False
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def trust_refusal(receipt, trust):
    """None when `trust` (the value given to --trust-source) names the commit of this checkout; else why not.
    trust is None (flag absent), '' (flag without a commit) or the commit id the caller read"""
    commit = receipt['commit']
    if trust is None:
        return f'review the checkout, then run again with: --trust-source {commit}'
    if not trust:
        return f'--trust-source needs the commit it trusts, not just the flag: --trust-source {commit}'
    if not COMMIT_WORD.fullmatch(trust) or not commit.startswith(trust.lower()):
        return f'--trust-source {trust} is not the commit of this checkout ({commit}); nothing was run'
    return None


def measure(device):
    """record how big the checkout is now, after prepare: status reads the record instead of walking the tree"""
    stage = checkout_at(device)
    receipt = read(stage / 'receipt.json')
    root = stage / 'worktree'
    if receipt and root.is_dir():
        receipt['size_bytes'] = bytes_used(root)
        write(stage / 'receipt.json', receipt)
    return receipt


def visible(device):
    stage = checkout_at(device)
    receipt = read(stage / 'receipt.json')
    if not (receipt and (stage / 'worktree').is_dir()):
        return None
    size = receipt.get('size_bytes', receipt.get('fetched_bytes'))
    return dict(receipt, size_bytes=size, prepared_bytes=max(0, (size or 0) - receipt.get('fetched_bytes', 0)))


def remove(device=None, *, session=None):
    import frostline_svc as services

    root = source_root()
    if not root.is_dir():
        return
    with lock():
        stages = [checkout_at(device)] if device else list(root.glob('[0-9a-f]' * 20))
        for stage in stages:
            receipt = read(stage / 'receipt.json')
            if session is not None and (not receipt or receipt.get('session') != session):
                continue
            if not receipt and not stage.exists():
                continue
            for name in services.names():
                job = services.current(name)
                if job and job.get('state') not in services.TERMINAL:
                    cwd = Path(job.get('cwd') or '/')
                    if stage / 'worktree' in (cwd, *cwd.parents):
                        services.stop(name, 'dev-source-ended')
            shutil.rmtree(stage)


def reap_after_session(client, device, session):
    prefix = [sys.executable, '-B', client]
    if device != 'default':
        prefix += ['--device', device]
    while True:
        call = subprocess.run(prefix + ['status', '--json'], capture_output=True, timeout=20,
                              env=dict(os.environ, FROSTLINE_DEV_KEEPER='1'))
        try:
            status = json.loads(call.stdout.splitlines()[-1])
        except (IndexError, ValueError):
            time.sleep(5)
            continue
        if status.get('state') in ('ended', 'failed') or status.get('session') and status['session'] != session:
            remove(device, session=session)
            return
        if status.get('error') == 'no-session':
            remove(device, session=session)
            return
        time.sleep(10)


def project_text(path):
    """the project file's text, refused above MAX_PROJECT_FILE (with --repo the file comes from the fetched commit)"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as e:
        raise SourceError('could not read the project file') from e
    with os.fdopen(fd, 'rb') as stream:
        size = os.fstat(stream.fileno()).st_size
        if size > MAX_PROJECT_FILE:
            raise SourceError(f'the project file is {size} bytes, cap is {MAX_PROJECT_FILE} bytes',
                              size_bytes=size, cap_bytes=MAX_PROJECT_FILE)
        return stream.read(MAX_PROJECT_FILE + 1).decode('utf-8', 'replace')


def prepare_entries(settings_path):
    import yaml

    try:
        data = yaml.safe_load(project_text(settings_path))
    except (OSError, yaml.YAMLError) as e:
        raise SourceError('could not read the prepare plan') from e
    entries = (data or {}).get('prepare', []) if isinstance(data, dict) else []
    if not isinstance(entries, list) or len(entries) > 20:
        raise SourceError('prepare must be a list of at most 20 commands')
    for entry in entries:
        if (not isinstance(entry, dict) or not isinstance(entry.get('run'), list) or not entry['run']
                or any(not isinstance(arg, str) or not arg or '\0' in arg for arg in entry['run'])):
            raise SourceError('each prepare entry needs run as an argv list')
        for key in ('inputs', 'outputs'):
            values = entry.get(key, [])
            if not isinstance(values, list) or any(not isinstance(p, str) or not p or
                                                   Path(p).is_absolute() or '..' in Path(p).parts for p in values):
                raise SourceError(f'prepare {key} must be a list of paths or globs inside the project')
    return entries


def digest_paths(root, patterns):
    digest, count, size = hashlib.sha256(), 0, 0
    for pattern in patterns:
        paths = sorted(root.glob(pattern))
        if not paths:
            return None
        for path in paths:
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                return None
            files = sorted(path.rglob('*')) if path.is_dir() else [path]
            for file in files:
                if file.is_symlink() or not file.resolve().is_relative_to(root):
                    return None
                if not file.is_file():
                    continue
                count += 1
                size += file.stat().st_size
                if count > MAX_FILES or size > MAX_HASH_BYTES:
                    return None
                digest.update(os.fsencode(file.relative_to(root)) + b'\0')
                with file.open('rb') as stream:
                    digest.update(hashlib.file_digest(stream, 'sha256').digest())
    return digest.hexdigest()


def preparation(root, entry, prior, previous):
    argv = entry['run']
    exe = shutil.which(argv[0]) if '/' not in argv[0] else (root / argv[0]).resolve()
    if not exe or not Path(exe).is_file():
        raise SourceError(f'prepare executable is unavailable: {argv[0]}')
    with Path(exe).open('rb') as stream:
        tool = hashlib.file_digest(stream, 'sha256').hexdigest()
    signature = digest_paths(root, entry.get('inputs', [])) if entry.get('inputs') else None
    current = digest_paths(root, entry.get('outputs', [])) if entry.get('outputs') else None
    key = hashlib.sha256(json.dumps([argv, tool, signature, prior]).encode()).hexdigest() if signature else None
    return key, current, bool(key and current and previous == {'key': key, 'outputs': current})


if __name__ == '__main__' and len(sys.argv) == 5 and sys.argv[1] == '_reap':
    reap_after_session(*sys.argv[2:])
