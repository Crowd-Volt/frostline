#!/usr/bin/env python3
"""release_publish.py: the release-sign workflow's three steps. Check a draft release from scratch, then sign its SHA256SUMS and
publish it, then say what state it is in.

  release_publish.py check --repo OWNER/NAME --tag vX.Y.Z --expect-sums DIGEST --words FILE --checked DIR
  release_publish.py publish --repo OWNER/NAME --tag vX.Y.Z --expect-sums DIGEST --checked DIR --record DIGEST
  release_publish.py state --repo OWNER/NAME --tag vX.Y.Z

It runs in .github/workflows/release-sign.yml only, in the protected `release` environment (canon/ci/RELEASE.md). azure/login
runs between `check` and `publish`: no login to the vault exists while the draft's files are opened.

check:
  1. the draft: REPO is the pinned repository; TAG is vX.Y.Z, its tag does not exist (gh's exact Not Found), and its
     release is a draft, not marked as a pre-release, whose target is a full commit on main (a fresh fetch), and this
     checkout's release-key.pub is main's;
  2. the files: every file of the draft is downloaded into a fresh 0700 folder, GitHub's digest of each is the downloaded
     bytes, and release_checks.check_assets runs on them as release_cut.py ran it on the build machine: the closed list of
     files, SHA256SUMS against them and DIGEST, the installer, CanvasKit and the sample against the commit, the kit's
     members and content digest, its number (the next one), its claim, build record, core inputs and core check, the source
     archive, and the proof receipt; the title is the release's, and the scrub gate (the word list FILE) finds no word in
     any file, the notes or the title;
  3. DIR, a new 0700 folder, gets what the next step needs: SHA256SUMS and RECORD (the commit, the title, the notes and the
     digest of every file). The sha256 of RECORD is printed, and goes to the workflow's next step.
publish:
  4. DIR/RECORD is the one `check` printed (--record), and SHA256SUMS is DIGEST. The draft still has these files, this
     title and these notes, and the tag is still free;
  5. signing, last: the vault signs exactly the checked SHA256SUMS bytes, and openssl checks the signature against main's
     release-key.pub. A signature that does not check is a signing failure and is never uploaded;
  6. the signature is uploaded to the draft, the draft is read back with it, published as the latest release (which makes
     the tag at the commit) and read back again, its title and notes included. GitHub is asked again for up to a minute
     while it is only late; an answer that is wrong fails at once. Whatever goes wrong from the upload on (a refusal, a tool
     that hangs or dies, a run that is cancelled), the signature is deleted from the release and the release is moved back
     to draft; if that fails, the last line says the release may be public and must be taken down. The tag stays: the last
     line says so, and RELEASE.md what a person then does.
state: one line that says what GitHub has of TAG now, and whether it is the latest release, the one that the repository's
page shows. The workflow runs it last, whatever happened before.

Nothing is signed until every check passed, and the signature exists only in a 0700 folder of the run until step 6, so a
run stopped before that leaves no signature anywhere. Exit 0 = done; 1 = refused (the line says why); 2 = gh, the vault or
the read-back failed. The last line is `RELEASE-PUBLISH ...`, `RELEASE-CHECK ...` or `RELEASE-STATE ...`."""
import os
import sys

if __name__ == '__main__' and not (sys.flags.isolated and sys.flags.dont_write_bytecode):
    os.execv('/usr/bin/python3', ['/usr/bin/python3', '-I', '-B', os.path.abspath(__file__), *sys.argv[1:]])

import argparse  # noqa: E402
import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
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
RECORD = 'CHECKED.json'
PUBLISH_S = 120.0   # the longest one call to GitHub may take once the signature exists: a withdrawal has to fit into the job's hour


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
    if release.get('isDraft') is not True or release.get('tagName') != tag:
        raise Refused('the release %s is not a draft of that tag' % tag)
    if release.get('isPrerelease') is not False:
        raise Refused('the draft %s is marked as a pre-release: GitHub would never show it as the latest' % tag)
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


def withdraw(repo: str, tag: str, commit: str, digests: dict) -> bool:
    """the release back to draft and the signature off it, tried again for up to C.LATE_S. True when both happened, or when
    GitHub shows the draft with the checked files (DIGESTS) and no signature."""
    end = C.time.monotonic() + C.LATE_S
    while True:
        try:
            draft = not C.run(C.GH, 'release', 'edit', tag, '-R', repo, '--draft=true').returncode   # first: from here on nobody can fetch it
            gone = not C.run(C.GH, 'release', 'delete-asset', tag, C.SIGNATURE, '-R', repo, '--yes').returncode
            if (draft and gone) or C.read_back(repo, tag, commit, digests, draft=True) == ([], []):
                return True
        except (OSError, subprocess.SubprocessError):
            pass   # a gh that hangs is no reason to leave it public
        if C.time.monotonic() >= end:
            return False
        C.time.sleep(C.LATE_STEP_S)


