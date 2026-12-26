#!/usr/bin/env python3
"""export.py: write the public tree from a private ref, by an explicit whitelist, and run the five refusals on it.

  export.py --ref REF --out DIR --version X.Y.Z [--report] [--git-dir DIR] [--whitelist FILE] [--words FILE]
            [--scanners DIR] [--private-log FILE ...] [--kit KIT.tar] [--isolate auto|bwrap|none]
            [--report-file FILE] [--skip-pr-check]
  export.py --install-scanners DIR        # gitleaks and trufflehog into DIR, no sudo, tarballs checked against the pins

Design: a private note. Step 1 of its order: this is the REPORT MODE tool. It never adds a remote and never
pushes, and it reads no network but --install-scanners' download. Publishing is a different command that does not exist yet.

Version. `--version X.Y.Z` (X.Y.Z.N for a patch label) is REQUIRED: the release the export is cut for. Any commit exports,
tagged or not (the canary exports its candidate before a tag exists). The export writes the release claim, the version and
the full id of the commit REF names, as canon/darling/series-at.json (core_public.py series-at, run in the export after the
scrub; series_record): core_public.py's builds read release_series true and series_release X.Y.Z from it, the seal carries
both into the kit (stack/core.json darling_tree), and release.py promote tags the commit only when the kit's claim is the tag's
version and the canary receipt's commit.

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
       6 workflows no exported workflow names a self-hosted runner (or any runner that is not a plain hosted label), uses
                   pull_request_target or workflow_run, lacks workflow-level `permissions`, or grants more than read on
                   contents and pull-requests (numbered 6: it was added after the first five)
       7 licences  `canon/stack/legal/gen_legal.py --check` on DIR's own copy: THIRD-PARTY-NOTICES is what components.json
                   generates, and every Go module a kit program links (its module graph: go list -deps, so the Go toolchain is
                   needed), every vendored module and every third-party licence file is in a component. A missing notice fails.
       5 pr_check  `canon/ci/pr_check.py` inside DIR, suite by suite (the suites whose folder is exported), and the number of
                   tests per suite compared with a private run's log (--private-log); fewer in the export is a failure
  3. --report prints every failure and exits 0 (the mode to use today). Without it, one failed or not-run check exits 1 and
     DIR is removed. "Not run" (a scanner is missing, the word list is missing) is never a pass.
     Either mode keeps DIR only when the scanner ran and found nothing: checks 2 (scrub words) and 3 (secrets, gitleaks and
     trufflehog included) both PASS (scanner_clean). On a hit, or when either did not run, DIR is removed, --report or not.
     --skip-pr-check only leaves out check 5, the export's own test suites: that is not the scanner, so a --report run with it
     keeps DIR when the scanner is clean; in strict mode its NOT RUN fails the export and removes DIR as any not-run check.

The whitelist is `canon/ci/export/WHITELIST` read from REF (or --whitelist). One rule per line: a folder (ends in /), a
pattern (has *), or one file. There is NO exclusion line: a path is exported only if a line names it, so a new folder is
private until a reviewed PR adds it. A rule that matches no tracked file is an error (a stale line is a silent skip).

Label. `--label NAME` is the only variable part of the manifest and of the export's one commit message. It is REQUIRED in strict
mode (report mode uses the word `report`); it is refused when it looks like a commit id (7 to 40 hex characters), contains `/`
(a branch name), has anything but letters, digits and . _ + -, or matches a scrub word. No default is taken from the ref.

Findings. A secret finding is accepted only by the sha256 of its matched text, in canon/ci/export/FINDINGS-REVIEWED (`tool rule
sha256 reason`): a changed value is refused again. E-mail addresses at reserved names (example.com/.org/.net, .invalid, .test,
.example, .localhost) need no entry; others need one in EMAILS-REVIEWED. `canon/ci/export/WAITING` (owner | glob | reason,
private, never exported) names who clears each remaining finding by path; the report separates what waits from what is
actionable now. Strict mode ignores it: any finding fails.

Exit 0 = report written (or every check passed), 1 = a check failed in strict mode, 2 = could not run (bad arguments, no
--version, the output folder is not empty or is inside a git work tree, REF unreadable)."""
import argparse
import base64
import binascii
import collections
import fnmatch
import gzip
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
import tokenize
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
FORMAT = 1
MANIFEST = 'EXPORT-MANIFEST.json'
WHITELIST_PATH = 'canon/ci/export/WHITELIST'
FINDINGS_PATH = 'canon/ci/export/FINDINGS-REVIEWED'
WAITING_PATH = 'canon/ci/export/WAITING'
OWNERS = ('rename', 'recipe', 'headers', 'founder', 'release')
SUITES_PATH = 'canon/ci/suites.json'   # the one GENERATED file of an export: the private file's `public` section only
# The one exported file whose generator stays private (root 12-13): it is exported only when its bytes are what the
# generator writes at REF from these inputs, so no other file can ride under its name.
OWN_RECORD = 'canon/stack/capabilities/iphone-17.capabilities.plist'
OWN_RECORD_INPUTS = ('canon/stack/capabilities/make_capabilities.py', 'canon/stack/capabilities/keys.json',
                     'canon/stack/devices/iphone-17.json', 'runtime/app-runner/device_profile.py')
AUTHOR = ('Frostline contributors', 'contributors@frostline.invalid')   # placeholder until root names the public identity
NEUTRAL = {'GIT_AUTHOR_NAME': AUTHOR[0], 'GIT_AUTHOR_EMAIL': AUTHOR[1], 'GIT_COMMITTER_NAME': AUTHOR[0],
           'GIT_COMMITTER_EMAIL': AUTHOR[1], 'GIT_AUTHOR_DATE': '2000-01-01T00:00:00Z',
           'GIT_COMMITTER_DATE': '2000-01-01T00:00:00Z'}
SHOW = 25     # paths listed per check in the printed report (the JSON report has all)


class Refuse(Exception):
    """The tool cannot run as asked (exit 2). `path`: the exported file it is about, when it is about one (transform_files)."""
    path = None


def say(msg=''):
    print(msg, flush=True)


# --------------------------------------------------------------------------------------------------------------- git

def gitcmd(git_dir):
    # replace refs never change what is read: a refs/replace/* twin would hide the object a push sends
    return ['git', '--no-replace-objects'] + (['--git-dir', str(git_dir)] if git_dir else ['-C', str(REPO)])


def no_git_env(**extra):
    """the caller's environment without anything it set for git (GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE, GIT_OBJECT_DIRECTORY,
    GIT_CONFIG_*, ...): every git the export runs names its repository itself, and a caller's GIT_DIR once took an export's
    commit into its own repository"""
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(extra)
    return env


def run(argv, **kw):
    kw.setdefault('env', no_git_env())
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


def reviewed_lists_ref(git, ref, reviewed_ref):
    """the commit the reviewed lists (FINDINGS-REVIEWED, EMAILS-REVIEWED, FORMATS-ALLOWED) are read from, as a full id: REF, or
    --reviewed-ref when it is a commit that holds REF and that the main line holds (origin/main where the clone has one, else
    main): a later review of the same history, never a side branch's lists nor a missing ref's empty ones"""
    def commit(name):
        r = run(git + ['rev-parse', '--verify', '-q', name + '^{commit}'])
        return r.stdout.decode().strip() if r.returncode == 0 else ''
    sha = commit(reviewed_ref or ref)
    if not sha:
        raise Refuse('%s is not a commit' % (reviewed_ref or ref))
    if reviewed_ref:
        main = commit('refs/remotes/origin/main') or commit('refs/heads/main')
        if not main:
            raise Refuse('--reviewed-ref needs origin/main or main to check it against')
        if run(git + ['merge-base', '--is-ancestor', ref, sha]).returncode:
            raise Refuse('--reviewed-ref %s does not hold REF %s' % (reviewed_ref, ref))
        if run(git + ['merge-base', '--is-ancestor', sha, main]).returncode:
            raise Refuse('--reviewed-ref %s is not on the main line (%s): its lists are not reviewed' % (reviewed_ref, main[:12]))
    return sha


def blob_sha1(data):
    return hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()


# ------------------------------------------------------------------------------------------------------------- label

def check_label(label, words_file=None):
    """Raises Refuse unless LABEL is safe to print in a public manifest and commit message."""
    if re.fullmatch(r'[0-9a-fA-F]{7,40}', label):
        raise Refuse('--label %r looks like a commit id: a public label never is one' % label)
    if '/' in label:
        raise Refuse('--label %r contains / (it looks like a branch name)' % label)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,63}', label):
        raise Refuse('--label %r: letters, digits and . _ + - only, 1 to 64 characters, starting with a letter or digit' % label)
    if words_file and Path(words_file).is_file():
        sc = load_scrub()
        try:
            _, (names, rx) = sc.load_words(words_file)
        except sc.CannotRun:
            return
        if rx.search(label.encode()):
            raise Refuse('--label %r matches a scrub word' % label)


# ------------------------------------------------------------------------------------------ reviewed findings, waiting

def load_reviewed(text):
    """{(tool, rule, sha256): reason}. One finding per line: `tool rule sha256 reason`."""
    out = {}
    for n, line in enumerate(text.splitlines(), 1):
        line = line.split('#', 1)[0].strip() if not line.lstrip().startswith('#') else ''
        if not line:
            continue
        parts = line.split(None, 3)
        if len(parts) < 4 or not re.fullmatch(r'[0-9a-f]{64}', parts[2]):
            raise Refuse('FINDINGS-REVIEWED line %d: want `tool rule sha256(64 hex) reason`' % n)
        out[(parts[0], parts[1], parts[2])] = parts[3]
    return out


