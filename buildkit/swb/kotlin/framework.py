#!/usr/bin/env -S python3 -I -B
"""What Gradle's task embedAndSignAppleFrameworkForXcode does on a Mac: link the framework of a Kotlin module and put it into the app.

  framework.py FILE.json               (called by flb.init.gradle in a script phase of a build; the file says what the framework is made of)
  framework.py --cinterop FILE.json    (what a cinterop task does on a Mac: a klib of the headers of C or Objective-C code)

The framework is linked into <build folder of the module>/xcode-frameworks/$CONFIGURATION/$SDK_NAME, where the project looks for it, and again only when something that
it is made of changed: the content of a klib counts, not its time. A dynamic one goes into the app and is signed. The products folder gets a link to it, by which a
newer project finds it without a search path. The resources of Compose go into the app. For a module that is a pod, framework and resources go where its podspec
names them, and CocoaPods' own phases put them into the app.

Written after tools/launcher/core/src/dev/build/kmp.rs of x86sim (NOTICE)."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1])]
import kept  # noqa: E402
from kotlin import native  # noqa: E402
from listen import Fail  # noqa: E402

LEAST = 3 << 30                     # the memory that the compiler's own script gives it


def say(text):
    print(text, flush=True)


# ---------------------------------------------------------------- what it is made of
def klibs(one):
    """The klibs of the framework ONE, each once. What the compiler has itself (iOS's own libraries, the standard library) and what is for Java is not among them."""
    listed = [path for path in one['libraries'] if '/klib/platform/' not in path and not path.endswith(('/klib/common/stdlib', '.jar'))]
    return list(dict.fromkeys([one['own'], *listed, *one['exports']]))


def words(one):
    """The words that name to the compiler what it links, and what the project asks for"""
    return [*(word for path in klibs(one) for word in ('-library', path)), '-Xinclude=' + one['own'], *('-Xexport-library=' + path for path in dict.fromkeys(one['exports'])),
            *one['arguments'], *(word for option in one['linker'] for word in ('-linker-option', option)), *('-Xbinary=%s=%s' % option for option in one['options'].items())]


def content(path):
    """A sum of what is in the file or the folder PATH"""
    path, whole = Path(path), hashlib.sha256()
    for file in sorted(one for one in path.rglob('*') if one.is_file()) if path.is_dir() else [path]:
        with open(file, 'rb') as stream:
            whole.update(('%s %d\n' % (file.relative_to(path), file.stat().st_size)).encode() + hashlib.file_digest(stream, 'sha256').digest())
    return whole.hexdigest()


def identity(one, command, sdk):
    """What a framework that is linked by COMMAND depends on: the klibs, the project's options, the kit and the SDK"""
    version = native.KIT / 'VERSION'
    known = [command, [content(path) for path in klibs(one)], version.read_text() if version.is_file() else '', (sdk / 'SDKSettings.json').read_text(), bool(one['bundles'])]
    return hashlib.sha256(json.dumps(known).encode()).hexdigest()


def optimized(env):
    """Whether this is Kotlin's release framework. Kotlin's plugin takes the name of the configuration, and KOTLIN_FRAMEWORK_BUILD_TYPE where that is neither debug nor release."""
    names = [env.get(name, '').lower() for name in ('CONFIGURATION', 'KOTLIN_FRAMEWORK_BUILD_TYPE')]
    return next((name for name in names if name in ('debug', 'release')), 'debug' if 'debug' in names[0] else 'release') == 'release'


# ---------------------------------------------------------------- memory
def memory_here(proc='/proc', groups='/sys/fs/cgroup'):
    """The memory that this process may use, in bytes: the machine's, or less where a container or a service has a limit"""
    found = [int(re.search(r'^MemTotal:\s*(\d+) kB$', Path(proc, 'meminfo').read_text(), re.M)[1]) << 10]
    own = re.search(r'^0::/?(.*)$', Path(proc, 'self/cgroup').read_text(), re.M)
    folder = Path(groups, own[1] if own else '')
    for place in (folder, *folder.parents):
        limit = (place / 'memory.max').read_text().strip() if (place / 'memory.max').is_file() else ''
        found += [int(limit)] if limit.isdigit() else []
        if place == Path(groups):
            break
    return min(found)


def memory(one, here):
    """The memory for the compiler in megabytes; None for what it takes by itself. On a Mac the link runs inside of Gradle, with the memory that the project gives Gradle, or beside it with
    kotlin.native.jvmArgs. At most three quarters of HERE: Gradle waits beside it, and LLVM's own memory is not Java's."""
    units = {'': 0, 'k': 10, 'm': 20, 'g': 30, 't': 40}
    asked = max([one['heap'], *(int(number) << units[unit.lower()] for number, unit in re.findall(r'(?:^|\s)-Xmx(\d+)([kKmMgGtT]?)(?=\s|$)', one['jvm'] or '')[-1:])])
    given = max(LEAST, min(asked, here * 3 // 4))
    if given < asked:
        say('the project gives Java %.1f GB and this machine has %.1f GB, so the link gets %.1f GB' % (asked / 2**30, here / 2**30, given / 2**30))
    return given >> 20 if given > LEAST else None


# ---------------------------------------------------------------- the steps
def stop(what, lines, log):
    """WHAT failed, and why, out of the LINES with an error. The build engine makes a message of each line with "error: " in it and shows what follows that word, so the first
    line has it once, at its beginning, and the reason with it."""
    lines = [re.sub(r'^Exception in thread "[^"]*" [\w.$]+: ', '', line) for line in lines]
    reason = next((line for line in lines if not line.endswith('invocation reported errors')), 'it ended without a reason')
    raise Fail('\n'.join(['%s: %s (all it said: %s)' % (what, re.sub(r'\b(fatal )?error: ', '', reason), log), *[line for line in lines if line != reason][:20]]))


def link(one, out, sdk, env):
    """The framework, linked into OUT where the one that lies there is another one"""
    version, name = native.linker_for(one['version']), one['name']
    made, mark = out / (name + '.framework'), out / ('.%s.made-of' % name)
    command = native.command(version, name, one['static'], words(one), out, sdk, optimized(env))           # KEPT is not in it: the framework is made of the same
    wanted = identity(one, command, sdk)
    if mark.is_file() and (made / name).is_file() and mark.read_text().split() == [wanted, content(made / name)]:
        return say('%s.framework is up to date' % name)
    say('linking %s.framework of %s with Kotlin/Native %s' % (name, one['project'], version))
    out.mkdir(parents=True, exist_ok=True)
    mark.unlink(missing_ok=True)                                    # first: a link that is stopped leaves nothing that looks whole
    log, more = out / 'kotlinc.log', memory(one, memory_here())

    def run(command):
        shutil.rmtree(made, ignore_errors=True)
        with kept.private(log, 'wb') as said:
            status = subprocess.run([*command, *(['-J-Xmx%dm' % more] if more else [])], stdin=subprocess.DEVNULL, stdout=said, stderr=subprocess.STDOUT,
                                    env=dict(env, KONAN_USE_INTERNAL_SERVER='1')).returncode     # with it the compiler takes its tools from the folders it is told, not from Xcode
        return status or int(not (made / name).is_file())
    # A debug framework, as on a Mac, with the libraries of others as they were compiled once; an optimized one is compiled as a whole. Where that does not go, the link without them
    # says why or goes, and then the project is linked so until its libraries are others.
    gradle, without = one['kept'] if env.get('FLB_KOTLIN_KEEP') != '0' else None, out / ('.%s.without-kept' % name)
    others = [path for path in klibs(one) if gradle and path.startswith(gradle + '/')]
    tried, went = one['kept'] and not optimized(env) and not (without.is_file() and without.read_text().splitlines() == others), None
    if tried:
        went = native.keep(version, others, lambda folder: run(native.command(version, name, one['static'], words(one), out, sdk, False, (folder, gradle))))
        if went is False:
            say('warning: Kotlin/Native could not link %s.framework with the libraries that it keeps, and does it without them' % name)
    if not went and run(command):
        lines = [line for line in log.read_text(errors='replace').splitlines() if re.search('error|exception', line, re.I) and not line.lstrip().startswith('at ')]
        more = '. It had too little memory: a larger -Xmx in org.gradle.jvmargs (gradle.properties) gives it more' if any('OutOfMemoryError' in line for line in lines) else ''
        stop('Kotlin/Native could not link %s.framework%s' % (name, more), lines, log)
    if tried and went is False:
        without.write_text('\n'.join(others))
    if one['bundles']:
        bundles(one, made)
    mark.write_text('%s %s' % (wanted, content(made / name)))


def bundles(one, framework):
    """moko-resources puts words, pictures and files of a module into its klib as default/resources/NAME.bundle, and on a Mac copies them into the framework after Gradle's link."""
    for klib in map(Path, klibs(one)):
        if klib.is_dir():
            for bundle in sorted(klib.glob('default/resources/*.bundle')):
                shutil.copytree(bundle, framework / bundle.name, dirs_exist_ok=True)
        elif zipfile.is_zipfile(klib):
            with zipfile.ZipFile(klib) as packed:
                for entry in packed.infolist():
                    parts = entry.filename.split('/')
                    if parts[:2] == ['default', 'resources'] and len(parts) > 3 and parts[2].endswith('.bundle') and '..' not in parts and not entry.is_dir():
                        to = framework.joinpath(*parts[2:])
                        to.parent.mkdir(parents=True, exist_ok=True)
                        to.write_bytes(packed.read(entry))


def replace(source, to):
    shutil.rmtree(to, ignore_errors=True)
    shutil.copytree(source, to, symlinks=True)


def add(folder, to):
    """The files of FOLDER that are not in TO yet, as Compose adds them; hidden ones, such as .DS_Store, stay out"""
    for one in sorted(folder.rglob('[!.]*')):
        there = to / one.relative_to(folder)
        if one.is_file() and not there.exists():
            there.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(one, there)


def embed(framework, folder, env):
    """The framework in the app, signed"""
    replace(framework, folder / framework.name)
    if env.get('EXPANDED_CODE_SIGN_IDENTITY') and env.get('CODE_SIGNING_ALLOWED') != 'NO':
        subprocess.run([str(native.KIT / 'swb/bin/codesign'), '--force', '--sign', env['EXPANDED_CODE_SIGN_IDENTITY'], '--preserve-metadata=identifier,entitlements',
                        str(folder / framework.name)], check=True)


def cinterop(file, env=os.environ):
    """The klib of one cinterop of the project. It is made anew each time: only clang knows which headers it reads, and nothing is linked again for one that is the same."""
    one = json.loads(Path(file).read_text())
    out, log = Path(one['out']), Path(one['out'] + '.log')
    shutil.rmtree(out, ignore_errors=True)
    out.unlink(missing_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    words = [*one['words'], *([] if out.suffix == '.klib' else ['-nopack'])]
    with kept.private(log, 'wb') as said:
        done = subprocess.run(native.headers(one['version'], words, out, Path(env['SDKROOT']).resolve()), stdin=subprocess.DEVNULL, stdout=said, stderr=subprocess.STDOUT,
                              env=dict(env, KONAN_USE_INTERNAL_SERVER='1'))
    shutil.rmtree(str(out) + '-build', ignore_errors=True)
    if done.returncode or not out.exists():
        lines = [line for line in log.read_text(errors='replace').splitlines() if not line.lstrip().startswith('at ')]
        stop('Kotlin could not read the headers of the cinterop %s of %s' % (one['name'], one['project']), lines, log)


def main(file, env=os.environ):
    lacks = [name for name in ('PLATFORM_NAME', 'CONFIGURATION', 'SDK_NAME', 'SDKROOT', 'TARGET_BUILD_DIR') if not env.get(name)]
    if lacks:
        raise Fail('%s is not set: this runs in a script phase of a build' % ' and '.join(lacks))
    if env['PLATFORM_NAME'] != 'iphonesimulator':
        raise Fail('Kotlin frameworks are linked for the iOS simulator only, not for %s' % env['PLATFORM_NAME'])
    one, products = json.loads(Path(file).read_text()), Path(env['TARGET_BUILD_DIR'])
    out = Path(one['build'], 'xcode-frameworks', env['CONFIGURATION'], env['SDK_NAME'])
    framework = out / (one['name'] + '.framework')
    link(one, out, Path(env['SDKROOT']).resolve(), env)
    for step in one['lost']:
        say("warning: the step %s does not run: it follows Gradle's own link of the framework of %s, and flb links that without Gradle" % (step, one['project']))
    if one['place']:                                                # the pod's podspec names this folder
        place, resources = Path(one['place']), Path(one['build'], 'compose/cocoapods')
        replace(framework, place / framework.name)
        shutil.rmtree(place / (framework.name + '.dSYM'), ignore_errors=True)       # an empty one of Kotlin's stand-in for the framework, at which a phase of CocoaPods stops
    else:
        resources = products / env.get('CONTENTS_FOLDER_PATH', '')
        if not one['static'] and env.get('FRAMEWORKS_FOLDER_PATH'):
            embed(framework, products / env['FRAMEWORKS_FOLDER_PATH'], env)
        if one['linked'] and env.get('BUILT_PRODUCTS_DIR'):
            beside = Path(env['BUILT_PRODUCTS_DIR'], framework.name)
            if beside.is_dir() and not beside.is_symlink():
                shutil.rmtree(beside)
            beside.parent.mkdir(parents=True, exist_ok=True)
            native.link(beside, framework)
    words = resources / 'compose-resources'
    if one['resources']:
        replace(one['resources'], words)
    elif one['older']:
        shutil.rmtree(words, ignore_errors=True)
    for folder in one['older']:
        add(Path(folder), words)


if __name__ == '__main__':
    try:
        cinterop(sys.argv[2]) if sys.argv[1] == '--cinterop' else main(sys.argv[1])
    except Fail as error:
        first, *more = str(error).splitlines()
        sys.exit('\n'.join(['error: ' + first, *more]))
    except subprocess.CalledProcessError as error:
        sys.exit('error: %s failed (%d)' % (Path(error.cmd[0]).name, error.returncode))
