#!/usr/bin/env -S python3 -I -B
"""Turn an .xcodeproj or an .xcworkspace into the project format of swift-build (PIF, a list of JSON objects).

  project.py PROJECT OUT.json --packages FOLDER --sdk SDK --devroot FOLDER --wanted FILE --products FOLDER [--locked] [--ios VERSION]

FILE names the targets that will be built: {"targets": [{"name", "identity", "project"}], "main": name of the one whose product counts}. build.py says what comes back.

swift-build is the engine inside Xcode, but it reads .xcodeproj files only through Xcode. Both formats name the same things: groups and files, targets, phases,
rules, configurations. So the objects are written out one by one, with their settings and .xcconfig files as they stand; swift-build evaluates them. The
project's Swift packages come from SwiftPM (packages.py). Nothing is written into the project."""
import argparse
import hashlib
import itertools
import json
import os
import plistlib
import re
import shlex
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import case_names
import filetypes
import packages
import pbx
import scripts
import syncgroups
import workspace

KIT = Path(__file__).resolve().parents[1]
APPLICATION = 'com.apple.product-type.application'
TESTS = {'com.apple.product-type.bundle.unit-test': 'unit', 'com.apple.product-type.bundle.ui-testing': 'ui'}
PHASES = {'PBXSourcesBuildPhase': 'sources', 'PBXFrameworksBuildPhase': 'frameworks', 'PBXResourcesBuildPhase': 'resources', 'PBXHeadersBuildPhase': 'headers',
          'PBXCopyFilesBuildPhase': 'copy-files', 'PBXShellScriptBuildPhase': 'shell-script'}
GROUPS = {'PBXGroup': 'group', 'PBXVariantGroup': 'variantGroup', 'XCVersionGroup': 'versionGroup'}
# where a copy phase copies to, by the number and by the name that projects write
SUBFOLDERS = {'0': '<absolute>', '1': '$(WRAPPER_NAME)', '6': '$(EXECUTABLE_FOLDER_PATH)', '7': '$(UNLOCALIZED_RESOURCES_FOLDER_PATH)', '10': '$(FRAMEWORKS_FOLDER_PATH)',
              '11': '$(SHARED_FRAMEWORKS_FOLDER_PATH)', '12': '$(SHARED_SUPPORT_FOLDER_PATH)', '13': '$(PLUGINS_FOLDER_PATH)', '16': '<builtProductsDir>'}
SUBFOLDER_NAMES = {'AbsolutePath': '0', 'None': '0', 'Wrapper': '1', 'Executables': '6', 'Resources': '7', 'Frameworks': '10', 'SharedFrameworks': '11', 'SharedSupport': '12',
                   'PlugIns': '13', 'Product': '16', 'ProductsDirectory': '16'}
PATHS, PATH_LISTS = ('INFOPLIST_FILE', 'CODE_SIGN_ENTITLEMENTS', 'SWIFT_OBJC_BRIDGING_HEADER', 'GCC_PREFIX_HEADER', 'MODULEMAP_FILE'), ('DEVELOPMENT_ASSET_PATHS',)
WRAPPERS = ('.app', '.appex', '.framework', '.bundle', '.xctest')
LANGUAGES = {'sourcecode.swift': 'Swift', 'sourcecode.c.objc': 'Objective-C', 'sourcecode.cpp.objcpp': 'Objective-C-Plus-Plus', 'sourcecode.cpp.cpp': 'C-Plus-Plus', 'sourcecode.c.c': 'C'}
MAC_TOOL = re.compile(r'(?<![\w./-])(?<!-[a-zA-Z] )(?:%s)(?![\w/.-])' % '|'.join(map(re.escape, packages.MAC_TOOLS)))
VARIABLE = re.compile(r'\$\((\w+)\)|\$\{(\w+)\}')
PROJECT_FOLDER = re.compile(r'\$[({](?:SRCROOT|SOURCE_ROOT|PROJECT_DIR)[)}]')
# a script of one command that starts a file: `python3 tools/generate.py "an argument"`
STARTS_A_FILE = re.compile(r'[ \t]*(?:/[^ \t]+/)?(?:python[0-9.]*|ruby|perl|bash|sh)[ \t]+(?P<path>[A-Za-z0-9_./-]+)(?=[ \t\r\n]|$)')
IOS = {'iphoneos', 'iphonesimulator'}


def warn(text):
    print('warning: ' + text, file=sys.stderr)


def flag(value):
    return 'true' if value else 'false'


def pif(kind, contents):
    return {'type': kind, 'signature': '%s@v11_%s' % (kind.upper(), hashlib.sha1(json.dumps(contents, sort_keys=True).encode()).hexdigest()), 'contents': contents}


def in_disk_case(path, root):
    """PATH as it is called on the disk when it differs only in case. A path with a variable, an absolute one and one that leads up stay as they are."""
    if not path or '$' in path or os.path.isabs(path) or '..' in path.split('/') or os.path.exists(os.path.join(root, path)):
        return path
    found = pbx.on_disk(os.path.join(root, path))
    if not found:
        return path
    warn('%s is called %s on this disk; a Mac does not tell them apart' % (path, os.path.relpath(found, root)))
    return os.path.relpath(found, root)


