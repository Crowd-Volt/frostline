#!/usr/bin/env python3
"""export.py: write the public tree from a private ref, by an explicit whitelist, and run the five refusals on it.

  export.py --ref REF --out DIR [--report] [--git-dir DIR] [--whitelist FILE] [--words FILE]
            [--scanners DIR] [--private-log FILE ...] [--kit KIT.tar] [--isolate auto|bwrap|none]
            [--report-file FILE] [--skip-pr-check]
  export.py --install-scanners DIR        # gitleaks and trufflehog into DIR, no sudo, tarballs checked against the pins

Design: a private note. Step 1 of its order: this is the REPORT MODE tool. It never talks to GitHub, never
adds a remote and never pushes. Publishing is a different command that does not exist yet.

What it does
  1. `git archive` of the files the whitelist covers, from the object store of REF (a work tree can never leak in), into an
     EMPTY folder DIR. No rewriting: every file is byte for byte the blob in REF. The folder is then a fresh `git init`
     with one commit written under a neutral identity; it holds no private object (checked).
  2. The five refusals, each a section of the report (counts and paths; a finding's value is never printed):
       1 paths     the export is exactly the whitelist's files, equal to the blobs of REF; no symlink or submodule
       2 scrub     the word list of canon/ci/scrub_check.py (private file) over every exported file
       3 secrets   our own rules, then gitleaks and trufflehog (offline, no verification) when installed
       4 formats   leading bytes: no Mach-O, ELF, archive, disk image, font, picture, binary plist, database that is not on
                   canon/ci/export/FORMATS-ALLOWED (path and sha256 per line)
       5 pr_check  `canon/ci/pr_check.py` inside DIR, suite by suite (the suites whose folder is exported), and the number of
                   tests per suite compared with a private run's log (--private-log); fewer in the export is a failure
  3. --report prints every failure and exits 0 (the mode to use today). Without it, one failed or not-run check exits 1 and
     DIR is removed. "Not run" (a scanner is missing, the word list is missing) is never a pass.

The whitelist is `canon/ci/export/WHITELIST` read from REF (or --whitelist). One rule per line: a folder (ends in /), a
pattern (has *), or one file. There is NO exclusion line: a path is exported only if a line names it, so a new folder is
private until a reviewed PR adds it. A rule that matches no tracked file is an error (a stale line is a silent skip).

Exit 0 = report written (or every check passed), 1 = a check failed in strict mode, 2 = could not run (bad arguments,
the output folder is not empty or is inside a git work tree, REF unreadable)."""
import argparse
import collections
import fnmatch
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
FORMAT = 1
MANIFEST = 'EXPORT-MANIFEST.json'
WHITELIST_PATH = 'canon/ci/export/WHITELIST'
SUITES_PATH = 'canon/ci/suites.json'   # the one GENERATED file of an export: the private file's `public` section only
NEUTRAL = {'GIT_AUTHOR_NAME': 'export', 'GIT_AUTHOR_EMAIL': 'export@invalid', 'GIT_COMMITTER_NAME': 'export',
           'GIT_COMMITTER_EMAIL': 'export@invalid', 'GIT_AUTHOR_DATE': '2000-01-01T00:00:00Z',
           'GIT_COMMITTER_DATE': '2000-01-01T00:00:00Z'}
SHOW = 25     # paths listed per check in the printed report (the JSON report has all)


class Refuse(Exception):
    """The tool cannot run as asked (exit 2)."""


def say(msg=''):
    print(msg, flush=True)


# --------------------------------------------------------------------------------------------------------------- git

def gitcmd(git_dir):
    return ['git'] + (['--git-dir', str(git_dir)] if git_dir else ['-C', str(REPO)])


def run(argv, **kw):
    return subprocess.run(argv, capture_output=True, **kw)


def ls_tree(git, ref):
    r = run(git + ['ls-tree', '-r', '-z', ref])
    if r.returncode:
        raise Refuse('cannot read %s: %s' % (ref, r.stderr.decode(errors='replace')[:200].strip()))
    rows = []
    for rec in r.stdout.split(b'\0'):
        if not rec:
            continue
        meta, name = rec.split(b'\t', 1)
        mode, kind, sha = meta.decode().split()
        rows.append((mode, kind, sha, name.decode('utf-8', 'surrogateescape')))
    return rows


def cat_file(git, ref, path):
    r = run(git + ['show', '%s:%s' % (ref, path)])
    return r.stdout if r.returncode == 0 else None


def blob_sha1(data):
    return hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()


# ---------------------------------------------------------------------------------------------------------- generated

def generated_files(git, ref):
    """{path: bytes} of the files an export writes itself instead of copying. Today one: canon/ci/suites.json with only its
    `public` section, so no private suite or lint root is named in the export. Absent from REF = nothing generated."""
    raw = cat_file(git, ref, SUITES_PATH)
    if raw is None:
        return {}
    try:
        pub = json.loads(raw)['public']
        pub['suites'], pub['lint_roots']
    except (ValueError, KeyError, TypeError) as e:
        raise Refuse('%s at %s has no usable public section (%s)' % (SUITES_PATH, ref, e))
    doc = 'The suites and lint roots canon/ci/pr_check.py runs in this tree. Written by canon/ci/export.py from the source tree\'s file: only the public section.'
    return {SUITES_PATH: (json.dumps({'_doc': doc, 'public': pub}, indent=1, sort_keys=True) + '\n').encode()}


# ---------------------------------------------------------------------------------------------------------- whitelist

def parse_whitelist(text):
    """-> list of rules. Raises Refuse on a line that could widen the export (exclusion lines, .., absolute paths)."""
    rules = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        bad = None
        if line[0] in '-!':
            bad = 'an exclusion line: the whitelist only names what is exported'
        elif line.startswith('/') or '\\' in line or line.startswith('./'):
            bad = 'not a path relative to the repository root'
        elif any(p in ('..', '.') for p in line.split('/')[:-1] or [line]) or line in ('..', '.'):
            bad = 'a . or .. component'
        elif line.strip('*/') == '' or line.startswith('*'):
            bad = 'a rule that starts with * or names everything'
        elif '**' in line or '?' in line or '[' in line:
            bad = 'only * is a pattern character'
        if bad:
            raise Refuse('WHITELIST line %d (%s): %s' % (n, line, bad))
        rules.append(line)
    if len(set(rules)) != len(rules):
        dup = sorted(r for r, c in collections.Counter(rules).items() if c > 1)
        raise Refuse('WHITELIST has repeated lines: ' + ', '.join(dup[:5]))
    return rules


