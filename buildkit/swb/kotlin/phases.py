"""The Kotlin part of an app: a script phase that has Gradle make a framework of a Kotlin module, or a pod whose phase does.

Kotlin's own plugin makes frameworks for iOS on a Mac alone. ready() is called before a build. It finds the phase, stops at once at what cannot be built here, fetches the
compilers (native.py), and returns the variables with which the Gradle of that phase links the framework here (flb.init.gradle, framework.py).

Gradle reads the script flb.init.gradle through a small file in its own folder init.d, in the user's home. That file does nothing in a Gradle that was not started by a build of flb."""
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))
import pbx  # noqa: E402
import workspace  # noqa: E402
from kotlin import native  # noqa: E402
from listen import Fail, say, why  # noqa: E402

TASK = re.compile(r'\b(embedAndSign\w*AppleFrameworkForXcode|embedSwiftExportForXcode|syncFramework|link(?:\w+?)?(?:Debug|Release)FrameworkIos\w+|assemble\w*XCFramework)\b')
IN_A_PROJECT = re.compile(r'ForXcode|syncFramework|FrameworkIos|XCFramework')            # one of these, before a script is out of its quotes
GRADLE = re.compile(r'\bgradlew?\b')
MODULE = r'(?<![\w.-])((?::[\w.-]+)+):%s\b'
FOLDER = re.compile(r'(?:\bcd|\s-p|\s--project-dir)[ =]+["\']?\$[({]?(?:SRCROOT|PROJECT_DIR|SOURCE_ROOT)[)}]?((?:/[^"\'\s;&|]*)?)')
SETTINGS = ('settings.gradle.kts', 'settings.gradle')
BUILDS = ('build.gradle.kts', 'build.gradle')
IDE = 'OVERRIDE_KOTLIN_BUILD_IDE_SUPPORTED'          # YES: the phase of Kotlin's template does nothing, somebody else has made the framework
JAVA = 'sudo apt install openjdk-21-jdk-headless'
STUB = '''// Written by flb, which builds iOS apps on Linux. Only in a script phase of such a build it gives Kotlin's plugin the task that makes a framework for iOS.
def script = System.getenv('FLB_KOTLIN_INIT')
if (script) apply from: script
'''


def read(path):
    try:
        return Path(path).read_text(errors='replace')
    except OSError:
        return ''


def plain(text):
    """A build file of Gradle's without its comments"""
    return re.sub(r'/\*.*?\*/|(?<![:"\'])//[^\n]*', '', text, flags=re.S)


# ---------------------------------------------------------------- where the Kotlin is
def projects(root):
    """The Xcode projects that a build of ROOT reads"""
    if root.suffix == '.xcodeproj':
        return [root]
    if root.suffix == '.xcworkspace':
        return [Path(one) for one in workspace.members(str(root)) if one.endswith('.xcodeproj')]
    return [*sorted(root.glob('*.xcodeproj')), *sorted(root.glob('ios/*.xcodeproj'))]


def reached(project, target):
    """The targets of the opened PROJECT that are built with the one called TARGET; all of them when it is not in there"""
    waiting, found = [one for one, name, _, _ in project.targets() if name == target or one == target], []
    if not waiting:
        return [one for one, _, _, _ in project.targets()]
    made = {project.o[one].get('productReference'): one for one, _, _, _ in project.targets()}
    while waiting:
        one = waiting.pop()
        if one and one not in found:
            found.append(one)
            values = project.o.get(one, {})
            waiting += [project.o.get(each, {}).get('target') for each in values.get('dependencies') or []]
            files = [project.o.get(each, {}).get('fileRef') for phase in values.get('buildPhases') or [] for each in project.o.get(phase, {}).get('files') or []]
            waiting += [made.get(each) for each in files if each]       # what it links or copies, as Xcode finds it without being told
    return found


