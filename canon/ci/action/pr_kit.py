#!/usr/bin/env python3
"""Lay this checkout over the installed release kit, on a throwaway CI runner, so a device check runs the pull request.

  pr_kit.py plan --release TAG --base REF              what goes in the kit, and what of this pull request cannot (JSON)
  sudo pr_kit.py apply --plan PLAN.json --built DIR    put it there and re-pin the kit (root; the kit is changed for good)

A release kit holds this repository's scripts byte for byte (canon/stack at stack/, runtime at frostline/runtime/) and the
binaries built from the rest. The whole head goes in, not only the pull request's own diff: main has moved since the release,
and one file of it beside the release's others would be a mix nobody ships.
  scripts      files that run as they are (Python, shell, JSON): every one that differs from the kit's
  go           canon/go: the caller builds frostline-core and the frostline front into --built, and they replace the kit's
  not_covered  native sources this pull request changes (C, Objective-C, Swift, assembly, shaders, the Darling patches). They
               need Apple's simulator SDK or the full core build, which a hosted runner does not have: the device runs the
               release's build of them, and the check must say so
  drifted      how many native files main changed since the release, the same way: the device does not have them either
Never run `apply` on a machine you keep: there is no restore.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = {'.py', '.sh', '.json', '.ts', '.js', ''}
NATIVE = {'.c', '.h', '.m', '.mm', '.cpp', '.cc', '.inc', '.S', '.swift', '.metal', '.entitlements'}


def kit_path(path: str) -> str | None:
    """where the kit keeps this repository file, or None for a file no kit has"""
    if path.startswith('canon/stack/'):
        return path.removeprefix('canon/')
    return 'frostline/' + path if path.startswith('runtime/') else None


def git(*args: str) -> str:
    return subprocess.run(['git', '-C', str(REPO), *args], capture_output=True, text=True, check=True).stdout


def names(*args: str) -> set[str]:
    return {name for name in git(*args).split('\0') if name}


def is_test(path: str) -> bool:
    return '/tests/' in path or '/testdata/' in path or path.endswith('_test.go') or Path(path).suffix == '.md'


def plan(tracked: dict[str, str], added: set[str], changed: set[str], go_moved: bool, kit_files: dict[str, str]) -> dict[str, Any]:
    """TRACKED: this checkout's files with their sha256. ADDED: those the release did not have. CHANGED: this pull request's."""
    kit_folders = {str(Path(rel).parent) for rel in kit_files}
    out: dict[str, Any] = {'scripts': [], 'go': go_moved, 'not_covered': [], 'drifted': 0}
    for path in sorted(tracked.keys() | changed):
        if is_test(path):
            continue
        rel, suffix, have = kit_path(path), Path(path).suffix, tracked.get(path)
        if path.startswith('canon/darling/') or (path.startswith('runtime/') and suffix in NATIVE):
            if rel is None or kit_files.get(rel) != have:
                if path in changed:
                    out['not_covered'].append(path)
                elif rel in kit_files:
                    out['drifted'] += 1
        elif rel and have and suffix in SCRIPTS:
            if kit_files.get(rel, have) != have or (path in added and str(Path(rel).parent) in kit_folders):
                out['scripts'].append(path)
    return out


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def content_sha(files: dict[str, str]) -> str:
    """the kit's own rule (canon/stack/kit/make_kit412.py): sha256 of its sorted file map"""
    return sha(json.dumps(files, sort_keys=True).encode())


def put(target: Path, data: bytes) -> None:
    """write a file with the owner and mode of the one it replaces, else its folder's owner (a rename: a running program
    keeps the old one)"""
    before = target.stat() if target.exists() else target.parent.stat()
    mode = before.st_mode & 0o7777 if target.exists() else 0o644
    fresh = target.with_name(target.name + '.pr-kit')
    fresh.write_bytes(data)
    os.chown(fresh, before.st_uid, before.st_gid)
    os.chmod(fresh, mode)
    os.replace(fresh, target)


