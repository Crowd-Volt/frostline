#!/usr/bin/env python3
"""release_cut.py: publish a release of the public repository, cut from a commit of its main, from the signing box.

  release_cut.py --repo OWNER/NAME --tag vX.Y.Z --commit SHA --assets DIR --notes FILE --words FILE [--expect-sums DIGEST] [--go]

DIR holds the assets a release build of SHA wrote on this box (canon/ci/RELEASE.md): the kit, its one installer pinned to it,
the sample app, the Darling source tarball, CanvasKit, and SHA256SUMS listing each of them. DIR is copied once, into a fresh
0700 folder, and every check, the signature and the upload read that copy alone. Without --go every check runs and nothing is
signed or published ("DRY RUN"). With --go, after every check passed:
  1. the SHA256SUMS bytes (their sha256 retyped by the operator as --expect-sums) are signed by the release key in Azure Key
     Vault (release_sign.py: the key never leaves the vault), and the signature is checked with openssl against
     canon/ci/release-key.pub before anything is uploaded;
  2. a draft prerelease is made on SHA with every asset and SHA256SUMS.sig; GitHub's digest of each asset is compared with
     the bytes checked here; the tag is checked free again; only then is the draft published, which makes the tag;
  3. the release is read back: the tag's commit, the prerelease flag and every digest. A release that reads back wrong is
     moved back to draft, and a failed move back is an error that says the release is still public.
--go is locked: it refuses unless FROSTLINE_RELEASE_GO_UNLOCKED=1, until RELEASE.md's blocking preconditions exist.

The checks, in order: the gh, git and openssl this runs are the system's (no PATH lookup), and GH_HOST and GH_REPO are unset;
REPO is the pinned repository (its numeric id, not a fork, public); TAG is vX.Y.Z and neither the tag nor a release of it
exists (only an explicit Not Found counts as free); SHA is on main as a fresh fetch of REPO has it (no remote-tracking ref is
read); this checkout is SHA with nothing changed or untracked, and its release-key.pub is main's; SHA256SUMS lists exactly
DIR's files, each with its sha256, and (when given) its own sha256 is --expect-sums; one installer, pinned to the kit
(pin_kit.py), and the sample of the same label; the kit's release claim (stack/core.json darling_tree: release_series true,
series_release X.Y.Z, series_at SHA) is the one canon/darling/series-at.json at SHA records, and the kit's own build record
(stack/KIT-RELEASE.json) names SHA, built from a clean tree; the scrub gate (scrub_check.py --gate --redact, the private
list in FILE) finds no word in any asset, the notes or the title.

Exit 0 = published and read back (or, with no --go, would be); 1 = refused or published wrong (the line says how); 2 = gh,
the vault or the read-back failed. The last line is `RELEASE-CUT ...`."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True   # the modules this loads leave no __pycache__: a second run's checkout stays clean
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REPO = ''     # --repo: the public repository, OWNER/NAME (main() sets it once, after it is checked against REPO_ID)
REPO_ID = 1501292216   # the public repository's numeric id (gh api repos/OWNER/NAME --jq .id): a rename or a lookalike is refused
MAIN_REF = 'refs/release-cut/main'   # this tool's own ref, fetched fresh: a local branch or remote-tracking ref is never read
RELEASE_KEY = HERE / 'release-key.pub'
RELEASE_KEY_REL = 'canon/ci/release-key.pub'
SIGNATURE = 'SHA256SUMS.sig'
GIT = '/usr/bin/git'
GH = '/usr/bin/gh'
OPENSSL = '/usr/bin/openssl'
UNLOCK = 'FROSTLINE_RELEASE_GO_UNLOCKED'
TAG_RE = re.compile(r'v(\d+\.\d+\.\d+)')
NAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')
DIGEST_RE = re.compile(r'[0-9a-f]{64}')
KIT_RE = re.compile(r'frostline-kit-([A-Za-z0-9._-]+)\.tar')   # an uncompressed kit only: kit_claim reads it with tarfile
# never passed to gh, git or openssl: another host or repository, git's own redirections, and proxies
DROPPED_ENV = re.compile(r'GH_HOST|GH_REPO|GIT_.*|(?i:(http|https|ftp|all|no)_proxy)')


class Refused(Exception):
    pass


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def signer():
    """release_sign.py, the one route to the vault (tests replace this with a fake)"""
    return load('release_sign', HERE / 'release_sign.py')


def clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not DROPPED_ENV.fullmatch(k)}
    # git reads no system or user config either (a url.insteadOf there would point the fetch elsewhere)
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0')
    return env


def run(*cmd: str, check: bool = False, data: bytes | None = None) -> subprocess.CompletedProcess:
    if not os.path.isabs(cmd[0]):
        raise Refused('%s is not an absolute path: nothing here is looked up on PATH' % cmd[0])
    return subprocess.run(list(cmd), input=data, capture_output=True, timeout=1800, check=check, env=clean_env())


def tools_and_env() -> None:
    for tool in (GIT, GH, OPENSSL):
        if not (os.path.isfile(tool) and os.access(tool, os.X_OK)):
            raise Refused('%s is missing or not executable' % tool)
    for name in ('GH_HOST', 'GH_REPO'):
        if os.environ.get(name) is not None:
            raise Refused('%s is set: unset it (the repository is --repo, checked against its pinned id)' % name)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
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
        raise Refused('gh cannot read %s: %s' % (repo, p.stderr.decode(errors='replace').strip()[-200:]))
    try:
        info = json.loads(p.stdout)
    except ValueError:
        raise Refused('gh answered no JSON for %s' % repo) from None
    if info.get('id') != REPO_ID or info.get('fork') is not False or info.get('visibility') != 'public':
        raise Refused('%s is not the pinned public repository (id %s, fork %s, visibility %s)'
                      % (repo, info.get('id'), info.get('fork'), info.get('visibility')))


def on_main(commit: str) -> None:
    """SHA must be on REPO's main as a fresh fetch has it"""
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise Refused('give the full commit id: %s' % commit)
    if run(GIT, '-C', str(ROOT), 'fetch', '-q', '--no-tags', 'https://github.com/%s.git' % REPO, '+refs/heads/main:' + MAIN_REF).returncode:
        raise Refused('could not fetch main from %s' % REPO)
    if run(GIT, '-C', str(ROOT), 'merge-base', '--is-ancestor', commit, MAIN_REF).returncode:
        raise Refused('%s is not on %s main' % (commit[:12], REPO))


