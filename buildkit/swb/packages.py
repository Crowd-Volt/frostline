"""The Swift packages of an Xcode project, in the project format of swift-build.

SwiftPM can write a package in that format itself. It is asked for one package of our own ("umbrella") that names all packages of the project and all products
that the project's targets use. SwiftPM chooses the versions by the project's Package.resolved, checks the packages out and writes the project down; the umbrella
itself is then taken out again. A few things are changed to what Xcode has, each where it stands below.

Everything lies in the WORK folder; the project is only read. The answer is kept: while the packages, their versions and the lists of files in the project's own
packages are the same, SwiftPM is not asked again."""
import concurrent.futures
import glob
import hashlib
import itertools
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import kept

KIT = Path(__file__).resolve().parents[1]
# programs that scripts and build plugins call by the path they have on a Mac; the kit has a front for each
MAC_TOOLS = {'/usr/libexec/PlistBuddy': 'PlistBuddy', '/usr/bin/xcrun': 'xcrun', '/usr/bin/codesign': 'codesign', '/usr/bin/lipo': 'lipo', '/usr/bin/ditto': 'ditto', '/usr/bin/defaults': 'defaults'}
SWIFT = str(KIT / 'swift/usr/bin/swift')
LOCK = 'project.xcworkspace/xcshareddata/swiftpm/Package.resolved'
UMBRELLA = '''// swift-tools-version:%s
// Written by flb: the packages of the project, so that SwiftPM resolves them.
import PackageDescription
let package = Package(
    name: "Umbrella",
    platforms: [.iOS("13.0")],
    dependencies: [
        %s
    ],
    targets: [.target(name: "Umbrella", dependencies: [
        %s
    ])]
)
'''


class Failed(Exception):
    pass


def say(text):
    print('packages: ' + text, file=sys.stderr, flush=True)


def quoted(text):
    """TEXT as a manifest writes it. Swift does not know JSON's way of writing a letter such as \u00e9."""
    return json.dumps(text, ensure_ascii=False)


# ---------------------------------------------------------------- what the project asks for
def identity(url):
    return re.sub(r'\.git$', '', url.rstrip('/').rpartition('/')[2], flags=re.I).lower()


def requirement(one):
    """An Xcode project's version rule as SwiftPM writes it. Xcode takes "1.2" for a version, SwiftPM wants three numbers."""
    def version(key):
        text = str(one[key]).removeprefix('v')
        numbers = re.match(r'\d+(\.\d+)*', text)
        return quoted(text if not numbers else numbers[0] + '.0' * max(0, 2 - numbers[0].count('.')) + text[numbers.end():])
    kind = one.get('kind')
    if kind == 'versionRange':
        return '%s..<%s' % (version('minimumVersion'), version('maximumVersion'))
    if kind in ('branch', 'revision'):
        return '%s: %s' % (kind, quoted(one[kind]))
    words = {'upToNextMajorVersion': ('from: %s', 'minimumVersion'), 'upToNextMinorVersion': ('.upToNextMinor(from: %s)', 'minimumVersion'), 'exactVersion': ('exact: %s', 'version')}
    if kind not in words:
        raise Failed('a package has the version rule %s, which these tools do not know' % one)
    return words[kind][0] % version(words[kind][1])


def traits(one):
    """The traits with which a project asks for a package, as SwiftPM writes them. Without any it is as the package itself says."""
    return ', traits: [%s]' % ', '.join(map(quoted, one['traits'])) if one.get('traits') else ''


def umbrella(lines, products=()):
    """The Package.swift that asks for the packages in LINES and uses PRODUCTS. The older form does not know traits."""
    return UMBRELLA % ('6.1' if any(', traits: [' in line for line in lines) else '5.9', ',\n        '.join(lines), ',\n        '.join(products))


