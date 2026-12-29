"""Kotlin/Native on arm64 Linux: where the two compilers come from, and the link of one framework for the simulator.

JetBrains makes no Kotlin/Native for this machine. Its compiler is a program in Java, though. Native are five small libraries beside it, and two of them, LLVM and
clang, are needed for a link alone. So two compilers share the work:

  compiles()  makes the project's klibs, the libraries of Kotlin: the project's own version, so that its compiler plugins (Compose, serialization) fit. It is
              JetBrains' distribution for Linux on x86_64, with the small libraries of the arm64 build below in the place of its own.
  links()     makes the framework of the klibs. It is the arm64 build of 2.4.21 that the company voize publishes on GitHub, or JetBrains' own 2.5.0 over the native
              libraries of that build (pins.json says why they fit). A compiler reads the klibs of an older Kotlin and refuses those of a newer one.

The one that links believes that it runs on a Mac with Apple silicon, the only kind that it links for iOS on. It finds there what it looks for: iOS's own part of
Kotlin's runtime, out of JetBrains' distribution for the Mac, the kit's linker and libtool as `ld` and `libtool`, and the user's SDK. It gives the framework no
debug information, at which the LLVM for Linux stops.

Everything is fetched once, checked against pins.json, and kept in store(). By hand, to have it before a build without a network:

  python3 native.py X.Y.Z      fetch what a project with Kotlin X.Y.Z needs

Written after tools/launcher/core/src/dev/build/kmp.rs of x86sim (NOTICE)."""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

HERE, KIT = Path(__file__).resolve().parent, Path(__file__).resolve().parents[2]
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))
from listen import Fail, say  # noqa: E402

PINS = json.loads((HERE / 'pins.json').read_text())
ARM = PINS['arm64']['version']
OLDEST = (2, 1)                     # before it Kotlin compiles for iOS on a Mac alone, whatever it is told
INTEROP = (2, 4)                    # the oldest that reads all of what the cinterop of 2.4.21 writes; for 2.3 it leaves out the functions that a header or a .def file defines
TARGET = 'ios_simulator_arm64'
READY, KEPT = TARGET + '-gSTATIC-system', TARGET + 'STATIC-system'      # folders of compiled libraries. The compiler has one for each kind of link: with debug information and without
DONE = '.complete'
CALLBACKS, OLD_CALLBACKS = 'libkotlinxcinteropjvmcallbacks.so', 'libcallbacks.so'       # one library; its name until Kotlin 2.4.20
LLVM, CLANG = 'libllvmstubs.so', 'libclangstubs.so'                                     # only a link and cinterop load these two
OFFLINE = 'FLB_KOTLIN_OFFLINE'


def store():
    """Where all of it lies: flb's cache, or the folder in the home when that is closed to others. Nobody else has to read it."""
    return Path(os.environ.get('FLB_CACHE') or Path.home() / '.cache/flb').resolve() / 'kotlin'


# ---------------------------------------------------------------- which versions
def numbers(version):
    """(major, minor) of a version of Kotlin, or None"""
    found = re.match(r'(\d+)\.(\d+)', version or '')
    return (int(found[1]), int(found[2])) if found else None


def linking():
    """The versions that link here, the oldest first"""
    return sorted([ARM, *PINS['arm64']['fitted']], key=numbers)


def linker_for(version):
    """The oldest one that reads what Kotlin VERSION makes. Stops when none does, or when VERSION cannot be had at all."""
    known = numbers(version)
    if not known:
        raise Fail('%r is no version of Kotlin' % version)
    if known < OLDEST:
        raise Fail('the project uses Kotlin %s. A Kotlin before %d.%d compiles for iOS on a Mac alone; raise the version in its build files, 2.1.21 is the nearest one' % (version, *OLDEST))
    found = next((one for one in linking() if numbers(one) >= known), None)
    if not found:
        raise Fail('the project uses Kotlin %s, and Kotlin up to %d.%d can be linked on this machine: JetBrains has no Kotlin/Native for arm64 Linux, and an older one cannot read the libraries '
                   'of a newer. Set the version to %s in its build files if the project allows it' % (version, *numbers(linking()[-1]), linking()[-1]))
    for section, name in (('kotlin', version), ('mac', found)):
        if name != ARM or section == 'mac':
            pin(section, name)
    return found