def checkout_is(commit: str) -> None:
    """the code running this is COMMIT's, with nothing changed or untracked, and the release key it checks against is main's"""
    p = run(GIT, '-C', str(ROOT), 'status', '--porcelain', '--untracked-files=all')
    if p.returncode or p.stdout.strip():
        raise Refused('this checkout is not clean (git status --porcelain --untracked-files=all): release from a clean checkout of %s'
                      % commit[:12])
    head = run(GIT, '-C', str(ROOT), 'rev-parse', '--verify', 'HEAD^{commit}')
    if head.returncode or head.stdout.decode().strip() != commit:
        raise Refused('this checkout is at %s, not %s' % (head.stdout.decode().strip()[:12] or '?', commit[:12]))
    if run(GIT, '-C', str(ROOT), 'config', '--get-regexp', r'^url\.').stdout.strip():
        raise Refused("this checkout's git config rewrites URLs (url.*): remove it")
    blob = run(GIT, '-C', str(ROOT), 'show', '%s:%s' % (MAIN_REF, RELEASE_KEY_REL))
    if blob.returncode or blob.stdout != RELEASE_KEY.read_bytes():
        raise Refused('%s is not the one main has' % RELEASE_KEY_REL)


def tag_ref_free(tag: str) -> None:
    """free only on GitHub's explicit Not Found; any other answer refuses"""
    p = run(GH, 'api', 'repos/%s/git/ref/tags/%s' % (REPO, tag))
    if not p.returncode:
        raise Refused('the tag %s exists on %s' % (tag, REPO))
    if 'HTTP 404' not in p.stderr.decode(errors='replace'):
        raise Refused('could not tell whether the tag %s exists on %s: %s' % (tag, REPO, p.stderr.decode(errors='replace').strip()[-200:]))


