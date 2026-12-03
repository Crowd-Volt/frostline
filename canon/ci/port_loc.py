#!/usr/bin/env python3
"""PORT Python may only shrink (ROOT-RULING-no-dual-tax-1126 rule 1).

canon/ci/port_ledger.json records:
  port     each PORT file and its line count (newlines); the baseline is their sum
  retired  PORT files that are gone (kept so --since can count them at older commits)
  ops      every other non-test Python file under the scan roots (canon/stack/tools, canon/extensions and runtime), with
           why it is not PORT. canon/extensions holds no Python since `rn` moved into the Go front (#1729): its markers,
           observer source and examples are data, so a new Python file there is refused like anywhere else
  raises   the permitted growth: {"lines": N, "kind": "fix" | "security", "reason": "..."}; append only
  reclassified  a root ruling that a PORT file is not PORT: {"path": P, "lines": N, "reason": "..."}; append only.
           The file leaves "port" for "ops" in the same change, N is its recorded count, and the baseline drops by N

  python3 canon/ci/port_loc.py [--since REV]   PORT LOC, files left, and the change since REV (the weekly number)
  python3 canon/ci/port_loc.py --check         the gate pr_check runs
  python3 canon/ci/port_loc.py --fix           record shrunk and deleted files; never records a higher total
"""

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LEDGER = 'canon/ci/port_ledger.json'
SCAN_ROOTS = ('canon/stack/tools', 'canon/extensions', 'runtime')
FIX_CAP = 40        # root's addendum: a bug fix, parity step or seal blocker may add this much, net, per PR
FIX_COMMAND = 'python3 canon/ci/port_loc.py --fix'


def git(root, *args, check=True, data=None):
    result = subprocess.run(['git', '-C', str(root), *args], input=data, capture_output=True)
    if result.returncode:
        if not check:
            return None
        raise RuntimeError(f'git {args[0]}: {result.stderr.decode(errors="replace").strip()}')
    return result.stdout


def count(root, path):
    """The file's newline count, or None when the file is gone."""
    file = root / path
    return file.read_bytes().count(b'\n') if file.is_file() else None


def measure(root, ledger):
    return {path: count(root, path) for path in ledger['port']}


def load(root):
    return json.loads((root / LEDGER).read_text())


def is_test(path):
    parts = path.split('/')
    return 'tests' in parts[:-1] or parts[-1].startswith('test_')


def is_python(file):
    if file.suffix == '.py':
        return True
    if file.suffix:
        return False
    with file.open('rb') as handle:
        first = handle.readline(200)
    return first.startswith(b'#!') and b'python' in first


def python_files(root):
    """Non-test Python under the scan roots: tracked, plus new files git does not ignore."""
    listed = git(root, 'ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', *SCAN_ROOTS)
    for path in sorted(set(listed.decode().split('\0')) - {''}):
        file = root / path
        if not is_test(path) and not file.is_symlink() and file.is_file() and is_python(file):
            yield path


def base_ledger(root, base):
    """(commit, ledger or None) at the merge base with BASE: what this change is measured against."""
    merged = git(root, 'merge-base', 'HEAD', base, check=False)
    if merged is None:
        raise RuntimeError(f'no merge base with {base}; fetch it, or set FROSTLINE_CLI_QUALITY_BASE')
    commit = merged.decode().strip()
    text = git(root, 'show', f'{commit}:{LEDGER}', check=False)
    return commit, None if text is None else json.loads(text)


def growth_table(current, recorded):
    rows = [(current[path] - recorded[path], path) for path in recorded
            if current[path] is not None and current[path] > recorded[path]]
    return [f'  +{grew} {path} ({recorded[path]} -> {current[path]})' for grew, path in sorted(rows, reverse=True)]