def script_in_disk_case(text, root):
    """A script of one command that starts a file by a name that differs from the disk's only in case. Any other script stays as it is: it can do anything."""
    found = None if any(mark in text.strip() for mark in '\n;|&<>`') else STARTS_A_FILE.match(text)
    if not found or '/' not in found['path'] or found['path'].startswith(('/', '-')):
        return text
    path = in_disk_case(found['path'].removeprefix('./'), root)
    if path == found['path'].removeprefix('./') or not os.path.isfile(os.path.join(root, path)):
        return text
    return text[:found.start('path')] + ('./' if found['path'].startswith('./') else '') + path + text[found.end('path'):]


def xcconfig(path, seen=(), read=None):
    """{setting: text} of an .xcconfig file and those it includes. None when one of them cannot be read. READ, a list, gets the files."""
    if path in seen or not os.path.isfile(path):
        return None
    found = {}
    if read is not None:
        read.append(path)
    for line in Path(path).read_text(errors='replace').splitlines():
        line = line.partition('//')[0].strip()
        include = re.match(r'#include(\?)?\s*"([^"]+)"', line)
        if include:
            more = xcconfig(os.path.join(os.path.dirname(path), include[2]), (*seen, path), read)
            if more is None and not include[1]:
                return None
            found.update(more or {})
        elif re.match(r'\w+(\[[^\]]*\])*\s*=', line):
            name, _, value = line.partition('=')
            found[name.strip()] = value.strip().rstrip(';').strip()
    return found


