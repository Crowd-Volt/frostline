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

R2..R6, the other ledgers of DESIGN-simplify 5b, in REPORT MODE: printed by pr_check's lint step, they change no exit code yet.
Each may only go down, like PORT, and has its own append-only "raises": [{"key": K, "reason": "..."}] (a key that rises or
appears needs one; for R2, the reason names the deletion the loan waits on). Own code is every tracked file, plus new files
git does not ignore (as PORT counts them), outside canon/go/vendor; source excludes tests (tests/, test/, testdata/, fake/,
servicetest/, domaintest/, test_*, *_test.*, archtest); product is canon/go (not tools/archtest), the control plane under
canon/stack, canon/extensions and runtime.
  canon/ci/size_ledger.json       R2 SIZE: "files" {path: [lines, decisions]} of own Go and Python source; "functions"
                                  {path:Func: cc} of every function over cyclomatic 15 (Go counted by canon/go/tools/gocx)
  canon/ci/switches.json          R3 SWITCH: FROSTLINE_*/FL_* names in product source ("env"), launch variant tokens
                                  ("tokens", launch.py *_TOKENS) and public CLI flags ("flags", the verb catalog), each
                                  {owner, default, set_by, expires}; the first baseline says owner "unowned"
  canon/ci/statestr_ledger.json   R4 STATE-STRING, product, per file: Go string fields named State/Status/Phase/Kind/Mode/
                                  Verdict/Outcome ("fields"), map[string]any outside api/wire and adapters/pyruntime
                                  ("maps"), Python ['state'] and .get('state') reads ("state_reads")
  canon/ci/waiver_ledger.json     R5 WAIVER, product, per file: Go nolint:nilerr|errcheck|forcetypeassert ("nolint"), Python
                                  except clauses whose body is only pass/continue ("swallowed")
  canon/ci/repo_ledger.json       R6 REPO: tracked ELF/Mach-O files ("binaries"), test files named after a round or review
                                  ("round_tests"), top-level canon/valtools entries ("valtools")
  python3 canon/ci/port_loc.py --ledgers         one line per ledger: count, baseline, delta, what grew
  python3 canon/ci/port_loc.py --ledgers --fix   write a missing ledger, or lower one; never raises a number or adds a key