def pin(section, name):
    """The sha256 of a file in pins.json. Without one nothing is fetched."""
    if name not in PINS[section]['sha256']:
        raise Fail('the project uses Kotlin %s, whose checksum these tools do not have. `python3 %s %s` adds a version that was published after them' % (name, HERE / 'pin_version.py', name)
                   if section == 'kotlin' else 'swb/kotlin/pins.json has no sum for %s' % name)
    return PINS[section]['sha256'][name]


# ---------------------------------------------------------------- downloads
def fetch(url, sha, path):
    """URL as the file PATH. Nothing stays when it is another file than the one that is pinned."""
    path = Path(path)
    if os.environ.get(OFFLINE) == '1':
        raise Fail('%s=1 says that there is no network, and %s is not in %s. `python3 %s X.Y.Z` fetches it before the build, with the version of Kotlin that the project uses'
                   % (OFFLINE, url.rpartition('/')[2], store(), HERE / 'native.py'))
    try:
        if subprocess.run(['curl', '-fsSL', '--retry', '3', '--proto', '=https', '-o', str(path), url], stdin=subprocess.DEVNULL).returncode:
            raise Fail('could not fetch %s' % url)
        with open(path, 'rb') as stream:
            found = hashlib.file_digest(stream, 'sha256').hexdigest()
        if found != sha:
            raise Fail('%s has another sha256 than the one that is pinned: %s and not %s' % (url, found, sha))
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def unpack(archive, folder, *options):
    """The .tar.gz ARCHIVE in FOLDER, without the archive's own first folder. The archive goes."""
    folder.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(['tar', '-xzf', str(archive), '--strip-components=1', '-C', str(folder), *options])
    archive.unlink(missing_ok=True)
    if done.returncode:
        raise Fail('%s could not be unpacked; is the disk full?' % archive.name)


