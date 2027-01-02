"""Which paths through the app to play: the project's own Maestro flows, or the pages that the crawler found. Stdlib only, so a flow file is
read line by line for the few things asked here; Frostline itself reads it whole."""
from __future__ import annotations

import difflib
import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

PLACES = ('.maestro', 'maestro', 'e2e/maestro', 'e2e/flows', 'e2e', 'flows', 'tests/maestro')
FILES_MOST = 200
STEPS_MOST = 14      # of one flow made from a map: a flow that breaks takes what is behind it with it
HEADER = re.compile(r'^(appId|name):\s*(.+?)\s*$', re.M)
USES = re.compile(r'(?:runFlow|file):[ \t]*["\']?([^\s"\'#{][^"\'#\n]*\.ya?ml)', re.M)


@dataclass
class Flow:
    path: Path
    name: str
    shown: str                      # its path in the project, for a person
    uses: list[Path] = field(default_factory=list)


def _bare(value: str) -> str:
    value = value.strip()
    return value[1:-1] if len(value) > 1 and value[0] == value[-1] and value[0] in '"\'' else re.sub(r'\s+#.*$', '', value)


def read(path: Path, root: Path) -> Flow | None:
    """a flow file, or None when it is something else (a workspace's config.yaml, a workflow of GitHub's)"""
    try:
        text = path.read_text(errors='replace') if path.stat().st_size < 1 << 20 else ''
    except OSError:
        return None
    head, line, _ = ('\n' + text).partition('\n---')
    said = {k: _bare(v) for k, v in HEADER.findall(head)}
    if not line or 'appId' not in said:
        return None
    uses = [(path.parent / u.strip()).resolve() for u in USES.findall(text)]
    shown = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
    return Flow(path, said.get('name') or path.stem.replace('-', ' ').replace('_', ' ').capitalize(), shown, uses)


def find(root: Path, given: list[str]) -> list[Flow]:
    """The flows in these files and folders of the project, or else in the places where projects keep them. One that another flow runs is a part
    of that flow, not a path of its own."""
    root = root.resolve()
    places = [root / g for g in given] or [p for p in (root / x for x in PLACES) if p.is_dir()][:1]
    files: list[Path] = []
    for place in places:
        if not place.resolve().is_relative_to(root):
            raise ValueError('%s lies outside of the project' % place)
        if place.is_dir():
            files += sorted(p for p in place.rglob('*') if p.suffix in ('.yaml', '.yml') and p.is_file() and 'node_modules' not in p.parts)[:FILES_MOST]
        elif place.is_file():
            files.append(place)
        else:
            raise ValueError('%s is not there' % place.relative_to(root))
    flows = [f for f in (read(p, root) for p in dict.fromkeys(files)) if f]
    if not given or any(p.is_dir() for p in places):
        parts = {u for f in flows for u in f.uses}
        flows = [f for f in flows if f.path.resolve() not in parts]
    return flows


SKIP = ('node_modules', '.git', 'Pods', 'build', 'dist', 'DerivedData', '.expo', 'vendor')


def patch(old: Path, new: Path) -> str:
    """What the change does to the text of the two checkouts, as a patch without context: only to see which files and which words it touches."""
    def files(root: Path) -> dict[str, Path]:
        out = {}
        for at, folders, names in os.walk(root):
            folders[:] = sorted(f for f in folders if f not in SKIP and not (Path(at) / f).is_symlink())
            for n in names:
                p = Path(at) / n
                if len(out) < 40_000 and not p.is_symlink() and p.is_file() and p.stat().st_size < 400_000:
                    out[p.relative_to(root).as_posix()] = p
        return out
    a, b, out = files(old), files(new), []
    for name in sorted(set(a) | set(b)):
        was, now = (x[name].read_bytes() if name in x else b'' for x in (a, b))
        if was != now and b'\0' not in was and b'\0' not in now and len(out) < 20_000:
            out += difflib.unified_diff(was.decode(errors='replace').splitlines(), now.decode(errors='replace').splitlines(), 'a/' + name, 'b/' + name, n=0, lineterm='')
    return '\n'.join(out)


def _split(text: str) -> list[str]:
    """the words of a text or of a name in code, without their endings: 'waterPlant' and 'Watering plants' share both"""
    found = (w.lower() for w in re.findall(r'[A-Za-z][a-z]{2,}|[A-Z]{3,}', text))
    return [re.sub(r'(?<=[a-z]{4})(?:ings?|ed|e?s)$', '', w) for w in found]


CODE = ('.ts', '.tsx', '.js', '.jsx', '.mjs', '.swift', '.m', '.mm', '.kt', '.dart')
FAR = 3   # so many steps from a file to those that use it


