"""What a person can do next when a build has stopped. The errors stand above it and say what is wrong; this says what helps, in a sentence or two, and only what can be
seen in the project's files or in the log. Where nothing is known it is silent. swb/pods/refused.py and swb/flutter/app.py know more about their own."""
import itertools
import plistlib
import re
import shlex
from pathlib import Path

import not_there
import packages
import pbx
from listen import ELSEWHERE, read_json
from not_there import do_as_they_say, files, names_of, top_of

FIRST_PHONE = '26.5'                                            # the oldest iOS that Frostline has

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
    names = [one for one in NOT_FOUND.findall(said) if not one.startswith('Pods_')]         # those are CocoaPods' own, and no page of the project knows them
    return 'The library %s is not in the project. %s' % (names_of(names), do_as_they_say(top_of(folder), [names[0], 'lib' + names[0]])) if names else None


LEFT_OUT = re.compile(r'EXCLUDED_ARCHS\b.*\barm64\b')


def pod_without_arm64(folder, said, log):
    """The linker looks for a pod that was not built, because its own podspec leaves arm64 out for the simulator. For Pods_App, which CocoaPods makes of all pods, that can be any of them."""
    for name in NOT_FOUND.findall(said):
        for one in (one for pods in ('Pods', 'ios/Pods') for one in sorted(Path(folder, pods, 'Target Support Files').glob('%s/*.xcconfig' % ('*' if name.startswith('Pods_') else name)))):
            if not one.parent.name.startswith('Pods-') and LEFT_OUT.search(one.read_text(errors='replace')):
                return NO_ARM64 % (one.parent.name, 'its podspec leaves that out')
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


# ---------------------------------------------------------------- a machine without a network
NO_HOST = re.compile(r"Could not resolve host: ([\w.-]+)|Got socket error trying to find package \S+ at https?://([\w.-]+\w)|Failed host lookup: '([\w.-]+)'|UnknownHostException: ([\w.-]+)"
                     r"|\bgetaddrinfo (?:ENOTFOUND|EAI_AGAIN) ([\w.-]+)|Failed to open TCP connection to ([\w.-]+):\d+ \(getaddrinfo")


def no_network(folder, said, log):
    """Git, CocoaPods, Dart, Gradle and npm each say in their own words that a name was not found. That is seldom a fault of the project."""
    found = NO_HOST.search(said)
    if not found:
        return None
    alone = any((one / 'pubspec.yaml').is_file() for one in (folder, folder.parent)) or not any(folder.glob('*.xc*')) and not any((folder / one).is_file() for one in ('Podfile', 'package.json'))
    return 'This machine did not find %s on the network. If it has no network, %s. If it has one, that address may be gone' % (next(filter(None, found.groups())), (
        'the first build has to run where there is one' if alone else                               # `flb fetch` is not for these
        '`flb fetch %s` fetches the packages and pods where there is one, and the build after it needs none, unless a script of the project does' % shlex.quote(str(folder))))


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


NO_GENERATOR = re.compile(r"^error: (Lex|Yacc) ([^\n]+): unable to spawn process '(?:[^'\n]*/)?([^'/\n]+)'", re.M)
NO_MIG = re.compile(r"^error: (?:[^\n]*: )?(?:there is no program 'mig' on this machine|unable to spawn process '(?:[^'\n]*/)?mig')", re.M)
NOT_NEEDED = 'If the app does not need %s, take %s out of its target in Xcode'


def no_generator(folder, said, log):
    """A program that writes C out of a file of another kind is not here"""
    found = NO_GENERATOR.search(said)
    if found:
        return '%s turns %s into C, and is not on the PATH of this machine. `sudo apt install %s` brings it; then build again. %s' % (
            found[3], found[2], {'Lex': 'flex', 'Yacc': 'bison'}[found[1]], NOT_NEEDED % (found[2], 'it'))
    if NO_MIG.search(said):
        names = names_of(one.name for one in files(top_of(folder), 8, lambda one: one.suffix in ('.defs', '.mig')))
        return ('mig turns %s into C. It comes with Xcode alone, and these tools have none. Run mig on a Mac and put the files that it writes into the project instead. %s' % (
            names or 'the .defs files of the project', NOT_NEEDED % (names or 'them', 'it' if names and ',' not in names else 'them')))
    return None


