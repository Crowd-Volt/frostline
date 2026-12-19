#!/usr/bin/env python3
"""Census of runtime-specific assumptions baked into the tree (iOS-version-as-data, lane ios-as-data).

Scans tracked code (Python, shell, C/ObjC/C++, Darling and app patches, JSON/plist/YAML data) for every place an iOS
runtime fact is written by hand, and classifies each hit:

  (a) data      pure data that can move to the runtime descriptor now (versions, build numbers, SDK/runtime paths,
                cache keys, link versions, download pins, receipt assertions);
  (b) derivable a fact a scanner can read from the runtime image (symbol offsets, code patterns, image UUIDs and
                hashes, struct layouts, private selectors/classes, FeatureFlags names);
  (c) behaviour a real behavioural difference that needs code, which should be keyed by a named capability and
                not by a version number (``if version >= ...`` branches, SDK-linked-on-or-after checks).

Comment-only mentions are counted separately as ``note`` (no edit is needed for a new runtime; they go stale).
Every rule is a regular expression over one line; the counts are MEASURED, the class of a rule is the design's
call (INFERRED). ``--json`` writes every hit (path, line, category, class, guarded) for review; ``--summary`` prints
per-class, per-category and per-file counts.

    python3 canon/stack/runtimes/runtime_census.py --summary
    python3 canon/stack/runtimes/runtime_census.py --json census.json --markdown census.md
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

ROOTS = ('canon', 'runtime')
CODE_EXT = {'.py', '.sh', '.c', '.h', '.m', '.mm', '.cpp', '.cc', '.S', '.s', '.go', '.metal'}
DATA_EXT = {'.json', '.plist', '.yaml', '.yml'}
PATCH_EXT = {'.patch', '.diff'}
# generated, recorded or reference material: not a place anyone edits for a new runtime
EXCLUDE = re.compile(
    r'(^|/)(tests?|fixtures|observed|receipts|results|runs|evidence|reference|metadata|docs|samples|golden|__pycache__)/'
    r'|(^|/)test_[^/]*$|_test\.py$|(^|/)conftest\.py$'
    r'|^canon/ci/test_durations\.json$|^canon/stack/runtimes/version-audit-baseline\.json$'
    r'|^canon/stack/runtimes/[^/]*\.json$'          # the descriptors themselves are the destination
    r'|^canon/stack/runtimes/runtime_census\.py$'   # its own rules
    r'|\.manifest\.jsonl|\.deps\.txt$')

CLASSES = ('a', 'b', 'c')
CLASS_NAME = {'a': 'data', 'b': 'derivable', 'c': 'behaviour', 'note': 'note'}

# ---- rules --------------------------------------------------------------------------------------------------------
# (category, class, regex, extensions-or-None, context-regex-or-None)
C_FAMILY = {'.c', '.h', '.m', '.mm', '.cpp', '.cc', '.S', '.s', '.patch', '.diff', '.metal'}
PY_SH = {'.py', '.sh'}
ANY = None

R = re.compile
VERSION_CTX = R(r'(?i)ios|runtime|sdk|simulator|platform_version|version|since|minos|simruntime|xcode|build')
RULES = [
    # (a) data -------------------------------------------------------------------------------------------------
    ('cache_key', 'a', R(r'\bios-?2\d\.\d+(?:\.\d+)?-2\d[A-H]\d{2,4}[a-z]?(?:-arm64e?)?\b'
                         r'|\b[a-z][a-z0-9]*(?:-[a-z0-9]+)*-2[2-9][A-H]\d{2,4}[a-z]?\b'
                         r'|\bios2\d\.\d+-2\d[A-H]\d{2,4}\b'), ANY, None),
    ('build_number', 'a', R(r'(?<![#\w.-])2[2-9][A-H]\d{2,4}[a-z]?(?![\w-])'), ANY, None),
    ('ios_version', 'a', R(r'(?<![\w.])(?:2[5-9]\.\d(?:\.\d)?|2[5-9]_\d)(?![\w.]*\d)'), ANY, VERSION_CTX),
    ('ios_version', 'a', R(r'(?i)\bios[ -]?2[5-9]\b'), ANY, None),
    ('packed_version', 'a', R(r'\b0x0?01[9a-c]0[0-9a]0[0-9]\b|\b0x1[9a-c]0[0-9a]00\b'), ANY, None),
    ('sdk_path', 'a', R(r'iPhoneSimulator\d*(?:\.\d+)*\.sdk|iPhoneSimulatorSDK\d|\.simruntime\b|\bXcode[-_ ]?\d'
                       r'|Xcode(?:-beta)?\.app|Platforms/iPhoneSimulator\.platform|CoreSimulator/Profiles/Runtimes'
                       r'|com\.apple\.dmg\.iPhoneSimulator'), ANY, None),
    ('link_version', 'a', R(r'platform_version[\'",\s]+ios-simulator|-mios-simulator-version-min|apple-ios\d+[\d.]*-simulator'
                           r'|LC_BUILD_VERSION'), ANY, None),
    # (b) derivable --------------------------------------------------------------------------------------------
    ('code_pattern', 'b', R(r'(?:\b0x[0-9a-fA-F]{8}\b[^\n]*?){3,}|(?:\b[0-9a-f]{8}\s+){3,}[0-9a-f]{8}\b'), ANY,
     R(r'(?i)pattern|words|insn|instr|W_|\bpins?\b|site|anchor|bytes|expect')),
    ('image_identity', 'b', R(r'\b[0-9a-fA-F]{32}\b|\b[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\b'),
     ANY, R(r'(?i)uuid')),
    ('image_identity', 'b', R(r'\b[0-9a-f]{64}\b'), ANY,
     R(r'(?i)^(?!.*(?:darling|vendor|source/|\.(?:py|c|h|m|sh|json)["\']\s*:)).*(?:RuntimeRoot|Contents/Resources|/?System/Library'
       r'|usr/lib/system|genuine|uikitcore|quartzcore|libxpc|glengine|corefoundation|trampolin|image_sha|framework_sha)')),
    ('image_offset', 'b', R(r'\b0x[0-9a-fA-F]{5,}\b'),
     C_FAMILY | {'.py'},
     R(r'(?i)^(?!.*(?:mask|align|stack_hint|_hint\s*=|magic|cputype|cpu_type|ioctl|errno|PROT_|MAP_|flags?\b))'
       r'.*(?:offset|\boff\b|\bsite|anchor|\bimp\b|\bhint|\brva\b|fileoff|image\s*\+|base\s*\+|slide\s*\+|_OFF\b|\btable\b)')),
    ('struct_layout', 'b', R(r'\*\s*\(\s*(?:const\s+)?[\w ]+\*+\s*\)\s*\(?[^;]*?\+\s*0x[0-9a-fA-F]{1,4}\b'
                             r'|#\s*define\s+\w*(?:OFF|OFFSET|_IVAR)\w*\s+0x[0-9a-fA-F]{1,4}\b'), C_FAMILY, None),
    ('private_selector', 'b', R(r'NSSelectorFromString\(\s*@"[^"]+"|sel_registerName\(\s*"[^"]+"|sel_getUid\(\s*"[^"]+"'
                                r'|@selector\(\s*_\w[\w:]*\)'), C_FAMILY, None),
    ('private_class', 'b', R(r'NSClassFromString\(\s*@"[^"]+"|objc_getClass\(\s*"[^"]+"|objc_lookUpClass\(\s*"[^"]+"'
                             r'|objc_getMetaClass\(\s*"[^"]+"'), C_FAMILY, None),
    ('private_ivar', 'b', R(r'valueForKey(?:Path)?:\s*@"_\w+"|class_getInstanceVariable\([^,]+,\s*"_?\w+"'
                            r'|setValue:[^\]]*forKey:\s*@"_\w+"'), C_FAMILY, None),
    ('swizzle', 'b', R(r'\bmethod_exchangeImplementations\(|\bclass_replaceMethod\(|\bmethod_setImplementation\('
                       r'|\bclass_addMethod\(|DYLD_INTERPOSE\(|__interpose\b'), C_FAMILY, None),
    ('feature_flag', 'b', R(r'FeatureFlags/|_os_feature_enabled(?:_impl|_simple_impl)?\s*\(|\bos_feature_enabled\s*\('
                            r'|FeatureComplete|\bfeature_flags?\b'), ANY, None),
    # (c) behaviour --------------------------------------------------------------------------------------------
    ('version_branch', 'c', R(r'(?i)(?:version_tuple|runtime_version|sdk_version|os_version|ProductVersion|runtime_build)\b'
                              r'[^\n]*(?:>=|<=|==|!=|\s<\s|\s>\s|\bnot in\b|\bin\s*\()'
                              r'|>=\s*\(\s*2\d\s*,|[\'"]since[\'"]\s*:\s*\('
                              r'|@available\s*\(\s*iOS|__builtin_available\s*\(|isOperatingSystemAtLeastVersion'
                              r'|operatingSystemVersion\b|__IPHONE_OS_VERSION_(?:MIN|MAX)_REQUIRED'
                              r'|dyld_get_program_sdk_version|dyld_program_sdk_at_least|dyld_get_active_platform'
                              r'|_CFExecutableLinkedOnOrAfter|LinkedOnOrAfter|linked_on_or_after'
                              r'|\b(?:if|elif|while)\b[^\n]*[\'"](?:2[5-9]\.\d|2[2-9][A-H]\d{2,4}[a-z]?)[\'"]'), ANY, None),
]

def _offset_like(tok: str) -> bool:
    """An arm64 image offset: 4-byte aligned, not a round size/address (four trailing zero digits), not a mask."""
    v = int(tok, 16)
    t = tok[2:].lower()
    return v % 4 == 0 and not t.endswith('0000') and not t.startswith(('ffff', '7fff')) and len(t.lstrip('0')) <= 8


FILTERS = {'image_offset': _offset_like}

# a line that names one particular runtime or SDK (today's 26.5 / 23F77 / SDK 23F81a, or the 27.2 port's 24B8117): these
# are the lines a new runtime makes someone edit; deployment targets (ios15.1) and generic SDK paths are runtime-invariant
RUNTIME_SPECIFIC = R(r'(?<![\w.])2[5-9][._]\d(?![\w.]*\d)|\b2[2-9][A-H]\d{2,4}[a-z]?\b|0x0?01[9a-c]0[0-9a]0[0-9]\b|0x1[9a-c]0[0-9a]00\b'
                     r'|SDK2\d_\d|iOS_2\d[A-H]')

GUARD = R(r'respondsToSelector|RespondToSelector|class_getInstanceMethod|class_getClassMethod|class_respondsToSelector'
          r'|==\s*Nil\b|!=\s*Nil\b|==\s*nil\b|!=\s*nil\b|==\s*NULL\b|!=\s*NULL\b|\bif\s*\(\s*!?\s*\w+\s*\)|\?\s*\w|&&')
ASSERT = R(r'^\s*assert\b|\bassertEqual|raise\b|SystemExit|\brequire\(')
# JSON/YAML provenance text: a key whose value is prose (who measured what), not a value code reads
PROSE_KEY = R(r'^\s*"?(?:\w*_notes?|\w*_why|status|source|sources|note|notes|why|what|detail|details|comment|description|validated|evidence|reason'
              r'|summary|title|text|doc|label|measured|origin|caveat|context|result|verdict|history|provenance)"?\s*:')
LAB_TOOLING = R(r'^canon/valtools/|^canon/infra/runtime-verdict|/lab/|/probes?/|(^|/)lab\d')


def tracked_files(repo: Path) -> list[str]:
    out = subprocess.run(['git', 'ls-files', '--', *ROOTS], cwd=repo, capture_output=True, text=True, check=True).stdout
    keep = []
    for p in out.splitlines():
        ext = Path(p).suffix
        if EXCLUDE.search(p):
            continue
        if ext in CODE_EXT or ext in DATA_EXT or ext in PATCH_EXT:
            keep.append(p)
        elif ext == '' and p.startswith(('canon/stack/kit/', 'canon/remote/')):
            keep.append(p)
    return keep


def comment_start(line: str, ext: str) -> int:
    """Index where a comment begins on this line (len(line) when none); a rough, quote-aware scan."""
    py = ext in PY_SH or ext in {'.yaml', '.yml'}
    q = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if q:
            if ch == '\\':
                i += 2
                continue
            if ch == q:
                q = None
        elif ch in '"\'':
            q = ch
        elif py and ch == '#':
            if ext == '.sh' and i > 0 and line[i - 1] in '$(':
                pass
            else:
                return i
        elif not py and line.startswith('//', i):
            return i
        elif not py and line.startswith('/*', i):
            return i
        i += 1
    return n


def scan_file(repo: Path, rel: str):
    ext = Path(rel).suffix
    try:
        text = (repo / rel).read_text(errors='replace')
    except OSError:
        return []
    lines = text.splitlines()
    hits = []
    in_block = False
    docflags = _docstring_lines(lines) if ext == '.py' else None
    for idx, raw in enumerate(lines):
        line = raw
        if ext in PATCH_EXT:
            if not raw.startswith('+') or raw.startswith('+++'):
                continue
            line = raw[1:]
        stripped = line.lstrip()
        cstart = comment_start(line, ext)
        whole_comment = False
        if ext in C_FAMILY or ext in PATCH_EXT or ext == '.go':
            if in_block:
                whole_comment = True
                if '*/' in line:
                    in_block = False
            elif stripped.startswith(('/*', '*', '//')):
                whole_comment = True
                if stripped.startswith('/*') and '*/' not in stripped:
                    in_block = True
        if stripped.startswith('#') and ext in PY_SH:
            whole_comment = True
        if ext in DATA_EXT and PROSE_KEY.search(line):
            whole_comment = True
        if docflags and docflags[idx]:
            whole_comment = True
        seen = set()
        for cat, klass, rx, exts, ctx in RULES:
            if exts is not None and ext not in exts:
                continue
            for m in rx.finditer(line):
                if ctx is not None and not ctx.search(line):
                    break
                if cat in FILTERS and not FILTERS[cat](m.group(0)):
                    continue
                is_note = whole_comment or m.start() >= cstart
                key = (cat, is_note)
                if key in seen:
                    break
                seen.add(key)
                k = 'note' if is_note else klass
                c2 = cat
                if cat == 'version_branch' and not is_note and ASSERT.search(line):
                    c2, k = 'pin_assert', 'a'       # a receipt/pin check: becomes a per-build pins lookup (runtime_pins.pins_for)
                # a version/build literal inside an assert is a pin check (data); inside if/elif a branch (c, caught above)
                guarded = None
                if cat in ('private_selector', 'private_class', 'private_ivar', 'swizzle') and not is_note:
                    window = '\n'.join(lines[max(0, idx - 3):idx + 4])
                    guarded = bool(GUARD.search(window))
                hits.append({'path': rel, 'line': idx + 1, 'category': c2, 'class': k,
                             'scope': 'lab' if LAB_TOOLING.search(rel) else 'product',
                             'specific': bool(RUNTIME_SPECIFIC.search(line)),
                             'assert': bool(ASSERT.search(line)) or None, 'guarded': guarded})
                break
    return hits


def _docstring_lines(lines: list[str]) -> list[bool]:
    """True for lines inside a triple-quoted string that starts a line (docstrings and long help texts)."""
    flags, inside, delim = [], False, None
    for ln in lines:
        s = ln.strip()
        if inside:
            flags.append(True)
            if delim in s:
                inside = False
            continue
        m = re.match(r'^[rRbBuU]?("""|\'\'\')', s)
        if m:
            d = m.group(1)
            flags.append(True)
            if s.count(d) < 2:
                inside, delim = True, d
            continue
        flags.append(False)
    return flags