def tag_left(repo: str, tag: str) -> str:
    """what to say about the tag after a publication that did not hold: '' when there is none. Publishing makes the tag, and
    moving the release back to draft leaves it. No tool here deletes a public tag: somebody may have it already."""
    try:
        C.tag_ref_free(repo, tag)
    except (Refused, OSError, subprocess.SubprocessError) as e:
        said = e if isinstance(e, Refused) else 'the tag %s may exist (gh: %s)' % (tag, type(e).__name__)
        return ('. And %s: no run can publish it until a person has done what canon/ci/RELEASE.md says under "After a failed '
                'publication"' % said)
    return ''


STOPS = (signal.SIGINT, signal.SIGTERM)   # how GitHub ends a cancelled run: the first, 7.5 s later the second, then it kills


def cannot_be_stopped() -> None:
    for s in STOPS:
        signal.signal(s, signal.SIG_IGN)   # gh inherits it


def stopped(signum: int, _frame: object) -> None:
    """the first signal is an exception, so that what was put out is withdrawn; the next ones do not stop the withdrawal"""
    cannot_be_stopped()
    raise KeyboardInterrupt(signal.Signals(signum).name)


def put_out(repo: str, tag: str, commit: str, sig: Path, expected: dict, text: tuple[str, str]) -> list[str]:
    """the signature uploaded to the draft, and the draft published; what is wrong with it, [] when it is public and right"""
    if C.run(C.GH, 'release', 'upload', tag, str(sig), '-R', repo).returncode:
        return ['gh could not upload %s' % C.SIGNATURE]   # it may have uploaded part of it
    wrong = C.read_back_soon(repo, tag, commit, expected, draft=True, text=text)
    if not wrong and C.run(C.GH, 'release', 'edit', tag, '-R', repo, '--latest', '--draft=false').returncode:
        wrong = ['gh could not publish the draft']
    return wrong or C.read_back_soon(repo, tag, commit, expected, draft=False, text=text)


def publish(repo: str, tag: str, commit: str, digests: dict, sums: bytes, work: Path, text: tuple[str, str]) -> int:
    """sign SUMS (the checked SHA256SUMS) last, then upload the signature and publish. DIGESTS are the draft's files as they were
    checked and TEXT its (title, notes): the release is read back with both before it is signed, before it is published
    and after. Whatever stops it from the upload on, withdraw() follows."""
    expect = digests[C.SUMS]
    wrong = C.read_back_soon(repo, tag, commit, digests, draft=True, text=text)
    if wrong:
        raise Refused('the draft %s is not the one that was checked any more (%s)' % (tag, '; '.join(wrong)))
    C.tag_ref_free(repo, tag)   # once more, right before signing: a tag pushed meanwhile stops it unsigned
    try:
        signed = sign(sums, expect)
        C.check_signature(sums, signed, work)
    except (SignFailed, Refused) as e:
        print('RELEASE-PUBLISH ERROR: signing failed (%s); nothing was uploaded, the draft %s stays unsigned' % (e, tag))
        return 2
    sig = work / C.SIGNATURE
    sig.write_bytes(signed)
    expected = dict(digests, **{C.SIGNATURE: hashlib.sha256(signed).hexdigest()})
    before = {n: signal.getsignal(n) for n in STOPS}
    longest, C.RUN_S = C.RUN_S, PUBLISH_S
    try:
        for n in STOPS:
            signal.signal(n, stopped)
        try:
            wrong = put_out(repo, tag, commit, sig, expected, text)
        except BaseException as e:   # a gh that hangs or dies, a cancelled run: the signature may be out, so all of it is withdrawn
            wrong = ['stopped by %s %s' % (type(e).__name__, str(e)[:80])]
        cannot_be_stopped()
        if not wrong:
            print('RELEASE-PUBLISH PUBLISHED %s at %s, %d files, signed SHA256SUMS %s' % (tag, commit[:12], len(expected), expect[:12]))
            return 0
        if withdraw(repo, tag, commit, digests):
            print('RELEASE-PUBLISH FAIL: %s (%s): the signature was deleted and %s is a draft again%s'
                  % (tag, '; '.join(wrong), tag, tag_left(repo, tag)))
            return 1
        print('RELEASE-PUBLISH ERROR: %s (%s) AND the signature could not be withdrawn: %s may be PUBLIC or signed, take it down '
              'by hand%s' % (tag, '; '.join(wrong), tag, tag_left(repo, tag)))
        return 2
    finally:
        C.RUN_S = longest
        for n, handler in before.items():
            signal.signal(n, handler)


def allowed(a: argparse.Namespace) -> str:
    """what both steps refuse without; the release's title"""
    if C.LOCKED:
        raise Refused('signing is locked: %s' % C.LOCKED)
    if not C.DIGEST_RE.fullmatch(a.expect_sums):
        raise Refused('--expect-sums is a sha256 in lowercase hex')
    C.tools(C.GIT, C.GH, C.OPENSSL, C.PYTHON)
    C.pinned_repo(a.repo)
    return 'Frostline %s (alpha)' % C.release_of(a.tag)