def asked_for(projects):
    """({identity: (line of the manifest, folder or None)}, {(product, identity or None)}) of all PROJECTS, a list of project.Converter"""
    found, uses, names, chosen = {}, set(), {}, {}
    for project in projects:
        o, folders = project.o, list(project.folders.packages)
        # A folder that only a target's product names is not in the project's own list.
        for name in dict.fromkeys([*(project.p.root.get('packageReferences') or []), *(name for name, one in o.items() if one.get('isa') == 'XCLocalSwiftPackageReference')]):
            one = o.get(name, {})
            if one.get('isa') == 'XCRemoteSwiftPackageReference':
                names[name] = identity(one['repositoryURL'])
                line = '.package(url: %s, %s%s)' % (quoted(one['repositoryURL']), requirement(one.get('requirement') or {}), traits(one))
                if found.setdefault(names[name], (line, None))[0] != line:
                    say('two projects ask for %s in different ways; this one counts: %s' % (names[name], found[names[name]][0]))
            elif one.get('isa') == 'XCLocalSwiftPackageReference':
                folders.append(os.path.normpath(os.path.join(project.p.folder, one['relativePath'])))
                names[name] = os.path.basename(folders[-1]).lower()
                chosen[os.path.realpath(folders[-1])] = traits(one)
        # Older projects list the folder of a package among their files.
        folders += [path for name, one in o.items() if one.get('isa') == 'PBXFileReference' for path in [project.p.path_of(name)] if os.path.isfile(os.path.join(path, 'Package.swift'))]
        for folder in map(os.path.realpath, folders):
            if not os.path.isfile(os.path.join(folder, 'Package.swift')):
                raise Failed('the package %s is not there' % folder)
            found[os.path.basename(folder).lower()] = ('.package(path: %s%s)' % (quoted(folder), chosen.get(folder, '')), folder)        # a copy of one's own goes before the published one
        for target in (o[name] for name in project.targets if name not in project.left_out):
            products = list(target.get('packageProductDependencies') or []) + [o.get(name, {}).get('productRef') for name in target.get('dependencies') or []]
            products += [o.get(build, {}).get('productRef') for phase in target.get('buildPhases') or [] for build in o.get(phase, {}).get('files') or []]
            uses |= {(o[name]['productName'], names.get(o[name].get('package'))) for name in products if name in o and not o[name].get('productName', 'plugin:').startswith('plugin:')}
    return found, uses


def lock_file(project):
    """The project's Package.resolved: its own, or that of a workspace beside it"""
    for path in [os.path.join(project.p.path, LOCK), *sorted(glob.glob(glob.escape(project.p.dir) + '/*.xcworkspace/xcshareddata/swiftpm/Package.resolved'))]:
        if os.path.isfile(path):
            return Path(path).read_bytes()
    return None


# ---------------------------------------------------------------- SwiftPM
NO_KEY = re.compile(r'Permission denied \(publickey|Host key verification failed|Could not read from remote repository')


def by_https(env):
    """What Git needs in its environment to ask three public hosts by https where an address wants an SSH key"""
    number, more = int(env.get('GIT_CONFIG_COUNT') or 0), {}
    for host in ('github.com', 'gitlab.com', 'bitbucket.org'):
        for address in ('git@%s:' % host, 'ssh://git@%s/' % host):
            more.update({'GIT_CONFIG_KEY_%d' % number: 'url.https://%s/.insteadOf' % host, 'GIT_CONFIG_VALUE_%d' % number: address})
            number += 1
    return {**more, 'GIT_CONFIG_COUNT': str(number)}


COMPILED_WITH = re.compile(r' \(compiled with: \[.*\]\)$')
IN_A_MANIFEST = re.compile(r'\S.*\.swift:\d+(:\d+)?: (error|Fatal error): ')
WHY_NO_VERSION = re.compile(r"'|root depends on |no versions of ")
OF_A_PACKAGE = re.compile(r' in (\S*/\S+)$')


