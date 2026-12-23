#!/usr/bin/env python3
"""The check of a release's core against a second build of it and against the core of the last release, by each artifact's
defined external symbols (exports) and undefined symbols (imports).

  core_check.py --core D --again D2 --last-kit KIT.tar --out D/core_check.json [--changes FILE] [--nm LLVM_NM]

1. **Built twice.** D is the core folder to be released (core_public.py compose, build and record). D2 is a second one, made by
   compose and build from the same commit, in another folder and with another number of jobs (or on another machine: copy its
   compose.json, build.json and artifacts/ here). Every artifact must have the same exports and imports in both. Whether the
   bytes are the same too is written down, not demanded.
2. **Against the last release.** KIT.tar is the published kit of the last release. Every export and import that the new core has
   more or less than that one must be named in canon/darling/core-changes.json, with its reason. That file is part of the pull
   request that claims the release, so somebody reads each change. A named change that did not happen is refused too: the
   file says what this core changes, not what it might. The file also pins KIT.tar by its sha256 (SHA256SUMS of that release).

The report goes beside the core's core.json. The seal pins it, and refuses a release whose report is missing, did not pass,
or is of other artifacts or another series (canon/stack/seal.py). Exit 0: passed. 1: not (the report is written, and says
what differs). 2: an input is missing or is not what it must be; nothing is written."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import core_public as cp  # noqa: E402

CHANGES = HERE / 'core-changes.json'
KINDS = ('export added', 'export removed', 'import added', 'import removed')
Symbols = tuple[frozenset[str], frozenset[str]]
Reader = Callable[[Path], Symbols]


class Missing(Exception):
    pass


def canonical_sha(obj: dict) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def nm_reader(nm: str | None) -> Reader:
    return lambda p: (frozenset(cp.exports(p, nm)), frozenset(cp.imports(p, nm)))


def load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise Missing(f'{path} cannot be read: {e}') from None
    if not isinstance(data, dict):
        raise Missing(f'{path} is not an object')
    return data


def digests(folder: Path) -> dict[str, str]:
    """{artifact: sha256} of the seven in FOLDER"""
    gone = [n for n in cp.ARTIFACTS if not (folder / n).is_file()]
    if gone:
        raise Missing(f'{folder} has no {", ".join(gone)}')
    return {n: cp.sha(folder / n) for n in cp.ARTIFACTS}


def symbols(folder: Path, read: Reader) -> dict[str, Symbols]:
    """{artifact: (exports, imports)}. An artifact without any export was not read: each of the seven has some, and a reader
    that fails would make any two cores equal."""
    out = {n: read(folder / n) for n in cp.ARTIFACTS}
    blind = [n for n, (exports, _) in out.items() if not exports]
    if blind:
        raise Missing(f'no exports could be read from {", ".join(blind)} in {folder} (llvm-nm)')
    return out


def differences(old: dict[str, Symbols], new: dict[str, Symbols]) -> list[dict[str, str]]:
    """every export and import NEW has more or less than OLD, as core-changes.json names one"""
    return [{'artifact': name, 'change': what, 'symbol': symbol}
            for name in cp.ARTIFACTS
            for what, found in zip(KINDS, (new[name][0] - old[name][0], old[name][0] - new[name][0],
                                           new[name][1] - old[name][1], old[name][1] - new[name][1]), strict=True)
            for symbol in sorted(found)]


def changes_file(path: Path) -> dict:
    """core-changes.json: {"release": the kit number it is for, "last": {"release", "kit_sha256"}, "changes": [{"artifact",
    "change", "symbol", "reason"}]}, refused in any other shape: each change once, each with a reason"""
    data = load(path)
    last, rows = data.get('last'), data.get('changes')
    if (set(data) != {'release', 'last', 'changes'} or not isinstance(data['release'], str) or not isinstance(last, dict)
            or set(last) != {'release', 'kit_sha256'} or not isinstance(rows, list)):
        raise Missing(f'{path} is not {{release, last: {{release, kit_sha256}}, changes: [...]}}')
    seen = set()
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'artifact', 'change', 'symbol', 'reason'} or row['artifact'] not in cp.ARTIFACTS
                or row['change'] not in KINDS or not isinstance(row['reason'], str) or len(row['reason'].split()) < 3):
            raise Missing(f'{path}: a change names artifact, change ({", ".join(KINDS)}), symbol and a reason in words: {row}')
        key = (row['artifact'], row['change'], row['symbol'])
        if key in seen:
            raise Missing(f'{path} names {" ".join(key)} twice')
        seen.add(key)
    return data


def same_source(core: Path, again: Path) -> list[int]:
    """D and D2 are two builds of one source: the same patches, base and pinned inputs, in two folders and with two numbers of
    jobs, each still holding what its own build wrote. -> the two numbers of jobs"""
    if core.resolve() == again.resolve():
        raise Missing('--again is the same folder as --core: build the core a second time, in another folder')
    composed, built = [load(d / 'compose.json') for d in (core, again)], [load(d / 'build.json') for d in (core, again)]
    for key in ('base_tree', 'head_tree', 'series_digest', 'input_pins'):
        if composed[0].get(key) is None or composed[0][key] != composed[1].get(key):
            raise Missing(f'the two builds are not of one source: their compose.json differ in {key}')
    for d, rec in zip((core, again), built, strict=True):
        if {n: a['sha256'] for n, a in rec.get('artifacts', {}).items()} != digests(d / 'artifacts'):
            raise Missing(f'{d}/artifacts are not the files its build.json names')
    jobs, places = [b.get('jobs') for b in built], [(b.get('prefix_roots') or {}).get('out') for b in built]
    if None in places or places[0] == places[1]:
        raise Missing(f'both cores were built in the folder {places[0]}: build the second one in another')
    if None in jobs or jobs[0] == jobs[1]:
        raise Missing(f'both cores were built with {jobs[0]} jobs: build the second one with another number (--jobs)')
    return jobs


def last_core(kit: Path, want: str, into: Path) -> Path:
    """the seven artifacts of the published KIT, whose sha256 is WANT, unpacked INTO"""
    if not kit.is_file() or cp.sha(kit) != want:
        raise Missing(f'{kit} is not the kit core-changes.json names (sha256 {want})')
    with tarfile.open(kit) as t:
        for name in cp.ARTIFACTS:
            try:
                member = t.extractfile(f'./core/artifacts/{name}')
            except KeyError:
                member = None
            if member is None:
                raise Missing(f'{kit} has no core/artifacts/{name}')
            (into / name).write_bytes(member.read())
    return into


def report(core: Path, again: Path, kit: Path, changes: dict, read: Reader) -> dict:
    tree = load(core / 'core.json').get('darling_tree') or {}
    if not isinstance(tree.get('series_digest'), dict):
        raise Missing(f'{core}/core.json names no series digest: run core_public.py record first')
    if tree['series_digest'] != load(core / 'compose.json').get('series_digest'):
        raise Missing(f'{core}/core.json is not the record of the core composed there')
    if tree.get('release_series') is True and tree.get('series_release') != changes['release']:
        raise Missing(f'core-changes.json is for {changes["release"]}, this core is of {tree.get("series_release")}')
    jobs = same_source(core, again)
    ours, second = digests(core / 'artifacts'), digests(again / 'artifacts')
    now = symbols(core / 'artifacts', read)
    twice = differences(now, symbols(again / 'artifacts', read))
    with tempfile.TemporaryDirectory(prefix='core-check-') as d:
        before = last_core(kit, changes['last']['kit_sha256'], Path(d))
        released, found = digests(before), differences(symbols(before, read), now)
    named = {(c['artifact'], c['change'], c['symbol']): c for c in changes['changes']}
    keys = {(f['artifact'], f['change'], f['symbol']) for f in found}
    unnamed = [f for f in found if (f['artifact'], f['change'], f['symbol']) not in named]
    unused = [c for key, c in named.items() if key not in keys]
    return {'series_digest_sha256': canonical_sha(tree['series_digest']), 'release': changes['release'], 'artifacts': ours,
            'twice': {'jobs': jobs, 'same_bytes': [n for n in ours if ours[n] == second[n]], 'differences': twice},
            'last': {**changes['last'], 'same_bytes': [n for n in ours if ours[n] == released[n]],
                     'changes': [named[k] for k in sorted(keys & named.keys())], 'unnamed': unnamed, 'unused': unused},
            'passed': not (twice or unnamed or unused)}


def main(argv: list[str] | None = None, read: Reader | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--core', type=Path, required=True, help='the core folder to be released, recorded')
    ap.add_argument('--again', type=Path, required=True, help='the core folder of the second build')
    ap.add_argument('--last-kit', type=Path, required=True, help="the last release's published kit")
    ap.add_argument('--changes', type=Path, default=CHANGES)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--nm', help="the llvm-nm to read symbols with (default: core_public.py's toolchain)")
    a = ap.parse_args(argv)
    try:
        rep = report(a.core, a.again, a.last_kit, changes_file(a.changes), read or nm_reader(a.nm))
    except (Missing, cp.Refused, OSError, ValueError, tarfile.TarError) as e:
        print(f'core_check.py: {e}', file=sys.stderr)
        return 2
    a.out.write_text(json.dumps(rep, indent=1, sort_keys=True) + '\n')
    total = len(rep['artifacts'])
    print(f'built twice ({rep["twice"]["jobs"][0]} and {rep["twice"]["jobs"][1]} jobs): {len(rep["twice"]["differences"])} symbols '
          f'differ, {len(rep["twice"]["same_bytes"])} of {total} files are the same bytes')
    print(f'against {rep["last"]["release"]}: {len(rep["last"]["changes"])} named changes, {len(rep["last"]["unnamed"])} not named, '
          f'{len(rep["last"]["unused"])} named but not there, {len(rep["last"]["same_bytes"])} of {total} files are the same bytes')
    for what, rows in (('differs between the two builds', rep['twice']['differences']), ('not named', rep['last']['unnamed']),
                       ('named but not there', rep['last']['unused'])):
        for row in rows[:40]:
            print(f'  {what}: {row["artifact"]}: {row["change"]} {row["symbol"]}')
    print('core', 'PASSED' if rep['passed'] else 'REFUSED', '->', a.out)
    return 0 if rep['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
