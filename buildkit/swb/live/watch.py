"""Which files `flb dev` watches, and what of their changes is a person's save.

It watches the project's folder and all that the last build took from elsewhere: a package or a file beside the project, for example. A file that nobody watches
is the oldest way to old code that looks new, so what the project names is watched wherever it lies, also in a folder that is left out otherwise."""
import hashlib
import json
import os
import re
import stat
import sys
import time
from pathlib import Path

from listen import Fail, read_json

# What tools write, and hidden folders: nothing in them is looked at, unless the project itself names it.
SKIP = {'build', 'DerivedData', 'Pods', 'node_modules'}
DOT_FILES = re.compile(r'\.env(\..+)?|\.babelrc(\.(js|cjs|json))?')         # they go into an app although they are hidden
SETTINGS = ('INFOPLIST_FILE', 'CODE_SIGN_ENTITLEMENTS', 'SWIFT_OBJC_BRIDGING_HEADER', 'GCC_PREFIX_HEADER', 'MODULEMAP_FILE')     # settings that name a file, which no group of the project needs to have
MOST = 20_000                                                   # files in one folder outside of the project


def named(description):
    """(the folders of the packages that lie on this disk, every file and folder that the project names), from DESCRIPTION, the project as the engine reads it (project.py)"""
    packages, places = set(), set()
    for one in read_json(description) or ():
        what = one.get('contents') or {}
        if one.get('type') != 'project':
            continue
        home = os.path.realpath(what['path']) if what.get('path') else what.get('projectDirectory') or '/'
        if str(what.get('projectIsPackage')) == 'true' or home.endswith('Package.swift'):
            folder = os.path.dirname(home) if home.endswith('.swift') else home
            if '/.build/' not in folder + '/':                  # a checkout stays as it was fetched
                packages.add(folder)
            continue
        folder = what.get('projectDirectory') or os.path.dirname(home)
        places.add(home)
        waiting = [(what.get('groupTree') or {}, folder)]
        while waiting:
            group, above = waiting.pop()
            place = {'<group>': above, 'SOURCE_ROOT': folder, '<absolute>': '/'}.get(group.get('sourceTree', '<group>'))
            if place is None:                                   # the SDK's, or something that the build makes
                continue
            path = os.path.normpath(os.path.join(place, group.get('path') or ''))
            if group.get('type') == 'file':
                places.add(path)
            waiting += [(child, path) for child in group.get('children', ())]
        for settings in (config.get('buildSettings') or {} for owner in (what, *targets_of(description, one)) for config in owner.get('buildConfigurations', ())):
            for value in (settings.get(name) for name in SETTINGS):
                if isinstance(value, str) and value:
                    path = os.path.normpath(os.path.join(folder, re.sub(r'\$[({](SRCROOT|PROJECT_DIR|SOURCE_ROOT)[)}]', lambda _: folder, value)))
                    if '$' not in path:
                        places.add(path)
    return packages, places


def targets_of(description, project):
    wanted = set((project.get('contents') or {}).get('targets', ()))
    return [one['contents'] for one in read_json(description) or () if one.get('type') == 'target' and one.get('signature') in wanted]


def beside(scratch):
    """The folders of the packages on this disk that a Swift package uses, from SwiftPM's own record in its folder SCRATCH"""
    known = (read_json(Path(scratch) / 'workspace-state.json') or {}).get('object') or {}
    return {os.path.realpath(one['state']['path']) for one in known.get('dependencies', ()) if (one.get('state') or {}).get('name') == 'fileSystem' and one['state'].get('path')}


def our_output():
    """The files that this flb writes its own words into: `flb dev > log.txt` in the project is no edit."""
    found = set()
    for one in (sys.stdout, sys.stderr):
        try:
            info = os.fstat(one.fileno())
            found.update([(info.st_dev, info.st_ino)] * stat.S_ISREG(info.st_mode))
        except (OSError, ValueError, AttributeError):
            pass
    return found


