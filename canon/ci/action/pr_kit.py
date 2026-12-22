#!/usr/bin/env python3
"""Lay a pull request over the installed release kit, on a throwaway CI runner, and say which of its files a device ran.

  pr_kit.py plan --repo HEAD --release TAG --base REF    what goes in the kit, and every file the pull request changes (JSON)
  sudo pr_kit.py apply --repo HEAD --plan P --built DIR  put it there and re-pin the kit (root; the kit is changed for good)
  pr_kit.py report --plan P --opened LIST                the changed files the device did not run, each with why (JSON)
  pr_kit.py judge --repo HEAD --base REF --comments C    1 when the pull request changes what judges it and nobody accepted it

A release kit holds this repository's scripts byte for byte (canon/stack at stack/, runtime at frostline/runtime/) and the
binaries built from the rest. The whole head goes in, not only the pull request's own diff: main has moved since the release,
and one file of it beside the release's others would be a mix nobody ships.
  scripts  files that run as they are (Python, shell, JSON): every one that differs from the kit's
  go       canon/go: the caller builds frostline-core and the frostline front into --built, and they replace the kit's
A hosted runner cannot build the rest: native code needs Apple's simulator SDK, the Darling patches the full core build.

The report starts from every changed file. A file counts as run when the device run opened it in the kit (opened.py), or
when it is compiled into one of the two Go binaries. Tests, documents and tools are left aside by name (NOT_DEVICE); whatever
is none of these is listed, so a new kind of file is reported until somebody says otherwise.
Never run `apply` on a machine you keep: there is no restore.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = {'.py', '.sh', '.json', '.ts', '.js', ''}
NATIVE = {'.c', '.h', '.m', '.mm', '.cpp', '.cc', '.inc', '.S', '.swift', '.metal', '.entitlements'}


BUILD = re.compile(r'(^|/)(build|make)[^/]*\.(py|sh)$|/inputs\.json$')   # part of a prebuilt helper's key: a changed one would make the launch
# rebuild that helper from archives a runner does not have, so it stays out of the kit
NOT_DEVICE = ('docs/', 'canon/docs/', 'canon/ci/', 'review/', 'preview/', '.github/', 'LICENSE', 'COPYING', 'NOTICE', 'THIRD-PARTY-NOTICES',
              '.git', 'uv.lock', 'pyproject.toml', 'EXPORT-MANIFEST.json')
PARITYLAB = 'canon/valtools/paritylab/'
JUDGE = {'action.yml', '.github/workflows/paritylab.yml', 'canon/ci/release-key.pub'} | {'canon/ci/action/' + n for n in ('paritylab.sh', 'pr_kit.py', 'opened.py', 'install.sh')}
ACCEPT = 'accept-paritylab-check'
MAY_ACCEPT = {'OWNER', 'MEMBER', 'COLLABORATOR'}
GO_LIST = '{{if not .Standard}}{{range .GoFiles}}{{$.Dir}}/{{.}}\n{{end}}{{range .EmbedFiles}}{{$.Dir}}/{{.}}\n{{end}}{{end}}'


def kit_path(path: str) -> str | None:
    """where the kit keeps this repository file, or None for a file no kit has"""
    if path.startswith('canon/stack/'):
        return path.removeprefix('canon/')
    return 'frostline/' + path if path.startswith('runtime/') else None


def git(repo: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, check=True).stdout


def names(repo: Path, *args: str) -> set[str]:
    return {name for name in git(repo, *args).split('\0') if name}


def is_test(path: str) -> bool:
    return '/tests/' in path or '/testdata/' in path or path.endswith('_test.go') or Path(path).suffix == '.md'


def is_judge(path: str) -> bool:
    """what decides the verdict: the gate, its floor, steps and recordings, and the job that runs them"""
    return path in JUDGE or (path.startswith(PARITYLAB) and not path.startswith(PARITYLAB + 'app/') and not is_test(path))


def plan(tracked: dict[str, str], added: set[str], changed: set[str], go_moved: bool, kit_files: dict[str, str],
         go_files: set[str]) -> dict[str, Any]:
    """TRACKED: the head's files with their sha256. ADDED: those the release did not have. CHANGED: the pull request's, deleted
    ones too. GO_FILES: what the two Go binaries are compiled from."""
    kit_folders = {str(Path(rel).parent) for rel in kit_files}
    out: dict[str, Any] = {'scripts': [], 'go': go_moved, 'drifted': 0, 'if_opened': {}, 'not_run': {}}
    for path, have in sorted(tracked.items()):
        rel, suffix = kit_path(path), Path(path).suffix
        if rel is None or is_test(path):
            continue
        if suffix in SCRIPTS and not BUILD.search(path) and (kit_files.get(rel, have) != have or (path in added and str(Path(rel).parent) in kit_folders)):
            out['scripts'].append(path)
        elif (suffix in NATIVE or BUILD.search(path)) and path not in changed and kit_files.get(rel, have) != have:
            out['drifted'] += 1
    for path in sorted(changed):
        rel, have = kit_path(path), tracked.get(path)
        if is_test(path) or is_judge(path) or path.startswith(NOT_DEVICE) or path in go_files:
            continue
        if have is None:
            out['not_run'][path] = 'deleted here, and still in the kit the device ran'
        elif path in out['scripts']:
            out['if_opened'][path] = rel
        elif not rel or kit_files.get(rel) != have:
            out['not_run'][path] = 'the device ran what the release has instead'
    return out


def not_run(chosen: dict[str, Any], opened: set[str]) -> dict[str, str]:
    """every changed file the device did not run -> why"""
    idle = {path: 'in the kit, but the device run never opened it' for path, rel in chosen['if_opened'].items() if rel not in opened}
    return dict(sorted({**chosen['not_run'], **idle}.items()))


def go_files(repo: Path) -> set[str]:
    """the repository files the two binaries are compiled from, go.mod and their build scripts with them"""
    root = repo / 'canon/go'
    env = {**os.environ, 'GOOS': 'linux', 'GOARCH': 'arm64', 'CGO_ENABLED': '0', 'GOWORK': 'off', 'GOFLAGS': '-mod=vendor', 'GOTOOLCHAIN': 'go1.25.14'}
    done = subprocess.run(['go', 'list', '-deps', '-f', GO_LIST, './cmd/frostline', './cmd/frostline-core'], cwd=root, env=env,
                          capture_output=True, text=True, check=True)
    found = {os.path.relpath(line, repo) for line in done.stdout.splitlines() if line}
    return found | {'canon/go/' + name for name in ('go.mod', 'go.sum', 'vendor/modules.txt', 'cmd/frostline/build.sh', 'cmd/frostline-core/build.sh')}


def judge_digest(files: dict[str, str]) -> str:
    """names one content of the changed judge files, so that what was accepted is what was read"""
    return sha(json.dumps(files, sort_keys=True).encode())[:16]


def accepted_by(comments: list[dict[str, Any]], digest: str) -> str | None:
    for comment in comments:
        if comment['author_association'] in MAY_ACCEPT and f'{ACCEPT} {digest}' in [line.strip() for line in comment['body'].splitlines()]:
            return comment['user']['login']
    return None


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
    first, second = commands.add_parser('plan'), commands.add_parser('apply')
    third, fourth = commands.add_parser('report'), commands.add_parser('judge')
    for command in (first, second, fourth):
        command.add_argument('--repo', type=Path, default=REPO, help="the pull request's checkout")
    for command in (first, fourth):
        command.add_argument('--base', required=True, help='the commit the pull request is compared with')
    for command in (first, second):
        command.add_argument('--home', type=Path, default=Path('/opt/frostline'), help='the installed kit')
    for command in (second, third):
        command.add_argument('--plan', type=Path, required=True)
    first.add_argument('--release', required=True, help="the installed kit's release tag, fetched into this clone")
    second.add_argument('--built', type=Path, help='the folder with frostline-core and frostline-linux-arm64, when canon/go changed')
    second.add_argument('--machine', type=Path, default=Path('/var/lib/frostline-store/machine.json'))
    third.add_argument('--opened', type=Path, required=True, help="opened.py's list of the device run")
    fourth.add_argument('--comments', type=Path, required=True, help="the pull request's comments, as GitHub's API gives them")
    args = parser.parse_args(argv)
    if args.command == 'report':
        print(json.dumps(not_run(json.loads(args.plan.read_text()), set(args.opened.read_text().splitlines())), indent=1))
        return 0
    repo = args.repo.resolve()

    def digest(path: str) -> str:
        return sha((repo / path).read_bytes()) if (repo / path).is_file() else ''
    if args.command in ('plan', 'judge'):
        changed = names(repo, 'diff', '--name-only', '--no-renames', '-z', git(repo, 'merge-base', args.base, 'HEAD').strip(), 'HEAD')
    if args.command == 'judge':
        files = {path: digest(path) for path in changed if is_judge(path)}
        if not files:
            print('This pull request does not change what judges it.')
            return 0
        name = judge_digest(files)
        who = accepted_by(json.loads(args.comments.read_text()), name)
        print(f'This pull request changes {len(files)} files of the check that judges it. The device job used the base commit\'s:')
        print('\n'.join('  ' + path for path in sorted(files)[:40]) + (f'\n  and {len(files) - 40} more' if len(files) > 40 else ''))
        print(f'Accepted by {who}: {name}' if who else f'Not accepted. A maintainer who has read them comments this line, then runs this job again:\n{ACCEPT} {name}')
        return 0 if who else 1
    home = args.home.resolve()
    if args.command == 'plan':
        tracked = {p: digest(p) for p in names(repo, 'ls-files', '-z', '--', 'canon/stack', 'canon/darling', 'runtime') if (repo / p).is_file()}
        tracked |= {p: digest(p) for p in changed if (repo / p).is_file()}
        go_moved = any(not is_test(p) for p in names(repo, 'diff', '--name-only', '--no-renames', '-z', args.release, 'HEAD', '--', 'canon/go'))
        print(json.dumps(plan(tracked, names(repo, 'diff', '--name-only', '--no-renames', '--diff-filter=A', '-z', args.release, 'HEAD'),
                              changed, go_moved, json.loads((home / 'stack/KIT-FILES.json').read_text())['files'], go_files(repo)), indent=1))
        return 0
    if os.geteuid() != 0 or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        print('pr-kit: apply changes the installed kit for good: only as root on a GitHub-hosted runner', file=sys.stderr)
        return 2
    chosen = json.loads(args.plan.read_text())
    if chosen['go'] and args.built is None:
        print('pr-kit: canon/go changed: pass --built', file=sys.stderr)
        return 2
    print('pr-kit: kit content', apply(home, args.machine, chosen['scripts'], args.built, repo)[:12])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
