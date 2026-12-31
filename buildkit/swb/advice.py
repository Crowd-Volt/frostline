"""What a person can do next when a build has stopped. The errors stand above it and say what is wrong; this says what helps, in a sentence or two, and only what can be
seen in the project's files or in the log. Where nothing is known it is silent. swb/pods/refused.py and swb/flutter/app.py know more about their own."""
import itertools
import os
import plistlib
import re
import shlex
import subprocess
from pathlib import Path
from xml.etree import ElementTree

import packages
from listen import ELSEWHERE, read_json

FIRST_PHONE = '26.5'                                            # the oldest iOS that Frostline has

# ---------------------------------------------------------------- a file that the project names and does not have
FILES_GONE = re.compile(r"Build input files? cannot be found: (.+?)\. Did you forget")
FILE_GONE = re.compile(r"There is no XCFramework found at '([^']+)'|the expected library (/.+?) was not found in |local binary target '[^']+' at '([^']+)' does not contain a binary artifact"
                       r"|Unable to open base configuration reference file '([^']+)'")
KOTLINS_LIBRARY = re.compile(r"Could not find '([^'/]+\.a)' binary in neither of \[(/[^\]]+)\]")
NO_HEADER = re.compile(r"^(/[^\n]*?):\d+:\d+: error: '([^'\n]+\.(?:h|hpp))' file not found", re.M)
NO_SYMBOL = re.compile(r'ld64\.lld: error: undefined symbol: ([A-Za-z]\w*)$', re.M)      # a name in C: those of Swift, C++ and Objective-C have other signs in them
AS_THEY_SAY = 'These places in the project speak of it: %s. Do what they say, then build again'
NOT_THE_PROJECTS = {'Pods', 'node_modules', '.build', '.symlinks', '.pub-cache'}
SKIP = NOT_THE_PROJECTS | {'.git', 'build', 'DerivedData', '.dart_tool', 'Carthage', 'vendor'}
TELLS = {'.md', '.txt', '.rst', '.sh', '.py', '.rb', '.js', '.mjs', '.yml', '.yaml', '.toml', '.mk', ''}
PROGRAMS = {'.dart', '.swift', '.ts', '.cjs', '.kts', '.go', '.pl', '.lua'}, {'script', 'scripts', 'tool', 'tools', 'ci', 'hack'}      # the first are code of the app too, but not in such a folder
ONLY_NAME = {'project.yml', 'project.yaml', 'pubspec.yaml', 'Podfile', '.gitignore', 'LICENSE', 'NOTICE'}      # they ask for a file and do not say where it comes from
LEGAL = re.compile(r'licen[cs]e|notice|credits|acknowledge?ment|third.?party', re.I)      # these name every library, and not how it gets here
LEAD = re.compile(r'readme|contributing|building|development|setup|install|makefile|justfile|bootstrap', re.I)
EXAMPLE = re.compile(r'example|sample|template|dist\b|placeholder|dummy', re.I)
LIBRARIES = ('.xcframework', '.framework', '.a')
NAME_OF_ITS_OWN = re.compile(r'[a-z][A-Z]|[A-Za-z]{3}[-_.\d]')     # of a folder: core-sdk, CoreKit. Many a page speaks of Shared or Models and means something else, so those need the folder above


def top_of(folder):
    """The repository that FOLDER is a part of, else FOLDER itself"""
    folder = Path(folder).resolve()
    return next((one for one in (folder, *folder.parents) if (one / '.git').exists()), folder)


