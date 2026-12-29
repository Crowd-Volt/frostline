"""Reads project.xcproj, the file in which Xcode 27 can keep a project instead of project.pbxproj.

convert() gives the same objects that project.pbxproj has, as pbx.parse() gives them, so everything behind it sees an ordinary project. Nothing is written.

The file is a tree of JSON, with the freedoms of JSON5 that a person uses: comments, a comma before a closing bracket, names without quotes. What a thing belongs to stands with the
thing: a file names the build phases that it is in ("App/compile-sources", "App/copy/Embed Frameworks", or an object that says more), a synchronized folder names targets. A file is
named by what Xcode's navigator shows, the names of the groups and the last name of the file, joined by a slash; or by "id:" and its identifier, where that name is not the only one
of its kind; or by the list of these names, where one of them holds a slash itself ({"name": "a/b"}). A path counts from its group, unless it begins with <PROJECT>/, <PRODUCTS>/,
<SDK>/, <DEVELOPER>/, <USER:SETTING>/ or /. A build setting KEY[config=Debug] is for that configuration alone, and a plain KEY beside it goes before it.

The words and their meaning are those of Apple's own library for the format, https://github.com/apple/xcode-project-format, commit 0a7242a2 (Apache-2.0); no code of it is here. What
comes out was compared with what `xcodebuild -convert-project` of Xcode 27.3 wrote of projects of ours. The first version was a translation, changed since, of
tools/launcher/core/src/dev/xcproj.rs of x86sim, https://github.com/x86sim/x86sim, commit 462c0f7f.
Copyright (C) 2025-2026 the x86Sim authors
SPDX-License-Identifier: GPL-3.0-or-later"""
import fnmatch
import hashlib
import json
import re
import sys

FILE = 'project.xcproj'
MAX_BYTES = 16 << 20
MAX_DEPTH = 64

# ---------------------------------------------------------------- the text
TOKEN = re.compile(r'''\s+ | (?P<comment> //[^\n\r]* | /\*.*?\*/) | "[^"\\]*(?:\\.[^"\\]*)*" | (?P<single> '[^'\\]*(?:\\.[^'\\]*)*') | (?P<sign> [][{}:,]) | (?P<bare> [^][{}:,"'/\s]+)''', re.S | re.X)


def json_load(text):
    """The value of TEXT, JSON with comments, commas before a closing bracket, names without quotes and strings in single ones"""
    out, last, at = [], None, 0                                       # LAST: the place in OUT of the last thing that is neither space nor comment
    while at < len(text):
        found = TOKEN.match(text, at)
        if found is None:
            raise ValueError('line %d: %r begins nothing that JSON has' % (text.count('\n', 0, at) + 1, text[at:at + 20]))
        at, said, kind = found.end(), found[0], found.lastgroup
        if kind == 'comment' or kind is None and said[0] != '"':
            out.append('\n' * said.count('\n') or ' ')                # the lines keep their numbers
            continue
        if kind == 'single':
            said = '"%s"' % re.sub(r'\\.|"', lambda one: {"\\'": "'", '"': '\\"'}.get(one[0], one[0]), said[1:-1], flags=re.S)
        elif kind == 'sign' and last is not None:
            if said == ':' and out[last][0] not in '"[]{}:,':
                out[last] = json.dumps(out[last])
            elif said in ']}' and out[last] == ',':
                out[last] = ' '
        last = len(out)
        out.append(said)

    def constant(name):
        raise ValueError('%s is not JSON' % name)
    try:
        return json.loads(''.join(out), parse_constant=constant)
    except RecursionError:
        raise ValueError('JSON nested too deeply') from None


# ---------------------------------------------------------------- the words
def texts(value):
    return isinstance(value, list) and all(isinstance(one, str) for one in value)


def name_path(value):
    """Whether VALUE names something in the tree: 'a/b', 'id:...', or the list of the names"""
    return isinstance(value, str) or isinstance(value, list) and all(isinstance(one, str) or isinstance(one, dict) and set(one) == {'name'} and isinstance(one['name'], str) for one in value)


# What the value of a word can be. Another kind is a mistake and not nothing: a build without the script of a phase would look like a good one.
VALUES = {'text': lambda value: isinstance(value, str), 'flag': lambda value: isinstance(value, bool), 'texts': texts, 'list': lambda value: isinstance(value, list), 'map': lambda value: isinstance(value, dict),
          'script': lambda value: isinstance(value, str) or texts(value), 'name': name_path, 'name or none': lambda value: value is None or name_path(value),
          'file': lambda value: name_path(value) or isinstance(value, dict) and set(value) == {'anchor', 'relative-path'} and all(map(name_path, value.values())),
          'code': lambda value: isinstance(value, str) or isinstance(value, int) and not isinstance(value, bool)}