class Converter:
    def __init__(self, xcodeproj):
        self.p = pbx.Project(xcodeproj)
        self.o = self.p.o
        self.folders = syncgroups.Folders(self.p)
        self.targets = [one for one, _, _, _ in self.p.targets()]
        self.products = {self.o[one]['productReference']: one for one in self.targets if self.o[one].get('productReference')}
        self.left_out = set()
        self.ios = None                                         # the newest iOS that anything may be made for, when the person named one
        self._others = None

    def others(self):
        """The projects that this one refers to, by the identifier of the reference"""
        if self._others is None:
            self._others = {}
            for one in self.p.root.get('projectReferences') or []:
                path = self.p.path_of(one.get('ProjectRef'))
                try:
                    self._others[one.get('ProjectRef')] = Converter(path)
                except pbx.NotAProject as error:
                    warn(str(error))
        return self._others

    def everyone(self):
        """This project and all that it refers to, each once"""
        found, waiting = {}, [self]
        while waiting:
            one = waiting.pop(0)
            if one.p.path not in found:
                found[one.p.path] = one
                waiting += one.others().values()
        return list(found.values())

    # ------------------------------------------------------------ groups and files
    def reference(self, name, region=None):
        one = self.o[name]
        if one['isa'] == 'PBXFileSystemSynchronizedRootGroup':
            return self.folders.group(name)
        made = {'guid': name, 'sourceTree': one.get('sourceTree', '<group>')}
        if one.get('path') is not None:
            made['path'] = self.path_in_disk_case(name, one)
        if one['isa'] == 'PBXFileReference':
            made.update(type='file', fileType=filetypes.of(one), path=made.get('path', one.get('name', '')))
            return {**made, 'regionVariantName': region} if region else made
        if one['isa'] not in GROUPS:
            raise ValueError('a group holds a %s (%s), which these tools do not know' % (one['isa'], name))
        kind = GROUPS[one['isa']]
        children = [child for child in one.get('children') or [] if child in self.o and child not in self.products and self.o[child]['isa'] != 'PBXReferenceProxy']
        made.update(type=kind, name=one.get('name') or one.get('path') or '', children=[self.reference(child, self.o[child].get('name') if kind == 'variantGroup' else None) for child in children])
        return {**made, 'fileType': filetypes.of(one)} if kind == 'versionGroup' else made

    def path_in_disk_case(self, name, one):
        full = self.p.path_of(name)
        if one.get('sourceTree', '<group>') not in ('<group>', 'SOURCE_ROOT') or one['path'] in ('', '.') or os.path.exists(full):
            return one['path']
        found = pbx.on_disk(full)
        if not found:
            return one['path']                                                              # it is missing; swift-build says so when it is needed
        warn('%s is called %s on this disk; a Mac does not tell them apart' % (full, found))
        parts = [part for part in os.path.normpath(one['path']).split('/') if part != '.']
        up = list(itertools.takewhile(lambda part: part == '..', parts))
        return '/'.join(up + (found.split('/')[-(len(parts) - len(up)):] if len(parts) > len(up) else []))

    def tree(self):
        """The main group. Files that a phase uses and no group has are added to it: Xcode takes them from the project's folder."""
        made, known = self.reference(self.p.root['mainGroup']), set()
        waiting = [made]
        while waiting:
            one = waiting.pop()
            known.add(one['guid'])
            waiting += one.get('children', [])
        for one in list(self.o.values()):
            file = one.get('fileRef') if one.get('isa') == 'PBXBuildFile' else None
            if file in self.o and file not in known and file not in self.products and file not in self.p.parent and self.o[file]['isa'] == 'PBXFileReference':
                known.add(file)
                loose = self.reference(file)
                made['children'].append({**loose, 'sourceTree': 'SOURCE_ROOT' if loose['sourceTree'] == '<group>' else loose['sourceTree']})
            # XcodeGen can put a file with settings into a group that no other group holds. The engine would leave it out without a word.
            settings = one.get('baseConfigurationReference') if one.get('isa') == 'XCBuildConfiguration' else None
            if settings in self.o and settings not in known:
                known.add(settings)
                path = self.p.path_of(settings)
                # For a file beside project.yml that group has the name of the project's folder and stands for the folder itself (createIntermediateGroups).
                beside = os.path.join(self.p.folder, os.path.relpath(path, self.p.folder).partition('/')[2])
                path = beside if not os.path.isfile(path) and os.path.isfile(beside) else path
                if not os.path.isfile(path):
                    warn('the settings file %s is not there, and what it sets is missing' % path)
                made['children'].append({**self.reference(settings), 'path': os.path.relpath(path, self.p.folder), 'sourceTree': 'SOURCE_ROOT'})
        return made

    # ------------------------------------------------------------ settings
    def configurations(self, owner, target=None):
        """The configurations of OWNER, which is a target or the project. TARGET: its identifier"""
        made = []
        for name in self.o[owner['buildConfigurationList']]['buildConfigurations']:
            one, settings = self.o[name], {}
            for key, value in (one.get('buildSettings') or {}).items():
                if isinstance(value, list) and all(isinstance(word, str) for word in value):  # swift-build takes a list's elements as whole words; Xcode joins them and reads the words again
                    value = ' '.join(value)
                plain = key.partition('[')[0]
                if plain == 'SDKROOT' and value == 'iphoneos':
                    value = 'iphonesimulator'                   # as `xcodebuild -sdk iphonesimulator`; it is the one SDK here
                if plain in PATHS:
                    value = in_disk_case(value, self.p.folder)
                elif plain in PATH_LISTS and '$' not in value:
                    value = ' '.join('"%s"' % path if re.search(r'\s', path) else path for path in (in_disk_case(word, self.p.folder) for word in shlex.split(value)))
                settings[key] = value
            if self.ios:
                packages.lower(settings, self.ios)
                oldest = self.oldest_ios(target, one['name']) if target else None
                if oldest == '' or packages.newer(oldest, self.ios):            # nobody names one, or a settings file or the project does
                    settings[packages.OLDEST] = self.ios
            config = {'guid': name, 'name': one['name'], 'buildSettings': settings}
            if one.get('baseConfigurationReference'):
                config['baseConfigurationFileReference'] = one['baseConfigurationReference']
            elif one.get('baseConfigurationReferenceAnchor'):   # an .xcconfig in a synchronized folder
                config['baseConfigurationFileReference'] = syncgroups.identifier(one['baseConfigurationReferenceAnchor'], one.get('baseConfigurationReferenceRelativePath', ''))
            made.append(config)
        return made

    def layers(self, target, config):
        """The settings of TARGET in CONFIG, the ones that win first: of the target and of the project, each before its .xcconfig file. A file that cannot be read is None."""
        for owner in (self.o[target], self.p.root):
            configs = [self.o[name] for name in self.o[owner['buildConfigurationList']]['buildConfigurations']]
            one = next((one for one in configs if one['name'] == config), configs[0] if configs else {})
            yield one.get('buildSettings') or {}
            if one.get('baseConfigurationReference'):
                yield xcconfig(self.p.path_of(one['baseConfigurationReference']))
            elif one.get('baseConfigurationReferenceAnchor'):
                yield xcconfig(os.path.join(self.p.path_of(one['baseConfigurationReferenceAnchor']), one.get('baseConfigurationReferenceRelativePath', '')))

    def setting(self, target, name, config='Debug'):
        """The text of one setting where the project says it plainly; None when it does not or when that takes swift-build to find out"""
        for layer in self.layers(target, config):
            if layer is None or any(key.startswith(name + '[') for key in layer):
                return None
            if isinstance(layer.get(name), str) and '$(inherited)' not in layer[name]:
                return layer[name]
        return None

    def oldest_ios(self, target, config='Debug'):
        """The oldest iOS that TARGET is made for, as text: '' where nobody names one, which makes it the SDK's own, in Xcode too; None where it takes swift-build to find out"""
        layers = list(self.layers(target, config))
        if None not in layers and not any(key.partition('[')[0] == packages.OLDEST for layer in layers for key in layer):
            return ''
        said = self.setting(target, packages.OLDEST, config)
        for _ in range(8):                                      # it can stand under a name of the project's own
            own = VARIABLE.fullmatch(said or '')
            said = self.setting(target, own[1] or own[2], config) if own else said
        return said if said and packages.VERSION.fullmatch(said) else None

    def info_files(self, target):
        """The Info.plist files that the settings of TARGET name, as full paths"""
        configs = [self.o[name]['name'] for name in self.o[self.o[target]['buildConfigurationList']]['buildConfigurations']]
        said = [PROJECT_FOLDER.sub('.', text.strip('"')) for text in (self.setting(target, 'INFOPLIST_FILE', config) for config in configs) if text]
        return {os.path.normpath(os.path.join(self.p.folder, in_disk_case(os.path.normpath(text), self.p.folder))) for text in said}

    def product_name(self, target):
        """The file that TARGET makes. The project's reference can still have the name from before PRODUCT_NAME was changed."""
        one = self.o[target]
        path = self.o.get(one.get('productReference'), {}).get('path') or one.get('productName') or one['name']
        text, (stem, ending) = self.setting(target, 'PRODUCT_NAME'), os.path.splitext(path)
        for _ in range(8):
            if text and VARIABLE.search(text):
                text = VARIABLE.sub(lambda found: one['name'] if 'TARGET_NAME' in found.groups() else self.setting(target, found[1] or found[2]) or '$', text)
        return text + ending if ending in WRAPPERS and text and '$' not in text and '/' not in text else path

    def sources(self, target):
        """The files that TARGET compiles, and those in its synchronized folders whether it compiles them or not"""
        one, found = self.o[target], []
        for phase in one.get('buildPhases') or []:
            if self.o.get(phase, {}).get('isa') == 'PBXSourcesBuildPhase':
                found += [self.p.path_of(self.o[build]['fileRef']) for build in self.o[phase].get('files') or [] if self.o.get(build, {}).get('fileRef') in self.o]
        for folder in one.get('fileSystemSynchronizedGroups') or []:
            found += [str(file) for file in sorted(Path(self.p.path_of(folder)).rglob('*')) if file.is_file()]
        return list(dict.fromkeys(found))

    def tested(self, target, config):
        """The name of the application that the tests of TARGET run in or use, or None. Tests inside of an app name its program, UI tests its target."""
        one = self.o[target]
        if TESTS[one['productType']] == 'unit' and self.setting(target, 'TEST_HOST', config) == '':
            return None                                                                 # written down as none
        said = self.setting(target, 'TEST_TARGET_NAME', config)
        for name in one.get('dependencies') or []:
            app = self.o.get(self.o.get(name, {}).get('target'), {})
            if app.get('productType') == APPLICATION and said in (None, app['name']):
                return app['name']
        return said

    # ------------------------------------------------------------ phases and rules
    def script(self, text):
        """A script's text, with the Mac's own programs that this machine does not have called by name: the kit's fronts are on its PATH."""
        def front(found):
            if os.path.exists(found[0]) or text.startswith('#!', text.rfind('\n', 0, found.start()) + 1):
                return found[0]
            return packages.MAC_TOOLS[found[0]]
        return MAC_TOOL.sub(front, text)

    def phase(self, name):
        one = self.o[name]
        if one['isa'] not in PHASES:
            raise ValueError('a target has a %s, which these tools do not know' % one['isa'])
        made = {'guid': name, 'type': syncgroups.PHASE + PHASES[one['isa']], 'buildFiles': []}
        for build in one.get('files') or []:
            file = self.build_file(build) if build in self.o else None
            if file and one['isa'] == 'PBXSourcesBuildPhase' and self.classes(self.o[build]):
                file['intentsCodegenVisibility'] = self.classes(self.o[build])               # for models too
            made['buildFiles'] += [file] if file else []
        after = flag(one.get('runOnlyForDeploymentPostprocessing') == '1')
        if one['isa'] == 'PBXCopyFilesBuildPhase':
            place = str(one.get('dstSubfolderSpec') or SUBFOLDER_NAMES.get(one.get('dstSubfolder', 'AbsolutePath'), ''))
            if place not in SUBFOLDERS:
                raise ValueError('a copy phase copies to %r, which these tools do not know' % (one.get('dstSubfolder') or place))
            made.update(destinationSubfolder=SUBFOLDERS[place], destinationSubpath=one.get('dstPath', ''), runOnlyForDeploymentPostprocessing=after)
        elif one['isa'] == 'PBXShellScriptBuildPhase':
            text, shell = one.get('shellScript', ''), one.get('shellPath') or '/bin/sh'
            if isinstance(text, list):
                if not all(isinstance(line, str) for line in text):
                    raise ValueError('the script "%s" is a list in which not every entry is text' % one.get('name', 'Run Script'))
                text = '\n'.join(text)
            if shell.split()[0] in ('sh', '/bin/sh'):
                shell = ' '.join([str(KIT / 'swb/bin/mac-sh'), *shell.split()[1:]])         # a Mac's sh is bash
            elif not os.path.exists(shell.split()[0]) and shell.startswith('/bin/'):
                warn('%s is not installed here; bash runs the script "%s"' % (shell, one.get('name', 'Run Script')))
                shell = '/bin/bash'
            if os.path.basename(shell.split()[0]) in ('mac-sh', 'bash'):
                text = scripts.for_linux(text, one.get('name', ''))
            made.update(name=one.get('name', 'Run Script'), shellPath=shell, scriptContents=self.script(script_in_disk_case(text, self.p.folder)),
                        originalObjectID=name, inputFilePaths=one.get('inputPaths') or [], outputFilePaths=one.get('outputPaths') or [],
                        inputFileListPaths=one.get('inputFileListPaths') or [], outputFileListPaths=one.get('outputFileListPaths') or [],
                        emitEnvironment=flag(one.get('showEnvVarsInLog', '1') == '1'), alwaysOutOfDate=flag(one.get('alwaysOutOfDate') == '1'), runOnlyForDeploymentPostprocessing=after)
            if one.get('dependencyFile'):
                made.update(dependencyFileFormat='makefile', dependencyFilePaths=[one['dependencyFile']])
        return made

    def build_file(self, name):
        """One file of a phase. None for what is not there any more, as Xcode takes it, and for what was left out."""
        one, settings = self.o[name], self.o[name].get('settings') or {}
        made, attributes, file = {'guid': name}, settings.get('ATTRIBUTES') or [], one.get('fileRef')
        if syncgroups.platform_filters(one):
            made['platformFilters'] = syncgroups.platform_filters(one)
        if file is None and one.get('productRef') in self.o:
            product = self.o[one['productRef']].get('productName', '')
            if product.startswith('plugin:'):
                return None
            made['targetReference'] = '@package:' + product                                 # packages.py knows the target
        elif file in self.products:
            made['targetReference'] = self.products[file]
        elif file in self.o and self.o[file]['isa'] == 'PBXReferenceProxy':
            made['targetReference'] = self.product_of_another(self.o[file].get('remoteRef'))
        elif file in self.o:
            made['fileReference'] = file
        else:
            return None
        if made.get('targetReference', '') is None or made.get('targetReference') in self.left_out:
            return None
        for word, key, value in (('CodeSignOnCopy', 'codeSignOnCopy', 'true'), ('RemoveHeadersOnCopy', 'removeHeadersOnCopy', 'true'), ('Weak', 'shouldLinkWeakly', 'true'),
                                 ('Private', 'headerVisibility', 'private'), ('Public', 'headerVisibility', 'public')):
            if word in attributes:
                made[key] = value
        if settings.get('COMPILER_FLAGS'):
            made['additionalCompilerOptions'] = settings['COMPILER_FLAGS']
        return made

    def classes(self, build):
        """filetypes.classes for one file of a phase, which can stand for the same file in several languages"""
        file = self.o.get(build.get('fileRef'), {})
        kinds = [filetypes.of(one) for one in (file, *(self.o.get(each, {}) for each in file.get('children') or [])) if one.get('isa') == 'PBXFileReference']
        attributes = (build.get('settings') or {}).get('ATTRIBUTES') or []
        return next((found for found in (filetypes.classes(kind, attributes) for kind in kinds) if found), None)

    def product_of_another(self, proxy):
        """The target in another project whose product PROXY stands for"""
        one = self.o.get(proxy, {})
        other = self.others().get(one.get('containerPortal'))
        return other and other.products.get(one.get('remoteGlobalIDString'))

    def rule(self, name):
        one = self.o[name]
        made = {'guid': name, 'name': one.get('name', ''), 'fileTypeIdentifier': one['fileType'], 'compilerSpecificationIdentifier': one['compilerSpec']}
        if one['fileType'] == 'pattern.proxy':
            made['filePatterns'] = one['filePatterns']
        if one['compilerSpec'] == 'com.apple.compilers.proxy.script':
            made.update(scriptContents=self.script(one.get('script', '')), inputFilePaths=one.get('inputFiles') or [], inputFileListPaths=one.get('inputFileListPaths') or [],
                        outputFilePaths=one.get('outputFiles') or [], outputFileListPaths=one.get('outputFileListPaths') or [], runOncePerArchitecture=flag(one.get('runOncePerArchitecture') != '0'))
            if one.get('outputFilesCompilerFlags') is not None:
                made['outputFilesCompilerFlags'] = [shlex.split(flags) for flags in one['outputFilesCompilerFlags']]
            if one.get('dependencyFile'):
                made.update(dependencyFileFormat='makefile', dependencyFilePaths=[one['dependencyFile']])
        return made

    # ------------------------------------------------------------ targets
    def platform(self, target, config='Debug'):
        """'ios', or the name of the other platform that TARGET is for and that has no SDK here. What is not said plainly counts as iOS."""
        root, supported = self.setting(target, 'SDKROOT', config), (self.setting(target, 'SUPPORTED_PLATFORMS', config) or '').split()
        if supported and '$' not in ''.join(supported):
            return 'ios' if IOS & set(supported) else supported[0]
        return root if root in ('watchos', 'macosx', 'appletvos', 'xros') else 'ios'

    def leave_out_other_platforms(self):
        """A watch app or a tool for the Mac inside of an iOS project cannot be built here, and the app does not need it to run."""
        for one in self.everyone():
            for target in one.targets:
                platform = one.platform(target)
                if platform != 'ios':
                    self.left_out.add(target)
        for one in self.everyone():
            one.left_out = self.left_out

    def dependencies(self, one, name):
        for dependency in (self.o[each] for each in one.get('dependencies') or [] if each in self.o):
            proxy = self.o.get(dependency.get('targetProxy'), {})
            target = dependency.get('target') or (proxy.get('remoteGlobalIDString') if proxy.get('containerPortal') != self.p.id else None)
            if target in self.left_out:
                warn('%s is built without %s, which is for another platform (there is only the SDK of iOS here)' % (name, dependency.get('name') or proxy.get('remoteInfo') or self.o.get(target, {}).get('name')))
            elif target:
                filters = syncgroups.platform_filters(dependency)
                yield {'guid': target, 'name': dependency.get('name') or proxy.get('remoteInfo', ''), **({'platformFilters': filters} if filters else {})}

    def target(self, name):
        one = self.o[name]
        made = {'guid': name, 'name': one['name'], 'dependencies': list(self.dependencies(one, one['name'])), 'customTasks': [], 'buildConfigurations': self.configurations(one, name)}
        if one['isa'] == 'PBXLegacyTarget':
            return {**made, 'type': 'external', 'toolPath': one.get('buildToolPath', '/usr/bin/make'), 'arguments': one.get('buildArgumentsString', '$(ACTION)'),
                    'workingDirectory': one.get('buildWorkingDirectory', '$(PROJECT_DIR)'), 'passBuildSettingsInEnvironment': flag(one.get('passBuildSettingsInEnvironment', '1') == '1')}
        phases = [self.phase(phase) for phase in one.get('buildPhases') or [] if phase in self.o]
        if one['isa'] == 'PBXAggregateTarget':
            return {**made, 'type': 'aggregate', 'buildRules': [], 'buildPhases': phases}
        if one['isa'] != 'PBXNativeTarget':
            raise ValueError('the target %s is a %s, which these tools do not know' % (one['name'], one['isa']))
        made.update(type='standard', productTypeIdentifier=one['productType'], buildPhases=phases, buildRules=[self.rule(rule) for rule in one.get('buildRules') or [] if rule in self.o],
                    productReference={'type': 'file', 'guid': 'PRODUCTREF-' + name, 'name': self.product_name(name)})
        self.folders.add_to(name, made, self.info_files(name))
        types = {file: kind for files in self.folders.files.values() for _, file, kind in files}
        used = [types.get(file.get('fileReference')) or filetypes.of(self.o.get(file.get('fileReference'), {})) for phase in made['buildPhases'] if phase['type'].endswith('.sources')
                for file in phase['buildFiles']]
        languages = [LANGUAGES[kind] for kind in used if kind in LANGUAGES]
        if languages:
            made['predominantSourceCodeLanguage'] = 'Xcode.SourceCodeLanguage.' + max(dict.fromkeys(languages), key=languages.count)
        return made

    def add_packages(self, made, products):
        """Name the targets of the packages' products, {name: identifier}, in this project's targets. A product that a target only depends on is linked too, as Xcode does:
        CocoaPods writes no more than that."""
        for target in made:
            one = self.o[target['guid']]
            uses = list(one.get('packageProductDependencies') or [])
            uses += [self.o[each]['productRef'] for each in one.get('dependencies') or [] if self.o.get(each, {}).get('productRef')]
            build_files = [self.o.get(build, {}) for phase in one.get('buildPhases') or [] for build in self.o.get(phase, {}).get('files') or []]
            uses += [build['productRef'] for build in build_files if build.get('productRef')]
            for use in dict.fromkeys(uses):
                name = self.o.get(use, {}).get('productName', '')
                if name in products:
                    filters = [syncgroups.platform_filters(build) for build in build_files if build.get('productRef') == use]
                    target['dependencies'].append({'guid': products[name], 'name': name, **({'platformFilters': sum(filters, [])} if filters and all(filters) else {})})
                elif name.startswith('plugin:'):
                    warn('the build plugin %s of the target %s does not run here' % (name.partition(':')[2], target['name']))
                elif name:
                    warn('%s uses the package product %s, which no package has' % (target['name'], name))
            unlinked = [self.o[use]['productName'] for use in one.get('packageProductDependencies') or [] if use in self.o and not any(build.get('productRef') == use for build in build_files)]
            unlinked = [name for name in dict.fromkeys(unlinked) if name in products] if one['isa'] == 'PBXNativeTarget' else []
            if unlinked:
                link = next((phase for phase in target['buildPhases'] if phase['type'].endswith('.frameworks')), None)
                if link is None:
                    link = {'guid': target['guid'] + '-LINK', 'type': syncgroups.PHASE + 'frameworks', 'buildFiles': []}
                    target['buildPhases'].append(link)
                # Xcode puts the objects into a static library in the other order.
                link['buildFiles'] += [{'guid': '%s-LINK-%s' % (target['guid'], name), 'targetReference': products[name]} for name in reversed(unlinked)]
            for phase in target.get('buildPhases', []):
                for build in phase['buildFiles']:
                    if build.get('targetReference', '').startswith('@package:'):
                        build['targetReference'] = products.get(build['targetReference'][9:])
                phase['buildFiles'] = [build for build in phase['buildFiles'] if build.get('targetReference', True)]

    def objects(self, tree, products, known=None):
        """This project as swift-build's objects, the project itself first. KNOWN: the identifiers of the projects before it (workspace.apart)."""
        root = self.p.root
        targets = [self.target(name) for name in self.targets if name not in self.left_out]
        self.add_packages(targets, products)
        whole = {
            'guid': self.p.id, 'path': self.p.path, 'projectDirectory': self.p.folder, 'projectName': os.path.splitext(os.path.basename(self.p.path))[0], 'projectIsPackage': 'false',
            'groupTree': tree, 'buildConfigurations': self.configurations(root),
            'defaultConfigurationName': self.o[root['buildConfigurationList']].get('defaultConfigurationName', 'Release'), 'developmentRegion': root.get('developmentRegion', 'en'),
            'knownRegions': root.get('knownRegions') or [], 'classPrefix': (root.get('attributes') or {}).get('CLASSPREFIX', '')}
        whole, *targets = workspace.apart([whole, *targets], self.p.path, {} if known is None else known)
        made = [pif('target', target) for target in targets]
        return [pif('project', {**whole, 'targets': [one['signature'] for one in made]}), *made]


