#!/usr/bin/env python3
"""Plays a project's flows on the old and on the new app and writes the evidence that say.py reads.

  play.py --before OLD.app --after NEW.app --out EVIDENCE [--project DIR] [--flows PATH]... [--minutes 10] [--at-once N] [--rounds dark,large-text,slow-network]
          [--pull PULL.json] [--patch F] [--new-project DIR] [--from KEY=VALUE]... [--timings FILE] [--recordings DIR] [--memory DIR]

The flows are Maestro files of the project (the base commit's, so that a pull request cannot choose how it is looked at; those that it adds are played too). Without any, the
crawler (review/map/map.py) looks for the pages of the old app first and a flow is made that opens each. `frostline review` plays each flow on
both apps and sorts what differs. The flows that are nearest to the change come first and are looked at with their movement; when the time gets
short the others go without it, and when it is up those that are left are named in the evidence, and so on the page.

EVIDENCE gets from.json, flows/NN-NAME/ (one answer each) and files.json, the list of sums. The last line printed is one JSON object.
Exit 0 when there is at least one answer, 1 when there is none (the reason is in the JSON), 2 on a wrong call. Stdlib only.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import answer  # noqa: E402
import flows as F  # noqa: E402
import frames  # noqa: E402
import memory  # noqa: E402

FACTS = ('base_revision', 'head_revision', 'repository', 'repo_url', 'signer', 'built_before', 'built_after')
ONE_MOST = 900.0      # seconds that one flow may take on both apps
GRACE = 240.0         # and how long it may go on when the time for all is up: an answer that is nearly there is not thrown away


class Stop(Exception):
    pass


def say(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def content(app: Path) -> str:
    """The sum of an app's files, taken before it runs for the first time. Anyone gets it from the folder with answer.SUM_BY_HAND."""
    rows = []
    for p in app.rglob('*'):
        if p.is_file() and not p.is_symlink() and not p.name.startswith('._') and p.name != '.DS_Store':
            name = './' + p.relative_to(app).as_posix()
            odd = '\\' in name or '\n' in name   # as sha256sum writes such a name
            shown = name.replace('\\', '\\\\').replace('\n', '\\n') if odd else name
            rows.append((os.fsencode(name), os.fsencode('%s%s  %s\n' % ('\\' if odd else '', answer.sum_of(p.read_bytes()), shown))))
    return answer.sum_of(b''.join(row for _, row in sorted(rows)))


def unpacked(given: Path, into: Path) -> Path:
    """An app that came as a tar (an artifact keeps no links and no modes) as a folder. The tar may be a stranger's: nothing in it may point or land
    outside, and it must hold one app."""
    if given.suffix != '.tar':
        return given
    into.mkdir(parents=True)
    with tarfile.open(given, mode='r:') as tar:
        tar.extractall(into, filter='data')
    apps = [p for p in into.rglob('*.app') if p.is_dir() and not p.is_symlink() and not any(q.suffix == '.app' for q in p.relative_to(into).parents)]
    if len(apps) != 1:
        raise Stop('%s holds %d apps, not one' % (given.name, len(apps)))
    return apps[0]


class Memory:
    """the most memory in use while this runs, from the machine's own count"""

    def __init__(self) -> None:
        self.least, self.total, self.done = float('inf'), 0, threading.Event()
        self.thread = threading.Thread(target=self._watch, daemon=True)

    def _look(self) -> None:
        with contextlib.suppress(OSError, ValueError, KeyError):
            m = {k: int(v.split()[0]) for k, v in (line.split(':') for line in Path('/proc/meminfo').read_text().splitlines())}
            self.total, self.least = m['MemTotal'], min(self.least, m['MemAvailable'])

    def _watch(self) -> None:
        while not self.done.wait(0.5):
            self._look()

    def __enter__(self) -> Memory:
        self._look()
        self.thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.done.set()
        self.thread.join(2)

    @property
    def most_mb(self) -> int | None:
        return round((self.total - self.least) / 1024) if self.total else None