# The words of each object of the file, by the kind of their values. Another word is said, because the build does without it.
MEMBER = {'texts': 'platforms asset-tags', 'text': 'arguments'}
ATTRIBUTES = {'text': 'header-role mach-interface-generation code-generation code-generation-visibility header-preservation', 'flag': 'is-weak code-sign-on-copy decompress'}
PRODUCT = {'text': 'id package product-name product-type'}
WORDS = {
    'the project': {'texts': 'required-capabilities', 'text': 'id root-group-debug-id configuration-list-debug-id organization class-prefix default-configuration last-upgrade last-swift-update last-swift-migration',
                    'flag': 'build-independent-targets-in-parallel', 'list': 'configurations imported-products packages files targets', 'map': 'localizations build-settings', 'name or none': 'products-group'},
    'the languages': {'text': 'development', 'texts': 'supported'},
    'a file': {'text': 'path name id kind type signature line-ending', 'code': 'encoding', 'flag': 'index', 'list': 'children membership-exceptions target-membership', 'name': 'current-version', 'map': 'file-types',
               'texts': 'opaque-folders'},
    'a target': {'text': 'name id kind product-type full-product-type last-swift-update last-swift-migration legacy-provisioning-style legacy-team-id test-host-target configuration-list-debug-id build-tool-path '
                         'build-tool-arguments build-tool-working-directory', 'name': 'product', 'flag': 'pass-build-settings-in-environment',
                 'list': 'dependencies build-phases build-rules package-product-members specialized-configurations', 'map': 'build-settings'},
    'a build phase': {'text': 'kind name id scope relative-path bundle-base-path dependency-file shell context-name', 'flag': 'run-on-every-build log-environment-variables is-shared-context', 'script': 'script',
                      'texts': 'input-paths input-file-list-paths output-paths output-file-list-paths'},
    'a configuration': {'text': 'id name', 'file': 'file'},
    'a package': {'text': 'kind path repository', 'map': 'version', 'texts': 'traits'},
    'a member': {**MEMBER, 'text': 'id ' + MEMBER['text'] + ' ' + ATTRIBUTES['text'], 'flag': ATTRIBUTES['flag'], 'name': 'build-phase'},
    'the attributes': ATTRIBUTES,
    'an exception set': {'text': 'target', 'name': 'build-phase', 'texts': 'inclusions exclusions private-headers public-headers', 'map': 'attributes compiler-flags platforms asset-tags'},
    'a package product': {**PRODUCT, 'map': 'build-phase'},
    'a dependency': {'text': PRODUCT['text'] + ' kind target target-id', 'name': 'project', 'texts': 'platforms'},
    'a product of another project': {'text': 'name path target product-id type', 'name': 'project', 'list': 'target-membership'},
    'a build rule': {'text': 'name id processor file-type file-patterns dependency-file', 'texts': 'input-files input-file-lists output-files output-file-lists output-files-compiler-flags', 'script': 'script',
                     'flag': 'run-once-per-architecture'},
}
WORDS = {what: {word: kind for kind, words in kinds.items() for word in words.split()} for what, kinds in WORDS.items()}

NODES = {'file-reference': 'PBXFileReference', 'group': 'PBXGroup', 'folder': 'PBXFileSystemSynchronizedRootGroup', 'variant-group': 'PBXVariantGroup', 'version-group': 'XCVersionGroup'}
PHASES = {'compile-sources': 'PBXSourcesBuildPhase', 'frameworks': 'PBXFrameworksBuildPhase', 'resources': 'PBXResourcesBuildPhase', 'headers': 'PBXHeadersBuildPhase', 'copy': 'PBXCopyFilesBuildPhase',
          'script': 'PBXShellScriptBuildPhase', 'apple-script': 'PBXAppleScriptBuildPhase', 'java-archive': 'PBXJavaArchiveBuildPhase', 'rez': 'PBXRezBuildPhase'}
TARGETS = {'native': 'PBXNativeTarget', 'aggregate': 'PBXAggregateTarget', 'external-build-system': 'PBXLegacyTarget'}
# where a copy phase copies to (bundle-base-path), and its dstSubfolder in project.pbxproj
SUBFOLDERS = {
    'root': 'Wrapper', 'frameworks-directory': 'Frameworks', 'plugins-directory': 'PlugIns', 'build-products-directory': 'Product', 'resources-directory': 'Resources', 'executables-directory': 'Executables',
    'shared-frameworks-directory': 'SharedFrameworks', 'shared-support-directory': 'SharedSupport', 'java-directory': 'Java', 'contents-directory': 'Contents', 'headers-directory': 'Headers',
    'private-headers-directory': 'PrivateHeaders', 'apple-scripts-directory': 'AppleScripts', 'main-executable-file': 'MainExecutable', 'shallow-main-executable-file': 'MainExecutable_Shallow',
    'package-info-file': 'PkgInfo', 'info-plist-file': 'InfoPlist'}
