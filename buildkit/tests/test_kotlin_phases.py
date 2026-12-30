"""The Kotlin part of an app (swb/kotlin/phases.py): how it is found, what stops the build at once, and what the Gradle of its script phase gets. Gradle is a program that writes
down its words, and nothing is fetched."""
import json
import os
import plistlib
import re
import shutil
import sys
import types
from pathlib import Path

from support import ROOT, Case, load, unittest

sys.path.insert(0, str(ROOT / 'swb'))
import scripts  # noqa: E402
from kotlin import native, phases  # noqa: E402
from listen import Fail  # noqa: E402

flb, build = load('flb'), load('swb/build.py')
patch = unittest.mock.patch
EXAMPLE = ROOT / 'examples/kotlin'
PHASE = 'cd "$SRCROOT/.."\n./gradlew :shared:embedAndSignAppleFrameworkForXcode\n'
MODULE = 'kotlin {\n    iosSimulatorArm64()\n}\n'


class PhaseCase(Case):
    def setUp(self):
        super().setUp()
        self.java = self.stand_in(self.dir / 'java/bin/java').parents[1]
        self.env = {'PATH': '/usr/bin:/bin', 'JAVA_HOME': str(self.java), 'GRADLE_USER_HOME': str(self.dir / 'gradle')}
        self.fetched, self.told = [], []
        for one in (patch.dict(os.environ, FLB_CACHE=str(self.dir / 'cache')), patch.object(native, 'prepare', lambda version: self.fetched.append(version)),
                    patch.object(native, 'compiles', lambda version: Path('/compiles-' + version)), patch.object(phases, 'say', self.told.append)):
            one.start()
            self.addCleanup(one.stop)

    def app(self, script=PHASE, gradle='#!/bin/sh\n', name='App', other_target=False, **files):
        """A project with SCRIPT as a phase, below a Gradle build with the module shared. Returns the .xcodeproj."""
        quoted = script.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')
        more = 'T2 = {isa = PBXNativeTarget; name = Plain; productType = "com.apple.product-type.application"; buildPhases = (); dependencies = (); };' if other_target else ''
        self.file('ios/%s.xcodeproj/project.pbxproj' % name, '''// !$*UTF8*$!
{ rootObject = P; objects = {
    P = {isa = PBXProject; targets = (T, %s); };
    T = {isa = PBXNativeTarget; name = App; productType = "com.apple.product-type.application"; buildPhases = (S); dependencies = (); };
    %s
    S = {isa = PBXShellScriptBuildPhase; name = "Compile Kotlin"; shellScript = "%s"; };
}; }
''' % ('T2' if other_target else '', more, quoted))
        for path, text in {'settings.gradle.kts': 'include(":shared")', 'build.gradle.kts': 'plugins { kotlin("multiplatform") version "2.4.21" apply false }', 'shared/build.gradle.kts': MODULE,
                           'gradlew': gradle, **files}.items():
            if text is not None:
                self.file(path, text)
        if (self.dir / 'gradlew').is_file():
            (self.dir / 'gradlew').chmod(0o755)
        return self.dir / ('ios/%s.xcodeproj' % name)

    def stops(self, words, root, target=None, **env):
        with self.assertRaisesRegex(Fail, words) as caught:
            phases.ready(root, target, {**self.env, **env})
        self.assertEqual(self.fetched, [], 'it was fetched first')
        return str(caught.exception)