def reasons(said):
    """The errors in what SwiftPM SAID, one on each line, so that flb shows them all. Lines of Git's stand below an error, indented, and go with it. What is wrong with
    a Package.swift stands below the long command that compiled it, not indented and with its place. Why versions exclude each other takes several
    lines, and the packages that do it are named in the last ones. The packages of a list have a star each. A manifest that is read out of a repository
    is /Package.swift, whoever it belongs to; the address stands at the end of what is said about it."""
    found, lines = [], said.splitlines()
    for number, line in enumerate(lines):
        if line.strip().startswith('error:'):
            found.append([COMPILED_WITH.sub('', line.strip().removeprefix('error:').strip())])
        elif found and IN_A_MANIFEST.match(line):
            rest = itertools.takewhile(lambda one: not one.strip().startswith('error:') and not IN_A_MANIFEST.match(one), lines[number + 1:])
            whose = [one[1] for one in map(OF_A_PACKAGE.search, rest) if one] if line.startswith('/Package') else []
            found.append([line.strip() + (' (in %s)' % whose[-1] if whose else ''), None])
        elif found and (line[:1] in ' \t' or line.startswith('* ') or WHY_NO_VERSION.match(line)) and line.strip():
            found[-1].append(line.strip())
        elif found:
            found[-1].append(None)                                # what comes after another line belongs to something else
    told = dict.fromkeys(' '.join(one[:one.index(None)] if None in one else one) for one in found[:10])
    return '\n'.join(one if not number or IN_A_MANIFEST.match(one) else 'error: ' + one for number, one in enumerate(told))


def numbers(version):
    return [int(one) for one in version.split('.')]