class Player:
    def __init__(self, a: argparse.Namespace) -> None:
        self.a, self.frostline = a, [a.frostline]
        self.began, self.took = time.monotonic(), {}
        self.not_looked: list[str] = []
        self.children: set[subprocess.Popen] = set()
        self.stopped = False
        self.through = 0      # flows that got to their end in the old app
        self.known = 0        # flows there are to play
        self.came: dict = {}  # which two apps

    def left(self) -> float:
        return self.a.minutes * 60 - (time.monotonic() - self.began)

    @contextlib.contextmanager
    def timed(self, name: str) -> Iterator[None]:
        t = time.monotonic()
        try:
            yield
        finally:
            self.took[name] = round(self.took.get(name, 0) + time.monotonic() - t, 1)

    def run(self, *args: str, timeout: float = 600, env: dict[str, str] | None = None) -> tuple[int, dict, str]:
        """a frostline command: its exit code, the last JSON object it printed, and its own words when it failed"""
        rc, out, err = self.ended([*self.frostline, *args], timeout, env)
        if rc is None:
            return 124, {}, 'it was stopped' if self.stopped else 'it took longer than %d s' % timeout
        said: dict = {}
        for line in reversed((out + '\n' + err).splitlines()):
            if line.startswith('{'):
                with contextlib.suppress(ValueError):
                    said = json.loads(line)
                    break
        return rc, said, answer.text(said.get('message') or err.strip().rpartition('\n')[2] or 'exit %d' % rc, 300)

    def ended(self, argv: list[str], timeout: float, env: dict[str, str] | None = None) -> tuple[int | None, str, str]:
        """A command until it ends, with its two outputs; None for the code when its time was up. It is asked to stop as by Ctrl-C and gets a minute for it:
        a review goes on by itself, with its phones, when the call is only cut off."""
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={**os.environ, **(env or {})}, start_new_session=True) as child:
            self.children.add(child)
            try:
                out, err = child.communicate(timeout=timeout)
                return child.returncode if not self.stopped else None, out, err
            except subprocess.TimeoutExpired:
                child.send_signal(signal.SIGINT)
                try:
                    out, err = child.communicate(timeout=60)
                except subprocess.TimeoutExpired:
                    child.kill()
                    out, err = child.communicate()
                return None, out, err
            finally:
                self.children.discard(child)

    def stop(self, *_: object) -> None:
        """the job was cancelled: what runs is asked to stop, and nothing new begins"""
        self.stopped = True
        for child in list(self.children):
            with contextlib.suppress(OSError):
                child.send_signal(signal.SIGINT)

    # the runner's first launch is slower and takes several times the memory, so iOS's own Settings goes first (as in canon/ci/action/preview.sh)
    def warm(self) -> None:
        rc, said, _ = self.run('status', '--json')
        cache = said.get('shared_cache') if isinstance(said.get('shared_cache'), dict) else {}
        if rc or cache.get('ready') is not False:
            return
        env = {'FROSTLINE_DEVICE': 'review-warm'}
        with self.timed('first_launch_s'):
            rc, _, why = self.run('up', 'settings', env=env)
            if rc:
                say('the first launch (Settings) failed: %s; the app does the one-time work itself' % why)
            self.run('down', '--wait', env=env)
        with self.timed('cache_s'):
            self.run('wait', '--for', 'cache-ready', '--timeout', '900', timeout=960)

    def add(self, side: str, app: Path) -> str:
        name = 'review-%s-%s' % (side, self.came[side]['files'][:8])   # two reviews at once: a name for both would give one the other's app
        with self.timed('add_s'):
            rc, _, why = self.run('app', 'add', str(app), '--name', name, '--no-warm')
        if rc:
            raise Stop('Frostline did not take the %s app: %s' % ('old' if side == 'before' else 'new', why))
        return name

    def crawl(self, app: str, bundle: str, work: Path) -> list[F.Flow]:
        """no flows in the project: the pages that the crawler finds in the old app"""
        budget = max(60, min(300, int(self.left() / 4)))
        out = work / 'map'
        say('no flow files: looking for the pages of the old app, at most %d s' % budget)
        with self.timed('crawl_s'):
            rc, _, err = self.ended([sys.executable, '-I', str(HERE.parent / 'map/map.py'), 'crawl', app, '--out', str(out), '--device', 'review-map', '--up', '--no-pictures',
                                     '--budget', '%ds' % budget, '--depth', '2'], budget + 600, {
                                         'FROSTLINE_DEVICE': 'review-map', 'PATH': os.pathsep.join([str(Path(self.frostline[0]).parent)] * (os.sep in self.frostline[0]) + [os.environ.get('PATH', '')])})
            self.run('down', '--wait', env={'FROSTLINE_DEVICE': 'review-map'})
        if rc or not (out / 'map.json').is_file():
            say('the crawler stopped: %s' % err.strip()[-400:])
            return []
        found = json.loads((out / 'map.json').read_text())
        if any(m.get('what') == 'free-text' for m in found.get('missing') or [] if isinstance(m, dict)):
            self.not_looked.append('what lies behind a field that somebody has to fill in: the crawler types nothing')
        made = []
        for i, (name, text) in enumerate(F.from_map(found, bundle)):
            path = work / ('pages-%d.yaml' % (i + 1))
            path.write_text(text)
            made.append(F.Flow(path, name, path.name))
        return made

    def play(self, names: list[str], flow: F.Flow, out: Path, motion: bool, rounds: list[str]) -> str | None:
        """one flow on both apps: None when there is an answer, or why there is none. MOTION looks at how the screens move too, which takes most of the time"""
        words = ['review', *names, '--flow', str(flow.path), '--json', '--out', str(out)]
        for given in self.a.env:
            words += ['--env', given]
        for r in rounds:
            words.append({'dark': '--dark', 'large-text': '--large-text', 'slow-network': '--slow-network'}[r])
        if not motion:
            words.append('--no-motion')
        why = ''
        for _ in range(2):
            shutil.rmtree(out, ignore_errors=True)
            limit = min(ONE_MOST, max(0.0, self.left()) + GRACE)
            rc, _, why = self.run(*words, timeout=limit)
            if rc == 0:
                try:
                    with self.timed('pictures_s'):
                        frames.add(out)
                    self.named(out, flow)
                    said = answer.load(out)
                    if self.a.memory:
                        memory.add(self.a.memory, said)
                    self.aside(out)
                    return None
                except (answer.Wrong, OSError, subprocess.SubprocessError) as err:
                    why = 'its answer cannot be read: %s' % err
            if rc == 2 or self.stopped or self.left() < 120:
                break
            say('%s: %s; once more' % (flow.name, why))
        shutil.rmtree(out, ignore_errors=True)
        return re.split(r'\.\s', why)[0].rstrip('.')   # the first sentence says it

    def aside(self, out: Path) -> None:
        """The recordings go to a folder of their own: they are large, and a reader needs only the pictures out of them. The answer keeps the sum of each."""
        there = out / 'takes'
        if not there.is_dir():
            return
        if self.a.recordings:
            (self.a.recordings / out.name).mkdir(parents=True, exist_ok=True)
            shutil.move(there, self.a.recordings / out.name / 'takes')
        else:
            shutil.rmtree(there)

    def named(self, out: Path, flow: F.Flow) -> None:
        """the flow's own name and its place in the project, not the one this machine has"""
        said = answer.read_json(out / 'review.json')
        said['name'] = flow.name
        said['steps'] = {**(said.get('steps') if isinstance(said.get('steps'), dict) else {}), 'file': flow.shown, 'sha256': 'sha256:' + answer.sum_of(flow.path.read_bytes())}
        proof = said.get('proof') if isinstance(said.get('proof'), dict) else {}
        kept = 'The recordings are kept beside the evidence, and their sums are in it.' if self.a.recordings else 'The recordings were not kept. Their sums are in the evidence.'
        said['proof'] = {**proof, 'says': kept if proof.get('level') != 'sealed' else '%s %s' % (proof.get('says') or '', kept)}
        (out / 'review.json').write_text(json.dumps(said, indent=1, ensure_ascii=False) + '\n')