@contextlib.contextmanager
def locked(path, wait=True):
    """Hold the lock PATH; without WAIT say whether it was free"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600), 'w') as held:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True


def made_once(folder, make):
    """FOLDER as MAKE(path) fills it: one at a time, and there under its name only when it is whole. What was killed on the way begins anew."""
    if (folder / DONE).is_file():
        return folder
    with locked(folder.with_name('.%s.lock' % folder.name)):
        if not (folder / DONE).is_file():
            part = folder.with_name('.%s.part' % folder.name)
            shutil.rmtree(part, ignore_errors=True)
            try:
                make(part)
                (part / DONE).touch()
            except BaseException:
                shutil.rmtree(part, ignore_errors=True)
                raise
            shutil.rmtree(folder, ignore_errors=True)
            part.rename(folder)
    return folder


def copy(source, folder):
    """SOURCE as FOLDER, with hard links: it is large. Whoever changes a file there puts a new one in its place."""
    if subprocess.run(['cp', '-al', str(source), str(folder)], stderr=subprocess.DEVNULL).returncode:
        shutil.rmtree(folder, ignore_errors=True)
        subprocess.run(['cp', '-a', str(source), str(folder)], check=True)


# ---------------------------------------------------------------- the native libraries
def functions(data):
    """{name: where its address and size stand} of the functions that the ELF library DATA gives to others"""
    if data[:6] != b'\x7fELF\x02\x01':
        raise Fail('a native library of Kotlin is no 64-bit ELF file')
    at, = struct.unpack_from('<Q', data, 0x28)
    size, count = struct.unpack_from('<HH', data, 0x3a)
    sections = [struct.unpack_from('<IIQQQQIIQQ', data, at + number * size) for number in range(count)]
    symbols = next(one for one in sections if one[1] == 11)             # .dynsym; the section with its names is the one that it links to
    names, found = sections[symbols[6]][4], {}
    for entry in range(symbols[4], symbols[4] + symbols[5], 24):
        name, _, _, section = struct.unpack_from('<IBBH', data, entry)
        if section:
            found[data[names + name:data.index(b'\0', names + name)].decode()] = entry + 8
    return found


def stand_in(ours, theirs):
    """Put the library OURS in the place of THEIRS, which is for another processor. It has to have every function that Java can ask THEIRS for."""
    missing = {name for name in functions(theirs.read_bytes()) if name.startswith('Java_')} - set(functions(ours.read_bytes()))
    if missing:
        raise Fail('%s of the arm64 build has no %s, which this version of Kotlin needs' % (ours.name, ', '.join(sorted(missing)[:3])))
    theirs.unlink()                                                     # not written through: it can be a hard link
    shutil.copyfile(ours, theirs)


def renamed(data, same):
    """The library DATA in which the function NAME is the one that was called OLD, for each {NAME: OLD} of SAME. Only the addresses in the table of names change."""
    at, made = functions(data), bytearray(data)
    lacks = sorted({name for pair in same.items() for name in pair} - set(at))
    if lacks:
        raise Fail('the LLVM library of the arm64 build has no %s' % ', '.join(lacks))
    for name, old in same.items():
        made[at[name]:at[name] + 16] = data[at[old]:at[old] + 16]
    return bytes(made)


# ---------------------------------------------------------------- the compilers
def arm64_build():
    """The Kotlin/Native for arm64 Linux"""
    def make(folder):
        name = 'kotlin-native-prebuilt-linux-aarch64-%s.tar.gz' % ARM
        say('Kotlin/Native %s for arm64 Linux, an unofficial build: about 200 MB, once' % ARM)
        folder.mkdir(parents=True)
        fetch(PINS['arm64']['url'] + name, pin('arm64', name), folder / 'fetched')
        unpack(folder / 'fetched', folder)
    return made_once(store() / ('arm64-' + ARM), make)


def compiles(version):
    """The Kotlin/Native of VERSION that makes klibs. What it holds for other systems is left out."""
    base = arm64_build()
    if version == ARM:
        return base

    def make(folder):
        say('Kotlin/Native %s, the version that the project uses: about 220 MB, once' % version)
        folder.mkdir(parents=True)
        fetch(PINS['kotlin']['url'].format(version), pin('kotlin', version), folder / 'fetched')
        unpack(folder / 'fetched', folder, *('--exclude=*/klib/' + one for one in ('cache', 'platform/mingw_*', 'platform/android_*', 'platform/linux_*')))
        for library in sorted((folder / 'konan/nativelib').iterdir()):
            if library.name not in (LLVM, CLANG):
                ours = base / 'konan/nativelib' / (CALLBACKS if library.name == OLD_CALLBACKS else library.name)
                if not ours.is_file():
                    raise Fail('the arm64 build has no %s, which Kotlin %s loads' % (library.name, version))
                stand_in(ours, library)
    return made_once(store() / ('compiles-' + version), make)


def links(version):
    """The Kotlin/Native of VERSION, one of linking(), that makes frameworks: with iOS's part of the runtime out of the distribution for the Mac, where it alone is, and Kotlin's own libraries
    and iOS's as JetBrains compiled them there"""
    def make(folder):
        base = arm64_build()
        copy(compiles(version), folder)
        (folder / DONE).unlink()
        fit = PINS['arm64']['fitted'].get(version)
        if fit:
            shutil.rmtree(folder / 'konan/nativelib')
            shutil.copytree(base / 'konan/nativelib', folder / 'konan/nativelib')
            library, prefix = folder / 'konan/nativelib' / LLVM, fit['prefix']
            library.write_bytes(renamed(library.read_bytes(), {prefix + name: prefix + old for name, old in fit['renamed'].items()}))
        say('Kotlin/Native %s for the Mac, for its iOS runtime: about 300 MB, once' % version)
        fetched, runtime = folder / 'fetched', folder / 'konan/targets' / TARGET
        fetch(PINS['mac']['url'].format(version), pin('mac', version), fetched)
        unpack(fetched, folder, '--wildcards', '*/konan/targets/' + TARGET, '*/klib/cache/' + READY)
        if not runtime.is_dir() or not any(runtime.iterdir()):
            raise Fail('the distribution of Kotlin/Native %s for the Mac has no runtime for %s' % (version, TARGET))
    return made_once(store() / ('links-' + version), make)


