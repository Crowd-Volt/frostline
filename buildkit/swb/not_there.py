"""What a project names and does not have: a file, a package, a library or a header. Mostly a page or a script of the project says where it comes from, and this finds the place.
Only what can be seen in the project's files or in the log is said, and nothing is guessed. advice.py asks it when a build has stopped, kinds.py before XcodeGen has run."""
import itertools
import os
import re
import shlex
import subprocess
from pathlib import Path
from xml.etree import ElementTree

FILES_GONE = re.compile(r"Build input files? cannot be found: (.+?)\. Did you forget")
FILE_GONE = re.compile(r"There is no XCFramework found at '([^']+)'|the expected library (/.+?) was not found in |local binary target '[^']+' at '([^']+)' does not contain a binary artifact"
                       r"|Unable to open base configuration reference file '([^']+)'"
                       r"|error: No such file or directory: '(/[^'\n]+)'|error: Run custom shell script '[^'\n]*': (/[^\n]+?) \(No such file or directory\)")
RUSTS_FILE = re.compile(r"\berror: couldn't read `([^`\n]+)`: No such file or directory")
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


def gone_in_rust(folder, said, log):
    """The compiler of Rust names a file as its crate does"""
    names = RUSTS_FILE.findall(said)
    crates = [one.parent for one in files(top_of(folder), 6, lambda one: one.name == 'Cargo.toml')] if names else []
    return missing(folder, [path for name in names for path in (crate / name for crate in crates) if path.parent.is_dir()], log)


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


# ---------------------------------------------------------------- before XcodeGen has run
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


def makes_project(folder, name):
    """The project's own script that sets NAME in the environment and runs XcodeGen after that, as its developers do"""
    runs = re.compile(r'^\s*(?:export\s+)?%s=.*^\s*(?:exec\s+)?xcodegen\b' % re.escape(name), re.M | re.S)
    return next((one for one in files(folder, 2, lambda one: one.suffix == '.sh') if runs.search(one.read_text(errors='replace'))), None)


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
    # In an identifier the name can be a setting of the Xcode project as well, so there a script has to say that it is none.
    names = [one for one in dict.fromkeys(re.findall(r'\$\{([A-Z][A-Z\d_]*)\}', ' '.join(re.findall(r'\b(?:PRODUCT_BUNDLE_IDENTIFIER|bundleIdPrefix):(.*)', text)))) if one not in os.environ]
    script = next(((name, made) for name in unset[:1] + names for made in [makes_project(folder, name)] if made), None)
    said = ['project.yml takes %s from the environment, and nobody has set it. %s' % (unset[0], do_as_they_say(top, unset[:1]))] if unset else []
    if script:
        said = ['project.yml takes %s from the environment, and nobody has set it. %s sets it and runs XcodeGen: run that one instead' % (script[0], script[1].relative_to(top))]
    return ''.join('. Before that: ' + one for one in said + [missing(folder, gone)] if one)