def opened(path):
    """The projects that PATH is or lists, each as a Converter"""
    return [Converter(one) for one in (workspace.projects(path) if path.endswith('.xcworkspace') else [path])]


def applications(path, config='Debug'):
    """The names of the applications for iOS in a project or a workspace"""
    return [name for one in opened(path) for target, name, product, _ in one.p.targets() if product == APPLICATION and one.platform(target, config) == 'ios']


def about(path, target):
    """What is known of TARGET before it is built: ({configuration: the oldest iOS that it is made for, see oldest_ios}, the configurations in which the schemes in the repository
    start it)"""
    projects, oldest, started = opened(path), {}, []
    for one, identifier in ((one, identifier) for one in projects for identifier, name, _, _ in one.p.targets() if name == target):
        for each in one.o[one.o[identifier]['buildConfigurationList']]['buildConfigurations']:
            name = one.o[each]['name']
            oldest[name] = one.oldest_ios(identifier, name)
        break
    for folder in dict.fromkeys([path, *(one.p.path for one in projects)]):
        for scheme in sorted(Path(folder, 'xcshareddata/xcschemes').glob('*.xcscheme')):
            try:
                action = ElementTree.parse(scheme).getroot().find('LaunchAction')
            except ElementTree.ParseError:
                continue
            if action is not None and any(one.get('BlueprintName') == target for one in action.iter('BuildableReference')):
                started.append(action.get('buildConfiguration'))
    return oldest, [one for one in dict.fromkeys(started) if one in oldest]