class Found(PhaseCase):
    def test_the_phase_its_module_and_its_gradle(self):
        for script, module in ((PHASE, ':shared'), (PHASE.replace(':shared:', ':app:shared:'), ':app:shared'), ('"$SRCROOT/../gradlew" -p "$SRCROOT/.." :shared:embedAndSignAppleFrameworkForXcode', ':shared'),
                               ('cd "$SRCROOT"\n./gradlew embedAndSignAppleFrameworkForXcode', None), ('cd ${SRCROOT}/../\nexec ./gradlew -i ":shared:embedAndSignSharedAppleFrameworkForXcode"', ':shared'),
                               ('# ./gradlew :old:embedAndSignAppleFrameworkForXcode\n' + PHASE, ':shared')):
            with self.subTest(script):
                part = phases.Part(self.app(script), None, {})
                self.assertEqual((bool(part), part.module, part.build, part.name), (True, module, self.dir, 'Compile Kotlin'))

    def test_a_project_in_the_format_of_xcode_27(self):
        old = self.app()
        (old / 'project.pbxproj').unlink()
        whole = re.sub(r'"script": "[^\n]*"', lambda _: '"script": ' + json.dumps(PHASE), (ROOT / 'tests/counter/project.xcproj').read_text())
        self.file(old / 'project.xcproj', whole)
        part = phases.Part(old, 'Counter', {})
        self.assertEqual((bool(part), part.module, part.build, part.name), (True, ':shared', self.dir, 'Stamp the build'))

    def test_every_way_to_name_the_app(self):
        project = self.app()
        self.file('ios/App.xcworkspace/contents.xcworkspacedata', '<Workspace version="1.0"><FileRef location="group:App.xcodeproj"/><FileRef location="group:Gone.xcodeproj"/></Workspace>')
        for root in (project, project.with_suffix('.xcworkspace'), project.parent, self.dir):        # the last: a folder with ios, as of React Native
            self.assertTrue(phases.Part(root, 'App', {}), root)

    def test_an_app_without_kotlin(self):
        for script in ('./gradlew assemble', 'echo embedAndSignAppleFrameworkForXcode', '# ./gradlew :shared:embedAndSignAppleFrameworkForXcode', 'swiftlint'):
            with self.subTest(script):
                self.assertEqual(phases.ready(self.app(script), None, {}), {})
        self.file('ios/App.xcodeproj/project.pbxproj', 'gradlew embedAndSignAppleFrameworkForXcode {')          # broken: the build has its own sentence for that
        self.assertEqual(phases.ready(self.dir / 'ios/App.xcodeproj', None, {}), {})
        self.assertEqual(phases.ready(self.dir / 'nothing.xcodeproj', None, {}), {})
        self.assertFalse((self.dir / 'gradle').exists())

    def test_another_target_of_the_project(self):
        project = self.app(other_target=True)
        self.assertEqual((bool(phases.Part(project, 'App', {})), bool(phases.Part(project, 'Plain', {})), bool(phases.Part(project, None, {}))), (True, False, True))
        text = (project / 'project.pbxproj').read_text()
        for change in (('buildPhases = (); dependencies = ();', 'buildPhases = (); dependencies = (D); };\nD = {isa = PBXTargetDependency; target = T;'),
                       ('buildPhases = (); dependencies = ();', 'buildPhases = (F); dependencies = (); };\nF = {isa = PBXFrameworksBuildPhase; files = (B); }; B = {isa = PBXBuildFile; fileRef = R;')):
            (project / 'project.pbxproj').write_text(text.replace(*change).replace('name = App;', 'name = App; productReference = R;'))
            self.assertTrue(phases.Part(project, 'Plain', {}), change)

    def test_somebody_else_makes_the_framework(self):
        script = 'if [ "YES" = "$OVERRIDE_KOTLIN_BUILD_IDE_SUPPORTED" ]; then\n  exit 0\nfi\n' + PHASE
        self.assertFalse(phases.Part(self.app(script), None, {'OVERRIDE_KOTLIN_BUILD_IDE_SUPPORTED': 'YES'}))
        self.assertTrue(phases.Part(self.app(script), None, {}))
        self.assertTrue(phases.Part(self.app(), None, {'OVERRIDE_KOTLIN_BUILD_IDE_SUPPORTED': 'YES'}))

    def test_the_version_in_the_files(self):
        catalog = 'gradle/libs.versions.toml'
        computed = {'build.gradle.kts': 'plugins { kotlin("multiplatform") version kotlinVer apply false }'}
        for number, (files, wanted) in enumerate((
                ({'build.gradle.kts': 'plugins {\n    kotlin("multiplatform") version "2.4.21" apply false\n}\n'}, '2.4.21'),
                ({'build.gradle.kts': '// kotlin("multiplatform") version "1.9.0"\nplugins { kotlin("multiplatform").version("2.4.21") }'}, None),
                ({'settings.gradle.kts': 'plugins { id("org.jetbrains.kotlin.multiplatform") version "2.3.0" }'}, '2.3.0'),
                ({'build.gradle': "plugins { id 'org.jetbrains.kotlin.multiplatform' version '2.2.0' apply false }"}, '2.2.0'),
                ({catalog: '[versions]\nk = "2.3.20"\n[plugins]\nkmp = { id = "org.jetbrains.kotlin.multiplatform", version.ref = "k" }\n'}, '2.3.20'),
                ({catalog: '[versions]\nk = { strictly = "2.3.21" }\n[plugins]\nkmp = { id = "org.jetbrains.kotlin.multiplatform", version.ref = "k" }\n'}, '2.3.21'),
                ({catalog: '[plugins]\nkmp = { id = "org.jetbrains.kotlin.multiplatform", version = "2.5.0" }\n'}, '2.5.0'),
                ({catalog: '[plugins]\nkmp = "org.jetbrains.kotlin.multiplatform:2.5.0"\n'}, '2.5.0'),
                ({'gradle.properties': 'kotlin.version=2.1.0\n'}, '2.1.0'),
                # a word of Groovy's is no version: the next file says it, or none
                ({'settings.gradle': "plugins { id 'org.jetbrains.kotlin.multiplatform' version \"${kotlin_version}\" }", 'gradle.properties': 'kotlin_version=2.4.21\n'}, '2.4.21'),
                ({**computed, catalog: '[versions]\nk = "2.3.21"\n[plugins]\ncompose = { id = "org.jetbrains.kotlin.plugin.compose", version.ref = "k" }\n'}, '2.3.21'),
                ({**computed, catalog: '[versions]\nkotlin = "2.4.10"\n[plugins]\ncompose = { id = "org.jetbrains.kotlin.plugin.compose" }\n'}, '2.4.10'),
                ({**computed, catalog: '[versions]\nktor = "3.0.0"\n'}, None),
                ({**computed, catalog: 'no toml = = '}, None),
                # build logic of the project's own takes the plugin as a library
                ({catalog: '[versions]\nk = "2.3.20"\n[libraries]\na = { module = "org.jetbrains.kotlin:kotlin-gradle-plugin", version.ref = "k" }\n'}, '2.3.20'),
                ({catalog: '[libraries]\na = { group = "org.jetbrains.kotlin", name = "kotlin-gradle-plugin", version = "2.5.0" }\n'}, '2.5.0'),
                ({catalog: '[libraries]\na = "org.jetbrains.kotlin:kotlin-gradle-plugin:2.2.10"\n'}, '2.2.10'),
                ({'build.gradle.kts': 'plugins { }'}, None))):
            with self.subTest(files):
                folder = self.dir / str(number)
                for name, text in files.items():
                    self.file(folder / name, text)
                self.assertEqual(phases.kotlin_version(folder), wanted)