def record_findings(root, ledger):
    """The tree against the ledger beside it."""
    recorded = ledger['port']
    current = measure(root, ledger)
    baseline = sum(recorded.values())
    total = sum(lines or 0 for lines in current.values())
    findings = []
    if total > baseline:
        findings.append(f'PORT LOC is {total}, above the baseline {baseline} (+{total - baseline}). '
                        'PORT files are frozen: put the feature in Go, or delete as many PORT lines. Growth:')
        findings += growth_table(current, recorded)
    stale = [path for path in sorted(recorded) if current[path] != recorded[path]]
    if stale and total <= baseline:
        findings.append(f'PORT LOC is {total}; lower the baseline from {baseline} in this change '
                        f'(run `{FIX_COMMAND}`), or write these numbers in {LEDGER}:')
        findings += [f'  {path}: delete it from "port" and add it to "retired" (was {recorded[path]})'
                     if current[path] is None else f'  {path}: {current[path]} (recorded {recorded[path]})'
                     for path in stale]
    listed = set(recorded) | set(ledger['ops'])
    for path in python_files(root):
        if path not in listed:
            findings.append(f'{path}: new Python file. New code goes in Go. A tool that will never be ported goes '
                            f'under "ops" in {LEDGER} with the reason; a piece split out of a PORT file goes under "port".')
    findings += [f'{path}: "ops" needs a reason' for path, reason in sorted(ledger['ops'].items()) if not reason.strip()]
    findings += [f'{path}: listed under "ops" but the file is gone; remove the entry'
                 for path in sorted(ledger['ops']) if not (root / path).is_file()]
    findings += [f'{path}: listed as both "port" and "ops"' for path in sorted(set(recorded) & set(ledger['ops']))]
    return findings


def base_findings(root, ledger, previous, cap=FIX_CAP):
    """The ledger against the one at the merge base: a change cannot just write itself a higher number."""
    def keys(entries):
        return Counter(json.dumps(entry, sort_keys=True) for entry in entries)

    findings = []
    if keys(previous.get('reclassified', [])) - keys(ledger.get('reclassified', [])):
        findings.append('"reclassified" is append only: an earlier entry was changed or removed')
    moved = {}
    for entry in (keys(ledger.get('reclassified', [])) - keys(previous.get('reclassified', []))).elements():
        entry = json.loads(entry)
        path = entry.get('path')
        if (path not in previous['port'] or entry.get('lines') != previous['port'][path] or path in ledger['port']
                or path not in ledger['ops'] or not str(entry.get('reason', '')).strip()):
            findings.append(f'bad "reclassified" entry {entry}: need a path that was in "port", its recorded "lines", '
                            'the path moved to "ops" in this change, and a reason')
        else:
            moved[path] = entry['lines']
    findings += [f'{path}: left "port" but the file still exists; a PORT file leaves the list only when it is deleted '
                 'or root reclassifies it ("reclassified")'
                 for path in sorted(set(previous['port']) - set(ledger['port']) - set(moved)) if (root / path).is_file()]
    forgotten = set(previous['port']) | set(previous['retired'])
    forgotten -= set(ledger['port']) | set(ledger['retired']) | set(moved)
    findings += [f'{path}: keep it under "retired"' for path in sorted(forgotten)]

    if keys(previous['raises']) - keys(ledger['raises']):
        findings.append('"raises" is append only: an earlier entry was changed or removed')
    added = [json.loads(key) for key in (keys(ledger['raises']) - keys(previous['raises'])).elements()]
    for entry in added:
        lines = entry.get('lines')
        if (entry.get('kind') not in ('fix', 'security') or type(lines) is not int or lines <= 0
                or not str(entry.get('reason', '')).strip()):
            findings.append(f'bad "raises" entry {entry}: need lines > 0, kind "fix" or "security", and a reason')
            return findings
    fixes = sum(entry['lines'] for entry in added if entry['kind'] == 'fix')
    if cap and fixes > cap:
        findings.append(f'new "fix" raises add {fixes} lines; the cap is {cap} net per change. Put it in Go or delete PORT lines.')
    before, after = sum(previous['port'].values()), sum(ledger['port'].values())
    permitted = sum(entry['lines'] for entry in added)
    if after - before > permitted:
        findings.append(f'the baseline rose from {before} to {after} (+{after - before}) with {permitted} lines of new "raises". '
                        f'Only a security fix, or a measured bug fix, parity step or seal blocker of at most {FIX_CAP} net '
                        'lines, may raise it. Growth:')
        findings += growth_table({path: ledger['port'].get(path) for path in previous['port']}, previous['port'])
        findings += [f'  +{lines} {path} (new in "port")' for path, lines in sorted(ledger['port'].items())
                     if path not in previous['port']]
    return findings