def census(repo: Path = REPO) -> dict:
    files = tracked_files(repo)
    hits = []
    for rel in files:
        hits.extend(scan_file(repo, rel))
    head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo, capture_output=True, text=True).stdout.strip()
    return {'kind': 'frostline-runtime-census', 'schema_version': 1, 'head': head, 'files_scanned': len(files),
            'hits': hits}


def summarize(c: dict) -> dict:
    hits = c['hits']
    by_class = collections.Counter(h['class'] for h in hits)
    by_cat = collections.defaultdict(collections.Counter)
    by_file = collections.defaultdict(collections.Counter)
    lines_by_class = collections.defaultdict(set)
    for h in hits:
        by_cat[h['category']][h['class']] += 1
        by_file[h['path']][h['class']] += 1
        lines_by_class[h['class']].add((h['path'], h['line']))
    by_scope = collections.defaultdict(collections.Counter)
    edit_lines = collections.defaultdict(set)
    for h in hits:
        by_scope[h['scope']][h['class']] += 1
        if h['class'] in CLASSES and h['specific']:
            edit_lines[h['scope']].add((h['path'], h['line']))
    guarded = collections.Counter((h['category'], h['guarded']) for h in hits if h['guarded'] is not None)
    files_by_class = {k: len({p for p, _ in v}) for k, v in lines_by_class.items()}
    return {'head': c['head'], 'files_scanned': c['files_scanned'],
            'hits_by_class': dict(by_class),
            'hits_by_scope': {k: dict(v) for k, v in by_scope.items()},
            'runtime_specific_lines': {k: len(v) for k, v in edit_lines.items()},
            'runtime_specific_files': {k: len({p for p, _ in v}) for k, v in edit_lines.items()},
            'lines_by_class': {k: len(v) for k, v in lines_by_class.items()},
            'files_by_class': files_by_class,
            'by_category': {k: dict(v) for k, v in sorted(by_cat.items())},
            'guarded': {'%s/%s' % (k, 'guarded' if g else 'unguarded'): n for (k, g), n in sorted(guarded.items())},
            'by_file': {k: dict(v) for k, v in by_file.items()}}


