#!/usr/bin/env python3
"""release_cut.py: publish a release of the public repository, cut from a commit of its main, from the signing box.

  release_cut.py --repo OWNER/NAME --tag vX.Y.Z --commit SHA --assets DIR --notes FILE --words FILE [--go]

DIR holds the assets a release build of SHA wrote on this box (canon/ci/RELEASE.md): the kit, its one installer pinned to it,
the sample app, the Darling source tarball, CanvasKit, and SHA256SUMS listing each of them. Without --go every check runs
and nothing is signed or published ("DRY RUN"). With --go, after every check passed:
  1. the SHA256SUMS bytes are signed by the release key in Azure Key Vault (release_sign.py: the key never leaves the vault,
     only this box's managed identity may sign), and the signature is checked with the users' own openssl command against
     canon/ci/release-key.pub before anything is uploaded;
  2. a draft prerelease is made on SHA with every asset and SHA256SUMS.sig; GitHub's digest of each asset is compared with
     the bytes checked here; only then is the draft published, which makes the tag;
  3. the release is read back: the tag's commit, the prerelease flag and every digest. A release that reads back wrong is
     moved back to draft.
The checks, in order: TAG is vX.Y.Z and neither the tag nor a release of it exists; SHA is on main as a fresh fetch of
OWNER/NAME has it (no remote-tracking ref is read); SHA256SUMS lists exactly DIR's files, each with its sha256; one
installer, pinned to the kit (pin_kit.py), and the sample of the same label; the kit's release claim (stack/core.json
darling_tree: release_series true, series_release X.Y.Z) is the one canon/darling/series-at.json at SHA records; the scrub
gate (scrub_check.py --gate --redact, the private list in FILE) finds no word in any asset, the notes or the title.

Exit 0 = published and read back (or, with no --go, would be); 1 = refused or published wrong (the line says how); 2 = gh or
the read-back failed. The last line is `RELEASE-CUT ...`."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REPO = ''     # --repo: the public repository, OWNER/NAME (main() sets it once)
MAIN_REF = 'refs/release-cut/main'   # this tool's own ref, fetched fresh: a local branch or remote-tracking ref is never read
RELEASE_KEY = HERE / 'release-key.pub'
SIGNATURE = 'SHA256SUMS.sig'
GIT = '/usr/bin/git'
TAG_RE = re.compile(r'v(\d+\.\d+\.\d+)')
NAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')


class Refused(Exception):
    pass


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(*cmd: str, check: bool = False, data: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(list(cmd), input=data, capture_output=True, timeout=1800, check=check)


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


def on_main(commit: str) -> None:
    """SHA must be on REPO's main as a fresh fetch has it"""
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise Refused('give the full commit id: %s' % commit)
    if run(GIT, '-C', str(ROOT), 'fetch', '-q', '--no-tags', 'https://github.com/%s.git' % REPO, '+refs/heads/main:' + MAIN_REF).returncode:
        raise Refused('could not fetch main from %s' % GITHUB)
    if run(GIT, '-C', str(ROOT), 'merge-base', '--is-ancestor', commit, MAIN_REF).returncode:
        raise Refused('%s is not on %s main' % (commit[:12], REPO))


def tag_is_free(tag: str) -> None:
    if not run('gh', 'api', 'repos/%s/git/ref/tags/%s' % (REPO, tag)).returncode:
        raise Refused('the tag %s exists on %s' % (tag, REPO))
    if not run('gh', 'release', 'view', tag, '-R', REPO, '--json', 'tagName').returncode:
        raise Refused('a release %s exists on %s' % (tag, REPO))


def read_sums(assets: Path) -> dict[str, str]:
    """{name: sha256} SHA256SUMS lists, refused unless it lists exactly the folder's files (but itself and a signature) and each
    digest is the file's"""
    sums = assets / 'SHA256SUMS'
    if not sums.is_file():
        raise Refused('%s has no SHA256SUMS' % assets)
    rows: dict[str, str] = {}
    for line in sums.read_text().splitlines():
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
    return rows


