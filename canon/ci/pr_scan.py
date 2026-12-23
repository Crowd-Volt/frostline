#!/usr/bin/env python3
"""pr_scan.py: the private-name and secret scan of one pull request (.github/workflows/pr-scan.yml). Any finding fails it.

  pr_scan.py --base SHA --head SHA --tools DIR [--scanners FILE] [--gitleaks-config FILE] [--scrub FILE --words FILE]
             [--text FILE] [--no-words-why TEXT]

It scans what the pull request adds, base..head (from their merge base):
  1. gitleaks over the commits (rules: --gitleaks-config, the base commit's .gitleaks.toml);
  2. trufflehog over the same commits, every result counted (--no-verification: no found value is sent anywhere to check it);
  3. the scrub word list (canon/ci/scrub_check.py --gate --redact) over the lines the range adds to each text file (a
     binary file is scanned whole), the commits' messages, and --text (the pull request's title and body). Lines the base
     already had are not the pull request's to answer for. --own-repo OWNER/NAME masks this repository's own path (its
     owner and name joined by a slash, any case) before the scan: the path is public wherever the repository is. The list is private; the workflow
     gives it from a repository secret. Without one (--no-words-why says why: a fork's pull request gets no secrets) this step
     is skipped and says so; the two secret scanners still run.
gitleaks and trufflehog are the builds canon/ci/export/SCANNERS.json pins (version, tarball sha256 and binary sha256 for this
platform): a download whose digest differs is refused. Nothing a scanner found is printed: gitleaks redacts, trufflehog's
results are printed as detector, file, line and commit only, and the scrub gate prints kinds and counts.

Exit 0 = nothing found, 1 = a finding, 2 = could not run. The last line is `PR-SCAN PASS|FAIL|CANNOT RUN ...`."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import re
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

GIT = '/usr/bin/git'
TRUFFLEHOG_FOUND = 183   # trufflehog --fail's exit when it found something


class CannotRun(Exception):
    pass


def git(*args: str, data: bytes | None = None) -> bytes:
    return subprocess.run([GIT, *args], input=data, capture_output=True, check=True, timeout=600).stdout


def plat() -> str:
    machine = platform.machine()
    return {'aarch64': 'linux-aarch64', 'arm64': 'linux-aarch64', 'x86_64': 'linux-x86_64', 'amd64': 'linux-x86_64'}.get(machine, machine)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pinned_binary(name: str, pins: dict, tarball: bytes, where: Path) -> Path:
    """the scanner NAME from TARBALL, written to WHERE/NAME, when the tarball and the binary are the ones PINS names"""
    key = plat()
    want_tar, want_bin = pins['tarball_sha256'].get(key), pins['binary_sha256'].get(key)
    if not want_tar or not want_bin:
        raise CannotRun('%s has no pin for %s' % (name, key))
    if sha256(tarball) != want_tar:
        raise CannotRun('%s %s: the tarball is not the pinned one (sha256 %s, pin %s)' % (name, pins['version'], sha256(tarball)[:16], want_tar[:16]))
    with tarfile.open(fileobj=io.BytesIO(tarball), mode='r:gz') as t:
        member = next((m for m in t.getmembers() if m.isfile() and m.name.rsplit('/', 1)[-1] == name), None)
        if member is None:
            raise CannotRun('%s: no %s in the pinned tarball' % (name, name))
        f = t.extractfile(member)
        assert f is not None
        binary = f.read()
    if sha256(binary) != want_bin:
        raise CannotRun('%s %s: the binary is not the pinned one' % (name, pins['version']))
    out = where / name
    out.write_bytes(binary)
    out.chmod(0o755)
    return out


def fetch(url: str) -> bytes:
    if not url.startswith('https://github.com/'):
        raise CannotRun('a scanner download must come from github.com releases: %s' % url)
    with urllib.request.urlopen(url, timeout=120) as r:   # noqa: S310 - https only, checked by sha256 before use
        return r.read()


def tools(scanners: Path, where: Path) -> dict[str, Path]:
    pins = json.loads(scanners.read_text())
    where.mkdir(parents=True, exist_ok=True)
    out = {}
    for name in ('gitleaks', 'trufflehog'):
        p = pins[name]
        out[name] = pinned_binary(name, p, fetch(p['url'][plat()]), where)
        print('PR-SCAN tool %s %s (pinned binary sha256 %s)' % (name, p['version'], p['binary_sha256'][plat()][:16]), flush=True)
    return out


def trufflehog_findings(stdout: str) -> list[str]:
    """one line per result: detector, file, line and commit, never the value it found"""
    rows = []
    for line in stdout.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict) or 'DetectorName' not in r:
            continue
        g = ((r.get('SourceMetadata') or {}).get('Data') or {}).get('Git') or {}
        rows.append('%s in %s line %s (commit %s)' % (r.get('DetectorName'), g.get('file', '?'), g.get('line', '?'), str(g.get('commit', '?'))[:12]))
    return rows


def run_gitleaks(binary: Path, config: Path | None, span: str) -> bool:
    cmd = [str(binary), 'git', '--redact', '--no-banner', '--verbose', '--log-opts=' + span, '.']
    if config is not None:
        cmd[2:2] = ['--config', str(config)]
    rc = subprocess.run(cmd, timeout=900, check=False).returncode
    if rc not in (0, 1):
        raise CannotRun('gitleaks exited %d' % rc)
    print('PR-SCAN gitleaks %s' % ('FAIL: a secret in the commits above (values redacted)' if rc else 'PASS'), flush=True)
    return rc == 1


def run_trufflehog(binary: Path, since: str, head: str) -> bool:
    cmd = [str(binary), 'git', 'file://' + os.getcwd(), '--since-commit', since, '--branch', head, '--no-update',
           '--no-verification', '--json', '--fail']
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=900, check=False)
    rows = trufflehog_findings(p.stdout)
    if p.returncode not in (0, TRUFFLEHOG_FOUND):
        raise CannotRun('trufflehog exited %d: %s' % (p.returncode, p.stderr.strip()[-300:]))
    for row in rows:
        print('  trufflehog: ' + row)
    found = p.returncode == TRUFFLEHOG_FOUND or bool(rows)
    print('PR-SCAN trufflehog %s' % ('FAIL: %d results (values not printed)' % len(rows) if found else 'PASS'), flush=True)
    return found


def added_lines(since: str, head: str, name: str) -> bytes | None:
    """the lines the range adds to NAME, one per line, or None for a binary file (git shows no lines for it)"""
    out = git('diff', '--no-renames', '--no-color', '--no-ext-diff', '--unified=0', since, head, '--', name)
    lines, binary = [], False
    for line in out.split(b'\n'):
        if line.startswith(b'Binary files ') or line.startswith(b'GIT binary patch'):
            binary = True
        elif line.startswith(b'+') and not line.startswith(b'+++ '):
            lines.append(line[1:])
    return None if binary else b'\n'.join(lines) + b'\n'


def own_repo_mask(own_repo: str | None):
    """a function that blanks OWNER/NAME (any case) in bytes, or one that changes nothing"""
    if not own_repo:
        return lambda data: data
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', own_repo):
        raise CannotRun('--own-repo %r is not OWNER/NAME' % own_repo)
    rx = re.compile(re.escape(own_repo.encode()), re.IGNORECASE)
    return lambda data: rx.sub(b'OWNER/REPO', data)


def changed_tar(since: str, head: str, out: Path, text: Path | None, own_repo: str | None = None) -> int:
    """a tar of what the range brings: the lines it adds to each text file (a binary file whole, as the head holds it), the
    commits' messages, and TEXT, with this repository's own OWNER/NAME masked"""
    names = [n for n in git('diff', '--name-only', '--no-renames', '--diff-filter=d', '-z', since, head).decode('utf-8', 'surrogateescape').split('\0') if n]
    log = git('log', '--format=%B%n', since + '..' + head)   # messages only: authors are the published identities (public_guard)
    mask = own_repo_mask(own_repo)
    n = 0
    with tarfile.open(out, 'w') as t:
        def add(name: str, data: bytes) -> None:
            data = mask(data)
            info = tarfile.TarInfo('./' + name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        batch = git('cat-file', '--batch', data=''.join('%s:%s\n' % (head, name) for name in names).encode('utf-8', 'surrogateescape'))
        view = memoryview(batch)
        pos = 0
        for name in names:
            end = batch.index(b'\n', pos)
            header = bytes(view[pos:end]).split()
            pos = end + 1
            if len(header) < 3 or header[1] != b'blob':   # a submodule or a missing object: no bytes to read
                continue
            size = int(header[2])
            added = added_lines(since, head, name)
            add(name, bytes(view[pos:pos + size]) if added is None else added)
            pos += size + 1
            n += 1
        add('.pr-scan/COMMITS.txt', log)
        if text is not None:
            add('.pr-scan/PULL-REQUEST.txt', text.read_bytes())
    return n


def run_scrub(scrub: Path, words: Path, since: str, head: str, work: Path, text: Path | None, own_repo: str | None = None) -> bool:
    tar = work / 'pr-scan-changes.tar'
    n = changed_tar(since, head, tar, text, own_repo)
    p = subprocess.run([sys.executable, '-B', '-I', str(scrub), '--gate', '--redact', '--kit', str(tar), '--words', str(words), '--top', '50'],
                       capture_output=True, text=True, timeout=1800, check=False)
    print(p.stdout.rstrip())
    if p.returncode not in (0, 1):
        raise CannotRun('the scrub gate could not run: %s' % (p.stderr.strip().splitlines() or ['exit %d' % p.returncode])[-1][:300])
    print('PR-SCAN scrub %s (%d changed files, commit messages%s)' % ('FAIL: a word of the private list' if p.returncode else 'PASS', n,
                                                                      ', pull request text' if text else ''), flush=True)
    return p.returncode == 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--base', required=True)
    ap.add_argument('--head', required=True)
    ap.add_argument('--tools', required=True, type=Path, help='a folder for the pinned scanner binaries')
    ap.add_argument('--scanners', type=Path, default=Path(__file__).resolve().parent / 'export/SCANNERS.json')
    ap.add_argument('--gitleaks-config', type=Path)
    ap.add_argument('--scrub', type=Path, default=Path(__file__).resolve().parent / 'scrub_check.py')
    ap.add_argument('--words', type=Path)
    ap.add_argument('--no-words-why', default='')
    ap.add_argument('--text', type=Path)
    ap.add_argument('--own-repo', help='this repository as OWNER/NAME: masked before the scrub (it is public wherever the repository is)')
    a = ap.parse_args(argv)
    try:
        since = git('merge-base', a.base, a.head).decode().strip()
        print('PR-SCAN range %s..%s' % (since[:12], a.head[:12]), flush=True)
        found = []
        bins = tools(a.scanners, a.tools)
        if run_gitleaks(bins['gitleaks'], a.gitleaks_config, since + '..' + a.head):
            found.append('gitleaks')
        if run_trufflehog(bins['trufflehog'], since, a.head):
            found.append('trufflehog')
        if a.words is not None and a.words.is_file() and a.words.stat().st_size:
            if run_scrub(a.scrub, a.words, since, a.head, a.tools, a.text, a.own_repo):
                found.append('scrub')
        elif a.no_words_why:
            print('PR-SCAN scrub SKIPPED: %s' % a.no_words_why, flush=True)
        else:
            raise CannotRun('no word list (--words): the scrub step cannot run')
    except CannotRun as e:
        print('PR-SCAN CANNOT RUN: %s' % e, flush=True)
        return 2
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as e:
        print('PR-SCAN CANNOT RUN: %s: %s' % (type(e).__name__, str(e)[:300]), flush=True)
        return 2
    if found:
        print('PR-SCAN FAIL %s: take it out of the branch history (and rotate a real secret); a false positive in gitleaks takes a '
              'gitleaks:allow comment or a commented .gitleaks.toml entry' % ', '.join(found), flush=True)
        return 1
    print('PR-SCAN PASS gitleaks, trufflehog%s' % (', scrub' if a.words is not None and a.words.is_file() else ''), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
