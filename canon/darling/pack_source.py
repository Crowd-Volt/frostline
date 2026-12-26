#!/usr/bin/env python3
"""Pack the source of a release's Darling core, and name the archive in the core folder's SOURCE-OFFER.json.

  pack_source.py --core CORE --assets DIR

CORE is the folder core_public.py composed, built and recorded in, before it is cleaned: this reads CORE/series (the Darling
tree with the series applied) and CORE/src (the trees the binaries were compiled from). Run it from the checkout the core was
built from, after `core_public.py record` and before the kit is built: the kit carries CORE/SOURCE-OFFER.json, which names the
archive by its sha256, so the archive must exist first.

It writes DIR/frostline-darling-source-<commit>.tar.xz (README-SOURCE.md beside this file says what is in it) and refuses
when this checkout is not the one the core's own record names, file by file. The same core and checkout give the same bytes."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import IO

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import core_public as cp  # noqa: E402

# the trees the binaries were compiled from that darling/ does not hold whole, as built: dyld from the base build, the rest
# from the build with the series
COMPILED = ('base/src/external/dyld', 'canon/src/external/libplatform', 'canon/src/external/libpthread', 'canon/src/startup')
# build/: the scripts and records that rebuild the core
BUILD = ('README-SOURCE.md', 'base.json', 'base-o2-overrides.diff', 'base_replay.py', 'build_canon3.py', 'core_public.py',
         'core_record.py', 'darling_series.py', 'export_split.sh', 'series-at.json', 'superseded.json', 'tpidrro_rows.py')

ENV = {'TAR_OPTIONS': '', 'XZ_OPT': '', 'XZ_DEFAULTS': ''}   # tar and xz read options from the environment


def checked_core(core: Path) -> tuple[dict, list[str]]:
    """(the core record's darling_tree, the order its patches are applied in), refused unless this checkout holds the very files
    the record names and CORE/series is still at the recorded commit"""
    try:
        tree = json.loads((core / 'core.json').read_text())['darling_tree']
        named, head, digest = tree['series_files'], tree['head'], tree['series_digest']
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise cp.Refused(f'{core} holds no recorded core (core.json: {e}): run core_public.py record first') from None
    other = sorted(rel for rel, want in named.items() if not (cp.REPO / rel).is_file() or cp.sha(cp.REPO / rel) != want)
    if other:
        raise cp.Refused(f'this checkout is not the one the core was built from ({len(other)} files differ: {", ".join(other[:3])})')
    seed, added = cp.series_order(cp.CORE_JSON, cp.SERIES)
    if digest != {'order': [f.name for f in seed + added], 'files': {f.name: cp.sha(f) for f in seed + added}}:
        raise cp.Refused("this checkout's patches are not the ones the core was built from")
    if cp.git('rev-parse', 'HEAD', cwd=core / 'series') != head or cp.git('status', '--porcelain', cwd=core / 'series'):
        raise cp.Refused(f'{core / "series"} is not a clean checkout of {head}, the commit the core records')
    return tree, digest['order']


def piped(what: str, first: list[str], second: list[str], into: IO[bytes] | None = None) -> None:
    """FIRST | SECOND, the result in INTO; a failure of either one refuses"""
    env = {**cp.env(), **ENV}
    with subprocess.Popen(first, stdout=subprocess.PIPE, env=env) as p:
        end = subprocess.run(second, stdin=p.stdout, stdout=into, env=env, check=False).returncode
    if p.returncode or end:
        raise cp.Refused(f'{what} failed ({first[0]} {p.returncode}, {second[0]} {end})')


def fill(stage: Path, core: Path, head: str, order: list[str]) -> int:
    """the archive's files in STAGE. -> how many patches it carries"""
    for d in ('darling', 'darling-compiled', 'build/series'):
        (stage / d).mkdir(parents=True)
    piped(f'reading {core / "series"}', ['git', '-C', str(core / 'series'), 'archive', head], ['tar', '-xf', '-', '-C', str(stage / 'darling')])
    for rel in COMPILED:
        if not (core / 'src' / rel).is_dir():
            raise cp.Refused(f'{core} has no src/{rel}: pack the source before the core folder is cleaned')
        shutil.copytree(core / 'src' / rel, stage / 'darling-compiled' / rel, symlinks=True, ignore=shutil.ignore_patterns('.git'))
    for name in BUILD:
        shutil.copyfile(HERE / name, stage / 'build' / name)
    patches = cp.series_entries(cp.SERIES)
    for name in patches:
        (stage / 'build/series' / name).write_bytes(cp.read_regular(cp.SERIES / name))
    base = cp.git('rev-list', '--max-parents=0', head, cwd=core / 'series')
    (stage / 'SOURCE.json').write_text(json.dumps({
        'darling_commit': head, 'darling_base_commit': base,
        'darling_base_tree': cp.git('rev-parse', base + '^{tree}', cwd=core / 'series'),
        'series': f'{len(patches)} patches in build/series', 'series_order': order}, indent=1) + '\n')
    return len(patches)


def archive(stage: Path, out: Path) -> None:
    """OUT, the same bytes for the same files: sorted, no owner, no time, no umask"""
    tar = ['tar', '--sort=name', '--mtime=@0', '--owner=0', '--group=0', '--numeric-owner', '--mode=u+rwX,go+rX,go-w',
           '-C', str(stage), '-cf', '-', '.']
    try:
        with out.open('xb') as f:
            piped(f'packing {out.name}', tar, ['xz', '-6', '-T2'], f)
    except cp.Refused:
        out.unlink()
        raise


def pack(core: Path, assets: Path) -> Path:
    """the archive in ASSETS and its name, sha256 and size in CORE/SOURCE-OFFER.json. -> the archive"""
    tree, order = checked_core(core)
    head = tree['head']
    out = assets / f'frostline-darling-source-{head[:12]}.tar.xz'
    if out.exists():
        raise cp.Refused(f'{out} exists: an archive is packed once')
    with tempfile.TemporaryDirectory(prefix='.source-', dir=assets) as d:
        stage = Path(d) / 'stage'
        patches = fill(stage, core, head, order)
        archive(stage, out)
    with out.open('rb') as f:
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    offer = json.loads(cp.LEGAL_OFFER.read_text())
    offer.update(tarball=out.name, sha256=digest, bytes=out.stat().st_size, darling_head=head,
                 series=f'{patches} patches in build/series')
    (core / cp.OFFER).write_text(json.dumps(offer, indent=1) + '\n')
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--core', type=Path, required=True, help="core_public.py's --out folder, recorded and not cleaned")
    ap.add_argument('--assets', type=Path, required=True, help="the release's assets folder")
    a = ap.parse_args(argv)
    try:
        out = pack(a.core.resolve(strict=True), a.assets.resolve(strict=True))
    except (cp.Refused, OSError, subprocess.SubprocessError) as e:
        print(f'pack_source.py: refused: {e}', file=sys.stderr)
        return 1
    print(out, cp.sha(out), out.stat().st_size, 'bytes')
    return 0


if __name__ == '__main__':
    sys.exit(main())