class Watched:
    def __init__(self, root, ours=()):
        """ROOT: the project's folder. OURS: folders that flb writes itself, or that no person edits"""
        self.root, self.ours, self.folders, self.files, self.large = str(root), {str(one) for one in ours}, set(), set(), set()
        self.output = our_output()

    def takes(self, packages, places):
        """The last build took PACKAGES, whole folders, and PLACES. Whether that is more or less than before"""
        before = self.folders, self.files
        inside = lambda path, folder: path == folder or path.startswith(folder + os.sep)
        theirs = lambda path: not any(inside(path, one) for one in self.ours)
        folders = {os.path.abspath(one) for one in packages if theirs(one)} | {one for one in places if theirs(one) and os.path.isdir(one) and not one.endswith(('.xcodeproj', '.xcworkspace'))}
        # The way from the project's folder to it leads through no folder that is left out: then it is seen already.
        seen = lambda path: inside(path, self.root) and not any(part in SKIP or part.startswith('.') for part in os.path.relpath(path, self.root).split(os.sep))
        folders = {one for one in folders if not seen(one)}
        self.large = {one for one in folders if self._is_large(one)}
        folders -= self.large
        self.folders = {one for one in folders if not any(one != other and inside(one, other) for other in folders)}
        # A project's own file lies in a folder with the settings of windows and people, which are nobody's edit.
        files = {os.path.join(one, 'project.pbxproj') if one.endswith('.xcodeproj') else one for one in places if theirs(one) and one not in folders and one not in self.large}
        self.files = {one for one in files if not seen(one)}
        return before != (self.folders, self.files)

    @staticmethod
    def _is_large(folder):
        count = 0
        for _, folders, files in os.walk(folder):
            folders[:] = [one for one in folders if one not in SKIP and not one.startswith('.')]
            count += len(files)
            if count > MOST:
                return True
        return False

    def look(self):
        """{file: (when it was written, its size, its number)} of all that is watched"""
        found = {}

        def add(path):
            try:
                info = os.stat(path)
            except OSError:                                     # gone while we looked, or not there yet: when it comes, that is a change
                return
            if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) not in self.output:
                found[path] = info.st_mtime_ns, info.st_size, info.st_ino
        for path in self.files:
            add(path)
        for top in (self.root, *self.folders):
            for folder, folders, files in os.walk(top):
                folders[:] = [one for one in folders if one not in SKIP and not one.startswith('.') and one != 'xcuserdata' and os.path.join(folder, one) not in self.ours]
                for name in files:
                    if not name.endswith(('~', '.swp')) and (not name.startswith('.') or DOT_FILES.fullmatch(name)):
                        add(os.path.join(folder, name))
        return found

    def words(self):
        """What is watched beside the project's folder, for a person"""
        def named(places):
            names = sorted(os.path.relpath(one, self.root) for one in places)
            return ', '.join(names[:4]) + (' and %d more places' % (len(names) - 4) if len(names) > 4 else '')
        there = [*self.folders, *filter(os.path.exists, self.files)]
        return (' and what the build takes from %s' % named(there) if there else '') + (', but not %s, which has more than %d files: save something in the project after a change there' % (named(self.large), MOST) if self.large else '')


def changes(before, now):
    """The files that are new, gone or written again between two looks"""
    return [one for one in now if before.get(one) != now[one]] + [one for one in before if one not in now]


def late(seen, now, began):
    """SEEN, a look from before a build, with what NOW has of the places that are watched since that build. What was saved there since BEGAN, when nobody looked yet, stays a change."""
    known = {one: stamp for one, stamp in seen.items() if one in now or not os.path.lexists(one)}
    for file, stamp in now.items():
        if file not in seen:
            try:
                info = os.stat(file)
            except OSError:
                continue
            # A file that was moved here keeps its old time of writing, and its other time is new. The clock of the files goes in steps.
            if max(info.st_mtime, info.st_ctime) < began - 0.02:
                known[file] = stamp
    return known


def last_written(path):
    """When PATH was written or moved here. Never, as a time after all others, when it is gone."""
    try:
        info = os.stat(path)
        return max(info.st_mtime, info.st_ctime)
    except OSError:
        return float('inf')