class SwiftPM:
    def __init__(self, folder, devroot, locked=False):
        self.folder, self.checkouts, self.locked = folder, folder / '.build/checkouts', locked
        self.env = dict(os.environ, SWIFT_EXEC_MANIFEST=str(KIT / 'swb/manifest-swiftc'), XCODE_EXTRA_PLATFORM_FOLDERS=os.path.join(devroot, 'Platforms'),
                        SWIFT_DETERMINISTIC_HASHING='1',          # the order of lists is the same in every run
                        SPM_CUDA='0')                             # mlx-swift's plugin sees Linux and wants NVIDIA's compiler; this is its author's switch

    def command(self, verb, *words):
        # --manifest-cache local: a manifest read as on a Mac must not reach the cache that a plain `swift build` of this account uses.
        return [SWIFT, *verb, '--package-path', str(self.folder), '--manifest-cache', 'local', *words]

    def resolve(self):
        said, tried = '', set()
        while True:
            done = subprocess.run(self.command(['package', 'resolve'], *['--force-resolved-versions'] * self.locked), env=self.env, capture_output=True, text=True, errors='replace')
            if done.returncode == 0:
                return
            now = ''.join(kept.lines((done.stdout + done.stderr).splitlines(True)))
            said = said or now                                    # the first failure is the one to tell; the others come from what is tried below
            # Many projects name public packages by an address that wants an SSH key. Without one, the same package is asked for by https.
            if NO_KEY.search(now) and 'https' not in tried:
                tried.add('https')
                self.env.update(by_https(self.env))
            # SwiftPM's own downloader stops at some redirects on Linux. A file that lies in its cache already is only checked.
            elif 'binaries' not in tried and ('EasyHandle' in now or 'binary artifact' in now or done.returncode < 0) and self.fetch_binaries():
                tried.add('binaries')
                said = ''                                       # that one is mended
            else:
                break
        log = self.folder / 'resolve.log'
        log.touch(mode=0o600)                                   # an address of a package can hold a key
        log.write_text(said)
        raise Failed('the packages of the project could not be resolved: %s\nall that SwiftPM said about it: %s' % (reasons(said) or 'SwiftPM ended with status %d, see %s' % (done.returncode, log), log))

    def manifest(self, folder):
        done = subprocess.run([SWIFT, 'package', '--package-path', str(folder), '--manifest-cache', 'none', '--scratch-path', str(self.folder / '.build/dump' / Path(folder).name), 'dump-package'],
                              env=self.env, capture_output=True, text=True, errors='replace')
        return json.loads(done.stdout) if done.returncode == 0 else {}

    def manifests(self, folders):
        with concurrent.futures.ThreadPoolExecutor(max(1, int(os.environ.get('BKIT_JOBS') or 4))) as several:
            return dict(zip(folders, several.map(self.manifest, folders.values())))

    def fetch_binaries(self):
        cache, fetched = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'org.swift.swiftpm/artifacts', 0
        folders = {path.name: path for path in sorted(self.checkouts.glob('*'))} if self.checkouts.is_dir() else {}
        for one in (one for manifest in self.manifests(folders).values() for one in manifest.get('targets', []) if one.get('type') == 'binary' and one.get('url')):
            name = re.sub(r'\W', '_', one['url'], flags=re.A)
            place = cache / ('_' + name if name[0].isdigit() else name)
            if place.is_file() or not one['url'].startswith('https://'):
                continue
            cache.mkdir(parents=True, exist_ok=True)
            part = place.with_name('%s.%d.part' % (place.name[-100:], os.getpid()))
            done = subprocess.run(['curl', '-q', '-fsSL', '--proto', '=https', '--retry', '3', '-o', str(part), '--', one['url']])
            if done.returncode == 0 and hashlib.sha256(part.read_bytes()).hexdigest() == one.get('checksum', '').lower():
                part.rename(place)
                fetched += 1
            part.unlink(missing_ok=True)
        return fetched

    def write_project(self, sdk, triple):
        """SwiftPM's own swift-build project for the umbrella. It is the first thing that a build writes; the build is ended then."""
        made = self.folder / '.build/manifest.pif'
        made.unlink(missing_ok=True)
        with kept.private(self.folder / 'pif.log') as log:
            words = ['--force-resolved-versions', '--build-system', 'swiftbuild', '--jobs', os.environ.get('BKIT_JOBS') or '4', '--experimental-build-dylibs-as-frameworks',
                     '--triple', triple, '--sdk', sdk, '--target', 'Umbrella']
            child = subprocess.Popen(self.command(['build'], *words), stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=self.env, start_new_session=True)
            while child.poll() is None and not (made.exists() and made.stat().st_size):
                time.sleep(0.05)
            time.sleep(0.2)
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            child.wait()
        said = ''.join(kept.lines((self.folder / 'pif.log').read_text(errors='replace').splitlines(True)))
        (self.folder / 'pif.log').write_text(said)
        if not made.exists():
            raise Failed('SwiftPM did not write the packages down:\n' + said[-3000:])
        return json.loads(made.read_text())


def write(path, text):
    if not path.is_file() or path.read_text() != text:
        path.write_text(text)