class Stopped(PhaseCase):
    def test_a_kotlin_that_is_too_old_or_too_new(self):
        for version, words in (('1.9.23', 'before 2.1 compiles for iOS on a Mac alone'), ('2.6.0', 'up to 2.5')):
            self.stops('uses Kotlin %s.*%s' % (re.escape(version), words), self.app(**{'build.gradle.kts': 'plugins { kotlin("multiplatform") version "%s" }' % version}))
        self.assertEqual(phases.ready(self.app(), None, {**self.env, 'FLB_KOTLIN': '2.3.0'})['FLB_KOTLIN_VERSION'], '2.3.0')
        self.assertEqual(self.fetched, ['2.3.0'])

    def test_the_tasks_that_run_on_a_mac_alone(self):
        for task, words in (('embedSwiftExportForXcode', "Kotlin's export to Swift .*embedAndSignAppleFrameworkForXcode, which makes a framework, works here"), ('syncFramework', 'the Podfile names as a pod'),
                            ('linkDebugFrameworkIosSimulatorArm64', 'calls linkDebugFrameworkIosSimulatorArm64, a step'), ('assembleSharedDebugXCFramework', 'a step of Gradle')):
            with self.subTest(task):
                self.assertIn('embedAndSignAppleFrameworkForXcode', self.stops('^the phase "Compile Kotlin" .*' + words, self.app(PHASE.replace('embedAndSignAppleFrameworkForXcode', task))))

    def test_what_gradle_needs(self):
        self.assertIn('sudo apt install openjdk-21-jdk-headless', self.stops('needs Java, and there is none', self.app(), JAVA_HOME='/nowhere', PATH=str(self.dir)))
        project = self.app()
        (self.dir / 'settings.gradle.kts').unlink()
        self.stops('no settings.gradle.kts lies above', project)
        (self.dir / 'gradlew').unlink()
        self.stops(re.escape(str(self.dir)) + ' has no gradlew.*`gradle wrapper`', self.app(gradle=None))
        self.stops('lacks gradle/wrapper/gradle-wrapper.jar', self.app(gradle='#!/bin/sh\nexec java org.gradle.wrapper.GradleWrapperMain\n'))
        self.file('gradle/wrapper/gradle-wrapper.jar')
        self.assertTrue(phases.ready(self.app(gradle='#!/bin/sh\nexec java org.gradle.wrapper.GradleWrapperMain\n'), None, self.env))
        self.fetched.clear()
        self.stops('calls `gradle`, which is not on the PATH', self.app(PHASE.replace('./gradlew', 'gradle')), PATH=str(self.dir))

    def test_the_java(self):
        self.assertEqual(phases.java_home({'JAVA_HOME': str(self.java)}), str(self.java))
        (self.dir / 'bin').mkdir()
        (self.dir / 'bin/java').symlink_to(self.java / 'bin/java')      # Ubuntu's, by way of /etc/alternatives
        self.assertEqual(phases.java_home({'JAVA_HOME': '/nowhere', 'PATH': str(self.dir / 'bin')}), str(self.java))
        self.assertIsNone(phases.java_home({'PATH': '/nowhere'}))

    def test_skie(self):
        words = 'the module .*/shared uses SKIE.*Without the plugin'
        self.stops(words, self.app(**{'shared/build.gradle.kts': 'plugins { id("co.touchlab.skie") version "0.10.6" }\n' + MODULE}))
        catalog = {'gradle/libs.versions.toml': '[plugins]\ntouchlab-skie = { id = "co.touchlab.skie", version = "0.10.6" }\n'}
        self.stops(words, self.app(**{'shared/build.gradle.kts': 'plugins {\n    alias(libs.plugins.touchlab.skie)\n}\n' + MODULE, **catalog}))
        for text in ('plugins {\n    alias(libs.plugins.touchlab.skie) apply false\n}\n', '// id("co.touchlab.skie")\n'):
            self.assertTrue(phases.ready(self.app(**{'shared/build.gradle.kts': text + MODULE, **catalog}), None, self.env))

    def test_code_of_pods_and_packages(self):
        words = 'the module .*/%s calls code of pods or of Swift packages.*assembleXCFramework'
        packages = 'kotlin {\n    iosSimulatorArm64()\n    swiftPMDependencies {\n    }\n}'
        self.stops(words % 'shared', self.app(**{'shared/build.gradle.kts': packages}))
        pod = 'kotlin {\n    iosSimulatorArm64()\n    cocoapods {\n        pod("Some") {%s}\n        framework { }\n    }\n}'
        self.stops(words % 'shared', self.app(**{'shared/build.gradle.kts': pod % ' version = "1.0" '}))
        self.stops(words % 'shared', self.app(**{'shared/build.gradle.kts': pod.replace(' {%s}', '')}))
        self.assertTrue(phases.ready(self.app(**{'shared/build.gradle.kts': pod % '\n    linkOnly = true\n'}), None, self.env))         # it is only named to the linker
        self.fetched.clear()
        # in a module that it uses, by either way to name one
        for used in ('implementation(project(":core:crypto"))', 'api(projects.core.crypto)', "implementation project(path: ':core:crypto')"):
            self.stops(words % 'core/crypto', self.app(**{'shared/build.gradle.kts': MODULE + used, 'core/crypto/build.gradle.kts': packages}))
        # nothing certain: a module that nothing uses, a comment, and a system beside iOS that may be the one that has it
        for more in ({'shared/build.gradle.kts': MODULE}, {'shared/build.gradle.kts': MODULE + '/* swiftPMDependencies { } */'}, {'shared/build.gradle.kts': packages + 'linuxX64 { }'}):
            self.assertTrue(phases.ready(self.app(**more), None, self.env), more)

    def test_cinterop_of_a_kotlin_that_cannot_read_it(self):
        words = r'the module .*/shared calls code in C or Objective-C through cinterop. That can be built here with Kotlin 2\.4 and newer, and the project uses 2\.3\.21'
        block = 'kotlin {\n    iosSimulatorArm64 {\n        compilations.getByName("main") {\n            cinterops {\n                val crypto by creating\n            }\n        }\n    }\n}\n'
        call = 'kotlin {\n    iosArm64().compilations["main"].cinterops.create("crypto")\n    iosSimulatorArm64()\n}'
        for text in (block, call):
            self.stops(words, self.app(**{'shared/build.gradle.kts': text}), FLB_KOTLIN='2.3.21')
            self.assertTrue(phases.ready(self.app(**{'shared/build.gradle.kts': text}), None, {**self.env, 'FLB_KOTLIN': '2.4.0'}))
            self.fetched.clear()

    def test_a_cache_that_gradle_cannot_be_told(self):
        for folder in ('my cache', "a'b", 'a"b', 'a\\b'):
            with patch.dict(os.environ, FLB_CACHE=str(self.dir / folder)):
                self.stops('no blank or quote in that path. Set FLB_CACHE', self.app())