ENCODINGS = {'utf8': '4', 'ascii': '1', 'iso-latin-1': '5', 'utf16': '10', 'macos-roman': '30'}
SCOPES = {'always': '0', 'install': '1'}
BASES = {'PROJECT': 'SOURCE_ROOT', 'PRODUCTS': 'BUILT_PRODUCTS_DIR', 'SDK': 'SDKROOT', 'DEVELOPER': 'DEVELOPER_DIR'}
# what the attributes of a file in a build phase are in project.pbxproj
TOKENS = {'code-sign-on-copy': {True: ['CodeSignOnCopy'], False: []}, 'header-preservation': {'keep': [], 'remove-on-copy': ['RemoveHeadersOnCopy']}, 'header-role': {'public': ['Public'], 'private': ['Private']},
          'is-weak': {True: ['Weak'], False: []}, 'mach-interface-generation': {'client': ['Client'], 'server': ['Server'], 'both': ['Client', 'Server']}, 'decompress': {True: ['Decompress'], False: []},
          'code-generation': {'default': [], 'skip': ['no_codegen']}, 'code-generation-visibility': {'public': ['public_codegen'], 'private': ['private_codegen'], 'project': ['project_codegen']}}
# the version rules of a package, in the order in which the format looks for them
VERSIONS = (('revision', 'revision', 'revision'), ('branch', 'branch', 'branch'), ('version', 'exactVersion', 'version'), ('up-to-next-minor-version', 'upToNextMinorVersion', 'minimumVersion'),
            ('up-to-next-major-version', 'upToNextMajorVersion', 'minimumVersion'))


def shown(value):
    """VALUE of the file, short, for a sentence"""
    text = json.dumps(value, separators=(',', ':'), ensure_ascii=False)
    return text if len(text) <= 80 else text[:77] + '...'


def one_of(table, value, where, word):
    """What TABLE has for VALUE, which stands in the file as WORD"""
    if value not in table:
        raise ValueError('%s: "%s" is %s, which these tools do not know' % (where, word, shown(value)))
    return table[value]


def identifier(seed):
    """An identifier for what SEED names, the same each time"""
    return hashlib.md5(seed.encode()).hexdigest()[:24].upper()


def lines(value):
    """The text VALUE, which can stand there as its lines"""
    return '\n'.join(value) if isinstance(value, list) else value


def version_number(text):
    """'27.2' as project.pbxproj has it, '2720'"""
    major, minor, update = ([int(one) if re.fullmatch('[0-9]{1,6}', one) else 0 for one in text.split('.')] + [0, 0])[:3]
    return str(major * 100 + minor * 10 + update)


def anchored(path, where):
    """(sourceTree, path) of PATH"""
    if path.startswith('<'):
        found = re.fullmatch(r'<(?:USER:(?P<setting>(?:\\.|[^\\>])+)|(?P<base>[A-Z]+))>(?:/(?P<path>.*))?', path, re.S)
        if not found or not (found['setting'] or found['base'] in BASES):
            raise ValueError('%s: the path %s begins at a place that these tools do not know' % (where, shown(path)))
        return re.sub(r'\\(.)', r'\1', found['setting']) if found['setting'] else BASES[found['base']], (found['path'] or '').lstrip('/')
    return '<absolute>' if path.startswith('/') else '<group>', re.sub(r'\\([\\<])', r'\1', path)


def platforms(one):
    """The platforms that ONE is only for, as project.pbxproj has them"""
    names = one.get('platforms') or []
    return {'platformFilter': names[0]} if len(names) == 1 else {'platformFilters': names} if names else {}


def filled(one):
    """The object ONE without what is not said"""
    return {key: value for key, value in one.items() if value is not None}


class Node:
    """A file, a group or a folder of the project"""
    def __init__(self, name, kind, said, parent=None):
        self.name, self.kind, self.said, self.parent, self.id, self.children = name, kind, said, parent, None, []


HERE, UP = object(), object()


def names(path):
    """The names in PATH, 'a/b' or a list. {"name": "a/b"} in a list is one name."""
    return [one['name'] if isinstance(one, dict) else {'.': HERE, '..': UP}.get(one, one) for one in (path.split('/') if isinstance(path, str) else path)]