def bundle_id(app: Path) -> str:
    import plistlib
    with open(app / 'Info.plist', 'rb') as f:
        found = plistlib.load(f).get('CFBundleIdentifier')
    if not isinstance(found, str) or not re.fullmatch(r'[A-Za-z0-9.-]+', found):
        raise Stop('the app has no plain CFBundleIdentifier')
    return found


def play_flows(p: Player, names: list[str], found: list[F.Flow], further: list[str], first: int) -> list[str]:
    """Plays these flows as long as there is time, numbered from FIRST, and gives the reasons of those without an answer."""
    a = p.a
    p.known += len(found)
    lock, waiting, taken = threading.Lock(), list(enumerate(found)), {}   # taken: a flow's number to (seconds, why there is no answer)
    lasted: dict[bool, list[float]] = {True: [], False: []}               # seconds of the flows that gave an answer, with and without movement
    n = min(a.at_once or at_once(), len(found))

    def usual(motion: bool) -> float:
        """how long the next flow will take, from those before it"""
        known, other = lasted[motion], lasted[not motion]
        return sum(known) / len(known) if known else sum(other) / len(other) * (3 if motion else 0.4) if other else 0.0

    def one_after_the_other() -> None:
        while True:
            with lock:
                # A flow that would not end in time is not begun: half a flow says nothing. The first ones, which are nearest to the change, are looked at
                # with their movement; the others too as long as there is time for all of them.
                if not waiting or p.stopped or (taken and p.left() <= usual(False)):
                    return
                motion = p.left() * n >= usual(True) + (len(waiting) - 1) * usual(False)
                i, flow = waiting.pop(0)
            t = time.monotonic()
            slug = re.sub(r'[^a-z0-9]+', '-', flow.name.lower()).strip('-')[:40] or 'flow'
            looks = further if a.rounds != 'auto' or i == 0 else []
            out = a.out / 'flows' / ('%02d-%s' % (first + i, slug))
            why = p.play(names, flow, out, motion, looks)
            stopped = None if why else answer.read_json(out / 'review.json').get('stopped')
            took = time.monotonic() - t
            with lock:
                taken[i] = (took, why)
                if not why:
                    lasted[motion].append(took)
                    p.through += not (isinstance(stopped, dict) and stopped.get('side') == 'before')
            say('%s: %s in %.0f s' % (flow.name, why or ('played' if motion else 'played, without its movement'), took))

    lanes = [threading.Thread(target=one_after_the_other) for _ in range(n)]
    for lane in lanes:
        lane.start()
    for lane in lanes:
        lane.join()
    if p.stopped:
        raise Stop('the job was stopped')
    for i, (took, why) in sorted(taken.items()):
        p.took['flow_%02d_s' % (first + i)] = round(took, 1)
        if why:
            p.not_looked.append('the flow “%s”: %s' % (found[i].name, why))
    if waiting:
        rest = [f.name for _, f in waiting]
        p.not_looked.append('%s, for want of time: %s' % (how_many(len(rest)), ', '.join(rest[:5]) + (' and %d more' % (len(rest) - 5) if len(rest) > 5 else '')))
    return [why for _, why in taken.values() if why]


