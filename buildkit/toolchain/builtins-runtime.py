#!/usr/bin/env python3
"""Build the kit's libclang_rt.iossim.a, the helper functions that clang calls by itself, and libclang_rt.profile_iossim.a, which a program with
-fprofile-instr-generate or code coverage needs, from LLVM's compiler-rt, without Xcode's libraries. With the SDK of an iPhone: libclang_rt.ios.a and libclang_rt.profile_ios.a.

`if #available` in Objective-C is a call to __isPlatformVersionAtLeast, dividing two complex numbers is one to __divsc3 or __divdc3. On a Mac such functions
come from the libclang_rt.iossim.a (or .ios.a) in Xcode, which clang adds to each link; here they come from LLVM's own source.

Which files: LLVM's own list, without those that its list for arm64 says the system has, and without those that the SDK's library has (multiplying). flb names
this archive before the system's library, so one that is in both would come from here and not from the system as on a Mac. Every function but the first is
weak: an app that links everything it is given (-all_load) and brings one of them itself keeps its own."""
import argparse
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'swb'))
import platforms  # noqa: E402

LISTS = 'GENERIC_SOURCES', 'BF16_SOURCES'
MORE = ('clear_cache.c',)               # stands in a condition of its own
AVAILABLE = 'os_version_check.c'        # what `if #available` calls; not weak, as in Xcode's
# as cmake/Modules/CompilerRTDarwinUtils.cmake has them, so that the last digit comes out as with LLVM's own build (it lets clang fuse a multiplication and an addition)
TARGET = 'arm64-apple-ios12.0'
FLAGS = ['-fPIC', '-O3', '-fvisibility=hidden', '-DVISIBILITY_HIDDEN', '-w', '-fomit-frame-pointer', '-DCOMPILER_RT_HAS_FLOAT16']


def run(command):
    subprocess.run([str(word) for word in command], check=True)


def sources(text, system):
    """The files to build: those of LISTS in TEXT (compiler-rt's CMakeLists.txt) that SYSTEM, the names the system's library has, leaves."""
    found = []
    for name in LISTS:
        match = re.search(r'set\(%s\s+([^)$]*)\)' % name, text)
        if not match:
            raise ValueError('compiler-rt %s is absent' % name)
        found += match[1].split()
    if any(not re.fullmatch(r'[a-z0-9_]+\.c', name) for name in found):
        raise ValueError('unsupported compiler-rt source list')
    return [name for name in dict.fromkeys([*found, *MORE]) if name != AVAILABLE and name[:-2] not in system]


def of_the_system(text, system='arm64-ios-simulator'):
    """The helpers that TEXT, the SDK's libSystem.tbd, has for SYSTEM (platforms.py), by the names of their files"""
    found = set()
    for block in re.finditer(r'- targets:\s*\[([^\]]*)\]((?:\n\s+[\w-]+:\s*\[[^\]]*\])+)', text):
        if system in re.split(r'[\s,]+', block[1]):
            found |= set(re.findall(r'\b___(\w+)', block[2]))
    if not found:
        raise ValueError('the SDK\'s libSystem.tbd names nothing for %s' % system)
    return found


def defined(nm, objects):
    """[(symbol, whether it is weak)] of what OBJECTS define for others"""
    said = subprocess.check_output([str(nm), '--defined-only', '--extern-only', '--format=darwin', '-A', *map(str, objects)], text=True)
    return [(rest.split()[-1], 'weak' in rest) for _, _, rest in (line.partition(': ') for line in said.splitlines())]


def profile_sources(text):
    """The files that TEXT, the CMakeLists.txt of compiler-rt's profiling library, names"""
    match = re.search(r'set\(PROFILE_SOURCES\s+(.*?)\)', text, re.S)
    names = match[1].split() if match else []
    if not names or any(not re.fullmatch(r'[A-Za-z0-9_]+\.(c|cpp)', name) for name in names):
        raise ValueError('unsupported list of compiler-rt profile sources')
    return names


def build_profile(tools, target, sdk, root, work, archive):
    objects = []
    for name in profile_sources((root / 'lib/profile/CMakeLists.txt').read_text()):
        objects.append(work / (name + '.profile.o'))
        run([tools / 'clang', *(['-nostdinc++'] if name.endswith('.cpp') else []), '-target', target, '-isysroot', sdk, '-I', root / 'include', '-I', root / 'lib', '-O2', '-fPIC',
             '-fvisibility=hidden', '-fno-stack-protector', *('-DCOMPILER_RT_HAS_%s=1' % one for one in ('ATOMICS', 'FCNTL_LCK', 'FLOCK', 'UNAME')),
             '-c', root / 'lib/profile' / name, '-o', objects[-1]])
    run([tools / 'llvm-ar', 'rcs', work / archive.name, *objects])
    (work / archive.name).chmod(0o644)
    (work / archive.name).replace(archive)


def build(kit, sdk, packed, archive, profile):
    tools, platform = kit / 'swift/usr/bin', platforms.of(sdk)
    target = TARGET + platform.end
    with tempfile.TemporaryDirectory(prefix='builtins-', dir=archive.parent) as folder:
        work = Path(folder)
        with tarfile.open(packed) as tar:
            tar.extractall(work, members=[one for one in tar if re.search('/lib/(builtins|profile)/|/lib/[^/]*$|/include/', one.name)], filter='data')
        root = next(work.glob('*/lib/builtins'))
        system = {name for file in ('ios7-arm64.txt', platform.excluded) for name in (root / 'Darwin-excludes' / file).read_text().split()}
        system |= of_the_system((sdk / 'usr/lib/libSystem.tbd').read_text(), platform.system)
        names = sources((root / 'CMakeLists.txt').read_text(), system)
        objects = [work / (name[:-2] + '.o') for name in names]

        def compiled(weak):
            (work / 'weak.h').write_text(''.join('#pragma weak %s\n' % name for name in weak))
            for name, out in zip(names, objects):
                run([tools / 'clang', '-target', target, *FLAGS, '-isysroot', sdk, '-include', work / 'weak.h', '-c', root / name, '-o', out])
            return defined(tools / 'llvm-nm', objects)
        strong = [name[1:] for name, weak in compiled(()) if not weak]
        strong = [name for name, weak in compiled(strong) if not weak]
        if strong:
            raise ValueError('these helper functions could take an app\'s own away: ' + ' '.join(strong))
        available = work / 'os_version_check.o'
        run([tools / 'clang', '-target', target, '-isysroot', sdk, '-O2', '-c', root / AVAILABLE, '-o', available])
        pending = work / archive.name
        run([tools / 'llvm-ar', 'rcs', pending, available, *objects])
        pending.chmod(0o644)
        pending.replace(archive)
        build_profile(tools, target, sdk, root.parents[1], work, profile)
    print('builtins-runtime: %s, %d files' % (archive.name, len(objects) + 1))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--kit', type=Path, required=True)
    parser.add_argument('--sdk', type=Path, required=True)
    parser.add_argument('--source', type=Path, required=True, help='compiler-rt\'s source archive, checked by setup.sh')
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--profile', type=Path, required=True, help='where the library for profiling goes')
    args = parser.parse_args()
    build(args.kit.resolve(), args.sdk.resolve(), args.source, args.archive, args.profile)
