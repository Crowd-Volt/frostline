"""Reads answers (`frostline review … --out DIR`, README.md) and the folder of evidence that holds them, and refuses what is not right.

An answer is one flow played on the old and on the new app: `review.json` and the pictures it names. Its words come from an app, a
flow and a pull request: they are only ever text here. Whatever cannot be read stops the whole thing. Nothing is dropped without a
word, since a difference that went missing would read as "nothing else changed". Stdlib only.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from pathlib import Path

import png

FORMAT = 'frostline.review-answer/1'
EVIDENCE = 'frostline.review-evidence/1'
LIST = 'files.json'     # the sums of every other file of the evidence; its own sum is the evidence's number
FROM = 'from.json'      # which commits, which apps, who built them, which flows were left out
# what an app is by its files alone, the same under any name (Frostline's own `content_signature` is made with the same words)
SUM_BY_HAND = "cd MyApp.app && find . -type f ! -name '._*' ! -name .DS_Store -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum"
JSON_MAX, PICTURE_MAX, FILES_MAX = 16 << 20, 24 << 20, 20_000
GROUPS = ('surprise', 'asked', 'moved', 'restless')
KINDS = ('text', 'look', 'size', 'new', 'gone', 'moved', 'timing', 'area', 'stopped', 'crash', 'error', 'noeffect', 'slower', 'flash', 'spacing')
FAULTS = ('crash', 'error', 'noeffect', 'slower', 'stopped', 'flash')   # nobody asks for these
UNREAD = re.compile(r'can hardly be seen')   # nor for this: canon/go/review says it of text that has nearly the colour of its ground
RECORDING = re.compile(r'takes/[\w-][\w.-]*\.tar', re.A)   # Frostline's own recordings, beside an answer until play.py puts them aside
RECORDING_MAX = 1 << 30
STATUS = 59   # points of the status bar, which says nothing of the app
SUM = re.compile(r'(?:sha256:)?([0-9a-f]{64})')


class Wrong(ValueError):
    """an answer or a folder that is not what it has to be"""


def sum_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read(path: Path, most: int) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise Wrong('%s is not there, or no plain file' % path.name)
    if path.stat().st_size > most:
        raise Wrong('%s is too large' % path.name)
    return path.read_bytes()


def read_json(path: Path) -> dict:
    try:
        said = json.loads(_read(path, JSON_MAX))
    except (ValueError, RecursionError) as err:
        raise err if isinstance(err, Wrong) else Wrong('%s is not JSON' % path.name) from err
    if not isinstance(said, dict):
        raise Wrong('%s holds no object' % path.name)
    return said


def text(v: object, most: int = 400) -> str:
    """what somebody else wrote, as one line without control characters; nothing for what is no text"""
    if not isinstance(v, str):
        return ''
    s = ' '.join(''.join(c if c.isprintable() or c.isspace() else ' ' for c in v).split())
    return s if len(s) <= most else s[:most - 1] + '…'


def _number(v: object, least: float = 0, most: float = 1e7) -> float | None:
    return round(float(v), 1) if isinstance(v, (int, float)) and not isinstance(v, bool) and least <= v <= most else None


def _box(v: object, what: str) -> list[float] | None:
    if v is None:
        return None
    if not isinstance(v, list) or len(v) != 4 or any(_number(n, -5000, 5000) is None for n in v):
        raise Wrong('%s has a place that is no box' % what)
    return [float(n) for n in v]


def _list(v: object, what: str) -> list:
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > 5000:
        raise Wrong('%s is no list' % what)
    return v


def _names(v: object) -> list[str]:
    return [t for t in (text(n, 200) for n in _list(v, 'names')) if t]


class Pictures:
    """the pictures of one answer: a name in review.json becomes a file, once it is a PNG inside the folder"""

    def __init__(self, folder: Path) -> None:
        self.folder, self.known = folder, {}

    def file(self, name: object) -> Path | None:
        if name is None:
            return None
        if not isinstance(name, str) or not re.fullmatch(r'(?:[\w-][\w.-]*/)*[\w-][\w.-]*\.png', name, re.A) or '..' in name:
            raise Wrong('a picture has the name %s' % text(str(name), 60))
        if name not in self.known:
            path = self.folder / name
            if not path.resolve().is_relative_to(self.folder.resolve()):
                raise Wrong('the picture %s lies outside' % name)
            try:
                png.size(_read(path, PICTURE_MAX))
            except png.Unreadable as err:
                raise Wrong('%s: %s' % (name, err)) from err
            self.known[name] = path
        return self.known[name]


def _look(d: dict, screens: list[dict], points: list[float]) -> dict:
    """Where a person sees a difference: its own screen and boxes. A button without effect looks the same on both sides, so there it is the screen
    after the tap, and what the old app changed on it."""
    after = d['screen'] + 1
    if d['kind'] == 'noeffect' and after < len(screens) and screens[after]['before'] and screens[after]['after']:
        try:
            a, b = (png.read(screens[after][k].read_bytes()) for k in ('before', 'after'))
        except png.Unreadable as err:
            raise Wrong('a picture cannot be read: %s' % err) from err
        if box := png.apart(a, b, round(STATUS * a.w / points[0])):
            box = [v * points[0] / a.w for v in box]
            return {'screen': after, 'before': box, 'after': box}
    return {'screen': d['screen'], 'before': d['before'], 'after': d['after']}


def _side(v: object, what: str) -> dict:
    v = v if isinstance(v, dict) else {}
    app = SUM.fullmatch(v['app']) if isinstance(v.get('app'), str) else None
    if not app:
        raise Wrong('%s does not say which app it is' % what)
    kept = [{'id': text(k.get('id'), 80), 'sha256': text(k.get('sha256'), 80), 'file': text(k.get('file'), 120)} for k in _list(v.get('kept'), 'kept') if isinstance(k, dict)]
    files = SUM.fullmatch(v['files']) if isinstance(v.get('files'), str) else None
    return {'app': app[1], 'files': files[1] if files else '', 'bundle_id': text(v.get('bundle_id'), 200), 'plays': int(_number(v.get('plays')) or 0), 'kept': kept}


def _touch(v: object) -> dict | None:
    """what a tap landed on"""
    if not isinstance(v, dict):
        return None
    point = v.get('point')
    if not isinstance(point, list) or len(point) != 2 or any(_number(n, -5000, 5000) is None for n in point):
        raise Wrong('a tap has a place that is none')
    return {'label': text(v.get('label'), 160), 'frame': _box(v.get('frame'), 'a tap'), 'point': [float(n) for n in point]}


def _motion(v: object, pictures: Pictures) -> dict | None:
    if not isinstance(v, dict):
        return None
    frames = []
    for f in _list(v.get('frames'), 'frames'):
        if not isinstance(f, list) or len(f) != 2 or (ms := _number(f[0])) is None:
            raise Wrong('a frame of a movement has no time')
        frames.append((ms, pictures.file(f[1])))
    return {'glide': _number(v.get('glide_ms')), 'settles': _number(v.get('settles_ms')), 'frames': frames}


def _spread(v: object) -> dict | None:
    if not isinstance(v, dict) or (middle := _number(v.get('middle_ms'))) is None:
        return None
    return {'middle': middle, 'low': _number(v.get('low_ms')), 'high': _number(v.get('high_ms')), 'plays': int(_number(v.get('plays')) or 0)}


def load(folder: Path) -> dict:
    """one answer, every field there and of its kind"""
    a = read_json(folder / 'review.json')
    if a.get('format') != FORMAT:
        raise Wrong('the answer has the format %s, not %s' % (text(str(a.get('format')), 60), FORMAT))
    pictures = Pictures(folder)
    points = a.get('points')
    if not isinstance(points, list) or len(points) != 2 or any(not _number(n, 100, 5000) for n in points):
        raise Wrong('the answer does not say how large the screen is')
    screens = []
    for s in _list(a.get('screens'), 'screens'):
        if not isinstance(s, dict):
            raise Wrong('a screen is no object')
        words = _list(s.get('words'), 'words')
        screens.append({'by': _touch(s.get('by')), 'words': [_names(w) for w in words] if len(words) == 2 else [[], []],
                        'title': text(s.get('title'), 120) or 'Screen %d' % (len(screens) + 1), 'into': re.sub(r'(, )?\.\*$', '', text(s.get('into'), 160)),   # a flow's pattern: what is before it was there
                        'before': pictures.file(s.get('before')), 'after': pictures.file(s.get('after'))})

    def screen(v: object, what: str) -> int:
        if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v < max(1, len(screens)):
            raise Wrong('%s is on a screen that is not there' % what)
        return v
    rounds = [text(x, 60) for x in _list(a.get('rounds'), 'rounds')]   # '' is the app as it is, 'dark' and 'large text' are further looks
    found, ids = [], set()
    for i, d in enumerate(_list(a.get('differences'), 'differences')):
        if not isinstance(d, dict):
            raise Wrong('a difference is no object')
        what = text(d.get('what'), 160) or 'Something'
        did = text(d.get('id'), 40) or 'd%d' % (i + 1)
        if did in ids or not re.fullmatch(r'[\w-]+', did, re.A):
            did = 'n%d' % (i + 1)
        ids.add(did)
        at = screen(d.get('screen'), what)
        found.append({
            # a group or a kind that this reader does not know is shown to a person, never set aside
            'id': did, 'group': d['group'] if d.get('group') in GROUPS else 'surprise', 'kind': d['kind'] if d.get('kind') in KINDS else 'look',
            'what': what, 'says': text(d.get('says')), 'was': text(d.get('was')), 'now': text(d.get('now')), 'names': _names(d.get('names')),
            'screen': at, 'screens': sorted({at, *(screen(k, what) for k in _list(d.get('screens'), 'screens'))}),
            'before': _box(d.get('before'), what), 'after': _box(d.get('after'), what),
            'once': d.get('once') is True,
            'shown': pictures.file(d.get('shown')),   # what stood there for a moment on the way, in the new app
            'rounds': [rounds[k] for k in _list(d.get('rounds'), 'rounds') if isinstance(k, int) and 0 <= k < len(rounds)]})
    for d in found:
        d['look'] = _look(d, screens, points)
    motions = []
    for m in _list(a.get('motions'), 'motions'):
        if not isinstance(m, dict):
            raise Wrong('a movement is no object')
        motions.append({'screen': screen(m.get('screen'), 'a movement'), 'what': text(m.get('what'), 160),
                        'group': m['group'] if m.get('group') in ('same', 'asked', 'surprise') else 'surprise',
                        'before': _motion(m.get('before'), pictures), 'after': _motion(m.get('after'), pictures)})
    times = []
    for t in _list(a.get('times'), 'times'):
        if not isinstance(t, dict):
            raise Wrong('a time is no object')
        times.append({'screen': screen(t.get('screen'), 'a time'), 'what': text(t.get('what'), 160), 'slower': t.get('slower') is not False,
                      'says': text(t.get('says')), 'before': _spread(t.get('before')), 'after': _spread(t.get('after'))})
    stopped = a.get('stopped')
    if stopped is not None:
        if not isinstance(stopped, dict):
            raise Wrong('it stopped, and does not say where')
        stopped = {'side': 'before' if stopped.get('side') == 'before' else 'after', 'screen': screen(stopped.get('screen'), 'the stop') if screens else 0,
                   'step': text(stopped.get('step'), 200), 'why': stopped['why'] if stopped.get('why') in ('crash', 'error', 'step') else 'step',
                   'says': text(stopped.get('says'))}
        if stopped['side'] == 'after' and not any(d['kind'] in ('stopped', 'crash', 'error') and d['group'] == 'surprise' for d in found):
            # an answer that forgot to say it: only the new app stopped, and that is never left out
            found.append({'id': 'stopped', 'group': 'surprise', 'kind': stopped['why'] if stopped['why'] in ('crash', 'error') else 'stopped', 'what': 'The new app gets no further',
                          'says': 'It stopped at “%s”, and the old one goes on.' % (stopped['step'] or 'the start'), 'was': '', 'now': '', 'names': [], 'screen': stopped['screen'],
                          'screens': [stopped['screen']], 'before': None, 'after': None, 'shown': None, 'rounds': [],
                          'look': {'screen': stopped['screen'], 'before': None, 'after': None}})
    if not screens and not stopped:
        raise Wrong('the answer has no screens')
    steps, kit, proof = (a.get(k) if isinstance(a.get(k), dict) else {} for k in ('steps', 'kit', 'proof'))
    return {'name': text(a.get('name'), 80) or folder.name, 'device': text(a.get('device'), 80), 'points': [float(n) for n in points],
            'kit': {'version': text(kit.get('version'), 80), 'digest': text(kit.get('digest'), 80)},
            'steps': {'file': text(steps.get('file'), 200), 'sha256': text(steps.get('sha256'), 80), 'count': int(_number(steps.get('count')) or 0)},
            'before': _side(a.get('before'), 'the old side'), 'after': _side(a.get('after'), 'the new side'),
            'screens': screens, 'ran': [_names(r) for r in _list(a.get('ran'), 'ran')], 'differences': found, 'motions': motions, 'times': times, 'stopped': stopped, 'unchanged': _names(a.get('unchanged')),
            'not_looked': _names(a.get('not_looked')), 'unsure': [t for t in (text(x, 300) for x in _list(a.get('unsure'), 'unsure')) if t], 'created': text(a.get('created'), 40),
            'proof': text(proof.get('says'), 300)}


# --- the folder of evidence -------------------------------------------------------------------------------------------------
def _files(root: Path) -> Iterable[tuple[str, Path]]:
    for path in sorted(root.rglob('*')):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise Wrong('%s is a link or no plain file' % path.relative_to(root))
        if path.is_file() and path != root / LIST:
            yield path.relative_to(root).as_posix(), path


def seal(root: Path) -> str:
    """writes the list of sums and gives the evidence's number: the sum of that list"""
    sums = {name: sum_of(_read(path, PICTURE_MAX)) for name, path in _files(root)}
    said = json.dumps({'format': EVIDENCE, 'files': sums}, indent=1, sort_keys=True).encode() + b'\n'
    (root / LIST).write_bytes(said)
    return sum_of(said)