def tag_is_free(tag: str) -> None:
    tag_ref_free(tag)
    p = run(GH, 'release', 'view', tag, '-R', REPO, '--json', 'tagName')
    if not p.returncode:
        raise Refused('a release %s exists on %s' % (tag, REPO))
    if p.stderr.decode(errors='replace').strip() != 'release not found':
        raise Refused('could not tell whether a release %s exists on %s: %s' % (tag, REPO, p.stderr.decode(errors='replace').strip()[-200:]))


def stage(assets: Path, into: Path) -> Path:
    """DIR's regular files (but a signature) copied once into INTO, a fresh 0700 folder: every later step reads the copy"""
    if stat.S_IMODE(os.stat(into).st_mode) != 0o700:
        raise Refused('the staging folder %s is not 0700' % into)
    out = into / 'assets'
    out.mkdir(mode=0o700)
    for entry in sorted(os.listdir(assets)):
        if entry == SIGNATURE:
            continue
        if not NAME_RE.fullmatch(entry):
            raise Refused('%s holds %r, not a release asset name' % (assets, entry))
        try:
            fd = os.open(assets / entry, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as e:
            raise Refused('%s/%s cannot be read as a file (%s)' % (assets, entry, e.strerror)) from None
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise Refused('%s/%s is not a regular file' % (assets, entry))
        with os.fdopen(fd, 'rb') as src:
            with open(out / entry, 'xb') as dst:
                shutil.copyfileobj(src, dst, 1 << 22)
    return out


def read_sums(assets: Path) -> tuple[dict[str, str], bytes]:
    """({name: sha256} SHA256SUMS lists, the SHA256SUMS bytes those rows were parsed from), refused unless it lists exactly the
    folder's files (but itself and a signature) and each digest is the file's"""
    sums_path = assets / 'SHA256SUMS'
    if not sums_path.is_file():
        raise Refused('%s has no SHA256SUMS' % assets)
    sums = sums_path.read_bytes()
    rows: dict[str, str] = {}
    try:
        text = sums.decode('ascii')
    except UnicodeDecodeError:
        raise Refused('SHA256SUMS is not ASCII') from None
    for line in text.splitlines():
        m = re.fullmatch(r'([0-9a-f]{64})  (\S+)', line)
        if not m or not NAME_RE.fullmatch(m[2]) or m[2] in rows or m[2] in ('SHA256SUMS', SIGNATURE):
            raise Refused('SHA256SUMS has a line that is not `SHA256  NAME` once per file: %r' % line[:120])
        rows[m[2]] = m[1]
    present = {p.name for p in assets.iterdir()} - {'SHA256SUMS', SIGNATURE}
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
    label = m[1]
    if label != release:
        raise Refused('the kit %s is not labelled %s' % (kit, release))
    pin_kit = load('pin_kit', ROOT / 'canon/stack/kit/pin_kit.py')
    pinned = pin_kit.read_pin((assets / installers[0]).read_text())
    if pinned != (kit, rows[kit]):
        raise Refused('%s is not pinned to %s %s (pin_kit.py)' % (installers[0], kit, rows[kit][:12]))
    sample = 'frostline-sample-paritylab-%s.tar.gz' % label
    if sample not in rows:
        raise Refused('SHA256SUMS lists no %s: a release ships the sample app beside its kit' % sample)
    return kit


def kit_json(t: tarfile.TarFile, kit: Path, rel: str) -> dict:
    for name in ('./' + rel, rel):
        try:
            f = t.extractfile(name)
        except KeyError:
            continue
        if f is not None:
            try:
                data = json.load(f)
            except ValueError:
                raise Refused('%s has a %s that is not JSON' % (kit.name, rel)) from None
            if not isinstance(data, dict):
                raise Refused('%s has a %s that is not an object' % (kit.name, rel))
            return data
    raise Refused('%s has no %s' % (kit.name, rel))


def kit_claim(kit: Path) -> tuple[dict, dict]:
    """(stack/core.json darling_tree, stack/KIT-RELEASE.json) of the kit"""
    with tarfile.open(kit, 'r:') as t:
        tree = kit_json(t, kit, 'stack/core.json').get('darling_tree')
        mark = kit_json(t, kit, 'stack/KIT-RELEASE.json')
    return (tree if isinstance(tree, dict) else {}), mark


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


def scrub(assets: Path, rows: dict[str, str], notes: bytes, title: str, words: Path, work: Path) -> None:
    """the private list's gate, redacted, over every asset, the notes and the title"""
    scrub_check = HERE / 'scrub_check.py'
    extra = work / 'release-text.tar'
    with tarfile.open(extra, 'w') as t:
        for name, data in (('NOTES.md', notes), ('TITLE.txt', title.encode())):
            info = tarfile.TarInfo('./' + name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    for path in [*(assets / n for n in sorted(rows)), assets / 'SHA256SUMS', extra]:
        p = subprocess.run([sys.executable, '-B', '-I', str(scrub_check), '--gate', '--redact', '--kit', str(path), '--words', str(words)],
                           capture_output=True, text=True, timeout=1800, check=False, env=clean_env())
        if p.returncode:
            raise Refused('the scrub gate refused %s: %s' % (path.name, (p.stdout + p.stderr).strip()[-600:]))
        print('  scrub: %s' % p.stdout.strip().splitlines()[-1][:160])


def check_signature(sums: bytes, signed: bytes, key: Path | None = None) -> None:
    key = key or RELEASE_KEY
    with tempfile.TemporaryDirectory() as tmp:
        sig, data = Path(tmp) / SIGNATURE, Path(tmp) / 'SHA256SUMS'
        sig.write_bytes(signed)
        data.write_bytes(sums)
        p = run(OPENSSL, 'dgst', '-sha256', '-verify', str(key), '-signature', str(sig), str(data))
    if p.returncode:
        raise Refused('the signature does not verify under %s' % key.name)


def read_back(tag: str, commit: str, expected: dict[str, str]) -> list[str]:
    p = run(GH, 'release', 'view', tag, '-R', REPO, '--json', 'assets,isPrerelease,isDraft,tagName')
    if p.returncode:
        return ['the release cannot be read: %s' % p.stderr.decode(errors='replace')[-200:]]
    try:
        release = json.loads(p.stdout)
        published = {a['name']: str(a.get('digest') or '').removeprefix('sha256:') for a in release['assets']}
    except (ValueError, KeyError, TypeError):
        return ['the release reads back as no release']
    wrong = sorted(n for n in expected.keys() | published.keys() if expected.get(n) != published.get(n))
    out = ['assets differ: %s' % ', '.join(wrong)] if wrong else []
    if release.get('isPrerelease') is not True:
        out.append('not a prerelease')
    if release.get('tagName') != tag:
        out.append('the release is not tagged %s' % tag)
    if not release.get('isDraft'):
        ref = run(GH, 'api', 'repos/%s/commits/%s' % (REPO, tag), '--jq', '.sha')
        if ref.returncode or ref.stdout.decode().strip() != commit:
            out.append('the tag is not at %s' % commit[:12])
    return out


def publish(tag: str, commit: str, assets: Path, rows: dict[str, str], sums: bytes, expect: str, notes: Path, title: str) -> int:
    """sign SUMS, exactly the bytes checked (their sha256 is EXPECT, and the staged SHA256SUMS still holds them), and publish"""
    if hashlib.sha256(sums).hexdigest() != expect or (assets / 'SHA256SUMS').read_bytes() != sums:
        raise Refused('SHA256SUMS is not the bytes checked (--expect-sums %s)' % expect[:16])
    sign = signer()
    try:
        signed = sign.sign_sums(sums)
    except sign.SignError as e:
        print('RELEASE-CUT ERROR: the vault did not sign: %s' % e)
        return 2
    check_signature(sums, signed)
    (assets / SIGNATURE).write_bytes(signed)
    expected = dict(rows, **{'SHA256SUMS': hashlib.sha256(sums).hexdigest(), SIGNATURE: hashlib.sha256(signed).hexdigest()})
    files = [str(assets / n) for n in sorted(expected)]
    if run(GH, 'release', 'create', tag, '-R', REPO, '--draft', '--prerelease', '--target', commit, '--title', title,
           '--notes-file', str(notes), *files).returncode:
        print('RELEASE-CUT ERROR: gh could not make the draft %s (nothing is tagged until it is published)' % tag)
        return 2
    wrong = read_back(tag, commit, expected)
    if wrong:
        print('RELEASE-CUT FAIL: the draft %s is not what was checked (%s); it stays a draft' % (tag, '; '.join(wrong)))
        return 1
    try:
        tag_ref_free(tag)   # again, right before the draft makes it: a tag pushed meanwhile is never taken over
    except Refused as e:
        print('RELEASE-CUT REFUSE: %s; the draft %s stays a draft' % (e, tag))
        return 1
    if run(GH, 'release', 'edit', tag, '-R', REPO, '--draft=false').returncode:
        print('RELEASE-CUT ERROR: the draft %s could not be published' % tag)
        return 2
    wrong = read_back(tag, commit, expected)
    if wrong:
        if run(GH, 'release', 'edit', tag, '-R', REPO, '--draft=true').returncode:
            print('RELEASE-CUT ERROR: %s read back wrong (%s) AND could not be moved back to draft: it is PUBLIC, take it down by hand'
                  % (tag, '; '.join(wrong)))
            return 2
        print('RELEASE-CUT FAIL: %s read back wrong (%s): moved back to draft' % (tag, '; '.join(wrong)))
        return 1
    print('RELEASE-CUT PUBLISHED %s at %s, %d assets, signed SHA256SUMS %s' % (tag, commit[:12], len(expected), expected['SHA256SUMS'][:12]))
    return 0


def cut(a: argparse.Namespace, work: Path) -> int:
    global REPO
    if a.go and os.environ.get(UNLOCK) != '1':
        raise Refused('--go is locked until the preconditions in canon/ci/RELEASE.md exist (release_check.py, the proof receipt, '
                      'the input pins); run without --go for a dry run')
    if a.go and a.expect_sums is None:
        raise Refused('--go needs --expect-sums DIGEST: the sha256 of SHA256SUMS, retyped from the dry run')
    if a.expect_sums is not None and not DIGEST_RE.fullmatch(a.expect_sums):
        raise Refused('--expect-sums is a sha256 in lowercase hex')
    tools_and_env()
    pinned_repo(a.repo)
    REPO = a.repo
    release = release_of(a.tag)
    title = 'Frostline %s (alpha)' % release
    on_main(a.commit)
    checkout_is(a.commit)
    tag_is_free(a.tag)
    assets = stage(a.assets, work)
    notes = work / 'NOTES.md'
    notes.write_bytes(a.notes.read_bytes())
    rows, sums = read_sums(assets)
    expected_sums(sums, a.expect_sums)
    kit = kit_and_installer(assets, rows, release)
    tree, mark = kit_claim(assets / kit)
    why = claim_refusal(tree, mark, release, series_at(a.commit), a.commit)
    if why:
        raise Refused(why)
    scrub(assets, rows, notes.read_bytes(), title, a.words, work)
    if not a.go:
        print('RELEASE-CUT DRY RUN %s at %s: every check passed; SHA256SUMS %s; --go --expect-sums with that digest signs and '
              'publishes %d assets' % (a.tag, a.commit[:12], hashlib.sha256(sums).hexdigest(), len(rows)))
        return 0
    return publish(a.tag, a.commit, assets, rows, sums, a.expect_sums, notes, title)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--repo', required=True, help='the public repository, OWNER/NAME')
    ap.add_argument('--tag', required=True)
    ap.add_argument('--commit', required=True)
    ap.add_argument('--assets', required=True, type=Path)
    ap.add_argument('--notes', required=True, type=Path)
    ap.add_argument('--words', required=True, type=Path, help='the private scrub word list')
    ap.add_argument('--expect-sums', help='the sha256 of SHA256SUMS the dry run printed, retyped (required with --go)')
    ap.add_argument('--go', action='store_true', help='sign and publish (without it: every check, nothing changed)')
    a = ap.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix='release-cut-'))   # mkdtemp makes it 0700
    try:
        return cut(a, work)
    except Refused as e:
        print('RELEASE-CUT REFUSE: %s' % e)
        return 1
    except (OSError, subprocess.SubprocessError) as e:
        print('RELEASE-CUT ERROR: %s' % e)
        return 2
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