class Ready(PhaseCase):
    def test_what_the_gradle_of_the_phase_gets(self):
        made = phases.ready(self.app(), None, {**self.env, 'GRADLE_OPTS': '-Xmx3g'})
        self.assertEqual(self.fetched, ['2.4.21'])
        self.assertEqual(made, {
            'FLB_KOTLIN_INIT': str(ROOT / 'swb/kotlin/flb.init.gradle'), 'FLB_KOTLIN_TOOL': str(ROOT / 'swb/kotlin/framework.py'), 'FLB_KOTLIN_VERSION': '2.4.21', 'JAVA_HOME': str(self.java),
            'GRADLE_USER_HOME': str(self.dir / 'gradle'), 'FLB_KOTLIN_KEEP': '1',
            'GRADLE_OPTS': '-Xmx3g -Dorg.gradle.daemon=false -Dorg.gradle.configuration-cache=false -Dorg.gradle.unsafe.configuration-cache=false -Dorg.gradle.configureondemand=false '
                           '-Dorg.gradle.project.kotlin.native.enableKlibsCrossCompilation=true -Dorg.gradle.project.kotlin.native.home=/compiles-2.4.21'})
        self.assertTrue(os.access(made['FLB_KOTLIN_TOOL'], os.X_OK))
        self.assertEqual(phases.ready(self.app(), None, {**self.env, **made}), {})      # flb asked before: build.py need not
        self.assertEqual(self.fetched, ['2.4.21'])
        for env, wanted in (({'CI': 'true'}, '0'), ({'CI': 'true', 'FLB_KOTLIN_KEEP': '1'}, '1'), ({'FLB_KOTLIN_KEEP': '0'}, '0')):
            self.assertEqual(phases.ready(self.app(), None, {**self.env, **env})['FLB_KOTLIN_KEEP'], wanted, env)

    def test_the_small_file_in_gradles_own_folder(self):
        stub = self.dir / 'gradle/init.d/flb-kotlin.gradle'
        phases.ready(self.app(), None, self.env)
        os.utime(stub, (1, 1))
        text, before = stub.read_text(), stub.stat().st_mtime_ns
        self.assertIn("if (script) apply from: script", text)
        phases.ready(self.app(), None, self.env)
        self.assertEqual(stub.stat().st_mtime_ns, before)
        stub.write_text('// of an older flb\n')
        phases.ready(self.app(), None, self.env)
        self.assertEqual(stub.read_text(), text)

    def test_an_android_part_without_the_sdk_of_android(self):
        """Gradle reads the Android modules of the project too, and asks where that SDK lies before it makes anything for iOS"""
        home = self.dir / 'home'
        def android(**env):
            with patch.dict(os.environ, HOME=str(home), FLB_CACHE=str(self.dir / 'cache')):
                return phases.ready(project, None, {**self.env, **env}).get('ANDROID_HOME')
        project = self.app()
        self.assertIsNone(android())
        for files in ({'androidApp/build.gradle.kts': 'plugins { id("com.android.application") }'}, {'gradle/libs.versions.toml': '[plugins]\nagp = { id = "com.android.application", version = "8.9.0" }\n'}):
            project = self.app(**files)
            empty = self.dir / 'cache/kotlin/no-android-sdk'
            self.assertEqual(android(), str(empty))
            self.assertEqual(list(empty.iterdir()), [])
            (self.dir / next(iter(files))).unlink()
        project = self.app(**files)
        self.assertIsNone(android(ANDROID_HOME='/sdk'))
        self.assertIsNone(android(ANDROID_SDK_ROOT='/sdk'))
        self.file('local.properties', 'sdk.dir=/sdk\n')
        self.assertIsNone(android())
        (self.dir / 'local.properties').unlink()
        (home / 'Android/Sdk').mkdir(parents=True)
        self.assertEqual(android(), str(home / 'Android/Sdk'))

    def test_gradle_is_asked_when_no_file_says_the_version(self):
        gradle = '#!/bin/sh\n[ "$FLB_KOTLIN_ASK" = 1 ] && [ -f "$FLB_KOTLIN_INIT" ] || exit 1\necho "$@" > asked\nprintf "a line\\nFLB_KOTLIN\\t%s\\n"\n'
        nameless = {'build.gradle.kts': 'plugins { alias(deps.plugins.kmp) }'}
        made = phases.ready(self.app(gradle=gradle % '2.3.21', **nameless), None, self.env)
        self.assertEqual((made['FLB_KOTLIN_VERSION'], self.fetched), ('2.3.21', ['2.3.21']))
        self.assertIn('kotlin.native.home=/compiles-2.3.21', made['GRADLE_OPTS'])
        self.assertNotIn('FLB_KOTLIN_ASK', made)
        self.assertEqual((self.dir / 'asked').read_text().split(), ['-q', '--console=plain', ':shared:help'])
        self.fetched.clear()
        self.stops('uses Kotlin 2.6.0', self.app(gradle=gradle % '2.6.0', **nameless))
        self.stops('FLB_KOTLIN=X.Y.Z in the environment says it', self.app(gradle='#!/bin/sh\necho no such line\n', **nameless))
        said = self.stops('(?s)could not read the project in .*bad catalog\n> alias k$', self.app(gradle='#!/bin/sh\nprintf "\\nFAILURE: x\\n\\n* What went wrong:\\nbad catalog\\n> alias k\\n\\n* Try:\\n> y\\n" >&2; exit 1\n', **nameless))
        self.assertNotIn('Try', said)