def check(root: Path, number: str | None = None) -> str:
    """Every file is one of the list and is what the list says, and none is missing. Gives the evidence's number, which must be this one when
    one is given."""
    said = _read(root / LIST, JSON_MAX)
    if number is not None and sum_of(said) != number:
        raise Wrong('this is not the evidence %s: the list of sums is another one' % number[:12])
    listed = read_json(root / LIST)
    sums = listed.get('files')
    if listed.get('format') != EVIDENCE or not isinstance(sums, dict) or len(sums) > FILES_MAX:
        raise Wrong('the list of sums has an unknown format')
    there = dict(_files(root))
    if extra := sorted(set(there) - set(sums)):
        raise Wrong('%s is not in the list of sums' % text(extra[0], 120))
    for name, want in sorted(sums.items()):
        if name not in there:
            raise Wrong('%s is missing' % text(name, 120))
        if sum_of(_read(there[name], PICTURE_MAX)) != want:
            raise Wrong('%s was changed after it was written' % text(name, 120))
    return sum_of(said)


def evidence(root: Path, number: str | None = None) -> tuple[str, dict, list[dict]]:
    """(its number, where it comes from, the answers), after every sum was checked"""
    number = check(root, number)
    came = read_json(root / FROM)
    flows = sorted(p for p in (root / 'flows').iterdir() if p.is_dir()) if (root / 'flows').is_dir() else []
    answers = [{'key': p.name, **load(p)} for p in flows]
    if not answers:
        raise Wrong('there is no answer in it')
    for side in ('before', 'after'):
        apps = {a[side]['app'] for a in answers}
        if len(apps) != 1:
            raise Wrong('the flows were not all played with one %s app' % ('old' if side == 'before' else 'new'))
        # Frostline's own sum of the files it was given, where it says one, against the one that play.py took before
        files, want = {a[side]['files'] for a in answers} - {''}, SUM.fullmatch(str((came.get(side) or {}).get('files') or ''))
        if files and want and files != {want[1]}:
            raise Wrong('the %s app that was played is not the one that was given' % ('old' if side == 'before' else 'new'))
    return number, came, answers