def load_waiting(text):
    """[(owner, glob, reason)] from `owner | glob | reason` lines."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        parts = [x.strip() for x in line.split('|', 2)]
        if len(parts) != 3 or parts[0] not in OWNERS or not parts[1]:
            raise Refuse('WAITING line %d: want `owner | glob | reason` with owner one of %s' % (n, ', '.join(OWNERS)))
        out.append(tuple(parts))
    return out


def annotate_waiting(results, waiting):
    """Marks each path-based finding of scrub, secrets and formats with the owner who clears it; -> (waiting by owner, actionable
    count per check, entries that matched nothing)."""
    used, by_owner, actionable = set(), collections.Counter(), collections.Counter()
    for r in results:
        if r['check'] not in ('scrub', 'secrets', 'formats'):
            continue
        for f in r['findings']:
            hit = next((w for w in waiting if covers(w[1], f['path'])), None)
            if hit:
                f['waiting'] = hit[0]
                used.add(hit)
                by_owner[(r['check'], hit[0])] += 1
            else:
                actionable[r['check']] += 1
    return by_owner, actionable, [w for w in waiting if w not in used]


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


SERIES_AT_PATH = 'canon/darling/series-at.json'   # the release claim every export writes (series_record)
# Private-only trees no WHITELIST line may cover: the word scan cleans their text, so a widened line would
# otherwise pass every check. NEVER_EXPORT_EXCEPT names the public parts of those trees the WHITELIST exports on purpose.
NEVER_EXPORT = ('canon/valtools/', 'canon/infra/', 'canon/proofs/', 'infra/', 'qualification/')
NEVER_EXPORT_EXCEPT = ('canon/valtools/paritylab/app/',)


def never_exported(path):
    """why PATH may never be exported (a private-only tree, a security read, or Python bytecode), or None"""
    if path.startswith(NEVER_EXPORT) and not path.startswith(NEVER_EXPORT_EXCEPT):
        return 'is in a private-only tree (%s)' % next(t for t in NEVER_EXPORT if path.startswith(t))
    if re.fullmatch(r'SEC-.*\.md', path.rsplit('/', 1)[-1]):
        return 'is a security read (SEC-*.md)'
    parts = path.split('/')
    if path.endswith(('.pyc', '.pyo')) or ('__pycache__' in parts[:-1] and 'testdata' not in parts):
        # bytecode is a build product of someone's own Python, never source: public PR 1 (12-18) carried four from a local
        # run. A testdata folder may hold a __pycache__ folder on purpose (an autopsy discovery fixture does), never bytecode.
        return 'is Python bytecode or a __pycache__ folder (.pyc, .pyo)'
    return None
VERSION_RE = re.compile(r'\d+\.\d+\.\d+(?:\.\d+)?')   # core_public.py RELEASE_RE: X.Y.Z, or X.Y.Z.N for a patch label


def series_record(git, ref, out, version):
    """{SERIES_AT_PATH: bytes}: the release claim of the export, VERSION (--version, the release it is cut for) and the commit
    REF names (the source commit it was exported from), written by core_public.py's own `series-at`, run in the export after
    the scrub, so it also pins each series file and core.json as the export holds them. No tag is read: the canary exports a
    candidate commit before any tag exists, and release.py promote tags that commit only when the kit built from this export
    claims the same version and commit (claim_refusal). {} for an export without core_public.py (nothing in it reads a claim)."""
    tool = out / 'canon/darling/core_public.py'
    if not tool.is_file():
        return {}
    commit = run(git + ['rev-parse', '--verify', '--quiet', ref + '^{commit}']).stdout.decode().strip()
    if not re.fullmatch('[0-9a-f]{40}', commit):
        raise Refuse('%s is not a commit: the release claim names the commit it was exported from' % ref)
    r = run([sys.executable, '-I', '-B', str(tool.resolve()), 'series-at', '--release', version, '--private-commit', commit],
            cwd=str(out.resolve()))
    if r.returncode:
        raise Refuse('core_public.py series-at failed in the export: %s' % r.stderr.decode(errors='replace').strip()[-500:])
    return {SERIES_AT_PATH: (out / SERIES_AT_PATH).read_bytes()}


def own_record(git, ref):
    """{OWN_RECORD: the bytes make_capabilities.py writes at REF}, None when REF lacks an input or the generator fails"""
    with tempfile.TemporaryDirectory() as tmp:
        for path in OWN_RECORD_INPUTS:
            data = cat_file(git, ref, path)
            if data is None:
                return {OWN_RECORD: None}
            (Path(tmp) / path).parent.mkdir(parents=True, exist_ok=True)
            (Path(tmp) / path).write_bytes(data)
        r = run([sys.executable, '-I', '-B', str(Path(tmp) / OWN_RECORD_INPUTS[0])])
        return {OWN_RECORD: r.stdout if r.returncode == 0 else None}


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
    inside = run(['git', '--no-replace-objects', '-C', str(probe), 'rev-parse', '--is-inside-work-tree'])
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
        r = run(git[:1] + ['--literal-pathspecs'] + git[1:] + ['archive', '--format=tar', ref, '--'] + chunk)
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


GUNZIP_MAX = 512 << 20


def with_gunzip(files):
    """files plus, for each gzip member, its decompressed bytes under PATH!gunzip: the word and secret scans read inside a
    compressed fixture too (a .gz is otherwise opaque to them). One that will not decompress within GUNZIP_MAX is a Refuse."""
    out = dict(files)
    for p, data in sorted(files.items()):
        if data is None or not data.startswith(b'\x1f\x8b'):
            continue
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as g:
                raw = g.read(GUNZIP_MAX + 1)
        except (OSError, EOFError) as e:
            raise Refuse('%s: gzip that does not decompress (%s)' % (p, e))
        if len(raw) > GUNZIP_MAX:
            raise Refuse('%s: decompresses past %d MiB' % (p, GUNZIP_MAX >> 20))
        out[p + '!gunzip'] = raw
    return out


DECODE_MIN = 20   # an encoded run shorter than this is a word, a hash prefix or a flag, never a hidden sentence
_B64_RUN = re.compile(rb'(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/]{%d,}={0,2}(?![A-Za-z0-9+/=_-])' % DECODE_MIN)
_B64URL_RUN = re.compile(rb'(?<![A-Za-z0-9+/=_-])[A-Za-z0-9_-]{%d,}={0,2}(?![A-Za-z0-9+/=_-])' % DECODE_MIN)
_HEX_RUN = re.compile(rb'(?<![0-9A-Za-z])(?:[0-9A-Fa-f]{2}){%d,}(?![0-9A-Za-z])' % (DECODE_MIN // 2))
_ESC = rb'\\u[0-9A-Fa-f]{4}|\\x[0-9A-Fa-f]{2}|%[0-9A-Fa-f]{2}'
_TOKEN = re.compile(rb'[^\s"\'<>]{%d,}' % DECODE_MIN)
_ESC_ONE = re.compile(_ESC)


def b64_decode(run):
    """the bytes a base64 (or base64url) run stands for, or None: only a run that decodes and encodes back to itself counts, so
    a path or an identifier that merely looks like base64 is not read as one"""
    url = b'-' in run or b'_' in run
    body = run.rstrip(b'=')
    pad = b'=' * (-len(body) % 4)
    if len(body) % 4 == 1:
        return None
    try:
        raw = (base64.urlsafe_b64decode if url else base64.b64decode)(body + pad)
    except (binascii.Error, ValueError):
        return None
    again = (base64.urlsafe_b64encode if url else base64.b64encode)(raw)
    return raw if again.rstrip(b'=') == body else None


def _unescape(m):
    e = m.group(0)
    if e[:2] == b'\\u':
        return chr(int(e[2:], 16)).encode('utf-8', 'surrogatepass')
    return bytes([int(e[-2:], 16)])


def decoded_runs(data):
    """[(start, end, kind, decoded bytes)] for each base64, base64url, hex and \\u / \\x / %-escaped run of DECODE_MIN or more
    characters in DATA, gzip inside one taken out"""
    runs = []
    for kind, rx in (('b64', _B64_RUN), ('b64url', _B64URL_RUN)):
        for m in rx.finditer(data):
            if kind == 'b64url' and not re.search(rb'[-_]', m.group(0)):
                continue   # the same run as plain base64, read once
            raw = b64_decode(m.group(0))
            if raw is not None:
                runs.append((m.start(), m.end(), kind, raw))
    for m in _HEX_RUN.finditer(data):
        runs.append((m.start(), m.end(), 'hex', bytes.fromhex(m.group(0).decode())))
    if b'\\' in data or b'%' in data:
        for m in _TOKEN.finditer(data):
            if _ESC_ONE.search(m.group(0)):
                runs.append((m.start(), m.end(), 'escape', _ESC_ONE.sub(_unescape, m.group(0).replace(b'\\\\', b'\\'))))
    out = []
    for s, e, kind, raw in runs:
        if raw.startswith(b'\x1f\x8b'):
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as g:
                    raw = g.read(GUNZIP_MAX + 1)[:GUNZIP_MAX]
            except (OSError, EOFError):
                pass   # bytes that only start like gzip: scanned as they are
        out.append((s, e, kind, raw))
    return out


def with_decoded(files, depth=2):
    """files plus, for each file with encoded runs (decoded_runs), their decoded bytes joined by newlines under PATH!decoded,
    read again for runs inside them down to DEPTH levels: the word scan reads what a base64 field hides. Only the word scan
    reads these: the secret scanners would meet every made-up token a redaction corpus keeps encoded on purpose."""
    out = dict(files)
    layer = files
    for _ in range(depth):
        nxt = {}
        for p, data in sorted(layer.items()):
            if data is None:
                continue
            runs = decoded_runs(data)
            if runs:
                nxt[p + '!decoded'] = b'\n'.join(raw for _, _, _, raw in runs)
        out.update(nxt)
        layer = nxt
    return out


def source_path(path):
    """the file a scan entry (PATH!gunzip, PATH!decoded) was read from: the allows that cover that file cover what is inside it"""
    return path.split('!', 1)[0]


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


# ------------------------------------------------------------------------------------------------------ the transform

class Spec:
    """The transform's rules, from the same reviewed private file as the scrub words (canon/valtools/common/scrub-words.json):
      allow    [{literal, why, paths?, edge?}]  exact text that stays as it is: masked before the rewrites and before the gate,
                                                only as a whole token and where `edge` (a regular expression, optional) follows it,
                                                longest first; `paths` (the whitelist's path rules, optional) limits what the gate
                                                lets through to those files (SEC-3163 fold 4: the public repository's path, a
                                                licence line that names the handle). The transform masks every literal everywhere.
      drop     [{glob, category, why}]          exported paths removed (a folder ends in /, a pattern has *, else one file)
      rewrite  [{find, replace, category, why, paths?, scope?}]  byte regular expressions applied in order to every text file and
                                                to every path; `paths` (globs, optional) limits a rule to those files. A replacement
                                                that itself matches a scrub word is refused, so a rule cannot write what the gate
                                                refuses. `"scope": "comments"` limits a rule to the comment text of a file (see
                                                comment_spans: Python comments and docstrings, // and /* */ in C-like files, # in
                                                shell, YAML and unit files, all of a .md, a patch's commit message), never a path;
                                                a match cannot cross a comment's edge, a file of another type or one that does not
                                                lex is left as it is, and a rewrite that would change the code outside the comments
                                                is refused. String literals, data and code stay byte for byte.
      unpin    [{file, roots: {key: folder}, why}]  a JSON recipe (2-space indent, as canon/stack/core.json is) whose object under
                                                each key maps paths relative to the folder to digests: an entry for a file that is
                                                tracked at REF but not exported (the whitelist leaves it out or a drop removes it) is
                                                removed, so the public recipe pins only what the public tree has. A pin of a file
                                                REF does not track (made on a lab before a seal) stays, as in the private recipe.
      key_material [{path, sha256, why}]       one embedded private key (the secrets check's own `embedded-key` rule) that may
                                                ship: an exact exported path, no pattern, and the hash of that key's text, so another
                                                key, or this key anywhere else, is still refused. The why says what the key protects.
    A rule that matches nothing is a finding (a stale rule hides a change), like an unused whitelist line."""

    def __init__(self, doc, gate_rx):
        self.gate_rx = gate_rx
        net = (doc.get('kinds') or {}).get('network')
        self.net = re.compile(net.encode(), re.I) if net else None
        pattern = load_scrub().allow_pattern   # the scrub check's own token edges: one way to read an allow literal
        self.allow = sorted(((a['literal'].encode(), a.get('why', ''), a.get('paths'),
                              re.compile(pattern(a['literal'].encode(), a.get('edge'))))
                             for a in doc.get('allow', [])), key=lambda a: -len(a[0]))
        self.drop = [(d['glob'], d['category']) for d in doc.get('drop', [])]
        self.unpin = []
        for i, u in enumerate(doc.get('unpin', [])):
            try:
                roots = {k: v.rstrip('/') + '/' for k, v in u['roots'].items()}
                self.unpin.append((u['file'], roots))
            except (KeyError, AttributeError, TypeError) as e:
                raise Refuse('unpin rule %d: %s' % (i, e))
        self.key_material = {}
        for i, k in enumerate(doc.get('key_material', [])):
            path, digest, why = (k.get(f, '') if isinstance(k, dict) else '' for f in ('path', 'sha256', 'why'))
            if not path or path.endswith('/') or any(c in path for c in '*?[') or not re.fullmatch(r'[0-9a-f]{64}', digest) \
                    or not why.strip():
                raise Refuse('key_material rule %d: needs an exact file path, the sha256 of the key text and a why' % i)
            self.key_material[(path, digest)] = why
        self.rewrite = []
        for i, r in enumerate(doc.get('rewrite', [])):
            try:
                rx = re.compile(r['find'].encode())
            except (re.error, KeyError) as e:
                raise Refuse('rewrite rule %d: %s' % (i, e))
            rep = r['replace'].encode()
            if gate_rx is not None and gate_rx.search(self.mask(rep)):
                raise Refuse('rewrite rule %d (%s): its replacement matches a scrub word' % (i, r.get('category')))
            scope = r.get('scope')
            if scope not in (None, 'comments'):
                raise Refuse(f'rewrite rule {i}: scope {scope!r} is not "comments"')
            self.rewrite.append((rx, rep, r['category'], r.get('paths'), scope))
        # one pass decides whether a file needs the rules at all (most files do not); leading flags ((?i), (?ms)) become a scoped group
        parts = []
        for r in doc.get('rewrite', []):
            m = re.match(r'\(\?([aiLmsux]+)\)', r['find'])
            parts.append('(?%s:%s)' % (m.group(1), r['find'][m.end():]) if m else '(?:%s)' % r['find'])
        try:
            self.any = re.compile('|'.join(parts).encode()) if parts else None
        except re.error as e:
            raise Refuse('rewrite rules: they do not combine into one pattern (%s); give each flag at its rule\'s start' % e)
        for lit, _, paths, _ in self.allow:
            if not lit:
                raise Refuse('an empty allow literal')
            for g in paths or ():
                parse_whitelist(g)
        for g, _ in self.drop:
            parse_whitelist(g)   # the same path rules as the whitelist (no .., no absolute path, no leading *)

    def mask(self, data, path=None):
        """data with every allow literal replaced by a NUL-delimited token (no rule and no scrub word matches a NUL); with PATH,
        only the literals with no `paths` and those whose paths cover it (what the gate lets through in that file). A literal
        that is not in DATA is skipped before its pattern runs: the pattern holds the literal as it is (no re.I), so it cannot
        match, and a pattern that starts with a look-behind gets no fast literal search (4.38.47: 784 s of the export's
        1385 s, #3238)."""
        for i, (lit, _, paths, rx) in enumerate(self.allow):
            if lit in data and (path is None or not paths or any(covers(g, source_path(path)) for g in paths)):
                token = b'\0%d\0' % i
                data = rx.sub(lambda _m: token, data)
        return data

    def unmask(self, data):
        for i, (lit, _, _, _) in enumerate(self.allow):
            data = data.replace(b'\0%d\0' % i, lit)
        return data


def load_spec(words):
    if not words or not Path(words).is_file():
        raise Refuse('no transform rules: the word list %s is missing (it is private; pass --words)' % words)
    doc = json.loads(Path(words).read_text())
    sc = load_scrub()
    try:
        _, (_, rx) = sc.load_words(words)
    except sc.CannotRun as e:
        raise Refuse(str(e))
    return Spec(doc, rx)


# ------------------------------------------------------------------------- comment spans (a rewrite rule's "scope": "comments")

_C_LIKE = {'.go', '.c', '.h', '.m', '.mm', '.swift', '.js', '.ts'}
_C_NEXT = re.compile(rb'//|/\*|"|\'|`')
_HASH = {'.sh', '.yml', '.yaml', '.service'}
_PATCH_BODY = re.compile(rb'^(?:diff --git|--- |---$)', re.M)
_HEREDOC = re.compile(rb'<<(-?)[ \t]*([\'"]?)([A-Za-z0-9_]+)\2')
_YAML_BLOCK = re.compile(rb'(?:^|[:\-][ \t])[ \t]*[|>][0-9+-]*[ \t]*$')


def comment_spans(path: str, data: bytes) -> list[tuple[int, int]] | None:
    """[(start, end)]: the byte ranges of DATA that are comment text in PATH's language, in order and apart, without the comment
    markers or a string's quotes. None: a language this does not know, or a file that does not lex (no rewrite then).
      .py       COMMENT tokens and the body of a string that is a whole statement (a docstring), by the stdlib tokenizer
      .go .c .h .m .mm .swift .js .ts   // and /* */, outside "..." and '...' (with escapes) and Go/JS `...`
      .sh .yml .yaml   # at a line's start or after a blank, outside quotes, here-documents and YAML block scalars
      .service  a line that starts with #
      .md       the whole file
      .patch    the commit message: the text before the first `diff --git` or `---` line (never a hunk)"""
    ext = os.path.splitext(path)[1]
    if ext == '.md':
        return [(0, len(data))]
    if ext == '.patch':
        m = _PATCH_BODY.search(data)
        return [(0, m.start())] if m else None
    if ext == '.py':
        return _py_spans(data)
    if ext in _C_LIKE:
        return _c_spans(data, ext)
    if ext in _HASH:
        return _hash_spans(data, ext)
    return None


def _py_spans(data: bytes) -> list[tuple[int, int]] | None:
    try:
        text = data.decode('utf-8')
        toks = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (UnicodeDecodeError, tokenize.TokenError, SyntaxError):
        return None
    starts = [0]
    lines = io.StringIO(text).readlines()
    for line in lines:
        starts.append(starts[-1] + len(line.encode()))

    def at(row: int, col: int) -> int:
        return starts[row - 1] + len(lines[row - 1][:col].encode())

    spans = []

    def add(tok: tokenize.TokenInfo, head: int, tail: int) -> bool:
        s, e = at(*tok.start), at(*tok.end)
        if data[s:e] != tok.string.encode():   # the tokenizer's text is not the file's (CR LF, a form feed): do not guess
            return False
        spans.append((s + head, e - tail))
        return True

    run, start = [], True
    for t in toks:
        if t.type == tokenize.COMMENT:
            # a comment after code on its line is left alone: ruff format lays that code out by the comment's length
            if not lines[t.start[0] - 1][:t.start[1]].strip() and not add(t, 1, 0):
                return None
            continue
        if t.type == tokenize.NL:
            continue
        if t.type == tokenize.STRING and (run or start):
            run.append(t)
            start = False
            continue
        if run and t.type in (tokenize.NEWLINE, tokenize.ENDMARKER):
            for s in run:   # the string's body: after its prefix and opening quotes, before its closing quotes
                q = s.string.lstrip('bBrRuUfF')
                if 'f' in s.string[:len(s.string) - len(q)].lower():
                    continue   # an f-string (a STRING token before 3.12) runs its fields: never a docstring
                n = 3 if q[:3] in ('"""', "'''") else 1
                if not add(s, len(s.string) - len(q) + n, n):
                    return None
        run, start = [], t.type in (tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT)
    return sorted(spans)


def _quoted_end(data: bytes, i: int, quote: bytes, escapes: bool, multiline: bool) -> int | None:
    """The index after the quote that closes a literal whose body starts at I; a "..." or '...' that meets a newline ends there."""
    stop = re.compile(re.escape(quote) + (rb'|\\' if escapes else b'') + (b'' if multiline else rb'|\n'))
    while True:
        m = stop.search(data, i)
        if m is None:
            return None if multiline else len(data)
        if m.group() == b'\\':
            i = m.end() + 1
        elif m.group() == b'\n':
            return m.start()
        else:
            return m.end()


def _c_spans(data: bytes, ext: str) -> list[tuple[int, int]] | None:
    spans, i = [], 0
    while (m := _C_NEXT.search(data, i)) is not None:
        tok = m.group()
        if tok == b'//':
            e = data.find(b'\n', m.end())
            e = len(data) if e < 0 else e
            spans.append((m.end(), e))
            i = e
        elif tok == b'/*':
            e = data.find(b'*/', m.end())
            if e < 0:
                return None
            spans.append((m.end(), e))
            i = e + 2
        elif tok == b'"' and ext == '.swift' and data.startswith(b'"""', m.start()):
            i = _quoted_end(data, m.start() + 3, b'"""', True, True)
        elif tok == b'`':
            if ext not in ('.go', '.js', '.ts'):
                i = m.end()
                continue
            i = _quoted_end(data, m.end(), b'`', ext != '.go', True)
        else:
            i = _quoted_end(data, m.end(), tok, True, False)
        if i is None:
            return None
    return spans


def _hash_spans(data: bytes, ext: str) -> list[tuple[int, int]] | None:
    """# comments, line by line. Unsure is no comment: a quote left open carries to the next lines, a here-document's or a YAML
    block scalar's lines are data, and a unit file's # counts only at a line's start (ExecStart=a #b passes `#b` on)."""
    spans, pos, quote, heredocs, block, cont = [], 0, None, [], None, False
    sh, yaml = ext == '.sh', ext in ('.yml', '.yaml')
    for n, line in enumerate(data.splitlines(keepends=True)):
        body = line.rstrip(b'\r\n')
        here, pos = pos, pos + len(line)
        if heredocs:
            strip, word = heredocs[0]
            if (body.lstrip(b'\t') if strip else body) == word:
                heredocs.pop(0)
            continue
        indent = len(body) - len(body.lstrip(b' '))
        if block is not None:
            if not body.strip() or indent > block:
                continue
            block = None
        if ext == '.service':
            if not cont and body.lstrip().startswith(b'#'):
                spans.append((here + body.index(b'#') + 1, here + len(body)))
            cont = body.endswith(b'\\')
            continue
        if n == 0 and body.startswith(b'#!'):
            continue
        j, code_end = 0, len(body)
        while j < len(body):
            c = body[j:j + 1]
            if quote:
                if c == b'\\' and quote != b"'":   # backslash escapes in "..." and `...`, not in '...'
                    j += 2
                    continue
                if c == quote:
                    quote = None
                j += 1
                continue
            if c == b'\\' and sh:
                j += 2
                continue
            if c in (b'"', b"'", b'`') and not (yaml and c == b'`'):
                quote = c
            elif c == b'#' and (j == 0 or body[j - 1:j] in (b' ', b'\t')):
                spans.append((here + j + 1, here + len(body)))
                code_end = j
                break
            elif sh and body.startswith(b'<<', j) and not body.startswith(b'<<<', j):
                h = _HEREDOC.match(body, j)
                if h and not (h.group(3).isdigit() and b'((' in body[:j]):   # $((1 << 30)) is a shift
                    heredocs.append((h.group(1) == b'-', h.group(3)))
                    j = h.end()
                    continue
            j += 1
        if yaml and quote is None and _YAML_BLOCK.search(body[:code_end]):
            block = indent
    return spans


def _code(path: str, data: bytes) -> bytes | None:
    """DATA without the text of its comment spans: what a `scope: comments` rule must leave byte for byte."""
    spans = comment_spans(path, data)
    if spans is None:
        return None
    out, at = [], 0
    for s, e in spans:
        out.append(data[at:s])
        at = e
    out.append(data[at:])
    return b'\0'.join(out)


def _rewrite_comments(spec: Spec, path: str, data: bytes, rx: re.Pattern, rep: bytes) -> tuple[bytes, int]:
    """(DATA with RX replaced by REP only inside PATH's comment spans, the number of replacements). DATA comes and goes masked;
    the spans are found in the unmasked text, and an allow literal that crosses a span's edge is left out of the span."""
    text = spec.unmask(data)
    spans = comment_spans(path, text)
    if not spans:
        return data, 0
    kept = [(m.start(), m.end()) for lit, _, _, rx in spec.allow if lit in text for m in rx.finditer(text)]   # as Spec.mask
    out, at, n = [], 0, 0
    for s, e in spans:
        for a, b in kept:
            s = b if a < s < b else s
            e = a if a < e < b else e
        if s >= e:
            continue
        new, k = rx.subn(rep, spec.mask(text[s:e]))
        if k:
            out += [text[at:s], spec.unmask(new)]
            at, n = e, n + k
    if not n:
        return data, 0
    new = b''.join(out) + text[at:]
    if _code(path, new) != _code(path, text):
        raise Refuse(f'a comments-only rewrite rule would change the code of {path} (its replacement ends or opens a comment or string)')
    return spec.mask(new), n


def _rewrite(spec: Spec, path: str, data: bytes, hits: collections.Counter, name: bool = False) -> bytes:
    """DATA (a file's bytes, or with NAME its path) after the rules in order. Allow literals are masked first, and one a rule
    writes is final; a `scope: comments` rule never applies to a path. Then, in a file, each encoded run whose decoded text
    still meets a scrub word gets the same rules inside it (_rewrite_encoded)."""
    data = _rewrite_plain(spec, path, data, hits, name)
    return data if name else _rewrite_encoded(spec, path, data, hits)


def doc_value(word: bytes) -> tuple[str, bytes]:
    """(kind, documentation value) for a network word: an IPv4 address keeps its last number in 192.0.2.0/24 (RFC 5737), a tailnet
    IPv6 address becomes 2001:db8::a:1 (RFC 3849), a tailnet's `<label>.ts.net` becomes `tailnet.example`"""
    if word.lower().endswith(b'.ts.net'):
        return 'tailnet name', b'tailnet.example'
    if b':' in word:
        return 'tailnet ipv6', b'2001:db8::a:1'
    return 'ipv4', b'192.0.2.' + word.rsplit(b'.', 1)[1]


def _rewrite_encoded(spec: Spec, path: str, data: bytes, hits: collections.Counter) -> bytes:
    """DATA with each base64, base64url or hex run (decoded_runs) whose decoded text meets a scrub word (the allows that cover
    PATH apply) decoded, given the rewrite rules, its network words made documentation values (doc_value), and encoded back the
    same way. A clean run, a binary one and a gzip one are left as
    they are: the gate reads those decoded and refuses what is left. hits['encoded'] counts the runs changed."""
    if spec.gate_rx is None or b'\0' in data:
        return data
    out, last = [], 0
    for s, e, kind, _ in sorted(decoded_runs(data)):
        if s < last or kind not in ('b64', 'b64url', 'hex'):
            continue
        run = data[s:e]
        raw = bytes.fromhex(run.decode()) if kind == 'hex' else b64_decode(run)
        if raw is None or b'\0' in raw or raw.startswith(b'\x1f\x8b') or not spec.gate_rx.search(spec.mask(raw, path)):
            continue
        new = _rewrite(spec, path, raw, hits)
        if spec.net is not None:
            new = spec.unmask(spec.net.sub(lambda m: doc_value(m.group(0))[1], spec.mask(new, path)))
        if new == raw:
            continue
        if kind == 'hex':
            enc = new.hex().encode()
            enc = enc.upper() if run.isupper() else enc
        else:
            enc = (base64.urlsafe_b64encode if kind == 'b64url' else base64.b64encode)(new)
            enc = enc if run.endswith(b'=') else enc.rstrip(b'=')
        out += [data[last:s], enc]
        last = e
        hits['encoded'] += 1
    return b''.join(out) + data[last:] if out else data


def _rewrite_plain(spec: Spec, path: str, data: bytes, hits: collections.Counter, name: bool = False) -> bytes:
    data = spec.mask(data)
    if spec.any is None or not spec.any.search(data):
        return spec.unmask(data)
    for i, (rx, rep, _, only, scope) in enumerate(spec.rewrite):
        if only and not any(covers(g, path) for g in only):
            continue
        if scope and name:
            continue
        data, n = _rewrite_comments(spec, path, data, rx, rep) if scope else rx.subn(rep, data)
        hits[i] += n
        if n:
            data = spec.mask(data)   # an allow literal a rule wrote is final: no later rule rewrites it
    return spec.unmask(data)


KEPT_DIFFS = ('canon/darling/series/',)   # the Darling series core_public composes; Indium's patches are not held to it yet
# The one diff the export may still change, pinned by (sha256 of the private diff, sha256 of the exported diff): a comment in
# D62's added code. Rewording it in the private series changes a sealed patch, and until a release seals the new bytes every
# Darling branch's lab core build must take the sealed series back out past D62, which does not come back cleanly. It goes
# when the private patch is reworded at a release that seals it.
DIFF_EXCEPTIONS = {
    'canon/darling/series/0062-D62-mldr-rpc-socket-bitmap-never-hands-out-a-live-sl.patch':
        ('2231af89582ed59ea8a32cb53a1ad6ec4108c36154ed1a5d69700388158af6c4',
         '2e8625a31aabe8655b02a2cbed3b92e43db2e9a8403e81c3ca2845b53b39d8bc'),
}


def patch_body_kept(path: str, before: bytes, after: bytes, exceptions: dict | None = None) -> None:
    """Refuse a series .patch (KEPT_DIFFS) whose diff (from its first `diff --git` or `---` line on) the rewrites or the re-pin
    changed: the export may reword a patch's message, never what it changes, so the private and the public series compose
    the same tree. EXCEPTIONS (default DIFF_EXCEPTIONS) allows exactly one pinned change per path, no other."""
    if not (path.startswith(KEPT_DIFFS) and path.endswith('.patch')) or before == after:
        return

    def diff(data: bytes) -> bytes:
        m = _PATCH_BODY.search(data)
        return data[m.start():] if m else b''   # no diff line: all of it is message

    old, new = diff(before), diff(after)
    if old == new:
        return
    pin = (DIFF_EXCEPTIONS if exceptions is None else exceptions).get(path)
    if pin != (hashlib.sha256(old).hexdigest(), hashlib.sha256(new).hexdigest()):
        raise Refuse('%s: the export would change what the patch changes, not only its message; reword the private patch '
                     'so no rule matches its diff' % path)


_LEGAL_FILE = re.compile(r'(?:.*/)?(?:NOTICE|LICEN[CS]E|COPYING|THIRD-PARTY-NOTICES)[^/]*')
_LEGAL_LINE = re.compile(rb'copyright|\(c\)|\boffer', re.IGNORECASE)


def legal_lines_kept(path: str, before: bytes, after: bytes) -> None:
    """Refuse a NOTICE, licence or third-party notice whose copyright or source-offer lines the export changed. Such a line names
    a legal party: a rewrite that replaces the name is clean for the scrub and false for the reader (12-17: the holder's name came
    out as the placeholder of the customer-name rule, with every check green)."""
    if before == after or not _LEGAL_FILE.fullmatch(path):
        return
    old, new = ([line for line in data.splitlines() if _LEGAL_LINE.search(line)] for data in (before, after))
    if old != new:
        raise Refuse('%s: the export would change a copyright or source-offer line (%d of them differ); allow the exact line in the '
                     'word list, or reword it' % (path, len(set(old) ^ set(new))))


def unpin_recipe(path, data, roots, tracked, kept):
    """(data without the pins of files that REF tracks and the export leaves out, the removed entries as 'folder/key')."""
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise Refuse('unpin: %s is not JSON (%s)' % (path, e))
    if (json.dumps(doc, indent=2) + '\n').encode() != data:
        raise Refuse('unpin: %s is not in the 2-space form it would be written back in' % path)
    removed = []
    for key, folder in sorted(roots.items()):
        pins = doc.get(key)
        if not isinstance(pins, dict):
            raise Refuse('unpin: %s has no object under %s' % (path, key))
        for rel in list(pins):
            full = folder + rel
            if full in tracked and full not in kept:
                del pins[rel]
                removed.append(full)
    return (json.dumps(doc, indent=2) + '\n').encode(), removed


def transform(out, selected, generated, spec, tracked=frozenset()):
    """Apply the drops, the unpins, the path and text rewrites and the re-pin to the export folder, in place, deterministically.
    -> (rows as `selected` but for the transformed files, the transformed generated files, the result of the check).
    TRACKED: every path REF tracks (an unpin removes the pins of those the export leaves out). The rules are transform_files'."""
    files = {path: (mode, (out / path).read_bytes()) for mode, _, _, path in selected}
    cur, srcpath, gen_out, res = transform_files(files, generated, spec, tracked)
    # write the result: dropped files go, unchanged files stay, renamed ones move, changed ones are rewritten
    for src in set(files) - set(srcpath.values()):
        (out / src).unlink()
    for p in sorted(cur):
        src = srcpath[p]
        if p != src:
            (out / src).unlink()
        dest = out / p
        dest.parent.mkdir(parents=True, exist_ok=True)
        mode, data = cur[p]
        if p != src or data != files[src][1]:
            dest.write_bytes(data)
            os.chmod(dest, 0o755 if mode == '100755' else 0o644)
    for root, _, _ in os.walk(out, topdown=False):
        if Path(root) != out and not os.listdir(root):
            os.rmdir(root)
    return [(cur[p][0], 'blob', blob_sha1(cur[p][1]), p) for p in sorted(cur)], gen_out, res


class TransformCache:
    """What transform_files may reuse between the trees of one history: a file's rewrite by (path, bytes),
    and the 64-hex windows of a text (the re-pin's candidates). Results are the same with or without it."""

    def __init__(self):
        self.rewrites, self.hexes, self.ids, self.drops = {}, {}, {}, {}

    def digest(self, data):
        """sha1 of DATA, remembered by object (the object is kept, so its id is never reused while remembered)"""
        got = self.ids.get(id(data))
        if got is None or got[0] is not data:
            got = self.ids[id(data)] = (data, hashlib.sha1(data).digest())
        return got[1]

    def rewrite(self, spec, path, data, hits, name=False):
        key = (path, name, self.digest(data))
        got = self.rewrites.get(key)
        if got is None:
            h = collections.Counter()
            new = _rewrite(spec, path, data, h, name)
            got = self.rewrites[key] = (None if new == data else new, h)   # None: unchanged (kept small, and saved as is)
        if got[1]:
            hits.update(got[1])
        return data if got[0] is None else got[0]

    def drop_rule(self, spec, path):
        got = self.drops.get(path, ())
        if got == ():
            got = self.drops[path] = next(((g, c) for g, c in spec.drop if covers(g, path)), None)
        return got

    def hex64(self, data):
        key = self.digest(data)
        got = self.hexes.get(key)
        if got is None:
            got = set()
            for m in re.finditer(rb'[0-9a-f]{64,}', data):
                run_ = m.group()
                got.update(run_[i:i + 64] for i in range(len(run_) - 63))
            got = self.hexes[key] = frozenset(got)
        return got


def transform_files(files, generated, spec, tracked=frozenset(), cache=None):
    """The transform in memory: FILES {path: (mode, bytes)} of the selected files -> ({new path: (mode, bytes)}, {new path: source
    path}, the transformed generated files, the result of the check). Drops, unpins, path and text rewrites, then the re-pin.
    TRACKED: every path REF tracks (an unpin removes the pins of those the export leaves out).
    Re-pin: a file whose bytes changed has a new sha256; every 64-hex occurrence of its old sha256 in an exported text file is
    replaced by the new one, repeated until no pin changes, so a recipe or manifest that pins a rewritten file still verifies.
    CACHE (a TransformCache) only saves work across calls."""
    def rewrite(path, data, counter, name=False):
        return cache.rewrite(spec, path, data, counter, name) if cache else _rewrite(spec, path, data, counter, name)

    hits = collections.Counter()
    path_hits = collections.Counter()
    drops = collections.Counter()
    dropped = collections.defaultdict(list)
    orig, cur, modes, srcpath = {}, {}, {}, {}
    def drop_rule(path):
        return cache.drop_rule(spec, path) if cache else next(((g, c) for g, c in spec.drop if covers(g, path)), None)

    kept = {p for p in files if not drop_rule(p)}
    unpins = {f: roots for f, roots in spec.unpin}
    unpinned = {f: [] for f in unpins}   # a recipe the export leaves out is a stale rule, like a drop that matches nothing
    for path in sorted(files):
        mode, data = files[path]
        rule = drop_rule(path)
        if rule:
            drops[rule] += 1
            dropped[rule[1]].append(path)
            continue
        try:
            if path in unpins:
                pruned, unpinned[path] = unpin_recipe(path, data, unpins[path], tracked, kept)
                data_in = pruned
            else:
                data_in = data
            ph = collections.Counter()
            new_path = rewrite(path, path.encode(), ph, name=True).decode()
            path_hits.update(ph)
            if new_path in cur:
                raise Refuse('two exported files become one path after the rewrites: %s' % new_path)
            orig[new_path], modes[new_path], srcpath[new_path] = data, mode, path
            cur[new_path] = data_in if b'\0' in data_in else rewrite(path, data_in, hits)
        except Refuse as e:
            e.path = e.path or path
            raise
    gen_out = {}
    for path, data in sorted(generated.items()):
        gen_out[path] = _rewrite(spec, path, data, hits)
    rewritten = dict(cur)
    sha = {}

    def sha256(data):
        key = id(data)
        if key not in sha or sha[key][0] is not data:
            sha[key] = (data, hashlib.sha256(data).hexdigest().encode())
        return sha[key][1]

    pins, passes, pin_subs = {}, 0, collections.Counter()
    while passes < 8:
        passes += 1
        want = {sha256(orig[p]): sha256(cur[p]) for p in cur if cur[p] is not orig[p] and cur[p] != orig[p]}
        if want == pins:
            break
        pins = want
        prx = re.compile(b'|'.join(re.escape(k) for k in sorted(pins))) if pins else None
        keys = frozenset(pins)
        pin_subs = collections.Counter()
        for p, data in rewritten.items():
            if prx is None or b'\0' in data or (cache is not None and not cache.hex64(data) & keys):
                cur[p] = data
                continue
            new, n = prx.subn(lambda m: pins[m.group()], data)
            cur[p] = new
            if n:
                pin_subs[p] = n
    else:
        raise Refuse('the re-pin did not settle in 8 passes')
    for p in sorted(cur):
        try:
            patch_body_kept(srcpath[p], orig[p], cur[p])
            legal_lines_kept(srcpath[p], orig[p], cur[p])
        except Refuse as e:
            e.path = srcpath[p]
            raise
    findings = []
    by_cat = collections.Counter()
    for i, (_, _, cat, _, _) in enumerate(spec.rewrite):
        by_cat[cat] += hits[i] + path_hits[i]
        if not hits[i] and not path_hits[i]:
            findings.append({'path': '(rule %d)' % i, 'what': 'stale rewrite rule: matches nothing (%s)' % cat})
    for g, c in spec.drop:
        if not drops[(g, c)]:
            findings.append({'path': g, 'what': 'stale drop rule: matches no exported file (%s)' % c})
    for f, removed in sorted(unpinned.items()):
        if not removed:
            findings.append({'path': f, 'what': 'stale unpin rule: the recipe is not exported, or every pin it covers is of an exported file'})
    changed = sum(1 for p in cur if cur[p] != orig[p])
    renamed = sum(1 for p in cur if p != srcpath[p])
    extra = {'dropped_by_category': {c: len(v) for c, v in sorted(dropped.items())}, 'dropped': {c: sorted(v) for c, v in dropped.items()},
             'rewrites_by_category': dict(sorted(by_cat.items())), 'rewrites_by_rule': {str(i): hits[i] + path_hits[i] for i in range(len(spec.rewrite))},
             'files_rewritten': changed, 'encoded_runs_rewritten': hits['encoded'], 'paths_renamed': renamed, 'repin_files': len(pin_subs), 'repin_substitutions': sum(pin_subs.values()),
             'repin_passes': passes, 'renamed': {srcpath[p]: p for p in cur if p != srcpath[p]},
             'unpinned': {f: sorted(r) for f, r in sorted(unpinned.items())}}
    summary = 'kept=%d dropped=%d unpinned=%d rewritten=%d renamed=%d rewrite_hits=%d repinned_files=%d | %s' % (
        len(cur), sum(drops.values()), sum(len(r) for r in unpinned.values()), changed, renamed, sum(by_cat.values()), len(pin_subs),
        ' '.join('%s=%d' % kv for kv in sorted(by_cat.items())))
    out = {p: (modes[p], cur[p]) for p in cur}
    return out, srcpath, gen_out, result('transform', 'FAIL' if findings else 'PASS', summary, findings, extra)


def git_init(out, message, env_extra=None):
    """A fresh repository in out with ONE commit under a neutral identity. Global and system git config are ignored."""
    env = no_git_env(GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_SYSTEM='/dev/null', GIT_CONFIG_NOSYSTEM='1', **NEUTRAL)
    env.update(env_extra or {})
    # no automatic gc or maintenance: a detached `git gc --auto` after the commit races the rmtree of the draft repository
    base = ['git', '--no-replace-objects', '-C', str(out), '-c', 'gc.auto=0', '-c', 'maintenance.auto=false']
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

def check_paths(out, selected, refused, unused, files, generated=None, derived=None):
    generated = generated or {}
    want = {p: (m, sha) for m, _, sha, p in selected}
    findings = []
    for rule in unused:
        findings.append({'path': rule, 'what': 'whitelist rule matches no tracked file'})
    if SERIES_AT_PATH in want:
        findings.append({'path': SERIES_AT_PATH, 'what': 'a tracked series record is never exported: the export writes its own'})
    for p in sorted(want):
        why = never_exported(p)
        if why:
            findings.append({'path': p, 'what': 'covered by the whitelist but ' + why + ': it is never exported'})
    for _, kind, _, p in refused:
        findings.append({'path': p, 'what': 'covered by the whitelist but is a %s' % ('submodule' if kind == 'commit' else 'symlink or non-file; not exported')})
    for p in sorted(set(files) - set(want) - {MANIFEST} - set(generated)):
        findings.append({'path': p, 'what': 'in the export folder but not covered by the whitelist'})
    for p in sorted(set(want) - set(files)):
        findings.append({'path': p, 'what': 'covered by the whitelist but missing from the export folder'})
    for p, data in generated.items():
        if files.get(p) != data:
            findings.append({'path': p, 'what': 'a generated file is missing or differs from what the tool writes'})
    for p, data in (derived or {}).items():
        if p in files and files[p] != data:
            findings.append({'path': p, 'what': 'is not what its generator writes at the ref'})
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


def check_scrub(files, words, spec=None):
    if spec is not None:
        files = {p: (None if d is None else spec.mask(d, p)) for p, d in files.items()}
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
    # the whole block when it has one, so a reviewed line covers that key's body, not every key with the same header; the body may
    # be split by JSON's \n escapes (a service-account file), and stops at the next marker. A bare header (no block: other escapes,
    # an unclosed block) is hashed with its file's path and how many bare headers like it the file has (own_scan), so a reviewed
    # one covers that file as it is: a header added to it is a finding again; a whole key after it also meets embedded-key.
    ('private-key-header', rb'-----BEGIN ([A-Z ]*)PRIVATE KEY-----(?:(?:[A-Za-z0-9+/=\s:,]|-(?!----)|\\n){0,16384}?-----END \1PRIVATE KEY-----)?'),
    # [K]: so this line is not itself a match
    ('pgp-private-key', rb'-----BEGIN PGP PRIVATE KEY BLOC[K]-----(?:(?:[A-Za-z0-9+/=\s:,.]|-(?!----)|\\n){0,65536}?-----END PGP PRIVATE KEY BLOC[K]-----)?'),
    ('jwt', rb'\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}'),
    ('archive-decryption-key', rb'(?i)ArchiveDecryptionKey["\' :=\]]+[A-Za-z0-9+/=_-]{16,}'),
]
# DER key material that no text marker names: a base64 run or a raw DER file. A run may be wrapped by whitespace, written with
# the escapes source and JSON writers use (\n \r \t \/ \u00XX) and split into joined string literals ("..." + "..."); a key may
# start at any piece of it (after a gap or an '='), so a word before it ("# Mock key") does not hide it. Only these shapes count,
# from the first bytes: a PKCS#12 store (PFX version 3, DER or BER indefinite length), PKCS#8 (versions 1 and 2, plain or
# encrypted), PKCS#1 RSA and SEC1 EC private keys; and only a whole value, as long as its header says, because a truncated stub
# ("MIIEowIBAAKCAQEAxxxx") is no key. A certificate, a signature or other DER is public and is not one (a certificate-only .p12 is
# counted, which fails closed). A finding is accepted only by an exact-path `key_material` rule of the word list, never by
# FINDINGS-REVIEWED.
# a join is a closing quote, space or line continuations, an optional + and an opening quote with up to two prefix letters (ObjC
# @"...", Python b"..." rb"...", C L"..."); the optional + is its own group and space, backslash and + are disjoint, so the gap
# around it cannot be split two ways (a quote before a long blank stretch stays linear)
KEY_JOIN = rb'["\'`](?:\s|\\\r?\n)*(?:\+(?:\s|\\\r?\n)*)?[A-Za-z@]{0,2}["\'`]'
KEY_RUN = re.compile(rb'(?:\\[nrt/]|\\u00[0-9A-Fa-f]{2})*[A-Za-z0-9+/](?:[A-Za-z0-9+/=]|\s|\\[nrt/]|\\\r?\n|\\u00[0-9A-Fa-f]{2}|'
                     + KEY_JOIN + rb')*')
KEY_TOKEN = re.compile(rb'[A-Za-z0-9+/=]+|\\/|\\u00([0-9A-Fa-f]{2})|(?:\s|\\[nrt]|\\\r?\n|' + KEY_JOIN + rb')+')
B64_BYTES = frozenset(b'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=')
KEY_MIN_CHARS = 64
OID_PKCS7_DATA = bytes.fromhex('06092a864886f70d010701')
OID_PBE = (bytes.fromhex('06092a864886f70d01050d'), bytes.fromhex('060a2a864886f70d010c01'))   # PBES2, PKCS#12 PBE


def der_key_kind(der, available=None):
    """-> (kind, total bytes or None for a BER indefinite length) for a whole private key that starts der, else (None, None).
    kind is 'pkcs12' | 'pkcs8' | 'pkcs8-encrypted' | 'pkcs1-rsa' | 'sec1-ec'; available is how many bytes the value has (default:
    len(der)), so a prefix can be judged."""
    available = len(der) if available is None else available
    if len(der) < 8 or der[0] != 0x30:
        return None, None
    n = der[1]
    if n < 0x80:
        head, size = 2, n
    elif 0x81 <= n <= 0x84:
        head, size = 2 + (n & 0x7f), int.from_bytes(der[2:2 + (n & 0x7f)], 'big')
    elif n == 0x80:
        head, size = 2, None
    else:
        return None, None
    if size is not None and available < head + size:
        return None, None
    body = der[head:]
    kind = None
    if body.startswith(b'\x02\x01\x03\x30') and OID_PKCS7_DATA in der[:48]:
        kind = 'pkcs12'
    elif size is None:
        return None, None              # only a PKCS#12 store is written with an indefinite length
    elif body.startswith((b'\x02\x01\x00\x30', b'\x02\x01\x01\x30')) and starts_with_oid(body[3:]):
        kind = 'pkcs8'               # version, then an AlgorithmIdentifier that starts with its OID (not a TimeStampReq)
    elif body.startswith(b'\x02\x01\x00\x02'):
        kind = 'pkcs1-rsa'
    elif body.startswith(b'\x02\x01\x01\x04'):
        kind = 'sec1-ec'
    elif body[:1] == b'\x30' and any(oid in body[:24] for oid in OID_PBE):
        kind = 'pkcs8-encrypted'
    return (kind, None if size is None else head + size) if kind else (None, None)


def starts_with_oid(seq):
    """seq is a DER SEQUENCE whose first member is an OBJECT IDENTIFIER (an AlgorithmIdentifier), its length in any form."""
    if len(seq) < 3 or seq[0] != 0x30:
        return False
    n = seq[1]
    at = 2 if n < 0x80 else 2 + (n & 0x7f) if 0x81 <= n <= 0x84 else None
    return at is not None and seq[at:at + 1] == b'\x06'


def clean_run(run):
    """(the base64 text of a run, its escapes undone and its gaps removed; the offsets in it where a piece starts after a gap)."""
    clean, starts, gap = bytearray(), {0}, False
    for t in KEY_TOKEN.finditer(run):
        tok = t.group(0)
        if tok == b'\\/':
            piece = b'/'
        elif t.group(1) is not None:
            c = int(t.group(1), 16)
            piece = bytes([c]) if c in B64_BYTES else b''
        elif tok[0] in B64_BYTES:
            piece = tok
        else:
            piece = b''
        if not piece:
            gap = True
            continue
        if gap:
            starts.add(len(clean))
            gap = False
        clean += piece
    starts.update(i + 1 for i, c in enumerate(clean) if c == 0x3d)   # after an '=': `key=MIIE...`
    return bytes(clean), sorted(starts)


def embedded_keys(data):
    """-> [(offset, kind, sha256 of the key text)]: keys in base64 runs, and the file itself if it is one. The hash is of the key's
    own base64 without gaps or escapes (to its end, or to the run's end for an indefinite length) or of the whole file, so the
    same key wrapped differently is the same key."""
    out = []
    kind, _ = der_key_kind(data[:64], len(data))
    if kind:
        out.append((0, kind, hashlib.sha256(data).hexdigest()))
    for m in KEY_RUN.finditer(data):
        if len(m.group(0)) < KEY_MIN_CHARS:
            continue
        clean, starts = clean_run(m.group(0))
        after = 0                    # a run may hold more than one key (`KEY1=... KEY2=...`): each is its own finding
        for at in starts:
            if at < after or clean[at:at + 1] != b'M' or len(clean) - at < KEY_MIN_CHARS:
                continue
            try:
                head = base64.b64decode(clean[at:at + KEY_MIN_CHARS], validate=True)
            except (binascii.Error, ValueError):
                continue
            kind, total = der_key_kind(head, (len(clean) - at) // 4 * 3)
            if kind:
                text = clean[at:at + -(-total // 3) * 4] if total else clean[at:]
                out.append((m.start(), kind, hashlib.sha256(text).hexdigest()))
                after = at + len(text)
    return out


# anchored at the start of a run and bounded, so a long run of name characters is scanned once, not once per position
EMAIL = re.compile(rb'(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}\.[A-Za-z]{2,24}')
# `icon@3x.png`, `@rpath/libx.dylib`: a "domain" that ends in a file extension is a file name, not an address
FILE_TLDS = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'pdf', 'dylib', 'so', 'a', 'h', 'm', 'mm', 'c', 'cc', 'cpp', 'py', 'js', 'json',
             'plist', 'tbd', 'txt', 'md', 'sh', 'swift', 'xml', 'html', 'css', 'framework', 'app', 'car', 'ttf', 'otf', 'strings',
             'xib', 'nib', 'storyboard', 'msg', 'log', 'o', 'bin', 'dat', 'ipa', 'dmg', 'tar', 'gz', 'zip', 'xz'}


def load_emails(path):
    """Reviewed e-mail addresses: one per line, lower case, or *@domain. # comments."""
    return parse_emails(Path(path).read_text() if path and Path(path).is_file() else '')


def parse_emails(text):
    """load_emails of the file's text"""
    exact, domains = set(), set()
    if text:
        for line in text.splitlines():
            line = line.split('#', 1)[0].strip().lower()
            if line.startswith('*@'):
                domains.add(line[2:])
            elif line:
                exact.add(line)
    return exact, domains


RESERVED_TLDS = {'invalid', 'test', 'example', 'localhost'}
RESERVED_DOMAINS = ('example.com', 'example.org', 'example.net')


def is_reserved(domain):
    """RFC 2606 / 6761 names: nobody owns them, so an address there is never a person's."""
    d = domain.lower().rstrip('.')
    return d.rsplit('.', 1)[-1] in RESERVED_TLDS or any(d == r or d.endswith('.' + r) for r in RESERVED_DOMAINS)


CASSETTE_SUFFIXES = ('.cassette.json', '.cassette.jsonl', '.misses.jsonl', '.replay.key', '.cassette.key', '.tape.json')


def is_replay_cassette(path, data):
    """True when a file path or JSON/JSONL payload is an http_replay cassette, miss log, or key, or a frostline net tape
    (the removed frostline_net.py stored response bodies verbatim; an old tape is still refused)."""
    base = Path(path).name.lower()
    if base.endswith(CASSETTE_SUFFIXES) or (base.startswith('.cassette-') and base.endswith('.tmp')):
        return True
    if base.startswith('.') and base.endswith('.tmp') and ('.tape.json.' in base or '.replay.key.' in base):
        return True
    stripped = data.lstrip()
    if stripped.startswith(b'{'):
        try:
            doc = json.loads(stripped.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            doc = None
        if isinstance(doc, dict):
            if doc.get('format') in ('frostline-http-replay-cassette', 'frostline-http-replay-key', 'frostline-net-tape',
                                     'frostline-net-tape-key'):
                return True
            ents = doc.get('entries')   # a net tape renamed and stripped of its format: entries with a key and an answer
            if isinstance(ents, list) and any(isinstance(e, dict) and isinstance(e.get('key'), str) and '\u241f' in e['key']
                                              and ('response' in e or 'error' in e) for e in ents[:50]):
                return True
            if 'upstream' in doc and isinstance(doc.get('requests'), dict):
                for entries in doc['requests'].values():
                    if isinstance(entries, list) and any(isinstance(e, dict) and 'body_b64' in e for e in entries):
                        return True
        if base.endswith('.jsonl'):
            for line in stripped.splitlines()[:20]:
                line = line.strip()
                if not line.startswith(b'{'):
                    continue
                try:
                    rec = json.loads(line.decode('utf-8'))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(rec, dict) and rec.get('miss') is True and 'key' in rec and 'client' in rec:
                    return True
    return False


def own_scan(files, emails):
    rules = [(n, re.compile(rx)) for n, rx in OWN_RULES]
    exact, domains = emails
    out = []
    for p, data in sorted(files.items()):
        if data is None:
            continue
        if is_replay_cassette(p, data):
            out.append({'path': p, 'line': 1, 'rule': 'http-replay-cassette',
                        'sha256': hashlib.sha256(data).hexdigest()})
        for name, rx in rules:
            matches = list(rx.finditer(data))
            bare = collections.Counter(m.group(0) for m in matches
                                       if name in ('private-key-header', 'pgp-private-key') and b'-----END' not in m.group(0))
            for m in matches:
                text = m.group(0)
                if text in bare:   # a bare header: reviewed for this file and this many of them (see OWN_RULES)
                    text = b'%s\0%s\0%d' % (p.encode(), text, bare[text])
                out.append({'path': p, 'line': data.count(b'\n', 0, m.start()) + 1, 'rule': name,
                            'sha256': hashlib.sha256(text).hexdigest()})
        for at, kind, digest in embedded_keys(data):
            out.append({'path': p, 'line': data.count(b'\n', 0, at) + 1, 'rule': 'embedded-key', 'kind': kind, 'sha256': digest})
        for m in EMAIL.finditer(data):
            addr = m.group(0).decode('ascii', 'replace').lower()
            if addr.rsplit('.', 1)[1] in FILE_TLDS:
                continue
            if addr in exact or addr.rsplit('@', 1)[1] in domains or is_reserved(addr.rsplit('@', 1)[1]):
                continue
            out.append({'path': p, 'line': data.count(b'\n', 0, m.start()) + 1, 'rule': 'email-not-reviewed',
                        'sha256': hashlib.sha256(m.group(0)).hexdigest()})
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


# inline markers in a scanned file (`gitleaks:allow`, `trufflehog:ignore`) are text the exported tree itself carries: they must
# not hide a finding from the export's own gate. The public repository's CI may honour them; the gate does not.
GITLEAKS_STRICT = ('--ignore-gitleaks-allow',)
TRUFFLEHOG_STRICT = ('--no-ignore-tag',)


def gitleaks_env():
    """the environment without a GITLEAKS_CONFIG* that would replace the pinned default rules"""
    return {k: v for k, v in os.environ.items() if not k.startswith('GITLEAKS_CONFIG')}


def run_gitleaks(binary, out, scratch):
    rep = Path(scratch) / 'gitleaks.json'
    # gitleaks' own rules, always: without --config it would read a .gitleaks.toml in the scanned folder (the public repository's
    # own allowlists), and the export's gate must not be loosened by a file it exports
    conf = Path(scratch) / 'gitleaks-default.toml'
    conf.write_text('[extend]\nuseDefault = true\n')
    # not --redact: the matched text is needed once, to take its sha256 (FINDINGS-REVIEWED); the report file lives in the scan's
    # scratch folder, which is removed when the scan ends, and no value is kept or printed
    argv = [str(binary), 'dir', str(out), '--no-banner', '--exit-code', '0', '--report-format', 'json',
            '--report-path', str(rep), '--log-level', 'error', '--config', str(conf), *GITLEAKS_STRICT]
    r = run(argv, env=dict(gitleaks_env(), HOME=scratch))
    if r.returncode or not rep.exists():
        return None, 'gitleaks exit %s: %s' % (r.returncode, r.stderr.decode(errors='replace')[:200])
    rows = json.loads(rep.read_text() or '[]') or []
    return [{'path': os.path.relpath(x['File'], out), 'line': x.get('StartLine'), 'rule': x.get('RuleID'),
             'sha256': hashlib.sha256((x.get('Secret') or x.get('Match') or '').encode()).hexdigest()} for x in rows], None


def run_trufflehog(binary, out, scratch):
    argv = [str(binary), 'filesystem', str(out), '--no-verification', '--no-update', '--json', '--no-color', *TRUFFLEHOG_STRICT]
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
            found.append({'path': os.path.relpath(fs.get('file', ''), out) if fs.get('file') else '?', 'line': fs.get('line'), 'rule': d.get('DetectorName'),
                          'sha256': hashlib.sha256((d.get('Raw') or '').encode()).hexdigest()})
    return found, None


def check_secrets(out, files, emails_file, scanners_dir, reviewed=None, key_material=None):
    findings, tools, notrun = [], {}, []
    reviewed = reviewed or {}
    key_material = key_material or {}
    own = own_scan(files, load_emails(emails_file))
    tools['own'] = {'ran': True, 'findings': len(own), 'rules': len(OWN_RULES) + 2}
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
    # a finding is accepted only by the hash of its matched text; an entry that matches no current finding of a tool that ran is stale
    kept, accepted, hit, keys_hit = [], 0, set(), set()
    for f in findings:
        key = (f['tool'], f['rule'], f.get('sha256'))
        if f['rule'] == 'embedded-key':
            # by exact path and key only: a FINDINGS-REVIEWED line for it matches nothing and is reported stale
            if (f['path'], f['sha256']) in key_material:
                accepted += 1
                keys_hit.add((f['path'], f['sha256']))
            else:
                kept.append(f)
            continue
        if key in reviewed:
            accepted += 1
            hit.add(key)
        else:
            kept.append(f)
    for key, why in sorted(reviewed.items()):
        if key not in hit and tools.get(key[0], {}).get('ran'):
            kept.append({'path': FINDINGS_PATH, 'tool': 'review', 'rule': 'stale-review', 'what': 'no current %s finding has this value hash (%s %s...): remove the line' % (key[0], key[1], key[2][:8])})
    for path, digest in sorted(set(key_material) - keys_hit):
        kept.append({'path': path, 'tool': 'review', 'rule': 'stale-key-material',
                     'what': 'no embedded key in this file has this hash (%s...): remove the word list rule' % digest[:8]})
    findings = kept
    by_rule = collections.Counter('%s:%s' % (f['tool'], f['rule']) for f in findings)
    status = 'FAIL' if findings else ('NOT RUN' if notrun else 'PASS')
    parts = ['%s=%s' % (n, ('%d' % t['findings']) if t['ran'] else 'not run') for n, t in tools.items()]
    summary = 'findings=%d reviewed=%d | %s' % (len(findings), accepted, ' '.join(parts))
    if status == 'FAIL' and notrun:
        summary += ' (and %s not run)' % ', '.join(notrun)
    return result('secrets', status, summary, findings, {'tools': tools, 'by_rule': dict(by_rule.most_common()), 'reviewed': accepted})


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


# 6 workflows --------------------------------------------------------------------------------------------------------

HOSTED_LABEL = re.compile(r'^(ubuntu-(latest|\d\d\.\d\d)(-arm)?|windows-(latest|\d{4})|macos-(latest|\d+)(-(large|xlarge|intel))?)$')
ALLOWED_PERMISSIONS = {'contents', 'pull-requests'}      # and only as `read` (or `none`)
# the one workflow that may write: the release signer (canon/ci/RELEASE.md, "Who can sign, then"). These two write permissions
# pass in this file alone, and only while it is byte for byte the one that was reviewed. A change to it changes this line too.
SIGN_WORKFLOW = '.github/workflows/release-sign.yml'
SIGN_WORKFLOW_SHA256 = 'e14106a9b301df047582393c4599cc77494417141efd62265d5394f8c5eaed7e'
SIGN_PERMISSIONS = {('id-token', 'write'), ('contents', 'write')}
SIGN_ENVIRONMENT = 'release'


def yaml_nodes(data):
    """The YAML document of a workflow file as its parser's own nodes, every value the text it was written as and its line. As text
    the same key has many spellings ("id-token", id-token :, a flow mapping, an anchor used twice), and a rule that looks for one
    of them misses the others. ValueError: not one UTF-8 YAML document, or one whose meaning depends on who reads it."""
    import yaml   # here alone: the rest of the export needs nothing but Python
    try:
        root = yaml.compose(data.decode('utf-8-sig'), Loader=yaml.SafeLoader)
    except (yaml.YAMLError, UnicodeDecodeError, RecursionError) as e:
        raise ValueError('it is not one YAML document in UTF-8 (%s)' % type(e).__name__) from None
    if not isinstance(root, yaml.MappingNode):
        raise ValueError('it is not a mapping')
    return root


def yaml_walk(node, above=()):
    """(the keys above it in small letters, the node itself) for NODE and all below it. A key is a node too: it comes with its value,
    as (keys, value node, key node), and with None in the place of the key node when the node is no mapping's value."""
    todo, seen_nodes = [(above, node, None)], 0
    while todo:
        keys, n, key = todo.pop()
        seen_nodes += 1
        if seen_nodes > 100_000:   # anchors make a short file endless
            raise ValueError('it is too large')
        yield keys, n, key
        if n.id == 'mapping':
            seen = set()
            for k, v in n.value:
                if k.id != 'scalar' or k.value == '<<' or k.value.casefold() in seen:
                    raise ValueError('line %d has a key twice, a merged mapping, or a key that is no text' % (k.start_mark.line + 1))
                seen.add(k.value.casefold())
                todo.append(((*keys, k.value.strip().casefold()), v, k))
        elif n.id == 'sequence':
            todo += [(keys, v, None) for v in n.value]


def _labels(node):
    """the texts under NODE, for `runs-on`: one label or a list of them; anything else is no label"""
    if node.id == 'scalar':
        return [node.value.strip()]
    if node.id == 'sequence' and node.value and all(n.id == 'scalar' for n in node.value):
        return [n.value.strip() for n in node.value]
    return ['(a runner group, or nothing)']


def check_workflows(files):
    """Check 6: no exported workflow can reach a self-hosted runner or hand a fork more than read access. Conservative: what it cannot
    prove safe it refuses. Refused: a file that is not one YAML document, a runner that is not a plain GitHub-hosted label (self-hosted,
    a custom label, a runner group, an expression), the triggers pull_request_target and workflow_run, no workflow-level
    `permissions`, and any permission beyond `read` on contents and pull-requests (write, write-all, read-all, another scope).
    The one exception: SIGN_WORKFLOW may hold id-token and contents write and use the environment SIGN_ENVIRONMENT, while its
    sha256 is SIGN_WORKFLOW_SHA256."""
    findings, n = [], 0
    for path, data in sorted(files.items()):
        if data is None or not re.match(r'^\.github/(workflows|actions)/.*\.ya?ml$', path):
            continue
        n += 1

        def bad(node, what, path=path):
            findings.append({'path': path, 'line': node.start_mark.line + 1 if node else 1, 'what': what})
        if path != SIGN_WORKFLOW:
            not_signer = 'it is not ' + SIGN_WORKFLOW
        else:
            same = hashlib.sha256(data).hexdigest() == SIGN_WORKFLOW_SHA256
            not_signer = None if same else 'its sha256 is not SIGN_WORKFLOW_SHA256 (canon/ci/RELEASE.md, "Who can sign, then")'
        try:
            nodes = list(yaml_walk(yaml_nodes(data)))
        except ValueError as e:
            bad(None, 'cannot be judged: %s' % e)
            continue
        for keys, node, key in nodes:
            for text in [x for x in (key, node) if x is not None and x.id == 'scalar']:
                if re.search(r'self-hosted', text.value, re.I):
                    bad(text, 'names a self-hosted runner')
                if re.search(r'\bpull_request_target\b', text.value, re.I):
                    bad(text, 'uses the pull_request_target trigger (it runs fork-supplied code with the base repository\'s token)')
                if re.search(r'\bworkflow_run\b', text.value, re.I):
                    bad(text, 'uses the workflow_run trigger (it runs with the base repository\'s token after a fork\'s run)')
            what = keys[-1] if key is not None else None
            if what == 'runs-on':
                for label in _labels(node):
                    if not HOSTED_LABEL.match(label):
                        bad(node, 'runs-on %r is not a plain GitHub-hosted label' % label[:40])
            elif what == 'environment':
                name = [v for k, v in node.value if k.value.strip().casefold() == 'name'] if node.id == 'mapping' else [node]
                named = name[0].value.strip().casefold() if len(name) == 1 and name[0].id == 'scalar' else '${{'
                if not_signer and (named == SIGN_ENVIRONMENT or '${{' in named):
                    bad(node, 'the environment %s belongs to the release signer alone, and %s' % (SIGN_ENVIRONMENT, not_signer))
            elif what == 'permissions':
                if node.id != 'mapping':
                    bad(node, 'permissions %r: only a block of `contents`/`pull-requests` set to read (or {}) is allowed'
                        % (node.value[:20] if node.id == 'scalar' else node.id))
                    continue
                for k, v in node.value:
                    scope, access = k.value.strip(), v.value.strip() if v.id == 'scalar' else '(%s)' % v.id
                    if (scope, access) in SIGN_PERMISSIONS:
                        if not_signer:
                            bad(k, 'permission %s: %s is allowed in the release signer alone, and %s' % (scope, access, not_signer))
                    elif not (scope in ALLOWED_PERMISSIONS and access in ('read', 'none')):
                        bad(k, 'permission %s: %s is broader than read access to contents and pull-requests' % (scope, access))
        if not any(keys == ('permissions',) for keys, _, _ in nodes):
            bad(None, 'no workflow-level `permissions:` (the token default may be broad)')
    findings.sort(key=lambda f: (f['path'], f['line']))
    return result('workflows', 'FAIL' if findings else 'PASS', 'workflow files=%d findings=%d' % (n, len(findings)), findings)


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
    try:
        got = pc.take_slot(getattr(pc, 'SLOT_WAIT', 3600), note)
    except getattr(pc, 'AlreadyQueued', ()) as e:    # an older pr_check has no such class: the empty tuple catches nothing
        raise Refuse('%s; nothing was tested' % e)
    if got is None:
        raise Refuse('no pr_check slot came free in %ds (%s runs at a time on this machine); nothing was tested'
                     % (getattr(pc, 'SLOT_WAIT', 3600), getattr(pc, 'SLOTS', 2)))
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

KIT_GENERATED = {'stack/KIT-FILES.json', 'stack/core.json', 'stack/SOURCE-OFFER.json', 'KIT-MANIFEST.sha256'}


def kit_group(name):
    """The first two path parts of a kit file: what `not in the tree` is counted by (canon/stack/kit/KIT-ORIGINS.json will name the origin of each)."""
    parts = name.split('/')
    return '/'.join(parts[:2]) if len(parts) > 2 else parts[0]


def check_kit(kit, rows, selected, files):
    """Informational. Every kit file by content (blob id) against EVERY blob of the tree, not by a path map: byte-equal to a tree file
    that is exported, byte-equal to one that is not (a finding), or equal to no tree file (counted by kit group)."""
    byblob = collections.defaultdict(list)
    for _, kind, sha, p in rows:
        if kind == 'blob':
            byblob[sha].append(p)
    exported = {p for _, _, _, p in selected} | set(files)
    cnt, not_in_tree, findings = collections.Counter(), collections.Counter(), []
    with tarfile.open(kit) as t:
        for m in t:
            if not m.isfile():
                continue
            name = m.name[2:] if m.name.startswith('./') else m.name
            if name in KIT_GENERATED:
                cnt['generated by the kit builder'] += 1
                continue
            paths = byblob.get(blob_sha1(t.extractfile(m).read()))
            if not paths:
                cnt['equal to no tree file'] += 1
                not_in_tree[kit_group(name)] += 1
            elif any(p in exported for p in paths):
                cnt['equal to an exported tree file'] += 1
            else:
                cnt['equal to a tree file that is NOT exported'] += 1
                findings.append({'path': paths[0], 'what': 'kit file %s has the same bytes as this tree file, which is not exported' % name})
    return result('kit', 'FAIL' if findings else 'PASS', ', '.join('%s=%d' % kv for kv in cnt.most_common()), findings,
                  {'counts': dict(cnt), 'not_in_tree_by_group': dict(not_in_tree.most_common(40))})


# 7 licences ---------------------------------------------------------------------------------------------------------

LEGAL_GEN = 'canon/stack/legal/gen_legal.py'


def check_licences(out, env):
    """gen_legal.py --check, the export's own copy on the export (a git work tree by now: it lists the licence files with git
    ls-files). Not exported, or not finished in 10 minutes, is NOT RUN: never a pass."""
    gen = out / LEGAL_GEN
    if not gen.is_file():
        return result('licences', 'NOT RUN', '%s is not exported' % LEGAL_GEN)
    try:
        r = run([sys.executable, '-B', str(gen), '--check'], cwd=out, env=env, timeout=600)
    except subprocess.TimeoutExpired:
        return result('licences', 'NOT RUN', '%s --check ran past 600 s' % LEGAL_GEN)
    text = (r.stdout + r.stderr).decode(errors='replace')
    findings = [{'path': 'THIRD-PARTY-NOTICES', 'what': line.split(': ', 1)[1]} for line in text.splitlines() if line.startswith('gen_legal: ')]
    if r.returncode and not findings:
        findings.append({'path': LEGAL_GEN, 'what': 'exit %d: %s' % (r.returncode, text.strip()[-300:])})
    return result('licences', 'FAIL' if r.returncode else 'PASS', 'gen_legal.py --check exit=%d findings=%d' % (r.returncode, len(findings)), findings)


# repo ---------------------------------------------------------------------------------------------------------------

def check_repo(out, selected, env, generated=None):
    """The export folder is a fresh repository: one commit, no remote, no alternates, only blobs the whitelist exported."""
    g = ['git', '--no-replace-objects', '-C', str(out)]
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
    lost = [l for l in run(g + ['fsck', '--unreachable', '--no-reflogs', '--no-progress'], env=env).stdout.decode().splitlines() if l.startswith('unreachable')]
    if lost:
        findings.append({'path': '.git', 'what': '%d unreachable objects (an earlier commit or manifest was left behind)' % len(lost)})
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

def write_manifest(out, label, files, whitelist_text, generated=(), checks=None):
    paths = {p: hashlib.sha256(d).hexdigest() for p, d in sorted(files.items()) if d is not None}
    tree_hash = hashlib.sha256(''.join('%s %s\n' % (h, p) for p, h in paths.items()).encode()).hexdigest()
    m = {'format': FORMAT, 'source': label, 'files': len(paths), 'tree_sha256': tree_hash,
         'whitelist_sha256': hashlib.sha256(whitelist_text.encode()).hexdigest(), 'generated': sorted([MANIFEST, *generated]),
         'checks': checks if checks is not None else 'not yet run', 'paths': paths}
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
        for f in sorted(r['findings'], key=lambda f: bool(f.get('waiting')))[:SHOW]:   # what nobody is named for comes first
            extra = ' %s' % f['kinds'] if 'kinds' in f else ''
            wait = ' [waits: %s]' % f['waiting'] if f.get('waiting') else ''
            say('    %s%s: %s%s%s' % (f['path'], (':%s' % f['line']) if f.get('line') else '', f.get('what') or f.get('rule'), extra, wait))
        if len(r['findings']) > SHOW:
            say('    ... %d more in the report file' % (len(r['findings']) - SHOW))


SCANNER = ('scrub', 'secrets')   # the word and secret scanner: check 2, and check 3 with gitleaks and trufflehog


def scanner_clean(results):
    """True only when the scanner ran and found nothing: scrub and secrets each reported once, each PASS. A hit (FAIL) and a
    scanner that did not run (NOT RUN, or no result at all) are both False: the one condition under which an export keeps
    its folder, in either mode. pr_check (--skip-pr-check) is the export's test run, not the scanner."""
    got = {r['check']: r['status'] for r in results if r['check'] in SCANNER}
    return len([r for r in results if r['check'] in SCANNER]) == len(SCANNER) and all(got.get(c) == 'PASS' for c in SCANNER)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--ref')
    ap.add_argument('--out')
    ap.add_argument('--version', help='REQUIRED: the release X.Y.Z (X.Y.Z.N) this export is cut for; written with the commit REF '
                    'names as the release claim, canon/darling/series-at.json. REF needs no tag')
    ap.add_argument('--report', action='store_true', help='report mode: print every failure, exit 0, keep the folder')
    ap.add_argument('--git-dir')
    ap.add_argument('--whitelist', help='a whitelist file instead of canon/ci/export/WHITELIST read from REF')
    ap.add_argument('--words', default=str(REPO / 'canon/valtools/common/scrub-words.json'))
    ap.add_argument('--reviewed-ref', help='the commit the reviewed lists (FINDINGS-REVIEWED, EMAILS-REVIEWED, FORMATS-ALLOWED) are '
                    'read from (default: REF). An old commit exported with today\'s rules (the public history\'s release cut) takes '
                    'today\'s reviews of what those rules make of it')
    ap.add_argument('--emails', help='reviewed e-mail addresses (default: canon/ci/export/EMAILS-REVIEWED read from REF)')
    ap.add_argument('--scanners', help='folder holding the pinned gitleaks and trufflehog (default: PATH)')
    ap.add_argument('--private-log', action='append', default=[], help='a private pr_check run to compare test counts with (repeatable)')
    ap.add_argument('--kit', help='also compare with this sealed kit tar (informational)')
    ap.add_argument('--isolate', choices=('auto', 'bwrap', 'none'), default='auto')
    ap.add_argument('--label', help='the name recorded as the source in the manifest and in the one commit message: REQUIRED in strict mode '
                    '(report mode: `report`); refused when it looks like a commit id, has a /, or matches a scrub word')
    ap.add_argument('--report-file', help='JSON report path (default: OUT.report.json, beside OUT)')
    ap.add_argument('--skip-pr-check', action='store_true', help='leave out check 5 (the export\'s test suites; NOT RUN): never '
                    'the scanner, so --report keeps the folder when the scanner is clean; strict mode fails and removes it')
    ap.add_argument('--author', help='"Name <email>" of the one commit (default: %s <%s>, a placeholder)' % AUTHOR)
    ap.add_argument('--suite', action='append', help='run only this pr_check suite in the export (repeatable; for iterating)')
    ap.add_argument('--install-scanners', metavar='DIR', help='download the pinned gitleaks and trufflehog into DIR (no sudo); the only download and the only network read')
    a = ap.parse_args(argv)
    try:
        if a.install_scanners:
            install_scanners(a.install_scanners)
            return 0
        if not a.ref or not a.out:
            raise Refuse('--ref and --out are required')
        if not a.version:
            raise Refuse('--version X.Y.Z is required: the release this export is cut for (its release claim names it)')
        if not VERSION_RE.fullmatch(a.version):
            raise Refuse('--version %s is not a release number such as 4.38.37 (or 4.38.37.1)' % a.version)
        if a.label is None and not a.report:
            raise Refuse('--label is required in strict mode (there is no default taken from the ref)')
        label = a.label if a.label is not None else 'report'
        check_label(label, a.words)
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
        spec = load_spec(a.words)
        refused = [r for r in refused if not any(covers(g, r[3]) for g, _ in spec.drop)]   # a dropped symlink is not refused
        author = NEUTRAL
        if a.author:
            m = re.fullmatch(r'([^<>@]+?) <([^<>\s]+@[^<>\s]+)>', a.author)
            if not m:
                raise Refuse('--author must be "Name <email>"')
            author = dict(NEUTRAL, GIT_AUTHOR_NAME=m.group(1), GIT_COMMITTER_NAME=m.group(1), GIT_AUTHOR_EMAIL=m.group(2),
                          GIT_COMMITTER_EMAIL=m.group(2))
        lists = reviewed_lists_ref(git, a.ref, a.reviewed_ref)
        allowed = load_allowed((cat_file(git, lists, 'canon/ci/export/FORMATS-ALLOWED') or b'').decode())
        emails_text = Path(a.emails).read_text() if a.emails else (cat_file(git, lists, 'canon/ci/export/EMAILS-REVIEWED') or b'').decode()
        reviewed = load_reviewed((cat_file(git, lists, FINDINGS_PATH) or b'').decode())
        waiting = load_waiting((cat_file(git, a.ref, WAITING_PATH) or b'').decode())
        private = None
        for lf in a.private_log:
            private = dict(private or {}, **parse_counts(Path(lf).read_text()))
        report_file = Path(a.report_file) if a.report_file else Path(str(out) + '.report.json')
        if report_file.absolute().is_relative_to(out):
            raise Refuse('the report file must be outside the export folder')
    except Refuse as e:
        print('EXPORT CANNOT RUN: %s' % e, file=sys.stderr)
        return 2

    results = []
    created = not out.exists()
    try:
        write_export(git, a.ref, selected, out)
        selected, generated, transformed = transform(out, selected, generated, spec, frozenset(r[3] for r in rows))
        generated.update(series_record(git, a.ref, out, a.version))
        write_generated(out, generated)
        files = walk(out)
        results.append(transformed)
        results.append(check_paths(out, selected, refused, unused, files, generated, own_record(git, a.ref)))
        scan = with_gunzip(files)
        results.append(check_scrub(with_decoded(scan), a.words, spec))
        with tempfile.NamedTemporaryFile('w', suffix='.emails', delete=False) as tf:
            tf.write(emails_text)
        try:
            results.append(check_secrets(out, scan, tf.name, a.scanners, reviewed, spec.key_material))
        finally:
            os.unlink(tf.name)
        results.append(check_formats(files, allowed))
        results.append(check_workflows(files))
        # A draft repository first: the inner pr_check should meet a git work tree, and a test that dirties the export is caught by it.
        write_manifest(out, label, files, wl_text, generated)
        env = git_init(out, 'export of %s' % label, author)
        results.append(check_licences(out, env))
        if a.skip_pr_check:
            results.append(result('pr_check', 'NOT RUN', '--skip-pr-check'))
        else:
            log_dir = Path(str(out) + '.logs')
            results.append(check_pr_check(out, private, a.isolate, log_dir, a.suite))
            dirt = run(['git', '--no-replace-objects', '-C', str(out), 'status', '--porcelain', '--ignored'], env=env).stdout.decode().splitlines()
            if dirt:
                results[-1]['findings'].append({'path': '.', 'what': 'pr_check changed the export folder: %d entries (first: %s)' % (len(dirt), dirt[0][3:80])})
                results[-1]['status'] = 'FAIL'
                run(['git', '--no-replace-objects', '-C', str(out), 'clean', '-fdxq'], env=env)
                run(['git', '--no-replace-objects', '-C', str(out), 'checkout', '-q', '--', '.'], env=env)
        if a.kit:
            results.append(check_kit(a.kit, rows, selected, files))
        # The real one: the final manifest (with the five results) is written FIRST, then the draft repository is thrown away and ONE
        # commit is made, and the repository check runs LAST. No amended commit, no unreachable manifest blob left behind.
        five_names = ('transform', 'paths', 'scrub', 'secrets', 'formats', 'workflows', 'licences', 'pr_check')
        checks = {r['check']: r['status'] for r in results if r['check'] in five_names}
        write_manifest(out, label, files, wl_text, generated, checks)
        shutil.rmtree(out / '.git')
        env = git_init(out, 'export of %s' % label, author)
        results.append(check_repo(out, selected, env, generated))
    except Refuse as e:
        if created and out.exists():
            shutil.rmtree(out)
        print('EXPORT CANNOT RUN: %s' % e, file=sys.stderr)
        return 2

    five = [r for r in results if r['check'] in ('transform', 'paths', 'scrub', 'secrets', 'formats', 'workflows', 'licences', 'pr_check', 'repo')]
    ok = all(r['status'] == 'PASS' for r in five)
    by_owner, actionable, unused_waiting = annotate_waiting(results, waiting)
    report = {'format': FORMAT, 'source': label, 'mode': 'report' if a.report else 'strict', 'files': len(files),
              'whitelist_rules': len(rules), 'reviewed_lists': lists, 'passed': ok, 'checks': results,
              'waiting': {'%s:%s' % k: v for k, v in sorted(by_owner.items())}, 'actionable_now': dict(actionable),
              'waiting_entries_matching_nothing': [list(w) for w in unused_waiting]}
    report_file.write_text(json.dumps(report, indent=1, sort_keys=True) + '\n')
    print_report(results, label)
    if waiting:
        owners = collections.Counter()
        for (chk, owner), n in by_owner.items():
            owners[owner] += n
        say('WAITING on: %s' % (', '.join('%s %d' % kv for kv in sorted(owners.items())) or 'nobody'))
        say('FAILING NOW (findings nobody is named for): %s' % (', '.join('%s %d' % kv for kv in sorted(actionable.items())) or 'none'))
        if unused_waiting:
            say('WAITING entries that match no finding (prune): %d' % len(unused_waiting))
    say('EXPORT %s: %d files in %s; report %s; whitelist rules %d' % ('PASS' if ok else 'NOT CLEAN', len(files), out, report_file, len(rules)))
    if not scanner_clean(results):
        shutil.rmtree(out)
        say('the scanner (scrub, secrets) found a hit or did not run; the folder was removed')
        return 0 if a.report else 1
    if a.report:
        return 0
    if not ok:
        shutil.rmtree(out)
        say('strict mode: a check failed or did not run; the folder was removed')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