def covers(rule, path):
    if rule.endswith('/'):
        return path.startswith(rule)
    if '*' in rule:
        return fnmatch.fnmatchcase(path, rule)
    return path == rule


def select(rows, rules):
    """-> (selected rows, refused rows (symlink or submodule), unused rules)."""
    used = set()
    selected, refused = [], []
    for row in rows:
        mode, kind, sha, path = row
        hit = [r for r in rules if covers(r, path)]
        if not hit:
            continue
        used.update(hit)
        if kind != 'blob' or mode == '120000':
            refused.append(row)
        else:
            selected.append(row)
    return selected, refused, [r for r in rules if r not in used]


# ------------------------------------------------------------------------------------------------------------ writing

def check_out(out):
    out = Path(out).absolute()
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise Refuse('--out %s exists and is not an empty folder (the tool never overwrites)' % out)
    probe = out if out.exists() else out.parent
    if not probe.exists():
        raise Refuse('the parent of --out does not exist: %s' % probe)
    inside = run(['git', '-C', str(probe), 'rev-parse', '--is-inside-work-tree'])
    if inside.returncode == 0:
        raise Refuse('--out %s is inside a git work tree; use a scratch folder outside every repository' % out)
    if Path(os.path.realpath(out)).is_relative_to(Path(os.path.realpath(REPO))):
        raise Refuse('--out is inside the repository the tool runs from')
    return out


def write_export(git, ref, selected, out):
    """git archive, in chunks (explicit literal paths), extracted by hand: regular files only, modes from git."""
    out.mkdir(parents=True, exist_ok=True)
    modes = {p: m for m, _, _, p in selected}
    paths = sorted(modes)
    got = set()
    for i in range(0, len(paths), 400):
        chunk = paths[i:i + 400]
        r = run(['git', '--literal-pathspecs'] + git[1:] + ['archive', '--format=tar', ref, '--'] + chunk)
        if r.returncode:
            raise Refuse('git archive failed: ' + r.stderr.decode(errors='replace')[:300])
        with tarfile.open(fileobj=io.BytesIO(r.stdout)) as t:
            for m in t:
                if not m.isfile() or m.name not in modes:
                    continue
                dest = out / m.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                with open(dest, 'wb') as f:
                    shutil.copyfileobj(t.extractfile(m), f)
                os.chmod(dest, 0o755 if modes[m.name] == '100755' else 0o644)
                got.add(m.name)
    return got


def write_generated(out, generated):
    for path, data in generated.items():
        dest = out / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        os.chmod(dest, 0o644)


def walk(out):
    """{path: bytes} of every file in out (not .git)."""
    files = {}
    for root, dirs, names in os.walk(out):
        dirs[:] = [d for d in dirs if d != '.git']
        for n in names:
            p = Path(root) / n
            rel = p.relative_to(out).as_posix()
            if p.is_symlink():
                files[rel] = None
            else:
                files[rel] = p.read_bytes()
    return files


def git_init(out, message, env_extra=None):
    """A fresh repository in out with ONE commit under a neutral identity. Global and system git config are ignored."""
    env = dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_SYSTEM='/dev/null', GIT_CONFIG_NOSYSTEM='1', **NEUTRAL)
    env.update(env_extra or {})
    base = ['git', '-C', str(out)]
    for argv in (['init', '-q', '--template=', '-b', 'main'], ['add', '-A', '-f'],
                 ['-c', 'commit.gpgsign=false', 'commit', '-q', '--no-verify', '-m', message]):
        r = run(base + argv, env=env)
        if r.returncode:
            raise Refuse('git %s failed in the export: %s' % (argv[0], r.stderr.decode(errors='replace')[:300]))
    return env


# ------------------------------------------------------------------------------------------------------- the results

def result(name, status, summary, findings=None, extra=None):
    return {'check': name, 'status': status, 'summary': summary, 'findings': findings or [], 'extra': extra or {}}


# 1 paths ------------------------------------------------------------------------------------------------------------

def check_paths(out, selected, refused, unused, files, generated=None):
    generated = generated or {}
    want = {p: (m, sha) for m, _, sha, p in selected}
    findings = []
    for rule in unused:
        findings.append({'path': rule, 'what': 'whitelist rule matches no tracked file'})
    for _, kind, _, p in refused:
        findings.append({'path': p, 'what': 'covered by the whitelist but is a %s' % ('submodule' if kind == 'commit' else 'symlink or non-file; not exported')})
    for p in sorted(set(files) - set(want) - {MANIFEST} - set(generated)):
        findings.append({'path': p, 'what': 'in the export folder but not covered by the whitelist'})
    for p in sorted(set(want) - set(files)):
        findings.append({'path': p, 'what': 'covered by the whitelist but missing from the export folder'})
    for p, data in generated.items():
        if files.get(p) != data:
            findings.append({'path': p, 'what': 'a generated file is missing or differs from what the tool writes'})
    for p, data in files.items():
        if p in want and data is not None:
            if blob_sha1(data) != want[p][1]:
                findings.append({'path': p, 'what': 'bytes differ from the blob in the ref'})
            if bool(os.stat(out / p).st_mode & 0o111) != (want[p][0] == '100755'):
                findings.append({'path': p, 'what': 'executable bit differs from the ref'})
    status = 'PASS' if not findings else 'FAIL'
    return result('paths', status, 'files=%d whitelist_rules_unused=%d refused=%d findings=%d' % (len(files), len(unused), len(refused), len(findings)), findings)


# 2 scrub words ------------------------------------------------------------------------------------------------------

