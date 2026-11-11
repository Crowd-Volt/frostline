#!/usr/bin/env python3
"""canon4.26 (security): sweep existing run and session directories for fixture secrets and redact them in place.

    secret_sweep.py [--values-from FILE]... [--skip-newer-min N] [--dry-run] ROOT...

Values are matched in this process and never printed: the fixture password shape (every fixture password is 'Fl-' +
token_urlsafe, fixtures/_lib/fx.py new_password), plus every string value of each --values-from JSON file (a fixture's
secrets.json; TapLedger's seed credentials) and the local part of e-mail shaped values (8+ characters). A match is replaced
by '<redacted>'. Files over 64 MiB and Mach-O/ELF binaries are skipped (the logs are text). One JSON line on stdout with counts
only: files scanned, files changed, matches, per root.
"""
import json
import os
import re
import sys
from pathlib import Path

SHAPE = re.compile(rb'Fl-[A-Za-z0-9_-]{12,}')
BINARY_MAGIC = (b'\xcf\xfa\xed\xfe', b'\xce\xfa\xed\xfe', b'\xca\xfe\xba\xbe', b'\x7fELF', b'\x89PNG')
SKIP_SUFFIX = ('.o', '.dylib', '.png', '.jpg', '.car', '.a', '.so', '.zst', '.gz', '.tar', '.xz', '.sqsh')
MAX = 64 << 20


def load_values(paths):
    vals = set()

    def walk(x):
        if isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, (str, int)) and not isinstance(x, bool):
            s = str(x)
            if len(s) >= 6:
                vals.add(s)
    for p in paths:
        try:
            walk(json.loads(Path(p).read_text()))
        except (OSError, ValueError):
            continue
    shaped = re.compile(r'^[A-Za-z0-9_%+-][A-Za-z0-9._%+-]*@[A-Za-z0-9.-]+$')
    vals |= {v.split('@', 1)[0] for v in list(vals) if shaped.match(v) and len(v.split('@', 1)[0]) >= 8}
    return sorted((v.encode() for v in vals), key=len, reverse=True)


def sweep(roots, values, dry=False, skip_newer_s=0):
    import time
    now = time.time()
    out = {'files_scanned': 0, 'files_changed': 0, 'matches': 0, 'skipped_binary_or_big': 0, 'roots': {}}
    for root in roots:
        r = {'files_scanned': 0, 'files_changed': 0, 'matches': 0}
        for dirpath, dirnames, filenames in os.walk(root):
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                try:
                    if os.path.islink(p) or fn.endswith(SKIP_SUFFIX):
                        out['skipped_binary_or_big'] += 1
                        continue
                    st = os.stat(p)
                    if skip_newer_s and now - st.st_mtime < skip_newer_s:   # a live run's files: its own scrub covers them
                        out['skipped_live'] = out.get('skipped_live', 0) + 1
                        continue
                    if st.st_size > MAX or not os.path.isfile(p):
                        out['skipped_binary_or_big'] += 1
                        continue
                    with open(p, 'rb') as f:
                        b = f.read()
                except OSError:
                    continue
                if b[:4] in BINARY_MAGIC:
                    out['skipped_binary_or_big'] += 1
                    continue
                r['files_scanned'] += 1
                n = 0
                new = b
                for v in values:
                    c = new.count(v)
                    if c:
                        n += c
                        new = new.replace(v, b'<redacted>')
                new, k = SHAPE.subn(b'<redacted>', new)
                n += k
                if n:
                    r['matches'] += n
                    r['files_changed'] += 1
                    if not dry:
                        tmp = p + '.sweep-%d' % os.getpid()
                        with open(tmp, 'wb') as f:
                            f.write(new)
                        os.chmod(tmp, st.st_mode & 0o7777)
                        try:
                            os.chown(tmp, st.st_uid, st.st_gid)
                        except OSError:
                            pass
                        os.replace(tmp, p)
        out['roots'][str(root)] = r
        for k in ('files_scanned', 'files_changed', 'matches'):
            out[k] += r[k]
    return out


def main(argv):
    vals, roots, dry, newer = [], [], False, 0
    i = 0
    while i < len(argv):
        if argv[i] == '--values-from':
            vals.append(argv[i + 1])
            i += 2
            continue
        if argv[i] == '--skip-newer-min':
            newer = float(argv[i + 1]) * 60
            i += 2
            continue
        if argv[i] == '--dry-run':
            dry = True
        else:
            roots.append(argv[i])
        i += 1
    if not roots:
        print(__doc__, file=sys.stderr)
        return 2
    res = sweep([r for r in roots if os.path.isdir(r)], load_values(vals), dry, newer)
    res.update(dry_run=dry, value_sources=len(vals), missing_roots=[r for r in roots if not os.path.isdir(r)])
    print(json.dumps(res))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
