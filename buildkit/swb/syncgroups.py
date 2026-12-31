"""Synchronized folders (Xcode 16 and later): the project names a folder, and every file in it belongs to the targets that name the folder too.

swift-build knows only groups and files, so the folder is read here and written out as both. The project's exceptions change which files a target gets:
  PBXFileSystemSynchronizedBuildFileExceptionSet                 for a target that has the folder: files it does not get; for another one: files it gets.
                                                                 Compiler flags, platforms and header visibility of single files stand here too.
  PBXFileSystemSynchronizedGroupBuildPhaseMembershipExceptionSet files that go into one named phase and not into the usual one.
A file in a language folder (de.lproj/Info.strings) is called /Localized/Info.strings in these lists."""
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


class Folders:
    """The synchronized folders of one project"""
    def __init__(self, project):
        self.project, self.o = project, project.o
        self.files = {}                 # folder: [(path in it, identifier, type)]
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
            changed, routed, facts = set(), {}, {}
            for one in (self.o[name] for name in self.o[root].get('exceptions') or [] if name in self.o):
                paths = one.get('membershipExceptions') or []
                if one.get('buildPhase') in by_identity:
                    routed.update(dict.fromkeys(paths, one['buildPhase']))
                elif one.get('target') == identity:
                    changed.update(paths)
                if one.get('buildPhase') in by_identity or one.get('target') == identity:
                    for key, kind in (('attributesByRelativePath', 'attributes'), ('additionalCompilerFlagsByRelativePath', 'flags'), ('platformFiltersByRelativePath', 'platforms')):
                        for path, value in (one.get(key) or {}).items():
                            facts.setdefault(path, {})[kind] = value
                    for key, role in (('publicHeaders', 'public'), ('privateHeaders', 'private')):
                        for path in one.get(key) or []:
                            facts.setdefault(path, {})['role'] = role
            for path, file, kind in files:
                if not ((path not in changed) if member else (path in changed)) and path not in routed or kind in filetypes.NEVER_IN_THE_PRODUCT:
                    continue
                if path not in routed and os.path.normpath(os.path.join(self.project.path_of(root), path)) in info_files:
                    continue
                fact, build = facts.get(path, {}), {'guid': file + '-' + identity, 'fileReference': file}
                above = path
                while above and 'platformFilters' not in build:                             # said for the file, or for a folder it is in
                    if facts.get(above, {}).get('platforms'):
                        build['platformFilters'] = platform_filters({'platformFilters': facts[above]['platforms']})
                    above = os.path.dirname(above) if above != os.path.dirname(above) else ''
                if 'CodeSignOnCopy' in fact.get('attributes', []):
                    build['codeSignOnCopy'] = 'true'
                if 'RemoveHeadersOnCopy' in fact.get('attributes', []):
                    build['removeHeadersOnCopy'] = 'true'
                if fact.get('flags') and kind in filetypes.COMPILED:
                    build['additionalCompilerOptions'] = fact['flags']
                if path in routed:
                    by_identity[routed[path]]['buildFiles'].append(build)
                elif kind in filetypes.COMPILED and (not path.startswith('/Localized/') or kind == 'file.intentdefinition'):
                    whom = filetypes.classes(kind, fact.get('attributes', []))
                    phase('sources')['buildFiles'].append({**build, **({'intentsCodegenVisibility': whom} if whom else {})})
                elif kind in filetypes.HEADERS:
                    if 'framework' in mine.get('productType', '') or 'library' in mine.get('productType', ''):
                        phase('headers')['buildFiles'].append({**build, **({'headerVisibility': fact['role']} if fact.get('role') else {})})
                elif kind in filetypes.LINKED:
                    phase('frameworks')['buildFiles'].append({**build, **({'shouldLinkWeakly': 'true'} if 'Weak' in fact.get('attributes', []) else {})})
                    if filetypes.LINKED[kind]:
                        self.search(target, filetypes.LINKED[kind], os.path.dirname(os.path.join(self.project.path_of(root), path)))
                else:
                    phase('resources')['buildFiles'].append(build)

    def search(self, target, setting, folder):
        """Add FOLDER to the search paths SETTING of TARGET, as Xcode does for a library in a synchronized folder"""
        path = os.path.normpath(os.path.join('$(PROJECT_DIR)', os.path.relpath(folder, self.project.folder)))
        path = '"%s"' % path if ' ' in path else path
        for config in target['buildConfigurations']:
            now = config['buildSettings'].get(setting, '$(inherited)')
            if path not in now.split() and not (' ' in path and path in now):
                config['buildSettings'][setting] = (now + ' ' + path).strip()