def load_scrub():
    spec = importlib.util.spec_from_file_location('scrub_check', HERE / 'scrub_check.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_scrub(files, words):
    if not words or not Path(words).is_file():
        return result('scrub', 'NOT RUN', 'no word list at %s (it is private: canon/valtools/common/scrub-words.json; pass --words)' % words)
    sc = load_scrub()
    try:
        cfg, kinds = sc.load_words(words)
    except sc.CannotRun as e:
        return result('scrub', 'NOT RUN', str(e))
    # Everything exported is in scope. The classes still come from the list's own rules (notes, tests): a hit anywhere fails.
    cfg = dict(cfg, scope=[''], self=[])
    rep = sc.scan(((p, d) for p, d in sorted(files.items()) if d is not None), cfg, kinds)
    notes = [p for p in files if sc.file_class(p, cfg) == 'N']
    findings = []
    for p, found in sorted(rep['per_file'].items()):
        findings.append({'path': p, 'what': 'scrub words', 'kinds': found, 'hits': sum(found.values())})
    for p in rep['names']:
        findings.append({'path': p, 'what': 'a scrub word in the file name'})
    for p in notes:
        findings.append({'path': p, 'what': 'a file of class N (notes that must not ship) is in the export'})
    c = rep['classes']
    by_class = {k: {'files': c[k]['files'], 'hits': c[k]['hits']} for k in 'RPTN'}
    summary = 'files=%d with_hits=%d hits=%d names=%d notes_in_export=%d | %s' % (
        len(files), len(rep['per_file']), sum(v['hits'] for v in by_class.values()), len(rep['names']), len(notes),
        ' '.join('%s=%d/%d' % (k, v['files'], v['hits']) for k, v in by_class.items()))
    extra = {'by_class': by_class, 'by_kind': {k: dict(c[k]['kinds']) for k in 'RPTN'},
             'by_folder': {k: dict(c[k]['folders'].most_common(8)) for k in 'RPTN'}}
    return result('scrub', 'FAIL' if findings else 'PASS', summary, findings, extra)


# 3 secrets ----------------------------------------------------------------------------------------------------------

OWN_RULES = [
    ('signed-url', rb'[?&](?:sig|X-Amz-Signature|X-Goog-Signature)=[A-Za-z0-9%/+=_-]{16,}'),
    ('azure-sas-expiry', rb'[?&]se=\d{4}-\d\d-\d\d[^&\s]*&[^\s]*sp='),
    ('azure-storage-host', rb'[a-z0-9]{3,24}\.(?:blob|file|queue|table|dfs)\.core\.windows\.net'),
    ('github-token', rb'\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{20,}'),
    ('slack-token', rb'\bxox[abprs]-[A-Za-z0-9-]{10,}'),
    ('aws-key-id', rb'\b(?:AKIA|ASIA)[0-9A-Z]{16}\b'),
    ('google-api-key', rb'\bAIza[0-9A-Za-z_-]{35}\b'),
    ('sk-key', rb'\bsk-[A-Za-z0-9_-]{24,}'),
    ('private-key-header', rb'-----BEGIN [A-Z ]*PRIVATE KEY-----'),
    ('jwt', rb'\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}'),
    ('archive-decryption-key', rb'(?i)ArchiveDecryptionKey["\' :=\]]+[A-Za-z0-9+/=_-]{16,}'),
]
EMAIL = re.compile(rb'[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}')
# `icon@3x.png`, `@rpath/libx.dylib`: a "domain" that ends in a file extension is a file name, not an address
FILE_TLDS = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'pdf', 'dylib', 'so', 'a', 'h', 'm', 'mm', 'c', 'cc', 'cpp', 'py', 'js', 'json',
             'plist', 'tbd', 'txt', 'md', 'sh', 'swift', 'xml', 'html', 'css', 'framework', 'app', 'car', 'ttf', 'otf', 'strings',
             'xib', 'nib', 'storyboard', 'msg', 'log', 'o', 'bin', 'dat', 'ipa', 'dmg', 'tar', 'gz', 'zip', 'xz'}


def load_emails(path):
    """Reviewed e-mail addresses: one per line, lower case, or *@domain. # comments."""
    exact, domains = set(), set()
    if path and Path(path).is_file():
        for line in Path(path).read_text().splitlines():
            line = line.split('#', 1)[0].strip().lower()
            if line.startswith('*@'):
                domains.add(line[2:])
            elif line:
                exact.add(line)
    return exact, domains


def own_scan(files, emails):
    rules = [(n, re.compile(rx)) for n, rx in OWN_RULES]
    exact, domains = emails
    out = []
    for p, data in sorted(files.items()):
        if data is None:
            continue
        for name, rx in rules:
            for m in rx.finditer(data):
                out.append({'path': p, 'line': data.count(b'\n', 0, m.start()) + 1, 'rule': name})
        for m in EMAIL.finditer(data):
            addr = m.group(0).decode('ascii', 'replace').lower()
            if addr.rsplit('.', 1)[1] in FILE_TLDS:
                continue
            if addr in exact or addr.rsplit('@', 1)[1] in domains:
                continue
            out.append({'path': p, 'line': data.count(b'\n', 0, m.start()) + 1, 'rule': 'email-not-reviewed'})
    return out


def scanner_pins():
    return json.loads((HERE / 'export' / 'SCANNERS.json').read_text())


def platform_key():
    m = os.uname().machine
    return {'x86_64': 'linux-x86_64', 'aarch64': 'linux-aarch64', 'arm64': 'linux-aarch64'}.get(m, 'linux-' + m)


def find_scanner(name, scanners_dir):
    """-> (path, why_not). The binary is the pinned one: its sha256 must equal the pin for this platform."""
    pins = scanner_pins()[name]
    key = platform_key()
    want = pins['binary_sha256'].get(key)
    cands = []
    if scanners_dir:
        cands.append(Path(scanners_dir) / name)
    w = shutil.which(name)
    if w:
        cands.append(Path(w))
    for c in cands:
        if c.is_file():
            if want and hashlib.sha256(c.read_bytes()).hexdigest() == want:
                return c, None
            return None, '%s at %s is not the pinned %s build (sha256 differs from the pin for %s)' % (name, c, pins['version'], key)
    return None, '%s is not installed (python3 canon/ci/export.py --install-scanners DIR gets the pinned build, no sudo)' % name