def check(a: argparse.Namespace, work: Path) -> int:
    title = allowed(a)
    C.tag_ref_free(a.repo, a.tag)
    draft = the_draft(a.repo, a.tag)
    commit = draft['targetCommitish']
    C.on_main(a.repo, commit)
    if draft.get('name') != title:
        raise Refused('the draft is titled %r, not %r' % (str(draft.get('name'))[:80], title))
    last = C.newest_kit(a.repo)
    number = C.kit_number(commit, last['release'])
    assets = download(a.repo, a.tag, draft, work)
    rows, sums = C.check_assets(assets, number, last, commit, a.expect_sums, work, receipt=True)
    notes = str(draft.get('body') or '')
    C.scrub([*(assets / n for n in sorted(rows)), assets / C.SUMS, assets / C.RECEIPT], notes.encode(), title, a.words, work, a.repo)
    a.checked.mkdir(mode=0o700)
    (a.checked / C.SUMS).write_bytes(sums)
    record = json.dumps({'tag': a.tag, 'commit': commit, 'title': title, 'notes': notes, 'digests': draft['digests']}, indent=1).encode()
    (a.checked / RECORD).write_bytes(record)
    print('RELEASE-CHECK PASSED %s, kit %s, at %s, %d files, SHA256SUMS %s; not signed yet; record %s'
          % (a.tag, number, commit[:12], len(draft['digests']), a.expect_sums[:12], hashlib.sha256(record).hexdigest()))
    return 0


def publish_checked(a: argparse.Namespace, work: Path) -> int:
    title = allowed(a)
    record, sums = C.read_regular(a.checked / RECORD), C.read_regular(a.checked / C.SUMS)
    if hashlib.sha256(record).hexdigest() != a.record or hashlib.sha256(sums).hexdigest() != a.expect_sums:
        raise Refused('%s is not what the check step wrote (--record, --expect-sums)' % a.checked)
    r = json.loads(record)
    if (r['tag'], r['title'], r['digests'].get(C.SUMS)) != (a.tag, title, a.expect_sums) or C.SIGNATURE in r['digests']:
        raise Refused('the check step checked another draft (%s)' % r['tag'])
    C.on_main(a.repo, r['commit'])
    return publish(a.repo, a.tag, r['commit'], r['digests'], sums, work, (r['title'], r['notes']))


def latest_said(repo: str, tag: str, end: float) -> str:
    """whether the public release TAG is the one that the repository's page shows, asked again until END. It is no reason to
    withdraw a good release: a person can set the mark afterwards."""
    while (shown := C.latest(repo)) != tag and C.time.monotonic() < end:
        C.time.sleep(C.LATE_STEP_S)
    if shown == tag:
        return 'and the latest release'
    return 'but GitHub shows %s as the latest release: gh release edit %s -R %s --latest' % (shown or 'none that can be read', tag, repo)


def state(a: argparse.Namespace, work: Path) -> int:
    """what GitHub has of the release now, in one line. It judges nothing: the steps before it did."""
    end = C.time.monotonic() + C.LATE_S
    while (release := C.view(a.repo, a.tag)) is None and C.time.monotonic() < end:
        C.time.sleep(C.LATE_STEP_S)
    tag = C.tag_commit(a.repo, a.tag)
    if release is None:
        print('RELEASE-STATE UNKNOWN: gh cannot read a release %s: look at the releases page of %s' % (a.tag, a.repo))
        return 2
    signed = C.SIGNATURE in release['digests']
    if release.get('isDraft') is True:
        said = 'a draft, nothing is public' + (', but it holds a signature: delete %s from it' % C.SIGNATURE if signed else '; not signed')
    elif not signed:
        said = 'PUBLIC and NOT SIGNED: take it down'
    else:
        said = 'PUBLIC and signed, ' + latest_said(a.repo, a.tag, end)
    print('RELEASE-STATE %s is %s. Its tag %s' % (a.tag, said, 'is at %s' % tag[:12] if tag else 'does not exist, or cannot be read'))
    return 0


STEPS = {'check': (check, 'RELEASE-CHECK'), 'publish': (publish_checked, 'RELEASE-PUBLISH'), 'state': (state, 'RELEASE-STATE')}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    sub = ap.add_subparsers(dest='step', required=True)
    for name in STEPS:
        s = sub.add_parser(name)
        s.add_argument('--repo', required=True)
        s.add_argument('--tag', required=True)
        if name != 'state':
            s.add_argument('--expect-sums', required=True)
            s.add_argument('--checked', required=True, type=Path, help='the folder `check` makes and `publish` reads')
        if name == 'check':
            s.add_argument('--words', required=True, type=Path)
        if name == 'publish':
            s.add_argument('--record', required=True, help='the sha256 of the record `check` printed')
    a = ap.parse_args(argv)
    step, says = STEPS[a.step]
    work = Path(tempfile.mkdtemp(prefix='release-publish-'))
    try:
        return step(a, work)
    except Refused as e:
        print('%s REFUSE: %s' % (says, e))
        return 1
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        print('%s ERROR: %s' % (says, e))
        return 2
    except KeyboardInterrupt:
        print('%s ERROR: stopped from outside' % says)
        return 2
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