def launch_page(path, target, config):
    """(the project's file, the storyboard's name, the Info.plist) when a storyboard for the launch page is the only interface file that TARGET takes, and the project says so in
    the ordinary way; else None"""
    for one, identifier in ((one, identifier) for one in opened(path) for identifier, name, _, _ in one.p.targets() if name == target):
        used = [one.o.get(one.o.get(build, {}).get('fileRef'), {}) for phase in one.o[identifier].get('buildPhases') or [] for build in one.o.get(phase, {}).get('files') or []]
        names = [os.path.basename(file.get('name') or file.get('path') or '') for file in used]
        names = [name for name in names if name.endswith(syncgroups.INTERFACES[:2])]
        info = PROJECT_FOLDER.sub('.', (one.setting(identifier, 'INFOPLIST_FILE', config) or '').strip('"'))
        info = os.path.normpath(os.path.join(one.p.folder, info))
        try:
            said = plistlib.loads(Path(info).read_bytes())
        except (OSError, ValueError):
            return None
        file = os.path.join(one.p.path, 'project.pbxproj')
        ours = len(names) == 1 and names[0] == '%s.storyboard' % said.get('UILaunchStoryboardName') and 'UILaunchScreen' not in said
        return (file, names[0], info) if ours and os.path.isfile(file) and '/* %s in Resources */' % names[0] in Path(file).read_text(errors='replace') else None
    return None


