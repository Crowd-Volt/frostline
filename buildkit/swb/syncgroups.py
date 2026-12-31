"""Synchronized folders (Xcode 16 and later): the project names a folder, and every file in it belongs to the targets that name the folder too.

swift-build knows only groups and files, so the folder is read here and written out as both. The project's exceptions change which files a target gets:
  PBXFileSystemSynchronizedBuildFileExceptionSet                 for a target that has the folder: files it does not get; for another one: files it gets.
                                                                 Compiler flags, platforms and header visibility of single files stand here too.
  PBXFileSystemSynchronizedGroupBuildPhaseMembershipExceptionSet files that go into one named phase as well. When a file shall be there only, Xcode names it in both lists.
A file in a language folder (de.lproj/Info.strings) is called /Localized/Info.strings in the first list and by its path (Base.lproj/Main.storyboard) in the second."""
import hashlib
import os
import sys

import filetypes

INTERFACES, STRINGS = ('.xib', '.storyboard', '.intentdefinition'), ('.strings', '.xcstrings', '.stringsdict')
PHASE = 'com.apple.buildphase.'


def identifier(*parts):
    return 'SYNC-' + hashlib.sha1('\0'.join(parts).encode()).hexdigest()[:24]


def platform_filters(one):
    """An object's platforms, written ("ios", "ios-maccatalyst"), as swift-build has them"""
    names = one.get('platformFilters') or ([one['platformFilter']] if one.get('platformFilter') else [])
    return [{'platform': name.partition('-')[0], 'environment': name.partition('-')[2]} for name in names]


def with_folders(path):
    """PATH and the folders that it is in, the nearest first"""
    while path and path != '/':
        yield path
        path = os.path.dirname(path)