def resolve(projects, work, sdk, devroot, lock, triple='arm64-apple-ios-simulator', locked=False):
    """(objects of swift-build for the packages of PROJECTS, {product: identifier of its target}). LOCK is the content of their Package.resolved, or None. LOCKED: only the
    versions in LOCK may be taken."""
    found, uses = asked_for(projects)
    if not found and not uses:
        return [], {}
    if locked and lock is None and not all(path for _, path in found.values()):
        raise Failed('only the versions of Package.resolved may be taken, and the project has no such file. Xcode writes it into %s' % LOCK)
    folder = Path(work).resolve() / 'umbrella'
    (folder / 'Sources/Umbrella').mkdir(parents=True, exist_ok=True)
    write(folder / 'Sources/Umbrella/umbrella.swift', '// written by flb\n')
    swiftpm, lines = SwiftPM(folder, devroot, locked and lock is not None), sorted(line for line, _ in found.values())
    own = {name: path for name, (_, path) in found.items() if path}
    asked = hashlib.sha256(json.dumps([lines, sorted(uses, key=str), sdk, triple, (KIT / 'VERSION').read_text() if (KIT / 'VERSION').is_file() else '',
                                       hashlib.sha256(lock or b'').hexdigest(), Path(__file__).read_text(), str(folder), *['locked'] * locked]).encode()).hexdigest()
    kept = folder / 'kept.json'
    if kept.is_file():
        before = json.loads(kept.read_text())
        if before['asked'] == asked and before['files'] == {path: listing(path) for path in before['files']}:
            return before['objects'], before['products']

    if lock is not None:
        (folder / 'Package.resolved').write_bytes(lock)
    began = time.monotonic()
    write(folder / 'Package.swift', umbrella(lines))
    swiftpm.resolve()
    # Which package has a product: the project names the package, except for its own folders.
    state = json.loads((folder / '.build/workspace-state.json').read_text())['object']['dependencies']
    places = {one['packageRef']['identity']: one['state'].get('path') if one['state'].get('name') == 'fileSystem' else str(swiftpm.checkouts / one['subpath']) for one in state}
    places = {**{name: path for name, path in places.items() if path and os.path.isdir(path)}, **own}
    manifests = swiftpm.manifests(places)
    has = {name: {product['name'] for product in manifest.get('products', [])} for name, manifest in manifests.items()}
    wanted = set()
    for product, package in uses:
        if product not in has.get(package, ()):
            package = next((name for name in sorted(has) if product in has[name]), package)
        if package:
            wanted.add((product, package))
            if package not in found and manifests.get(package) and places[package] in {one['state'].get('path') for one in state}:
                lines.append('.package(path: %s)' % quoted(places[package]))
    write(folder / 'Package.swift', umbrella(lines, ['.product(name: %s, package: %s)' % (quoted(name), quoted(package)) for name, package in sorted(wanted)]))
    swiftpm.resolve()
    objects, products = shaped(swiftpm.write_project(sdk, triple), folder, set(own.values()))
    say('%d packages in %.1f s' % (len(places), time.monotonic() - began))
    # A build plugin can read any file of a package, so with one of those in the project's own packages the answer is good for one build only.
    if not any(target.get('pluginUsages') for name in own for target in manifests[name].get('targets', [])):
        kept.write_text(json.dumps({'asked': asked, 'files': {path: listing(path) for path in own.values()}, 'objects': objects, 'products': products}))
    return objects, products


def listing(folder):
    """What SwiftPM looks at in a package of the project's own: the names of its files, and its manifests"""
    names, manifests = [], []
    for root, folders, files in os.walk(folder):
        folders[:] = sorted(name for name in folders if name not in ('.build', '.git', '.swiftpm'))
        names += [os.path.relpath(os.path.join(root, name), folder) for name in sorted(files) + folders]
    for path in sorted(Path(folder).glob('Package*.swift')) + sorted(Path(folder).glob('Package.resolved')):
        manifests.append(path.read_text(errors='replace'))
    return hashlib.sha256(json.dumps([names, manifests]).encode()).hexdigest()


# ---------------------------------------------------------------- SwiftPM's project, as Xcode's is
HOST = 'linux'
HOST_FOLDER = re.compile(r'^\$\(BUILD_DIR\)/[A-Za-z]+(-%s(?:-\w+)*)/' % HOST)
FROM_THIS_MACHINE = re.compile(r'^(-L|-I|-isystem|-F)\s*/(usr|opt)/')
USES_FOUNDATION = re.compile(r'\.(replacingOccurrences|components\(separatedBy|trimmingCharacters|addingPercentEncoding|range\(of:|capitalized\b|lowercased\(with|data\(using|appendingPathComponent)')
IMPORTS_FOUNDATION = re.compile(r'^\s*(@\w+\s+)*(public\s+|internal\s+|package\s+)?import\s+(Foundation|FoundationEssentials)\b', re.M)