def kit_and_installer(assets: Path, rows: dict[str, str], release: str) -> str:
    """the kit's name, once the release ships one kit of RELEASE, one installer pinned to it and the sample of the same label"""
    kits = sorted(n for n in rows if re.fullmatch(r'frostline-kit-[A-Za-z0-9._-]+\.tar(\.zst)?', n))
    installers = sorted(n for n in rows if re.fullmatch(r'install-[A-Za-z0-9._-]+\.sh', n))
    if len(kits) != 1 or len(installers) != 1:
        raise Refused('SHA256SUMS lists %d kits and %d installers; a release ships one of each' % (len(kits), len(installers)))
    kit = kits[0]
    label = re.sub(r'^frostline-kit-|\.tar(\.zst)?$', '', kit)
    if release not in label:
        raise Refused('the kit %s is not labelled for %s' % (kit, release))
    pin_kit = load('pin_kit', ROOT / 'canon/stack/kit/pin_kit.py')
    pinned = pin_kit.read_pin((assets / installers[0]).read_text())
    if pinned != (kit, rows[kit]):
        raise Refused('%s is not pinned to %s %s (pin_kit.py)' % (installers[0], kit, rows[kit][:12]))
    sample = 'frostline-sample-paritylab-%s.tar.gz' % label
    if sample not in rows:
        raise Refused('SHA256SUMS lists no %s: a release ships the sample app beside its kit' % sample)
    return kit


def kit_claim(kit: Path) -> dict:
    with tarfile.open(kit) as t:
        for name in ('./stack/core.json', 'stack/core.json'):
            try:
                f = t.extractfile(name)
            except KeyError:
                continue
            if f is not None:
                tree = json.load(f).get('darling_tree')
                return tree if isinstance(tree, dict) else {}
    raise Refused('%s has no stack/core.json' % kit.name)


def claim_refusal(tree: dict, release: str, series_at: dict) -> str | None:
    """why a kit whose stack/core.json darling_tree is TREE may not be RELEASE, built from the commit whose
    canon/darling/series-at.json is SERIES_AT; None when it may"""
    if tree.get('release_series') is not True:
        return 'the kit carries no release claim (darling_tree release_series true): it was not built from a release series'
    if tree.get('series_release') != release or series_at.get('release') != release:
        return 'the kit claims %s and series-at.json %s, not %s' % (tree.get('series_release'), series_at.get('release'), release)
    if tree.get('series_private_commit') != series_at.get('private_commit'):
        return "the kit's claim is not the series-at.json of the commit being released"
    return None


def series_at(commit: str) -> dict:
    p = run(GIT, '-C', str(ROOT), 'show', '%s:canon/darling/series-at.json' % commit)
    if p.returncode:
        raise Refused('%s has no canon/darling/series-at.json' % commit[:12])
    return json.loads(p.stdout)


def scrub(assets: Path, rows: dict[str, str], notes: Path, title: str, words: Path) -> None:
    """the private list's gate, redacted, over every asset, the notes and the title"""
    scrub_check = HERE / 'scrub_check.py'
    with tempfile.TemporaryDirectory() as tmp:
        extra = Path(tmp) / 'release-text.tar'
        with tarfile.open(extra, 'w') as t:
            for name, data in (('NOTES.md', notes.read_bytes()), ('TITLE.txt', title.encode())):
                info = tarfile.TarInfo('./' + name)
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        for path in [*(assets / n for n in sorted(rows)), assets / 'SHA256SUMS', extra]:
            p = subprocess.run([sys.executable, '-B', '-I', str(scrub_check), '--gate', '--redact', '--kit', str(path), '--words', str(words)],
                               capture_output=True, text=True, timeout=1800, check=False)
            if p.returncode:
                raise Refused('the scrub gate refused %s: %s' % (path.name, (p.stdout + p.stderr).strip()[-600:]))
            print('  scrub: %s' % p.stdout.strip().splitlines()[-1][:160])


def check_signature(sums: bytes, signed: bytes, key: Path = RELEASE_KEY) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        sig, data = Path(tmp) / SIGNATURE, Path(tmp) / 'SHA256SUMS'
        sig.write_bytes(signed)
        data.write_bytes(sums)
        p = run('openssl', 'dgst', '-sha256', '-verify', str(key), '-signature', str(sig), str(data))
    if p.returncode:
        raise Refused('the signature does not verify under %s' % key.name)