"""

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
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


def base_ref():
    """What this change is measured against: FROSTLINE_CLI_QUALITY_BASE (a release line's), else the base pr_check resolved
    (FROSTLINE_PR_CHECK_MAIN, its merge_base: a runner's own origin/main may have moved under a waiting check), else origin/main."""
    return os.environ.get('FROSTLINE_CLI_QUALITY_BASE') or os.environ.get('FROSTLINE_PR_CHECK_MAIN') or 'origin/main'


def base_ledger(root, base, path=LEDGER):
    """(commit, ledger or None) at the merge base with BASE: what this change is measured against."""
    merged = git(root, 'merge-base', 'HEAD', base, check=False)
    if merged is None:
        raise RuntimeError(f'no merge base with {base}; fetch it, or set FROSTLINE_CLI_QUALITY_BASE')
    commit = merged.decode().strip()
    text = git(root, 'show', f'{commit}:{path}', check=False)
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
    if findings:   # the base on a FAIL too: 12-15 a88ff369e failed on a base nobody could name afterwards
        print(f'PORT ratchet FAIL: base {commit[:10]} (the merge base with {base})')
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


# ---- R2..R6: the other ledgers of DESIGN-simplify 5b, in REPORT MODE: nothing below changes an exit code yet ----

LEDGERS = {'R2 SIZE': 'canon/ci/size_ledger.json', 'R3 SWITCH': 'canon/ci/switches.json',
           'R4 STATE-STRING': 'canon/ci/statestr_ledger.json', 'R5 WAIVER': 'canon/ci/waiver_ledger.json',
           'R6 REPO': 'canon/ci/repo_ledger.json'}
GOCX = ROOT / 'canon/go/tools'          # the Go counter's module (go/ast; stdlib only), always this checkout's
SOURCE = {'.py', '.go', '.c', '.h', '.m', '.mm', '.swift', '.sh', '.cpp', '.cc', '.patch', '.diff'}
TEST_DIRS = {'tests', 'test', 'testdata', 'servicetest', 'domaintest', 'fake'}
PRODUCT = re.compile(r'^(canon/go/(?!vendor/|tools/|archtest/)|canon/extensions/|runtime/'
                     r'|canon/stack/((tools|runner|runtimes|lifecycle|harness|kit|setup|xct|devices)/|[^/]+$))')
WIRE = re.compile(r'(^|/)(api/wire|adapters/pyruntime)/')
ENV = r'((?:FROSTLINE|FL)_[A-Z0-9_]{2,})'
SETTER = re.compile(rf'\b{ENV}(?:=|["\']?\s*:\s*\S)|(?:[Ss]etenv|putenv|setdefault)\(\s*["\']{ENV}'
                    rf'|\b(?:environ|env)\[\s*["\']{ENV}["\']\s*\]\s*=|\bexport {ENV}\b')
NOLINT = re.compile(r'nolint:([\w,]+)')
WAIVED = ('nilerr', 'errcheck', 'forcetypeassert')
ROUND_TEST = re.compile(r'(?:^|_)review\d+|_r\d+|c4\d{2,}|_t\d+|l4t\d+|verify\d+')
MAGIC = (b'\x7fELF', b'\xfe\xed\xfa\xce', b'\xfe\xed\xfa\xcf', b'\xce\xfa\xed\xfe', b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe')
TOKENS_FILE, CATALOG = 'canon/stack/runner/launch.py', 'canon/go/schema/catalog_gen.go'
BRANCHES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.IfExp, ast.match_case)
SECTIONS = {'R2 SIZE': ('files', 'functions'), 'R3 SWITCH': ('env', 'tokens', 'flags'),
            'R4 STATE-STRING': ('fields', 'maps', 'state_reads'), 'R5 WAIVER': ('nolint', 'swallowed'),
            'R6 REPO': ('binaries', 'round_tests', 'valtools')}


def is_source_test(path):
    parts = path.split('/')
    return (bool(TEST_DIRS & set(parts[:-1])) or parts[-1].startswith('test_') or parts[-1].endswith(('_test.go', '_test.py'))
            or path.startswith('canon/go/archtest/'))


def tracked(root):
    listed = git(root, 'ls-files', '-z', '--cached', '--others', '--exclude-standard').decode().split('\0')
    return [p for p in sorted(set(listed) - {''}) if not p.startswith('canon/go/vendor/')
            and not (root / p).is_symlink() and (root / p).is_file()]


def weight(node):
    """Decision points as DESIGN-simplify 1 counts them: if/elif, for, while, except, ternary, match case, each extra and/or
    operand, comprehension if."""
    if isinstance(node, BRANCHES):
        return 1
    if isinstance(node, ast.BoolOp):
        return len(node.values) - 1
    return len(node.ifs) if isinstance(node, ast.comprehension) else 0


def state_read(node):
    """x['state'] or x.get('state'), read."""
    if isinstance(node, ast.Subscript):
        key = node.slice if isinstance(node.ctx, ast.Load) else None
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'get' and node.args:
        key = node.args[0]
    else:
        return False
    return isinstance(key, ast.Constant) and key.value == 'state'


def swallows(node):
    return isinstance(node, ast.ExceptHandler) and all(isinstance(line, (ast.Pass, ast.Continue)) for line in node.body)


def py_counts(text):
    """(decisions, {qualname: cc over 15}, state reads, swallowed excepts) in one pass. A function's cc is its decisions plus 1,
    its nested functions' included (as DESIGN-simplify 1 counted them)."""
    funcs, seen = {}, Counter()
    total = reads = swallowed = 0
    stack = [(ast.parse(text), '', ())]
    while stack:
        node, prefix, owners = stack.pop()
        decisions = weight(node)
        total += decisions
        for owner in owners:
            funcs[owner] += decisions
        reads += state_read(node)
        swallowed += swallows(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name, prefix = prefix + node.name, f'{prefix}{node.name}.'
            if not isinstance(node, ast.ClassDef):
                seen[name] += 1
                name = name if seen[name] == 1 else f'{name}#{seen[name]}'
                funcs[name], owners = 0, (*owners, name)
        stack.extend((child, prefix, owners) for child in reversed(list(ast.iter_child_nodes(node))))
    return total, {name: cc + 1 for name, cc in funcs.items() if cc + 1 > 15}, reads, swallowed


def py_file(file):
    data = Path(file).read_bytes()
    try:
        return data.count(b'\n'), *py_counts(data)
    except (SyntaxError, ValueError):
        return None


def measure_python(root, src, out, notes):
    py = [path for path in src if path.endswith('.py')]
    with ProcessPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
        for path, result in zip(py, pool.map(py_file, [str(root / path) for path in py], chunksize=16)):
            if result is None:
                notes.append(f'R2 Python: cannot parse {path}')
                continue
            out['files'][path] = list(result[:2])
            out['functions'].update({f'{path}:{name}': cc for name, cc in result[2].items()})
            for section, number in (('state_reads', result[3]), ('swallowed', result[4])):
                if number and PRODUCT.match(path):
                    out[section][path] = number


def go_binary():
    """The Go gate's pinned toolchain from its cache (canon/go/tools/check.py keeps it there), else go on PATH, else None. The
    pinned one first: gocx runs with GOTOOLCHAIN=local, so an older go on PATH could not build it."""
    version = re.search(r'^go (\S+)', (GOCX / 'go.mod').read_text(), re.M) if (GOCX / 'go.mod').is_file() else None
    cache = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'frostline-go-gate'
    pinned = sorted(cache.glob(f'go{version.group(1)}-*/bin/go')) if version else []
    return str(pinned[0]) if pinned else shutil.which('go')


def gocx_rows(root, go, notes):
    """canon/go/tools/gocx's rows for these Go files, or [] and a note when Go cannot be measured."""
    if not go:
        return []
    binary = go_binary()
    if binary is None:
        notes.append('R2 Go: cannot measure (no go)')
        return []
    env = dict(os.environ, GOWORK='off', GOTOOLCHAIN='local', GOFLAGS='-mod=readonly', GOPROXY='off')
    run = subprocess.run([binary, '-C', str(GOCX), 'run', './gocx'], input=''.join(f'{root / p}\n' for p in go),
                         capture_output=True, text=True, env=env)
    if run.returncode:
        notes.append(f'R2 Go: cannot measure ({run.stderr.strip()[:200]})')
        return []
    return [line.split('\t') for line in run.stdout.splitlines()]


def measure_go(root, src, out, notes):
    """Decisions, functions over cc 15, state string fields and map[string]any of the Go source."""
    for row in gocx_rows(root, [path for path in src if path.endswith('.go')], notes):
        path = row[1].removeprefix(f'{root}/')
        if row[0] == 'f':
            out['functions'][f'{path}:{row[2]}'] = int(row[3])
        elif row[0] == 'F':
            out['files'][path] = [(root / path).read_bytes().count(b'\n'), int(row[2])]
            product = PRODUCT.match(path) is not None
            for section, number in (('fields', int(row[3])), ('maps', 0 if WIRE.search(path) else int(row[4]))):
                if number and product:
                    out[section][path] = number
        else:
            notes.append(f'R2 Go: cannot parse {path}')


def measure_text(root, src, out):
    """FROSTLINE_*/FL_* names in product source, and the nolint waivers R5 counts."""
    for path in (p for p in src if PRODUCT.match(p) and Path(p).suffix in SOURCE):
        text = (root / path).read_text(errors='replace')
        out['env'].update(dict.fromkeys(re.findall(ENV, text), 1))
        if path.endswith('.go'):
            waived = sum(name in WAIVED for match in NOLINT.findall(text) for name in match.split(','))
            if waived:
                out['nolint'][path] = waived


def flags_and_tokens(root, out):
    """Launch variant tokens (launch.py's *_TOKENS sets) and the public verbs' long flags (the verb catalog)."""
    if (root / TOKENS_FILE).is_file():
        for node in ast.parse((root / TOKENS_FILE).read_text()).body:
            if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', '').endswith('_TOKENS'):
                out['tokens'].update({c.value: 1 for c in ast.walk(node.value)
                                      if isinstance(c, ast.Constant) and isinstance(c.value, str)})
    found = re.search(r'const catalogJSON = (".*?[^\\]")\n', (root / CATALOG).read_text()) if (root / CATALOG).is_file() else None
    for verb, spec in (json.loads(json.loads(found.group(1)))['Verbs'] if found else {}).items():
        if not verb.startswith('_'):
            out['flags'].update({flag: 1 for arg in (spec.get('grammar') or {}).get('arguments', []) for flag in arg.get('flags', [])
                                 if flag.startswith('--') and flag != '--help'})


def measure_repo(root, paths, out):
    for path in paths:
        with (root / path).open('rb') as handle:
            if handle.read(4) in MAGIC:
                out['binaries'][path] = 1
        if is_source_test(path) and Path(path).suffix in SOURCE and ROUND_TEST.search(Path(path).name):
            out['round_tests'][path] = 1
        if path.startswith('canon/valtools/'):
            out['valtools'][path.split('/')[2]] = 1


def measure_ledgers(root, notes):
    """{ledger: {section: {key: number or [lines, decisions]}}} of the tree."""
    paths = tracked(root)
    src = [path for path in paths if not is_source_test(path)]
    out = {section: {} for sections in SECTIONS.values() for section in sections}
    measure_python(root, src, out, notes)
    measure_go(root, src, out, notes)
    measure_text(root, src, out)
    flags_and_tokens(root, out)
    measure_repo(root, paths, out)
    return {name: {section: out[section] for section in sections} for name, sections in SECTIONS.items()}


def numbers(section):
    """A ledger section as {key: number or [numbers]}: switches (entries) and repo lists count 1 each."""
    if isinstance(section, list):
        return dict.fromkeys(section, 1)
    return {key: value if isinstance(value, (int, list)) else 1 for key, value in section.items()}


def total(section, name=''):
    """The section's sums ([lines, decisions] for files); for functions, [how many, their summed cc]."""
    values = list(section.values())
    if name == 'functions':
        return [len(values), sum(values)]
    if values and isinstance(values[0], list):
        return [sum(column) for column in zip(*values)]
    return [sum(values)]


def growth(current, recorded):
    """[(amount, key)]: keys over their recorded number, and keys not recorded at all."""
    rows = []
    for key, value in current.items():
        now, then = value if isinstance(value, list) else [value], recorded.get(key)
        then = [0] * len(now) if then is None else then if isinstance(then, list) else [then]
        if any(a > b for a, b in zip(now, then)):
            rows.append((now[0] - then[0], key))
    return sorted(rows, reverse=True)


def setters(root, names):
    """{env name: up to 3 non-test files that set it}, for the first R3 baseline (a heuristic: NAME=, "NAME":, Setenv(...))."""
    found = {}
    for path in tracked(root):
        data = b'' if is_source_test(path) or path.endswith('.md') else (root / path).read_bytes()
        if b'\0' in data[:1024]:
            continue
        for match in SETTER.findall(data.decode('latin-1')):
            name = next(group for group in match if group)
            if name in names and path not in found.setdefault(name, []) and len(found[name]) < 3:
                found[name].append(path)
    return found


def first_baseline(root, name, current):
    """What --ledgers --fix writes when the ledger is missing: switches get an owner record, repo entries a list."""
    ledger = {'_doc': f'{name}: may only go down (DESIGN-simplify 5b); canon/ci/port_loc.py describes the keys', 'raises': []}
    for section, keys in current.items():
        ledger[section] = sorted(keys) if name == 'R6 REPO' else dict(sorted(keys.items()))
    if name == 'R3 SWITCH':
        set_by = setters(root, set(current['env']))
        for section, keys in current.items():
            ledger[section] = {key: {'owner': 'unowned', 'default': None, 'set_by': set_by.get(key, []) if section == 'env'
                                     else None, 'expires': None} for key in sorted(keys)}
    return ledger


def lowered(ledger, current):
    """--fix on a ledger: drop what is gone and lower what shrank; never adds a key or raises a number."""
    for section, recorded in list(ledger.items()):
        now = current.get(section)
        if now is None:
            continue
        if isinstance(recorded, list):
            ledger[section] = [key for key in recorded if key in now]
        else:
            ledger[section] = {key: [min(a, b) for a, b in zip(value, now[key])] if isinstance(value, list)
                               else value if isinstance(value, dict) else min(value, now[key])
                               for key, value in recorded.items() if key in now}
    return ledger


def dump(ledger):
    """JSON with one entry per line, so the per-file ledgers stay small and diff well."""
    parts = []
    for key in sorted(ledger):
        value = ledger[key]
        if isinstance(value, (dict, list)) and value:
            items = value.items() if isinstance(value, dict) else ((None, item) for item in value)
            body = ',\n'.join(('  ' if k is None else f'  {json.dumps(k)}: ') + json.dumps(v, sort_keys=True) for k, v in items)
            brackets = '{}' if isinstance(value, dict) else '[]'
            parts.append(f' {json.dumps(key)}: {brackets[0]}\n{body}\n {brackets[1]}')
        else:
            parts.append(f' {json.dumps(key)}: {json.dumps(value)}')
    return '{\n' + ',\n'.join(parts) + '\n}\n'


def report_line(name, ledger, current, go_measured=True):
    parts, grew = [], []
    for section, now in current.items():
        recorded = {key: value for key, value in numbers(ledger.get(section, {})).items()
                    if go_measured or not key.split(':')[0].endswith('.go')}
        cur = total(now, section)
        base = total(recorded, section) if recorded else [0] * len(cur)
        parts.append(f'{section} ' + '/'.join(f'{c:,}' for c in cur) + ' (baseline ' + '/'.join(f'{b:,}' for b in base) +
                     ', ' + '/'.join(f'{c - b:+,}' for c, b in zip(cur, base)) + ')')
        grew += [(amount, f'{key} +{amount}') for amount, key in growth(now, recorded)]
    tops = ', '.join(text for _, text in sorted(grew, reverse=True)[:3])
    return f'{name} (report mode): ' + '; '.join(parts) + f'; {len(grew)} grew' + (f': {tops}' if tops else '')


def ledger_base_findings(name, ledger, previous):
    """Against the merge base: "raises" is append only, and a number may rise (or a key appear) only with a new raise naming
    it; a new switch also needs an owner and an expiry date."""
    def keys(entries):
        return Counter(json.dumps(entry, sort_keys=True) for entry in entries)

    findings = []
    if keys(previous.get('raises', [])) - keys(ledger.get('raises', [])):
        findings.append('"raises" is append only: an earlier entry was changed or removed')
    added = [json.loads(k) for k in (keys(ledger.get('raises', [])) - keys(previous.get('raises', []))).elements()]
    allowed = {entry.get('key') for entry in added if str(entry.get('reason', '')).strip()}
    for section in SECTIONS[name]:
        for _, key in growth(numbers(ledger.get(section, {})), numbers(previous.get(section, {}))):
            if key not in allowed:
                findings.append(f'{section} {key}: raised without a "raises" entry {{"key", "reason"}}')
            entry = ledger[section][key] if name == 'R3 SWITCH' else None
            if entry is not None and (entry.get('owner') in (None, 'unowned') or not entry.get('expires')):
                findings.append(f'{section} {key}: a new switch needs an owner and an expiry date')
    return findings


def ledgers(root, fix=False):
    """One line per ledger (count, baseline, delta, what grew); with FIX write a missing ledger or lower one. REPORT MODE: exit 0
    whatever the tree holds (DESIGN-simplify 5a, phase 0)."""
    if not fix and not any((root / path).is_file() for path in LEDGERS.values()):
        print('ledgers (report mode): not applicable, this tree has none of ' + ' '.join(LEDGERS.values()))
        return 0
    notes = []
    measured = measure_ledgers(root, notes)
    for note in notes:
        print(f'ledgers (report mode): {note}')
    if fix and notes:
        print('ledgers --fix CANNOT RUN: a part was not measured, and --fix would drop its entries')
        return 2
    rc = 0
    for name, path in LEDGERS.items():
        try:
            ledger_report(root, name, path, measured[name], notes, fix)
        except (AttributeError, TypeError, KeyError, ValueError) as error:   # a hand-edited ledger: null section, wrong shape
            print(f'{name} (report mode): ledger unreadable, {path} (or its merge-base copy): {type(error).__name__}: {error}')
            rc = 2 if fix else 0
    return rc


def ledger_report(root, name, path, measured, notes, fix):
    file = root / path
    if fix:
        file.write_text(dump(lowered(json.loads(file.read_text()), measured) if file.is_file()
                             else first_baseline(root, name, measured)))
    if not file.is_file():
        print(f'{name} (report mode): not applicable, this tree has no {path}')
        return
    ledger = json.loads(file.read_text())
    print(report_line(name, ledger, measured, not any(note.startswith('R2 Go') for note in notes)))
    try:
        _, previous = base_ledger(root, base_ref(), path)
    except RuntimeError:
        previous = None
    for finding in ledger_base_findings(name, ledger, previous) if previous is not None else []:
        print(f'  would fail: {finding}')


def main(argv=None, root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--since', metavar='REV', help='also print the change since this commit')
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--fix', action='store_true')
    parser.add_argument('--ledgers', action='store_true', help='R2..R6 in report mode (with --fix: write or lower them)')
    args = parser.parse_args(argv)
    if args.ledgers:
        if args.check or args.since:
            parser.error('--ledgers takes only --fix')
        try:
            return ledgers(root, args.fix)
        except (OSError, RuntimeError, ValueError) as error:   # report mode: a broken report is said, never a failure
            print(f'ledgers (report mode) CANNOT RUN: {error}')
            return 2 if args.fix else 0
    try:
        if args.check:
            # FROSTLINE_PORT_RANGE: the base is a release's seal, not one change's merge base (the canary's check), so the sum of the
            # fix raises of every merge in between is not one change's: each was held to the cap by its own pr_check
            return check(root, base_ref(), 0 if os.environ.get('FROSTLINE_PORT_RANGE') else FIX_CAP)
        if args.fix:
            return fix(root)
        return report(root, args.since)
    except RuntimeError as error:
        print(f'PORT ratchet CANNOT RUN: {error}')
        return 2


if __name__ == '__main__':
    sys.exit(main())
