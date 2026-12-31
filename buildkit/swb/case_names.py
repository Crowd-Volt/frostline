"""Headers that a project includes by a name in another case.

A Mac's disk does not tell MyHeader.h from myheader.h, Linux does, and many projects have an #import that is not quite the file's name. Before a build all of
them are looked up, and a name that fits exactly one header when case is ignored gets
  - a small file of that name in a folder of ours, which includes the header by its full path. The compilers search the folder last, after the SDK
    (-idirafter), so nothing in it can take the place of an SDK's header: a project's String.h leaves <string.h> alone.
  - for a header that a framework of the project gives out, a link of that name among the framework's headers, since the framework's own module needs it there.
  - for a header of a ready-made framework in the project or in a package of it (<libzip/zip.h> in LibZip.framework) a small file too, which includes it by the
    name it has.
  - for a header of the SDK the same (<uikit/UIKit.h>). Those that lie on top of usr/include have their name in small letters always, also when a package or a
    test with __has_include asks (<endian.h> for Endian.h): what the SDK has is the same for every project.

Nothing is guessed. A name that some file has exactly as written gets nothing, two headers that differ only in case get nothing and a warning, and a name that the
sources test with __has_include keeps meaning "is it there for this target".

Looked through are the projects' folders and the files that a project names outside of them: CocoaPods leaves a pod of `:path =>` where it lies, and every native
module of a React Native app is one, in node_modules."""
import os
import re
import stat
import sys
import unicodedata
from pathlib import Path

import pbx

SKIP = {'.git', '.build', 'DerivedData', 'node_modules', 'xcuserdata'}
HEADERS = ('.h', '.hh', '.hpp')
SOURCES = (*HEADERS, '.m', '.mm', '.c', '.cc', '.cpp', '.cxx', '.pch')
INCLUDE = re.compile(rb'#\s*(?:import|include)\s*(?:"([^"\n]+)"|<([^<>\n]+)>)')
TESTED = re.compile(rb'__has_include(?:_next)?\s*\(\s*(?:"([^"\n]+)"|<([^<>\n]+)>)')
ODD = re.compile(r'["\\$\x00-\x1f\x7f]')                    # an #include cannot name such a path
LARGEST = 4 * 1024 * 1024
# Names of modules that have their header in small letters in the SDK. Swift writes them into the headers that it makes (<Dispatch/Dispatch.h>).
OF_THE_SDK = {'Dispatch/Dispatch.h': 'dispatch/dispatch.h', 'XPC/XPC.h': 'xpc/xpc.h'}


def same(name):
    """What a Mac's disk compares"""
    return unicodedata.normalize('NFD', name).lower()


def text_of(path):
    try:
        info = os.lstat(path)
        return Path(path).read_bytes() if stat.S_ISREG(info.st_mode) and info.st_size <= LARGEST else b''
    except OSError:
        return b''


def files_in(roots):
    for top in roots:
        for root, folders, files in os.walk(top):
            folders[:] = sorted(name for name in folders if name not in SKIP)
            yield from (os.path.join(root, name) for name in sorted(files))


def named(objects, package='false'):
    """The files that the projects among OBJECTS name, or with PACKAGE='true' its packages"""
    for project in (one['contents'] for one in objects if one['type'] == 'project' and one['contents'].get('projectIsPackage') == package):
        waiting = [(project.get('groupTree') or {}, project['projectDirectory'])]
        while waiting:
            one, above = waiting.pop()
            base = {'<group>': above, 'SOURCE_ROOT': project['projectDirectory'], '<absolute>': '/'}.get(one.get('sourceTree', '<group>'))
            if base is None:                                    # in the SDK or among the products
                continue
            path = os.path.normpath(os.path.join(base, one.get('path') or ''))
            waiting += [(child, path) for child in one.get('children', [])]
            if one.get('type') == 'file':
                yield path