def read_back(tag: str, commit: str, expected: dict[str, str]) -> list[str]:
    p = run('gh', 'release', 'view', tag, '-R', REPO, '--json', 'assets,isPrerelease,isDraft,tagName')
    if p.returncode:
        return ['the release cannot be read: %s' % p.stderr.decode()[-200:]]
    release = json.loads(p.stdout)
    published = {a['name']: str(a.get('digest') or '').removeprefix('sha256:') for a in release['assets']}
    wrong = sorted(n for n in expected.keys() | published.keys() if expected.get(n) != published.get(n))
    out = ['assets differ: %s' % ', '.join(wrong)] if wrong else []
    if not release['isPrerelease']:
        out.append('not a prerelease')
    if not release['isDraft']:
        ref = run('gh', 'api', 'repos/%s/commits/%s' % (REPO, tag), '--jq', '.sha')
        if ref.stdout.decode().strip() != commit:
            out.append('the tag is not at %s' % commit[:12])
    return out


def publish(tag: str, commit: str, assets: Path, rows: dict[str, str], notes: Path, title: str) -> int:
    release_sign = load('release_sign', HERE / 'release_sign.py')
    sums = (assets / 'SHA256SUMS').read_bytes()
    signed = release_sign.sign_sums(sums)
    check_signature(sums, signed)
    if (assets / 'SHA256SUMS').read_bytes() != sums:
        raise Refused('SHA256SUMS changed while it was signed')
    (assets / SIGNATURE).write_bytes(signed)
    expected = dict(rows, **{'SHA256SUMS': hashlib.sha256(sums).hexdigest(), SIGNATURE: hashlib.sha256(signed).hexdigest()})
    files = [str(assets / n) for n in sorted(expected)]
    if run('gh', 'release', 'create', tag, '-R', REPO, '--draft', '--prerelease', '--target', commit, '--title', title,
           '--notes-file', str(notes), *files).returncode:
        print('RELEASE-CUT ERROR: gh could not make the draft %s (nothing is tagged until it is published)' % tag)
        return 2
    wrong = read_back(tag, commit, expected)
    if wrong:
        print('RELEASE-CUT FAIL: the draft %s is not what was checked (%s); it stays a draft' % (tag, '; '.join(wrong)))
        return 1
    if run('gh', 'release', 'edit', tag, '-R', REPO, '--draft=false').returncode:
        print('RELEASE-CUT ERROR: the draft %s could not be published' % tag)
        return 2
    wrong = read_back(tag, commit, expected)
    if wrong:
        run('gh', 'release', 'edit', tag, '-R', REPO, '--draft=true')
        print('RELEASE-CUT FAIL: %s read back wrong (%s): moved back to draft' % (tag, '; '.join(wrong)))
        return 1
    print('RELEASE-CUT PUBLISHED %s at %s, %d assets, signed SHA256SUMS %s' % (tag, commit[:12], len(expected), expected['SHA256SUMS'][:12]))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--repo', required=True, help='the public repository, OWNER/NAME')
    ap.add_argument('--tag', required=True)
    ap.add_argument('--commit', required=True)
    ap.add_argument('--assets', required=True, type=Path)
    ap.add_argument('--notes', required=True, type=Path)
    ap.add_argument('--words', required=True, type=Path, help='the private scrub word list')
    ap.add_argument('--go', action='store_true', help='sign and publish (without it: every check, nothing changed)')
    a = ap.parse_args(argv)
    global REPO
    try:
        if not re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9._-]+', a.repo):
            raise Refused('--repo is OWNER/NAME: %r' % a.repo)
        REPO = a.repo
        release = release_of(a.tag)
        title = 'Frostline %s (alpha)' % release
        on_main(a.commit)
        tag_is_free(a.tag)
        rows = read_sums(a.assets)
        kit = kit_and_installer(a.assets, rows, release)
        why = claim_refusal(kit_claim(a.assets / kit), release, series_at(a.commit))
        if why:
            raise Refused(why)
        scrub(a.assets, rows, a.notes, title, a.words)
        if not a.go:
            print('RELEASE-CUT DRY RUN %s at %s: every check passed; --go signs and publishes %d assets' % (a.tag, a.commit[:12], len(rows)))
            return 0
        return publish(a.tag, a.commit, a.assets, rows, a.notes, title)
    except Refused as e:
        print('RELEASE-CUT REFUSE: %s' % e)
        return 1


if __name__ == '__main__':
    sys.exit(main())