class Reader:
    def __init__(self, project):
        self.x, self.objects, self.unknown = project, {}, {}           # unknown: word of the file that nobody here knows -> where it stands first
        self.targets, self.phases, self.folders = {}, {}, {}           # targets: name -> identifier; phases: (target, kind, name) -> identifiers; folders: synchronized ones of each target
        self.tree, self.nodes, self.products = Node('', 'group', {}), {}, {}
        self.packages, self.others = {}, {}                            # packages: identity -> identifier; others: identifier of a project's file -> its products

    # ------------------------------------------------------------ what everything here uses
    def look(self, what, one, name=None):
        """ONE, an object that WHAT names. Words that such a one does not have are remembered, and a value of another kind is a mistake."""
        where = '%s %s' % (what, name) if name else what
        if not isinstance(one, dict):
            raise ValueError('%s is %s, which these tools do not know' % (where, shown(one)))
        for word, value in one.items():
            kind = WORDS[what].get(word)
            if kind is None:
                self.unknown.setdefault(word, where)
            elif not VALUES[kind](value):
                raise ValueError('%s: %s is %s, which these tools do not know' % (where, json.dumps(word), shown(value)))
        return one

    def put(self, one, seed, given=None):
        """Keep the object ONE under the identifier that the file has GIVEN, or under one made of SEED"""
        name, number = given or identifier(seed), 1
        while name in self.objects:
            if given:
                raise ValueError('two things have the identifier %s' % given)
            number += 1
            name = identifier('%s (%d)' % (seed, number))
        self.objects[name] = one
        return name

    def node(self, path, where, start=None):
        """The file or group that PATH names, seen from START. None when nothing has that name."""
        if isinstance(path, str) and path.startswith('id:'):
            return self.nodes.get(path[3:])
        at = start or self.tree
        for name in names(path):
            if name is UP:
                at = at.parent
            elif name is not HERE:
                alike = [child for child in at.children if child.name == name]
                if len(alike) > 1:
                    raise ValueError('%s: %s is the name of %d things in the project' % (where, shown(path), len(alike)))
                at = alike[0] if alike else None
            if at is None:
                return None
        return at

    def file(self, path, where, what='%s'):
        """The same for a file or a group that has to be there. WHAT: how the sentence calls it"""
        found = self.node(path, where)
        if found is None or found is self.tree:
            raise ValueError('%s: %s is no file of the project' % (where, what % shown(path)))
        return found

    def target_named(self, name, where, what):
        if not isinstance(name, str) or name not in self.targets:
            raise ValueError('%s: %s' % (where, what % shown(name)))
        return self.targets[name]

    def phase(self, path, where, target=None):
        """The identifier of the build phase that PATH names, of all or of those of TARGET"""
        if isinstance(path, str) and path.startswith('id:'):
            found = [one for some in self.phases.values() for one in some if one == path[3:]]
        else:
            parts = ([] if target is None else [target]) + names(path)
            found = self.phases.get(tuple(parts + [None] * (3 - len(parts))), [])
        if len(found) != 1:
            raise ValueError('%s: %s is %s' % (where, shown(path), 'the name of %d build phases' % len(found) if found else 'no build phase of a target'))
        return found[0]

    # ------------------------------------------------------------ files and groups
    def add_node(self, one, parent, place, number=0, depth=0):
        """Keep the node ONE of the group PARENT, which stands at PLACE. What it belongs to is said later, when all is known by name."""
        path, name = (one.get(key) if isinstance(one, dict) and isinstance(one.get(key), str) else None for key in ('path', 'name'))
        last = (path or '').rsplit('/', 1)[-1]
        place = (place + '/' if place else '') + (last if name is None else name)
        self.look('a file', one, place)
        if depth > MAX_DEPTH:
            raise ValueError('%s: groups nested more than %d deep' % (place, MAX_DEPTH))
        kind = one.get('kind', 'file-reference')
        node = Node(last if name is None else name, kind, one, parent)
        made = {'isa': one_of(NODES, kind, place, 'kind')}
        tree, rest = anchored(path or '', place)
        made.update(filled({'sourceTree': tree, 'path': rest if path is not None else None, 'name': name}))
        if kind == 'file-reference':
            made.update(filled({'fileEncoding': ENCODINGS.get(one.get('encoding')), 'explicitFileType': one.get('type')}))
            if name is None and tree not in ('<group>', 'BUILT_PRODUCTS_DIR') and '/' in rest:
                made['name'] = last
        if kind == 'folder':
            made.update(filled({'explicitFileTypes': one.get('file-types'), 'explicitFolders': one.get('opaque-folders')}))
        elif kind == 'version-group':
            made.update(filled({'versionGroupType': one.get('type')}))
        if one.get('index') is False:
            made['includeInIndex'] = '0'
        if parent.kind == 'variant-group' and name is None:            # the file of a variant is called by its region there: Base.lproj/Main.storyboard is Base
            made.update({'name': part[:-6] for part in (path or '').split('/') if part.endswith('.lproj')})
        node.id = self.put(made, '%s/%s#%d' % (parent.id or 'file', place, number), one.get('id'))
        self.nodes[node.id] = node
        parent.children.append(node)
        for count, child in enumerate(one.get('children') or []):
            self.add_node(child, node, place, count, depth + 1)
        if kind in ('group', 'variant-group', 'version-group'):
            made['children'] = [child.id for child in node.children]
        elif node.children:
            raise ValueError('%s: a %s holds files' % (place, kind))
        return node

    def join(self, node, place):
        """Say of NODE and all below it what it belongs to"""
        place = (place + '/' if place else '') + node.name
        one, made = node.said, self.objects[node.id]
        for child in node.children:
            self.join(child, place)
        if node.kind == 'folder':
            for target in one.get('target-membership') or []:
                self.target_named(target, place, 'it is a member of %s, which is not a target')
                self.folders.setdefault(target, []).append(node.id)
        else:
            for member in one.get('target-membership') or []:
                self.member(member, place, {'fileRef': node.id})
        exceptions = [self.exceptions(each, place) for each in one.get('membership-exceptions') or []]
        if exceptions:
            made['exceptions'] = exceptions
        if one.get('current-version') is not None:
            current = self.node(one['current-version'], place, node)
            if current not in node.children:
                raise ValueError('%s: the current version %s is no child' % (place, shown(one['current-version'])))
            made['currentVersion'] = current.id
        if node.kind == 'file-reference' and one.get('path', '').endswith('.xcodeproj'):
            self.others.setdefault(node.id, [])

    def member(self, one, where, what, target=None):
        """The file WHAT, {'fileRef' or 'productRef': identifier}, in the build phase that the membership ONE names"""
        one = self.look('a member', {'build-phase': one} if isinstance(one, (str, list)) else one, 'of ' + where)
        phase = self.phase(one.get('build-phase') or '', where, target)
        settings = {'ATTRIBUTES': self.attributes(one, where) or None, 'COMPILER_FLAGS': one.get('arguments'), 'ASSET_TAGS': one.get('asset-tags') or None}
        made = {'isa': 'PBXBuildFile', **what, **platforms(one), 'settings': filled(settings) or None}
        self.objects[phase]['files'].append(self.put(filled(made), 'member/%s/%s' % (phase, where), one.get('id')))

    @staticmethod
    def attributes(one, where):
        return [token for word, table in TOKENS.items() if word in one for token in one_of(table, one[word], where, word)]

    def exceptions(self, one, where):
        """The exceptions of a synchronized folder, for a target or for one build phase"""
        self.look('an exception set', one, 'of ' + where)
        if 'inclusions' in one and 'exclusions' in one:
            raise ValueError('%s: an exception set has inclusions and exclusions' % where)
        made = {'membershipExceptions': sorted(one.get('inclusions') or one.get('exclusions') or []),
                'attributesByRelativePath': {path: self.attributes(self.look('the attributes', each, 'of %s/%s' % (where, path)), where) for path, each in sorted((one.get('attributes') or {}).items())} or None,
                'platformFiltersByRelativePath': one.get('platforms'), 'assetTagsByRelativePath': one.get('asset-tags')}
        for word in ('platforms', 'asset-tags', 'compiler-flags'):
            for path, value in (one.get(word) or {}).items():
                if not (isinstance(value, str) if word == 'compiler-flags' else texts(value)):
                    raise ValueError('%s/%s: "%s" is %s, which these tools do not know' % (where, path, word, shown(value)))
        if 'target' in one:
            made.update(isa='PBXFileSystemSynchronizedBuildFileExceptionSet', target=self.target_named(one['target'], where, 'exceptions for %s, not a target'),
                        additionalCompilerFlagsByRelativePath=one.get('compiler-flags'), privateHeaders=one.get('private-headers'), publicHeaders=one.get('public-headers'))
        elif 'build-phase' in one:
            made.update(isa='PBXFileSystemSynchronizedGroupBuildPhaseMembershipExceptionSet', buildPhase=self.phase(one['build-phase'], where + ', exceptions'))
        else:
            raise ValueError('%s: an exception set names neither a target nor a build phase' % where)
        return self.put(filled(made), 'exceptions/' + where)

    def product_of_another(self, one):
        """Keep the product ONE of another project, which this one links or copies"""
        name = str(one.get('name') or one.get('path') or '')
        self.look('a product of another project', one, name)
        file = self.file(one.get('project') or '', name)
        proxy = self.put({'isa': 'PBXContainerItemProxy', 'containerPortal': file.id, 'proxyType': '2', 'remoteGlobalIDString': one.get('product-id') or '', 'remoteInfo': one.get('target') or ''}, 'other/%s/%s' % (file.id, name))
        product = self.put(filled({'isa': 'PBXReferenceProxy', 'fileType': one.get('type'), 'path': name, 'remoteRef': proxy, 'sourceTree': 'BUILT_PRODUCTS_DIR'}), 'other product/%s/%s' % (file.id, name))
        self.others.setdefault(file.id, []).append(product)
        for member in one.get('target-membership') or []:
            self.member(member, name, {'fileRef': product})

    # ------------------------------------------------------------ settings
    def configurations(self, owner, where, said, settings, given=None):
        """The identifier of the list of configurations of OWNER. SAID: name -> what the file says of it, SETTINGS: all of them"""
        ids = []
        for name in self.configured:
            one = said.get(name, {})
            made = {'isa': 'XCBuildConfiguration', 'buildSettings': self.settings(settings, name, where), 'name': name}
            if one.get('file') is not None:
                made.update(self.file_of_settings(one['file'], '%s, configuration %s' % (where, name)))
            ids.append(self.put(made, 'configuration/%s/%s' % (owner, name), one.get('id')))
        return self.put({'isa': 'XCConfigurationList', 'buildConfigurations': ids, 'defaultConfigurationIsVisible': '0', 'defaultConfigurationName': self.x.get('default-configuration', 'Release')},
                        'configurations/' + owner, given)

    def file_of_settings(self, file, where):
        """How a configuration names its .xcconfig FILE: a file of the project, or one that lies in a synchronized folder"""
        node = self.file(file['anchor'] if isinstance(file, dict) else file, where)
        if isinstance(file, dict):
            return {'baseConfigurationReferenceAnchor': node.id, 'baseConfigurationReferenceRelativePath': '/'.join({HERE: '.', UP: '..'}.get(one, one) for one in names(file['relative-path']))}
        return {'baseConfigurationReference': node.id}

    def settings(self, settings, name, where):
        """The SETTINGS that hold in the configuration NAME. Of lines that are the same one without their [config=...], the first by its name holds, as with Xcode 27.3 (asked there,
        in both orders of the lines): KEY, then KEY[config=*Debug], then KEY[config=Debug]. Xcode writes no such lines itself. A condition that fits no configuration is left as it is."""
        found = {}
        for key, value in sorted(settings.items()):
            if not VALUES['script'](value):
                raise ValueError('%s: the setting %s is %s, which these tools do not know' % (where, key, shown(value)))
            word, conditions = re.fullmatch(r'([^[]*)((?:\[[^]]*\])*)(?s:.*)', key).groups()
            only = [one for one in re.findall(r'\[config=([^]]*)\]', conditions) if any(fnmatch.fnmatchcase(other, one) for other in self.configured)]
            if not only or word + conditions != key:
                found.setdefault(key, value)
            elif all(fnmatch.fnmatchcase(name, one) for one in only):
                for one in only:
                    conditions = conditions.replace('[config=%s]' % one, '')
                found.setdefault(word + conditions, value)
        return dict(sorted(found.items()))

    # ------------------------------------------------------------ packages
    def add_package(self, one):
        address = one.get('path' if one.get('kind') == 'local' else 'repository') or ''
        self.look('a package', one, address)
        if one.get('kind') == 'local':
            made = {'isa': 'XCLocalSwiftPackageReference', 'relativePath': address}
        elif one.get('kind') == 'remote':
            made = {'isa': 'XCRemoteSwiftPackageReference', 'repositoryURL': address, 'requirement': self.requirement(one.get('version'), address)}
        else:
            raise ValueError('a package %s is of the kind %s, which these tools do not know' % (address, shown(one.get('kind'))))
        name = self.put(filled({**made, 'traits': one.get('traits') or None}), 'package/' + address)
        self.packages[re.sub(r'(\.git)+$', '', address.rstrip('/').rsplit('/', 1)[-1]).lower()] = name
        return name

    @staticmethod
    def requirement(rule, address):
        rule = rule or {}
        found = next(({'kind': kind, key: rule[word]} for word, kind, key in VERSIONS if isinstance(rule.get(word), str)), None)
        least, most = rule.get('version-range-min'), rule.get('version-range-max')
        if isinstance(rule.get('version-range'), str) and rule['version-range'].count('..<') == 1:
            least, most = rule['version-range'].split('..<')
        if found is None and not (isinstance(least, str) and isinstance(most, str)):
            raise ValueError('the package %s has the version rule %s, which these tools do not know' % (address, shown(rule)))
        return found or {'kind': 'versionRange', 'minimumVersion': least, 'maximumVersion': most}

    def package_product(self, one, target):
        """The identifier of the product ONE of a package, for TARGET, once for each"""
        name, package = one.get('product-name'), one.get('package')
        if not name:
            raise ValueError('target %s: the product of a package has no name' % target)
        if package is not None and package.lower() not in self.packages:
            raise ValueError('target %s: product %s of package %s, not a package of the project' % (target, name, shown(package)))
        name = one_of({'other': '', 'build-tool-plugin': 'plugin:'}, one.get('product-type', 'other'), 'target ' + target, 'product-type') + name
        key = one.get('id') or (target, package, name)
        if key not in self.products:
            made = {'isa': 'XCSwiftPackageProductDependency', 'package': self.packages.get((package or '').lower()), 'productName': name}
            self.products[key] = self.put(filled(made), 'product/%s/%s' % (target, name), one.get('id'))
        return self.products[key]

    # ------------------------------------------------------------ targets
    def add_target(self, one):
        """Keep the name of the target ONE and its build phases, so that others can name them"""
        name = one.get('name') if isinstance(one, dict) else None
        self.look('a target', one, name if isinstance(name, str) else None)
        if not name:
            raise ValueError('a target has no name')
        if name in self.targets:
            raise ValueError('two targets are called %s' % name)
        made = {'isa': one_of(TARGETS, one.get('kind', 'native'), 'target ' + name, 'kind'), 'name': name, 'buildPhases': []}
        self.targets[name] = self.put(made, 'target/' + name, one.get('id'))
        for phase in one.get('build-phases') or []:
            made['buildPhases'].append(self.add_phase(phase, name))

    def add_phase(self, one, target):
        where, bare = 'target ' + target, isinstance(one, str)
        one = self.look('a build phase', {'kind': one} if bare else one, 'of ' + target)
        kind = one.get('kind')
        made = {'isa': one_of(PHASES, kind, where, 'build phase'), 'buildActionMask': '2147483647', 'files': [], 'name': one.get('name'), 'runOnlyForDeploymentPostprocessing': one_of(SCOPES, one.get('scope', 'always'), where, 'scope')}
        if bare and kind in ('copy', 'script', 'apple-script'):
            raise ValueError('%s: the build phase "%s" does not say what it does' % (where, kind))
        if kind == 'copy':
            place = one.get('bundle-base-path')
            made.update(dstPath=one.get('relative-path', ''), dstSubfolder='None' if place is None else one_of(SUBFOLDERS, place, where, 'copy destination'))
        elif kind == 'script':
            if 'script' not in one:
                raise ValueError('%s: the build phase "%s" has no script' % (where, one.get('name', kind)))
            made.update(shellScript=lines(one['script']), shellPath=one.get('shell'), dependencyFile=one.get('dependency-file'), alwaysOutOfDate='1' if one.get('run-on-every-build') else None,
                        showEnvVarsInLog=None if one.get('log-environment-variables') else '0', inputPaths=one.get('input-paths') or [], inputFileListPaths=one.get('input-file-list-paths') or [],
                        outputPaths=one.get('output-paths') or [], outputFileListPaths=one.get('output-file-list-paths') or [])
        name = self.put(filled(made), 'phase/%s/%s/%s' % (target, kind, one.get('name')), one.get('id'))
        self.phases.setdefault((target, kind, one.get('name')), []).append(name)
        return name

    def rule(self, one, target):
        self.look('a build rule', one, 'of ' + target)
        made = {'isa': 'PBXBuildRule', 'name': one.get('name'), 'compilerSpec': one.get('processor'), 'filePatterns': one.get('file-patterns'), 'fileType': one.get('file-type') or ('pattern.proxy' if one.get('file-patterns') else None),
                'inputFiles': one.get('input-files'), 'inputFileListPaths': one.get('input-file-lists'), 'outputFiles': one.get('output-files'), 'outputFileListPaths': one.get('output-file-lists'),
                'outputFilesCompilerFlags': one.get('output-files-compiler-flags'), 'dependencyFile': one.get('dependency-file'), 'runOncePerArchitecture': '0' if one.get('run-once-per-architecture') is False else None,
                'script': lines(one.get('script'))}
        for word, key in (('processor', 'compilerSpec'), ('file-type', 'fileType')):
            if made[key] is None:
                raise ValueError('target %s: the build rule %s has no "%s"' % (target, shown(one.get('name')), word))
        return self.put(filled(made), 'rule/' + target, one.get('id'))

    def dependency(self, one, target):
        where = 'target ' + target
        one = self.look('a dependency', {'target': one} if isinstance(one, str) else one, 'of ' + target)
        kind, name = one.get('kind', 'localTarget'), one.get('target') or ''
        proxy = {'isa': 'PBXContainerItemProxy', 'containerPortal': self.id, 'proxyType': '1', 'remoteInfo': name}
        made = {'isa': 'PBXTargetDependency', **platforms(one)}
        if kind == 'localTarget':
            made['target'] = proxy['remoteGlobalIDString'] = self.target_named(name, where, 'dependency on %s, not a target of the project')
        elif kind == 'remoteTarget':
            file = self.node(one.get('project') or '', where)
            if file is None or file.id not in self.others:
                raise ValueError('%s: dependency on %s of %s, which is no other project in this one' % (where, shown(name), shown(one.get('project'))))
            made['name'], proxy['containerPortal'], proxy['remoteGlobalIDString'] = name, file.id, one.get('target-id') or ''
        elif kind == 'package':
            return self.put({**made, 'productRef': self.package_product(one, target)}, 'dependency/%s/%s' % (target, one.get('product-name')))
        else:
            one_of({}, kind, where, 'a dependency')
        made['targetProxy'] = self.put(proxy, 'proxy/%s/%s' % (target, name))
        return self.put(made, 'dependency/%s/%s' % (target, name))

    def fill_target(self, one):
        """Say the rest of the target ONE, now that all has its identifier. Its attributes in the project come back."""
        name, native = one['name'], one.get('kind', 'native') == 'native'
        where, made = 'target ' + name, self.objects[self.targets[one['name']]]
        used = []
        for member in one.get('package-product-members') or []:
            product = self.package_product(self.look('a package product', member, 'of ' + name), name)
            used += [product] * (product not in used)
            if member.get('build-phase') is not None:
                self.member(member['build-phase'], '%s of %s' % (member['product-name'], name), {'productRef': product}, name)
        own = {}
        for each in one.get('specialized-configurations') or []:
            each = self.look('a configuration', each, 'of ' + name)
            own[each.get('name')] = each
        kind = one.get('full-product-type') or 'com.apple.product-type.' + one.get('product-type', '')
        made.update(filled({'buildConfigurationList': self.configurations(self.targets[name], where, own, one.get('build-settings') or {}, one.get('configuration-list-debug-id')),
                            'buildRules': [self.rule(each, name) for each in one.get('build-rules') or []] if native else None, 'dependencies': [self.dependency(each, name) for each in one.get('dependencies') or []],
                            'fileSystemSynchronizedGroups': self.folders.get(name), 'packageProductDependencies': used or None, 'productName': name, 'productType': kind if native else None}))
        if one.get('kind') == 'external-build-system':
            made.update(filled({'buildToolPath': one.get('build-tool-path', ''), 'buildArgumentsString': one.get('build-tool-arguments', ''), 'buildWorkingDirectory': one.get('build-tool-working-directory'),
                                'passBuildSettingsInEnvironment': '0' if one.get('pass-build-settings-in-environment') is False else '1'}))
        if one.get('product') is not None:
            made['productReference'] = self.file(one['product'], where, 'the product %s').id
        host, style = one.get('test-host-target'), one.get('legacy-provisioning-style')
        return filled({'LastSwiftMigration': version_number(one['last-swift-migration']) if 'last-swift-migration' in one else None, 'DevelopmentTeam': one.get('legacy-team-id'), 'ProvisioningStyle': style and style.capitalize(),
                       'TestTargetID': self.target_named(host, where, 'the test host %s is no target') if host is not None else None})

    # ------------------------------------------------------------ all of it
    def project(self):
        x = self.look('the project', self.x)
        if x.get('required-capabilities'):
            raise ValueError('it needs a newer version of these tools, one with support for ' + ', '.join(x['required-capabilities']))
        root = {'isa': 'PBXProject'}
        self.id = self.put(root, 'project', x.get('id'))
        said = {}
        for one in x.get('configurations') or []:
            one = self.look('a configuration', {'name': one} if isinstance(one, str) else one)
            said[one.get('name') or ''] = one
        self.configured = list(said)
        for one in x.get('targets') or []:
            self.add_target(one)
        for number, one in enumerate(x.get('files') or []):
            self.add_node(one, self.tree, '', number)
        packages = [self.add_package(one if isinstance(one, dict) else {'kind': one}) for one in x.get('packages') or []]
        for node in self.tree.children:
            self.join(node, '')
        for one in x.get('imported-products') or []:
            self.product_of_another(one if isinstance(one, dict) else {'name': one})
        attributes = {self.targets[one['name']]: self.fill_target(one) for one in x.get('targets') or []}
        languages = self.look('the languages', x.get('localizations') or {})
        development = languages.get('development', 'en')
        facts = {'BuildIndependentTargetsInParallel': '0' if x.get('build-independent-targets-in-parallel') is False else '1', 'ORGANIZATIONNAME': x.get('organization') or None, 'CLASSPREFIX': x.get('class-prefix') or None,
                 **{key: version_number(x[word]) for word, key in (('last-swift-migration', 'LastSwiftMigration'), ('last-swift-update', 'LastSwiftUpdateCheck'), ('last-upgrade', 'LastUpgradeCheck')) if word in x},
                 'TargetAttributes': {name: each for name, each in attributes.items() if each}}
        main = self.put({'isa': 'PBXGroup', 'children': [node.id for node in self.tree.children], 'sourceTree': '<group>'}, 'the tree', x.get('root-group-debug-id'))
        others = [{'ProductGroup': self.put({'isa': 'PBXGroup', 'children': products, 'name': 'Products', 'sourceTree': '<group>'}, 'products of/' + file), 'ProjectRef': file} for file, products in self.others.items()]
        products = self.node(x['products-group'] if x.get('products-group') is not None else 'Products', 'the project') if x.get('products-group', '') is not None else None
        root.update(filled({
            'attributes': filled(facts), 'buildConfigurationList': self.configurations('project', 'project', said, x.get('build-settings') or {}, x.get('configuration-list-debug-id')), 'developmentRegion': development,
            'hasScannedForEncodings': '0', 'knownRegions': sorted({development, *languages.get('supported', [])}), 'mainGroup': main, 'minimizedProjectReferenceProxies': '1', 'packageReferences': packages or None,
            'preferredProjectObjectVersion': '110', 'productRefGroup': (products.id or main) if products else None, 'projectDirPath': '', 'projectReferences': others or None, 'projectRoot': '',
            'targets': list(self.targets.values())}))
        return self.id


def convert(text):
    """TEXT as pbx.parse() gives a project.pbxproj. A mistake in it is a ValueError that names it."""
    if len(text) > MAX_BYTES:
        raise ValueError('%s: longer than %d characters' % (FILE, MAX_BYTES))
    value = json_load(text)
    if not isinstance(value, dict):
        raise ValueError('%s: not a JSON object' % FILE)
    reader = Reader(value)
    root = reader.project()
    if reader.unknown:
        print('warning: %s has words that these tools do not know, and does without them: %s' % (FILE, ', '.join('"%s" (%s)' % one for one in reader.unknown.items())), file=sys.stderr)
    return {'archiveVersion': '1', 'classes': {}, 'objectVersion': '110', 'objects': dict(sorted(reader.objects.items())), 'rootObject': root}