def libraries():
    """The LLVM and the libffi that the compiler links with, in a folder as it keeps them"""
    folder = store() / 'data/dependencies'
    for name in PINS['arm64']['deps']:
        def make(part, name=name):
            say('%s for Kotlin/Native: once' % name)
            part.mkdir(parents=True)
            fetch(PINS['arm64']['url'] + name + '.tar.gz', pin('arm64', name + '.tar.gz'), part / 'fetched')
            unpack(part / 'fetched', part)
        made_once(folder / name, make)
        extracted(folder, name)
    return folder


def extracted(folder, name):
    """Write NAME into the list by which the compiler knows what it need not fetch"""
    listed = folder / '.extracted'
    with locked(folder / '.extracted.lock'):
        text = listed.read_text() if listed.is_file() else ''
        if name not in text.splitlines():
            part = folder / '.extracted.part'
            part.write_text(text + name + '\n')
            part.replace(listed)


def prepare(version):
    """Fetch what a project with Kotlin VERSION needs. Returns the folder of the compiler for its klibs."""
    links(linker_for(version))
    libraries()
    return compiles(version)


# ---------------------------------------------------------------- the link
def link(at, to):
    """AT as a link to TO, without a moment in which there is none: another build may be reading it"""
    if not at.is_symlink() or os.readlink(at) != str(to):
        part = at.with_name('.%s.%d' % (at.name, os.getpid()))
        part.unlink(missing_ok=True)
        part.symlink_to(to)
        part.replace(at)


def apple(sdk):
    """(folder, the name of the toolchain in it, that of the SDK): the parts of Xcode that the compiler looks for. A kit and an SDK have their own."""
    runtime, folder = (KIT / 'sdk/default/libclang_rt.iossim.a').resolve(), libraries()
    if not runtime.is_file():
        raise Fail('the kit %s has no %s; run toolchain/setup.sh again' % (KIT, runtime.name))
    mark = hashlib.sha256('\0'.join(map(str, (KIT, sdk, runtime))).encode()).hexdigest()[:12]
    toolchain, system = 'flb-toolchain-' + mark, 'flb-sdk-' + mark
    with locked(folder / '.apple.lock'):
        (folder / toolchain / 'usr/bin').mkdir(parents=True, exist_ok=True)
        (folder / toolchain / 'usr/lib/clang/flb/lib/darwin').mkdir(parents=True, exist_ok=True)
        for name, tool in (('ld', 'ld64'), ('libtool', 'libtool')):
            link(folder / toolchain / 'usr/bin' / name, KIT / 'swb/bin' / tool)
        link(folder / toolchain / 'usr/lib/clang/flb/lib/darwin' / runtime.name, runtime)
        link(folder / system, sdk)
    extracted(folder, toolchain)
    extracted(folder, system)
    return folder, toolchain, system


def on_a_mac(version, program, sdk):
    """(the first words of the command PROGRAM of the compiler VERSION, which then believes that it runs on a Mac, what it is told of Xcode, the folder with that)"""
    folder, toolchain, system = apple(sdk)
    llvm, ffi = PINS['arm64']['deps']
    # The compiler takes only an LLVM and a libffi that it knows by name. JetBrains' own does not know those for arm64 Linux, so they are named to it as known.
    properties = {'llvmHome.macos_arm64': llvm, 'libffiDir.macos_arm64': ffi, 'dependencies.macos_arm64': '%s %s' % (llvm, ffi), 'dependencies.macos_arm64-' + TARGET: '',
                  'targetToolchain.macos_arm64-' + TARGET: toolchain, 'additionalToolsDir.macos_arm64': toolchain, 'targetSysRoot.' + TARGET: system,
                  'predefinedLlvmDistributions': llvm, 'predefinedLibffiVersions': ffi}
    words = [str(links(version) / 'bin' / program), '-Dos.name=Mac OS X', '-Dos.arch=arm64',
             '-Djdk.util.jar.enableMultiRelease=false']                 # Java's own way to call C, in the newer classes of the compiler, would choose another system's rules
    return words, ';'.join('%s=%s' % one for one in properties.items()), str(folder.parent)