def script_phases(root, target, env):
    """(project, name, script) of the phases in a build of TARGET that have Gradle make a framework of Kotlin. The project of CocoaPods is not looked at: the Podfile says it before that is there."""
    for path in projects(root):
        text = read(path / 'project.pbxproj') or read(path / 'project.xcproj') if path.name != 'Pods.xcodeproj' else ''
        if 'gradle' in text and IN_A_PROJECT.search(text):                 # most projects end here, without a second look at a large file
            project = pbx.Project(str(path))
            for one in dict.fromkeys(phase for each in reached(project, target) for phase in project.o.get(each, {}).get('buildPhases') or []):
                values = project.o.get(one, {})
                script = values.get('shellScript', '') if values.get('isa') == 'PBXShellScriptBuildPhase' else ''
                script = re.sub(r'(?m)^[ \t]*#.*$', '', '\n'.join(script) if isinstance(script, list) else script)
                if TASK.search(script) and GRADLE.search(script) and not (IDE in script and env.get(IDE) == 'YES'):
                    yield path, values.get('name', 'Run Script'), script


def pods(folder):
    """The folders of the Kotlin modules that the Podfile in FOLDER takes as pods. The podspec that says so may not be there yet: Gradle makes it."""
    found = []
    for path in re.findall(r"""^[ \t]*pod[ \t(]+["'][^"'\n]+["'][^\n]*?(?::path[ \t]*=>|\bpath:)[ \t]*["']([^"'\n]+)["']""", read(folder / 'Podfile'), re.M):
        module = Path(os.path.normpath(folder / path))
        module = module.parent if module.suffix == '.podspec' else module
        if module not in found and any(re.search(r'\bcocoapods\b', plain(read(module / name))) for name in BUILDS):
            found.append(module)
    return found


def above(folder):
    """The folder of the Gradle build that FOLDER is in, or None"""
    return next((one for one in [folder, *folder.parents][:6] if any((one / name).is_file() for name in SETTINGS)), None)


