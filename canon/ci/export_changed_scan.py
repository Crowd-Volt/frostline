#!/usr/bin/env python3
"""The public export's own secret scan over the files a change touches, for pr_check (ESCAPES 12-13: A#2893 added a seventh
copy of a reviewed fixture key header; the bare-header review counts them per file, so only the release export saw it).

export_changed_scan.py [PATH...]   with no PATH, the files that differ from the merge base with origin/main (pr_check's own list).
export_changed_scan.py --install-scanners   fill this user's cache with the pinned scanners and print its folder (runner set-up).

Each changed file the export would publish (canon/ci/export/WHITELIST) is copied out of the work tree and put through the
export's own transform (canon/valtools/common/scrub-words.json: drops, path and text rewrites), then read as the release export
reads it, gzip members and encoded fields included: the scrub words, own_scan, and the pinned gitleaks and trufflehog (12-17: four
test values that passed every check stopped the public history export, two of them found only by those scanners). A finding passes
only as the export lets it: a scrub word by the word list's allows, a secret by its value hash in canon/ci/export/FINDINGS-REVIEWED,
an embedded key by the word list's key_material, an address by EMAILS-REVIEWED. Stale review lines are the export's to judge (it
sees every file). The scanners are the pinned builds: from $FROSTLINE_EXPORT_SCANNERS when set, else a per-user cache that the
first run fills (export.py's install_scanners: the pinned download, checked by sha256). Where they cannot be had the scan says so
and the rest still runs, except on a check runner (FROSTLINE_PR_CHECK_ON_RUNNER), where that fails the scan: the runners are set
up with them (canon/ci/pr_check.py "Runner set-up"), so a runner without them is a broken runner, not a pass. Prints one line per finding, never the matched text.

The public tree on its own (an export, or a public clone without its ops side) has no word list and no EMAILS-REVIEWED. There
the files are already exported, so the transform and the scrub words are skipped, and so is the address rule (its reviewed list
is private); gitleaks, trufflehog and the rest of own_scan still run, judged by the public FINDINGS-REVIEWED. A
tree that should hold the private inputs and lacks them is a FAIL, never "public": one with a private suites section or
canon/ci/suites.ops.json, one with an ops git dir set (FROSTLINE_OPS_GIT_DIR or fl.opsGitDir, set by canon/valtools/fl_wt), or a
check runner.

Exit 0: every part ran and found nothing. 1: a finding, or the scan cannot judge (FAIL). 3 (PARTIAL): no finding, but a part did
not run (the public tree's private half, or a scanner that could not be had off a runner); pr_check never reports that as a plain
PASS."""

import hashlib
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
WORDS = 'canon/valtools/common/scrub-words.json'
EMAILS = 'canon/ci/export/EMAILS-REVIEWED'
PARTIAL = 3


def private_expected(repo):
    """-> the reason REPO must hold the export's private inputs, or None for the public tree on its own"""
    if os.environ.get('FROSTLINE_PR_CHECK_ON_RUNNER'):
        return 'a check runner'
    ci = Path(repo) / 'canon/ci'
    if (ci / 'suites.ops.json').exists():
        return 'canon/ci/suites.ops.json is here'
    try:
        if 'private' in json.loads((ci / 'suites.json').read_text()):
            return 'canon/ci/suites.json has a private section'
    except (OSError, ValueError):
        return 'canon/ci/suites.json is unreadable'
    if os.environ.get('FROSTLINE_OPS_GIT_DIR'):
        return 'FROSTLINE_OPS_GIT_DIR is set'
    # a caller's GIT_DIR or GIT_CONFIG_* must not hide this checkout's own setting
    r = subprocess.run(['git', '-C', str(repo), 'config', '--get', 'fl.opsGitDir'], capture_output=True, text=True,
                       env={k: v for k, v in os.environ.items() if not k.startswith('GIT_')})
    if r.returncode == 0 and r.stdout.strip():
        return 'this checkout has an ops git dir (fl.opsGitDir)'
    return None