def writers(path):
    """The programs that hold PATH open for writing, as `name (process)`: a log does, an editor does not."""
    found, target, disks, own = [], os.stat(path), {}, str(os.getpid())

    def disk(process, fd, mine=False):
        """The file system of a file that is open for writing: from the kernel's own notes, with no question to that file system"""
        flags, mount = re.search(r'^flags:\s*(\d+)\n(?:.*\n)*?mnt_id:\s*(\d+)', Path('/proc', process, 'fdinfo', fd).read_text(), re.M).groups()
        if int(flags, 8) & os.O_ACCMODE == os.O_RDONLY and not mine:
            return None
        if mount not in disks:
            disks.update(row.split(' ', 3)[:3:2] for row in Path('/proc', process, 'mountinfo').read_text().splitlines())
            disks.setdefault(mount, None)                       # None: a socket
        return disks[mount]
    here = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        place = disk(own, str(here), mine=True)
    finally:
        os.close(here)
    for process in (one for one in os.listdir('/proc') if one.isdigit() and one != own):
        try:
            for fd in os.listdir('/proc/%s/fd' % process):
                if disk(process, fd) != place:
                    continue
                info = os.stat('/proc/%s/fd/%s' % (process, fd))         # only on the file system of PATH: a file of another program may lie in a network folder that does not answer any more
                if (info.st_dev, info.st_ino) == (target.st_dev, target.st_ino):
                    found.append('%s (process %s)' % (Path('/proc', process, 'comm').read_text().strip(), process))
        except (OSError, AttributeError):                       # ended meanwhile, or somebody else's
            continue
    return sorted(set(found))


class Written:
    """What a build writes into the project itself is no person's save. A script that writes the same file in every build, always with the same content, starts two more
    builds and no third: so often, since a person can save a file twice while flb builds and end where they began, and then the build may have the text in between."""

    def __init__(self):
        self.contents, self.same = {}, {}

    @staticmethod
    def read(file):
        try:
            return hashlib.sha256(Path(file).read_bytes()).digest()
        except OSError:
            return None

    def begins(self, files):
        """A build begins that takes in FILES as they are now."""
        self.contents.update((file, self.read(file)) for file in files)

    def news(self, files):
        """After a build: those of FILES, all written while it ran, that a next build has to take in"""
        news = []
        for file in files:
            content = self.read(file)
            self.same[file] = self.same.get(file, 0) + 1 if content and content == self.contents.get(file) else 0
            self.contents[file] = content
            news += [file] * (self.same[file] < 2)
        return news


class ByItself:
    """Ends flb dev when one file starts build after build and nobody edits it: a log of flb's words, a second flb beside it, a script of the project that writes something
    new in every build. Each build then changes the file again, and flb would never stop building.

    A person can also save one file again and again while flb builds. So a build counts only when that same file alone was changed while flb worked, or at once after it. After
    FEW in a row flb ends if a program has the file open for writing. If none has, flb keeps still for QUIET seconds before each further build. Whoever types goes on meanwhile,
    and the count begins again; what only answers flb is still too. After MANY such builds flb ends."""
    FEW, MANY, QUIET, AT_ONCE = 4, 10, 2.0, 1.0

    def __init__(self):
        self.file, self.count, self.ended = None, 0, 0.0

    def check(self, changed, saved):
        """Before a build for the files CHANGED, the last of them written at SAVED. Raises Fail when flb must end."""
        alone = changed[0] if len(changed) == 1 and saved <= self.ended + self.AT_ONCE else None
        self.file, self.count = alone, self.count + 1 if alone and alone == self.file else 1
        if not alone or self.count < self.FEW:
            return
        try:
            who, before = writers(alone), os.stat(alone).st_mtime_ns
            if not who:
                time.sleep(self.QUIET)
                if os.stat(alone).st_mtime_ns != before:
                    self.count = 0
                    return
        except FileNotFoundError:
            self.count = 0
            return
        if who or self.count >= self.MANY:
            raise Fail('flb dev has ended: %s alone would now start build number %d in a row, and it only changes while flb works%s. Keep it outside of the folder that flb watches, or in a folder whose '
                       'name begins with a dot' % (alone, self.count, ' (%s writes to it)' % ' and '.join(who[:3]) if who else ''))


def content(app):
    """What is in the folder APP, whatever the times of its files"""
    whole = hashlib.sha256()
    for folder, folders, files in os.walk(app):
        folders.sort()
        for name in sorted(files):
            path = os.path.join(folder, name)
            whole.update(json.dumps([os.path.relpath(path, app), os.readlink(path) if os.path.islink(path) else None]).encode())
            if not os.path.islink(path):
                with open(path, 'rb') as file:
                    whole.update(hashlib.file_digest(file, 'sha256').digest())
    return whole.hexdigest()