class Part:
    """The Kotlin part of the app TARGET in ROOT; it is false when there is none"""
    def __init__(self, root, target=None, env=os.environ):
        root = Path(root).resolve()
        folder = root.parent if root.suffix in ('.xcodeproj', '.xcworkspace') else root
        try:
            self.phases = list(script_phases(root, target, env))
        except pbx.NotAProject:                                         # the build says it, with what to do
            self.phases = []
        self.pods = pods(folder) or pods(folder / 'ios')
        self.build = self.module = None                                 # Gradle's folder, and the module's name in it, as :shared
        if self.phases:
            project, self.name, self.script = self.phases[0]
            self.task = TASK.search(self.script)[1]
            leads = FOLDER.search(self.script)
            self.build = above(Path(os.path.normpath(project.parent / leads[1].lstrip('/'))) if leads else project.parent)
            named = re.search(MODULE % self.task, self.script)
            self.module = named and named[1]
        if self.pods:
            self.name, self.script, self.task, self.build = 'Build ' + self.pods[0].name, './gradlew', 'syncFramework', above(self.pods[0])

    def __bool__(self):
        return bool(self.phases or self.pods)

    def fail(self, why):
        raise Fail('the phase "%s" makes a framework of Kotlin code, and %s' % (self.name, why))

    # ------------------------------------------------------------ what stops the build at once
    def look(self, env):
        """Stop at what cannot be built here, as far as the files say it. Returns the Java and the version of Kotlin, None when no file says that."""
        if self.task == 'embedSwiftExportForXcode':
            self.fail("does it by Kotlin's export to Swift (embedSwiftExportForXcode). That one writes Swift code and compiles it with Xcode's own tools, on a Mac alone. "
                      'The task embedAndSignAppleFrameworkForXcode, which makes a framework, works here')
        if not self.task.startswith('embedAndSign') and not self.pods:
            self.fail(('does it with syncFramework, a task for a module that the Podfile names as a pod' if self.task == 'syncFramework' else 'calls %s, a step of Gradle\'s that runs on a Mac alone' % self.task)
                      + '. In a project of its own the phase calls embedAndSignAppleFrameworkForXcode, and that works here')
        if not self.build:
            self.fail('no settings.gradle.kts lies above it. Is the Kotlin part of the project checked out?')
        java = java_home(env)
        if not java:
            self.fail('Gradle, which builds it, needs Java, and there is none on this machine. %s installs it' % JAVA)
        if re.search(r'\bgradlew\b', self.script):
            if not (self.build / 'gradlew').is_file():
                self.fail('%s has no gradlew. `gradle wrapper` there makes it, or it comes back out of the repository' % self.build)
            if 'GradleWrapperMain' in read(self.build / 'gradlew') and not (self.build / 'gradle/wrapper/gradle-wrapper.jar').is_file():
                self.fail('gradlew in %s lacks gradle/wrapper/gradle-wrapper.jar, which repositories often leave out. `gradle wrapper` there makes it' % self.build)
        elif not shutil.which('gradle', path=env.get('PATH')):
            self.fail('calls `gradle`, which is not on the PATH')
        version = env.get('FLB_KOTLIN') or kotlin_version(self.build)
        if version:
            native.linker_for(version)
        self.foreign_code(version)
        return java, version

    def modules(self):
        """The folders of the module and of those that it uses, by the names in the build files"""
        waiting = [*self.pods] or [self.folder(self.module)] if self.pods or self.module else []
        found = []
        while waiting:
            one = waiting.pop(0)
            if one not in found and one.is_dir():
                found.append(one)
                text = plain(''.join(read(one / name) for name in BUILDS))
                waiting += [self.folder(name) for name in re.findall(r"""\bproject\s*\(\s*(?:path\s*[:=]\s*)?["'](:[\w:.-]+)["']""", text)]
                waiting += [self.folder(':' + name.replace('.', ':')) for name in re.findall(r'\bprojects\.([a-zA-Z][\w.]*)', text)]
        return found

    def folder(self, module):
        return self.build.joinpath(*module.strip(':').split(':'))

    def foreign_code(self, version):
        """SKIE and code in other languages, where a build file says it plainly. Gradle knows it for certain, but it asks the network for minutes first; flb.init.gradle has the
        same sentences for the rest."""
        skie = {re.sub(r'[-_]', '.', name) for name, one in catalog(self.build).get('plugins', {}).items() if plugin(one)[0] == 'co.touchlab.skie'}
        for folder in self.modules():
            text = plain(''.join(read(folder / name) for name in BUILDS))
            applied = [line for line in text.splitlines() if not re.search(r'\bapply\s*\(?\s*false', line)]
            if any(re.search(r"""\bid\s*\(?\s*["']co\.touchlab\.skie["']""", line) or any(re.search(r'\balias\s*\(\s*\w+\.plugins\.%s\s*\)' % re.escape(name), line) for name in skie) for line in applied):
                self.fail("the module %s uses SKIE. That one compiles Swift code into the framework inside of Gradle's own link, on a Mac alone. "
                          "Without the plugin the framework can be made here, for an app whose Swift code does not use what SKIE adds" % folder)
            pods = [more for more in re.findall(r'\bpod\s*\(\s*["\'][^"\'\n]+["\'][^)\n]*\)[ \t]*(\{[^}]*\})?', text) if not re.search(r'(?<!\w)linkOnly\s*=\s*true', more)]     # of the Kotlin code
            if re.search(r'\b(?:linux|mingw|macos|tvos|watchos|androidNative)(?:X64|Arm64|X86|Arm32|SimulatorArm64)\s*[({]', text):
                continue                                                # it can be for one of those alone
            if pods or re.search(r'\bswiftPMDependencies\s*\{', text):
                self.fail('the module %s calls code of pods or of Swift packages. Kotlin builds that code with Xcode, on a Mac alone. '
                          'An XCFramework that Kotlin made of the module there (assembleXCFramework), in the app in the place of this phase, can be used here' % folder)
            if version and native.numbers(version) < native.INTEROP and re.search(r'\bcinterops\b\s*(?:\{|\.\s*(?:create|register|maybeCreate)\b)', text):
                self.fail('the module %s calls code in C or Objective-C through cinterop. That can be built here with Kotlin %d.%d and newer, and the project uses %s' % (folder, *native.INTEROP, version))

    # ------------------------------------------------------------ Gradle
    def command(self):
        return [str(self.build / 'gradlew')] if re.search(r'\bgradlew\b', self.script) else ['gradle']

    def gradle(self, words, env, what):
        """What Gradle says to WORDS. Stops with its own reason when it fails."""
        done = subprocess.run([*self.command(), '-q', '--console=plain', *words], cwd=self.build, env=dict(env, PLATFORM_NAME='iphonesimulator', CONFIGURATION='Debug'),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, errors='replace')
        if done.returncode:
            raise Fail('Gradle could not %s in %s:\n%s' % (what, self.build, '\n'.join(why(done.stderr))))
        return done.stdout

    def ask(self, env):
        """The version of Kotlin, when no file says it: Gradle knows it once it has read the project."""
        say('the build files in %s do not say their version of Kotlin plainly; asking Gradle' % self.build)
        words = ['-p', str(self.pods[0]), 'help'] if self.pods else [(self.module or '') + ':help']
        said = re.search(r'^FLB_KOTLIN\t(\S+)$', self.gradle(words, dict(env, FLB_KOTLIN_ASK='1'), 'read the project'), re.M)
        if not said:
            raise Fail('Gradle does not say which version of Kotlin the project in %s uses. FLB_KOTLIN=X.Y.Z in the environment says it to flb' % self.build)
        return said[1]

    def pod_files(self, env):
        """What `pod install` reads of a Kotlin module: its podspec, and a framework that stands in until the build has linked the real one. Kotlin's own tasks make both, on a Mac when the
        project is opened in the editor."""
        for folder in self.pods:
            tasks = ([] if any(folder.glob('*.podspec')) else ['podspec']) + ([] if any(folder.glob('build/cocoapods/framework/*.framework')) else ['generateDummyFramework'])
            if tasks:
                say('Gradle makes what CocoaPods reads of the Kotlin module %s' % folder.name)
                self.gradle(['-p', str(folder), *tasks], env, 'make ' + ' and '.join(tasks))
            for spec in folder.glob('*.podspec'):                       # CocoaPods takes a folder of resources only when it is there; the build fills it
                for name in re.findall(r"""["'](build/compose/[\w./-]+)["']""", read(spec)):
                    if '..' not in name:
                        (folder / name).mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- what the build files say
