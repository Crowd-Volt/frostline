"""release_checks.py: the checks a release must pass. Two tools share them: release_cut.py, on the box before it uploads a
draft, and release_publish.py, in the release-sign workflow before it signs and publishes that draft (canon/ci/RELEASE.md).

Nothing here signs or publishes. Every function refuses (raises Refused) on anything it cannot prove, and every tool it
runs gets an environment built from an allowlist (child_env), never the caller's."""
import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import unicodedata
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
UNSUMMED = (SUMS, SIGNATURE, RECEIPT)   # the release files SHA256SUMS cannot list: itself, its signature, the receipt of it
GIT = '/usr/bin/git'
GH = '/usr/bin/gh'
OPENSSL = '/usr/bin/openssl'
PYTHON = '/usr/bin/python3'
TAG_RE = re.compile(r'v(\d+\.\d+\.\d+)')
NAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')
DIGEST_RE = re.compile(r'[0-9a-f]{64}')
COMMIT_RE = re.compile(r'[0-9a-f]{40}')
KIT_RE = re.compile(r'frostline-kit-([A-Za-z0-9._-]+)\.tar')   # an uncompressed kit only
GH_NOT_FOUND = 'gh: Not Found (HTTP 404)'   # gh's whole stderr for an explicit 404, and the only answer that means "absent"
# the files the kit's content digest leaves out (make_kit412.py writes them after it, kit_variant.py PIN_FILES)
PIN_FILES = ('stack/KIT-FILES.json', 'stack/core.json', 'stack/KIT-VERSION.json', 'KIT-MANIFEST.sha256')
# --go and the release-sign workflow refuse while this names what is missing. Unlocking is a reviewed change to this line.
LOCKED = ('release_check.py is not ported and the kit core\'s input_pins are not compared with the commit\'s pins '
          '(canon/ci/RELEASE.md, "Before a release is unlocked")')
# the proof receipt (canon/ci/release_proof.py writes it): what ran on the box, against which commit and SHA256SUMS
RECEIPT_FORMAT = 'frostline-release-proof/1'
RECEIPT_CHECKS = ('install', 'up-settings', 'tap', 'down')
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
    return subprocess.run(list(cmd), input=data, capture_output=True, timeout=1800, check=check, env=child_env())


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
    """COMMIT is on REPO's main as a fresh fetch has it, and this checkout's release-key.pub is main's"""
    if not COMMIT_RE.fullmatch(commit):
        raise Refused('give the full commit id: %s' % commit)
    if run(GIT, '-C', str(ROOT), 'fetch', '-q', '--no-tags', 'https://github.com/%s.git' % repo, '+refs/heads/main:' + MAIN_REF).returncode:
        raise Refused('could not fetch main from %s' % repo)
    if run(GIT, '-C', str(ROOT), 'merge-base', '--is-ancestor', commit, MAIN_REF).returncode:
        raise Refused('%s is not on %s main' % (commit[:12], repo))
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


def kit_and_installer(assets: Path, rows: dict[str, str], release: str) -> str:
    """the kit's name, once the release ships one kit of RELEASE, one installer pinned to it and the sample of the same label"""
    kits = sorted(n for n in rows if n.startswith('frostline-kit-'))
    installers = sorted(n for n in rows if re.fullmatch(r'install-[A-Za-z0-9._-]+\.sh', n))
    if len(kits) != 1 or len(installers) != 1:
        raise Refused('SHA256SUMS lists %d kits and %d installers; a release ships one of each' % (len(kits), len(installers)))
    kit = kits[0]
    m = KIT_RE.fullmatch(kit)
    if not m:
        raise Refused('the kit %s is not frostline-kit-X.Y.Z.tar (a release kit is an uncompressed tar)' % kit)
    if m[1] != release:
        raise Refused('the kit %s is not labelled %s' % (kit, release))
    pin_kit = load('pin_kit', ROOT / 'canon/stack/kit/pin_kit.py')
    pinned = pin_kit.read_pin(read_regular(assets / installers[0]).decode('utf-8', 'replace'))
    if pinned != (kit, rows[kit]):
        raise Refused('%s is not pinned to %s %s (pin_kit.py)' % (installers[0], kit, rows[kit][:12]))
    sample = 'frostline-sample-paritylab-%s.tar.gz' % release
    if sample not in rows:
        raise Refused('SHA256SUMS lists no %s: a release ships the sample app beside its kit' % sample)
    return kit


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


def claim_refusal(tree: dict, mark: dict, release: str, series_at: dict, commit: str) -> str | None:
    """why a kit whose stack/core.json darling_tree is TREE and stack/KIT-RELEASE.json is MARK may not be RELEASE, built from
    COMMIT, whose canon/darling/series-at.json is SERIES_AT; None when it may"""
    if tree.get('release_series') is not True:
        return 'the kit carries no release claim (darling_tree release_series true): it was not built from a release series'
    if tree.get('series_release') != release or series_at.get('release') != release:
        return 'the kit claims %s and series-at.json %s, not %s' % (tree.get('series_release'), series_at.get('release'), release)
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
    p = run(GIT, '-C', str(ROOT), 'show', '%s:canon/darling/series-at.json' % commit)
    if p.returncode:
        raise Refused('%s has no canon/darling/series-at.json' % commit[:12])
    try:
        at = json.loads(p.stdout)
    except ValueError:
        raise Refused('%s has a series-at.json that is not JSON' % commit[:12]) from None
    return at if isinstance(at, dict) else {}


