"""New Swift files: which of them does the next build take into the app, and into which module?"""
import os
import re
import time
from pathlib import Path

# The four lines of a project that lists its files: the way Xcode writes them for a Swift file that is in one target.
LISTED = dict(
    build=r'\s*(\w+) /\* (.+) in Sources \*/ = \{isa = PBXBuildFile; fileRef = (\w+) /\* .+ \*/; \};',
    sources=r'\s*(\w+) /\* (.+) in Sources \*/,',
    group=r'\s*(\w+) /\* (.+) \*/,',
    file=r'\s*(\w+) /\* (.+) \*/ = \{isa = PBXFileReference; (?:fileEncoding = 4; )?lastKnownFileType = sourcecode\.swift; path = "?([^";/]+)"?; sourceTree = "<group>"; \};',
)


def _entry(lines, name):
    """How LINES, a project, list the file NAME: (its two numbers, the first line of its group's list, that of its target's), or None when they do so in any
    other way than Xcode does, in more than one target or not at all."""
    found, around = {}, lambda at: next((i for i in range(at, -1, -1) if lines[i].endswith('= (')), None)
    for at in [i for i, line in enumerate(lines) if name in line and re.search(r'(?<![\w+.-])%s(?!\w)' % re.escape(name), line)]:
        kind, m = next(((kind, m) for kind, form in LISTED.items() if (m := re.fullmatch(form, lines[at])) and m[2] == name), (None, None))
        if not kind or kind in found:
            return None
        found[kind] = m, around(at)
    if found.keys() != LISTED.keys():
        return None
    build, sources, group, file = (found[k][0] for k in ('build', 'sources', 'group', 'file'))
    if build[1] != sources[1] or not build[3] == group[1] == file[1] or file[3] != name:
        return None
    return (build[1], file[1]), found['group'][1], found['sources'][1]


def _added(was, now):
    """The lines of NOW that came since WAS, or None when any other line changed or went."""
    was = was.splitlines()
    now = now.splitlines()
    more = []
    at = 0
    for line in now:
        if at < len(was) and line == was[at]:
            at += 1
        else:
            more.append(line)
    return more if at == len(was) else None


def lists(was, now, name, beside):
    """Which of the files BESIDE it, in the same folder, shares its target with the new file NAME, as the project NOW says: it stands in the same group and in
    the same target. WAS, the project of the app, did not know it. None: nobody can say."""
    lines = now.splitlines()
    entry = _entry(lines, name)
    if not entry or any(re.search(r'\b%s\b' % number, was) for number in entry[0]):
        return None
    return next((b for b in beside if (other := _entry(lines, b)) and other[1:] == entry[1:]), None)


def _within(folder):
    """What lies in FOLDER, without hidden things."""
    try:
        with os.scandir(folder) as entries:
            return [e for e in entries if not e.name.startswith('.')]
    except OSError:
        return []


