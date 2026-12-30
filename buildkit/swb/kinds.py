"""What a path is that somebody gives to flb: an Xcode project, a workspace, a Flutter app, a package or a folder of files. What it is not, it says with what to give instead."""
import advice
from flutter import releases
from listen import Fail, read_json

SKIP = {'.build', 'build', 'DerivedData', 'Pods', 'node_modules', 'Tests', '.git'}
XCODEGEN = '. XcodeGen runs on Linux too: buildkit/README.md has the lines that build it'


def kind_of(path):
    """('xcodeproj' | 'workspace' | 'pods' | 'javascript' | 'package' | 'swift', the folder or file that is it)"""
    above = path.parent if path.name == 'ios' else path.parent.parent if path.parent.name == 'ios' and path.suffix in ('.xcodeproj', '.xcworkspace') else path
    if releases.detect(above):
        return 'flutter', above
    if path.suffix in ('.xcodeproj', '.xcworkspace'):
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
    workspaces, projects = sorted(path.glob('*.xcworkspace')), sorted(path.glob('*.xcodeproj'))
    if len(workspaces) == 1:
        return 'workspace', workspaces[0]
    if len(projects) > 1:
        raise Fail('%s holds several projects, give one of them: %s' % (path, ', '.join(one.name for one in projects)))
    if projects:
        return 'xcodeproj', projects[0]
    for name, maker in (('project.yml', 'xcodegen generate'), ('Project.swift', 'tuist generate')):
        if (path / name).is_file():
            raise Fail('%s has a %s and no Xcode project yet; make it with `%s` first%s%s' % (path, name, maker, *((XCODEGEN, advice.included(path)) if name == 'project.yml' else ('', ''))))
    below, package = projects_below(path), (path / 'Package.swift').is_file()
    if below:
        raise Fail('%s%s; these projects lie below it, give one of them: %s' % (path, ' is a Swift package (give its Package.swift to build that)' if package else ' holds no Xcode project itself',
                                                                                ', '.join(str(one.relative_to(path)) for one in below[:8])))
    if package:
        return 'package', path
    if any(path.rglob('*.swift')):
        return 'swift', path
    raise Fail('%s holds no Xcode project, no Swift package and no .swift files' % path)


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
