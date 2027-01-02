"""What a path is that somebody gives to flb: an Xcode project, a workspace, a Flutter app, a package or a folder of files. What it is not, it says with what to give instead."""
import re

import not_there
import xcproj
from flutter import releases
from listen import Fail, read_json

SKIP = {'.build', 'build', 'DerivedData', 'Pods', 'node_modules', 'Tests', '.git'}
XCODEGEN = '. XcodeGen runs on Linux too: buildkit/README.md has the lines that build it'
PLATFORM = re.compile(r'^[ \t]+(?:platform|supportedDestinations):[ \t]*(.*(?:\n[ \t]+-.*)*)', re.M)


def kind_of(path):
    """('xcodeproj' | 'workspace' | 'pods' | 'javascript' | 'package' | 'swift', the folder or file that is it)"""
    above = path.parent if path.name == 'ios' else path.parent.parent if path.parent.name == 'ios' and path.suffix in ('.xcodeproj', '.xcworkspace') else path
    if releases.detect(above):
        return 'flutter', above
    if path.suffix in ('.xcodeproj', '.xcworkspace'):
        if path.suffix == '.xcodeproj' and path.is_dir() and not holds_project(path):
            refuse_unmade(path.parent, path)
        with_pods = (path.parent / 'Podfile').is_file()
        return kind_of(path.parent) if with_pods else ('workspace' if path.suffix == '.xcworkspace' else 'xcodeproj', path)
    if path.name == 'Package.swift':
        return 'package', path.parent
    if not path.is_dir():
        raise Fail('%s is neither an Xcode project nor a folder' % path)
    if (path / 'pubspec.yaml').is_file():                       # a package, or a repository with several
        apps = list(dict.fromkeys(one.parents[1] for one in projects_below(path) if releases.detect(one.parents[1])))
        if apps:
            raise Fail('%s is no Flutter app itself; these lie below it, give one of them: %s' % (path, ', '.join(str(one.relative_to(path)) for one in apps[:8])))
        if releases.is_app(path):
            raise Fail('%s has no folder ios with an Xcode project. For an app, `flutter create --platforms ios .` makes one there' % path)
    if native_packages(path):
        return 'javascript', path
    if (path / 'Podfile').is_file():
        return ('javascript', path.parent) if path.name == 'ios' and native_packages(path.parent) else ('pods', path)
    workspaces, all_projects = sorted(path.glob('*.xcworkspace')), sorted(path.glob('*.xcodeproj'))
    projects = [one for one in all_projects if holds_project(one)] or all_projects
    if len(workspaces) == 1:
        return 'workspace', workspaces[0]
    if not any(map(holds_project, projects)):
        refuse_unmade(path, *projects[:1])
    if len(projects) > 1:
        raise Fail('%s holds several projects, give one of them: %s' % (path, ', '.join(one.name for one in projects)))
    if projects:
        return 'xcodeproj', projects[0]
    below, package = projects_below(path), (path / 'Package.swift').is_file()
    if below:
        raise Fail('%s%s; these projects lie below it, give one of them: %s' % (path, ' is a Swift package (give its Package.swift to build that)' if package else ' holds no Xcode project itself',
                                                                                ', '.join(str(one.relative_to(path)) for one in below[:8])))
    if package:
        return 'package', path
    if any(path.rglob('*.swift')):
        return 'swift', path
    raise Fail('%s holds no Xcode project, no Swift package and no .swift files' % path)


def holds_project(path):
    """Whether the folder PATH, NAME.xcodeproj, has the project itself in it. Some repositories keep only the versions of the packages there, and make the rest."""
    return any((path / name).is_file() for name in ('project.pbxproj', xcproj.FILE))


def refuse_unmade(folder, empty=None):
    """Say how the Xcode project of FOLDER is made, when a file there says it. EMPTY: a NAME.xcodeproj without a project in it"""
    for name, maker in (('project.yml', 'xcodegen generate'), ('Project.swift', 'tuist generate')):
        if (folder / name).is_file():
            lacks = '%s holds no project, and %s beside it says how it is made' % (empty, name) if empty else '%s has a %s and no Xcode project yet' % (folder, name)
            spec = spec_for_ios(folder) if name == 'project.yml' else None
            maker += ' --spec ' + spec if spec else ''
            raise Fail('%s; make it with `%s` first%s%s%s' % (lacks, maker, ' (project.yml itself names no target for iOS)' if spec else '',
                                                              *((XCODEGEN, '' if spec else not_there.included(folder)) if name == 'project.yml' else ('', ''))))


def spec_for_ios(folder):
    """The one file beside project.yml that XcodeGen makes a project for iOS of, when project.yml and what it includes are for other systems alone, else None"""
    texts = {one.name: one.read_text(errors='replace') for one in sorted(folder.glob('*.y*ml')) if one.is_file()}
    platforms = {name: ' '.join(PLATFORM.findall(text)) for name, text in texts.items()}
    own = ' '.join(said for name, said in platforms.items() if name == 'project.yml' or re.search(r'(?<![\w-])' + re.escape(name), texts['project.yml'])).strip()
    others = [name for name, said in platforms.items() if name != 'project.yml' and re.search(r'^targets:', texts[name], re.M) and re.search(r'\biOS\b', said)]
    return others[0] if len(others) == 1 and own and not re.search(r'\b(?:iOS|auto)\b|\$', own) else None


def projects_below(folder):
    """The Xcode projects up to four folders below FOLDER, the nearest first"""
    found, level = [], [folder]
    for _ in range(5):
        level = [one for each in level for one in sorted(each.iterdir()) if one.is_dir() and not one.is_symlink() and one.name[0] != '.' and one.name not in SKIP | {'Carthage', 'vendor'}]
        found += [one for one in level if one.suffix == '.xcodeproj']
        level = [one for one in level if not one.suffix]
    return found


def native_packages(folder):
    """'react-native' and 'expo', whichever the package.json of FOLDER names"""
    asked = (read_json(folder / 'package.json') or {}).get('dependencies')
    return {'react-native', 'expo'} & set(asked) if isinstance(asked, dict) else set()


def words_for(config, made):
    """How the folder's own Swift is compiled. A Debug program names its module's file for a debugger: one beside the program, or else one in a
    folder in /tmp that has another name each time, and no two builds of the same source would be equal."""
    if config != 'Debug':
        return ['-O']
    return ['-Onone', '-g', '-emit-executable', '-emit-module-path', '%s.swiftmodule' % made]
