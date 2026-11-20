#!/usr/bin/env python3
"""normalize_headers.py: give every patch of the Darling series one project identity, and PROVE the diff did not change.

  normalize_headers.py [DIR_OR_PATCH ...]            dry run (the default): report, write nothing
  normalize_headers.py --write [DIR_OR_PATCH ...]    rewrite the files in place
  normalize_headers.py --out OUT [DIR_OR_PATCH ...]  write the rewritten patches into OUT (the sources stay as they are)
      --identity-name NAME --identity-address ADDR   the one identity (default: a placeholder at a reserved .invalid address;
                                                     the real address is the founder's choice and replaces ADDR later)
      --drop-preamble                                remove lines before the `From <commit id>` line (default: keep, count)
      --keep-coauthors                               keep `Co-Authored-By:` trailers (default: remove them; the private Darling
                                                     tree keeps them, so removing is the reversible direction)
      --words FILE                                   a scrub word list (canon/valtools/common/scrub-words.json): count what is
                                                     left in the message parts afterwards, as counts per kind (never the text)
      --quiet                                        no per-patch table

DIR defaults to canon/darling/series next to this file. It reads `*.patch` in a folder.

What it may change, and only this, in the MESSAGE PART of a patch (everything before its first `diff --git` line):
  1. the first line `From <commit id> Mon Sep 17 ...`: the commit id of the private Darling tree becomes forty zeros;
  2. the `From:` header (and its folded continuation lines): the one identity. A header naming an internal host is the same
     rewrite; there is no patch without a `From:` line afterwards (git am would take the committer's identity instead);
  3. `Co-Authored-By:` trailers (unless --keep-coauthors).
A patch may carry lines BEFORE its `From <commit id>` line (a pasted `git log --oneline`: short ids and subjects of the private
tree). They are not part of any of the three edits, so they stay and are counted as `preamble_lines`; --drop-preamble removes
them (a decision for canon: they name private commits).
`Date:`, `Subject:`, the text of the message, the `---` line, the diffstat and every byte from the first `diff --git` line
to the end are never touched.

The proof: for each patch the sha256 of everything from its first `diff --git` line to the end is taken before and after.
The tool prints the table, exits 1 if any row differs, and refuses to write a file whose proof fails. The series is
hash-pinned in the kit recipe, so running it on the series is a release step (canon's), not a side effect of reading this.

Exit 0 = every proof holds, 1 = a proof failed or a patch cannot be read as a patch, 2 = bad arguments."""
import argparse
import collections
import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_SERIES = HERE / 'series'
IDENTITY_NAME = 'The Frostline authors'
IDENTITY_ADDRESS = 'authors@frostline.invalid'
ZERO_ID = b'0' * 40
FROM_LINE = re.compile(rb'^From [0-9a-f]{40}( .*)?$')
COAUTHOR = re.compile(rb'(?i)^co-authored-by:')
DIFF_LINE = b'diff --git '


class NotAPatch(Exception):
    pass


def split_patch(data):
    """-> (message part as a list of lines, tail bytes). The tail starts at the first `diff --git` line and is never edited."""
    if data.startswith(DIFF_LINE):
        raise NotAPatch('starts with a diff, no header')
    i = data.find(b'\n' + DIFF_LINE)
    if i < 0:
        raise NotAPatch('no `diff --git` line')
    head, tail = data[:i + 1], data[i + 1:]
    return head.split(b'\n')[:-1], tail     # head ends with a newline; drop the empty piece after it


def tail_sha256(data):
    return hashlib.sha256(split_patch(data)[1]).hexdigest()


def domain_of(from_value):
    m = re.search(rb'<[^<>]*@([^<>]+)>', from_value)
    return m.group(1).decode('ascii', 'replace').lower() if m else '?'


def classify(domain):
    """A coarse, printable class of an address domain (the names themselves are never printed)."""
    if domain == '?':
        return 'no address or unreadable'
    if domain.endswith('.invalid'):
        return domain
    if domain.endswith(('cloudapp.net', '.internal', '.local')) or domain.count('.') >= 3:
        return 'an internal host name'
    return domain