def shaped(objects, folder, own):
    by_signature = {one['signature']: one for one in objects}
    kept, targets, products, sources = [], {}, {}, {}
    for name in next(one for one in objects if one['type'] == 'workspace')['contents']['projects']:
        project = by_signature[name]
        path = os.path.realpath(project['contents'].get('path', ''))
        root = os.path.dirname(path) if path.endswith('Package.swift') else path
        if project['contents'].get('guid') == 'AGGREGATE' or root == os.path.realpath(folder):
            continue
        kept.append(project)
        for signature in project['contents']['targets']:
            target = by_signature[signature]
            kept.append(target)
            targets[target['contents']['guid']] = target['contents']
            sources[target['contents']['guid']] = os.path.join(root, 'Sources', target['contents']['name'])
        if root in own:                                         # warnings are shown for the project's own packages and hidden for all others
            for one in [project['contents'], *(by_signature[signature]['contents'] for signature in project['contents']['targets'])]:
                for settings in all_settings(one):
                    settings.pop('SUPPRESS_WARNINGS', None)
    for one in targets.values():
        as_xcode_names_it(one, products)
        for settings in all_settings(one):
            for key, value in settings.items():
                if isinstance(value, list):                     # pkg-config of this machine answered for a library that the SDK has
                    settings[key] = [word for word in value if not (isinstance(word, str) and FROM_THIS_MACHINE.match(word))]
    plugin_programs(targets)
    for one in targets.values():
        macro_foundation(one, sources[one['guid']])
    # The tools of a build plugin are named in SwiftPM's own products folder; here they are made in this build's.
    kept = json.loads(json.dumps(kept).replace(json.dumps(str(folder / '.build/out/Products'))[1:-1], '$(BUILD_DIR)'))
    return signed(kept), products


def signed(objects):
    """swift-build remembers an object by its signature, so a changed one needs another."""
    signatures = {}
    for one in sorted(objects, key=lambda one: one['type'] == 'project'):
        if one['type'] == 'project':
            one['contents']['targets'] = [signatures.get(name, name) for name in one['contents']['targets']]
        signatures[one['signature']] = '%s_flb%s' % (one['signature'], hashlib.sha1(json.dumps(one['contents'], sort_keys=True).encode()).hexdigest()[:20])
        one['signature'] = signatures[one['signature']]
    return objects


def for_ios(objects, version):
    """The packages' objects, with everything that is made for a newer iOS than VERSION made for that one (`flb build --ios`)"""
    for one in objects:
        for settings in all_settings(one['contents']) if one['type'] != 'workspace' else ():
            lower(settings, version)
    return signed(objects)


OLDEST, VERSION = 'IPHONEOS_DEPLOYMENT_TARGET', re.compile(r'\d+(\.\d+)*')


def newer(said, version):
    """Whether SAID, the text of a setting, is a newer iOS than VERSION"""
    return isinstance(said, str) and bool(VERSION.fullmatch(said)) and numbers(said) > numbers(version)


def lower(settings, version):
    settings.update({key: version for key, said in settings.items() if key.partition('[')[0] == OLDEST and newer(said, version)})


def all_settings(one):
    """Every dictionary of build settings in a project or target, those that it gives to its users too"""
    for config in one.get('buildConfigurations', []):
        yield config.setdefault('buildSettings', {})
        yield config.get('impartedBuildProperties', {}).get('buildSettings', {})