def area(path: str) -> str:
    parts = path.split('/')
    if parts[0] == 'canon' and len(parts) > 2:
        return '/'.join(parts[:3]) if parts[1] in ('stack', 'darling') else '/'.join(parts[:2])
    return '/'.join(parts[:2])


def markdown(s: dict, top: int = 40) -> str:
    out = ['# Runtime census at %s' % s['head'][:12], '',
           'Files scanned: %d. Hits are (file, line, category); a line can carry two categories.' % s['files_scanned'], '',
           '| class | hits | distinct lines | files |', '|---|---:|---:|---:|']
    for k in ('a', 'b', 'c', 'note'):
        out.append('| %s (%s) | %d | %d | %d |' % (k, CLASS_NAME[k], s['hits_by_class'].get(k, 0),
                                                    s['lines_by_class'].get(k, 0), s['files_by_class'].get(k, 0)))
    out += ['', '| category | a | b | c | note |', '|---|---:|---:|---:|---:|']
    for cat, v in s['by_category'].items():
        out.append('| %s | %s |' % (cat, ' | '.join(str(v.get(k, 0)) for k in ('a', 'b', 'c', 'note'))))
    if s['guarded']:
        out += ['', 'Private ObjC lookups with a nil/respondsToSelector guard within 3 lines:', '']
        out += ['- %s: %d' % (k, n) for k, n in s['guarded'].items()]
    areas = collections.defaultdict(collections.Counter)
    for p, v in s['by_file'].items():
        for k, n in v.items():
            areas[area(p)][k] += n
    out += ['', '## By area', '', '| area | a | b | c | note |', '|---|---:|---:|---:|---:|']
    for ar, v in sorted(areas.items(), key=lambda kv: -sum(kv[1][k] for k in CLASSES)):
        out.append('| %s | %s |' % (ar, ' | '.join(str(v.get(k, 0)) for k in ('a', 'b', 'c', 'note'))))
    out += ['', '## Top files by code hits (a+b+c)', '', '| file | a | b | c | note |', '|---|---:|---:|---:|---:|']
    ranked = sorted(s['by_file'].items(), key=lambda kv: -sum(kv[1].get(k, 0) for k in CLASSES))
    for p, v in ranked[:top]:
        out.append('| `%s` | %s |' % (p, ' | '.join(str(v.get(k, 0)) for k in ('a', 'b', 'c', 'note'))))
    return '\n'.join(out) + '\n'


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--repo', default=str(REPO))
    ap.add_argument('--json', help='write every hit here')
    ap.add_argument('--markdown', help='write the summary as Markdown here')
    ap.add_argument('--summary', action='store_true', help='print the summary JSON (without by_file)')
    ap.add_argument('--top', type=int, default=40)
    a = ap.parse_args(argv)
    c = census(Path(a.repo))
    s = summarize(c)
    if a.json:
        Path(a.json).write_text(json.dumps(c, indent=1) + '\n')
    if a.markdown:
        Path(a.markdown).write_text(markdown(s, a.top))
    if a.summary or not (a.json or a.markdown):
        print(json.dumps({k: v for k, v in s.items() if k != 'by_file'}, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