def normalize(data, identity_name=IDENTITY_NAME, identity_address=IDENTITY_ADDRESS, keep_coauthors=False, drop_preamble=False):
    """-> (new bytes, stats). Only the three edits of the module docstring, in the message part."""
    lines, tail = split_patch(data)
    # the message part ends at the `---` separator when there is one (the diffstat follows it and stays)
    sep = next((i for i, l in enumerate(lines) if l == b'---'), len(lines))
    # the mbox line `From <commit id> ...` normally is line 0; a pasted log may come first (see --drop-preamble)
    start = next((i for i, l in enumerate(lines[:sep]) if FROM_LINE.match(l)), 0)
    header_end = next((i for i, l in enumerate(lines) if i > start and l == b''), len(lines))   # headers end at the first blank line
    stats = collections.Counter()
    out = []
    in_from = False
    seen_from = False
    for i, line in enumerate(lines):
        if i < start:
            stats['preamble_lines'] += 1
            if not drop_preamble:
                out.append(line)
            continue
        if i > sep:
            out.append(line)                       # diffstat and anything after the separator: untouched
            continue
        if i == start and FROM_LINE.match(line):
            m = FROM_LINE.match(line)
            new = b'From ' + ZERO_ID + (m.group(1) or b'')
            if new != line:
                stats['commit_id_zeroed'] += 1
            out.append(new)
            continue
        if line.startswith(b'From: ') and not seen_from and i < min(sep, header_end):
            seen_from = in_from = True
            stats['from_before:' + classify(domain_of(line))] += 1
            new = b'From: ' + identity_name.encode() + b' <' + identity_address.encode() + b'>'
            if new != line:
                stats['from_rewritten'] += 1
            out.append(new)
            continue
        if in_from and i < header_end and line[:1] in (b' ', b'\t'):  # a folded continuation of the From header: part of the same header
            stats['from_continuation_dropped'] += 1
            continue
        in_from = False
        if not keep_coauthors and COAUTHOR.match(line):
            stats['coauthor_trailers_removed'] += 1
            continue
        out.append(line)
    if not seen_from:
        # no From header at all: add the identity right after the first line, as git format-patch writes it
        pos = next((k + 1 for k, l in enumerate(out) if FROM_LINE.match(l)), 0)
        out.insert(pos, b'From: ' + identity_name.encode() + b' <' + identity_address.encode() + b'>')
        stats['from_added'] += 1
    # a trailer removed at the end of the message leaves two blank lines before `---`: keep one
    j = None
    for k, l in enumerate(out):
        if l == b'---':
            j = k
            break
    if j is not None and stats['coauthor_trailers_removed']:
        while j >= 2 and out[j - 1] == b'' and out[j - 2] == b'':
            del out[j - 1]
            j -= 1
            stats['blank_line_collapsed'] += 1
    return b'\n'.join(out) + b'\n' + tail, stats


EMAIL = re.compile(rb'[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})')


def address_domains(data):
    """Counts of address domains (by class, never the address) in the message part and its diffstat, i.e. above the first diff."""
    lines, _ = split_patch(data)
    return collections.Counter(classify(m.group(1).decode('ascii', 'replace').lower()) for m in EMAIL.finditer(b'\n'.join(lines)))


def messages_hits(data, words):
    """Counts per scrub kind in the message part (the part this tool may edit). Text is never returned."""
    names, rx = words
    lines, _ = split_patch(data)
    msg = b'\n'.join(lines)
    return collections.Counter(names[int(m.lastgroup[1:])] for m in rx.finditer(msg))


def load_words(path):
    d = json.loads(Path(path).read_text())
    names = list(d['kinds'])
    rx = re.compile(b'|'.join(b'(?P<k%d>%s)' % (i, d['kinds'][k].encode()) for i, k in enumerate(names)), re.I)
    return names, rx


def patch_files(args):
    paths = []
    for a in (args or [str(DEFAULT_SERIES)]):
        p = Path(a)
        if p.is_dir():
            paths += sorted(p.glob('*.patch'))
        elif p.is_file():
            paths.append(p)
        else:
            raise SystemExit('normalize_headers.py: %s is neither a folder nor a file' % a)
    return paths