def play_all(a: argparse.Namespace, work: Path) -> tuple[dict, dict]:
    p = Player(a)
    if threading.current_thread() is threading.main_thread():
        for sign in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sign, p.stop)
    facts = dict(x.split('=', 1) for x in a.fact)
    for side in ('before', 'after'):
        app = unpacked(getattr(a, side), work / side)
        if app.suffix != '.app' or not (app / 'Info.plist').is_file():
            raise Stop('the %s app is no simulator .app folder' % ('old' if side == 'before' else 'new'))
        setattr(a, side, app.resolve())
    came = {k: facts[k] for k in ('base_revision', 'head_revision', 'repository', 'repo_url', 'signer') if facts.get(k)}
    for side in ('before', 'after'):
        came[side] = {'files': content(getattr(a, side)), 'built': facts.get('built_' + side, '')}
    p.came = came
    p.warm()
    names = [p.add('before', a.before), p.add('after', a.after)]
    if p.stopped:
        raise Stop('the job was stopped')
    found, patch = F.find(a.project, a.flows) if a.project else [], a.patch.read_text(errors='replace') if a.patch else ''
    came['flows_from'] = 'They are the project’s own flow files, as they are in the old commit.'
    if own := bool(found):
        pull = answer.read_json(a.pull) if a.pull else {}
        if a.new_project and not patch:
            patch = F.patch(a.project.resolve(), a.new_project.resolve())
        found = F.first(found, F.words_of(str(pull.get('title') or ''), str(pull.get('body') or ''), patch, a.project.resolve()), patch)
        if own_new := F.added(a.new_project, found, patch) if a.new_project else []:   # what the pull request brings to be looked at, beside the old flows and never for them
            found = own_new + found
            came['flows_from'] += ' Of these the pull request itself brings: %s.' % ', '.join(f.name for f in own_new)
        if new := F.changed(patch, [f for f in found if f not in own_new]):
            p.not_looked.append('the pull request’s own changes to %s: the old steps were played' % ', '.join(new[:3]) + (' and %d more' % (len(new) - 3) if len(new) > 3 else ''))
    else:
        found = p.crawl(names[0], bundle_id(a.before), work)
        came['flows_from'] = 'This project has no flow files, so these are the pages that a crawler found in the old app.'
    if not found:
        raise Stop('there is no flow to play, and the crawler found no page')
    (a.out / 'flows').mkdir(parents=True)
    further = F.rounds(patch) if a.rounds == 'auto' else [x for x in a.rounds.split(',') if x]
    whys = play_flows(p, names, found, further, 1)
    if own and not p.through and p.left() > 120:
        say('none of the project’s flows got to its end in the old app')
        if pages := p.crawl(names[0], bundle_id(a.before), work):
            came['flows_from'] = 'The project’s own flows did not get to their end in the old app, so a crawler looked for its pages too.'
            whys += play_flows(p, names, pages, further, len(found) + 1)
    if not any((a.out / 'flows').iterdir()):
        whys = list(dict.fromkeys(whys))
        raise Stop('none of the %s gave an answer: %s' % (how_many(len(found)) if len(found) > 1 else 'flows', '; '.join(whys[:3])[:600]))
    came['not_looked'], came['flows'] = p.not_looked, p.known
    return came, p.took


