#!/usr/bin/env python3
"""Inventory staged XCTest products and run a sequential, auditable scoreboard.

Apple platforms and test products are external inputs, never repository assets.
Platform derivation is an explicit operator step before running this tool.
"""
import argparse
from collections import Counter
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET


def targets(data):
    if 'TestConfigurations' in data:
        return [t for c in data['TestConfigurations'] for t in c.get('TestTargets', [])]
    return [dict(v, BlueprintName=k) for k, v in data.items()
            if isinstance(v, dict) and 'TestBundlePath' in v]


def discover(root):
    suites = []
    for xr in sorted(root.rglob('*.xctestrun')):
        if xr.name.startswith('._'):
            continue
        build = next((p / 'BUILD.md' for p in [xr.parent, *xr.parents]
                      if (p / 'BUILD.md').exists()), None)
        text = build.read_text() if build else ''
        platform = re.search(r'(?:Xcode|SDK|platform)[^\n]{0,40}?\b(26\.6|27\.2)\b', text)
        mapping = re.search(r'`(/var/tmp/[^`\n]+/(?:debug|Debug-iphonesimulator))`', text)
        entries = targets(plistlib.loads(xr.read_bytes()))
        repeats = Counter(t.get('BlueprintName') or t.get('ProductModuleName') for t in entries)
        seen = set()
        for t in entries:
            name = t.get('BlueprintName') or t.get('ProductModuleName')
            if name in seen:
                continue
            seen.add(name)
            mode = 'ui' if t.get('IsUITestBundle') else ('hosted' if t.get('IsAppHostedTestBundle') else 'logic')
            suites.append(dict(id=str(xr.relative_to(root).with_suffix('') / name), target=name,
                               products=str(xr.parent.resolve()), xctestrun=str(xr.resolve()), mode=mode,
                               platform=platform.group(1) if platform else None,
                               build=str(build) if build else None,
                               xctestrun_sha256=hashlib.sha256(xr.read_bytes()).hexdigest(),
                               blocked_reason=('ambiguous target across test-plan configurations; stage one configuration explicitly'
                                               if repeats[name] > 1 else None),
                               same_path=([str(xr.parent / 'Debug-iphonesimulator') + '=' + mapping.group(1)]
                                          if mapping else []), reference=None))
    return suites


def junit(path):
    cases = []
    for case in ET.parse(path).getroot().iter('testcase'):
        problem = case.find('failure')
        if problem is None:
            problem = case.find('error')
        status = 'failed' if problem is not None else ('skipped' if case.find('skipped') is not None else 'passed')
        cases.append(dict(name=case.get('classname', '') + '/' + case.get('name', ''), status=status,
                          message=(' '.join([problem.get('message', ''), problem.text or '']).strip()
                                   if problem is not None else '')))
    return dict(tests=len(cases), passed=sum(c['status'] == 'passed' for c in cases),
                failed=sum(c['status'] == 'failed' for c in cases),
                skipped=sum(c['status'] == 'skipped' for c in cases), cases=cases)


def classify(message):
    """Candidates for owner triage, never a measured root-cause claim."""
    low = message.lower()
    if any(s in low for s in ['gb2312', 'gbk', 'imageio', 'coreimage', 'metal', 'pipeline', 'jpeg']):
        return 'runtime candidate', 'lab3'
    if any(s in low for s in ['keychain', '-34018', 'entitlement', 'accessibility', 'tap', 'keyboard', 'search view']):
        return 'runtime candidate', 'lab2'
    if any(s in low for s in ['network', 'connection refused', 'unauthorized', 'account required']):
        return 'environment candidate', 'app/backend'
    return 'unclassified', 'triage'