def tests(path, config='Debug'):
    """The test targets for iOS in a project or a workspace: {name, kind ('unit' or 'ui'), product, app, sources, project}"""
    return [{'name': name, 'kind': TESTS[product], 'product': one.product_name(target), 'app': one.tested(target, config), 'sources': one.sources(target), 'project': one.p.path}
            for one in opened(path) for target, name, product, _ in one.p.targets() if product in TESTS and one.platform(target, config) == 'ios'
            and '/Contents/MacOS/' not in (one.setting(target, 'TEST_HOST', config) or '')]                   # inside of a Mac's app, in a project that says no platform


def package_tests(path):
    """{test target: folder} of the Swift packages that belong to a project or a workspace itself, by the text of their manifests"""
    folders, found = workspace.packages(path) if path.endswith('.xcworkspace') else [], {}
    for one in opened(path):
        folders += [os.path.join(one.p.folder, each['relativePath']) for each in one.o.values() if each.get('isa') == 'XCLocalSwiftPackageReference']
        folders += [one.p.path_of(name) for name, each in one.o.items() if each.get('isa') == 'PBXFileReference']
        for name in (name for name, each in one.o.items() if each.get('isa') == 'PBXFileSystemSynchronizedRootGroup'):          # a folder of packages can be one of these
            for folder, below, files in os.walk(one.p.path_of(name)):
                folders += [folder] if 'Package.swift' in files else []
                below[:] = [] if 'Package.swift' in files else sorted(each for each in below if not each.startswith('.'))
    for folder in dict.fromkeys(map(os.path.realpath, folders)):
        file = Path(folder, 'Package.swift')
        for name in re.findall(r'\.testTarget\(\s*name:\s*"([^"]+)"', file.read_text(errors='replace') if file.is_file() else ''):
            found.setdefault(name, Path(folder))
    return found