def at_once() -> int:
    """How many flows are played beside each other: each has the old and the new app up at the same time, which take 4 CPUs between them and up to 4 GB."""
    try:
        gb = os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 1e9
    except (OSError, ValueError):
        gb = 0.0
    return max(1, min(len(os.sched_getaffinity(0)) // 4, int(gb // 6), 4))


def how_many(n: int) -> str:
    return '1 flow' if n == 1 else '%d flows' % n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--before', type=Path, required=True)
    ap.add_argument('--after', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--project', type=Path, help='the old checkout, where the flow files are')
    ap.add_argument('--new-project', type=Path, help='the new checkout: to see what the change touches when there is no --patch, and for the flows it brings, which are played beside the old ones')
    ap.add_argument('--flows', action='append', default=[], help='a flow file or a folder of them, inside --project')
    ap.add_argument('--env', action='append', default=[], metavar='NAME=VALUE', help='a ${NAME} of the flows; not for a secret, the evidence keeps the steps')
    ap.add_argument('--minutes', type=float, default=10, help='for all flows together')
    ap.add_argument('--at-once', type=int, default=0, help='flows beside each other; 0 takes what fits this machine')
    ap.add_argument('--rounds', default='auto', help='further looks at every flow: dark,large-text,slow-network. auto: at the nearest flow, when the change touches colours or sizes')
    ap.add_argument('--pull', type=Path, help='{"title", "body"} as GitHub gives them: flows that share words with the change come first')
    ap.add_argument('--patch', type=Path, help='the change as a patch')
    ap.add_argument('--from', dest='fact', action='append', default=[], metavar='KEY=VALUE', help='what the page says of the two apps: %s' % ', '.join(FACTS))
    ap.add_argument('--recordings', type=Path, help='a folder for the recordings themselves, whose sums the answers hold; without it they are not kept')
    ap.add_argument('--memory', type=Path, help='a folder that keeps, for each flow, what came and went by itself on the old app: moment.py reads it')
    ap.add_argument('--timings', type=Path)
    ap.add_argument('--work', type=Path, help='a folder for the unpacked apps while it runs; a cut-off job leaves them there (default: the system\'s own)')
    ap.add_argument('--frostline', default='frostline')
    a = ap.parse_args(argv)
    for side in ('before', 'after'):
        app = getattr(a, side)
        if not (app.suffix == '.app' and app.is_dir() or app.suffix == '.tar' and app.is_file()):
            ap.error('--%s must be a simulator .app folder, or a .tar of one: %s' % (side, app))
    if a.rounds != 'auto' and not set(filter(None, a.rounds.split(','))) <= {'dark', 'large-text', 'slow-network'}:
        ap.error('--rounds takes auto, or dark, large-text and slow-network')
    if bad := [x for x in a.fact if '=' not in x or x.split('=', 1)[0] not in FACTS]:
        ap.error('--from %s: the names are %s' % (bad[0], ', '.join(FACTS)))
    if a.out.exists() and any(a.out.iterdir()):
        ap.error('%s is not empty' % a.out)
    a.out.mkdir(parents=True, exist_ok=True)
    said: dict = {'ok': False}
    began = time.monotonic()
    took: dict = {}
    with Memory() as memory, tempfile.TemporaryDirectory(prefix='review-pr-', dir=a.work) as work:
        try:
            came, took = play_all(a, Path(work))
            (a.out / answer.FROM).write_text(json.dumps(came, indent=1, ensure_ascii=False) + '\n')
            number = answer.seal(a.out)
            answer.evidence(a.out, number)
            said = {'ok': True, 'evidence': number, 'flows': len(list((a.out / 'flows').iterdir())), 'not_looked': came['not_looked']}
        except (Stop, ValueError, OSError, tarfile.TarError, subprocess.SubprocessError) as err:
            said['message'] = answer.text(str(err), 800)
    said['timings'] = {'all_s': round(time.monotonic() - began, 1), 'memory_most_mb': memory.most_mb, **took}
    if a.timings:
        a.timings.write_text(json.dumps(said['timings']) + '\n')
    print(json.dumps(said, ensure_ascii=False))
    return 0 if said['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