def ignored(top, path):
    """The .gitignore that leaves PATH out of the repository, by its name there. Git answers that; without Git or a repository nobody does."""
    try:
        said = subprocess.run(['git', '-C', str(top), 'check-ignore', '-v', '--no-index', '--', str(path)], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.match(r'([^:]+):\d+:([^\t]*)\t', said.stdout) if said.returncode == 0 else None
    return found[1] if found and not found[2].startswith('!') and not found[1].startswith('/') else None


def files(top, deep, wanted, most=4000):
    """The project's own files for which WANTED says yes, none of a package: at most DEEP folders below TOP"""
    found, level = [], [top]
    for _ in range(deep + 1):
        below = []
        for one in (one for folder in level for one in sorted(folder.iterdir())):
            if one.is_symlink() or one.name in SKIP or len(found) >= most or not os.access(one, os.R_OK | os.X_OK * one.is_dir()):      # a database's folder can be another account's
                continue
            if one.is_dir():
                below.append(one)
            elif one.is_file() and wanted(one) and one.stat().st_size < 1 << 24:       # a pipe or a socket has no end
                found.append(one)
        level = below
    return found


def pages(top, near=None):
    """The project's own pages and scripts, those in the folder NEAR first and then those that tell how it is built"""
    found = files(top, 3, lambda one: one.name not in ONLY_NAME and (one.suffix.lower() in TELLS or one.suffix in PROGRAMS[0] and not PROGRAMS[1].isdisjoint(one.relative_to(top).parts[:-1])))
    return sorted((one for one in found if not LEGAL.search(str(one.relative_to(top)))), key=lambda one: (one.parent != near, not LEAD.search(one.name), len(one.relative_to(top).parts)))


def who_names(top, words, near=None, most=3):
    """Where the pages and scripts of the project speak of one of WORDS, as 'README.md:12': the first place in each file, of the first word that it has. Those that have the
    first word, the name itself, go before all others."""
    asked, found = [re.compile(r'(?<![\w-])%s\b' % re.escape(word)) for word in words], []
    for one in pages(top, near):
        text = one.read_text(errors='replace')
        at, said = (0, None) if '\0' in text else next(((at, said) for at, said in enumerate(one.search(text) for one in asked) if said), (0, None))
        found += [(at > 0, '%s:%d' % (one.relative_to(top), text.count('\n', 0, said.start()) + 1))] if said else []
        if sum(not later for later, _ in found) == most:
            break
    return [one for _, one in sorted(found, key=lambda one: one[0])][:most]


def beside(path):
    """A file in the folder of PATH that shows what belongs into PATH: Keys.swift.example, Secrets.sample.plist"""
    if not path.parent.is_dir():
        return None
    return next((one.name for one in sorted(path.parent.iterdir()) if one != path and one.name.lower().startswith(path.stem.lower()) and EXAMPLE.search(one.name[len(path.stem):])), None)


def names_of(names, most=3):
    names = list(dict.fromkeys(map(str, names)))
    return ', '.join(names[:most]) + (' and %d more' % (len(names) - most) if len(names) > most else '')


def do_as_they_say(top, words, near=None):
    told = who_names(top, words, near)
    return AS_THEY_SAY % ', '.join(told) if told else 'No page and no script of the project says where it comes from: ask its author'


def of_gradle(top, library):
    """The file for Gradle that makes LIBRARY out of Kotlin, in a project with Kotlin Multiplatform, or None"""
    own = files(top, 3, lambda one: one.name.endswith(('.gradle', '.gradle.kts', '.versions.toml')))
    said = {one: one.read_text(errors='replace') for one in own}
    if not any(re.search('multiplatform', text, re.I) for text in said.values()):
        return None
    named = re.compile(r'^(?=.*framework).*\b%s\b' % re.escape(library.stem), re.I | re.M)
    return next((one.relative_to(top) for one, text in said.items() if named.search(text)), None)


def by_a_scheme(top, name):
    """The shared schemes that have a script before a build which speaks of the file NAME. Scripts before the start of the app or before tests have the same form."""
    known = []
    for one in files(top, 6, lambda one: one.suffix == '.xcscheme' and 'xcshareddata' in one.parts):
        try:
            found = ElementTree.parse(one).getroot().find('BuildAction/PreActions')
        except (OSError, ElementTree.ParseError):
            continue
        if found is not None and re.search(r'(?<![\w-])%s\b' % re.escape(name), ElementTree.tostring(found, encoding='unicode')):
            known.append(one.stem)
    return known


def missing(folder, paths, log=''):
    """What is known about files that the project names and that are not there. PATHS: full paths, LOG: what the build said"""
    top = top_of(folder)
    gone = [path for path in dict.fromkeys(Path(os.path.normpath(one)) for one in paths) if not path.exists() and path.is_relative_to(top) and not NOT_THE_PROJECTS & set(path.relative_to(top).parts)]
    if not gone:
        return None
    # Of a library in a folder of its own the whole folder is missing, or was never whole.
    gone = list(dict.fromkeys(next((one for one in (path, *path.parents) if one.is_relative_to(top) and one.suffix in LIBRARIES[:2]), path) for path in gone))
    first, example, left_out = gone[0], beside(gone[0]), ignored(top, gone[0])
    text = '%s %s not in the project%s. ' % (names_of(path.name if path != first and path.parent == first.parent else path.relative_to(top) for path in gone), 'are' if len(gone) > 1 else 'is', ': %s leaves %s out' % (left_out, first.name) if left_out else '')
    kotlin = of_gradle(top, first) if first.suffix in LIBRARIES else None
    if kotlin:
        return text + ('Gradle makes it out of Kotlin (%s), in a step that runs on a Mac alone. What works here is a script phase in the Xcode project that calls '
                       'embedAndSignAppleFrameworkForXcode: it makes the framework in every build' % kotlin)
    if example:
        return text + 'Beside it lies %s, which shows what belongs into it: copy it to %s and put your own values in' % (example, first.name)
    # When a whole folder is missing, the script that fills it can lie where it belongs, and knows the names of the folders in it.
    there = next(one for one in first.parents if one.is_dir())
    parts = first.relative_to(there).parts[:-1]
    schemes = by_a_scheme(top, first.name)
    ran = next((one for one in schemes if re.search(r'^the pre-action "[^\n]*" of the scheme %s$' % re.escape(one), log, re.M)), None)
    if ran:
        return text + 'The scheme %s has a script that speaks of it. It ran before this build and did not write the file: what it said stands in the log' % ran
    if schemes:
        return text + 'The scheme %s has a script that speaks of it and runs before a build: --scheme %s builds by that scheme' % (schemes[0], shlex.quote(schemes[0]))
    folders = [part if NAME_OF_ITS_OWN.search(part) else '%s/%s' % (above, part) for above, part in reversed(list(zip((there.name, *parts), parts))) if re.search('[A-Za-z]{3}', part)]
    words, near = [first.name if first.suffix or NAME_OF_ITS_OWN.search(first.name) else '%s/%s' % (first.parent.name, first.name)] + [first.stem.removeprefix('lib')] * (first.suffix in LIBRARIES) + folders, there if folders else None
    same = files(top, 8, lambda one: one.name == first.name) if len(gone) == 1 and not left_out and not who_names(top, words, near) else []
    if len(same) == 1:
        return text + 'A file of that name lies in %s. If that is the one, the path in the project is wrong, for Xcode too' % same[0].parent.relative_to(top)
    return text + do_as_they_say(top, words, near)


NO_PACKAGE = re.compile(r'^error: the package (/.+) is not there$', re.M)


def another_repository(top, path):
    """What to do when PATH is another repository that this one only points to, or None. Such a folder is there and empty after a clone."""
    try:
        said = subprocess.run(['git', '-c', 'core.fsmonitor=false', '-C', str(top), 'ls-files', '--stage', '--', str(path)], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    pointed, known, inside = re.match(r'160000 (\w{9})', said), top / '.gitmodules', path.relative_to(top)
    empty = path.is_dir() and not any(path.iterdir())
    if not pointed and not empty:
        return None
    if known.is_file() and re.search(r'^\s*path\s*=\s*%s/?\s*$' % re.escape(str(inside)), known.read_text(errors='replace'), re.M):
        return '%s is a submodule that is not checked out. %s fetches it, then build again' % (
            inside, '`git submodule update --init --recursive` in %s' % top if (top / '.git').exists() else 'This copy of the project has no Git; a clone with `git clone --recursive`')
    if not pointed:
        return '%s is an empty folder. %s' % (inside, do_as_they_say(top, [path.name if NAME_OF_ITS_OWN.search(path.name) else str(inside)]))
    return 'In %s belongs another repository, at its commit %s, and no .gitmodules says which one that is: ask the author of the project' % (inside, pointed[1])


def no_package(folder, name, path):
    """What to do when the package NAME, which the project takes from the folder PATH, is not there"""
    top, path = top_of(folder), Path(os.path.normpath(path))
    if path.is_relative_to(top):
        return another_repository(top, path) or missing(folder, [path])
    # The page of a project can write a name with the other line: my-kit, and the package my_kit. A plain word such as api means many a thing, but not with the way to it.
    words = [one for one in (path.name, name) if NAME_OF_ITS_OWN.search(one)] + [os.path.relpath(path, top)]
    words += [other for one in words[:-1] for other in (one.replace('_', '-'), one.replace('-', '_'))]
    told = who_names(top, list(dict.fromkeys(words)))
    return 'The package %s has to lie in %s, outside of this repository. It is a project of its own: put it there first. %s' % (
        name, path, 'These places in the project speak of it: %s' % ', '.join(told) if told else 'No page and no script of the project says where it comes from: ask its author')


def package_gone(folder, said, log):
    found = NO_PACKAGE.search(said)
    return no_package(folder, Path(found[1]).name, found[1]) if found else None


def gone_files(folder, said, log):
    return missing(folder, [path for found in FILES_GONE.findall(said) for path in re.findall(r"'([^']+)'", found)] + [''.join(found) for found in FILE_GONE.findall(said)]
                   + ['%s/%s' % (places.split(',')[0], name) for name, places in KOTLINS_LIBRARY.findall(said)], log)


def no_header(folder, said, log):
    """A file of the project includes a header that is nowhere in it: that of a library which a script of the project fetches or builds. Silent when no page and no script speaks
    of it, because then it can also be a header that these tools should have."""
    top = top_of(folder)
    for source, header in NO_HEADER.findall(said):
        source, name = Path(source).resolve(), Path(header).name
        if name.endswith('-Swift.h') or not source.is_relative_to(top) or NOT_THE_PROJECTS & set(source.relative_to(top).parts) or files(top, 8, lambda one: one.name == name, 1):
            continue
        # The build has a framework of that name, written in other capitals perhaps: then the header is there, and these tools did not find it.
        if '/' in header and re.search(r'/%s\.framework\b' % re.escape(Path(header).parts[0]), log, re.I):
            continue
        words = [header, 'lib' + (Path(header).parts[0] if '/' in header else Path(header).stem).removeprefix('lib')]
        # Many a repository holds more than the app: the pages and scripts of the part that includes it know more than those of the others.
        near, told = next(((one, told) for one in source.parents if one.is_dir() and one.is_relative_to(top) for told in [who_names(one, words)] if told), (top, None))
        if told:
            return '%s, which %s includes, is not in the project. %s' % (header, source.relative_to(top), AS_THEY_SAY % ', '.join(str((near / one).relative_to(top)) for one in told))
    return None


def linked_by_a_script(folder, said, log):
    """The app calls a function in C that the project declares and that no library here has, and a script of the project gives xcodebuild one more library"""
    top, name = top_of(folder), next(iter(NO_SYMBOL.findall(said)), None)
    declared = name and next(iter(files(top, 8, lambda one: one.suffix == '.h' and re.search(r'\b%s\s*\(' % name, one.read_text(errors='replace')), 1)), None)
    if not declared:
        return None
    said = {one: one.read_text(errors='replace') for one in pages(top) if one.suffix not in ('.md', '.txt', '.rst')}
    found = {one: re.search(r'\bOTHER_LDFLAGS=', text) for one, text in said.items() if 'xcodebuild' in text}
    found = {one: at for one, at in found.items() if at}
    inside = str(Path(folder).resolve().relative_to(top))
    ours = [one for one in found if inside != '.' and inside in said[one]] or list(found)     # those for another app of the repository do not help
    return ('%s is declared in %s, and no library that the app is linked with has it. The project links one more by a script, with OTHER_LDFLAGS: %s. Make that library as the script does, and give it to '
            '`flb xcodebuild` in the same way' % (name, declared.relative_to(top), names_of('%s:%d' % (one.relative_to(top), said[one].count('\n', 0, found[one].start()) + 1) for one in ours))) if ours else None


# ---------------------------------------------------------------- a ready-made library without a part for the simulator
NO_LIBRARY = re.compile(r"no library for this platform was found in '([^']+\.xcframework)'")
NO_SLICE = 'Unable to find matching slice in'                       # said by the script that CocoaPods writes, which then leaves the library out
NOT_FOUND = re.compile(r'ld64\.lld: error: (?:framework not found for -framework |library not found for -l)(\S+)')


def parts(library):
    """(the names of its parts, whether one of them is for the simulator on arm64) of an XCFramework"""
    try:
        listed = plistlib.loads((library / 'Info.plist').read_bytes())['AvailableLibraries']
        return sorted(one['LibraryIdentifier'] for one in listed), any(
            one.get('SupportedPlatform') == 'ios' and one.get('SupportedPlatformVariant') == 'simulator' and 'arm64' in one.get('SupportedArchitectures', ()) for one in listed)
    except (OSError, ValueError, KeyError, TypeError):
        return [], True


def libraries(folder, depth=7):
    """The XCFrameworks below FOLDER, those of its pods and plugins too"""
    level, seen = [Path(folder)], set()
    for _ in range(depth):
        below = []
        for one in level:
            try:
                children = sorted(child for child in one.iterdir() if child.is_dir() and child.name not in ('.git', 'node_modules', '.build'))
            except OSError:
                continue
            yield from (child for child in children if child.suffix == '.xcframework')
            for child in children:                              # .symlinks holds links to the plugins
                if child.suffix != '.xcframework' and child.resolve() not in seen:
                    seen.add(child.resolve())
                    below.append(child)
        level = below


NO_ARM64 = ('The library %s has no part for a simulator on arm64 (%s). So the app cannot be built for one, also not on a Mac with a processor of Apple\'s. A newer version of the library may '
            'have that part; its maker knows')


def no_part(library):
    names = parts(library)[0]
    if not any(name.startswith('ios') for name in names):
        return 'The library %s has no part for iOS (it has %s), and Xcode stops here too. Ask the author of the project how the app is built for an iPhone' % (library.name, ', '.join(names))
    return NO_ARM64 % (library.name, 'it has ' + ', '.join(names))


def without_simulator(folder, said, log):
    named = NO_LIBRARY.search(said)
    if named:
        return no_part(Path(named[1])) if parts(Path(named[1]))[0] else None
    if NO_SLICE not in log or 'ld64.lld: error: ' not in said:
        return None
    lacking = [one for one in libraries(folder) if not parts(one)[1]]
    wanted = [one for one in lacking if one.stem in NOT_FOUND.findall(said)]
    return no_part((wanted or lacking)[0]) if wanted or len({one.name for one in lacking}) == 1 else None


def not_made_yet(folder, said, log):
    """The linker looks for a library that no step of the build makes"""
    names = NOT_FOUND.findall(said)
    return 'The library %s is not in the project. %s' % (names_of(names), do_as_they_say(top_of(folder), [names[0], 'lib' + names[0]])) if names else None


LEFT_OUT = re.compile(r'EXCLUDED_ARCHS\b.*\barm64\b')


def pod_without_arm64(folder, said, log):
    """The linker looks for a pod that was not built, because its own podspec leaves arm64 out for the simulator"""
    for name in NOT_FOUND.findall(said):
        for one in (one for pods in ('Pods', 'ios/Pods') for one in sorted(Path(folder, pods, 'Target Support Files', name).glob('*.xcconfig'))):
            if LEFT_OUT.search(one.read_text(errors='replace')):
                return NO_ARM64 % (name, 'its podspec leaves that out')
    return None


NOT_ARM64 = re.compile(r'which is not in EXCLUDED_ARCHS \([^)]*\barm64\b[^)]*\)')


def arm64_left_out(folder, said, log):
    """The app itself is not built for arm64, so what the phone would run is not there. Many a pod asked for that when the first Macs with Apple's processors came."""
    if not NOT_ARM64.search(log):
        return None
    top = top_of(folder)
    for one in files(top, 6, lambda one: one.name in ('Podfile', 'project.pbxproj') or one.suffix in ('.podspec', '.xcconfig')):
        text = one.read_text(errors='replace')
        found = LEFT_OUT.search(text)
        if found:
            return ('The project leaves arm64 out for the simulator (EXCLUDED_ARCHS in %s:%d), and a phone here is an arm64 one. Take arm64 out of that line, then build again. If a library has no '
                    'such part, the linker names it' % (one.relative_to(top), text.count('\n', 0, found.start()) + 1))
    return None


# ---------------------------------------------------------------- a program that this machine does not have
MAC_PROGRAM = re.compile(r'([^\s:\'"]+): cannot execute binary file: Exec format error')
# bash writes "FILE: line 3: NAME: command not found", dash "FILE: 3: NAME: not found". Without the number the second can be anybody's word about anything.
NO_PROGRAM = re.compile(r'^\s*(?:(\S+): )?(?:(?:line )?\d+: )?([A-Za-z][\w.+-]*): command not found\s*$|^\s*(\S+): \d+: ([A-Za-z][\w.+-]*): not found\s*$', re.M)
MACH_O = (b'\xcf\xfa\xed\xfe', b'\xce\xfa\xed\xfe', b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf')


def mac_program(folder, said, log):
    found = MAC_PROGRAM.search(said)
    path = next((one for one in (Path(folder) / found[1], top_of(folder) / found[1]) if one.is_file()), None) if found else None
    if not path:
        return None
    with open(path, 'rb') as stream:
        mac = stream.read(4) in MACH_O
    return 'A script of the project starts %s, which is a program for the Mac and cannot run on Linux. %s' % (found[1], ELSEWHERE) if mac else None


def no_program(folder, said, log):
    for script, name in ((one or three, two or four) for one, two, three, four in NO_PROGRAM.findall(said)):
        if name in ('cargo', 'rustup', 'rustc'):                    # listen.py has the words for these
            continue
        whose = 'A script of the build%s' % (' (%s)' % Path(script).name if script and not re.fullmatch(r'Script-\w+\.sh|(pre|post)-\d+\.sh|sh|bash', Path(script).name) else '')
        if name == 'brew':
            return '%s installs programs with brew, as on a Mac, and cannot do that here. %s' % (whose, ELSEWHERE)
        return '%s calls %s, which is not on the PATH of this machine. Install it, then build again' % (whose, name)
    return None


# ---------------------------------------------------------------- code that does not fit
MODEL = re.compile(r'^error: .*\bdata model\b.*|^\S.*\.(?:xcdatamodeld?|xcmappingmodel)\S*: error: .*', re.M)
NOT_KNOWN = re.compile(r"\.(?:xib|storyboard): (?:unsupported |unknown |.*(?:ibtool compiles yet| is unknown| has no fallback\b| (?:are not|aren't) supported\b))")
OBSOLETE = re.compile(r"^(\S+?):\d+:\d+: error: '(\w+)' is unavailable: obsoleted in iOS ([\d.]+)", re.M)
ERROR_AT = re.compile(r'^(/[^\n]*?):\d+:\d+: error: ', re.M)
PACKAGE = re.compile(r'/(?:checkouts|Pods|node_modules)/(?!Headers/|Target Support Files/)((?:@[^/]+/)?[^/]+)/')
ONLY_NEWER = re.compile(r"error: '.*' is only available in iOS ([\d.]+) or newer")
NEEDS = re.compile(r"error: compiling for iOS ([\d.]+), but module '(\w+)' has a minimum deployment target of iOS ([\d.]+)")
DOLLAR = re.compile(r"^(/[^\n]*?):(\d+):\d+: error: cannot find '\$\w+' in scope", re.M)
DEPENDS = re.compile(r"(?:'([^']+)'[^',]*|\broot) depends on '([^']+)' ([\d.]*\d)(?:\.\.<([\d.]*\d))?(?=\.?(?:\s|$))")     # root: the project itself
REQUIRES = re.compile(r"^(/[^\n]*?):(\d+):\d+: error: protocol '(\w+)' requires '[^\n]*' to be available in iOS ([\d.]+) and newer", re.M)
AVAILABLE = re.compile(r'@available\(\s*(?:iOSApplicationExtension [\d.]+, )?iOS ([\d.]+)')
TWO_OF_A_NAME = re.compile(r"^(/[^\n]*?):\d+:\d+: error: '(\w+)' is ambiguous for type lookup in this context", re.M)


def interface(folder, said, log):
    """Something in a storyboard, a xib or a data model that fl-ibtool does not know"""
    what = 'storyboards' if NOT_KNOWN.search(said) else 'data models' if any('these tools do not compile yet' in line for line in MODEL.findall(said)) else None
    return 'The compiler for %s that these tools have does not know that part of the file yet: please report this line. %s' % (what, ELSEWHERE) if what else None


def obsolete(folder, said, log):
    """The SDK's headers still have such a name, for apps that are made for an older iOS: the compiler asks what the app is made for, and not which SDK it is. Its libraries
    may not have it any more: those of iOS 27.3 lack the class UIAccelerometer."""
    found = OBSOLETE.search(said)
    if not found:
        return None
    return 'Only an app that is made for an iOS before %s can use %s, in Xcode too. %s' % (
        found[3], found[2], '`--ios %s` compiles this one for that iOS and changes nothing in the project. If the linker then does not find %s, the SDK has lost it, and the code has to do without it'
        % (FIRST_PHONE, found[2]) if packages.newer(found[3], FIRST_PHONE) else
        'Set IPHONEOS_DEPLOYMENT_TARGET (iOS Deployment Target) in the Xcode project to an older one, or do without it')


def for_a_newer_ios(folder, said, log):
    found = ONLY_NEWER.search(said)
    return 'The code uses at this place what only iOS %s has, so it cannot be built for an older one. Its author can ask with `if #available` first' % found[1] if found else None


def too_old(folder, said, log):
    """A package that asks for less is built for the oldest iOS that the SDK can be used for all the same"""
    found = NEEDS.search(said)
    return 'The app is made for iOS %s, and %s for iOS %s or later. Raise IPHONEOS_DEPLOYMENT_TARGET (iOS Deployment Target) in the Xcode project to %s' % (found[1], found[2], found[3], found[3]) if found else None


def asked_of_an_older_ios(folder, said, log):
    """A method that a protocol asks for and that is marked for a newer iOS than the one that the app is made for. Older compilers took it."""
    found = REQUIRES.search(said)
    if not found:
        return None
    path, line, protocol, made_for = found.groups()
    try:
        above = Path(path).read_text(errors='replace').splitlines()[:int(line)][-4:]
    except OSError:
        above = []
    known = ((read_json(packages.KIT / 'sdk/default/SDK/SDKSettings.json') or {}).get('SupportedTargets') or {}).get('iphonesimulator') or {}
    oldest, method = known.get('MinimumDeploymentTarget', '15.0'), next((said[1] for said in map(AVAILABLE.search, reversed(above)) if said), None)
    to = '%s, which the method itself asks for' % method if method and packages.newer(method, oldest) else oldest
    text = 'made for iOS %s, and what %s asks for has to be there in each iOS from that one on. %s. ' % (
        made_for, protocol, 'Xcode 27 builds for no iOS before %s at all' % oldest if packages.newer(oldest, made_for) else 'Xcode 27 stops here too')
    package = PACKAGE.search(path)
    if package:
        return '%s is %sA newer version of it may be right%s' % (package[1], text, '; or raise IPHONEOS_DEPLOYMENT_TARGET of the pods in the Podfile (post_install) to ' + to if '/Pods/' in path else '')
    return 'The app is %sRaise IPHONEOS_DEPLOYMENT_TARGET (iOS Deployment Target) in the Xcode project to %s' % (text, to)


def two_of_a_name(folder, said, log):
    """A type of a package has the name of one that the SDK got later, such as SwiftUI's Document of iOS 27"""
    for path, name in TWO_OF_A_NAME.findall(said):
        theirs = re.search(r'(?:^|\\n)(\w+)\.%s:\d+:\d+: note: found this candidate' % name, log, re.M)      # the compiler prints what it read of the SDK under this name
        package = PACKAGE.search(path)
        if theirs:
            return ('%s has a type %s of its own in this SDK, and the file means another one of that name. Xcode 27 stops here too. ' % (theirs[1], name)) + (
                'The file is one of %s: a newer version of it may be right' % package[1] if package else 'Write the name of the module before it, MODULE.%s, or import that one alone: import class MODULE.%s' % (name, name))
    return None


def in_a_preview(folder, said, log):
    """A type with a @State of its own that is declared inside of #Preview { }: see macros/tests/cases/preview-local-dollar.swift"""
    for path, line in DOLLAR.findall(said):
        try:
            above = Path(path).read_text(errors='replace').splitlines()[:int(line)]
        except OSError:
            continue
        begin = max((n for n, one in enumerate(above) if one.lstrip().startswith('#Preview')), default=None)
        braces = re.findall('[{}]', ''.join(above[begin:-1])) if begin is not None else []
        if braces and all(itertools.accumulate(1 if one == '{' else -1 for one in braces)):     # it was opened and not closed yet
            return ('%s:%s stands in a #Preview, in a type that is declared there. The open Swift compiler does not find the $ of a @State in such a type, and Xcode\'s does. Move the type '
                    'out of the #Preview, or take the #Preview out: only Xcode shows it. Then build again' % (Path(path).name, line))
    return None


def conflict(folder, said, log):
    """SwiftPM tells its whole way to the end. The reason stands somewhere in it, and of a Swift package in the log alone: two that ask for versions
    of a third which exclude each other."""
    asked = [(one, what, packages.numbers(low), packages.numbers(high) if high else [*packages.numbers(low), 0]) for one, what, low, high in DEPENDS.findall(log)]
    for (one, what, low, high), (two, same, least, most) in itertools.combinations(asked, 2):
        if what == same and one != two and (high <= least or most <= low):
            return 'No version of %s fits both %s and %s, on a Mac neither. The project has to take another version of %s' % (
                what, one or 'the project', two or 'the project', 'one of the two' if one and two else '%s or of %s' % (what, one or two))
    return None


def of_a_package(folder, said, log):
    """All errors that have a place stand in one package that the project only uses"""
    names = {found[1] if found else None for found in map(PACKAGE.search, ERROR_AT.findall(said))}
    if len(names) != 1 or None in names:
        return None
    return ('The errors stand in the code of %s, which the project only uses. If Xcode builds the project, this is a fault of these tools: please report it. If it does not, a newer '
            'version of that package may be built' % names.pop())


# ---------------------------------------------------------------- outside of a build
def listed(text, key):
    """What stands below each KEY of a YAML file, line by line, or beside it. No more of YAML than the lists of project.yml need: this machine may have nothing that reads it."""
    lines = [re.sub(r'(^|\s)#.*', '', one) for one in text.splitlines()]
    for n, line in enumerate(lines):
        found = re.match(r'(\s*)(?:- )?%s:\s*(.*)$' % key, line)
        if found and found[2]:
            yield from found[2].strip('[] ').split(',') if '{' not in found[2] else re.findall(r'\{[^}]*\}', found[2])
        elif found:
            below = list(filter(str.strip, itertools.takewhile(lambda one: not one.strip() or len(one) - len(one.lstrip()) > len(found[1]) or one.startswith(found[1] + '- '), lines[n + 1:])))
            starts = [at for at, one in enumerate(below) if len(one) - len(one.lstrip()) == len(below[0]) - len(below[0].lstrip())]
            yield from ('\n'.join(map(str.strip, below[at:end])) for at, end in zip(starts, [*starts[1:], None]))


def included(folder):
    """What XcodeGen will stop at in the project.yml of FOLDER: files and folders that it names and that are not there, and names from the environment that nobody has set"""
    text = (folder / 'project.yml').read_text(errors='replace')
    named = re.search(r'^include:[ \t]*(.*(?:\n(?:[ \t]|-).*)*)', text, re.M)
    paths = re.findall(r'([\w./-]+\.ya?ml)\b', named[1]) if named else []
    paths += [found[1] for one in listed(text, 'configFiles') for found in [re.match(r'[^:\n]+:\s*["\']?([^"\'\n]+\.xcconfig)', one)] if found]
    files_named, paths = paths, []
    for one in listed(re.sub(r'^sources:', '', text, flags=re.M), 'sources'):       # only a target has some
        found = re.search(r'\bpath:\s*["\']?((?:\$\{\w+\}|[^"\',}\n])+)', one) or re.match(r'(?:- )?["\']?((?:\$\{\w+\}|[^"\':{}\n])+)["\']?\s*$', one)
        paths += [found[1].strip()] if found and not re.search(r'\boptional:\s*(?:true|yes)\b', one) else []
    unset = [one for one in dict.fromkeys(re.findall(r'\$\{([A-Z][A-Z\d_]*)\}', ' '.join(files_named + paths))) if one not in os.environ]
    files_named, paths = ([Path(os.path.normpath(folder / one)) for one in some if not re.search(r'[$*?]', one)] for some in (files_named, paths))
    # Of the sources a whole folder that is missing is one thing, and not each file in it.
    gone = files_named + [next((up for up in reversed(one.parents) if up.is_relative_to(folder) and not up.exists()), one) for one in paths]
    top = top_of(folder)
    said = ['project.yml takes %s from the environment, and nobody has set it. %s' % (unset[0], do_as_they_say(top, unset[:1]))] if unset else []
    return ''.join('. Before that: ' + one for one in said + [missing(folder, gone)] if one)


def for_metro(answer, expo):
    """What to do when Frostline's ANSWER is that Metro cannot read the code of a package. EXPO: whether the app is one of Expo's"""
    found = re.search(r'\bnode_modules/((?:@[^/\s]+/)?[^/\s]+)/\S+: ', str(answer.get('message'))) if answer.get('error') == 'cold-bundle' else None
    return '' if not found else '\nMetro cannot read the code of the package %s. Most likely its version does not fit the React Native of this project. %s' % (
        found[1], '`npx expo install --fix` takes the versions that fit' if expo else 'Take one that was made for it')


def memory(jobs):
    """JOBS: how many compilers the person wanted at once, 0 when nothing was said"""
    return 'This machine ran out of memory, and Linux ended a part of the build for it. ' + (
        'A single compiler needs more than there is: build on a machine with more memory, or give this one swap' if jobs == 1 else
        '--jobs 1 lets one compiler run at a time, which takes longer and needs less')


KNOWN = (package_gone, gone_files, no_header, without_simulator, pod_without_arm64, not_made_yet, linked_by_a_script, arm64_left_out, mac_program, no_program, interface, obsolete, for_a_newer_ios, too_old, asked_of_an_older_ios, two_of_a_name, in_a_preview, conflict, of_a_package)


def after(folder, said, log):
    """The sentence for a build of FOLDER that stopped, or None. SAID: the errors as the person read them. LOG: all that was said."""
    return next((text for text in (one(Path(folder), said, log) for one in KNOWN) if text), None)


SCHEMES_SCRIPT = re.compile(r'^error: the (?:pre|post)-action "[^\n]*" of the scheme [^\n]* (?:ended with status|could not start)', re.M)
WITHOUT = {'test': '`flb test --no-scripts` tests without the scripts of the scheme', 'xcodebuild': 'With -target in the place of -scheme xcodebuild runs no script of a scheme'}


def script_of_a_scheme(project, said, log):
    """A script that the scheme has for a build has failed: what it lacks, and how to do without it"""
    if not SCHEMES_SCRIPT.search(said):
        return None
    lacks = mac_program(project.place, said, log) or no_program(project.place, said, log)
    return (lacks + '. ' if lacks else '') + WITHOUT.get(project.options.command, '--target NAME builds a target without the scripts of the scheme')


def of(project, failure):
    """The same for flb's PROJECT, whose build ended with FAILURE"""
    if failure.memory:
        return memory(project.options.jobs)
    needs = NEEDS.search(failure.said)
    if needs and needs[1] == project.options.ios:               # the project may be made for a newer one, so nothing in it is wrong
        return '%s is made for iOS %s or later, so an app that uses it cannot be built with --ios %s' % (needs[2], needs[3], needs[1])
    log = failure.log.read_text(errors='replace')
    if text := script_of_a_scheme(project, failure.said, log):
        return text
    text = project.flutter_app.after(failure.said, log) if project.flutter_app else None
    if not text and (project.place / 'Podfile').is_file():
        from pods import refused                                # it imports this file
        pods = project.work / 'pods.log'
        text = refused.after(project.place, failure.said, (pods.read_text(errors='replace') if pods.is_file() else '') + log)
    return text or after(project.place, failure.said, log)


def last_words(ask, device):
    """Why the app on DEVICE ended itself, when its log says it: an exception that nobody took, or a check of its own that failed"""
    answer = ask(device, 'logs', '--native', '--all', '--grep', 'Terminating app due to uncaught exception|Fatal error: ', '--tail', 1)
    return ''.join('\nThe app said: ' + str(one).strip()[:900] for one in answer.get('lines') or ())