class Pod(PhaseCase):
    POD = 'plugins { kotlin("native.cocoapods") }\nkotlin { cocoapods { framework { } } }\n'
    GRADLE = '''#!/bin/sh
echo "$PLATFORM_NAME $@" >> asked
[ -z "$BAD" ] || { printf "* What went wrong:\\nno such task\\n\\n* Try:\\nx\\n" >&2; exit 1; }
case "$*" in *podspec*) printf "spec.resources = ['build/compose/cocoapods/compose-resources', 'build/compose/../../../outside']" > shared/shared.podspec;; esac
mkdir -p shared/build/cocoapods/framework/Shared.framework
'''

    def podfile(self, text="target 'App' do\n  # pod 'old', :path => '../old'\n  pod 'Alamofire'\n  pod 'Local', :path => 'Local'\n  pod 'shared', :path => '../shared'\nend\n", **files):
        project = self.app('echo', gradle=self.GRADLE, **{'shared/build.gradle.kts': self.POD, **files})
        self.file('ios/Podfile', text)
        return project.parent

    def test_it_is_found_and_not_refused(self):
        folder = self.podfile()
        self.file('ios/App.xcworkspace/contents.xcworkspacedata', '<Workspace version="1.0"><FileRef location="group:App.xcodeproj"/><FileRef location="group:Pods/Pods.xcodeproj"/></Workspace>')
        for root in (folder, folder / 'App.xcworkspace', self.dir):
            part = phases.Part(root, None, {})
            self.assertEqual((part.pods, part.build, part.task), ([self.dir / 'shared'], self.dir, 'syncFramework'))
        self.assertEqual(phases.ready(folder, 'App', self.env)['FLB_KOTLIN_VERSION'], '2.4.21')
        for text in ("pod 'shared', path: '../shared/shared.podspec'", 'pod "shared", :path => "../shared", :modular_headers => true'):
            self.assertTrue(phases.Part(self.podfile(text), None, {}), text)
        for text, files in (("pod 'Alamofire'\n", {}), ("pod 'shared', :path => '../shared'\n", {'shared/build.gradle.kts': '/* cocoapods { } */ // cocoapods\n' + MODULE})):
            self.assertFalse(phases.Part(self.podfile(text, **files), None, {}), text)

    def test_the_project_of_cocoapods_is_not_an_app_with_a_phase(self):
        folder = self.podfile("pod 'shared', :path => shared_folder\n")
        script = self.app('"$REPO_ROOT/../gradlew" -p "$REPO_ROOT" :shared:syncFramework').joinpath('project.pbxproj')
        self.file('ios/Pods/Pods.xcodeproj/project.pbxproj', script.read_text())
        script.write_text(script.read_text().replace('gradlew', 'other'))
        self.file('ios/App.xcworkspace/contents.xcworkspacedata', '<Workspace version="1.0"><FileRef location="group:App.xcodeproj"/><FileRef location="group:Pods/Pods.xcodeproj"/></Workspace>')
        self.assertFalse(phases.Part(folder / 'App.xcworkspace', None, {}))         # its syncFramework would be refused, with advice for the app's own project

    def test_what_pod_install_reads_is_made_when_it_is_not_there(self):
        folder = self.podfile()
        with self.assertRaisesRegex(Fail, '(?s)could not make podspec and generateDummyFramework in .*no such task$'):
            phases.ready(folder, None, {**self.env, 'BAD': '1'})
        (self.dir / 'asked').unlink()
        phases.ready(folder, None, self.env)
        asked = 'iphonesimulator -q --console=plain -p %s ' % (self.dir / 'shared')
        self.assertEqual((self.dir / 'asked').read_text(), asked + 'podspec generateDummyFramework\n')
        self.assertTrue((self.dir / 'shared/build/compose/cocoapods/compose-resources').is_dir())       # CocoaPods takes it only when it is there
        self.assertFalse((self.dir / 'outside').exists())
        phases.ready(folder, None, self.env)                            # all there: Gradle is not started
        shutil.rmtree(self.dir / 'shared/build')                        # the project's own podspec stays
        phases.ready(folder, None, self.env)
        self.assertEqual((self.dir / 'asked').read_text().splitlines()[1:], [asked + 'generateDummyFramework'])

    def test_beside_the_phase_of_the_app(self):
        """An app that takes Kotlin by the usual phase and another pod from a folder"""
        project = self.app()
        self.file('ios/Podfile', "pod 'Local', :path => 'Local'\n")
        self.file('ios/Local/Local.podspec')
        self.assertEqual(phases.ready(project.parent, None, self.env)['FLB_KOTLIN_VERSION'], '2.4.21')
        self.assertFalse((self.dir / 'asked').exists())