def named_outside(objects, roots):
    """The files that the projects among OBJECTS name and that lie in none of ROOTS, or in a folder there that is skipped"""
    found = {path for path in named(objects) if path.endswith(SOURCES)}
    inside = [os.path.normpath(root) + '/' for root in roots]
    return sorted(path for path in found if not any(path.startswith(root) and not SKIP & set(path[len(root):].split('/')) for root in inside))


def given_by_packages(objects):
    """The headers of the ready-made frameworks that the packages among OBJECTS name. They lie where the packages are kept, outside of every project."""
    return [str(path) for one in sorted({*named(objects, 'true')}) if one.endswith('.xcframework') for path in sorted(Path(one).glob('*/*.framework/Headers/**/*')) if path.suffix in HEADERS]


def scan(paths):
    """(the headers among PATHS, names that are included, names that are tested with __has_include)"""
    headers, wanted, tested = {}, set(), set()
    for path in paths:
        if path.endswith(HEADERS):
            headers[path] = None
        if path.endswith(SOURCES):
            text = text_of(path)
            tested |= {(quoted or angled).decode(errors='replace') for quoted, angled in TESTED.findall(text)}
            wanted |= {(quoted or angled).decode(errors='replace') for quoted, angled in INCLUDE.findall(text)}
    return list(headers), sorted(name for name in wanted if name.endswith(HEADERS) and not {'', '.', '..'} & set(name.split('/')) and not ODD.search(name)), tested


def by_other_names(headers, wanted, tested):
    """({name as it is included: path of the header}, [names that fit two headers])"""
    known, found, unsure = {}, {}, []
    for path in headers:
        known.setdefault(same(os.path.basename(path)), []).append(path)
    left_alone = {same(name) for name in tested}
    for name in wanted:
        near = known.get(same(os.path.basename(name)), [])
        if same(name) in left_alone or any(path.endswith('/' + name) for path in near):
            continue
        fits = sorted({os.path.realpath(path) for path in near if same(path).endswith(same('/' + name))})
        if len(fits) == 1 and not ODD.search(fits[0]):
            found[name] = fits[0]
        elif fits:
            unsure.append(name)
    return found, unsure


def in_frameworks(objects, wanted):
    """({(framework, name as it is included): the header's name}, [names that fit two headers]) for the frameworks among OBJECTS, swift-build's project"""
    names, given_out, waiting = {}, {}, [one['contents'].get('groupTree') or {} for one in objects if one['type'] == 'project']
    while waiting:
        one = waiting.pop()
        waiting += one.get('children', [])
        if one.get('type') == 'file':
            names[one['guid']] = os.path.basename(one.get('path', ''))
    for one in (one['contents'] for one in objects if one['type'] == 'target' and one['contents'].get('productTypeIdentifier') == 'com.apple.product-type.framework'):
        framework = os.path.splitext(one.get('productReference', {}).get('name', ''))[0]
        given_out.setdefault(framework, set()).update(names.get(build.get('fileReference')) for phase in one.get('buildPhases', []) for build in phase.get('buildFiles', [])
                                                      if build.get('headerVisibility') == 'public')
    found, unsure = {}, []
    for name in wanted:
        framework, _, header = name.partition('/')
        has = given_out.get(framework, set()) - {None}
        fits = [one for one in has if same(one) == same(header)] if header not in has else []
        if len(fits) == 1:
            found[framework, header] = fits[0]
        elif fits:
            unsure.append(name)
    return found, unsure


def in_ready_made(headers, wanted, tested):
    """({name as it is included: the name it has}, [names that fit two headers]) for the ready-made frameworks among HEADERS"""
    known, found, unsure, left_alone = {}, {}, [], {same(name) for name in tested}
    for path in headers:
        framework, inside, header = path.rpartition('.framework/Headers/')
        if inside:
            name = os.path.basename(framework) + '/' + header
            known.setdefault(same(name), set()).add(name)
    for name in wanted:
        fits = known.get(same(name), set())
        if name in fits or same(name) in left_alone:
            continue
        if len(fits) == 1 and not ODD.search(min(fits)):
            found[name] = min(fits)
        elif fits:
            unsure.append(name)
    return found, unsure