class Folders:
    """The synchronized folders of one project"""
    def __init__(self, project):
        self.project, self.o = project, project.o
        self.files = {}                 # folder: [(path in it, identifier, type)]
        self.languages = {}             # identifier of a file in several languages: [its paths]
        self.packages = []              # folders in them that are Swift packages

    def group(self, root):
        """The folder ROOT as a group of swift-build's, with everything that is in it"""
        one, files = self.o[root], self.files.setdefault(root, [])
        kept_whole, types = set(one.get('explicitFolders') or []), one.get('explicitFileTypes') or {}

        def walk(folder, inside, above):
            real = os.path.realpath(folder)
            if real in above:
                print('warning: %s leads back to %s; it is left out' % (folder, real), file=sys.stderr)
                return []
            try:
                names = sorted(name for name in os.listdir(folder) if not name.startswith('.'))
            except OSError:
                return []
            children, languages = [], {}
            for name in names:
                path, relative = os.path.join(folder, name), os.path.join(inside, name)
                is_folder = os.path.isdir(path)
                if is_folder and name.endswith('.lproj'):
                    for file in sorted(os.listdir(path)):
                        if not file.startswith('.'):
                            languages.setdefault(file, []).append((name[:-6], name + '/' + file, os.path.isdir(os.path.join(path, file))))
                    continue
                child = {'guid': identifier(root, relative), 'path': name, 'sourceTree': '<group>'}
                kind = 'folder' if relative in kept_whole else types.get(relative) or filetypes.by_name(name, is_folder)
                if is_folder and os.path.isfile(os.path.join(path, 'Package.swift')):
                    self.packages.append(path)
                    children.append({**child, 'type': 'file', 'fileType': 'wrapper'})
                elif is_folder and kind is None:
                    children.append({**child, 'type': 'group', 'name': name, 'children': walk(path, relative, above | {real})})
                else:
                    children.append({**child, 'type': 'file', 'fileType': kind})
                    files.append((relative, child['guid'], kind))
            # The strings of a storyboard (de.lproj/Main.strings beside Base.lproj/Main.storyboard) belong to its group.
            interfaces = {os.path.splitext(name)[0]: name for name in languages if name.endswith(INTERFACES)}
            for name in list(languages):
                stem, ending = os.path.splitext(name)
                if ending in STRINGS and interfaces.get(stem, name) != name:
                    languages[interfaces[stem]] += languages.pop(name)
            for name, regions in sorted(languages.items()):
                relative = os.path.join('/Localized', inside, name)
                kind = types.get(name) or filetypes.by_name(name, regions[0][2]) or 'folder'
                variants = [{'type': 'file', 'guid': identifier(root, inside, path), 'path': path, 'sourceTree': '<group>', 'regionVariantName': region,
                             'fileType': filetypes.by_name(os.path.basename(path), is_folder) or 'folder'} for region, path, is_folder in regions]
                children.append({'type': 'variantGroup', 'guid': identifier(root, relative), 'name': name, 'sourceTree': '<group>', 'children': variants})
                files.append((relative, identifier(root, relative), kind))
                self.languages[identifier(root, relative)] = [os.path.join(inside, path) for _, path, _ in regions]
            return children
        return {'type': 'group', 'guid': root, 'name': one.get('name') or one.get('path', ''), 'path': one.get('path', ''),
                'sourceTree': one.get('sourceTree', '<group>'), 'children': walk(self.project.path_of(root), '', frozenset())}

    def add_to(self, identity, target, info_files=()):
        """Put the files that belong to the target IDENTITY into the phases of TARGET, swift-build's form of it. INFO_FILES, full paths, are processed and not copied."""
        mine, phases = self.o[identity], {phase['type']: phase for phase in target['buildPhases']}
        by_identity = {phase['guid']: phase for phase in target['buildPhases']}

        def phase(kind):
            if PHASE + kind not in phases:
                phases[PHASE + kind] = {'guid': identity + '-' + kind, 'type': PHASE + kind, 'buildFiles': []}
                target['buildPhases'].append(phases[PHASE + kind])
            return phases[PHASE + kind]
        for root, files in self.files.items():
            member = root in (mine.get('fileSystemSynchronizedGroups') or [])
            changed, routed, facts = set(), {}, {}                                          # facts by the phase that they are said for, None for the target
            for one in (self.o[name] for name in self.o[root].get('exceptions') or [] if name in self.o):
                into = one.get('buildPhase')
                if into in by_identity:
                    routed.setdefault(into, set()).update(one.get('membershipExceptions') or [])
                elif one.get('target') == identity:
                    into = None
                    changed.update(one.get('membershipExceptions') or [])
                else:
                    continue
                for key, kind in (('attributesByRelativePath', 'attributes'), ('additionalCompilerFlagsByRelativePath', 'flags'), ('platformFiltersByRelativePath', 'platforms')):
                    for path, value in (one.get(key) or {}).items():
                        facts.setdefault(into, {}).setdefault(path, {})[kind] = value
                for key, role in (('publicHeaders', 'public'), ('privateHeaders', 'private')):
                    for path in one.get(key) or []:
                        facts.setdefault(into, {}).setdefault(path, {})['role'] = role
            for path, file, kind in files:
                if kind in filetypes.NEVER_IN_THE_PRODUCT:
                    continue
                names = [path, *self.languages.get(file, [])]
                named = {above for name in names for above in with_folders(name)}
                own_list = os.path.normpath(os.path.join(self.project.path_of(root), path)) in info_files
                usual = self.usual_phase(path, kind, mine) if bool(named & changed) != member and not own_list else None
                places = {phase(usual)['guid']: phase(usual)} if usual else {}                              # each phase once
                places.update((into, by_identity[into]) for into, paths in routed.items() if named & paths)
                for into, place in places.items():
                    fact = {**self.facts(facts.get(None, {}), names), **self.facts(facts.get(into, {}), names)}
                    build = {'guid': '-'.join((file, identity, into)), 'fileReference': file}
                    if fact.get('platforms'):
                        build['platformFilters'] = platform_filters({'platformFilters': fact['platforms']})
                    for word, key in (('CodeSignOnCopy', 'codeSignOnCopy'), ('RemoveHeadersOnCopy', 'removeHeadersOnCopy')):
                        if word in fact.get('attributes', []):
                            build[key] = 'true'
                    if fact.get('flags') and kind in filetypes.COMPILED:
                        build['additionalCompilerOptions'] = fact['flags']
                    whom = filetypes.classes(kind, fact.get('attributes', [])) if place['type'] == PHASE + 'sources' else None
                    if whom:
                        build['intentsCodegenVisibility'] = whom
                    if fact.get('role') and place['type'] == PHASE + 'headers':
                        build['headerVisibility'] = fact['role']
                    if place['type'] == PHASE + 'frameworks':
                        if 'Weak' in fact.get('attributes', []):
                            build['shouldLinkWeakly'] = 'true'
                        if filetypes.LINKED.get(kind):
                            self.search(target, filetypes.LINKED[kind], os.path.dirname(os.path.join(self.project.path_of(root), path)))
                    place['buildFiles'].append(build)

    @staticmethod
    def usual_phase(path, kind, target):
        """The phase that a file of KIND belongs in when nobody names one, or None"""
        if kind in filetypes.COMPILED and (not path.startswith('/Localized/') or kind == 'file.intentdefinition'):
            return 'sources'
        if kind in filetypes.HEADERS:
            return 'headers' if any(word in target.get('productType', '') for word in ('framework', 'library')) else None
        return 'frameworks' if kind in filetypes.LINKED else 'resources'

    @staticmethod
    def facts(said, names):
        """What SAID, {path: facts}, has for a file called NAMES. Platforms hold for all that is in a folder."""
        found = {}
        for name in names:
            found = {**said.get(name, {}), **found}
            for above in with_folders(name):
                if said.get(above, {}).get('platforms'):
                    found.setdefault('platforms', said[above]['platforms'])
        return found

    def search(self, target, setting, folder):
        """Add FOLDER to the search paths SETTING of TARGET, as Xcode does for a library in a synchronized folder"""
        path = os.path.normpath(os.path.join('$(PROJECT_DIR)', os.path.relpath(folder, self.project.folder)))
        path = '"%s"' % path if ' ' in path else path
        for config in target['buildConfigurations']:
            now = config['buildSettings'].get(setting, '$(inherited)')
            if path not in now.split() and not (' ' in path and path in now):
                config['buildSettings'][setting] = (now + ' ' + path).strip()
