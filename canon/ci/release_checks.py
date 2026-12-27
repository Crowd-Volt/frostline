"""release_checks.py: the checks a release must pass. Two tools share them: release_cut.py, on the box before it uploads a
draft, and release_publish.py, in the release-sign workflow before it signs and publishes that draft (canon/ci/RELEASE.md).

Nothing here signs or publishes. Every function refuses (raises Refused) on anything it cannot prove, and every tool it
runs gets an environment built from an allowlist (child_env), never the caller's."""
import ast
import hashlib
import io
import json
import lzma
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import unicodedata
import zlib
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REPO_ID = 1501292216   # the public repository's numeric id (gh api repos/OWNER/NAME --jq .id): a rename or a lookalike is refused
MAIN_REF = 'refs/release-cut/main'   # this tool's own ref, fetched fresh: a local branch or remote-tracking ref is never read
RELEASE_KEY = HERE / 'release-key.pub'
RELEASE_KEY_REL = 'canon/ci/release-key.pub'
SUMS = 'SHA256SUMS'
SIGNATURE = 'SHA256SUMS.sig'
RECEIPT = 'PROOF-RECEIPT.json'
NOTES_NAME = 'RELEASE-NOTES.md'   # the name under which the private list lets the notes name this repository; NOTES.md is not it
UNSUMMED = (SUMS, SIGNATURE, RECEIPT)   # the release files SHA256SUMS cannot list: itself, its signature, the receipt of it
GIT = '/usr/bin/git'
GH = '/usr/bin/gh'
OPENSSL = '/usr/bin/openssl'
PYTHON = '/usr/bin/python3'
NUMBER = r'(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}'   # X.Y.Z in ASCII digits, no leading zero
TAG_RE = re.compile('v(%s)' % NUMBER)
NAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')
DIGEST_RE = re.compile(r'[0-9a-f]{64}')
COMMIT_RE = re.compile(r'[0-9a-f]{40}')
KIT_NUMBER_RE = re.compile(NUMBER)
# the names a release's files carry: `canon` and the kit's number, never the tag's version. The installer reads its number
# out of its own name, and an installed Frostline refuses a lower one (RELEASE.md, "Two numbers")
RELEASED_RE = re.compile(r'(?:frostline-kit-|install-)canon(\d+(?:\.\d+)+)\.(?:tar|tar\.zst|sh)')   # a published release's
SOURCE_RE = re.compile(r'frostline-darling-source-[0-9a-f]{12}\.tar\.xz')
SOURCE_FOLDERS = ('darling', 'darling-compiled')   # pack_source.py: the tree with the patches, and the trees the binaries were compiled from
INSTALLER = 'canon/stack/kit/install.sh'
CANVASKIT_PINS, CANVASKIT = 'canon/stack/kit/fetch_canvaskit.py', ('canvaskit.js', 'canvaskit.wasm')
# the sample archive is one folder: the app, whose four files are pinned (it is built on a Mac), and three files of the commit
SAMPLE_PINS, SAMPLE_DIR = 'canon/ci/examples/sample-app.sha256', 'canon/ci/examples/sample'
SAMPLE_FOLDER, SAMPLE_FILES = 'frostline-sample-paritylab', ('README.md', 'check.ts', 'parity.yaml')
# the files that say which release a kit is: its mark inside the content digest and the three pin files
IDENTITY = ('stack/KIT-RELEASE.json', 'stack/KIT-VERSION.json', 'stack/KIT-FILES.json', 'stack/core.json')
# the core's inputs a kit records by sha256 (core_public.py PINS), read again from the commit being released
INPUT_PINS = ('canon/darling/base.json', 'runtime/arm-bootstrap/inputs.lock.json')
SERIES_PATHS = ('canon/darling/series', 'canon/darling/superseded.json', 'canon/stack/core.json')
RUN_S = 1800.0   # the longest a tool may run: the gate reads a kit for minutes. release_publish.py sets less once it signs
LATE_S, LATE_STEP_S = 60.0, 3.0   # how long, and how often, GitHub is asked again for what it was just told
GH_NOT_FOUND = 'gh: Not Found (HTTP 404)'   # gh's whole stderr for an explicit 404, and the only answer that means "absent"
# the files the kit's content digest leaves out (make_kit412.py writes them after it, kit_variant.py PIN_FILES)
PIN_FILES = ('stack/KIT-FILES.json', 'stack/core.json', 'stack/KIT-VERSION.json', 'KIT-MANIFEST.sha256')
# --go and the release-sign workflow refuse while this names what is missing. Unlocking is a reviewed change to this line.
LOCKED: str | None = None
# a release tool never starts with these set: each one changes which code, trust anchors or account a tool uses
FORBIDDEN_ENV = re.compile(r'LD_.*|PYTHON.*|SSL_.*|OPENSSL_.*|GH_CONFIG_DIR|GH_ENTERPRISE_TOKEN|GH_HOST|GH_REPO|'
                           r'REQUESTS_CA_BUNDLE|CURL_CA_BUNDLE|XDG_CONFIG_HOME')


class Refused(Exception):
    pass


def child_env() -> dict:
    """the whole environment every tool runs with: an allowlist, nothing inherited but HOME, LANG and GH_TOKEN. git reads no
    system or user config (a url.insteadOf there would point a fetch elsewhere), runs no fsmonitor and no hook."""
    env = {'PATH': '/usr/bin:/bin', 'HOME': os.environ.get('HOME') or '/nonexistent', 'LANG': os.environ.get('LANG') or 'C.UTF-8',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_TERMINAL_PROMPT': '0',
           'GIT_CONFIG_COUNT': '2', 'GIT_CONFIG_KEY_0': 'core.fsmonitor', 'GIT_CONFIG_VALUE_0': 'false',
           'GIT_CONFIG_KEY_1': 'core.hooksPath', 'GIT_CONFIG_VALUE_1': os.devnull}
    if os.environ.get('GH_TOKEN'):
        env['GH_TOKEN'] = os.environ['GH_TOKEN']
    return env


