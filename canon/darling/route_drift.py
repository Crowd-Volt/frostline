#!/usr/bin/env python3
"""The drift gate between canon's two core routes, for one series digest: build_canon3.py's seven artifacts (the lab route)
against core_public.py's (the public route), by each artifact's defined external symbols (exports) and undefined symbols
(imports), read with llvm-nm as core_public.py parity reads exports.

  route_drift.py --lab DIR --public DIR --series-digest FILE --run ID --out DIR/route_drift.json [--nm LLVM_NM]

DIR/artifacts/<name> are the seven artifacts (core_public.ARTIFACTS's names). FILE holds the series digest both routes were
built from: a core.json (darling_tree.series_digest), a compose.json (series_digest) or the {order, files} object itself; the
report names it by the sha256 of its canonical JSON. Writes the report to --out, route_drift.json in a core folder beside its
core.json (canary/core.sh writes it into both routes' core folders; the seal pins it and refuses one that is not equal or
names another series digest), and exits 0 when every artifact's exports and
imports are equal, 1 when not (the report is written either way), 2 when an input is missing. Runs on a lab, never in
pr_check: first in the one-core-route lab proof, then per seal (canary/core.sh).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import core_public as cp  # noqa: E402

Reader = Callable[[Path], tuple[list[str], list[str]]]


class Missing(Exception):
    pass


def series_digest(path: Path) -> dict:
    """the {order, files} object FILE holds, at its top or under series_digest or darling_tree.series_digest"""
    data = json.loads(path.read_text())
    for pick in (lambda d: d['darling_tree']['series_digest'], lambda d: d['series_digest'], lambda d: d):
        try:
            got = pick(data)
        except (KeyError, TypeError):
            continue
        if isinstance(got, dict) and set(got) == {'order', 'files'}:
            return got
    raise Missing(f'{path} holds no series digest ({{order, files}})')


def canonical_sha(obj: dict) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def nm_reader(nm: str | None) -> Reader:
    return lambda p: (cp.exports(p, nm), cp.imports(p, nm))


def drift(lab: Path, public: Path, read: Reader) -> dict:
    """{name: {exports, imports, *_only_lab, *_only_public}} for each of the seven artifacts"""
    out = {}
    for name in cp.ARTIFACTS:
        paths = [lab / 'artifacts' / name, public / 'artifacts' / name]
        gone = [str(p) for p in paths if not p.is_file()]
        if gone:
            raise Missing(f'missing artifacts: {", ".join(gone)}')
        (le, li), (pe, pi) = read(paths[0]), read(paths[1])
        out[name] = {'exports': [len(set(le)), len(set(pe))], 'imports': [len(set(li)), len(set(pi))],
                     'exports_only_lab': sorted(set(le) - set(pe)), 'exports_only_public': sorted(set(pe) - set(le)),
                     'imports_only_lab': sorted(set(li) - set(pi)), 'imports_only_public': sorted(set(pi) - set(li))}
    return out


def report(lab: Path, public: Path, digest_file: Path, run: str, read: Reader) -> dict:
    arts = drift(lab, public, read)
    equal = not any(v for a in arts.values() for k, v in a.items() if k.endswith(('_only_lab', '_only_public')))
    return {'series_digest_sha256': canonical_sha(series_digest(digest_file)), 'lab': 'build_canon3', 'public': 'core_public',
            'artifacts': arts, 'equal': equal, 'run': run}


def main(argv: list[str] | None = None, read: Reader | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--lab', type=Path, required=True, help="build_canon3.py's core folder (its artifacts/)")
    ap.add_argument('--public', type=Path, required=True, help="core_public.py's --out folder (its artifacts/)")
    ap.add_argument('--series-digest', type=Path, required=True, help='a core.json, a compose.json or the digest object')
    ap.add_argument('--run', required=True, help='the run this report belongs to')
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--nm', help="the llvm-nm to read symbols with (default: core_public.py's toolchain)")
    a = ap.parse_args(argv)
    try:
        rep = report(a.lab, a.public, a.series_digest, a.run, read or nm_reader(a.nm))
    except (Missing, OSError, ValueError) as e:
        print(f'route_drift.py: {e}', file=sys.stderr)
        return 2
    a.out.write_text(json.dumps(rep, indent=1, sort_keys=True) + '\n')
    for name, v in rep['artifacts'].items():
        print('%-34s exports %5d vs %5d  imports %5d vs %5d  %s' % (
            name, *v['exports'], *v['imports'],
            'equal' if not any(v[k] for k in v if k.endswith(('_lab', '_public'))) else 'DIFFER'))
    print('routes', 'equal' if rep['equal'] else 'DIFFER', '->', a.out)
    return 0 if rep['equal'] else 1


if __name__ == '__main__':
    sys.exit(main())