def command(version, name, static, inputs, out, sdk, optimized, kept=None):
    """The command that links NAME.framework into the folder OUT from INPUTS, the words that name its klibs and what the project asks for. With KEPT, (the folder of
    keep(), where Gradle has the libraries of others or None), the compiler takes the libraries that are compiled, and compiles those of others for the next time."""
    words, properties, data = on_a_mac(version, 'kotlinc-native', sdk)
    flags, more = ['-Xadd-light-debug=disable', *PINS['arm64']['fitted'].get(version, {}).get('flags', ())], []
    if kept:                                                            # these flags again for the libraries, which the compiler does not give them by itself
        properties += ';additionalCacheFlags.%s=%s' % (TARGET, ' '.join(flags))
        more = ['-Xauto-cache-dir=%s' % kept[0], *('-Xauto-cache-from=%s' % one for one in (kept[1], links(version) / 'klib') if one)]
    return [*words, '-Xoverride-konan-properties=' + properties, '-Xkonan-data-dir=' + data, *['-opt'] * optimized, *more,
            flags[0], '-produce', 'framework', '-target', TARGET, '-module-name', name, '-o', str(Path(out) / name), *inputs, *flags[1:], *['-Xstatic-framework'] * static]


def keep(version, others, link):
    """Do LINK(folder), which returns the exit status of the compiler VERSION, with the FOLDER where that keeps the libraries it has compiled, OTHERS, those that Gradle fetched. The first
    link with a library compiles it whole, which is minutes for Compose, and each later one takes it from there: a changed line is linked in seconds. Kotlin's plugin does this on a Mac.
    Kotlin's own libraries and iOS's come compiled. True when the link went, None when another build has the folder at this moment."""
    folder = store() / ('kept-' + version)
    half, known, own = folder / '.half-made', folder / '.known', links(version) / 'klib/cache'
    with locked(folder.with_name('.%s.lock' % folder.name), wait=False) as free:
        if not free:
            return None
        if half.is_file():                                              # the compiler takes what an ended link left there for whole
            for one in (folder, *(one for one in own.glob(TARGET + '*') if one.name != READY)):
                shutil.rmtree(one)
        folder.mkdir(parents=True, exist_ok=True)
        had = known.read_text().splitlines() if known.is_file() else []
        new = sorted(set(others) - set(had))
        if new:
            say('Kotlin/Native %s compiles what Gradle fetched (%d) once and keeps it. That can take minutes; a changed line takes seconds from then on' % (version, len(new)))
        half.touch()
        if (own / READY).is_dir() and not (own / KEPT).is_dir():        # JetBrains compiled them with debug information, which changes nothing in how they are called
            copy(own / READY, own / KEPT)
        status = link(folder)
        if status in (0, 1, 2):                                         # it ended by itself, and took away what it could not finish
            half.unlink()
        if status == 0:
            known.write_text('\n'.join([*had, *new]))
        return status == 0


def headers(version, words, out, sdk):
    """The command that reads headers of C and Objective-C for a project with Kotlin VERSION and writes the klib OUT, by which Kotlin calls them. The compiler that links does it:
    the project's own can number clang's functions in another way than the native library that is here."""
    if numbers(version) < INTEROP:
        raise Fail('the project uses Kotlin %s and calls C or Objective-C through cinterop. That can be built here with Kotlin %d.%d and newer' % (version, *INTEROP))
    first, properties, data = on_a_mac(linker_for(version), 'cinterop', sdk)
    return [*first, '-Xoverride-konan-properties', properties, '-Xkonan-data-dir', data, '-target', TARGET, '-o', str(out), *words]


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1].startswith('-'):
        sys.exit(__doc__)
    try:
        print(prepare(sys.argv[1]))
    except Fail as error:
        sys.exit('error: %s' % error)