def forbidden_env() -> None:
    bad = sorted(k for k in os.environ if FORBIDDEN_ENV.fullmatch(k))
    if bad:
        raise Refused('the environment sets %s: unset them (canon/ci/RELEASE.md, who runs the tool)' % ', '.join(bad))


def run(*cmd: str, check: bool = False, data: bytes | None = None) -> subprocess.CompletedProcess:
    if not os.path.isabs(cmd[0]):
        raise Refused('%s is not an absolute path: nothing here is looked up on PATH' % cmd[0])
    return subprocess.run(list(cmd), input=data, capture_output=True, timeout=RUN_S, check=check, env=child_env())


def tools(*paths: str) -> None:
    for tool in paths:
        if not (os.path.isfile(tool) and os.access(tool, os.X_OK)):
            raise Refused('%s is missing or not executable' % tool)


def err(p: subprocess.CompletedProcess) -> str:
    return p.stderr.decode(errors='replace').strip()


def open_regular(path: Path) -> int:
    """a file descriptor of PATH, a regular file: no link is followed and a FIFO cannot block the open"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise Refused('%s cannot be read as a file (%s)' % (path, e.strerror)) from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Refused('%s is not a regular file' % path)
    return fd


def read_regular(path: Path) -> bytes:
    with os.fdopen(open_regular(path), 'rb') as f:
        return f.read()


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with os.fdopen(open_regular(path), 'rb') as f:
        for b in iter(lambda: f.read(1 << 22), b''):
            h.update(b)
    return h.hexdigest()


def release_of(tag: str) -> str:
    m = TAG_RE.fullmatch(tag)
    if not m:
        raise Refused('not a release tag: %s (vX.Y.Z)' % tag)
    return m[1]


def kit_order(kit: str) -> tuple[int, ...]:
    """a kit number as the installer orders it (`sort -V` of plain dotted numbers)"""
    return tuple(int(part) for part in kit.split('.'))


def newest_kit(repo: str) -> dict[str, str]:
    """{release, kit_sha256}: the highest kit number among REPO's published releases, read from the names of their kits and
    installers, and the sha256 GitHub has of that kit. Drafts do not count: this release is one while it is checked. The 100
    newest releases are enough, because each must carry a higher number than the one before. An answer without any kit number
    refuses: 'no release yet' cannot be told from a bad read."""
    p = run(GH, 'api', 'repos/%s/releases?per_page=100' % repo)
    if p.returncode:
        raise Refused('gh cannot list the releases of %s: %s' % (repo, err(p)[-200:]))
    try:
        found = {asset['name']: asset.get('digest') for release in json.loads(p.stdout) if release['draft'] is False
                 for asset in release['assets'] if RELEASED_RE.fullmatch(asset['name'])}
    except (ValueError, KeyError, TypeError):
        raise Refused('gh gave no list of releases for %s' % repo) from None
    if not found:
        raise Refused('no published release of %s names a kit number: the new one cannot be compared' % repo)
    newest = max((RELEASED_RE.fullmatch(name)[1] for name in found), key=kit_order)
    digest = str(found.get('frostline-kit-canon%s.tar' % newest) or '').removeprefix('sha256:')
    if not KIT_NUMBER_RE.fullmatch(newest) or not DIGEST_RE.fullmatch(digest):
        raise Refused('the newest release of %s, kit %s, names no sha256 of its kit: the new one cannot be compared' % (repo, newest))
    return {'release': newest, 'kit_sha256': digest}


def next_kits(kit: str) -> tuple[str, str, str]:
    """the only numbers that may follow KIT: one part up by one, and the parts after it 0"""
    a, b, c = kit_order(kit)
    return '%d.%d.%d' % (a, b, c + 1), '%d.%d.0' % (a, b + 1), '%d.0.0' % (a + 1)


def kit_number(commit: str, newest: str) -> str:
    """the kit number COMMIT claims (canon/darling/series-at.json `release`), refused unless it is a next one after NEWEST, the
    newest released one. An installed Frostline takes a lower number for an older release and refuses to update to it, and a
    slip upwards (45.38.49) could never be taken back: everybody who installs it is ahead of every later release."""
    kit = series_at(commit).get('release')
    if not isinstance(kit, str) or not KIT_NUMBER_RE.fullmatch(kit):
        raise Refused('series-at.json at %s claims no kit number X.Y.Z: %r' % (commit[:12], kit))
    if kit not in next_kits(newest):
        raise Refused('the kit number %s does not follow %s, the newest released one: it can only be %s, %s or %s '
                      '(canon/ci/RELEASE.md, "Two numbers")' % (kit, newest, *next_kits(newest)))
    return kit


def pinned_repo(repo: str) -> None:
    """REPO is the repository REPO_ID names, not a fork, and public"""
    if not re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9._-]+', repo):
        raise Refused('--repo is OWNER/NAME: %r' % repo)
    p = run(GH, 'api', 'repos/%s' % repo)
    if p.returncode:
        raise Refused('gh cannot read %s: %s' % (repo, err(p)[-200:]))
    try:
        info = json.loads(p.stdout)
    except ValueError:
        raise Refused('gh answered no JSON for %s' % repo) from None
    if info.get('id') != REPO_ID or info.get('fork') is not False or info.get('visibility') != 'public':
        raise Refused('%s is not the pinned public repository (id %s, fork %s, visibility %s)'
                      % (repo, info.get('id'), info.get('fork'), info.get('visibility')))


def on_main(repo: str, commit: str) -> None:
    """COMMIT is on REPO's main as a fresh fetch has it, main has its workflow files, and this checkout's release-key.pub is main's"""
    if not COMMIT_RE.fullmatch(commit):
        raise Refused('give the full commit id: %s' % commit)
    if run(GIT, '-C', str(ROOT), 'fetch', '-q', '--no-tags', 'https://github.com/%s.git' % repo, '+refs/heads/main:' + MAIN_REF).returncode:
        raise Refused('could not fetch main from %s' % repo)
    if run(GIT, '-C', str(ROOT), 'merge-base', '--is-ancestor', commit, MAIN_REF).returncode:
        raise Refused('%s is not on %s main' % (commit[:12], repo))
    p = run(GIT, '-C', str(ROOT), 'diff', '--name-only', commit, MAIN_REF, '--', '.github/workflows')
    if p.returncode or p.stdout.strip():
        raise Refused("main has other workflow files than %s (%s). GitHub lets no workflow make a tag at such a commit: cut the release "
                      "from a commit with main's files, or put them back on main" % (
                          commit[:12], ', '.join(p.stdout.decode().split()) or 'git could not compare them'))
    blob = run(GIT, '-C', str(ROOT), 'show', '%s:%s' % (MAIN_REF, RELEASE_KEY_REL))
    if blob.returncode or blob.stdout != RELEASE_KEY.read_bytes():
        raise Refused('%s is not the one main has' % RELEASE_KEY_REL)