def _shown(source: str) -> list[str]:
    """what a person may read or a flow may look for in a source file: texts between tags and in quotes, no paths and no code"""
    found = re.findall(r'"([^"\n]{3,80})"|\'([^\'\n]{3,80})\'|`([^`\n]{3,80})`|>\s*([^<>{}\n]{3,80})', source)
    return [t for t in (next(filter(None, x), '') for x in found) if re.match(r'[A-Z]|[a-z-]+$|[a-z]+ ', t) and not re.search(r'[/=;]|\)\s*$', t)]


def around(root: Path, touched: list[str]) -> list[tuple[float, str]]:
    """The words on the pages that a change can reach, each with how near it is: those of the files it touches count whole, those of the files
    that use them half, and so on. Read from the old checkout; which file uses which is told by the names they call each other."""
    sources = {}
    for at, folders, names in os.walk(root):
        folders[:] = sorted(f for f in folders if f not in SKIP and not (Path(at) / f).is_symlink())
        for n in names:
            p = Path(at) / n
            if p.suffix in CODE and len(sources) < 5_000 and not p.is_symlink() and p.stat().st_size < 400_000:
                sources[p.relative_to(root).as_posix()] = p.read_text(errors='replace')
    named = {}   # what each file calls: the last part of the paths it imports, or without such paths every name in it
    for name, source in sources.items():
        paths = re.findall(r'(?:from|import|require\()\s*["\']([^"\']+)["\']', source)
        named[name] = {Path(x).stem for x in paths} if name.endswith(CODE[:5] + ('.dart',)) else set(re.findall(r'[A-Za-z_]\w+', source))
    ends = {'/'.join(parts[k:]) for t in touched for parts in [t.split('/')] for k in range(min(len(parts), 40))}   # each path, and what is left of it without its first folders
    near = {n: 1.0 for n in sources if n in ends}
    edge = dict(near)
    for step in range(1, FAR + 1):
        called = {Path(n).parent.name if Path(n).stem == 'index' else Path(n).stem for n in edge}
        edge = {n: .5 ** step for n, calls in named.items() if n not in near and calls & called}
        near |= edge
    return [(share, w) for n, share in near.items() for t in _shown(sources[n]) for w in _split(t)]


def words_of(title: str, body: str, patch: str, root: Path | None = None) -> dict[str, float]:
    """The words by which a change is matched with flows, each with its weight: the names of the files it touches and what stands in quotes on
    the lines it changes say more than the title, and the title more than the text. With the old checkout, also the words on the pages it can reach."""
    lines = re.findall(r'^[+-](?![+-]{2} )(.*)$', patch, re.M)
    quoted = [q for line in lines for q in re.findall(r'["\'>`]([^"\'<>`]{3,60})["\'<`]', line)]
    out: dict[str, float] = {}
    for weight, found in ((1, _split(body[:4000])), (1, _split('\n'.join(lines)[:20_000])), (2, _split(title)), (3, [w for q in quoted[:200] for w in _split(q)]),
                          (4, [w for f in _files(patch) for w in _split(Path(f).stem)])):
        for w in found:
            out[w] = max(weight, out.get(w, 0))
    for share, w in around(root, _files(patch)) if root else []:
        out[w] = max(2 * share, out.get(w, 0))
    return out


def first(flows: list[Flow], said: dict[str, float], patch: str = '') -> list[Flow]:
    """The flows that the change itself touches come first, then those that have most in common with it: when the time is short, they are the ones that are played. A word that every
    flow has says nothing. The others keep their order, and what is not played is named on the page."""
    def words(f: Flow) -> set[str]:
        try:
            text = '%s %s %s' % (f.name, f.path.stem, f.path.read_text(errors='replace'))
        except OSError:
            text = f.name
        return set(_split(text))
    has = {id(f): words(f) for f in flows}
    rare = {w: math.log(len(flows) / n) if (n := sum(w in x for x in has.values())) else 0 for w in said}
    touched = set(changed(patch, flows))
    return sorted(flows, key=lambda f: (f.shown not in touched, -round(sum(said[w] * rare[w] for w in said if w in has[id(f)]), 6)))


COLOURS = re.compile(r'dark|light|colou?r|theme|palette|tint|#[0-9a-f]{3,8}\b|rgba?\(', re.I)
SIZES = re.compile(r'font|line-?height|numberOfLines|letterSpacing|(?:max|min)?(?:height|width)\b', re.I)


def rounds(patch: str) -> list[str]:
    """the further looks that a change asks for: in the dark when its lines touch colours, with large text when they touch the size of things"""
    lines = '\n'.join(re.findall(r'^[+-](?![+-]{2} )(.*)$', patch, re.M))
    return [name for name, how in (('dark', COLOURS), ('large-text', SIZES)) if how.search(lines)]