def apply(home: Path, machine: Path, scripts: list[str], built: Path | None, repo: Path = REPO) -> str:
    inventory, core_file = home / 'stack/KIT-FILES.json', home / 'stack/core.json'
    record = json.loads(inventory.read_text())
    files = record['files']
    if content_sha(files) != record['content_sha256']:
        raise SystemExit('pr-kit: the installed kit does not match its own inventory; not touched')
    fresh = {}
    for path in scripts:
        rel = kit_path(path)
        if rel is None or not (home / rel).parent.is_dir():
            raise SystemExit(f'pr-kit: the installed kit has no place for {path}')
        fresh[rel] = (repo / path).read_bytes()
    if built is not None:
        for name, rel in (('frostline-core', 'libexec/frostline-core'), ('frostline-linux-arm64', 'libexec/frostline-client/frostline-linux-arm64')):
            fresh[rel] = (built / name).read_bytes()
        fresh['libexec/frostline-core.sha256'] = (sha(fresh['libexec/frostline-core']) + '\n').encode()
        fresh['libexec/frostline-client/linux-arm64.sha256'] = (sha(fresh['libexec/frostline-client/frostline-linux-arm64']) + '\n').encode()
    for rel, data in fresh.items():
        put(home / rel, data)
        if rel in files or not rel.startswith('libexec/'):   # an inventory that leaves a binary out keeps leaving it out
            files[rel] = sha(data)
    record['content_sha256'] = content_sha(files)
    put(inventory, (json.dumps(record, indent=1, sort_keys=True) + '\n').encode())
    # the launcher checks these three pins against the inventory and the runner it is about to run (launch.py)
    core = json.loads(core_file.read_text())
    core['kit']['recipe_content_sha256'] = record['content_sha256']
    runner = files['frostline/runtime/app-runner/run.py']
    for key in ('runner', 'xct_runner'):
        entry = core.get(key)
        if isinstance(entry, dict):
            if 'implementation_sha256' in entry:
                entry['implementation_sha256'] = runner
            source = Path(str(entry.get('path', '')).replace('${HOME}', str(home)))
            if 'sha256' in entry and source.is_file():
                entry['sha256'] = sha(source.read_bytes())
    put(core_file, (json.dumps(core, indent=1) + '\n').encode())
    state = json.loads(machine.read_text())
    state['kit_recipe_sha256'] = record['content_sha256']
    machine.write_text(json.dumps(state, indent=1) + '\n')   # in place: the account's namespace binds this file by its inode
    return record['content_sha256']


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    commands = parser.add_subparsers(dest='command', required=True)
    first = commands.add_parser('plan')
    first.add_argument('--release', required=True, help="the installed kit's release tag, fetched into this clone")
    first.add_argument('--base', required=True, help='the commit the pull request is compared with')
    second = commands.add_parser('apply')
    second.add_argument('--plan', type=Path, required=True)
    second.add_argument('--built', type=Path, help='the folder with frostline-core and frostline-linux-arm64, when canon/go changed')
    second.add_argument('--machine', type=Path, default=Path('/var/lib/frostline-store/machine.json'))
    for command in (first, second):
        command.add_argument('--home', type=Path, default=Path('/opt/frostline'), help='the installed kit')
    args = parser.parse_args(argv)
    home = args.home.resolve()
    if args.command == 'plan':
        merge_base = git('merge-base', args.base, 'HEAD').strip()
        tracked = {p: sha((REPO / p).read_bytes()) for p in names('ls-files', '-z', '--', 'canon/stack', 'canon/darling', 'runtime')
                   if (REPO / p).is_file()}
        go_moved = any(not is_test(p) for p in names('diff', '--name-only', '--no-renames', '-z', args.release, 'HEAD', '--', 'canon/go'))
        print(json.dumps(plan(tracked, names('diff', '--name-only', '--no-renames', '--diff-filter=A', '-z', args.release, 'HEAD'),
                              names('diff', '--name-only', '--no-renames', '-z', merge_base, 'HEAD'), go_moved,
                              json.loads((home / 'stack/KIT-FILES.json').read_text())['files']), indent=1))
        return 0
    if os.geteuid() != 0 or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        print('pr-kit: apply changes the installed kit for good: only as root on a GitHub-hosted runner', file=sys.stderr)
        return 2
    chosen = json.loads(args.plan.read_text())
    if chosen['go'] and args.built is None:
        print('pr-kit: canon/go changed: pass --built', file=sys.stderr)
        return 2
    print('pr-kit: kit content', apply(home, args.machine, chosen['scripts'], args.built)[:12])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