def tag_ref_free(repo: str, tag: str) -> None:
    """free only on GitHub's explicit Not Found; any other answer refuses"""
    p = run(GH, 'api', 'repos/%s/git/ref/tags/%s' % (repo, tag))
    if not p.returncode:
        raise Refused('the tag %s exists on %s' % (tag, repo))
    if err(p) != GH_NOT_FOUND:
        raise Refused('could not tell whether the tag %s exists on %s: %s' % (tag, repo, err(p)[-200:]))


def no_release(repo: str, tag: str) -> None:
    p = run(GH, 'release', 'view', tag, '-R', repo, '--json', 'tagName')
    if not p.returncode:
        raise Refused('a release %s exists on %s' % (tag, repo))
    if err(p) != 'release not found':
        raise Refused('could not tell whether a release %s exists on %s: %s' % (tag, repo, err(p)[-200:]))


def stage(assets: Path, into: Path, allow: tuple = ()) -> Path:
    """ASSETS's regular files copied once into INTO, a fresh 0700 folder: every later step reads the copy. A signature is
    refused (only the release-sign workflow signs), and so is a name in UNSUMMED but SHA256SUMS unless ALLOW names it."""
    if stat.S_IMODE(os.stat(into).st_mode) != 0o700:
        raise Refused('the staging folder %s is not 0700' % into)
    out = into / 'assets'
    out.mkdir(mode=0o700)
    for entry in sorted(os.listdir(assets)):
        if not NAME_RE.fullmatch(entry):
            raise Refused('%s holds %r, not a release asset name' % (assets, entry))
        if entry in UNSUMMED and entry != SUMS and entry not in allow:
            raise Refused('%s holds %s: it is never an input here' % (assets, entry))
        with os.fdopen(open_regular(assets / entry), 'rb') as src, open(out / entry, 'xb') as dst:
            shutil.copyfileobj(src, dst, 1 << 22)
    return out


def read_sums(assets: Path) -> tuple[dict[str, str], bytes]:
    """({name: sha256} SHA256SUMS lists, the SHA256SUMS bytes those rows were parsed from), refused unless it lists exactly the
    folder's files (but those in UNSUMMED) and each digest is the file's"""
    if not (assets / SUMS).is_file():
        raise Refused('%s has no SHA256SUMS' % assets)
    sums = read_regular(assets / SUMS)
    rows: dict[str, str] = {}
    try:
        text = sums.decode('ascii')
    except UnicodeDecodeError:
        raise Refused('SHA256SUMS is not ASCII') from None
    for line in text.splitlines():
        m = re.fullmatch(r'([0-9a-f]{64})  (\S+)', line)
        if not m or not NAME_RE.fullmatch(m[2]) or m[2] in rows or m[2] in UNSUMMED:
            raise Refused('SHA256SUMS has a line that is not `SHA256  NAME` once per file: %r' % line[:120])
        rows[m[2]] = m[1]
    present = {p.name for p in assets.iterdir()} - set(UNSUMMED)
    if present != set(rows):
        raise Refused('SHA256SUMS and the folder differ: not listed %s, missing %s'
                      % (sorted(present - set(rows)) or '-', sorted(set(rows) - present) or '-'))
    wrong = sorted(name for name, digest in rows.items() if sha256(assets / name) != digest)
    if wrong:
        raise Refused('these files are not the bytes SHA256SUMS lists: %s' % ', '.join(wrong))
    return rows, sums


def expected_sums(sums: bytes, expect: str | None) -> None:
    if expect is not None and hashlib.sha256(sums).hexdigest() != expect:
        raise Refused('SHA256SUMS is %s, not --expect-sums %s' % (hashlib.sha256(sums).hexdigest()[:16], expect[:16]))


