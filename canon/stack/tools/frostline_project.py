"""frostline_project.py (agent-loop lane): the project an agent works in, and the recipes it keeps there.

A recipe is a Maestro-subset flow (`frostline flow`) kept as `.frostline/recipes/NAME.yaml` in the app's repository, so it
travels with the code and is reviewed in pull requests. The first comment line of the file is its description. A box-local
folder, `~/.frostline/recipes/`, holds scratch recipes of one account that no repository owns.

This module only looks. It runs as the caller (the installed `frostline` command is the client, which reads your files as you; the
service user cannot read a mode-750 home), never writes, never follows a link out of the recipe folder, and answers in a few
hundred bytes however large the repository is. What a recipe says is the repository's text, not Frostline's: names and
descriptions are cut to one short printable line each before they reach an agent.
"""
import os
import re
import stat
from pathlib import Path

RECIPE_DIR = ('.frostline', 'recipes')
SUFFIXES = ('.yaml', '.yml')
NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
MAX_RECIPES = 50          # more than this in one folder: the list says it was cut
MAX_RECIPE_BYTES = 64 * 1024
MAX_DESCRIPTION = 120
MAX_LEVELS = 24           # how far up from the working folder a project is looked for
HEAD_LINES = 20           # the description is the first comment line within these


def _clean(text, limit):
    """one printable line, cut at `limit` characters"""
    text = ''.join(c if c.isprintable() else ' ' for c in text).strip()
    text = re.sub(r'\s+', ' ', text)
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def description_of(path):
    """the first comment line of a recipe file ('' when it has none): `# open the dev bundle and hide the overlay`"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ''
    try:
        with os.fdopen(fd, 'rb') as f:
            head = f.read(4096).decode('utf-8', 'replace')
    except OSError:
        return ''
    for line in head.splitlines()[:HEAD_LINES]:
        line = line.strip()
        if line.startswith('#'):
            return _clean(line.lstrip('#').strip(), MAX_DESCRIPTION)
    return ''


def _owned(st, uid):
    return st.st_uid in (uid, 0)


def find_root(start=None, uid=None):
    """the nearest folder at or above `start` that has a `.frostline` folder of its own (or root's): None when there is none.
    A `.frostline` another account made (a shared /tmp) is not a project of yours."""
    uid = os.getuid() if uid is None else uid
    here = Path(start or os.getcwd()).absolute()
    for level, folder in enumerate([here] + list(here.parents)):
        if level > MAX_LEVELS:
            break
        try:
            st = os.lstat(folder / RECIPE_DIR[0])
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode) and _owned(st, uid):
            return folder
    return None


def recipes_in(folder, where, uid=None):
    """[{name, description, where, file}] for the recipe files directly in `folder` (sorted by name), and whether the list was cut.
    A link, a folder, a file larger than MAX_RECIPE_BYTES and a name that is not a plain word are left out."""
    uid = os.getuid() if uid is None else uid
    rows, cut = [], False
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return rows, cut
    seen = set()
    for entry in names:
        stem, suffix = os.path.splitext(entry)
        if suffix not in SUFFIXES or not NAME_RE.match(stem) or stem in seen:
            continue
        path = os.path.join(folder, entry)
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_RECIPE_BYTES or not _owned(st, uid):
            continue
        if len(rows) >= MAX_RECIPES:
            cut = True
            break
        seen.add(stem)
        rows.append({'name': stem, 'description': description_of(path), 'where': where, 'file': path})
    return rows, cut


def recipe_folder(root):
    return Path(root).joinpath(*RECIPE_DIR)


def box_folder(home=None):
    return Path(home or os.path.expanduser('~')).joinpath(*RECIPE_DIR)


def summary(start=None, home=None, uid=None):
    """What a new agent should be told about the folder it works in, or None when there is nothing to tell:
    {'project': ROOT or None, 'recipes': [{name, description, where, file}], 'cut': bool}. A name in both places is the
    project's (its repository wins over the account's scratch folder)."""
    root = find_root(start, uid)
    rows, cut = [], False
    seen_dirs = set()
    sources = []
    if root is not None:
        sources.append((recipe_folder(root), 'project'))
    sources.append((box_folder(home), 'box'))
    names = set()
    for folder, where in sources:
        try:
            real = os.path.realpath(folder)
        except OSError:
            continue
        if real in seen_dirs or os.path.islink(folder):
            continue
        seen_dirs.add(real)
        got, more = recipes_in(folder, where, uid)
        cut = cut or more
        for row in got:
            if row['name'] not in names:
                names.add(row['name'])
                rows.append(row)
    if root is None and not rows:
        return None
    return {'project': str(root) if root is not None else None, 'recipes': rows, 'cut': cut}


def public(sm):
    """the part of a summary an agent is told: a list of {name, description, where, file} and the project folder"""
    if not sm:
        return None
    out = {'recipes': [{k: r[k] for k in ('name', 'description', 'where', 'file') if r.get(k) or k == 'name'} for r in sm['recipes']]}
    if sm.get('project'):
        out['project'] = sm['project']
    if sm.get('cut'):
        out['recipes_cut'] = MAX_RECIPES
    return out


def line(sm):
    """one sentence for a human or an agent: 'recipes here: open-dj, hide-dev   (run one: frostline flow FILE)'"""
    if not sm or not sm.get('recipes'):
        return ''
    rows = sm['recipes']
    names = [r['name'] for r in rows]
    shown = ', '.join(names[:8]) + (' and %d more' % (len(names) - 8) if len(names) > 8 else '')
    return 'recipes here: %s   (run one: frostline flow %s)' % (shown, rows[0]['file'])
