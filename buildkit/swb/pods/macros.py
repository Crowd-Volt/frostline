"""A macro plugin that an npm package has ready for a Mac alone, from the source beside it (Expo SDK 57): the short way.

A Swift package with macros names swift-syntax, and SwiftPM compiles all of that first, which takes minutes. The toolchain has it ready, for its own plugins and in the version
of its compiler (usr/lib/swift/host). So a target that needs nothing else is compiled against that. One module is missing there, SwiftCompilerPlugin, with which a plugin
listens to the compiler: CompilerPlugin.swift, one file. SwiftPM defines SWIFT_PACKAGE for all that it compiles, and a source can ask for it. In Swift 5's language mode, because a library that can change asks a `switch` in Swift 6 for the cases that may come."""
import hashlib
import json
import shutil
import struct
import subprocess
from pathlib import Path

import kept

LISTENS = Path(__file__).with_name('CompilerPlugin.swift')


def key(kit, folder):
    """All that the plugin of the package FOLDER is made from: its files, the compiler of KIT, whose libraries it needs, and the two files here"""
    files = [one for one in sorted(folder.rglob('*')) if one.is_file() and '.build' not in one.relative_to(folder).parts]
    parts = [str((kit / 'swift').resolve()), (kit / 'swift.built-from').read_text(), Path(__file__).read_text(), LISTENS.read_text()]
    return hashlib.sha256(json.dumps([*parts, *((str(one.relative_to(folder)), hashlib.sha256(one.read_bytes()).hexdigest()) for one in files)]).encode()).hexdigest()[:16]


def files(folder, module, said):
    """The Swift files of the target MODULE in the package FOLDER, or none when it needs more than swift-syntax. SAID: what `swift package dump-package` said."""
    try:
        target, = [one for one in json.loads(said)['targets'] if one['name'] == module]
        asked = [(one.get('product') or one['byName'])[0] for one in target['dependencies']]
    except (ValueError, KeyError, TypeError):
        return []
    if target.get('type') != 'macro' or not all(name.startswith('Swift') for name in asked) or any(target.get(key) for key in ('settings', 'exclude', 'sources', 'resources', 'pluginUsages')):
        return []
    return sorted((folder / (target.get('path') or 'Sources/' + module)).rglob('*.swift'))


def answers(plugin):
    """Whether PLUGIN starts and answers the first question of a compiler"""
    question = b'{"getCapability":{}}'
    try:
        done = subprocess.run([plugin], input=struct.pack('<Q', len(question)) + question, capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0 and b'getCapabilityResult' in done.stdout


def quick(swift, folder, module, work, log):
    """The plugin for the macros MODULE of the Swift package FOLDER, made in WORK with the toolchain SWIFT (its folder usr), or None: then it has to be SwiftPM.
    What the compiler says goes to LOG."""
    host, compiler = swift / 'lib/swift/host', [swift / 'bin/swiftc', '-O', '-swift-version', '5', '-DSWIFT_PACKAGE', '-parse-as-library', '-module-cache-path', work / 'modules', '-I', swift / 'lib/swift/host']
    with kept.private(log) as said:
        described = subprocess.run([swift / 'bin/swift', 'package', '--package-path', folder, '--scratch-path', work / 'described', 'dump-package'], stdout=subprocess.PIPE, stderr=said, text=True)
        sources = files(folder, module, described.stdout) if described.returncode == 0 else []
        if not sources:
            return None
        work.mkdir(parents=True, exist_ok=True)
        libraries = ['-l' + one.name[3:-3] for one in sorted(host.glob('libSwift*.so')) if (host / (one.name[3:-3] + '.swiftmodule')).is_dir()]
        for command in ([*compiler, '-wmo', '-module-name', 'SwiftCompilerPlugin', '-emit-module', '-emit-module-path', work / 'SwiftCompilerPlugin.swiftmodule', '-c', LISTENS, '-o', work / 'listens.o'],
                        [*compiler, '-I', work, '-module-name', module, '-emit-executable', *sources, work / 'listens.o', '-L', host, *libraries, '-Xlinker', '-rpath', '-Xlinker', host,
                         '-o', work / module]):
            said.flush()
            if subprocess.run(command, stdout=said, stderr=said).returncode:
                return None
    return work / module if answers(work / module) else None


def slow(swift, folder, module, work):
    """The command of SwiftPM that makes the same plugin and all of the swift-syntax that Package.resolved names, and the names that it can get"""
    shutil.rmtree(work, ignore_errors=True)
    return ([swift / 'bin/swift', 'build', '-c', 'release', '--package-path', folder, '--scratch-path', work, '--only-use-versions-from-resolved-file'],
            [work / 'release' / (module + '-tool'), work / 'release' / module])