def check(root, base, cap=FIX_CAP):
    commit, previous = base_ledger(root, base)
    if not (root / LEDGER).is_file():
        if previous is not None:
            print(f'PORT ratchet FAIL: {LEDGER} was removed')
            return 1
        print('PORT ratchet: not applicable, this tree has no ledger')
        return 0
    ledger = load(root)
    findings = record_findings(root, ledger)
    if previous is not None:
        findings += base_findings(root, ledger, previous, cap)
    if findings:
        print('PORT ratchet FAIL')
        print('\n'.join(findings))
        return 1
    print(f'PORT ratchet PASS: PORT LOC {sum(ledger["port"].values())}, {len(ledger["port"])} files, base {commit[:10]}')
    return 0


def fix(root):
    ledger = load(root)
    current = measure(root, ledger)
    baseline = sum(ledger['port'].values())
    total = sum(lines or 0 for lines in current.values())
    if total > baseline:
        print(f'PORT LOC is {total}, above the baseline {baseline}; --fix never raises it. Growth:')
        print('\n'.join(growth_table(current, ledger['port'])))
        return 1
    ledger['retired'] = sorted(set(ledger['retired']) | {path for path, lines in current.items() if lines is None})
    ledger['port'] = {path: lines for path, lines in current.items() if lines is not None}
    (root / LEDGER).write_text(json.dumps(ledger, indent=1, sort_keys=True) + '\n')
    print(f'PORT baseline {baseline} -> {total}')
    return 0


def total_at(root, commit, paths):
    """(lines, files) of PATHS in COMMIT."""
    out = git(root, 'cat-file', '--batch', data=''.join(f'{commit}:{path}\n' for path in paths).encode())
    lines = files = at = 0
    while at < len(out):
        end = out.index(b'\n', at)
        header = out[at:end].split()
        at = end + 1
        if header[-1] == b'missing':
            continue
        size = int(header[2])
        lines += out[at:at + size].count(b'\n')
        files += 1
        at += size + 1
    return lines, files


def report(root, since):
    ledger = load(root)
    current = measure(root, ledger)
    total = sum(lines or 0 for lines in current.values())
    left = sum(lines is not None for lines in current.values())
    print(f'PORT LOC {total}, {left} files left')
    if since is None:
        return 0
    commit = git(root, 'rev-parse', '--verify', f'{since}^{{commit}}').decode().strip()
    paths = set(ledger['port']) | set(ledger['retired'])
    old = git(root, 'show', f'{commit}:{LEDGER}', check=False)
    if old is not None:
        paths |= set(json.loads(old)['port'])
    paths = sorted(paths)
    before, files = total_at(root, commit, paths)
    stat = git(root, 'diff', '--numstat', '--no-renames', commit, '--', *paths).decode()
    rows = [line.split('\t') for line in stat.splitlines()]
    added = sum(int(row[0]) for row in rows if row[0] != '-')
    deleted = sum(int(row[1]) for row in rows if row[1] != '-')
    print(f'since {commit[:10]}: {before} -> {total} ({total - before:+d}), files {files} -> {left}; '
          f'PORT Python lines deleted {deleted}, added {added}')
    return 0


def main(argv=None, root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--since', metavar='REV', help='also print the change since this commit')
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--fix', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.check:
            # FROSTLINE_PORT_RANGE: the base is a release's seal, not one change's merge base (the canary's check), so the sum of the
            # fix raises of every merge in between is not one change's: each was held to the cap by its own pr_check
            return check(root, os.environ.get('FROSTLINE_CLI_QUALITY_BASE') or 'origin/main', 0 if os.environ.get('FROSTLINE_PORT_RANGE') else FIX_CAP)
        if args.fix:
            return fix(root)
        return report(root, args.since)
    except RuntimeError as error:
        print(f'PORT ratchet CANNOT RUN: {error}')
        return 2


if __name__ == '__main__':
    sys.exit(main())