def as_xcode_names_it(one, products):
    kind, name = one.get('productTypeIdentifier'), one['guid']
    if kind in ('org.swift.product-type.library.static', 'org.swift.product-type.common.object'):
        # Both make one object file. swift-build links the objects of a package into the one program that needs them only when the type has this name.
        kind = one['productTypeIdentifier'] = 'com.apple.product-type.objfile'
    if name.startswith('PACKAGE-PRODUCT:'):
        plain = re.sub(r'(dynamic)?-product$', '', one['name'])
        if '--' not in name:                                    # the others are second forms of a static product, which only packages use
            products.setdefault(plain, name)
        one['name'] = plain
        second = re.search(r'-(-?[0-9A-Fa-f]+)-dynamic$', name)
        if second and one.get('type') != 'packageProduct':      # a name of its own, or it meets a binary framework that is called as the product
            for config in one.get('buildConfigurations', []):
                config.setdefault('buildSettings', {})['PRODUCT_NAME'] = '%s_%s_PackageProduct' % (plain, second[1])
    if kind == 'com.apple.product-type.framework':
        for settings in all_settings(one):
            for key in [key for key in settings if key.startswith('EXECUTABLE_PREFIX')]:        # SwiftPM says "lib", also for a framework
                del settings[key]
    if one.get('productReference') and kind in ('com.apple.product-type.objfile', 'com.apple.product-type.framework'):
        said = [config['buildSettings'].get('PRODUCT_NAME') for config in one.get('buildConfigurations', [])]
        product = next((text for text in said if text not in (None, '$(TARGET_NAME)')), one['name'])
        one['productReference']['name'] = one['name'] + '.o' if kind.endswith('objfile') else product + '.framework'


def plugin_programs(targets):
    """The programs that a build plugin runs are for this machine, and so is all they are made from. SwiftPM says that of macros only."""
    names = set()
    for one in targets.values():
        for task in one.get('customTasks') or []:
            tool = task.get('commandLine', [''])[0]
            if tool in MAC_TOOLS and not os.path.exists(tool):
                task['commandLine'][0] = front = str(KIT / 'swb/bin' / MAC_TOOLS[tool])
                task['inputFilePaths'] = [front if path == tool else path for path in task.get('inputFilePaths', [])]
            if task.get('commandLine', [''])[0].startswith('$(BUILD_DIR)/'):
                place = HOST_FOLDER.match(task['commandLine'][0])
                place, before = '$(BUILD_DIR)/$(CONFIGURATION)%s/' % (place[1] if place else '-' + HOST), task['commandLine'][0]
                names.add(os.path.basename(before))
                task['commandLine'][0] = place + os.path.basename(before)
                task['inputFilePaths'] = [task['commandLine'][0] if path == before else path for path in task.get('inputFilePaths', [])]
    waiting = [name for name, one in targets.items() if one.get('productTypeIdentifier') == 'com.apple.product-type.tool' and one['name'] in names]
    seen = set()
    while waiting:
        name = waiting.pop()
        if name in seen or name not in targets:
            continue
        seen.add(name)
        if targets[name].get('productTypeIdentifier') == 'com.apple.product-type.tool':
            targets[name]['productTypeIdentifier'] = 'com.apple.product-type.tool.host-build'
        for config in targets[name].get('buildConfigurations', []):
            config.setdefault('buildSettings', {})['SUPPORTED_PLATFORMS'] = ['$(HOST_PLATFORM)']
        waiting += [one['guid'] for one in targets[name].get('dependencies', [])]


def macro_foundation(one, folder):
    """On a Mac a macro can use Foundation's additions to String when anything it imports imports Foundation, on Linux it cannot. Such a macro gets the import."""
    if not any(config['buildSettings'].get('SWIFT_IMPLEMENTS_MACROS_FOR_MODULE_NAMES') for config in one.get('buildConfigurations', []) if 'buildSettings' in config) or not os.path.isdir(folder):
        return
    texts = [path.read_text(errors='replace') for path in Path(folder).rglob('*.swift')]
    if any(map(USES_FOUNDATION.search, texts)) and not any(map(IMPORTS_FOUNDATION.search, texts)):
        for config in one['buildConfigurations']:
            flags = config['buildSettings'].get('OTHER_SWIFT_FLAGS', ['$(inherited)'])
            config['buildSettings']['OTHER_SWIFT_FLAGS'] = [*(flags if isinstance(flags, list) else [flags]), '-Xfrontend', '-import-module', '-Xfrontend', 'Foundation']
