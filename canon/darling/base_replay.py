#!/usr/bin/env python3
"""Rebuild canon's Darling base (BOOTSTRAP-public.md section 2, steps 1-2) from the upstream fork and the repository alone.

  base_replay.py chain                     # print the 132-patch chain, in builder order, with each patch's sha256 checked
  base_replay.py fetch --fork F [--all]    # clone the fork at its pin, its submodules at their gitlinks (5, or all 149)
  base_replay.py replay --fork F --out D   # D/tree: the fork's src/startup and 5 submodules, the chain, the o2 delta
  base_replay.py gate --out D              # D/gate: the 3 canon subtrees as one tree; its id must equal base.json's

--fork names the clone of the fork in runtime/arm-bootstrap/inputs.lock.json ("darling"); the default is fork/ in the core
build's work folder (ARM_BOOTSTRAP_PRIVATE). With neither, fetch and replay refuse: the lock pins what the fork is, never
where a clone of it lives. The fork's .gitmodules URLs are relative (../darling-xnu.git), so a plain `git submodule update` looks for every
submodule under the fork's owner, who hosts 31 of the 149: fetch takes each from the owner when the owner has the
repository, else from darlinghq, and checks every one is at its gitlink (MEASURED 12-12: 31 from kkHAIKE, 118 from
darlinghq, all at the pin). replay needs the 5 (xnu, darlingserver, libkqueue, libplatform, libpthread); the full core
build (section 2 step 4) needs --all.

replay refuses a --out that exists. A patch that does not apply stops the replay and names it: the chain is fixed, so a
failure is a wrong input, never a step to skip.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RT = REPO / 'runtime'
BASE = REPO / 'canon/darling/base.json'
O2 = REPO / 'canon/darling/base-o2-overrides.diff'
LOCK = RT / 'arm-bootstrap/inputs.lock.json'
SUBMODULES = ('xnu', 'darlingserver', 'libkqueue', 'libplatform', 'libpthread')
# the subtrees canon's Darling tree holds (darling_series.SUBTREES): the gate's tree is these three and .gitattributes
GATED = ('src/external/xnu', 'src/external/darlingserver', 'src/external/libkqueue')
# builder order: arm-bootstrap's lock, arm-hello's lock, then arm-workqueue's inputs (arm-cpu-query 0001 is its first entry)
SOURCES = (('arm-bootstrap', 'inputs.lock.json'), ('arm-hello', 'hello.lock.json'), ('arm-workqueue', 'inputs.json'))
CHAIN_LENGTH = 132
# where a submodule the fork's owner does not host comes from: the upstream the fork's PR targets
UPSTREAM = 'https://github.com/darlinghq'
# a host that does not answer (it does not resolve, the connection fails, a 5xx) is asked again, pausing NET_PAUSE_S and
# doubling up to 30 s, for NET_WAIT_S in all: a GitHub blip passes in seconds to a minute. Only a host's own answer that it
# has no such repository, or no such commit, is final (ABSENT; a local refusal too: a clone into a folder that holds files)
NET_WAIT_S = 180.0
NET_PAUSE_S = 2.0
ABSENT = ('repository not found', "' not found", 'does not appear to be a git repository', 'could not read username',
          'returned error: 404', 'not our ref', 'reference is not a tree', 'did not contain', 'unadvertised object',
          'already exists and is not an empty directory')
# a transfer that stalls (the connection open, no bytes) is no answer too: under 1000 bytes/s for 60 s ends the call, and remote()
# asks again within NET_WAIT_S, as for any network failure
STALL = ('-c', 'http.lowSpeedLimit=1000', '-c', 'http.lowSpeedTime=60')
EXIT_UNREACHABLE = 75   # EX_TEMPFAIL: a network failure; the canary's core.sh marks it CANARY INFRA, so the build is retried


class Refused(Exception):
    pass


class Absent(Refused):
    """the remote answered: it has no such repository (or commit); never asked again"""


class Unreachable(Refused):
    """the remote did not answer within NET_WAIT_S: the network, not the input"""


def chain(rt: Path = RT) -> list[tuple[str, Path]]:
    """(repo, patch) in builder order; refuses a missing patch or one whose bytes differ from its pinned sha256."""
    out = []
    for folder, name in SOURCES:
        for entry in json.loads((rt / folder / name).read_text())['patches']:
            path = (rt / folder / entry['file']).resolve()
            if not path.is_file():
                raise Refused(f'{folder}/{name} names {entry["file"]}, which is not in the tree')
            got = hashlib.sha256(path.read_bytes()).hexdigest()
            if got != entry['sha256']:
                raise Refused(f'{path.relative_to(rt.parent)}: sha256 {got}, {folder}/{name} pins {entry["sha256"]}')
            out.append((entry['repo'], path))
    if len(out) != CHAIN_LENGTH:
        raise Refused(f'the chain has {len(out)} patches; BOOTSTRAP-public.md section 2 names {CHAIN_LENGTH}')
    return out


def env() -> dict:
    # a caller's GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE or config would point git elsewhere or change bytes: none reaches git
    e = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    e.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', LC_ALL='C')
    return e


def git(*args: str, cwd: Path, extra: dict | None = None, data: bytes | None = None) -> bytes:
    r = subprocess.run(('git',) + args, cwd=cwd, env=dict(env(), **(extra or {})), input=data, capture_output=True)
    if r.returncode:
        raise Refused(f'git {" ".join(args)} in {cwd}: {r.stderr.decode(errors="replace").strip()}')
    return r.stdout


def remote(*args: str, cwd: Path) -> bytes:
    """git ARGS against a remote, asked again while it does not answer (NET_WAIT_S in all): its output; Absent when it
    answers that it has no such repository, Unreachable when it never answers"""
    end, pause = time.monotonic() + NET_WAIT_S, NET_PAUSE_S
    while True:
        r = subprocess.run(('git', *STALL) + args, cwd=cwd, env=dict(env(), GIT_TERMINAL_PROMPT='0'), capture_output=True)
        if not r.returncode:
            return r.stdout
        err = r.stderr.decode(errors='replace').strip()
        if any(a in err.lower() for a in ABSENT):
            raise Absent(f'git {" ".join(args)} in {cwd}: {err}')
        if time.monotonic() + pause > end:
            raise Unreachable(f'git {" ".join(args)} in {cwd}: no answer in {NET_WAIT_S:g} s: {err}')
        time.sleep(pause)
        pause = min(pause * 2, 30.0)


def extract(fork: Path, commit: str, path: str, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile() as f:
        f.write(git('archive', '--format=tar', commit, *([path] if path else []), cwd=fork))
        f.seek(0)
        with tarfile.open(fileobj=f) as t:
            t.extractall(dest, filter='tar')


def gitlink(fork: Path, commit: str, path: str) -> str:
    line = git('ls-tree', commit, path, cwd=fork).decode().split()
    if len(line) < 3 or line[1] != 'commit':
        raise Refused(f'{commit} has no submodule at {path}')
    return line[2]


def apply(tree: Path, repo: str, patch: Path) -> None:
    # outside any repository, so git apply takes paths from the patch relative to this directory, not to an enclosing work
    # tree; GIT_CEILING_DIRECTORIES stops the search at the replay folder
    where = tree / repo if repo != '.' else tree
    try:
        git('apply', '--whitespace=nowarn', str(patch), cwd=where, extra={'GIT_CEILING_DIRECTORIES': str(tree.parent)})
    except Refused as e:
        raise Refused(f'{patch.relative_to(REPO)} does not apply in {repo}: {e}') from None


def submodules(fork: Path, commit: str) -> list[tuple[str, str, str]]:
    """(name, path, relative url) of each submodule .gitmodules declares at commit."""
    out: dict[str, dict[str, str]] = {}
    lines = git('config', '--blob', f'{commit}:.gitmodules', '--get-regexp', r'^submodule\..*\.(path|url)$', cwd=fork)
    for line in lines.decode().splitlines():
        key, value = line.split(' ', 1)
        name, field = key[len('submodule.'):].rsplit('.', 1)
        out.setdefault(name, {})[field] = value
    return [(n, d['path'], d['url']) for n, d in out.items()]


def clone(fork: Path, url: str, opts: list[str]) -> None:
    """Clone URL into a folder beside FORK and rename it into place once the clone is whole: a clone killed partway leaves
    no FORK/.git that a later run would take as the fork (it would skip the clone and fail at the checkout, every run). The
    folders such a killed clone left (.NAME.clone-*) are never trusted and are removed first; one fetch runs at a time"""
    fork.parent.mkdir(parents=True, exist_ok=True)
    for stale in fork.parent.glob(f'.{fork.name}.clone-*'):
        if stale.is_dir() and not stale.is_symlink():
            shutil.rmtree(stale)
    tmp = Path(tempfile.mkdtemp(prefix=f'.{fork.name}.clone-', dir=fork.parent))
    try:
        remote(*opts, 'clone', '-q', '--no-checkout', url, str(tmp / 'repo'), cwd=fork.parent)
        try:
            os.rename(tmp / 'repo', fork)   # FORK may be an empty folder; one with anything in it is refused
        except OSError as e:
            raise Refused(f'{fork} holds something that is not a clone of the fork: {e}') from None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def fetch(fork: Path, every: bool = False, upstream: str = UPSTREAM, config: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    """Clone the fork at its pin and check out its submodules at their gitlinks: (path, the base URL it came from)."""
    lock = json.loads(LOCK.read_text())['darling']
    url, commit = lock['url'], lock['commit']
    opts = [x for c in config for x in ('-c', c)]
    if not (fork / '.git').exists():
        clone(fork, url, opts)
    git('-c', 'advice.detachedHead=false', 'checkout', '-q', commit, cwd=fork)
    owner = url.rsplit('/', 1)[0]
    wanted = {f'src/external/{s}' for s in SUBMODULES}
    got = []
    for name, path, rel in submodules(fork, commit):
        if not every and path not in wanted:
            continue
        if not rel.startswith('../'):
            raise Refused(f'submodule {name} has the URL {rel}; fetch expects the fork\'s relative ../<repo> form')
        for base in (owner, upstream):
            try:
                remote(*opts, 'ls-remote', f'{base}/{rel[3:]}', 'HEAD', cwd=fork)
            except Absent:
                continue
            git('config', f'submodule.{name}.url', f'{base}/{rel[3:]}', cwd=fork)
            got.append((path, base))
            break
        else:
            raise Refused(f'submodule {name}: neither {owner} nor {upstream} has {rel[3:]}')
    paths = [p for p, _ in got]
    remote(*opts, 'submodule', 'update', '--init', '--jobs', '8', '--', *paths, cwd=fork)
    for path in paths:
        want, have = gitlink(fork, commit, path), git('rev-parse', 'HEAD', cwd=fork / path).decode().strip()
        if have != want:
            raise Refused(f'{path} is at {have}, the fork pins {want}')
    return got


def replay(fork: Path, out: Path) -> Path:
    lock = json.loads(LOCK.read_text())['darling']
    commit = lock['commit']
    if out.exists():
        raise Refused(f'{out} exists: replay writes a new folder')
    try:
        git('cat-file', '-e', commit + '^{commit}', cwd=fork)
    except Refused:
        raise Refused(f'{fork} is no clone of {lock["url"]} holding {commit} (see --help)') from None
    patches = chain()
    tree = out / 'tree'
    extract(fork, commit, 'src/startup', tree)
    for s in SUBMODULES:
        sub = f'src/external/{s}'
        sha = gitlink(fork, commit, sub)
        try:
            git('cat-file', '-e', sha + '^{commit}', cwd=fork / sub)
        except Refused:
            raise Refused(f'{fork / sub} does not hold {sha}: run git submodule update --init {sub} in the fork') from None
        extract(fork / sub, sha, '', tree / sub)
    for repo, patch in patches:
        apply(tree, repo, patch)
    apply(tree, '.', O2)
    return tree


def gate(out: Path) -> str:
    """The canon base tree id of out/tree's gated subtrees (as canon's tree holds them, with `* -text`)."""
    tree, g = out / 'tree', out / 'gate'
    if g.exists():
        raise Refused(f'{g} exists: gate writes a new folder')
    for sub in GATED:
        if not (tree / sub).is_dir():
            raise Refused(f'{tree / sub} is missing: run replay first')
    # B5's measured method, copied: the gated subtrees beside a root .gitattributes, all added with -f (the subtrees'
    # own .gitignore files would drop tracked canon files otherwise)
    for sub in GATED:
        shutil.copytree(tree / sub, g / sub, symlinks=True)
    (g / '.gitattributes').write_bytes(b'* -text\n')
    git('init', '-q', cwd=g)
    git('config', 'core.autocrlf', 'false', cwd=g)
    git('add', '-A', '-f', cwd=g)
    return git('write-tree', cwd=g).decode().strip()


WORK_ENV = 'ARM_BOOTSTRAP_PRIVATE'   # the core build's work folder (runtime/arm-bootstrap/core_build.py); the fork clone is its fork/


def fork_of(given: Path | None) -> Path:
    """--fork, else the work folder's fork/; there is no default location."""
    if given is not None:
        return given.resolve()
    work = os.environ.get(WORK_ENV)
    if not work:
        raise Refused(f'name the clone of the fork: --fork F, or set {WORK_ENV} to the core build\'s work folder (its fork/)')
    return (Path(work) / 'fork').resolve()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('chain')
    p = sub.add_parser('fetch')
    p.add_argument('--fork', type=Path)
    p.add_argument('--all', action='store_true', help='every submodule (the core build), not only the 5 the base needs')
    for name in ('replay', 'gate'):
        p = sub.add_parser(name)
        p.add_argument('--out', type=Path, required=True)
        if name == 'replay':
            p.add_argument('--fork', type=Path)
    a = ap.parse_args(argv)
    try:
        if a.cmd == 'chain':
            for repo, patch in chain():
                print(repo, patch.relative_to(REPO))
            return 0
        if a.cmd == 'fetch':
            got = fetch(fork_of(a.fork), a.all)
            for path, base in got:
                print(path, base)
            print(f'{len(got)} submodules at their gitlinks: ' + ', '.join(f'{n} from {b}' for b, n in sorted(
                {b: sum(1 for _, x in got if x == b) for _, b in got}.items())))
            return 0
        if a.cmd == 'replay':
            print(replay(fork_of(a.fork), a.out.resolve()))
            return 0
        want = json.loads(BASE.read_text())['canon_darling_base_tree']
        got = gate(a.out.resolve())
        print(f'replayed base tree {got}, canon base tree {want}: {"equal" if got == want else "DIFFERENT"}')
        return 0 if got == want else 1
    except Unreachable as e:
        print(f'base_replay.py: a network failure: {e}', file=sys.stderr)
        return EXIT_UNREACHABLE
    except Refused as e:
        print(f'base_replay.py: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