class Folders:
    """The part of the engine (engine.py) that knows the folders of the app's own files. A new file counts when it is certain that the next build takes it (_home)."""

    def _folders(self, began):
        """The folders of the app's own files, and what else lies there: the app was built without that. What came there since BEGAN is new."""
        self.began = began or time.time()
        self.folders = {}
        self.others = set()
        self.arrived = set()
        self.projects = {}
        ours = {f for m in self.modules.values() for f in m.base}
        for folder in {os.path.dirname(f) for f in ours}:
            self.folders[folder] = None
            for entry in _within(folder):
                if entry.is_dir():
                    self.others.add(entry.path)
                elif entry.name.endswith('.swift') and entry.path not in ours and max(entry.stat().st_mtime, entry.stat().st_ctime) < self.began:
                    self.others.add(entry.path)
        for one in {p for folder in self.folders for p in self._described(folder)[0] if p.endswith('.pbxproj')}:
            try:                                                # None: nobody knows with which text the app was built
                self.projects[one] = Path(one).read_text(errors='replace') if os.stat(one).st_mtime < self.began else None
            except OSError:
                pass
        self._look()

    @staticmethod
    def _described(folder):
        """What says which files belong to the app: (the nearest package or project around FOLDER, its folder)."""
        while True:
            found = [e.path for e in _within(folder) if re.fullmatch(r'Package(@swift-[\d.]+)?\.swift', e.name)]
            found += [p for e in _within(folder) if e.name.endswith('.xcodeproj') and os.path.isfile(p := os.path.join(e.path, 'project.pbxproj'))]
            if found or folder == os.path.dirname(folder):
                return found, folder
            folder = os.path.dirname(folder)

    def _only_new_files(self, project):
        """Whether PROJECT is the one the app was built from, but for new Swift files that it lists."""
        was = self.projects[project]
        now = Path(project).read_text(errors='replace')
        more = None if was is None else _added(was, now)
        if not more:
            return more == []
        names = {m[2] for line in more for form in (LISTED['build'], LISTED['file']) if (m := re.fullmatch(form, line))}
        return len(more) == 4 * len(names) and all(_entry(now.splitlines(), name) and not re.search(r'(?<![\w+.-])%s(?!\w)' % re.escape(name), was) for name in names)

    def _look(self):
        """What is new in those folders, and in new folders in them."""
        ours = lambda path: path in self.others or path in self.arrived or any(path in m.base for m in self.modules.values())
        left = list(self.folders)
        while left:
            folder = left.pop()
            try:
                stamp = os.stat(folder).st_mtime_ns
            except OSError:
                continue
            if stamp == self.folders[folder]:
                continue
            # The clock of the files goes in steps: what comes in this moment may get the same time
            self.folders[folder] = stamp if stamp < time.time_ns() - 50_000_000 else None
            for entry in _within(folder):
                if ours(entry.path) or entry.path in self.folders:
                    continue
                if entry.name.endswith('.swift') and entry.is_file():
                    self.arrived.add(entry.path)
                elif entry.is_dir() and '.' not in entry.name and len(self.folders) < 2000:
                    self.folders[entry.path] = None
                    left.append(entry.path)

    def _home(self, file):
        """The module that the next build puts FILE into, a new one; or, in words, why nobody can say it. A project lists each of its files or takes whole
        folders, and a package takes whole folders unless it says otherwise. So the files that lay beside it before tell: one that is the app's and that the
        project does not name came with its folder, and the new one will too; or the project lists this one now where it lists one of them."""
        folder, name = os.path.dirname(file), os.path.basename(file)
        while True:
            beside = [e.path for e in _within(folder) if e.name.endswith('.swift') and e.path not in self.arrived]
            if beside:
                break
            folder = os.path.dirname(folder)
            if folder not in self.folders:
                return 'no file of the app is near it'
        described, _ = self._described(folder)
        beside = {os.path.basename(f): self._of(f) for f in beside}
        if not described:
            return 'nothing around it says what belongs to the app'
        for one in described:
            text = Path(one).read_text(errors='replace')
            if one.endswith('.swift'):
                if os.stat(one).st_mtime >= self.began:
                    return 'the project itself changed'
                if re.search(r'\b(exclude|sources)\s*:', text):
                    return 'Package.swift picks its files'
                with_folder = beside
            else:
                if not self._only_new_files(one):
                    return 'the project itself changed'
                if folder == os.path.dirname(file) and (like := lists(self.projects[one], text, name, [n for n, module in beside.items() if module])):
                    return beside[like]
                with_folder = {n: module for n, module in beside.items() if n not in text and n.isascii()}
                if 'PBXFileSystemSynchronizedRootGroup' not in text or not with_folder or name in text or not name.isascii():
                    return 'the project lists each file that it takes, and this one not yet'
            module, *others = {id(m): m for m in with_folder.values()}.values()
            if others or not module:
                return 'not every file beside it is the app\'s'
        return module

    def files(self):
        """The Swift files of the app, those that came beside them since it was built, and the projects that say which files it takes."""
        with self.looking:
            self._look()
            return list(dict.fromkeys([*(f for m in self.modules.values() for f in m.base), *self.arrived, *self.projects]))