def run_gitleaks(binary, out, scratch):
    rep = Path(scratch) / 'gitleaks.json'
    argv = [str(binary), 'dir', str(out), '--no-banner', '--redact', '--exit-code', '0', '--report-format', 'json',
            '--report-path', str(rep), '--log-level', 'error']
    r = run(argv, env=dict(os.environ, HOME=scratch))
    if r.returncode or not rep.exists():
        return None, 'gitleaks exit %s: %s' % (r.returncode, r.stderr.decode(errors='replace')[:200])
    rows = json.loads(rep.read_text() or '[]') or []
    return [{'path': os.path.relpath(x['File'], out), 'line': x.get('StartLine'), 'rule': x.get('RuleID')} for x in rows], None


def run_trufflehog(binary, out, scratch):
    argv = [str(binary), 'filesystem', str(out), '--no-verification', '--no-update', '--json', '--no-color']
    r = run(argv, env=dict(os.environ, HOME=scratch))
    if r.returncode not in (0,):
        return None, 'trufflehog exit %s: %s' % (r.returncode, r.stderr.decode(errors='replace')[-200:])
    found = []
    for line in r.stdout.decode(errors='replace').splitlines():
        line = line.strip()
        if not line.startswith('{'):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        fs = ((d.get('SourceMetadata') or {}).get('Data') or {}).get('Filesystem') or {}
        if 'DetectorName' in d:
            found.append({'path': os.path.relpath(fs.get('file', ''), out) if fs.get('file') else '?', 'line': fs.get('line'), 'rule': d.get('DetectorName')})
    return found, None


def check_secrets(out, files, emails_file, scanners_dir):
    findings, tools, notrun = [], {}, []
    own = own_scan(files, load_emails(emails_file))
    tools['own'] = {'ran': True, 'findings': len(own), 'rules': len(OWN_RULES) + 1}
    for f in own:
        findings.append(dict(f, tool='own'))
    with tempfile.TemporaryDirectory(prefix='export-scan-') as scratch:
        for name, fn in (('gitleaks', run_gitleaks), ('trufflehog', run_trufflehog)):
            binary, why = find_scanner(name, scanners_dir)
            if binary is None:
                tools[name] = {'ran': False, 'why': why}
                notrun.append(name)
                continue
            got, err = fn(binary, out, scratch)
            if got is None:
                tools[name] = {'ran': False, 'why': err}
                notrun.append(name)
                continue
            tools[name] = {'ran': True, 'findings': len(got), 'version': scanner_pins()[name]['version']}
            for f in got:
                findings.append(dict(f, tool=name))
    by_rule = collections.Counter('%s:%s' % (f['tool'], f['rule']) for f in findings)
    status = 'FAIL' if findings else ('NOT RUN' if notrun else 'PASS')
    parts = ['%s=%s' % (n, ('%d' % t['findings']) if t['ran'] else 'not run') for n, t in tools.items()]
    summary = 'findings=%d | %s' % (len(findings), ' '.join(parts))
    if status == 'FAIL' and notrun:
        summary += ' (and %s not run)' % ', '.join(notrun)
    return result('secrets', status, summary, findings, {'tools': tools, 'by_rule': dict(by_rule.most_common())})


# 4 formats ----------------------------------------------------------------------------------------------------------

MAGIC = [
    (b'\xfe\xed\xfa\xce', 'mach-o'), (b'\xfe\xed\xfa\xcf', 'mach-o'), (b'\xce\xfa\xed\xfe', 'mach-o'),
    (b'\xcf\xfa\xed\xfe', 'mach-o'), (b'\xca\xfe\xba\xbe', 'mach-o-fat-or-java-class'), (b'\xbe\xba\xfe\xca', 'mach-o-fat'),
    (b'\x7fELF', 'elf'), (b'!<arch>\n', 'ar-archive'), (b'PK\x03\x04', 'zip'), (b'PK\x05\x06', 'zip'),
    (b'\x1f\x8b', 'gzip'), (b'\xfd7zXZ\x00', 'xz'), (b'BZh', 'bzip2'), (b'\x28\xb5\x2f\xfd', 'zstd'),
    (b'7z\xbc\xaf\x27\x1c', '7z'), (b'Rar!\x1a\x07', 'rar'), (b'bvx', 'lzfse'), (b'AEA1', 'apple-encrypted-archive'),
    (b'pbzx', 'pbzx'), (b'yaa1', 'apple-archive'), (b'AA01', 'apple-archive'), (b'BOMStore', 'bom'),
    (b'\x00\x01\x00\x00\x00', 'truetype-font'), (b'OTTO', 'opentype-font'), (b'true', 'truetype-font'),
    (b'ttcf', 'font-collection'), (b'wOFF', 'woff-font'), (b'wOF2', 'woff-font'), (b'bplist', 'binary-plist'),
    (b'SQLite format 3\x00', 'sqlite'), (b'%PDF-', 'pdf'), (b'\x89PNG\r\n\x1a\n', 'png'), (b'\xff\xd8\xff', 'jpeg'),
    (b'GIF87a', 'gif'), (b'GIF89a', 'gif'), (b'II*\x00', 'tiff'), (b'MM\x00*', 'tiff'), (b'BM', 'bmp?'),
    (b'\x00\x00\x01\x00', 'ico'), (b'icns', 'icns'), (b'MZ', 'pe-exe?'),
]


def file_format(data):
    """A name for what the leading bytes say the file is, or None for text."""
    head = data[:16]
    for magic, name in MAGIC:
        if head.startswith(magic):
            if name in ('bmp?', 'pe-exe?', 'bzip2', 'lzfse') and b'\0' not in data[:512]:
                continue   # two or three letters at the start of a text file are not a format
            return name
    if head.startswith(b'RIFF') and data[8:12] in (b'WEBP', b'WAVE', b'AVI '):
        return 'riff-' + data[8:12].decode().strip().lower()
    if data[4:8] == b'ftyp':
        return 'iso-media'
    if b'\0' in data[:8192]:
        return 'binary-data'
    return None