def load(name: str, path: Path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def the_files(rows: dict[str, str], number: str) -> tuple[str, str, str, str]:
    """the names of (kit, installer, sample, source archive) of a release of kit NUMBER, refused unless SHA256SUMS lists exactly
    these four and the two CanvasKit files: the signature covers every file it lists, so there is none that nobody checks"""
    kit, installer = 'frostline-kit-canon%s.tar' % number, 'install-canon%s.sh' % number   # the installer reads its number from its name
    sample = 'frostline-sample-paritylab-canon%s.tar.gz' % number
    sources = sorted(n for n in rows if SOURCE_RE.fullmatch(n))
    want = {kit, installer, sample, *CANVASKIT}
    missing, other = sorted(want - set(rows)), sorted(set(rows) - want - set(sources))
    if missing or other or len(sources) != 1:
        raise Refused('a release of kit %s ships %s and one frostline-darling-source-COMMIT.tar.xz, and nothing else (missing: %s; '
                      'not one of them: %s; source archives: %d)' % (number, ', '.join(sorted(want)), ', '.join(missing) or '-',
                                                                     ', '.join(other) or '-', len(sources)))
    return kit, installer, sample, sources[0]


def installer_refusal(assets: Path, rows: dict[str, str], installer: str, kit: str, commit: str) -> str | None:
    """why INSTALLER is not COMMIT's install.sh with KIT's name and sha256 filled in, byte for byte; None when it is. People run
    it with sudo."""
    pin_kit = load('release_pin_kit', ROOT / 'canon/stack/kit/pin_kit.py')
    try:
        want = pin_kit.pinned(commit_file(commit, INSTALLER).decode(), kit, rows[kit]).encode()
    except ValueError as e:
        return '%s of %s cannot be pinned: %s' % (INSTALLER, commit[:12], e)
    if read_regular(assets / installer) != want:
        return '%s is not %s of %s with the name and the sha256 of %s filled in (canon/stack/kit/pin_kit.py)' % (
            installer, INSTALLER, commit[:12], kit)
    return None


def canvaskit_refusal(rows: dict[str, str], commit: str) -> str | None:
    """why the CanvasKit files are not the ones COMMIT pins (FILES in fetch_canvaskit.py, read and never run); None when they are"""
    pins = None
    try:
        for node in ast.parse(commit_file(commit, CANVASKIT_PINS)).body:
            if isinstance(node, ast.Assign) and [getattr(t, 'id', None) for t in node.targets] == ['FILES']:
                pins = ast.literal_eval(node.value)
    except (SyntaxError, ValueError):
        pins = None
    if not isinstance(pins, dict) or sorted(pins) != sorted(CANVASKIT):
        return '%s of %s pins no %s (FILES)' % (CANVASKIT_PINS, commit[:12], ' and '.join(CANVASKIT))
    wrong = sorted(n for n in CANVASKIT if rows[n] != pins[n])
    return '%s: not the build that %s of %s pins' % (', '.join(wrong), CANVASKIT_PINS, commit[:12]) if wrong else None


def sample_refusal(archive: Path, commit: str) -> str | None:
    """why ARCHIVE is not the sample app of COMMIT; None when it is: one folder with exactly the app's files, as SAMPLE_PINS has
    them, and SAMPLE_FILES as the commit has them. The app is built on a Mac, so its pins are all that ties it to the commit."""
    want = {}
    for line in commit_file(commit, SAMPLE_PINS).decode().splitlines():
        if line and not line.startswith('#'):
            digest, _, rel = line.partition('  ')
            want[rel] = digest
    want.update({n: hashlib.sha256(commit_file(commit, '%s/%s' % (SAMPLE_DIR, n))).hexdigest() for n in SAMPLE_FILES})
    got: dict[str, str] = {}
    try:
        with tarfile.open(archive, 'r:gz') as t:
            for m in t:
                rel = m.name.removeprefix(SAMPLE_FOLDER + '/')
                if m.isdir() and (m.name == SAMPLE_FOLDER or rel != m.name and any(w.startswith(rel + '/') for w in want)):
                    continue
                if not m.isreg() or rel == m.name or rel not in want or rel in got or m.mode & ~0o755:
                    return '%s holds %r, which is no part of the sample app (or twice there, or not a plain file)' % (archive.name, m.name[:120])
                member = t.extractfile(m)
                got[rel] = hashlib.file_digest(member, 'sha256').hexdigest() if member else ''
    except (tarfile.TarError, OSError, EOFError, zlib.error) as e:
        return '%s cannot be read (%s)' % (archive.name, e)
    wrong = sorted(rel for rel in want if got.get(rel) != want[rel])
    return '%s is not the sample app of %s (%s and %s): %s differ' % (archive.name, commit[:12], SAMPLE_PINS, SAMPLE_DIR,
                                                                     ', '.join(wrong)) if wrong else None


def member_name(name: str) -> str:
    """the path a kit member names under the kit's root, refused unless it is `./` + a plain relative path: no `..`, no
    empty or `.` part, nothing but NFC"""
    if name in ('.', './'):
        return ''
    if not name.startswith('./'):
        raise Refused('the kit member %r is not under ./' % name[:120])
    rel = name[2:].rstrip('/')
    if (not rel or posixpath.normpath(rel) != rel or rel.startswith('/') or '..' in rel.split('/')
            or unicodedata.normalize('NFC', rel) != rel or '\\' in rel or '\0' in rel):
        raise Refused('the kit member %r is not a plain path under ./' % name[:120])
    return rel


def unpack_kit(kit: Path, into: Path) -> Path:
    """KIT unpacked once into INTO (which must not exist), after every member is checked: each a regular file, a directory, or
    a hard link to a regular file listed before it; one member per path, also after normalising; nothing outside ./. Every
    read of the kit's contents afterwards is from INTO, the tree tar would leave on disk."""
    seen: dict[str, str] = {}
    with tarfile.open(kit, 'r:') as t:
        members = t.getmembers()
        for m in members:
            rel = member_name(m.name)
            if m.mode & ~0o755:
                raise Refused('the kit member %s has the mode %o: nothing in a kit is setuid, or writable for others' % (rel, m.mode))
            key = rel.casefold()
            if key in seen:
                raise Refused('the kit lists %r twice (as %r and %r)' % (rel, seen[key], m.name))
            if m.isreg():
                kind = 'file'
            elif m.isdir():
                kind = 'dir'
            elif m.islnk():
                target = member_name(m.linkname if m.linkname.startswith('./') else './' + m.linkname)
                if seen.get(target.casefold()) != 'file:' + target:
                    raise Refused('the kit member %s is a hard link to %r, not to a file listed before it' % (rel, m.linkname[:120]))
                kind = 'file'
            else:
                raise Refused('the kit member %s is a %s: a kit holds files, directories and hard links only'
                              % (rel, 'symbolic link' if m.issym() else 'device or FIFO' if (m.ischr() or m.isblk() or m.isfifo())
                                 else 'special member'))
            seen[key] = '%s:%s' % (kind, rel)
        into.mkdir(mode=0o700)
        t.extractall(into, members=members, filter='data')
    return into


def kit_json(tree: Path, rel: str) -> dict:
    path = tree / rel
    if not path.is_file() or path.is_symlink():
        raise Refused('the kit has no %s' % rel)
    try:
        data = json.loads(read_regular(path))
    except ValueError:
        raise Refused('the kit has a %s that is not JSON' % rel) from None
    if not isinstance(data, dict):
        raise Refused('the kit has a %s that is not an object' % rel)
    return data


def kit_content(tree: Path) -> str:
    """the kit's content digest, recomputed from the unpacked TREE the way make_kit412.py seals it, refused unless
    KIT-FILES.json lists exactly these files with these digests and it, core.json and KIT-VERSION.json all carry it"""
    files = {}
    for p in sorted(tree.rglob('*')):
        rel = p.relative_to(tree).as_posix()
        if p.is_file() and not p.is_symlink() and rel not in PIN_FILES:
            files[rel] = sha256(p)
    content = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    listed = kit_json(tree, 'stack/KIT-FILES.json')
    if listed.get('files') != files:
        names = set(listed.get('files') or {}) ^ set(files)
        changed = sorted(n for n in set(files) & set(listed.get('files') or {}) if files[n] != listed['files'][n])
        raise Refused('the kit is not what KIT-FILES.json lists (differ: %s)' % ', '.join(sorted(names | set(changed))[:5]))
    core = kit_json(tree, 'stack/core.json').get('kit')
    version = kit_json(tree, 'stack/KIT-VERSION.json')
    claimed = (listed.get('content_sha256'), (core or {}).get('recipe_content_sha256') if isinstance(core, dict) else None,
               version.get('content_sha256'))
    if claimed != (content, content, content):
        raise Refused('the kit content is %s, but it claims %s' % (content[:12], ', '.join(str(c)[:12] for c in claimed)))
    return content


def kit_claim(tree: Path) -> tuple[dict, dict]:
    """(stack/core.json darling_tree, stack/KIT-RELEASE.json) of the unpacked kit"""
    darling = kit_json(tree, 'stack/core.json').get('darling_tree')
    return (darling if isinstance(darling, dict) else {}), kit_json(tree, 'stack/KIT-RELEASE.json')


def identity_refusal(tree: Path, number: str) -> str | None:
    """why the unpacked kit TREE does not say everywhere that it is the release canonNUMBER; None when it does. Every IDENTITY
    file must make the same claim, and none may carry a not_a_release mark. (That KIT-RELEASE.json is the file the seal
    listed is kit_content's to check.)"""
    got = {rel: kit_json(tree, rel) for rel in IDENTITY}
    for rel, record in got.items():
        if 'not_a_release' in record:
            return 'the kit is not a release kit (%s: %s)' % (rel, str(record['not_a_release'])[:120])
    wrong = ['%s %s' % (rel, json.dumps(record.get('release'))) for rel, record in got.items()
             if record.get('release') != 'canon' + number]
    if wrong:
        return 'the kit does not claim canon%s in every identity file (%s)' % (number, ', '.join(wrong))
    darling = got['stack/core.json'].get('darling_tree')
    if not isinstance(darling, dict) or 'not_a_release' in darling or darling.get('release') != number:
        return "the kit's core makes no release claim of %s (stack/core.json darling_tree)" % number
    return None


def commit_file(commit: str, rel: str) -> bytes:
    p = run(GIT, '-C', str(ROOT), 'show', '%s:%s' % (commit, rel))
    if p.returncode:
        raise Refused('%s has no %s' % (commit[:12], rel))
    return p.stdout


def files_refusal(tree: Path, commit: str) -> str | None:
    """why the unpacked kit TREE holds a file that comes neither from COMMIT nor from one of the few places release_kit_files.py
    names; None when it holds none. People run the kit's own install/install.sh with sudo (`frostline update`)."""
    p = run(GIT, '-C', str(ROOT), 'ls-tree', '-r', '-z', commit)
    if p.returncode:
        raise Refused('the files of %s cannot be listed: %s' % (commit[:12], err(p)[-200:]))
    origins = load('release_kit_files', HERE / 'release_kit_files.py')
    return origins.refusal(tree, commit, origins.listed(p.stdout), lambda rel: commit_file(commit, rel))


def series_digest(commit: str, work: Path) -> dict:
    """{order, files}: COMMIT's core patches as a seal names them (seal.py tree_series_digest): the order they are applied in and
    the sha256 of each, read from the commit and not from any record"""
    p = run(GIT, '-C', str(ROOT), 'archive', '--format=tar', commit, *SERIES_PATHS)
    if p.returncode:
        raise Refused('the core patches of %s cannot be read: %s' % (commit[:12], err(p)[-200:]))
    at = work / 'series-at-commit'
    at.mkdir(mode=0o700)
    with tarfile.open(fileobj=io.BytesIO(p.stdout)) as t:
        t.extractall(at, filter='data')
    cp = load('release_core_public', ROOT / 'canon/darling/core_public.py')
    try:
        seed, added = cp.series_order(at / 'canon/stack/core.json', at / 'canon/darling/series',
                                      cp.superseded_of(at / 'canon/darling/superseded.json'))
    except (OSError, ValueError, KeyError, cp.Refused) as e:
        raise Refused('the core patches of %s cannot be read: %s' % (commit[:12], e)) from None
    out = {'order': [f.name for f in seed + added], 'files': {f.name: sha256(f) for f in seed + added}}
    shutil.rmtree(at)
    return out


def core_refusal(tree: Path, commit: str, work: Path) -> str | None:
    """why the kit's core was not built from COMMIT's inputs, as far as its own records say: the core's patches
    (stack/core.json darling_tree.series_digest) and the pinned inputs it recorded (core/core.template.json darling_tree
    input_pins) must be the commit's files. None when they are."""
    sealed = (kit_json(tree, 'stack/core.json').get('darling_tree') or {}).get('series_digest')
    if sealed != series_digest(commit, work):
        return 'the kit was sealed from other core patches than %s has (stack/core.json series_digest)' % commit[:12]
    pins = (kit_json(tree, 'core/core.template.json').get('darling_tree') or {}).get('input_pins')
    want = {rel: hashlib.sha256(commit_file(commit, rel)).hexdigest() for rel in INPUT_PINS}
    if pins != want:
        return "the kit's core was built from other pinned inputs than %s has (core.template.json input_pins, %s)" % (
            commit[:12], ' and '.join(INPUT_PINS))
    return None


def core_check_refusal(tree: Path, number: str, last: dict[str, str]) -> str | None:
    """why the kit's core check (canon/darling/core_check.py: the core built twice, and compared with the last release's) does
    not speak for this kit; None when it does. It must have passed, for kit NUMBER, on the very binaries the kit holds and the
    patches it was sealed with, and against LAST, the newest published release. The report is the build machine's word: what
    is proven here is that it is about these files."""
    sealed = kit_json(tree, 'stack/core.json').get('darling_tree') or {}
    report = sealed.get('core_check')
    if not isinstance(report, dict):
        return 'the kit carries no core check (canon/darling/core_check.py --out, before the seal)'
    if report.get('passed') is not True or report.get('release') != number:
        return "the kit's core check did not pass for %s (passed %s, release %s)" % (
            number, json.dumps(report.get('passed')), json.dumps(report.get('release')))
    held = {p.name: sha256(p) for p in sorted((tree / 'core/artifacts').iterdir())}
    checked = report.get('artifacts')
    if checked != held:
        checked = checked if isinstance(checked, dict) else {}
        return "the kit's core check was run on other binaries than the kit holds (%s)" % ', '.join(
            sorted(n for n in held.keys() | checked.keys() if held.get(n) != checked.get(n)))
    digest = json.dumps(sealed.get('series_digest'), sort_keys=True, separators=(',', ':'))
    if report.get('series_digest_sha256') != hashlib.sha256(digest.encode()).hexdigest():
        return "the kit's core check was run on other core patches than the kit was sealed with"
    before = report.get('last') if isinstance(report.get('last'), dict) else {}
    if {k: before.get(k) for k in last} != last:
        return "the kit's core was compared with %s (%s), not with %s (%s), the newest published release" % (
            before.get('release'), str(before.get('kit_sha256'))[:12], last['release'], last['kit_sha256'][:12])
    return None


def route_refusal(tree: Path) -> str | None:
    """why the kit cannot set up a new machine by itself; None when it can. The kit builder makes an import-only kit, without a
    word, when its inputs name no `download` folder: whoever installs that one has to bring Apple's runtime. Such a kit also
    carries no manifest of Apple's files, and source_refusal below would find no hash of them anywhere."""
    lacks = [d for d in ('layouts', 'manifests') if not any((tree / 'stack/setup' / d).glob('*.xz'))]
    if lacks or (tree / 'derive/TOKENS.json').exists():
        return ('the kit cannot download the iOS runtime (%s): name the `download` folder in the build\'s inputs (canon/ci/RELEASE.md)'
                % ('no stack/setup/%s' % ', '.join(lacks) if lacks else 'derive/TOKENS.json marks an import-only kit'))
    return None


def source_held(archive: Path) -> tuple[dict, dict[str, str], set[str]]:
    """what a source ARCHIVE holds: (its SOURCE.json, {patch: sha256} of build/series, the SOURCE_FOLDERS with a file that is not
    empty). A name that is there twice raises ValueError."""
    source, patches, folders, seen = {}, {}, set(), set()
    with tarfile.open(archive, 'r:xz') as t:
        for m in t:
            rel = m.name.removeprefix('./')
            if rel in seen:
                raise ValueError('%r is there twice' % rel[:120])
            seen.add(rel)
            member = t.extractfile(m) if m.isreg() else None
            if member is None:
                continue
            if rel == 'SOURCE.json':
                source = json.loads(member.read())
            elif rel.startswith('build/series/'):
                patches[rel.removeprefix('build/series/')] = hashlib.file_digest(member, 'sha256').hexdigest()
            elif m.size and rel.partition('/')[0] in SOURCE_FOLDERS:
                folders.add(rel.partition('/')[0])
    return source, patches, folders


def source_refusal(tree: Path, assets: Path, rows: dict[str, str], name: str) -> str | None:
    """why NAME, the release's source archive, is not the source of the kit's Darling binaries; None when it is, as far as files
    can show it. The kit names one archive (stack/SOURCE-OFFER.json: tarball, sha256, bytes), and it must be this one. It
    names the core's own commit, holds each of the core's patches byte for byte, and source in both SOURCE_FOLDERS. And it
    may hold only the hashes of Apple files that the kit's own core binaries hold, counted with the runtime manifests the
    kit carries (kit_variant.check_source)."""
    offer = kit_json(tree, 'stack/SOURCE-OFFER.json')
    if offer.get('tarball') != name:
        return 'the release ships the source archive %s, the kit names %r (canon/darling/pack_source.py)' % (name, offer.get('tarball'))
    if (rows[name], (assets / name).stat().st_size) != (offer.get('sha256'), offer.get('bytes')):
        return '%s is not the archive the kit names (sha256 %s, %s bytes)' % (name, str(offer.get('sha256'))[:12], offer.get('bytes'))
    try:
        source, patches, folders = source_held(assets / name)
        held = (source['darling_commit'], source['series_order'])
    except (OSError, EOFError, ValueError, KeyError, TypeError, tarfile.TarError, lzma.LZMAError) as e:
        return '%s cannot be read as a source archive, or has no SOURCE.json that names its source (%s: %s)' % (name, type(e).__name__, e)
    digest = kit_json(tree, 'stack/core.json')['darling_tree']['series_digest']
    head = (kit_json(tree, 'core/core.template.json').get('darling_tree') or {}).get('head')
    if held != (head, digest['order']) or offer.get('darling_head') != head:
        return "%s is the source of another core than the kit's (its commit %s, the kit's %s, or another patch order)" % (
            name, str(held[0])[:12], str(head)[:12])
    wrong = sorted(n for n, want in digest['files'].items() if patches.get(n) != want)
    if wrong:
        return "%s does not hold the core's patches in build/series (%d missing or different: %s)" % (name, len(wrong), ', '.join(wrong[:3]))
    if folders != set(SOURCE_FOLDERS):
        return '%s holds no source in %s/' % (name, '/ and '.join(sorted(set(SOURCE_FOLDERS) - folders)))
    kv = load('release_kit_variant', ROOT / 'canon/stack/kit/kit_variant.py')
    manifests = sorted((tree / 'stack/setup/manifests').glob('*.manifest.jsonl.xz'))
    apple, pins = kv.AppleHashes(manifests), set()
    for binary in sorted((tree / 'core/artifacts').iterdir()):
        data = kv.unwrapped(read_regular(binary))
        pins |= apple.in_data(data) if data is not None else set()
    problems = kv.check_source(assets / name, manifests, pins)
    return 'the source archive %s: %s' % (name, '; '.join(problems[:10])) if problems else None


def claim_refusal(tree: dict, mark: dict, number: str, series_at: dict, commit: str) -> str | None:
    """why a kit whose stack/core.json darling_tree is TREE and stack/KIT-RELEASE.json is MARK may not be kit NUMBER, built from
    COMMIT, whose canon/darling/series-at.json is SERIES_AT; None when it may"""
    if tree.get('release_series') is not True:
        return 'the kit carries no release claim (darling_tree release_series true): it was not built from a release series'
    if tree.get('series_release') != number or series_at.get('release') != number:
        return 'the kit claims %s and series-at.json %s, not %s' % (tree.get('series_release'), series_at.get('release'), number)
    if not series_at.get('private_commit') or tree.get('series_private_commit') != series_at.get('private_commit'):
        return "the kit's claim is not the series-at.json of the commit being released"
    if tree.get('series_at') != commit:
        return "the kit's series is at %s, not %s (darling_tree series_at)" % (str(tree.get('series_at'))[:12], commit[:12])
    if mark.get('build_commit') != commit:
        return 'the kit was built from %s, not %s (KIT-RELEASE.json build_commit)' % (str(mark.get('build_commit'))[:12], commit[:12])
    if mark.get('build_tree_clean') is not True:
        return 'the kit does not record a clean tree build (KIT-RELEASE.json build_tree_clean): build it with build.sh --release'
    return None


def series_at(commit: str) -> dict:
    try:
        at = json.loads(commit_file(commit, 'canon/darling/series-at.json'))
    except ValueError:
        raise Refused('%s has a series-at.json that is not JSON' % commit[:12]) from None
    return at if isinstance(at, dict) else {}


def receipt_refusal(data: bytes, commit: str, sums_sha256: str) -> str | None:
    """why DATA (a PROOF-RECEIPT.json) is not a receipt of every check for the release of COMMIT whose SHA256SUMS has the digest
    SUMS_SHA256; None when it is. release_proof.py writes it, says what is in it, and holds the one rule for its rows
    (rows_refusal). It is the word of the people who ran the checks: nothing here runs them again."""
    proof = load('release_proof_rules', HERE / 'release_proof.py')
    try:
        r = json.loads(data)
    except ValueError:
        return 'the proof receipt is not JSON'
    if not isinstance(r, dict) or r.get('format') != proof.FORMAT:
        return 'the proof receipt is not %s' % proof.FORMAT
    if set(r) != set(proof.HOLDS) or r['about'] != proof.ABOUT:
        return 'the proof receipt does not hold exactly %s, or does not say who speaks in it (about)' % ', '.join(proof.HOLDS)
    if r.get('commit') != commit:
        return 'the proof receipt is for %s, not %s' % (str(r.get('commit'))[:12], commit[:12])
    if r.get('sums_sha256') != sums_sha256:
        return 'the proof receipt is for SHA256SUMS %s, not %s' % (str(r.get('sums_sha256'))[:16], sums_sha256[:16])
    try:
        datetime.strptime(str(r.get('time')), '%Y-%m-%dT%H:%M:%SZ')
    except ValueError:
        return 'the proof receipt has no time (YYYY-MM-DDTHH:MM:SSZ)'
    checks = r.get('checks')
    why = proof.rows_refusal(checks, sums_sha256)
    if why:
        return 'the proof receipt does not prove this release: %s' % why
    if r.get('result') != 'pass':
        return 'the proof receipt records a failure (result %s)' % r.get('result')
    return None


def check_assets(assets: Path, number: str, last: dict[str, str], commit: str, expect: str | None, work: Path,
                 receipt: bool) -> tuple[dict, bytes]:
    """every check of the staged ASSETS, as a release of kit NUMBER built from COMMIT, after LAST (newest_kit): SHA256SUMS against
    the folder and EXPECT, the closed list of files, the installer, CanvasKit and the sample against the commit, the kit's
    members and content digest, its release claim, where each of its files comes from, its core's inputs against the commit,
    its core check, the source archive it names, and (RECEIPT) the proof receipt. Returns (rows, the SHA256SUMS bytes)."""
    rows, sums = read_sums(assets)
    expected_sums(sums, expect)
    kit, installer, sample, source = the_files(rows, number)
    why = (installer_refusal(assets, rows, installer, kit, commit) or canvaskit_refusal(rows, commit)
           or sample_refusal(assets / sample, commit))
    if why:
        raise Refused(why)
    tree = unpack_kit(assets / kit, work / 'kit')
    kit_content(tree)
    darling, mark = kit_claim(tree)
    why = (identity_refusal(tree, number) or claim_refusal(darling, mark, number, series_at(commit), commit)
           or route_refusal(tree) or files_refusal(tree, commit) or core_refusal(tree, commit, work)
           or core_check_refusal(tree, number, last)
           or source_refusal(tree, assets, rows, source))
    if why:
        raise Refused(why)
    if receipt:
        if not (assets / RECEIPT).exists():
            raise Refused('there is no %s: write it with canon/ci/release_proof.py first (canon/ci/RELEASE.md)' % RECEIPT)
        why = receipt_refusal(read_regular(assets / RECEIPT), commit, hashlib.sha256(sums).hexdigest())
        if why:
            raise Refused(why)
    shutil.rmtree(tree)
    return rows, sums


def scrub(paths: list[Path], notes: bytes, title: str, words: Path, work: Path, repo: str) -> None:
    """the private list's gate over every file in PATHS, the notes and the title. The address of REPO, which is released, is no word.
    A failing gate prints the words it found, so its output is never shown here (the workflow's log is public): the refusal names the
    file, and the gate run by hand on the box says where."""
    read_regular(words)   # a regular file, not a FIFO that would hang the gate
    extra = work / 'release-text.tar'
    with tarfile.open(extra, 'w') as t:
        for name, data in ((NOTES_NAME, notes), ('TITLE.txt', title.encode())):
            info = tarfile.TarInfo('./' + name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    for path in [*paths, extra]:
        p = subprocess.run([PYTHON, '-B', '-I', str(HERE / 'scrub_check.py'), '--gate', '--own-repo', repo, '--kit', str(path), '--words', str(words)],
                           capture_output=True, text=True, timeout=1800, check=False, env=child_env())
        last = (p.stdout.strip().splitlines() or [''])[-1]
        if p.returncode or not last.startswith('SCRUB-GATE PASS'):
            raise Refused('the scrub gate %s %s (exit %d; its output is not shown, it may name a word: run scrub_check.py --gate '
                          '--own-repo %s --kit on that file by hand)' % ('could not read' if p.returncode == 2 else 'refused', path.name,
                                                                         p.returncode, repo))
        print('  scrub: %s' % last[:160])


def check_signature(sums: bytes, signed: bytes, work: Path, key: Path | None = None) -> None:
    key = key or RELEASE_KEY
    d = work / 'verify'
    d.mkdir(mode=0o700, exist_ok=True)
    (d / SIGNATURE).write_bytes(signed)
    (d / SUMS).write_bytes(sums)
    p = run(OPENSSL, 'dgst', '-sha256', '-verify', str(key), '-signature', str(d / SIGNATURE), str(d / SUMS))
    shutil.rmtree(d)
    if p.returncode:
        raise Refused('the signature does not verify under %s' % key.name)


def tag_commit(repo: str, tag: str) -> str | None:
    """the commit the tag names (git/ref/tags/TAG, following annotated tags), None when it cannot be read"""
    p = run(GH, 'api', 'repos/%s/git/ref/tags/%s' % (repo, tag))
    for _ in range(4):
        try:
            obj = json.loads(p.stdout)['object'] if not p.returncode else None
        except (ValueError, KeyError, TypeError):
            obj = None
        if not isinstance(obj, dict) or not COMMIT_RE.fullmatch(str(obj.get('sha'))):
            return None
        if obj.get('type') == 'commit':
            return obj['sha']
        if obj.get('type') != 'tag':
            return None
        p = run(GH, 'api', 'repos/%s/git/tags/%s' % (repo, obj['sha']))
    return None


def view(repo: str, tag: str) -> dict | None:
    p = run(GH, 'release', 'view', tag, '-R', repo, '--json', 'assets,isPrerelease,isDraft,tagName,targetCommitish,name,body')
    if p.returncode:
        return None
    try:
        release = json.loads(p.stdout)
        release['digests'] = {a['name']: str(a.get('digest') or '').removeprefix('sha256:') for a in release['assets']}
    except (ValueError, KeyError, TypeError):
        return None
    return release


def latest(repo: str) -> str | None:
    """the tag of the release that GitHub shows on the repository's page, None when it cannot be read. GitHub never takes a
    draft or a pre-release for it."""
    p = run(GH, 'api', 'repos/%s/releases/latest' % repo)
    try:
        return str(json.loads(p.stdout)['tag_name']) if not p.returncode else None
    except (ValueError, KeyError, TypeError):
        return None


def read_back(repo: str, tag: str, commit: str, expected: dict[str, str], draft: bool,
              text: tuple[str, str] | None = None) -> tuple[list[str], list[str]]:
    """(what is wrong with the release TAG as GitHub has it, what is not there yet). Its assets and digests must be EXPECTED, it
    is no pre-release, a draft when DRAFT, and once public its tag names COMMIT. TEXT is the (title, notes) that were checked.
    GitHub can be some seconds late with what it was just told: an answer that lacks something is late, and an answer that
    says something else is wrong."""
    release = view(repo, tag)
    if release is None:
        return [], ['the release %s cannot be read' % tag]
    published = release['digests']
    other = sorted(n for n, digest in published.items() if n not in expected or (digest and digest != expected[n]))
    wrong = ['assets differ: %s' % ', '.join(other)] if other else []
    missing = sorted(n for n in expected if not published.get(n))
    late = ['assets or their digests are missing: %s' % ', '.join(missing)] if missing else []
    if release.get('isPrerelease') is not False:
        wrong.append('it is marked as a pre-release')
    if release.get('tagName') != tag:
        wrong.append('the release is not tagged %s' % tag)
    if text is not None and (release.get('name'), release.get('body') or '') != text:
        wrong.append('its title or notes are not the ones that were checked')
    if draft:
        if release.get('isDraft') is not True:
            wrong.append('it is not a draft')
        if release.get('targetCommitish') != commit:
            wrong.append('the draft targets %s, not %s' % (str(release.get('targetCommitish'))[:12], commit[:12]))
        return wrong, late
    if release.get('isDraft') is not False:
        late.append('it is still a draft')
    at = tag_commit(repo, tag)
    if at is None:
        late.append('its tag cannot be read')
    elif at != commit:
        wrong.append('the tag is at %s, not at %s' % (at[:12], commit[:12]))
    return wrong, late


def read_back_soon(repo: str, tag: str, commit: str, expected: dict[str, str], draft: bool,
                   text: tuple[str, str] | None = None) -> list[str]:
    """read_back, asked again for up to LATE_S while something is only late. -> what is wrong or still missing; [] when nothing"""
    end = time.monotonic() + LATE_S
    while True:
        wrong, late = read_back(repo, tag, commit, expected, draft, text)
        if wrong or not late or time.monotonic() >= end:
            return wrong + late
        time.sleep(LATE_STEP_S)


if __name__ == '__main__':
    sys.exit('release_checks.py is a module: run release_cut.py or release_publish.py')
