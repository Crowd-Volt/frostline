"""What a live edit is made with (the kit's compiler and linker, and three small things of our own), and how the build compiled the app's modules, from its log."""
import hashlib
import json
import os
import re
import shlex
import subprocess
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
# What only a whole build needs. The rest of a module's arguments is kept as it is. (-import-underlying-module: the module's own Objective-C half, which a patch gets with the module.)
# -vfsoverlay: a file as it was at the last build (previews.py). A live edit reads the file itself, and one that does not compile so waits for the build.
DROP = set('''-c -incremental -enable-batch-mode -save-temps -emit-dependencies -emit-module -serialize-diagnostics -emit-const-values -emit-objc-header
    -experimental-emit-module-separately -disable-cmo -validate-clang-modules-once -no-color-diagnostics -parseable-output -use-frontend-parseable-output
    -explicit-module-build -whole-module-optimization -enable-testing -warnings-as-errors -g -import-underlying-module -profile-generate -profile-coverage-mapping'''.split())
DROP_WITH_VALUE = set('''-output-file-map -emit-module-path -const-gather-protocols-list -emit-objc-header-path -clang-build-session-file -driver-use-frontend-path
    -num-threads -vfsoverlay -index-store-path -index-unit-output-path -pch-output-dir'''.split())
CALL = 'builtin-SwiftDriver -- '                                # what the engine's log has before the words of each call of the Swift compiler


class Tools:
    """Three things are built once and kept in CACHE, by what they are made from: the program that compares two versions of a file (livediff/), the library that
    the app carries (app/FLBLive.m), and the list of names that Apple's protocols ask for (asked.py)."""

    def __init__(self, kit, cache):
        self.kit, self.cache = Path(kit), Path(cache)
        self.swift, self.linker = self.kit / 'swift/usr/bin', self.kit / 'llvm23/bin/ld64.lld'
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        self.one, self.making = threading.Lock(), {}

    def ahead(self, sdk):
        """What the first edit would wait for a minute for, while the app is still being built. What goes wrong is told by whoever needs the thing."""
        try:
            self.library(sdk)
            self.requirements(sdk)
        except OSError:
            pass

    def made(self, name, sources, make):
        # A lock for each thing: the first start of an app needs the library, which is there after a second, and not the names of Apple's protocols, which take
        # half a minute.
        with self.one:
            mine = self.making.setdefault(name, threading.Lock())
        with mine:
            said = hashlib.sha256(str((self.kit / 'VERSION').read_text() if (self.kit / 'VERSION').is_file() else self.kit).encode())
            for source in (Path(source).resolve() for source in sources):       # the SDK has several names
                said.update(source.read_bytes() if source.is_file() else str(source).encode())
            path = self.cache / ('%s-%s' % (name, said.hexdigest()[:16]))
            if not path.exists():
                self.cache.mkdir(parents=True, exist_ok=True, mode=0o700)
                new = path.with_name('%s.%d' % (path.name, os.getpid()))
                make(new)
                new.replace(path)
            return path

    def run(self, *command):
        done = subprocess.run([str(word) for word in command], capture_output=True, text=True, env=self.env)
        if done.returncode:
            raise OSError('%s: %s' % (Path(str(command[0])).name, done.stderr[-1500:]))
        return done.stdout

    def livediff(self):
        host, linux = self.kit / 'swift/usr/lib/swift/host', self.kit / 'swift/usr/lib/swift/linux'
        sources = sorted((HERE / 'livediff').glob('*.swift'))
        rpath = [word for folder in (host, linux) for word in ('-Xlinker', '-rpath', '-Xlinker', folder)]
        return self.made('livediff', sources, lambda to: self.run(self.swift / 'swiftc', '-O', '-wmo', *sources, '-module-name', 'livediff', '-o', to, '-I', host, '-L', host, '-lSwiftParser', '-lSwiftSyntax', *rpath))

    def library(self, sdk):
        """FLBLive.dylib, which carry.py puts into the copy of the app"""
        source = HERE / 'app/FLBLive.m'

        def make(to):
            built = to.with_suffix('.o')
            self.run(self.swift / 'clang', '-target', 'arm64-apple-ios15.0-simulator', '-isysroot', sdk, '-fobjc-arc', '-Os', '-Wall', '-c', source, '-o', built)
            self.run(self.linker, '-arch', 'arm64', '-platform_version', 'ios-simulator', '15.0', '26.0', '-dylib', '-install_name', '@rpath/FLBLive.dylib', '-adhoc_codesign', '-syslibroot', sdk,
                     '-lSystem', '-lobjc', '-reexport_framework', 'UIKit', '-reexport_framework', 'Foundation', '-current_version', '65535', '-compatibility_version', '1',
                     '-framework', 'QuartzCore', '-framework', 'CoreGraphics', built, '-o', to)
            built.unlink()
        return self.made('FLBLive.dylib', [source, sdk], make)

    def requirements(self, sdk):
        """The names that Apple's protocols may ask for, read from the person's own SDK (20 s, once for each SDK)"""
        return self.made('requirements', [HERE / 'asked.py', *sorted((HERE / 'livediff').glob('*.swift')), sdk], lambda to: self.run('/usr/bin/python3', '-I', HERE / 'asked.py', self.livediff(), sdk, to))


def compiled(log):
    """{rule: {name, cwd, args, files, objects}} for each Swift module that the LOG of a build says it compiled"""
    found = {}
    with open(log, errors='replace') as lines:
        for line in lines:
            if CALL not in line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            head, there, tail = (event.get('commandLineDisplayString') or '').partition(CALL)
            if there:
                one = module(shlex.split(tail)[1:], re.search(r'^\s*cd (.+)$', head, re.M))
                found[event.get('ruleInfo') or one['name']] = one
    return found


def module(words, folder):
    """One call of the Swift compiler with WORDS, begun in FOLDER (what follows `cd` in the log)"""
    args, files, objects, at = [], [], None, 0
    while at < len(words):
        word = words[at]
        if word == '-output-file-map':
            objects = str(Path(words[at + 1]).parent)
        if word in DROP_WITH_VALUE or word == '-Xfrontend' and words[at + 1] == '-enable-private-imports':
            at += 2
            continue
        if word.startswith('@'):                                # a list of the files. When it is gone the target is too
            files += [re.sub(r'\\(.)', r'\1', line) for line in Path(word[1:]).read_text().splitlines() if line] if os.path.isfile(word[1:]) else []
        elif word not in DROP and not re.fullmatch(r'-j\d+', word):
            args.append(word)
        at += 1
    return dict(name=args[args.index('-module-name') + 1], cwd=shlex.split(folder[1])[0] if folder else '/', args=args, files=files, objects=objects)
