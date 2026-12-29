#!/usr/bin/env python3
"""The preview's kept base (preview/action.yml, `keep-base`): the base's review bundle of an earlier run of the same pull request, taken
instead of recording it again.

  kept_base.py where                         the folder and the cache key's start for this job, as step outputs (from the FL_ variables)
  kept_base.py name --revision SHA --app APP --flow FLOW [--forward PORT]... [--data NAME] -- UP-WORD...
                                             the name of the base these inputs record
  kept_base.py take DIR NAME --revision SHA --into BUNDLE
                                             copy the kept bundle, when there is one and all of it is right; prints when it was
                                             recorded and the number of the run that did
  kept_base.py keep DIR NAME BUNDLE          keep a bundle, when its flow passed and nothing is missing in it
  kept_base.py seal DIR NAME...              drop every other bundle; prints the cache key's end

A name is one SHA-256 over everything that decides what the recording shows: the base's commit, the app's files, the flow's files, the
device and the other words `frostline up` gets (the status bar, a text size), the kit with the iOS it is made for, the ports and the
command before the flow, the time zone, and the preview's own scripts. One of them different is another name, and so another bundle.

A name is refused, and nothing is kept, when
- the flow reads a variable of the runner: its value may be a secret, and what the app shows then may be private;
- the app talks to a server of this job (--forward, or a command before the flow) and the job gave its data no name (--data): that
  server is often the pull request's own, and nothing here can see what it answers;
- the device needs another iOS than the kit's own: which build that is, is up to the runner.

What this cannot promise: that a kept base shows what the base shows. The code of every earlier push of the pull request ran in the job that
kept it, and could have changed it. So nothing is kept for a pull request from a fork, and the page names the run that recorded the base.
Exit codes: 0 done, 1 there is none, 3 refused, with the reason as the last line of stderr. Stdlib only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ACTION = Path(__file__).resolve().parent
ROOT = ACTION.parents[2]
sys.path.insert(0, str(ROOT / 'review'))
import bundle_store as BS   # noqa: E402

FORMAT = 1             # of a name and of the folder: another number finds nothing older
SCRIPTS = ('canon/ci/action', 'review', 'preview')
COMMIT = re.compile(r'[0-9a-f]{40}([0-9a-f]{24})?')
NAME = re.compile(r'[0-9a-f]{64}')
CREATED = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z')
PULL = re.compile(r'refs/pull/[1-9][0-9]*/merge')
RUN = re.compile(r'[1-9][0-9]{0,19}')
ON, OFF = ('true', 'yes', 'y', 'on', '1'), ('', 'false', 'no', 'n', 'off', '0')   # of keep-base; any other text names the data
IDENTIFIER = re.compile(r'[A-Za-z_$][A-Za-z0-9_$]*')
MOST_FILES = 200_000


class Refused(Exception):
    pass


def words(e: Exception) -> str:
    """an error's own words, without the runner's path that an OSError adds"""
    return (e.strerror or type(e).__name__) if isinstance(e, OSError) else str(e)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def files_of(root: Path, skip=lambda rel, mode: False) -> list[list]:
    """every file and link under ROOT with what makes it up: [path, runnable, digest or the link's target], sorted"""
    rows: list[list] = []
    for folder, folders, names in os.walk(root):
        links = [d for d in folders if (Path(folder) / d).is_symlink()]
        folders[:] = sorted(d for d in folders if d not in links and not skip(d, None))
        for name in [*names, *links]:
            path = Path(folder) / name
            info = path.lstat()
            if skip(name, info.st_mode):
                continue
            rel = path.relative_to(root).as_posix()
            if stat.S_ISLNK(info.st_mode):
                rows.append([rel, 'link', os.readlink(path)])
            elif stat.S_ISREG(info.st_mode):
                rows.append([rel, bool(info.st_mode & 0o111), BS.sha256_file(path)])
            else:
                raise Refused('%s is neither a file nor a link' % rel)
            if len(rows) > MOST_FILES:
                raise Refused('%s holds more than %d files' % (root.name, MOST_FILES))
    return sorted(rows, key=lambda r: r[0])


def flow_files(flow: Path) -> tuple[list[list], dict[str, str]]:
    """what a run of FLOW can read, and the text of each flow in it. `frostline test flow` brings the enclosing .maestro folder, or the flow's own
    folder when it runs other flows, without links, .git, .app and files only their owner can read (canon/go/cli/callerio/flow_tree.go)"""
    flow = flow.absolute()
    text = flow.read_bytes().decode('utf-8', 'replace')
    tree = next((d for d in flow.parents if d.name == '.maestro'), flow.parent if 'runFlow' in text else None)
    if tree is None:
        return [[flow.name, False, sha(flow.read_bytes())]], {flow.name: text}

    def skip(name: str, mode: int | None) -> bool:
        return name == '.git' or name.endswith('.app') or (mode is not None and (not stat.S_ISREG(mode) or not mode & 0o044))
    rows = [['flow', False, flow.relative_to(tree).as_posix()], *files_of(tree, skip)]
    texts = {rel: (tree / rel).read_bytes().decode('utf-8', 'replace') for rel, _, _ in rows[1:] if rel.endswith(('.yaml', '.yml'))}
    return rows, {**texts, flow.relative_to(tree).as_posix(): text}


def expressions(text: str) -> list[str]:
    """the inside of every ${...}, to its own closing brace: braces and quotes inside are passed over, and one never closed goes to the end"""
    found, at = [], text.find('${')
    while at >= 0:
        depth, i, quote = 1, at + 2, ''
        while i < len(text) and depth:
            c = text[i]
            if quote:
                i += c == '\\'
                quote = '' if c == quote else quote
            elif c in '\'"`':
                quote = c
            else:
                depth += (c == '{') - (c == '}')
            i += 1
        found.append(text[at + 2:i])
        at = text.find('${', at + 2)
    return found


def reads_runner(text: str, environ) -> list[str]:
    """the variables of the runner that a flow's ${...} can name. Frostline looks there last, but a name both have is refused too"""
    return sorted({n for e in expressions(text) for n in IDENTIFIER.findall(e) if n in environ})


def answer(*args: str) -> dict:
    try:
        said = subprocess.run(['frostline', *args], capture_output=True, text=True, timeout=120, check=False).stdout
        d = json.loads(said)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        d = None
    return d if isinstance(d, dict) else {}


def kit(up: list[str]) -> list[str]:
    """the kit by its content: two of one version may differ. The iOS it runs is in there (stack/core.json), but for a device that needs
    another one: which build that is, is up to the runner"""
    version = answer('version', '--json')
    found = [version.get('version'), version.get('kit_content')]
    for what, v in zip(('version', 'content'), found, strict=True):
        if not isinstance(v, str) or not v:
            raise Refused('this Frostline does not say its %s' % what)
    plain = lambda t: re.sub('[^a-z0-9]+', '', str(t).lower())   # noqa: E731 (as preview.sh reads the names)
    types = answer('device', 'types', '--json').get('types')
    for t in types if isinstance(types, list) else []:
        if t.get('requires_runtime') and plain(up[-1] if up else '') in {plain(n) for n in (t.get('id'), t.get('name'), *(t.get('covers') or []))}:
            raise Refused('%s runs an iOS that is not the kit\'s own' % t.get('id'))
    return found


def time_zone() -> list[str]:
    return [os.environ.get('TZ', ''), os.path.realpath('/etc/localtime'), time.strftime('%Z %z')]


def scripts() -> list[list]:
    """the preview itself: its scripts and the review tools, without their tests"""
    rows = []
    for part in SCRIPTS:
        rows += [[part, *r] for r in files_of(ROOT / part, lambda name, mode: name in ('tests', '__pycache__'))]
    return rows


def inputs(revision: str, app: Path, flow: Path, forward: list[str], up: list[str], before_flow: str, data: str) -> dict:
    if not COMMIT.fullmatch(revision):
        raise Refused('the base has no commit (base-revision)')
    data = '' if data.strip().lower() in (*ON, *OFF) else data
    if (forward or before_flow.strip()) and not data:
        raise Refused('the app talks to a server of this job (%s), and keep-base does not name its data' % ('forward' if forward else 'before-flow'))
    rows, texts = flow_files(flow)
    for file, text in texts.items():
        named = reads_runner(text, os.environ)
        if named:
            raise Refused("%s reads the runner's own %s" % (file, ', '.join(named[:5])))
    # Frostline's own switches, and those of its core that `up` takes too (DARLING_NETPATH: verbs.json env_keep); the device's name is the
    # runner's and says nothing of what it shows
    switches = sorted([k, v] for k, v in os.environ.items() if k.startswith(('FROSTLINE_', 'DARLING')) and k != 'FROSTLINE_DEVICE')
    return {'format': FORMAT, 'revision': revision, 'app': [app.name, files_of(app)], 'flow': rows, 'up': up, 'forward': forward,
            'before_flow': before_flow, 'data': data, 'kit': kit(up), 'switches': switches, 'time_zone': time_zone(), 'scripts': scripts()}


def name_of(given: dict) -> str:
    return sha(json.dumps(given, sort_keys=True).encode())


def checked(folder: Path) -> dict:
    """the bundle.json of a whole bundle: every file as its SHA256SUMS says, its flow passed, and nothing but clips missing"""
    try:
        run = BS.verify(folder)
        if run['flow']['result'] != 'passed':
            raise Refused('its flow broke')
        lacks = sorted({str(m.get('what')) for m in run.get('missing') or [] if m.get('what') != 'clip'})
        if lacks:
            raise Refused('it has no %s' % ', '.join(lacks))
        if not CREATED.fullmatch(run['created']):
            raise Refused('it does not say when it was recorded')
        dt.datetime.strptime(run['created'], '%Y-%m-%dT%H:%M:%SZ')
        if not RUN.fullmatch(run['source'].get('run') or ''):
            raise Refused('it does not say which run recorded it')
    except (BS.BundleError, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        raise Refused(' '.join(words(e).split())[:160] or type(e).__name__) from e
    return run


def drop(path: Path) -> None:
    """whatever lies there, a folder, a file or a link, is gone"""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def copy(src: Path, dest: Path) -> None:
    """a checked bundle's files, whole or not at all"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix='.new-') as tmp:
        new = Path(tmp) / 'b'
        for rel in [*BS.read_sums(src), BS.SUMS]:
            (new / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / rel, new / rel)
        drop(dest)
        new.rename(dest)


def only_here(environ) -> None:
    """GitHub keeps what a job saves to the ref it ran on. Only `refs/pull/N/merge` is one pull request's own: a run of type `closed` after the
    merge is a pull_request event too, but its ref is the branch it was merged into, and what is saved there every pull request reads.
    And only a pull request of the repository itself: who can push to it is trusted with what its pages say, a stranger's fork is not"""
    if environ.get('GITHUB_EVENT_NAME') != 'pull_request' or not PULL.fullmatch(environ.get('GITHUB_REF', '')):
        raise Refused('this job is not the run of an open pull request (pull_request on refs/pull/N/merge)')
    try:
        pull = json.loads(Path(environ.get('GITHUB_EVENT_PATH', '')).read_text())['pull_request']
        head, base = (pull[side]['repo']['full_name'] for side in ('head', 'base'))
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Refused('the event does not say which repository the pull request comes from') from e
    if not head or head != base:
        raise Refused('the pull request comes from a fork')


def where(environ) -> tuple[str, str]:
    """the folder and the start of the cache's key for this job. The start holds the inputs as the job wrote them, so that two previews
    of one job, or two legs of a matrix, do not take turns in one place; what was recorded is decided by the names inside"""
    only_here(environ)
    revision = environ.get('FL_BASE_REV', '')
    if not COMMIT.fullmatch(revision):
        raise Refused('the base has no commit (base-revision)')
    job = re.sub(r'[^A-Za-z0-9_-]', '-', environ.get('GITHUB_JOB', ''))[:100]
    typed = sha(json.dumps([environ.get(k, '') for k in ('FL_ARTIFACT', 'FL_DEVICE_TYPES', 'FL_BASE_APP', 'FL_BASE_PROJECT', 'FL_BASE_FLOW')]).encode())[:12]
    start = 'frostline-preview-base-%d-%s-%s-%s-' % (FORMAT, job, typed, revision)
    return str(Path(environ['RUNNER_TEMP']) / 'frostline-preview-kept' / typed), start


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('where')
    p = sub.add_parser('name')
    p.add_argument('--revision', required=True)
    p.add_argument('--app', type=Path, required=True)
    p.add_argument('--flow', type=Path, required=True)
    p.add_argument('--forward', action='append', default=[])
    p.add_argument('--data', default='')
    p.add_argument('up', nargs='*')
    p = sub.add_parser('take')
    p.add_argument('dir', type=Path)
    p.add_argument('name')
    p.add_argument('--revision', required=True)
    p.add_argument('--into', type=Path, required=True)
    p = sub.add_parser('keep')
    p.add_argument('dir', type=Path)
    p.add_argument('name')
    p.add_argument('bundle', type=Path)
    p = sub.add_parser('seal')
    p.add_argument('dir', type=Path)
    p.add_argument('names', nargs='+')
    a = ap.parse_args(argv)
    for n in [a.name] if a.cmd in ('take', 'keep') else a.names if a.cmd == 'seal' else []:
        if not NAME.fullmatch(n):
            raise Refused('not a name: %r' % n)
    if a.cmd == 'where':
        if os.environ.get('FL_KEPT_DATA', 'true').strip().lower() in OFF:
            return 0
        folder, start = where(os.environ)
        print('dir=%s\nkey=%s' % (folder, start))
    elif a.cmd == 'name':
        print(name_of(inputs(a.revision, a.app, a.flow, a.forward, a.up, os.environ.get('FL_BEFORE_FLOW', ''), a.data)))
    elif a.cmd == 'take':
        if not os.path.lexists(a.dir / a.name):
            return 1
        run = checked(a.dir / a.name)
        if (run.get('source') or {}).get('revision') != a.revision:
            raise Refused('it is of another commit')
        copy(a.dir / a.name, a.into)
        print(run['created'], run['source']['run'])
    elif a.cmd == 'keep':
        checked(a.bundle)
        copy(a.bundle, a.dir / a.name)
    else:
        for p in a.dir.iterdir():
            if p.name not in a.names:
                drop(p)
        print(sha('\n'.join(sorted(a.names)).encode())[:32])
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (Refused, BS.BundleError, OSError) as e:
        print(' '.join(words(e).split())[:200], file=sys.stderr)
        sys.exit(3)