# ---------------------------------------------------------------- code that does not fit
MODEL = re.compile(r'^error: .*\bdata model\b.*|^\S.*\.(?:xcdatamodeld?|xcmappingmodel)\S*: error: .*', re.M)
NOT_KNOWN = re.compile(r"\.(?:xib|storyboard): (?:unsupported |unknown |.*(?:ibtool compiles yet| is unknown| has no fallback\b| (?:are not|aren't) supported\b))")
NOT_ON_IOS = re.compile(r"^(/[^\n]*?):\d+:\d+: error: '(\w+)' is unavailable: not available on iOS$", re.M)      # clang's words for a mark in the SDK's headers
NO_IDENTIFIER = re.compile(r'bundle Info\.plist does not define CFBundleIdentifier: \S[^\n]*?/([^/\n]+)/Info\.plist')
NO_NAME = re.compile(r"^error: Multiple commands produce '/[^'\n]*/\.(?:app|appex|framework)'", re.M)
NO_TOOL = re.compile(r"^error: Tool [\u2018'](.+?)[\u2019'] is not supported on the target platform", re.M)
SPECIALIZED = re.compile(r"^(/[^\n]*?):\d+:\d+: error: '(\w+)' cannot be specialized: Users are not allowed to specialize this standard library entity", re.M)
EMPTY_IDENTIFIER = re.compile(r'\bPRODUCT_BUNDLE_IDENTIFIER = "";')
OBSOLETE = re.compile(r"^(\S+?):\d+:\d+: error: '(\w+)' is unavailable: obsoleted in iOS ([\d.]+)", re.M)
ERROR_AT = re.compile(r'^(/[^\n]*?):\d+:\d+: error: ', re.M)
PACKAGE = re.compile(r'/(?:checkouts|Pods|node_modules)/(?!Headers/|Target Support Files/)((?:@[^/]+/)?[^/]+)/')
ONLY_NEWER = re.compile(r"^(.*)error: '.*' is only available in iOS ([\d.]+) or newer", re.M)
NEEDS = re.compile(r"error: compiling for iOS ([\d.]+), but module '(\w+)' has a minimum deployment target of iOS ([\d.]+)")
DOLLAR = re.compile(r"^(/[^\n]*?):(\d+):\d+: error: cannot find '\$\w+' in scope", re.M)
DEPENDS = re.compile(r"(?:'([^']+)'[^',]*|\broot) depends on '([^']+)' ([\d.]*\d)(?:\.\.<([\d.]*\d))?(?=\.?(?:\s|$))")     # root: the project itself
REQUIRES = re.compile(r"^(/[^\n]*?):(\d+):\d+: error: protocol '(\w+)' requires '[^\n]*' to be available in iOS ([\d.]+) and newer", re.M)
AVAILABLE = re.compile(r'@available\(\s*(?:iOSApplicationExtension [\d.]+, )?iOS ([\d.]+)')
NOT_IN_SCOPE = re.compile(r"^/[^\n]*?:\d+:\d+: error: cannot find (?:type )?'([A-Z]\w*)' in scope", re.M)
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


def not_on_ios(folder, said, log):
    found = NOT_ON_IOS.search(said)
    package = found and PACKAGE.search(found[1])
    return '%s calls %s, which the SDK forbids to every app for iOS. Xcode stops here too. %s' % (
        package[1] if package else Path(found[1]).name, found[2], 'A newer version of %s may do without it' % package[1] if package else 'The code has to do without it') if found else None


def settings_gone(folder, target):
    """The files with settings in folders of the project, as TARGET names them, that are not there"""
    for file in sorted(folder.glob('*.xcodeproj')):
        try:
            one = pbx.Project(str(file))
            owners = [one.o[name] for name, title, _, _ in one.targets() if title == target]
            configs = [one.o[name] for owner in owners for name in one.o[owner['buildConfigurationList']]['buildConfigurations']]
        except (pbx.NotAProject, KeyError, OSError):
            continue
        named = [(each['baseConfigurationReferenceAnchor'], each.get('baseConfigurationReferenceRelativePath', '')) for each in configs if each.get('baseConfigurationReferenceAnchor')]
        yield from (path for path in dict.fromkeys(Path(one.path_of(anchor)) / name for anchor, name in named) if not path.is_file())


def without_identifier(folder, said, log):
    """The project leaves the place empty, or reads it from a file that it leaves out, so that each person writes a name of their own there"""
    found = NO_IDENTIFIER.search(said)
    text = not_there.missing(folder, settings_gone(folder, Path(found[1]).stem), log) if found else None
    if text:
        return text
    empty = [one for one in sorted(folder.glob('*.xcodeproj/project.pbxproj')) if EMPTY_IDENTIFIER.search(one.read_text(errors='replace'))] if found else ()
    return '%s has no identifier, and iOS installs no app without one. PRODUCT_BUNDLE_IDENTIFIER (Bundle Identifier) is empty in %s: set one for the target, such as com.example.%s, then build again' % (
        found[1], empty[0].parent.name, re.sub(r'\W', '', Path(found[1]).stem).lower() or 'app') if empty else None


def without_a_name(folder, said, log):
    return ('The target has no PRODUCT_NAME (Product Name), so its product is called nothing but .app. Write into its build settings PRODUCT_NAME = $(TARGET_NAME), then build again'
            if NO_NAME.search(said) else None)