def alone(path, identity, name, ios=None):
    """(the project PATH with one of its targets as swift-build's objects, the target's identifier). The target has its settings, and neither phases nor anything it needs."""
    one = Converter(path)
    one.ios = ios
    target = identity if identity in one.targets else next((each for each in one.targets if one.o[each]['name'] == name), None)
    if target is None:
        raise ValueError('%s has no target %s' % (os.path.basename(path), name))
    one.targets, one.o[target] = [target], {key: value for key, value in one.o[target].items() if key not in ('dependencies', 'buildPhases', 'buildRules', 'packageProductDependencies', 'fileSystemSynchronizedGroups')}
    objects = one.objects(one.tree(), {})
    return [pif('workspace', {'guid': 'WORKSPACE-' + one.p.id, 'name': os.path.basename(path), 'path': path + '/project.xcworkspace', 'projects': [objects[0]['signature']]}), *objects], target


def selected(objects, products, wanted):
    """(swift-build's targets for WANTED in its order, the names of those that are for another platform). A project that lies in several of a workspace's folders gives its targets
    names of their own (workspace.apart), so the target is looked for in the project that WANTED names."""
    owners = {signature: os.path.realpath(one['contents']['path']) for one in objects if one['type'] == 'project' and one['contents'].get('projectIsPackage') != 'true' for signature in one['contents']['targets']}
    targets, left, found = [one for one in objects if one['type'] == 'target'], [], []
    for one in wanted:
        project = os.path.realpath(one['project']) if one['project'] else None
        mine = [each['contents'] for each in targets if each['signature'] in owners and (project is None or owners[each['signature']] == project)]
        same = [each for each in mine if one['identity'] and (each['guid'] == one['identity'] or each['guid'].startswith(one['identity'] + '-'))] or [each for each in mine if each['name'] == one['name']]
        if not same and project is None:                        # a package's: its product, or one of its targets
            same = [each['contents'] for each in targets if each['contents']['guid'] == products.get(one['name'])] or [each['contents'] for each in targets if each['signature'] not in owners and each['contents']['name'] == one['name']]
        if not same:
            left.append(one['name'])
        elif same[0]['guid'] not in [each['guid'] for each in found]:
            found.append(same[0])
    return found, left