def export_module():
    spec = importlib.util.spec_from_file_location('export_for_changed_scan', HERE / 'export.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def tracked(repo):
    r = subprocess.run(['git', '-C', str(repo), 'ls-files', '-z'], capture_output=True)
    return frozenset(p for p in r.stdout.decode('utf-8', 'surrogateescape').split('\0') if p) if r.returncode == 0 else frozenset()


def findings(repo, paths, X=None, scanners=None, notrun=None, public=False):
    """-> [{path, line, rule, sha256}] the export would refuse among PATHS (repo-relative) as they are in REPO's work tree. SCANNERS
    is the folder of the pinned gitleaks and trufflehog (else PATH); the name of each one that could not run is added to NOTRUN.
    PUBLIC: the public tree on its own (no word list): no transform, no scrub words, no address rule; every changed file is
    published unless a WHITELIST says otherwise."""
    X = X or export_module()
    repo = Path(repo)
    whitelist = repo / X.WHITELIST_PATH
    rules = X.parse_whitelist(whitelist.read_text()) if whitelist.is_file() or not public else None
    rows = []
    for p in sorted(set(paths)):
        f = repo / p
        if f.is_symlink() or not f.is_file():
            continue   # gone, or a link the export refuses on its own (check_paths)
        rows.append(('100755' if os.stat(f).st_mode & stat.S_IXUSR else '100644', 'blob', '', p))
    selected = X.select(rows, rules)[0] if rules is not None else rows
    if not selected:
        return []
    spec = None if public else X.load_spec(str(repo / WORDS))
    reviewed = X.load_reviewed((repo / X.FINDINGS_PATH).read_text())
    with tempfile.TemporaryDirectory(prefix='export-changed-') as scratch:
        out = Path(scratch) / 'out'
        for _, _, _, p in selected:
            dest = out / p
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(repo / p, dest)
        if public:
            scan = X.with_gunzip(X.walk(out))
            found = []
        else:
            X.transform(out, selected, {}, spec, tracked(repo))   # its stale-rule findings judge the whole export, not this part
            scan = X.with_gunzip(X.walk(out))
            found = [{'path': f['path'], 'line': '?', 'rule': 'scrub-' + '+'.join(sorted(f.get('kinds') or {'name': 1})),
                      'sha256': '-'} for f in X.check_scrub(X.with_decoded(scan), str(repo / WORDS), spec)['findings']]
        for name, run in (('gitleaks', X.run_gitleaks), ('trufflehog', X.run_trufflehog)):
            binary, _why = X.find_scanner(name, scanners)
            got, _err = run(binary, out, scratch) if binary else (None, None)
            if got is None:
                if notrun is not None:
                    notrun.append(name)
                continue
            found += [f for f in got if (name, f['rule'], f['sha256']) not in reviewed]
    for f in X.own_scan(scan, X.load_emails(None if public else str(repo / EMAILS))):
        if public and f['rule'] == 'email-not-reviewed':
            continue   # the reviewed addresses are private: the release export judges them
        if f['rule'] == 'embedded-key' and not public:
            if (f['path'], f['sha256']) not in spec.key_material:
                found.append(f)
        elif f['rule'] == 'embedded-key':   # the public tree: key_material is private; FINDINGS-REVIEWED may review one
            if ('own', 'embedded-key', f['sha256']) not in reviewed:
                found.append(f)
        elif ('own', f['rule'], f['sha256']) not in reviewed:
            found.append(f)
    return found


def scanners_dir(X):
    """The folder of the pinned gitleaks and trufflehog: $FROSTLINE_EXPORT_SCANNERS, else the user's cache for these pins, filled
    on first use (into a scratch folder renamed into place, so two checks at once never see half an install). None when they
    cannot be had (no network): the caller names them as not run."""
    given = os.environ.get('FROSTLINE_EXPORT_SCANNERS')
    if given:
        return given
    pins = hashlib.sha256((HERE / 'export' / 'SCANNERS.json').read_bytes()).hexdigest()[:12]
    cache = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'frostline-export-scanners' / pins
    if all(X.find_scanner(n, cache)[0] for n in ('gitleaks', 'trufflehog')):
        return str(cache)
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache.parent, prefix='.install-') as scratch:
            X.install_scanners(Path(scratch) / 'bin')
            shutil.rmtree(cache, ignore_errors=True)
            os.replace(Path(scratch) / 'bin', cache)
    except (X.Refuse, OSError, ValueError) as e:   # URLError is an OSError
        print('EXPORT SCAN note: the pinned scanners could not be installed (%s)' % str(e)[:160])
        return None
    return str(cache)


