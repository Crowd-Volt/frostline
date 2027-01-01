#!/usr/bin/env python3
"""One report from the shards of an XCTest suite: report.py RESULTS... --out DIR

RESULTS are folders with the results of the shards, at any depth: the artifacts of the jobs that ran `frostline test xctest --shard I/N`. It
needs no Frostline and no device, so the last job of a matrix runs it on any runner.

It writes DIR/junit.xml, DIR/summary.json (which --timings takes the next time) and DIR/summary.md. Exit 0: every shard of every suite is
there, and all are good. Exit 1: a test failed, a shard is missing, or the shards are not parts of one plan (other products, another N, other
timings). A shard whose job was started once more counts by its last attempt, and the report says so. Two jobs with the same shard are a
failure: one of them would hide the other (a matrix over two iOS versions, say, needs a report for each).

Each shard shares the suite out for itself, with no server between them, so this is the place where it is checked that together they were the
whole of it."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, NoReturn
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from failures import Checkout, md_text  # noqa: E402

MAX_FILE = 64 << 20
COUNTS = ('run', 'passed', 'failed', 'skipped', 'crashed', 'expected_failure', 'flaky')
SHOWN = 50   # failed tests named in summary.md; the JUnit file has them all


def stop(message: str) -> NoReturn:
    print('report: ' + message, file=sys.stderr)
    raise SystemExit(2)


def read(file: Path) -> bytes | None:
    if file.is_symlink() or not file.is_file() or file.stat().st_size > MAX_FILE:
        return None
    return file.read_bytes()


def shards_in(folders: list[Path]) -> list[dict[str, Any]]:
    """every summary.json below the folders that a shard wrote, with the file it came from"""
    found = []
    for folder in folders:
        if not folder.is_dir():
            stop('%s is not a folder' % folder)
        for file in sorted(folder.rglob('summary.json')):
            data = read(file)
            try:
                summary = json.loads(data or b'')
            except ValueError:
                continue
            if isinstance(summary, dict) and summary.get('cmd') == 'test xctest' and isinstance(summary.get('shard'), dict):
                found.append(dict(summary, file=file, job=job_of(file, folder)))
    return found


def job_of(file: Path, folder: Path) -> dict[str, Any]:
    """the shard.json (run.sh) of the job that wrote file, {} when the action did not run it"""
    for above in file.relative_to(folder).parents:
        try:
            job = json.loads(read(folder / above / 'shard.json') or b'')
        except ValueError:
            continue
        return job if isinstance(job, dict) else {}
    return {}


def jobs_in(folders: list[Path]) -> list[dict[str, Any]]:
    """what the action wrote beside a shard's results (run.sh): the targets it was to run, and how it ended"""
    out = []
    for folder in folders:
        for file in sorted(folder.rglob('shard.json')):
            try:
                job = json.loads(read(file) or b'')
            except ValueError:
                continue
            if isinstance(job, dict) and isinstance(job.get('targets'), list):
                out.append(job)
    return out


