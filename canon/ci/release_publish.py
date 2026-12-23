#!/usr/bin/env python3
"""release_publish.py: the release-sign workflow's one step. Check a draft release from scratch, sign its SHA256SUMS, and
publish it.

  release_publish.py --repo OWNER/NAME --tag vX.Y.Z --expect-sums DIGEST --words FILE

It runs in .github/workflows/release-sign.yml only, in the protected `release` environment, after azure/login signed the
Azure CLI in with the run's OIDC token (canon/ci/RELEASE.md). In order:

  1. the draft: REPO is the pinned repository; TAG is vX.Y.Z, its tag does not exist (gh's exact Not Found), and its
     release is a draft prerelease whose target is a full commit on main (a fresh fetch), and this checkout's
     release-key.pub is main's;
  2. the files: every file of the draft is downloaded into a fresh 0700 folder, GitHub's digest of each is the downloaded
     bytes, and release_checks.check_assets runs on them as release_cut.py ran it on the box: SHA256SUMS against the files
     and DIGEST, the kit, its installer and sample, the kit's members and content digest, its number (above every released
     one), its claim, build record and core inputs against the commit, the source archive it names, and the proof receipt
     against the commit and SHA256SUMS; the title is the release's, and the
     scrub gate (the word list FILE) finds no word in any file, the notes or the title;
  3. signing, last: the tag is checked free once more, the vault signs exactly the checked SHA256SUMS bytes, and openssl
     checks the signature against main's release-key.pub. A signature that does not check is a signing failure and is
     never uploaded;
  4. the signature is uploaded to the draft, the draft is read back with it, published (which makes the tag at the
     commit) and read back again, its title and notes included. GitHub is asked again for up to a minute while it is only
     late; an answer that is wrong fails at once. On any failure from the upload on, the signature is deleted from the
     release and the release is moved back to draft; if that fails, the last line says the release is public and must be
     taken down. The tag stays: the last line says so, and RELEASE.md what a person then does.

Nothing is signed until every check passed, and the signature exists only in the run's 0700 folder until step 4, so a
run stopped before step 4 leaves no signature anywhere. Exit 0 = published and read back; 1 = refused (the line says why);
2 = gh, the vault or the read-back failed. The last line is `RELEASE-PUBLISH ...`."""
import os
import sys

if __name__ == '__main__' and not (sys.flags.isolated and sys.flags.dont_write_bytecode):
    os.execv('/usr/bin/python3', ['/usr/bin/python3', '-I', '-B', os.path.abspath(__file__), *sys.argv[1:]])

import argparse  # noqa: E402
import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / ('%s.py' % name))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


C = _load('release_checks')
Refused = C.Refused


class SignFailed(Exception):
    pass


def sign(sums: bytes, expect: str) -> bytes:
    """the vault's DER signature of SUMS (release_sign.py; tests replace this)"""
    signer = _load('release_sign')
    try:
        return signer.sign_sums(sums, expect)
    except signer.SignError as e:
        raise SignFailed(str(e)) from None


def the_draft(repo: str, tag: str) -> dict:
    release = C.view(repo, tag)
    if release is None:
        raise Refused('there is no draft release %s on %s that gh can read' % (tag, repo))
    if release.get('isDraft') is not True or release.get('isPrerelease') is not True or release.get('tagName') != tag:
        raise Refused('the release %s is not a draft prerelease of that tag' % tag)
    if not C.COMMIT_RE.fullmatch(str(release.get('targetCommitish'))):
        raise Refused('the draft %s targets %r, not a full commit' % (tag, str(release.get('targetCommitish'))[:40]))
    if C.SIGNATURE in release['digests']:
        raise Refused('the draft %s already has a %s: only this workflow signs' % (tag, C.SIGNATURE))
    return release


def download(repo: str, tag: str, release: dict, work: Path) -> Path:
    """every file of the draft, downloaded into a fresh folder, then staged as on the box; GitHub's digests must be the bytes"""
    raw = work / 'download'
    raw.mkdir(mode=0o700)
    p = C.run(C.GH, 'release', 'download', tag, '-R', repo, '-D', str(raw))
    if p.returncode:
        raise Refused('gh could not download the draft %s: %s' % (tag, C.err(p)[-200:]))
    assets = C.stage(raw, work, allow=(C.RECEIPT,))
    got = {p.name: C.sha256(p) for p in assets.iterdir()}
    if got != release['digests']:
        wrong = sorted(n for n in got.keys() | release['digests'].keys() if got.get(n) != release['digests'].get(n))
        raise Refused('the downloaded files are not the draft GitHub lists (%s)' % ', '.join(wrong))
    shutil.rmtree(raw)
    return assets


def withdraw(repo: str, tag: str) -> bool:
    """the signature off the release and the release back to draft; True when both happened"""
    gone = not C.run(C.GH, 'release', 'delete-asset', tag, C.SIGNATURE, '-R', repo, '--yes').returncode
    draft = not C.run(C.GH, 'release', 'edit', tag, '-R', repo, '--draft=true').returncode
    return gone and draft


