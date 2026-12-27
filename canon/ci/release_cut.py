#!/usr/bin/env python3
"""release_cut.py: check a release of the public repository on the box, and upload it as an unsigned draft.

  release_cut.py --repo OWNER/NAME --tag vX.Y.Z --commit SHA --assets DIR --notes FILE --words FILE [--expect-sums DIGEST] [--go]

Run it as the release user (not root), from that user's own clean clone of SHA, with gh signed in as that user
(canon/ci/RELEASE.md: no agent starts, approves or publishes a release without the word of the person who owns it). DIR
holds what a release build of SHA wrote on the box, and nothing else: the kit, its one installer pinned to it, the sample
app, the Darling source tarball, CanvasKit's two files, SHA256SUMS listing each of them, and PROOF-RECEIPT.json, in which
the people who ran the checks of RELEASE.md's table say that they passed (release_proof.py). DIR is copied once into a fresh
0700 folder, and every check and the upload read that copy alone.

Without --go every check runs and nothing changes ("DRY RUN"). With --go (and --expect-sums, the dry run's SHA256SUMS
digest retyped) the staged files are uploaded to a DRAFT release on SHA, nothing signed, and GitHub's digest of each is
compared with the bytes checked. Signing and publishing are the release-sign workflow's (release_publish.py), which
checks the draft again from scratch. --go is locked while release_checks.LOCKED names a missing precondition, and also
unless FROSTLINE_RELEASE_GO_UNLOCKED=1.

The checks (release_checks.py has them): the tool runs under `python3 -I -B` (it re-executes itself so), not as root, with
none of the environment variables release_checks.FORBIDDEN_ENV names, and every tool it runs is /usr/bin's with an
allowlisted environment; REPO is the pinned repository (its numeric id, not a fork, public); the checkout's own git config
sets no fsmonitor, hooks path, http.*, include, alias or URL rewrite; SHA is on main as a fresh fetch has it; the checkout is
SHA with nothing changed, untracked or ignored, and no file marked skip-worktree or assume-unchanged; its release-key.pub is
main's; TAG is vX.Y.Z and neither the tag nor a release of it exists (only gh's exact Not Found counts as free);
the kit's number, which series-at.json at SHA claims, is the next one after the newest released; SHA256SUMS lists exactly the
six files of a release, each with its sha256, and its own sha256 is --expect-sums; the installer is SHA's install.sh with
the kit filled in, byte for byte, CanvasKit the build SHA pins, the sample SHA's files and the app SHA pins; the kit's
members are plain files, directories and hard links under ./, once each, its content digest recomputed equals
KIT-FILES.json's, its identity files all claim that number, and its claim and build record name SHA built clean; its core was
sealed with SHA's patches and pinned inputs, and its core check passed on these binaries against the newest release; the
source archive is the one the kit names, with every patch of the core and its source; the receipt names SHA and this
SHA256SUMS and says that every check passed (nothing here runs them again); the scrub gate finds no word in any file, the
notes or the title.

What the kit says of its own making (built clean from SHA, the core check) is the build machine's word: RELEASE.md, "What is
trusted".

Exit 0 = checked (and, with --go, uploaded as a draft and read back); 1 = refused (the line says why); 2 = gh failed. The
last line is `RELEASE-CUT ...`."""
import os
import sys

# Before any other import: a module planted beside this file (json.py, argparse.py, ...) must never shadow the stdlib, and
# no PYTHON* variable may change what runs. Isolated mode leaves the script's folder off sys.path.
if __name__ == '__main__' and not (sys.flags.isolated and sys.flags.dont_write_bytecode):
    os.execv('/usr/bin/python3', ['/usr/bin/python3', '-I', '-B', os.path.abspath(__file__), *sys.argv[1:]])

import argparse  # noqa: E402
import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402

sys.dont_write_bytecode = True   # the modules this loads leave no __pycache__: a second run's checkout stays clean
HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location('release_checks', HERE / 'release_checks.py')
assert _spec is not None and _spec.loader is not None
C = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(C)
Refused = C.Refused
ROOT = C.ROOT
UNLOCK = 'FROSTLINE_RELEASE_GO_UNLOCKED'
# the checkout's own config may not set these (case-insensitive): each runs code or sends git elsewhere
LOCAL_CONFIG_REFUSED = re.compile(r'core\.fsmonitor|core\.hookspath|http\..*|include\..*|includeif\..*|alias\..*|url\..*')


def not_root() -> None:
    if os.geteuid() == 0:
        raise Refused('run this as the release user, not root (canon/ci/RELEASE.md: the user owns the checkout and signs in gh)')


def local_config() -> None:
    """the checkout's local and worktree config, read before git runs anything that would act on it"""
    p = C.run(C.GIT, '-C', str(ROOT), 'config', '--list', '--show-scope', '--name-only')
    if p.returncode:
        raise Refused("this checkout's git config cannot be read: %s" % C.err(p)[-200:])
    bad = sorted({name for scope, _, name in (line.partition('\t') for line in p.stdout.decode(errors='replace').splitlines())
                  if scope in ('local', 'worktree') and LOCAL_CONFIG_REFUSED.fullmatch(name.lower())})
    if bad:
        raise Refused("this checkout's git config sets %s: remove it (release from a fresh clone)" % ', '.join(bad))