def line(f):
    return '%s:%s %s sha256 %s' % (f['path'], f.get('line', '?'), f['rule'], f['sha256'])


def changed(repo):
    """The paths pr_check compares (its changed_paths), or None."""
    spec = importlib.util.spec_from_file_location('pr_check_for_changed_scan', HERE / 'pr_check.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.changed_paths()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv == ['--install-scanners']:
        where = scanners_dir(export_module())
        print(where or 'EXPORT SCAN FAIL: the pinned scanners could not be installed')
        return 0 if where else 1
    if not (REPO / 'canon/ci/export/FINDINGS-REVIEWED').is_file():
        print('EXPORT SCAN FAIL: canon/ci/export/FINDINGS-REVIEWED is not in this tree: nothing can judge a finding')
        return 1
    private = [p for p in (WORDS, EMAILS) if not (REPO / p).is_file()]
    public = bool(private)
    if public:
        why = private_expected(REPO)
        if why:   # a checkout whose ops half did not lay in is not the public tree
            print('EXPORT SCAN FAIL: %s missing, but this tree should hold them (%s); run python3 canon/valtools/fl_wt/fl_wt.py '
                  'check, or lay the ops files in' % (', '.join(private), why))
            return 1
    elif not (REPO / 'canon/ci/export/WHITELIST').is_file():
        print('EXPORT SCAN FAIL: canon/ci/export/WHITELIST is not in this tree')
        return 1
    paths = argv or changed(REPO)
    if paths is None:
        print('EXPORT SCAN FAIL: git cannot say what changed')
        return 1
    X = export_module()
    notrun = ['the scrub words and the address rule (the public tree: their lists are private)'] if public else []
    try:
        found = findings(REPO, paths, X, scanners_dir(X), notrun, public)
    except X.Refuse as e:
        print('EXPORT SCAN FAIL: %s' % e)
        return 1
    for f in found:
        print('EXPORT SCAN FINDING ' + line(f))
    if found:
        print('EXPORT SCAN FAIL %d finding(s) the public export would refuse: change the file, or review each in %s '
              '(`TOOL RULE SHA256 why`; an embedded key goes in %s key_material; a scrub word: use a reviewed example value)'
              % (len(found), X.FINDINGS_PATH, WORDS))
        return 1
    scanners = [n for n in notrun if n in ('gitleaks', 'trufflehog')]
    if scanners and os.environ.get('FROSTLINE_PR_CHECK_ON_RUNNER'):
        print('EXPORT SCAN FAIL: %s not run on this check runner; set it up with '
              'python3 canon/ci/export_changed_scan.py --install-scanners' % ' and '.join(scanners))
        return 1
    if scanners:
        print('EXPORT SCAN note: %s not run here (python3 canon/ci/export.py --install-scanners DIR, then '
              'FROSTLINE_EXPORT_SCANNERS=DIR); the release export runs them' % ' and '.join(scanners))
    if notrun:
        print('EXPORT SCAN PARTIAL %d changed path(s) read; not run: %s' % (len(set(paths)), '; '.join(notrun)))
        return PARTIAL
    print('EXPORT SCAN PASS %d changed path(s) read' % len(set(paths)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