def _files(patch: str) -> list[str]:
    return re.findall(r'^(?:\+\+\+|---) [ab]/(\S+)', patch, re.M)


def added(root: Path, old: list[Flow], patch: str) -> list[Flow]:
    """The flows that the pull request brings: in the new checkout, touched by the change, and no file of the old one. The old app may stop in them, and how far it gets says
    where the new path begins."""
    root, have = root.resolve(), {f.shown for f in old}
    paths = {t for f in _files(patch) if f.endswith(('.yaml', '.yml')) for t in ['/'.join(f.split('/')[k:]) for k in range(len(f.split('/')))]}
    found = [f for f in find(root, []) if f.shown in paths or not patch]
    return [f for f in found if f.shown not in have]


def changed(patch: str, flows: list[Flow]) -> list[str]:
    """the flows that the pull request itself changes: the old ones are played, and a person is told"""
    touched = set(_files(patch))
    return [f.shown for f in flows if f.shown in touched or any(t.endswith('/' + f.shown) for t in touched)]


# --- from the crawler's map ---------------------------------------------------------------------------------------------------
def _quote(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def _step(given: dict) -> str | None:
    """one input of the map as a step, or None for one that a flow cannot say"""
    if given.get('verb') == 'key' and given.get('key') == 'back':
        return '- back'
    if given.get('verb') != 'tap' or given.get('scroll'):
        return None
    t = given.get('target') if isinstance(given.get('target'), dict) else {}
    if isinstance(t.get('id'), str) and t['id']:
        return '- tapOn:\n    id: %s' % _quote('^%s$' % re.escape(t['id']))
    if isinstance(t.get('label'), str) and t['label'] and '<' not in t['label']:   # '<ago>': a text that changes by itself
        return '- tapOn: %s' % _quote('^%s$' % re.escape(t['label']))
    return None


AGAIN = '- launchApp:\n    stopApp: true'
STARTS_MOST = 3


def _called(names: list[str]) -> str:
    """what a made flow is called, by the pages it opens"""
    names = list(dict.fromkeys(names))
    if not names:
        return 'The first page'
    return 'Open %s' % (' and '.join(names) if len(names) < 3 else '%s, %s and %d more' % (names[0], names[1], len(names) - 2))


def from_map(m: dict, app: str, most: int = 40) -> list[tuple[str, str]]:
    """Flows that together open every page of the map once: down one way, back where the map knows a way back, and a start of the app where it
    does not. Each is a name and the text of a flow file."""
    nodes = {n['key']: n for n in m.get('nodes') or [] if isinstance(n, dict) and isinstance(n.get('key'), str)}
    kids: dict[str, list[tuple[str, str, str]]] = {}
    back: set[tuple[str, str]] = set()
    for edge in m.get('edges') or []:
        given = edge.get('input') or {}
        step = _step(given) if edge.get('ok') is not False else None
        if step == '- back':
            back.add((edge['from'], edge['to']))
        elif step and edge['to'] != edge['from'] and edge['to'] in nodes:
            target = given['target']
            kids.setdefault(edge['from'], []).append((edge['to'], step, (target.get('label') or re.split(r'[./:]', target['id'].strip('./:'))[-1].replace('_', ' ').replace('-', ' '))[:30]))
    root = m.get('root')
    if root not in nodes:
        return []
    flows: list[list[str]] = [[]]
    names: list[list[str]] = [[]]
    seen, here = {root}, [root]

    def walk(node: str, way: list[str]) -> None:
        for kid, step, name in kids.get(node, []):
            if kid in seen or len(seen) > most:
                continue
            seen.add(kid)
            if here[0] != node or len(flows[-1]) >= STEPS_MOST:   # no way back was known, or the flow is long enough
                if len(flows[-1]) + len(way) < STEPS_MOST and flows[-1].count(AGAIN) < STARTS_MOST - 1:
                    flows[-1] += [AGAIN, *way]
                else:
                    flows.append(list(way))
                    names.append([])
            flows[-1].append(step)
            names[-1].append(name)
            here[0] = kid
            walk(kid, [*way, step])
            if here[0] == kid and (kid, node) in back:
                flows[-1].append('- back')
                here[0] = node
    walk(root, [])
    out = []
    for i, steps in enumerate(flows):
        while steps and steps[-1] == '- back':
            steps.pop()
        if steps or not i:
            name = _called(names[i])
            out.append((name, '\n'.join(['appId: %s' % app, 'name: %s' % _quote(name), '---', '- launchApp:', '    clearState: true',
                                         *(x for s in steps for x in (s, '- waitForAnimationToEnd')), '- takeScreenshot: end']) + '\n'))
    return out