def join(target: str, runs: list[dict[str, Any]]) -> dict[str, Any]:
    """one suite from its shards"""
    problems: list[str] = []
    notes: list[str] = []
    if not runs:   # every job was to run it, and none has results of it
        return {'cmd': 'test xctest', 'target': target, 'ok': False, 'exit': 1, 'shards': 0, 'missing_shards': [], 'problems': ['no shard has results of it'],
                'notes': notes, 'doubled': [], 'no_result': [], **dict.fromkeys(COUNTS, 0), 'seconds': 0.0, 'machine_seconds': 0.0, 'files': [], 'of': {}, 'tests': []}
    last: dict[int, dict[str, Any]] = {}
    for run in sorted(runs, key=lambda r: (r['job'].get('attempt') or 0, str(r.get('began')))):
        index, before = run['shard']['index'], last.get(run['shard']['index'])
        if before is not None:
            job, was = run['job'], before['job']
            if job.get('job') is not None and job.get('job') == was.get('job') and job.get('attempt') != was.get('attempt'):
                notes.append('the job of shard %d ran more than once: its last attempt counts' % index)
            else:
                problems.append('two runs have results of shard %d, and one would hide the other: give each set of shards a report of its own' % index)
        last[index] = run
    shards = [last[i] for i in sorted(last)]
    count = max(s['shard']['count'] for s in shards)
    if len({(s['shard']['plan'], s['shard']['count']) for s in shards}) != 1:
        problems.append('the shards are not parts of one plan: they had other test products, another number of shards or other timings, so '
                        'tests may be missing or have run twice')
    missing = [i for i in range(1, count + 1) if i not in last]
    if missing:
        problems.append('no results of shard %s of %d: its tests did not run, or its job left no results' % (', '.join(map(str, missing)), count))
    tests: list[dict[str, Any]] = []
    owner: dict[str, int] = {}
    doubled: list[str] = []
    for s in shards:
        for t in s.get('tests') or []:
            name = '%s/%s' % (t['class'].rsplit('.', 1)[-1], t['name'])
            if owner.setdefault(name, s['shard']['index']) != s['shard']['index'] and name not in doubled:
                doubled.append(name)
            tests.append(dict(t, shard=s['shard']['index']))
    if doubled:
        notes.append('%d tests ran in more than one shard: %s' % (len(doubled), ', '.join(doubled[:10])))
    for s in shards:
        if not s.get('ok'):
            problems.append('shard %d: %s' % (s['shard']['index'], s.get('message') or 'it did not pass'))
        for p in s.get('repeated') or []:
            notes.append('shard %d ran part %s once more: it had ended without results (%s)' % (s['shard']['index'], p.get('part'), p.get('message')))
    return {'cmd': 'test xctest', 'target': target, 'ok': not problems, 'exit': 1 if problems else 0, 'shards': count, 'missing_shards': missing,
            'problems': problems, 'notes': notes, 'doubled': doubled, 'no_result': [x for s in shards for x in s.get('no_result') or []],
            **{k: sum(int(s.get(k) or 0) for s in shards) for k in COUNTS},
            'seconds': max(float(s.get('seconds') or 0) for s in shards), 'machine_seconds': sum(float(s.get('seconds') or 0) for s in shards),
            'files': [str(s['file']) for s in shards], 'of': {str(s['file']): s['shard']['index'] for s in shards}, 'tests': tests}


def junit(suites: list[dict[str, Any]]) -> bytes:
    """the shards' own JUnit files in one, with a failed case for each problem that no test stands for"""
    root = ElementTree.Element('testsuites', name='frostline')
    for suite in suites:
        for file in map(Path, suite['files']):
            data = read(file.with_name('junit.xml'))
            try:
                # as text: in another encoding a document type (and its entities) would pass this look
                text = (data or b'').decode('utf-8-sig')
                if not text or '<!DOCTYPE' in text or '\0' in text:   # UTF-16 without its mark is UTF-8 with zeros
                    raise ElementTree.ParseError('no plain JUnit file')
                for part in ElementTree.fromstring(text).iter('testsuite'):
                    part.set('hostname', ' '.join(filter(None, ('shard %d' % suite['of'][str(file)], part.get('hostname')))))
                    root.append(part)
            except (ElementTree.ParseError, UnicodeDecodeError) as error:
                suite['problems'].append('%s cannot be read: %s' % (file.with_name('junit.xml'), error))
                suite.update(ok=False, exit=1)
        whole = [p for p in suite['problems'] if not p.startswith('shard ')]
        if whole:
            box = ElementTree.SubElement(root, 'testsuite', name=suite['target'], tests=str(len(whole)), failures='0', errors=str(len(whole)), skipped='0')
            for problem in whole:
                case = ElementTree.SubElement(box, 'testcase', classname=suite['target'], name='all shards of the suite')
                ElementTree.SubElement(case, 'error', message=problem[:300], type='report').text = problem
    for name in ('tests', 'failures', 'errors', 'skipped'):
        root.set(name, str(sum(int(s.get(name) or 0) for s in root)))
    ElementTree.indent(root)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ElementTree.tostring(root) + b'\n'