def checkout_is(commit: str) -> None:
    """the code running this is COMMIT's, with nothing changed, untracked or ignored, and no index flag hiding a change"""
    p = C.run(C.GIT, '-C', str(ROOT), 'status', '--porcelain', '--untracked-files=all', '--ignored')
    if p.returncode or p.stdout.strip():
        raise Refused('this checkout is not clean (git status --porcelain --untracked-files=all --ignored): release from a '
                      'fresh clone of %s' % commit[:12])
    flags = C.run(C.GIT, '-C', str(ROOT), 'ls-files', '-v')
    hidden = [line[2:] for line in flags.stdout.decode(errors='replace').splitlines() if not line.startswith('H ')]
    if flags.returncode or hidden:
        raise Refused('this checkout marks files skip-worktree or assume-unchanged (git ls-files -v: %s)'
                      % (', '.join(hidden[:3]) or C.err(flags)[-120:]))
    head = C.run(C.GIT, '-C', str(ROOT), 'rev-parse', '--verify', 'HEAD^{commit}')
    if head.returncode or head.stdout.decode().strip() != commit:
        raise Refused('this checkout is at %s, not %s' % (head.stdout.decode().strip()[:12] or '?', commit[:12]))


def upload(repo: str, tag: str, commit: str, assets: Path, rows: dict, sums: bytes, notes: Path, title: str) -> int:
    """the staged files as a draft on COMMIT, unsigned, read back. It is no pre-release: GitHub never shows one as the latest."""
    C.tag_ref_free(repo, tag)   # again, right before the draft: a tag pushed meanwhile stops it
    expected = dict(rows, **{C.SUMS: hashlib.sha256(sums).hexdigest(), C.RECEIPT: C.sha256(assets / C.RECEIPT)})
    files = [str(assets / n) for n in sorted(expected)]
    if C.run(C.GH, 'release', 'create', tag, '-R', repo, '--draft', '--target', commit, '--title', title,
             '--notes-file', str(notes), *files).returncode:
        print('RELEASE-CUT ERROR: gh could not make the draft %s (nothing is tagged or signed)' % tag)
        return 2
    wrong = C.read_back_soon(repo, tag, commit, expected, draft=True)
    if wrong:
        print('RELEASE-CUT FAIL: the draft %s is not what was checked (%s): delete it (gh release delete %s -R %s)'
              % (tag, '; '.join(wrong), tag, repo))
        return 1
    print('RELEASE-CUT DRAFT %s at %s, %d files, unsigned; SHA256SUMS %s. Next: the release-sign workflow with tag %s and '
          'that digest' % (tag, commit[:12], len(expected), expected[C.SUMS], tag))
    return 0


def cut(a: argparse.Namespace, work: Path) -> int:
    if a.go and (C.LOCKED or os.environ.get(UNLOCK) != '1'):
        raise Refused('--go is locked: %s; and it needs %s=1. Run without --go for a dry run'
                      % (C.LOCKED or 'nothing missing', UNLOCK))
    if a.go and a.expect_sums is None:
        raise Refused('--go needs --expect-sums DIGEST: the sha256 of SHA256SUMS, retyped from the dry run')
    if a.expect_sums is not None and not C.DIGEST_RE.fullmatch(a.expect_sums):
        raise Refused('--expect-sums is a sha256 in lowercase hex')
    not_root()
    C.forbidden_env()
    C.tools(C.GIT, C.GH, C.OPENSSL, C.PYTHON)
    C.pinned_repo(a.repo)
    release = C.release_of(a.tag)
    title = 'Frostline %s (alpha)' % release
    local_config()
    C.on_main(a.repo, a.commit)
    checkout_is(a.commit)
    C.tag_ref_free(a.repo, a.tag)
    C.no_release(a.repo, a.tag)
    last = C.newest_kit(a.repo)
    number = C.kit_number(a.commit, last['release'])
    assets = C.stage(a.assets, work, allow=(C.RECEIPT,))
    notes = work / 'NOTES.md'
    notes.write_bytes(C.read_regular(a.notes))
    rows, sums = C.check_assets(assets, number, last, a.commit, a.expect_sums, work, receipt=a.go or (assets / C.RECEIPT).exists())
    extra = [assets / C.RECEIPT] if (assets / C.RECEIPT).exists() else []
    C.scrub([*(assets / n for n in sorted(rows)), assets / C.SUMS, *extra], notes.read_bytes(), title, a.words, work, a.repo)
    if not a.go:
        print('RELEASE-CUT DRY RUN %s, kit %s, at %s: every check passed%s; SHA256SUMS %s; --go --expect-sums with that digest '
              'uploads %d files as an unsigned draft' % (a.tag, number, a.commit[:12], '' if extra else ' but the proof receipt (none yet)',
                                                         hashlib.sha256(sums).hexdigest(), len(rows) + 1 + len(extra)))
        return 0
    return upload(a.repo, a.tag, a.commit, assets, rows, sums, notes, title)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('--repo', required=True, help='the public repository, OWNER/NAME')
    ap.add_argument('--tag', required=True)
    ap.add_argument('--commit', required=True)
    ap.add_argument('--assets', required=True, type=Path)
    ap.add_argument('--notes', required=True, type=Path)
    ap.add_argument('--words', required=True, type=Path, help='the private scrub word list')
    ap.add_argument('--expect-sums', help='the sha256 of SHA256SUMS the dry run printed, retyped (required with --go)')
    ap.add_argument('--go', action='store_true', help='upload the unsigned draft (without it: every check, nothing changed)')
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