def convert(path, work, sdk, devroot, locked=False, ios=None):
    listed = opened(path)
    for one in listed:
        one.leave_out_other_platforms()
    projects = list({each.p.path: each for one in listed for each in one.everyone()}.values())
    left_out = set().union(*(one.left_out for one in projects))
    for one in projects:
        one.left_out, one.ios = left_out, ios
    trees = [one.tree() for one in projects]                    # first: a synchronized folder can hold a package
    lock, known = packages.lock_file(listed[0]), {}
    if path.endswith('.xcworkspace'):
        listed[0].folders.packages += workspace.packages(path)
        own = Path(path, workspace.LOCK)
        lock = own.read_bytes() if own.is_file() else lock
    package_objects, products = packages.resolve(projects, work, sdk, devroot, lock, locked=locked)
    package_objects = packages.for_ios(package_objects, ios) if ios else package_objects
    objects = [one for project, tree in zip(projects, trees) for one in project.objects(tree, products, known)] + package_objects
    whole = pif('workspace', {'guid': 'WORKSPACE-' + listed[0].p.id, 'name': os.path.basename(path), 'path': path if path.endswith('.xcworkspace') else path + '/project.xcworkspace',
                              'projects': [one['signature'] for one in objects if one['type'] == 'project']})
    return [whole, *objects], products


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('project')
    parser.add_argument('out')
    for name in ('--packages', '--sdk', '--devroot', '--wanted', '--products'):
        parser.add_argument(name, required=True)
    parser.add_argument('--ios')
    parser.add_argument('--locked', action='store_true')
    given = parser.parse_args()
    objects, products = convert(given.project, given.packages, given.sdk, given.devroot, given.locked, given.ios)
    asked = json.loads(Path(given.wanted).read_text())
    targets, left = selected(objects, products, asked['targets'])
    at = next((number for number, one in enumerate(targets) if one['name'] == asked['main']), None)
    if not targets and asked['targets']:
        raise ValueError('%s has no target %s for iOS' % (os.path.basename(given.project), asked['main'] or ', '.join(left)))
    if left:
        warn('left out, for another platform: %s' % ', '.join(left))
    case_names.prepare(objects, given.sdk, Path(given.out).with_name('case-names'), given.products)
    Path(given.out).write_text(json.dumps(objects, indent=1))
    Path(given.out).with_name('product.json').write_text(json.dumps({
        'name': '' if at is None else targets[at].get('productReference', {}).get('name', ''), 'targets': [one['guid'] for one in targets], 'names': [one['name'] for one in targets], 'left': left, 'before': at or 0}))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, packages.Failed) as failure:
        sys.exit('error: %s' % failure)