def command(cli, suite, out, split):
    iterations = suite.get('max_iterations', 6)
    if type(iterations) is not int or iterations < 1:
        raise ValueError('max_iterations must be a positive integer')
    args = [cli, 'test', suite['products'], '--xctestrun', suite['xctestrun'], '--target', suite['target'],
            '--max-iterations', str(iterations), '--no-progress-retries', '1', '--test-hang', ('420' if suite['mode'] == 'ui' else '150'),
            '--junit', str(out / 'junit.xml'), '--json']
    if suite['mode'] == 'logic':
        args += ['--headless', '--up', 'settings', '--timeout', '1800']
    else:
        args += ['--stall', '480', '--minutes', '60']
        limit = suite.get('split', split if suite['mode'] == 'ui' else 0)
        if limit:
            args += ['--max-tests-per-session', str(limit)]
    for mapping in suite.get('same_path', []):
        args += ['--same-path', mapping]
    return args


def runtime_complete(report):
    return bool(report.get('finished') and not report.get('skipped_classes'))


def write_board(out, suites, results):
    (out / 'summary.json').write_text(json.dumps(results, indent=2) + '\n')
    lines = ['# E2E scoreboard', '', 'MEASURED: Counts are JUnit testcase outcomes; a missing JUnit is blocked, never a pass.',
             'INFERRED: Failure classifications are triage candidates until reviewed against app logs.', '',
             '| Suite | Platform | Tests | Pass | Fail | Skip | Reference | State |',
             '|---|---|---:|---:|---:|---:|---|---|']
    for s in suites:
        r = results.get(s['id'], {})
        c = r.get('counts', {})
        values = [s['id'], s.get('platform') or 'unknown'] + [str(c.get(k, '—')) for k in ['tests', 'passed', 'failed', 'skipped']]
        values += [str(s.get('reference') or 'none'), r.get('state', 'not run')]
        lines.append('| ' + ' | '.join(v.replace('|', '/') for v in values) + ' |')
    (out / 'E2E-SCOREBOARD.md').write_text('\n'.join(lines) + '\n')