def tag_left(repo: str, tag: str) -> str:
    """what to say about the tag after a publication that did not hold: '' when there is none. Publishing makes the tag, and
    moving the release back to draft leaves it. No tool here deletes a public tag: somebody may have it already."""
    try:
        C.tag_ref_free(repo, tag)
    except Refused as e:
        return ('. And %s: no run can publish it until a person has done what canon/ci/RELEASE.md says under "After a failed '
                'publication"' % e)
    return ''


def publish(repo: str, tag: str, commit: str, assets: Path, rows: dict, sums: bytes, expect: str, work: Path,
            text: tuple[str, str]) -> int:
    """sign SUMS (the checked bytes, whose sha256 is EXPECT) last, then upload the signature and publish. TEXT is the (title,
    notes) that were checked: the release is read back with it before and after it is published."""
    if hashlib.sha256(sums).hexdigest() != expect or C.read_regular(assets / C.SUMS) != sums:
        raise Refused('SHA256SUMS is not the bytes checked (--expect-sums %s)' % expect[:16])
    C.tag_ref_free(repo, tag)   # once more, right before signing: a tag pushed meanwhile stops it unsigned
    try:
        signed = sign(sums, expect)
        C.check_signature(sums, signed, work)
    except (SignFailed, Refused) as e:
        print('RELEASE-PUBLISH ERROR: signing failed (%s); nothing was uploaded, the draft %s stays unsigned' % (e, tag))
        return 2
    sig = assets / C.SIGNATURE
    sig.write_bytes(signed)
    expected = dict(rows, **{C.SUMS: expect, C.RECEIPT: C.sha256(assets / C.RECEIPT), C.SIGNATURE: hashlib.sha256(signed).hexdigest()})
    if C.run(C.GH, 'release', 'upload', tag, str(sig), '-R', repo).returncode:
        # gh may have uploaded part of it: withdraw it all the same
        wrong = ['gh could not upload %s' % C.SIGNATURE]
    else:
        wrong = C.read_back_soon(repo, tag, commit, expected, draft=True, text=text)
        if not wrong and C.run(C.GH, 'release', 'edit', tag, '-R', repo, '--draft=false').returncode:
            wrong = ['gh could not publish the draft']
        wrong = wrong or C.read_back_soon(repo, tag, commit, expected, draft=False, text=text)
    if not wrong:
        print('RELEASE-PUBLISH PUBLISHED %s at %s, %d files, signed SHA256SUMS %s' % (tag, commit[:12], len(expected), expect[:12]))
        return 0
    unsigned = {k: v for k, v in expected.items() if k != C.SIGNATURE}
    if withdraw(repo, tag) or C.read_back(repo, tag, commit, unsigned, draft=True) == ([], []):
        print('RELEASE-PUBLISH FAIL: %s (%s): the signature was deleted and %s is a draft again%s'
              % (tag, '; '.join(wrong), tag, tag_left(repo, tag)))
        return 1
    print('RELEASE-PUBLISH ERROR: %s (%s) AND the signature could not be withdrawn: %s may be PUBLIC or signed, take it down '
          'by hand%s' % (tag, '; '.join(wrong), tag, tag_left(repo, tag)))
    return 2


def run_checks(a: argparse.Namespace, work: Path) -> int:
    if C.LOCKED:
        raise Refused('signing is locked: %s' % C.LOCKED)
    if not C.DIGEST_RE.fullmatch(a.expect_sums):
        raise Refused('--expect-sums is a sha256 in lowercase hex')
    C.tools(C.GIT, C.GH, C.OPENSSL, C.PYTHON)
    C.pinned_repo(a.repo)
    release = C.release_of(a.tag)
    C.tag_ref_free(a.repo, a.tag)
    draft = the_draft(a.repo, a.tag)
    commit = draft['targetCommitish']
    C.on_main(a.repo, commit)
    title = 'Frostline %s (alpha)' % release
    if draft.get('name') != title:
        raise Refused('the draft is titled %r, not %r' % (str(draft.get('name'))[:80], title))
    number = C.kit_number(a.repo, commit)
    assets = download(a.repo, a.tag, draft, work)
    rows, sums = C.check_assets(assets, number, commit, a.expect_sums, work, receipt=True)
    notes = str(draft.get('body') or '')
    C.scrub([*(assets / n for n in sorted(rows)), assets / C.SUMS, assets / C.RECEIPT], notes.encode(), title, a.words, work)
    return publish(a.repo, a.tag, commit, assets, rows, sums, a.expect_sums, work, (title, notes))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('--repo', required=True)
    ap.add_argument('--tag', required=True)
    ap.add_argument('--expect-sums', required=True)
    ap.add_argument('--words', required=True, type=Path)
    a = ap.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix='release-publish-'))
    try:
        return run_checks(a, work)
    except Refused as e:
        print('RELEASE-PUBLISH REFUSE: %s' % e)
        return 1
    except (OSError, subprocess.SubprocessError) as e:
        print('RELEASE-PUBLISH ERROR: %s' % e)
        return 2
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