class Started(unittest.TestCase):
    def test_the_phase_starts_gradle(self):
        """An older flb put a program into the phase that said that Kotlin cannot be built, and Gradle did not run"""
        pod = 'set -ev\n"$PODS_TARGET_SRCROOT/../gradlew" -p "$PODS_TARGET_SRCROOT" $KOTLIN_PROJECT_PATH:syncFramework -Pkotlin.native.cocoapods.archs="$ARCHS"\n'
        for text in (PHASE, 'if [ "YES" = "$OVERRIDE_KOTLIN_BUILD_IDE_SUPPORTED" ]; then\n  exit 0\nfi\n' + PHASE, pod):
            self.assertEqual(scripts.for_linux(text, 'Compile Kotlin Framework'), text)


class Asked(PhaseCase):
    """Who asks for it: flb before anything else, and build.py for those that call `bkit swb` themselves"""
    def test_flb_asks_before_it_installs_pods(self):
        for kind, asked in (('pods', True), ('xcodeproj', True), ('workspace', True), ('javascript', True), ('flutter', True), ('package', False), ('swift', False)):
            with self.subTest(kind):
                project = object.__new__(flb.Project)
                project.kind, project.root, project.base, project.options, seen = kind, self.dir, {'A': '1'}, types.SimpleNamespace(target='App'), []
                for name in ('xcode', 'pods', 'javascript', 'flutter', 'package', 'folder'):
                    setattr(project, name, lambda: seen.append(project.base))
                with patch.object(project, 'lock', lambda: None), patch.object(flb.ours('kotlin.phases'), 'ready', lambda *words: {'words': words}):
                    project.build()
                self.assertEqual(seen, [{'A': '1', 'words': (self.dir, 'App', {'A': '1'})} if asked else {'A': '1'}])

    def test_the_build_asks_too(self):
        class Reached(Exception):
            pass

        def next_step():
            raise Reached()
        with patch.dict(os.environ, SDK=str(self.sdk('A.sdk')), SDK_VERSION='27.3'):
            one = build.Build(str(self.app()), 'App', str(self.dir / 'work'), 'Debug')
        with patch.object(build.phases, 'ready', lambda root, target, env: {'said': (root, target, env['PATH'])}), patch.object(one, 'forget_another_kit', next_step), self.assertRaises(Reached):
            one.run()
        self.assertEqual(one.env['said'], (self.dir / 'ios/App.xcodeproj', 'App', one.env['PATH']))

    def test_a_reason_stops_the_build_with_one_line(self):
        project = self.app(**{'build.gradle.kts': 'plugins { kotlin("multiplatform") version "1.9.0" }'})
        done = self.run_tool(ROOT / 'swb/build.py', project, 'App', self.dir / 'work', 'Debug', code=1, env={**self.env, 'SDK': str(self.sdk('A.sdk')), 'SDK_VERSION': '27.3'})
        self.assertRegex(done.stderr, r'^error: the project uses Kotlin 1\.9\.0\. .*\n$')


class Example(unittest.TestCase):
    def test_the_three_apps(self):
        for folder, task, module in (('App', 'embedAndSignAppleFrameworkForXcode', 'shared'), ('ComposeApp', 'embedAndSignAppleFrameworkForXcode', 'compose'), ('PodApp', 'syncFramework', 'counted')):
            part = phases.Part(EXAMPLE / folder, None, {})
            self.assertEqual((part.task, part.build, part.modules()), (task, EXAMPLE, [EXAMPLE / module]))
        self.assertEqual(native.linker_for(phases.kotlin_version(EXAMPLE)), '2.4.21')

    def test_what_compose_wants_of_an_app(self):
        """It stops at launch without this word, and the build setting for it reaches no Info.plist"""
        self.assertIs(plistlib.loads((EXAMPLE / 'ComposeApp/Info.plist').read_bytes())['CADisableMinimumFrameDurationOnPhone'], True)
        self.assertEqual((EXAMPLE / 'ComposeApp/TallyCompose.xcodeproj/project.pbxproj').read_text().count('INFOPLIST_FILE = Info.plist;'), 2)


if __name__ == '__main__':
    unittest.main()