def load_allowed(text):
    """lines: path<TAB or spaces>sha256 ; # comments."""
    allowed = {}
    for line in text.splitlines():
        line = line.split('#', 1)[0].strip()
        if line:
            parts = line.split()
            if len(parts) == 2:
                allowed[parts[0]] = parts[1]
    return allowed


def check_formats(files, allowed):
    findings, seen = [], collections.Counter()
    for p, data in sorted(files.items()):
        if data is None:
            continue
        fmt = file_format(data)
        if fmt is None:
            continue
        seen[fmt] += 1
        if allowed.get(p) == hashlib.sha256(data).hexdigest():
            continue
        findings.append({'path': p, 'what': fmt, 'size': len(data)})
    return result('formats', 'FAIL' if findings else 'PASS',
                  'files=%d non_text=%d refused=%d%s' % (len(files), sum(seen.values()), len(findings),
                                                          (' (' + ', '.join('%s %d' % kv for kv in seen.most_common()) + ')') if seen else ''),
                  findings, {'by_format': dict(seen)})


# 5 pr_check inside the export ---------------------------------------------------------------------------------------

LINE = re.compile(r'PR-CHECK tests (PASS|FAIL) suite=(\S+) unittest=(\d+) scripts=(\d+) (\d+)s')


def parse_counts(text):
    """{suite: (unittests, scripts, status)} from pr_check output."""
    return {m.group(2): (int(m.group(3)), int(m.group(4)), m.group(1)) for m in LINE.finditer(text)}


def read_suites_file(out):
    """(suites, lint_roots) from the export's own canon/ci/suites.json (its public section), or None when there is none."""
    f = Path(out) / SUITES_PATH
    if not f.is_file():
        return None
    d = json.loads(f.read_text())['public']
    return list(d['suites']), list(d['lint_roots'])


def read_suites(pr_check_py):
    """SUITES and LINT_ROOTS of an exported pr_check.py, read without running it."""
    import ast
    tree = ast.parse(pr_check_py)
    got = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id in ('SUITES', 'LINT_ROOTS'):
            got[node.targets[0].id] = list(ast.literal_eval(node.value))
    if 'SUITES' not in got:
        raise Refuse('the exported pr_check.py has no SUITES list')
    return got['SUITES'], got.get('LINT_ROOTS', [])