def in_sdk(sdk, wanted):
    """({small name of a header on top of usr/include: the name it has}, {name of WANTED: the name that the SDK has it under})"""
    include, frameworks = Path(sdk) / 'usr/include', Path(sdk) / 'System/Library/Frameworks'
    top = {path.name.lower(): path.name for path in sorted(include.glob('*.h')) if path.name != path.name.lower() and not (include / path.name.lower()).exists()}
    found = {}
    for name in wanted:
        framework, inside, header = name.partition('/')
        for path, above in ((include / name, include), *([(frameworks / (framework + '.framework') / 'Headers' / header, frameworks)] if inside else [])):
            real = pbx.on_disk(str(path))
            if real:
                real = os.path.relpath(real, above).replace('.framework/Headers/', '/', 1)
                if real != name:
                    found[name] = real
                break
    return top, found


def lay_out(folder, files):
    """Make FOLDER hold exactly FILES, {name: text}. One that is there already keeps its time, by which swift-build knows it."""
    if folder.is_symlink():
        folder.unlink()
    folder.mkdir(parents=True, exist_ok=True)
    for root, folders, names in os.walk(folder, topdown=False):
        for path in [Path(root, name) for name in names + folders]:
            if path.is_symlink() or path.is_file() and str(path.relative_to(folder)) not in files:
                path.unlink()
        if Path(root) != folder and not os.listdir(root):
            os.rmdir(root)
    for name, text in files.items():
        path = folder / name
        if not path.is_file() or path.read_text() != text:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)


def prepare(objects, sdk, folder, products):
    """Make the files in FOLDER and the links in PRODUCTS, the folder that the frameworks of OBJECTS (swift-build's project) are built in."""
    roots = sorted({one['contents']['projectDirectory'] for one in objects if one['type'] == 'project' and one['contents'].get('projectIsPackage') == 'false'})
    include = Path(sdk) / 'usr/include'
    headers, wanted, tested = scan([*files_in(roots), *named_outside(objects, roots)])
    brought, wanted_there, tested_there = scan(given_by_packages(objects))       # such frameworks include one another too
    wanted, wanted_there = ([name for name in names if not (include / name).is_file() and name.lower() != 'windows.h'] for names in (wanted, wanted_there))       # that one stands behind #ifdef _WIN32
    (found, unsure), (links, more) = by_other_names(headers, wanted, tested), in_frameworks(objects, wanted)
    ready_made, still_more = in_ready_made([*headers, *brought], sorted({*wanted, *wanted_there}), tested | tested_there)
    top, of_the_sdk = in_sdk(sdk, sorted({*wanted, *wanted_there} - {*found, *ready_made}))
    files = {name: '#include <%s>\n' % real for name, real in OF_THE_SDK.items() if (include / real).is_file() and not (include / name).exists()}
    lay_out(Path(folder), {**files, **{name: '#include <%s>\n' % real for name, real in {**top, **of_the_sdk, **ready_made}.items()}, **{name: '#include "%s"\n' % path for name, path in found.items()}})
    for (framework, name), real in links.items():
        link = Path(products) / (framework + '.framework') / 'Headers' / name
        if not os.path.lexists(link):
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(real)
    said = sorted({*found, *ready_made, *of_the_sdk, *('/'.join(one) for one in links)})
    if said:
        print('warning: headers that are included by a name in another case, which a Mac takes and Linux does not; they are found all the same: ' + ', '.join(said), file=sys.stderr)
    if unsure or more or still_more:
        print('warning: a header of this name fits only when case is ignored, and then two do: ' + ', '.join(sorted({*unsure, *more, *still_more})), file=sys.stderr)