def plug_ins_program(folder, said, log):
    found = NO_TOOL.search(said)
    return 'A build plug-in of a package runs the program %s, which its author made for the Mac alone. %s' % (found[1], ELSEWHERE) if found else None


def cmake_for_xcode(folder, said, log):
    return 'A script of the build asks CMake for a project for Xcode, which CMake makes on a Mac alone. ' + ELSEWHERE if 'Could not create named generator Xcode' in said else None


def flag_of_grpc(folder, said, log):
    """Its podspec means a setting of Xcode and writes it as a flag. The compiler read -G with a value until LLVM 18."""
    if "unsupported option '-G' for target" not in said or '-GCC_WARN_INHIBIT_ALL_WARNINGS' not in log:
        return None
    return ('The pod BoringSSL-GRPC gives the compiler the flag -GCC_WARN_INHIBIT_ALL_WARNINGS, which never was one, and Xcode 16 and later stop there too. A newer gRPC, which comes with a newer '
            'version of the package that brings it (Firebase, mostly), does without it')


def own_word_of_the_cpp_library(folder, said, log):
    found = SPECIALIZED.search(said)
    return ('%s writes its own std::%s, and the C++ library of this SDK forbids that: Xcode 27 stops here too. A newer version of that code may do without it' % (Path(found[1]).name, found[2])
            if found else None)


def for_a_newer_ios(folder, said, log):
    """A line of the app counts before one of a package. The SDK of iOS 27 says of a few names that they are newer than the SDK of iOS 26 said, so a package that built until then may stop."""
    found = sorted(((PACKAGE.search(path), ios) for path, ios in ONLY_NEWER.findall(said)), key=lambda one: one[0] is not None)
    if not found:
        return None
    package, ios = found[0]
    if not package:
        return 'The code uses at this place what only iOS %s has, so it cannot be built for an older one. Its author can ask with `if #available` first' % ios
    return '%s uses at this place what only iOS %s has, and is built for an older one. Xcode 27 stops here too. %sewer version of %s may ask first' % (package[1], ios, 'A n' if '/checkouts/' in package[0] else
        'Raise the iOS of the app to %s, in the Podfile (`platform :ios`) and in the Xcode project (IPHONEOS_DEPLOYMENT_TARGET), then build again. Or a n' % ios, package[1])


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


def built_by_nobody(folder, said, log):
    """The type is there, in a Swift file that lies beside the others and that the Xcode project does not name. Silent when a folder can belong to a target as a whole."""
    top, names = top_of(folder), list(dict.fromkeys(NOT_IN_SCOPE.findall(said)))
    projects = [one.read_text(errors='replace') for one in files(top, 6, lambda one: one.name == 'project.pbxproj')] if names else []
    if not projects or any('PBXFileSystemSynchronizedRootGroup' in one for one in projects):
        return None
    own = {one: one.read_text(errors='replace') for one in files(top, 8, lambda one: one.suffix == '.swift') if not any(part.startswith('.') for part in one.relative_to(top).parts)}
    for name in names:
        found = [one for one, text in own.items() if re.search(r'^(?:[\w@()]+[ \t]+)*(?:class|struct|enum|protocol|actor|typealias)[ \t]+%s\b' % name, text, re.M)]
        if len(found) == 1 and not any(found[0].name in one for one in projects) and not any((up / 'Package.swift').is_file() for up in found[0].parents if up.is_relative_to(top)):
            return '%s is declared in %s, and the Xcode project does not have that file. Xcode stops here too. Add it to the target that uses it, then build again' % (name, found[0].relative_to(top))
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
def unread(folder):
    """What to say of a Swift package in FOLDER whose Package.swift Swift did not take"""
    path = Path(folder) / 'Package.swift'
    playground = path.is_file() and re.search(r'^\s*import\s+AppleProductTypes\b', path.read_text(errors='replace'), re.M)
    return 'Swift could not read %s%s' % (path, '\nThis is an app of Swift Playgrounds: the module AppleProductTypes comes with Xcode and Playgrounds alone, so these tools do not build it. '
                                          'They build an Xcode project with the same sources' if playground else '')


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


KNOWN = (no_network, not_there.package_gone, not_there.gone_files, not_there.gone_in_rust, not_there.no_header, without_simulator, pod_without_arm64, not_made_yet, not_there.linked_by_a_script, arm64_left_out, mac_program, no_program, no_generator, interface, without_identifier, without_a_name,
         plug_ins_program, cmake_for_xcode, flag_of_grpc, own_word_of_the_cpp_library, obsolete, not_on_ios, for_a_newer_ios, too_old, asked_of_an_older_ios, two_of_a_name, built_by_nobody, in_a_preview, conflict, of_a_package)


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
