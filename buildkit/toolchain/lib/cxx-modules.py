#!/usr/bin/env python3
"""Make Swift's two modules for C++, Cxx and CxxStdlib, for the platform of the SDK (platforms.py).

A compiler that is told to read C++ (-cxx-interoperability-mode) imports them by itself: String(std::string) and std.vector as a Swift collection are theirs.
Swift's archive for Linux has them for Linux alone. Here they are compiled from Swift's own source, at the version of the compiler, with the user's SDK, into
the place where the compiler and the linker look:
    KIT/darwin-resource/PLATFORM/{Cxx,CxxStdlib}.swiftmodule, libswift{Cxx,CxxStdlib}.a and the module map of the C++ library

usage: cxx-modules.py KIT SDK SOURCE FLAGS
SOURCE is a checkout of Swift; FLAGS are those that Swift gives its whole standard library (stdlib/cmake/modules/SwiftSource.cmake), from versions.env."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path[:0] = [str(one / 'swb') for one in Path(__file__).resolve().parents[1:3]]       # in the kit, or in the source
import platforms  # noqa: E402

SHIMS = 'libcxxshim.h', 'libcxxstdlibshim.h', 'libcxxshim.modulemap'


def own_features(cmake):
    """the experimental features that a CMakeLists.txt of Swift turns on for its module"""
    return [word for name in re.findall(r'^\s*-enable-experimental-feature\s+(\w+)\s*$', cmake.read_text(), re.M) for word in ('-enable-experimental-feature', name)]

# what Apple's clang does by itself; swb/bin/fl-clang says what each is
LIKE_APPLE = ('-fclang-abi-compat=4.0', '-fno-strict-return', '-fno-assume-unique-vtables', '-fno-sized-deallocation', '-fcommon')


def availability(macros):
    """Swift's names for its own releases ("SwiftStdlib 6.2:iOS 26.0"). Without them an app for an older iOS could not use the modules."""
    lines = (line.strip() for line in macros.read_text().splitlines())
    return [word for line in lines if line and line[0] != '#' for word in ('-Xfrontend', '-define-availability', '-Xfrontend', line)]


def main():
    kit, sdk, source = (Path(one).resolve() for one in sys.argv[1:4])
    platform, code, resources = platforms.of(sdk), source / 'stdlib/public/Cxx', kit / 'darwin-resource'
    out, work = resources / platform.name, source / 'made'
    common = ['-parse-as-library', '-target', 'arm64-apple-ios13.0' + platform.end, '-sdk', sdk, '-resource-dir', resources, '-I', resources / 'shims',
              '-emit-module', '-emit-object', '-whole-module-optimization', '-static', '-swift-version', '5', '-O', '-cxx-interoperability-mode=default',
              *(word for one in LIKE_APPLE for word in ('-Xcc', one)), '-runtime-compatibility-version', 'none', *sys.argv[4].split(), *availability(source / 'utils/availability-macros.def')]
    out.mkdir(parents=True, exist_ok=True)
    for name in SHIMS:
        shutil.copyfile(code / 'cxxshim' / name, out / name)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    for name, files, more in (
            ('Cxx', sorted(code.glob('*.swift')), ['-enable-library-evolution', '-Xcc', '-nostdinc++', *own_features(code / 'CMakeLists.txt')]),
            ('CxxStdlib', [code / 'std' / one for one in ('std.swift', 'Chrono.swift', 'String.swift')],
             ['-I', work, '-Xcc', f'-fmodule-map-file={out / SHIMS[2]}', *own_features(code / 'std/CMakeLists.txt'), '-disable-upcoming-feature', 'MemberImportVisibility'])):
        # The names are relative: an object records a hash of them, and the same input is to give the same file in every folder.
        subprocess.run([kit / 'swift/usr/bin/swiftc', *common, *more, '-module-name', name, '-module-link-name', f'swift{name}', '-emit-module-path', f'{name}.swiftmodule',
                        '-o', f'{name}.o', *(os.path.relpath(one, work) for one in files)], check=True, cwd=work)
        archive, module = out / f'libswift{name}.a', out / f'{name}.swiftmodule'
        archive.unlink(missing_ok=True)
        subprocess.run([kit / 'swift/usr/bin/llvm-ar', 'rcs', archive, work / f'{name}.o'], check=True)
        shutil.rmtree(module, ignore_errors=True)
        module.mkdir()
        shutil.copyfile(work / f'{name}.swiftmodule', module / ('arm64-apple-ios%s.swiftmodule' % platform.end))


if __name__ == '__main__':
    main()