def load_own_pr_check():
    """canon/ci/pr_check.py next to this file (the private tree's own check), imported for its slot code; None when it cannot be."""
    try:
        spec = importlib.util.spec_from_file_location('own_pr_check', HERE / 'pr_check.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except (OSError, SystemExit, SyntaxError):
        return None


def machine_slot_dir():
    """The folder the machine's pr_check slots live in (the same default and the same variable as pr_check.py)."""
    return Path(os.environ.get('FROSTLINE_PR_CHECK_SLOT_DIR') or '/tmp/frostline-pr-check-slots')


def take_machine_slot(note=say):
    """One of the machine's pr_check slots, held for the whole inner run, so an export queues like any other check and the
    two slots are never three. -> (lock file or None, text saying what happened). Not taken when this export already runs inside
    a check that holds one, or when this tree's pr_check has no slots (a ref older than the slot change)."""
    if os.environ.get('FROSTLINE_PR_CHECK_SLOT_HELD'):
        return None, 'inside a check that holds a slot'
    pc = load_own_pr_check()
    if pc is None or not hasattr(pc, 'take_slot'):
        return None, 'this pr_check has no slots'
    got = pc.take_slot(getattr(pc, 'SLOT_WAIT', 3600), note)
    if got is None:
        raise Refuse('no pr_check slot came free in %ds (two runs at a time on this machine); nothing was tested' % getattr(pc, 'SLOT_WAIT', 3600))
    return got[0], 'slot %s of %s taken after %ds in the queue' % (got[1], getattr(pc, 'SLOTS', 2), got[2])


def sandbox_argv(mode, out, home):
    """bwrap with the home folders hidden, so a test that reads a private path by absolute name fails instead of passing.
    The machine's slot folder is bound in at the same path: /tmp is empty inside, so without it the inner check would queue
    against its own private slot folder and never meet the machine's slots."""
    if mode == 'none' or (mode == 'auto' and not shutil.which('bwrap')):
        return [], 'none'
    if not shutil.which('bwrap'):
        raise Refuse('--isolate bwrap: bwrap is not installed')
    slots = machine_slot_dir()
    slots.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(slots, 0o1777)     # as pr_check.py makes it: every account on the box queues here
    except OSError:
        pass
    return ['bwrap', '--ro-bind', '/', '/', '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/home', '--tmpfs', '/tmp', '--tmpfs', '/var/tmp',
            '--bind', str(out), str(out), '--bind', str(slots), str(slots), '--setenv', 'HOME', '/tmp/home', '--dir', '/tmp/home',
            '--die-with-parent', '--chdir', str(out)], 'bwrap (home folders hidden, /tmp and /var/tmp empty, only the export and the slot folder visible)'


def check_pr_check(out, private_counts, isolate, log_dir, only=None, slot=True):
    pr = out / 'canon/ci/pr_check.py'
    if not pr.is_file():
        return result('pr_check', 'FAIL', 'canon/ci/pr_check.py is not in the export (add it to the whitelist)')
    suites, lint_roots = read_suites_file(out) or read_suites(pr.read_text())
    present = [s for s in suites if (out / s / 'tests').is_dir() and (not only or s in only)]
    absent = [s for s in suites if not (out / s / 'tests').is_dir()]
    box, how = sandbox_argv(isolate, out, None)
    lock, slot_note = take_machine_slot() if slot else (None, 'not asked for')
    try:
        return _check_pr_check(out, private_counts, isolate, log_dir, only, suites, lint_roots, present, absent, box, how, slot_note, lock is not None)
    finally:
        if lock is not None:
            lock.close()


def _check_pr_check(out, private_counts, isolate, log_dir, only, suites, lint_roots, present, absent, box, how, slot_note, held):
    own_suites_file = (out / SUITES_PATH).is_file()   # defined here: this function, not check_pr_check, uses it
    findings, counts, t0 = [], {}, time.time()
    child_env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', FROSTLINE_PR_CHECK_SLOT_DIR=str(machine_slot_dir()))
    if held:
        child_env['FROSTLINE_PR_CHECK_SLOT_HELD'] = '1'   # the inner runs use the slot this export holds
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    def go(args, label, boxed=True):
        r = run((box if boxed else []) + [sys.executable, '-B', 'canon/ci/pr_check.py'] + args, cwd=out, env=child_env)
        text = (r.stdout + r.stderr).decode(errors='replace')
        (log_dir / ('pr_check-export-%s.log' % label)).write_text(text)
        return r.returncode, text

    # An older ref has no suites.json: its `pr_check.py --lint` refuses to start when SUITES names a folder that is not exported,
    # so the lint function of the exported file is called directly (the same ruff, the same roots).
    if own_suites_file:   # the export carries its own suites.json: its pr_check starts as it is
        r = run(box + [sys.executable, '-B', 'canon/ci/pr_check.py', '--lint'], cwd=out, env=child_env)
    else:
        r = run(box + [sys.executable, '-B', '-c',
                       "import importlib.util, os, sys; s = importlib.util.spec_from_file_location('pr_check', 'canon/ci/pr_check.py'); "
                       "m = importlib.util.module_from_spec(s); s.loader.exec_module(m); sys.exit(m.lint(dict(os.environ)))"],
                cwd=out, env=child_env)
    text = (r.stdout + r.stderr).decode(errors='replace')
    (log_dir / 'pr_check-export-lint.log').write_text(text)
    rc = r.returncode
    absent_lint = [r for r in lint_roots if not (out / r).exists()]
    lint = {'rc': rc, 'roots_missing_in_export': absent_lint}
    if rc != 0:
        findings.append({'path': 'lint', 'what': 'pr_check --lint exit %d (%s)' % (rc, ' '.join(text.strip().splitlines()[-1:]))})
    suite_rows, sandbox_only = {}, {}
    for s in present:
        rc, text = go(['--suite', s], s.replace('/', '_'))
        got = parse_counts(text).get(s)
        suite_rows[s] = {'rc': rc, 'unittest': got[0] if got else 0, 'scripts': got[1] if got else 0}
        if rc != 0 and box:
            # The sandbox maps other users' files to uid 65534 and hides the home folders. A failure that is gone without it is
            # listed as sandbox-only: a test that needs a uid it cannot have, or one that reads a private path by absolute name.
            heads_boxed = re.findall(r'^(?:ERROR|FAIL): (.*)$', text, re.M)
            rc2, text2 = go(['--suite', s], s.replace('/', '_') + '-unboxed', boxed=False)
            heads_plain = set(re.findall(r'^(?:ERROR|FAIL): (.*)$', text2, re.M))
            only = [h for h in heads_boxed if h not in heads_plain]
            if only:
                sandbox_only[s] = [h.split(' ')[0] for h in only]
            got = parse_counts(text2).get(s)       # what counts is the run without the sandbox
            suite_rows[s] = {'rc': rc2, 'unittest': got[0] if got else 0, 'scripts': got[1] if got else 0}
            if rc2 == 0:
                continue
            rc, text = rc2, text2
        if rc != 0:
            heads = re.findall(r'^(?:ERROR|FAIL): (.*)$', text, re.M)
            tail = [l for l in text.strip().splitlines() if l.startswith('PR-CHECK')][-1:]
            findings.append({'path': s, 'what': 'suite failed (exit %d): %d failing tests; %s' % (rc, len(heads), ' '.join(tail)[:300]),
                             'tests': heads[:60]})
    lost = []
    for s, (u, sc, st) in sorted((private_counts or {}).items()):
        if s in suite_rows:
            e = suite_rows[s]
            if e['unittest'] + e['scripts'] < u + sc or e['unittest'] < u:
                findings.append({'path': s, 'what': 'fewer tests in the export: unittest %d scripts %d, private run unittest %d scripts %d' % (e['unittest'], e['scripts'], u, sc)})
        else:
            lost.append({'suite': s, 'private_unittest': u, 'private_scripts': sc})
    if private_counts is None:
        why = 'no --private-log: test counts not compared'
    else:
        why = 'compared with the private run'
    for s in absent:
        findings.append({'path': s, 'what': 'a pr_check suite whose folder is not in the export (private-only suite; its tests do not run publicly)'})
    status = 'PASS' if not findings else 'FAIL'
    if private_counts is None and status == 'PASS':
        status = 'NOT RUN'
    n_sb = sum(len(v) for v in sandbox_only.values())
    total = sum(r['unittest'] + r['scripts'] for r in suite_rows.values())
    summary = 'suites_run=%d of %d tests=%d suites_absent=%d lint_roots_absent=%d isolation=%s sandbox_only_failures=%d | %s | %s | %ds' % (
        len(present), len(suites), total, len(absent), len(absent_lint), how.split(' ')[0], n_sb, why, slot_note, time.time() - t0)
    return result('pr_check', status, summary, findings, {'suites': suite_rows, 'absent_suites': absent, 'lint': lint,
                                                          'isolation': how, 'slot': slot_note, 'private_only_suites': lost, 'sandbox_only': sandbox_only,
                                                          'logs': str(log_dir)})


# extra: the kit ------------------------------------------------------------------------------------------------------

KIT_MAP = (('frostline/runtime/', 'runtime/'), ('stack/', 'canon/stack/'), ('docs/', 'canon/docs/'),
           ('LICENSE', 'LICENSE'), ('THIRD-PARTY-NOTICES', 'THIRD-PARTY-NOTICES'))
KIT_GENERATED = {'stack/KIT-FILES.json', 'stack/core.json', 'stack/SOURCE-OFFER.json', 'KIT-MANIFEST.sha256'}


def check_kit(kit, rows, selected, files):
    """Informational: which kit files have a source in the tree, and are they exported with the same bytes?"""
    tree = {p: sha for _, _, sha, p in rows}
    exported = {p: blob_sha1(d) for p, d in files.items() if d is not None}
    cnt = collections.Counter()
    findings = []
    with tarfile.open(kit) as t:
        for m in t:
            if not m.isfile():
                continue
            name = m.name[2:] if m.name.startswith('./') else m.name
            if name in KIT_GENERATED:
                cnt['generated'] += 1
                continue
            src = next((dst + name[len(pre):] for pre, dst in KIT_MAP if name.startswith(pre) and (dst + name[len(pre):]) in tree), None)
            if src is None:
                cnt['no source in the tree (built or taken from a lab)'] += 1
                continue
            data = t.extractfile(m).read()
            if blob_sha1(data) != tree[src]:
                cnt['kit bytes differ from the tree'] += 1
                continue
            if src not in exported:
                cnt['source in the tree, same bytes, NOT exported'] += 1
                findings.append({'path': src, 'what': 'kit file (%s) has this source, same bytes, but it is not exported' % name})
            elif exported[src] != tree[src]:
                cnt['exported with other bytes'] += 1
                findings.append({'path': src, 'what': 'exported bytes differ from the tree'})
            else:
                cnt['exported, same bytes'] += 1
    return result('kit', 'FAIL' if findings else 'PASS', ', '.join('%s=%d' % kv for kv in cnt.most_common()), findings,
                  {'counts': dict(cnt)})


# repo ---------------------------------------------------------------------------------------------------------------

def check_repo(out, selected, env, generated=None):
    """The export folder is a fresh repository: one commit, no remote, no alternates, only blobs the whitelist exported."""
    g = ['git', '-C', str(out)]
    findings = []
    commits = run(g + ['rev-list', '--all'], env=env).stdout.split()
    if len(commits) != 1:
        findings.append({'path': '.git', 'what': '%d commits (want 1)' % len(commits)})
    parents = run(g + ['rev-list', '--parents', '-n1', 'HEAD'], env=env).stdout.split()
    if len(parents) != 1:
        findings.append({'path': '.git', 'what': 'the commit has a parent'})
    if run(g + ['remote'], env=env).stdout.strip():
        findings.append({'path': '.git/config', 'what': 'a remote is configured'})
    cfg = (out / '.git/config').read_text()
    if re.search(r'url\s*=|\[remote|\[submodule|insteadof', cfg, re.I):
        findings.append({'path': '.git/config', 'what': 'config names a remote or url'})
    if (out / '.git/objects/info/alternates').exists():
        findings.append({'path': '.git/objects/info/alternates', 'what': 'borrows objects from another repository'})
    if run(g + ['for-each-ref'], env=env).stdout.decode().count('\n') != 1:
        findings.append({'path': '.git', 'what': 'more than one ref'})
    objs = run(g + ['cat-file', '--batch-all-objects', '--batch-check'], env=env).stdout.decode().splitlines()
    blobs = {l.split()[0] for l in objs if l.split()[1] == 'blob'}
    allowed = {sha for _, _, sha, _ in selected} | {blob_sha1(d) for d in (generated or {}).values()}
    # the manifest blob and nothing else: any other blob is a file the whitelist did not export
    stray = blobs - allowed
    manifest = run(g + ['rev-parse', 'HEAD:' + MANIFEST], env=env).stdout.decode().strip()
    stray.discard(manifest)
    for sha in sorted(stray)[:20]:
        findings.append({'path': '.git', 'what': 'a blob that is not an exported file (%s)' % sha[:8]})
    return result('repo', 'FAIL' if findings else 'PASS',
                  'commits=%d blobs=%d exported_files=%d stray=%d remote=none' % (len(commits), len(blobs), len(selected), len(stray)), findings)


# ---------------------------------------------------------------------------------------------------------- manifest

def write_manifest(out, label, files, whitelist_text, generated=()):
    paths = {p: hashlib.sha256(d).hexdigest() for p, d in sorted(files.items()) if d is not None}
    tree_hash = hashlib.sha256(''.join('%s %s\n' % (h, p) for p, h in paths.items()).encode()).hexdigest()
    m = {'format': FORMAT, 'source': label, 'files': len(paths), 'tree_sha256': tree_hash,
         'whitelist_sha256': hashlib.sha256(whitelist_text.encode()).hexdigest(), 'generated': sorted([MANIFEST, *generated]),
         'checks': 'not recorded (report mode)', 'paths': paths}
    (out / MANIFEST).write_text(json.dumps(m, indent=1, sort_keys=True) + '\n')
    return m


# ------------------------------------------------------------------------------------------------------------- main

def install_scanners(dest):
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    pins, key = scanner_pins(), platform_key()
    for name in ('gitleaks', 'trufflehog'):
        p = pins[name]
        url = p['url'][key]
        data = urllib.request.urlopen(url, timeout=180).read()
        if hashlib.sha256(data).hexdigest() != p['tarball_sha256'][key]:
            raise Refuse('%s tarball sha256 does not match the pin; nothing installed' % name)
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            member = t.getmember(name)
            (dest / name).write_bytes(t.extractfile(member).read())
        os.chmod(dest / name, 0o755)
        got = hashlib.sha256((dest / name).read_bytes()).hexdigest()
        if got != p['binary_sha256'].get(key):
            raise Refuse('%s binary sha256 does not match the pin for %s' % (name, key))
        say('installed %s %s into %s' % (name, p['version'], dest))


def print_report(results, label):
    say('EXPORT-REPORT %s' % label)
    for r in results:
        say('CHECK %-9s %-7s %s' % (r['check'], r['status'], r['summary']))
        for f in r['findings'][:SHOW]:
            extra = ' %s' % f['kinds'] if 'kinds' in f else ''
            say('    %s%s: %s%s' % (f['path'], (':%s' % f['line']) if f.get('line') else '', f.get('what') or f.get('rule'), extra))
        if len(r['findings']) > SHOW:
            say('    ... %d more in the report file' % (len(r['findings']) - SHOW))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--ref')
    ap.add_argument('--out')
    ap.add_argument('--report', action='store_true', help='report mode: print every failure, exit 0, keep the folder')
    ap.add_argument('--git-dir')
    ap.add_argument('--whitelist', help='a whitelist file instead of canon/ci/export/WHITELIST read from REF')
    ap.add_argument('--words', default=str(REPO / 'canon/valtools/common/scrub-words.json'))
    ap.add_argument('--emails', help='reviewed e-mail addresses (default: canon/ci/export/EMAILS-REVIEWED read from REF)')
    ap.add_argument('--scanners', help='folder holding the pinned gitleaks and trufflehog (default: PATH)')
    ap.add_argument('--private-log', action='append', default=[], help='a private pr_check run to compare test counts with (repeatable)')
    ap.add_argument('--kit', help='also compare with this sealed kit tar (informational)')
    ap.add_argument('--isolate', choices=('auto', 'bwrap', 'none'), default='auto')
    ap.add_argument('--label', help='the name recorded as the source in the manifest (default: REF as given)')
    ap.add_argument('--report-file', help='JSON report path (default: OUT.report.json, beside OUT)')
    ap.add_argument('--skip-pr-check', action='store_true')
    ap.add_argument('--suite', action='append', help='run only this pr_check suite in the export (repeatable; for iterating)')
    ap.add_argument('--install-scanners', metavar='DIR')
    a = ap.parse_args(argv)
    try:
        if a.install_scanners:
            install_scanners(a.install_scanners)
            return 0
        if not a.ref or not a.out:
            raise Refuse('--ref and --out are required')
        git = gitcmd(a.git_dir)
        out = check_out(a.out)
        rows = ls_tree(git, a.ref)
        try:
            wl_bytes = Path(a.whitelist).read_bytes() if a.whitelist else cat_file(git, a.ref, WHITELIST_PATH)
        except OSError as e:
            raise Refuse('cannot read the whitelist: %s' % e)
        if wl_bytes is None:
            raise Refuse('%s is not in %s (pass --whitelist FILE)' % (WHITELIST_PATH, a.ref))
        wl_text = wl_bytes.decode()
        rules = parse_whitelist(wl_text)
        selected, refused, unused = select(rows, rules)
        generated = generated_files(git, a.ref)
        # a rule that covers the private suites.json (a folder rule, a pattern) must not export it: the generated copy replaces it
        selected = [r for r in selected if r[3] not in generated]
        allowed = load_allowed((cat_file(git, a.ref, 'canon/ci/export/FORMATS-ALLOWED') or b'').decode())
        emails_text = Path(a.emails).read_text() if a.emails else (cat_file(git, a.ref, 'canon/ci/export/EMAILS-REVIEWED') or b'').decode()
        private = None
        for lf in a.private_log:
            private = dict(private or {}, **parse_counts(Path(lf).read_text()))
        report_file = Path(a.report_file) if a.report_file else Path(str(out) + '.report.json')
        if report_file.absolute().is_relative_to(out):
            raise Refuse('the report file must be outside the export folder')
    except Refuse as e:
        print('EXPORT CANNOT RUN: %s' % e, file=sys.stderr)
        return 2

    label = a.label or a.ref
    results = []
    created = not out.exists()
    try:
        write_export(git, a.ref, selected, out)
        write_generated(out, generated)
        files = walk(out)
        results.append(check_paths(out, selected, refused, unused, files, generated))
        results.append(check_scrub(files, a.words))
        with tempfile.NamedTemporaryFile('w', suffix='.emails', delete=False) as tf:
            tf.write(emails_text)
        try:
            results.append(check_secrets(out, files, tf.name, a.scanners))
        finally:
            os.unlink(tf.name)
        results.append(check_formats(files, allowed))
        write_manifest(out, label, files, wl_text, generated)
        env = git_init(out, 'export of %s' % label)
        results.append(check_repo(out, selected, env, generated))
        if a.skip_pr_check:
            results.append(result('pr_check', 'NOT RUN', '--skip-pr-check'))
        else:
            log_dir = Path(str(out) + '.logs')
            results.append(check_pr_check(out, private, a.isolate, log_dir, a.suite))
            dirt = run(['git', '-C', str(out), 'status', '--porcelain', '--ignored'], env=env).stdout.decode().splitlines()
            if dirt:
                results[-1]['findings'].append({'path': '.', 'what': 'pr_check changed the export folder: %d entries (first: %s)' % (len(dirt), dirt[0][3:80])})
                results[-1]['status'] = 'FAIL'
                run(['git', '-C', str(out), 'clean', '-fdxq'], env=env)
                run(['git', '-C', str(out), 'checkout', '-q', '--', '.'], env=env)
        if a.kit:
            results.append(check_kit(a.kit, rows, selected, files))
    except Refuse as e:
        if created and out.exists():
            shutil.rmtree(out)
        print('EXPORT CANNOT RUN: %s' % e, file=sys.stderr)
        return 2

    five = [r for r in results if r['check'] in ('paths', 'scrub', 'secrets', 'formats', 'pr_check', 'repo')]
    ok = all(r['status'] == 'PASS' for r in five)
    report = {'format': FORMAT, 'source': label, 'mode': 'report' if a.report else 'strict', 'files': len(files),
              'whitelist_rules': len(rules), 'passed': ok, 'checks': results}
    report_file.write_text(json.dumps(report, indent=1, sort_keys=True) + '\n')
    print_report(results, label)
    say('EXPORT %s: %d files in %s; report %s; whitelist rules %d' % ('PASS' if ok else 'NOT CLEAN', len(files), out, report_file, len(rules)))
    if a.report:
        return 0
    if not ok:
        shutil.rmtree(out)
        say('strict mode: a check failed or did not run; the folder was removed')
        return 1
    final = dict(json.loads((out / MANIFEST).read_text()), checks={r['check']: r['status'] for r in results})
    (out / MANIFEST).write_text(json.dumps(final, indent=1, sort_keys=True) + '\n')
    run(['git', '-C', str(out), 'add', '-A', '-f'], env=env)
    run(['git', '-C', str(out), '-c', 'commit.gpgsign=false', 'commit', '-q', '--amend', '--no-verify', '-m', 'export of %s' % label], env=env)
    return 0


if __name__ == '__main__':
    sys.exit(main())