def receipt_refusal(data: bytes, commit: str, sums_sha256: str) -> str | None:
    """why DATA (a PROOF-RECEIPT.json) does not prove the release of COMMIT whose SHA256SUMS has the digest SUMS_SHA256;
    None when it does. The format: {"format", "commit", "sums_sha256", "time" (UTC, ISO 8601 with Z), "result": "pass",
    "checks": [{"name", "command", "rc", "ok"}], one of each RECEIPT_CHECKS in that order, every one rc 0 and ok true}."""
    try:
        r = json.loads(data)
    except ValueError:
        return 'the proof receipt is not JSON'
    if not isinstance(r, dict) or r.get('format') != RECEIPT_FORMAT:
        return 'the proof receipt is not %s' % RECEIPT_FORMAT
    if r.get('commit') != commit:
        return 'the proof receipt is for %s, not %s' % (str(r.get('commit'))[:12], commit[:12])
    if r.get('sums_sha256') != sums_sha256:
        return 'the proof receipt is for SHA256SUMS %s, not %s' % (str(r.get('sums_sha256'))[:16], sums_sha256[:16])
    try:
        datetime.strptime(str(r.get('time')), '%Y-%m-%dT%H:%M:%SZ')
    except ValueError:
        return 'the proof receipt has no time (YYYY-MM-DDTHH:MM:SSZ)'
    checks = r.get('checks')
    if not isinstance(checks, list) or [c.get('name') if isinstance(c, dict) else None for c in checks] != list(RECEIPT_CHECKS):
        return 'the proof receipt does not record exactly the checks %s' % ', '.join(RECEIPT_CHECKS)
    failed = [c['name'] for c in checks if c.get('rc') != 0 or c.get('ok') is not True]
    if failed or r.get('result') != 'pass':
        return 'the proof receipt records a failure (%s)' % (', '.join(failed) or 'result %s' % r.get('result'))
    return None


def check_assets(assets: Path, release: str, commit: str, expect: str | None, work: Path, receipt: bool) -> tuple[dict, bytes]:
    """every check of the staged ASSETS, as a release of RELEASE built from COMMIT: SHA256SUMS against the folder and EXPECT,
    the kit and its installer and sample, the kit's members and content digest, its claim against the commit, and (RECEIPT)
    the proof receipt. Returns (rows, the SHA256SUMS bytes)."""
    rows, sums = read_sums(assets)
    expected_sums(sums, expect)
    kit = kit_and_installer(assets, rows, release)
    tree = unpack_kit(assets / kit, work / 'kit')
    kit_content(tree)
    darling, mark = kit_claim(tree)
    why = claim_refusal(darling, mark, release, series_at(commit), commit)
    if why:
        raise Refused(why)
    if receipt:
        if not (assets / RECEIPT).exists():
            raise Refused('there is no %s: run canon/ci/release_proof.py on the box first (canon/ci/RELEASE.md)' % RECEIPT)
        why = receipt_refusal(read_regular(assets / RECEIPT), commit, hashlib.sha256(sums).hexdigest())
        if why:
            raise Refused(why)
    shutil.rmtree(tree)
    return rows, sums


def scrub(paths: list[Path], notes: bytes, title: str, words: Path, work: Path) -> None:
    """the private list's gate over every file in PATHS, the notes and the title. A failing gate prints the words it found, so
    its output is never shown here (the workflow's log is public): the refusal names the file, and the gate run by hand on
    the box says where."""
    read_regular(words)   # a regular file, not a FIFO that would hang the gate
    extra = work / 'release-text.tar'
    with tarfile.open(extra, 'w') as t:
        for name, data in (('NOTES.md', notes), ('TITLE.txt', title.encode())):
            info = tarfile.TarInfo('./' + name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    for path in [*paths, extra]:
        p = subprocess.run([PYTHON, '-B', '-I', str(HERE / 'scrub_check.py'), '--gate', '--kit', str(path), '--words', str(words)],
                           capture_output=True, text=True, timeout=1800, check=False, env=child_env())
        last = (p.stdout.strip().splitlines() or [''])[-1]
        if p.returncode or not last.startswith('SCRUB-GATE PASS'):
            raise Refused('the scrub gate %s %s (exit %d; its output is not shown, it may name a word: run scrub_check.py --gate '
                          '--kit on that file by hand)' % ('could not read' if p.returncode == 2 else 'refused', path.name,
                                                             p.returncode))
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


def read_back(repo: str, tag: str, commit: str, expected: dict[str, str], draft: bool) -> list[str]:
    """what is wrong with the release TAG as GitHub has it: its assets and digests must be EXPECTED, it is a prerelease, a
    draft when DRAFT, and once public its tag names COMMIT"""
    release = view(repo, tag)
    if release is None:
        return ['the release %s cannot be read' % tag]
    published = release['digests']
    wrong = sorted(n for n in expected.keys() | published.keys() if expected.get(n) != published.get(n))
    out = ['assets differ: %s' % ', '.join(wrong)] if wrong else []
    if release.get('isPrerelease') is not True:
        out.append('not a prerelease')
    if release.get('tagName') != tag:
        out.append('the release is not tagged %s' % tag)
    if bool(release.get('isDraft')) != draft:
        out.append('it is %s a draft' % ('not' if draft else 'still'))
    if draft:
        if release.get('targetCommitish') != commit:
            out.append('the draft targets %s, not %s' % (str(release.get('targetCommitish'))[:12], commit[:12]))
    elif tag_commit(repo, tag) != commit:
        out.append('the tag is not at %s' % commit[:12])
    return out


if __name__ == '__main__':
    sys.exit('release_checks.py is a module: run release_cut.py or release_publish.py')