def catalog(build):
    """gradle/libs.versions.toml"""
    try:
        return tomllib.loads(read(build / 'gradle/libs.versions.toml'))
    except tomllib.TOMLDecodeError:
        return {}


def plugin(one):
    """(identifier, version or None) of an entry of a catalog: "id:version", or a table with id, module or group and name. The version can be the name of another entry."""
    if isinstance(one, str):
        name, _, version = one.rpartition(':')
        return name, version
    return one.get('id') or one.get('module') or '%s:%s' % (one.get('group'), one.get('name')), one.get('version')


def kotlin_version(build):
    """The version of Kotlin that the files of the Gradle build in BUILD name, or None when none says it plainly"""
    def shaped(text):
        return text.strip() if isinstance(text, str) and re.fullmatch(r'\s*\d+\.\d+[\w.+-]*\s*', text) else None

    def meant(version):
        if isinstance(version, dict) and 'ref' in version:
            version = listed.get('versions', {}).get(version['ref'])
        return shaped(version.get('strictly') or version.get('require') or version.get('prefer') if isinstance(version, dict) else version)

    for name in (*BUILDS, *SETTINGS):
        for found in re.findall(r"""(?:kotlin\(\s*["']multiplatform["']\s*\)|id\s*\(?\s*["']org\.jetbrains\.kotlin\.multiplatform["']\s*\)?)\s*version\s*\(?\s*["']([^"']+)["']""", plain(read(build / name))):
            if shaped(found):
                return shaped(found)
    listed = catalog(build)
    plugins, libraries = [[plugin(one) for one in listed.get(kind, {}).values()] for kind in ('plugins', 'libraries')]
    # the plugin itself; Kotlin's plugin for Gradle, as build logic of the project names it; then any other of Kotlin's own plugins, which all have its version
    for wanted in ([version for name, version in plugins if name == 'org.jetbrains.kotlin.multiplatform'], [version for name, version in libraries if name == 'org.jetbrains.kotlin:kotlin-gradle-plugin'],
                   re.findall(r'^\s*kotlin[._]?[vV]ersion\s*=\s*(\S+)', read(build / 'gradle.properties'), re.M),
                   [version for name, version in plugins if name.startswith('org.jetbrains.kotlin.')], [listed.get('versions', {}).get('kotlin')]):
        found = next(filter(None, map(meant, wanted)), None)
        if found:
            return found
    return None