def run(paths, identity_name, identity_address, keep_coauthors, words=None, quiet=False, out_dir=None, write=False, stream=None, drop_preamble=False):
    """Returns (ok, report dict). Writes only when `write` or `out_dir` is given AND every proof held."""
    stream = stream or sys.stdout
    rows, totals, bad, new_blobs = [], collections.Counter(), [], {}
    remaining, domains_before, domains_after = collections.Counter(), collections.Counter(), collections.Counter()
    for p in paths:
        data = p.read_bytes()
        try:
            new, stats = normalize(data, identity_name, identity_address, keep_coauthors, drop_preamble)
            before, after = tail_sha256(data), tail_sha256(new)
        except NotAPatch as e:
            bad.append((p.name, str(e)))
            continue
        ok = before == after
        if not ok:
            bad.append((p.name, 'the diff part changed'))
        rows.append((p.name, before, after, ok, bool(new != data)))
        totals.update(stats)
        domains_before.update(address_domains(data))
        domains_after.update(address_domains(new))
        new_blobs[p] = new
        if words:
            remaining.update(messages_hits(new, words))
    if not quiet:
        print('%-70s %-12s %-12s %s' % ('patch', 'diff sha256', 'after', 'same'), file=stream)
        for name, b, a, ok, changed in rows:
            print('%-70s %-12s %-12s %s%s' % (name[:70], b[:12], a[:12], 'yes' if ok else 'NO', '' if changed else '  (unchanged file)'), file=stream)
    n = len(rows)
    same = sum(1 for r in rows if r[3])
    print('PROOF: %d patches, diff part identical in %d, changed in %d%s' % (n, same, n - same, '' if not bad else '; %d unreadable or failed' % len(bad)), file=stream)
    print('FILES: %d would change, %d already normalised' % (sum(1 for r in rows if r[4]), sum(1 for r in rows if not r[4])), file=stream)
    for k, v in sorted(totals.items()):
        print('  %-48s %d' % (k, v), file=stream)
    fmt = lambda c: ', '.join('%s %d' % kv for kv in sorted(c.items())) or 'none'
    print('ADDRESS DOMAINS in the message parts, by class: before: %s | after: %s' % (fmt(domains_before), fmt(domains_after)), file=stream)
    if words:
        print('REMAINING in the message parts after the rewrite, by scrub kind: %s' % (', '.join('%s %d' % kv for kv in remaining.most_common()) or 'none'), file=stream)
    for name, why in bad:
        print('  FAILED %s: %s' % (name, why), file=stream)
    ok_all = not bad
    if ok_all and (write or out_dir):
        if out_dir:
            Path(out_dir).mkdir(parents=True, exist_ok=True)
        for p, new in new_blobs.items():
            dest = Path(out_dir) / p.name if out_dir else p
            if not out_dir and new == p.read_bytes():
                continue
            dest.write_bytes(new)
        print('WROTE %d files%s' % (len(new_blobs), (' into %s' % out_dir) if out_dir else ' in place'), file=stream)
    elif (write or out_dir) and not ok_all:
        print('NOTHING WRITTEN: a proof failed', file=stream)
    return ok_all, {'patches': n, 'proof_same': same, 'totals': dict(totals), 'remaining': dict(remaining), 'rows': rows,
                    'domains_before': dict(domains_before), 'domains_after': dict(domains_after)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('paths', nargs='*')
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument('--write', action='store_true')
    mode.add_argument('--out')
    ap.add_argument('--identity-name', default=IDENTITY_NAME)
    ap.add_argument('--identity-address', default=IDENTITY_ADDRESS)
    ap.add_argument('--keep-coauthors', action='store_true')
    ap.add_argument('--drop-preamble', action='store_true')
    ap.add_argument('--words')
    ap.add_argument('--quiet', action='store_true')
    a = ap.parse_args(argv)
    if '<' in a.identity_name + a.identity_address or '>' in a.identity_name + a.identity_address or '\n' in a.identity_name + a.identity_address:
        print('normalize_headers.py: the identity may not contain < > or a newline', file=sys.stderr)
        return 2
    try:
        words = load_words(a.words) if a.words else None
        paths = patch_files(a.paths)
    except (OSError, ValueError, KeyError) as e:
        print('normalize_headers.py: %s' % e, file=sys.stderr)
        return 2
    if not paths:
        print('normalize_headers.py: no *.patch files found', file=sys.stderr)
        return 2
    ok, _ = run(paths, a.identity_name, a.identity_address, a.keep_coauthors, words, a.quiet, a.out, a.write, drop_preamble=a.drop_preamble)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
