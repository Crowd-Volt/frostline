"""What an install of npm packages means for the pods: whether CocoaPods would see anything new, and which of the project's own patches it took away.

Every `npm install` changes the lock file. A package of plain JavaScript has nothing for CocoaPods, and a `pod install` for it takes a minute or more in a large app."""
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

# What CocoaPods, React Native's and Expo's search for modules, and the Podfiles read in a package: in its folder or one below it
SEEN = re.compile(r'.*\.podspec(\.json)?|.*\.rb|expo-module\.config\.json|react-native\.config\.\w+')
DEPENDENCIES = ('dependencies', 'devDependencies', 'optionalDependencies', 'peerDependencies')
NOT_OURS = {'node_modules', 'build', '.build', 'Pods', '.git', '.gradle'}


def json_of(path):
    try:
        found = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def native(folder, says):
    """'' for a package of plain JavaScript; else a sum of all that CocoaPods reads in it"""
    found = [['codegenConfig', says['codegenConfig']]] if 'codegenConfig' in says else []
    for one in sorted([*folder.iterdir(), *(low for one in folder.iterdir() if one.is_dir() and one.name != 'node_modules' for low in one.iterdir())]):
        if SEEN.fullmatch(one.name) and one.is_file():
            found.append([str(one.relative_to(folder)), hashlib.sha256(one.read_bytes()).hexdigest()])
    return hashlib.sha256(json.dumps(found).encode()).hexdigest() if found else ''


def names(folder):
    """A sum of the names of all files in FOLDER, a package of the repository itself: its version says nothing about what is in it, and CocoaPods makes its project of the names"""
    found = []
    for where, folders, files in os.walk(folder):
        folders[:] = sorted(one for one in folders if one not in NOT_OURS)
        found += [os.path.relpath(os.path.join(where, one), folder) for one in sorted(files)]
    return hashlib.sha256('\n'.join(found).encode()).hexdigest()


def packages(top, found, base):
    """Into FOUND: {the place of each package in the folder node_modules TOP, and in those below it: [its version, native(), more]}"""
    if not top.is_dir():
        return
    for one in sorted(low for one in top.iterdir() if one.is_dir() for low in (one.iterdir() if one.name.startswith('@') and not one.is_symlink() else [one])):
        if one.name == '.pnpm':
            for store in sorted(one.iterdir()):
                packages(store / 'node_modules', found, base)
            continue
        if not one.is_dir() or one.name.startswith('.'):
            continue
        says, real = json_of(one / 'package.json'), one.resolve()
        place = found[str(one)] = [says.get('version'), native(one, says)] if says is not None else ['?', '?']
        if not one.is_symlink():
            packages(one / 'node_modules', found, base)
        elif 'node_modules' in real.parts[len(base.resolve().parts):]:  # pnpm: the packages of this one are looked at where it lies
            place.append(os.readlink(one))
        else:
            place.append(names(real))


def look(folders):
    """What FOLDERS, the project's and the one where its packages lie, have now"""
    found, says, patches = {}, [], []
    for folder in folders:
        packages(folder / 'node_modules', found, folder)
        says.append(json_of(folder / 'package.json'))
        patches += [[one.name, hashlib.sha256(one.read_bytes()).hexdigest()] for one in sorted(folder.glob('patches/*')) if one.is_file()]
    return {'packages': found, 'says': says, 'patches': patches}


def same_for_pods(old, new):
    """Whether NEW differs from OLD by packages of plain JavaScript alone that came or went. A package that is there with another version counts as a change, whatever it is: React Native
    and Expo use some of them to make the pods."""
    if not old or old['patches'] != new['patches'] or len(old['says']) != len(new['says']):
        return False
    here, there = old['packages'], new['packages']
    moved = here.keys() ^ there.keys()
    if any(here[one] != there[one] for one in here.keys() & there.keys()) or any((here.get(one) or there.get(one))[1] for one in moved):
        return False
    plain = {one.rpartition('node_modules/')[2] for one in moved}

    def rest(says):
        return says and {key: {name: version for name, version in value.items() if name not in plain} if key in DEPENDENCIES and isinstance(value, dict) else value for key, value in says.items()
                         if key not in DEPENDENCIES or not isinstance(value, dict) or set(value) - plain}
    return all(rest(one) == rest(two) for one, two in zip(old['says'], new['says']))


class Npm:
    """The packages of a project, for `flb`: FOLDERS that hold them, their FILES that change with every new package, and RECORD, what was there at the last `pod install`"""
    def __init__(self, record, folders, files):
        self.record, self.folders, self.files = record, folders, set(map(str, files))

    def keep(self):
        self.record.write_text(json.dumps(look(self.folders)))

    def plain(self, before, now):
        """Whether the pods can stay as they are, though the files that they were made from are NOW others than BEFORE (lists of names and sums, in JSON)"""
        before, now = json.loads(before), json.loads(now)
        if len(before) != len(now) or any(one != two and (one[0] != two[0] or one[0] not in self.files) for one, two in zip(before, now)) or not same_for_pods(json_of(self.record), look(self.folders)):
            return False
        from listen import say
        say('the packages changed, and nothing in it is for the pods, so they stay as they are')
        return True


def taken_away(folders):
    """The files in the folder patches of FOLDERS that patch-package laid over the packages once, and that are not in them now: `yarn add` and `npm install` put a package back as it came"""
    gone = []
    if not shutil.which('patch'):
        return gone
    for one in [one for folder in folders for one in sorted(folder.glob('patches/*.patch'))]:
        for back, wanted in (('-R', False), ('-N', True)):             # does it come off (then it is there), or does it go on (then it is not)? Neither: it is for another version, and patch-package says so
            done = subprocess.run(['patch', '-p1', '--dry-run', '-f', '-s', back, '-i', one.absolute()], cwd=one.parents[1], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if not done.returncode:
                gone += [one.name] * wanted
                break
    return gone