def java_home(env):
    """The folder of the Java that Gradle will take, or None"""
    home = env.get('JAVA_HOME')
    if home and os.access(Path(home, 'bin/java'), os.X_OK):
        return home
    java = shutil.which('java', path=env.get('PATH'))
    return str(Path(java).resolve().parents[1]) if java else None


# ---------------------------------------------------------------- the build
def android(env, build):
    """ANDROID_HOME for a project with an Android part on a machine that has no Android SDK, as {name: value}. Gradle reads every module of the project first, and Android's plugin asks there
    where the SDK lies, though nothing of it is needed for iOS: an empty folder is answer enough. What really needs the SDK still stops, with Gradle's own reason."""
    if env.get('ANDROID_HOME') or env.get('ANDROID_SDK_ROOT') or re.search(r'^\s*(?:sdk|android)\.dir\s*[=:]', read(build / 'local.properties'), re.M):
        return {}
    if not any('com.android' in read(one) for one in [*(build / 'gradle').glob('*.toml'), *(each for name in BUILDS + SETTINGS for depth in ('', '*/', '*/*/') for each in build.glob(depth + name))]):
        return {}
    usual, empty = Path.home() / 'Android/Sdk', native.store() / 'no-android-sdk'
    if usual.is_dir():
        return {'ANDROID_HOME': str(usual)}
    empty.mkdir(parents=True, exist_ok=True)
    return {'ANDROID_HOME': str(empty)}


def variables(env, java, version, build):
    """The variables for the Gradle of the phase"""
    home = Path(env.get('GRADLE_USER_HOME') or Path.home() / '.gradle')
    stub = home / 'init.d/flb-kotlin.gradle'
    if read(stub) != STUB:
        stub.parent.mkdir(parents=True, exist_ok=True)
        stub.write_text(STUB)
    compiler = str(native.compiles(version or native.ARM))
    # A daemon can be one that was started without all this, and with a stored configuration Gradle would not read the script at all. With "on demand" it looks for the
    # task before the script has added it. Kotlin 2.0 and 2.1 compile for iOS elsewhere than on a Mac only when they are asked to.
    options = [env.get('GRADLE_OPTS', ''), '-Dorg.gradle.daemon=false', '-Dorg.gradle.configuration-cache=false', '-Dorg.gradle.unsafe.configuration-cache=false',
               '-Dorg.gradle.configureondemand=false', '-Dorg.gradle.project.kotlin.native.enableKlibsCrossCompilation=true', '-Dorg.gradle.project.kotlin.native.home=' + compiler]
    return {'FLB_KOTLIN_INIT': str(HERE / 'flb.init.gradle'), 'FLB_KOTLIN_TOOL': str(HERE / 'framework.py'), 'GRADLE_USER_HOME': str(home), 'JAVA_HOME': java,
            # On a machine that is new for each build it would only cost time to compile whole libraries for the next one
            'FLB_KOTLIN_KEEP': env.get('FLB_KOTLIN_KEEP') or ('0' if env.get('CI') else '1'),
            'GRADLE_OPTS': ' '.join(filter(None, options)), **android(env, build), **({'FLB_KOTLIN_VERSION': version} if version else {})}


def folder(root, target=None, env=os.environ):
    """The folder with the Kotlin code in a build of TARGET in ROOT and all that Gradle reads for it, or None. `flb dev` watches it: it lies beside the app's project, which does not name it."""
    return Part(root, target, env).build


def ready(root, target=None, env=os.environ):
    """What a build of TARGET in ROOT needs in its environment for its Kotlin part, with everything fetched that it takes. Nothing for an app without one."""
    part = None if env.get('FLB_KOTLIN_INIT') else Part(root, target, env)
    if not part:
        return {}
    java, version = part.look(env)
    if re.search(r'[\s"\'\\]', str(native.store())):                    # gradlew reads GRADLE_OPTS as a shell does
        raise Fail('the Kotlin of this app cannot be built with a cache in %s: Gradle takes no blank or quote in that path. Set FLB_CACHE to another folder' % native.store())
    if not version:
        version = part.ask({**env, **variables(env, java, None, part.build)})
        native.linker_for(version)
    native.prepare(version)
    made = variables(env, java, version, part.build)
    part.pod_files({**env, **made})
    return made


if __name__ == '__main__':
    print(json.dumps(ready(*sys.argv[1:]), indent=1))