def run(cli, suites, out, platform, split):
    directories = [re.sub(r'[^a-zA-Z0-9_.-]', '_', s['id']) for s in suites]
    if len(set(directories)) != len(directories):
        raise ValueError('suite ids collide after output-directory normalization')
    out.mkdir(parents=True, exist_ok=True)
    lock = (Path(os.environ.get('FROSTLINE_STATE', '/var/lib/frostline')) / 'E2E-BOARD.lock').open('w')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    prior = out / 'summary.json'
    results = json.loads(prior.read_text()) if prior.exists() else {}
    env = dict(os.environ, OS_ACTIVITY_MODE='disable', FROSTLINE_DYLD_CACHE='off')
    try:
        for s in suites:
            if s['id'] in results:
                previous = results[s['id']]
                if previous.get('xctestrun_sha256') != s['xctestrun_sha256']:
                    raise RuntimeError('manifest changed: use a fresh output directory')
                if previous.get('state') != 'running':
                    continue
            if s.get('blocked_reason'):
                results[s['id']] = dict(state='blocked: ' + s['blocked_reason'], xctestrun_sha256=s['xctestrun_sha256'])
                write_board(out, suites, results)
                continue
            if s.get('platform') != platform:
                results[s['id']] = dict(state='blocked: platform mismatch or unknown', xctestrun_sha256=s['xctestrun_sha256'])
                write_board(out, suites, results)
                continue
            if shutil.disk_usage('/').free < 50_000_000_000:
                raise RuntimeError('disk floor: need more than 50 GB free')
            d = out / re.sub(r'[^a-zA-Z0-9_.-]', '_', s['id'])
            d.mkdir(exist_ok=True)
            stale = [d / name for name in ['junit.xml', 'stdout.log', 'stderr.log',
                                           'listing.stdout.log', 'listing.stderr.log', 'down.json']
                     if (d / name).exists() or (d / name).is_symlink()]
            if stale:
                previous = d / ('interrupted-' + str(time.time_ns()))
                previous.mkdir()
                for path in stale:
                    path.rename(previous / path.name)
            args = command(cli, s, d, split)
            r = dict(state='running', command=args, started=time.time(),
                     xctestrun_sha256=s['xctestrun_sha256'])
            results[s['id']] = r
            write_board(out, suites, results)
            print('START', s['id'], flush=True)
            listing = s.get('listing')
            if s['mode'] == 'ui':
                r['list_command'] = [cli, 'test', s['products'], '--xctestrun', s['xctestrun'],
                                     '--target', s['target'], '--list', '--json']
                listed = subprocess.run(r['list_command'], env=env, stdin=subprocess.DEVNULL,
                                        capture_output=True, text=True)
                (d / 'listing.stdout.log').write_text(listed.stdout)
                (d / 'listing.stderr.log').write_text(listed.stderr)
                listing = None
                for line in listed.stdout.splitlines():
                    try:
                        value = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(value, dict) and isinstance(value.get('selected'), list):
                        listing = value
                if listed.returncode or listing is None or listing.get('ok') is False:
                    r['state'] = 'blocked: native listing unavailable (inspect logs)'
                    write_board(out, suites, results)
                    print('END', s['id'], r['state'], flush=True)
                    continue
            if listing is not None:
                r['listing'] = listing
            with (d / 'stdout.log').open('w') as stdout, (d / 'stderr.log').open('w') as stderr:
                proc = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
            r.update(exit=proc.returncode, wall_s=round(time.time() - r['started'], 2))
            with (d / 'down.json').open('w') as down:
                subprocess.run([cli, 'down', '--json'], env=env, stdin=subprocess.DEVNULL,
                               stdout=down, check=True)
            if (d / 'junit.xml').exists():
                r['counts'] = junit(d / 'junit.xml')
                reports = []
                for log in [d / 'stdout.log', d / 'stderr.log']:
                    for line in log.read_text().splitlines():
                        try:
                            report = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(report, dict) and 'finished' in report:
                            reports.append(report)
                r['runtime_report'] = reports[-1] if reports else None
                r['finished'] = runtime_complete(reports[-1]) if reports else None
                observed = set()
                for case in r['counts']['cases']:
                    cls, separator, method = case['name'].partition('/')
                    if separator:
                        observed.update(c + '/' + method for c in
                                        [cls, cls.split('.', 1)[-1], cls.rsplit('.', 1)[-1]])
                r['not_run_known'] = sorted(set((listing or {}).get('selected', [])) - observed)
                if r['not_run_known']:
                    r['finished'] = False
                r['state'] = ('completed' if r['finished'] else 'partial') if r['counts']['tests'] else 'blocked: zero test results'
                r['triage'] = [dict(c, classification=classify(c['message'])[0], owner=classify(c['message'])[1],
                                    confidence='INFERRED') for c in r['counts']['cases'] if c['status'] == 'failed']
            else:
                r['state'] = 'blocked: no JUnit (inspect logs)'
            write_board(out, suites, results)
            print('END', s['id'], r['state'], r.get('counts', {}).get('tests'), flush=True)
    finally:
        try:
            subprocess.run([cli, 'down', '--json'], env=env, stdin=subprocess.DEVNULL, check=True)
        finally:
            lock.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='action', required=True)
    inv = sub.add_parser('inventory')
    inv.add_argument('root', type=Path)
    inv.add_argument('--out', type=Path, required=True)
    execute = sub.add_parser('run')
    execute.add_argument('manifest', type=Path)
    execute.add_argument('--out', type=Path, required=True)
    execute.add_argument('--platform', choices=['26.6', '27.2'], required=True,
                         help='platform already derived by frostline setup --derive --xctest-platform')
    execute.add_argument('--cli', default='frostline')
    execute.add_argument('--split', type=int, default=7)
    execute.add_argument('--suite', action='append', help='exact suite id; repeat to select a subset')
    a = p.parse_args()
    if a.action == 'inventory':
        a.out.write_text(json.dumps(discover(a.root.resolve()), indent=2) + '\n')
    else:
        suites = json.loads(a.manifest.read_text())
        if a.suite:
            suites = [s for s in suites if s['id'] in a.suite]
            if len(suites) != len(set(a.suite)):
                p.error('unknown suite id')
        if a.split < 1:
            p.error('--split must be positive')
        run(a.cli, suites, a.out, a.platform, a.split)


if __name__ == '__main__':
    main()