def markdown(suites: list[dict[str, Any]], checkout: Checkout) -> str:
    good = all(s['ok'] for s in suites)
    lines = ['### %s' % ('✅ iOS tests passed' if good else '❌ iOS tests failed'), '', '| Suite | Result | Passed | Shards | Longest shard |', '| --- | --- | --- | --- | --- |']
    for s in suites:
        lines.append('| %s | %s | %d / %d | %d of %d | %.0f s |' % (
            md_text(s['target']), 'passed' if s['ok'] else 'failed', s['passed'] + s['expected_failure'] + s['flaky'], s['run'] + len(s['no_result']),
            s['shards'] - len(s['missing_shards']), s['shards'], s['seconds']))
    said = []
    for s in suites:
        said += ['- %s: %s' % (md_text(s['target']), md_text(p)) for p in s['problems'] if not p.startswith('shard ') or s['failed'] + s['crashed'] == 0]
        bad = sorted((t for t in s['tests'] if t['result'] in ('failed', 'crashed', 'no-result', 'flaky')), key=lambda t: t['result'] == 'flaky')
        for t in bad[:SHOWN]:
            name = '%s/%s' % (t['class'], t['name'])
            why = checkout.told(name, t['failures'][0]) if t.get('failures') else ''
            where = 'shard %d%s' % (t['shard'], ', ' + t['device'] if t.get('device') else '')
            said.append('- %s %s (%s)%s' % (md_text(name), 'is flaky, it passed when it ran again' if t['result'] == 'flaky' else md_text(t['result']), md_text(where), ': ' + why if why else ''))
        if len(bad) > SHOWN:
            said.append('- and %d more: the JUnit file has them all' % (len(bad) - SHOWN))
        said += ['- %s: %s' % (md_text(s['target']), md_text(n)) for n in s['notes']]
    for s in suites:
        # by the name of two classes XCTest takes one of them, and some of its versions tell a Swift test by its function alone; past 20 names their classes are
        of = defaultdict(set)
        for t in s['tests']:
            of[t['class'].rsplit('.', 1)[-1]].add(t['class'])
        names, unnamed = [], []
        for t in s['tests']:
            if t['result'] in ('failed', 'crashed', 'no-result'):
                last = t['class'].rsplit('.', 1)[-1]
                if t.get('framework') and t['class'] != 'SwiftTesting' and t['name'].endswith(')') and not t['name'].startswith('('):
                    names.append('%s/%s' % (last, t['name']) if '.' in t['class'] else t['name'])
                elif t.get('framework') or len(of[last]) > 1:
                    unnamed.append('%s/%s' % (t['class'], t['name']))
                else:
                    names.append('%s/%s' % (last, t['name']))
        names = list(dict.fromkeys(names))   # a test that ran in two shards is named once
        names = names if len(names) <= 20 else sorted({n if n.endswith(')') else n.split('/')[0] for n in names})
        if 0 < len(names) <= 20:
            said += ['', 'To run the failed ones again, alone, on one phone:', '', '```sh', shlex.join(
                ['frostline', 'test', 'xctest', 'PRODUCTS', '--target', s['target'], *('--only=' + n for n in names)]).replace('`', ''), '```']
        if unnamed:
            said += ['', '%d failed that no name can run alone: %s' % (len(unnamed), md_text(', '.join(unnamed[:10])))]
    return '\n'.join(lines + ([''] + said if said else [])) + '\n'


def folders(targets: list[str]) -> list[str]:
    """a folder's name for each target. The targets come out of artifacts, so none may lead out of the report, and no two into one folder"""
    taken = {'junit.xml', 'summary.json', 'summary.md'}
    out = []
    for target in targets:
        name = start = re.sub(r'[^\w.-]', '_', target)[:100].lstrip('.') or 'target'
        n = 1
        while name.lower() in taken:
            n += 1
            name = '%s-%d' % (start, n)
        taken.add(name.lower())
        out.append(name)
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('results', nargs='+', type=Path)
    ap.add_argument('--out', type=Path, required=True)
    a = ap.parse_args(argv)
    found = shards_in(a.results)
    if not found:
        stop('no results of a shard below %s: did every job stop before its tests?' % ', '.join(map(str, a.results)))
    by_target: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for run in found:
        by_target[str(run.get('target'))].append(run)
    for target in {str(t) for job in jobs_in(a.results) for t in job['targets'] if t} - set(by_target):
        by_target[target] = []
    suites = [join(target, runs) for target, runs in sorted(by_target.items())]
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / 'junit.xml').write_bytes(junit(suites))
    for s, name in zip(suites, folders([s['target'] for s in suites]), strict=True):
        where = a.out if len(suites) == 1 else a.out / name
        where.mkdir(exist_ok=True)
        (where / 'summary.json').write_text(json.dumps(s, indent=1) + '\n')
    text = markdown(suites, Checkout(os.environ.get('GITHUB_WORKSPACE'), os.environ.get('GITHUB_REPOSITORY')))
    (a.out / 'summary.md').write_text(text)
    print(text)
    return 0 if all(s['ok'] for s in suites) else 1


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
