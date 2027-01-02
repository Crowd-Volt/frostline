"""What to do when CocoaPods refuses a Podfile, or when a build stops at what CocoaPods or React Native wrote: the words that they leave out."""
import re
import shlex
from pathlib import Path

import advice as others
import not_there
from listen import read_json

KIT = Path(__file__).resolve().parents[2]
PLUGIN = re.compile(r'^\[!\] Your Podfile requires that the plugin `([\w.-]+)` be installed', re.M)
OTHER_FILE = re.compile(r'^\[!\] Error installing (\S+)\n+Verification checksum was incorrect', re.M)
NO_PROJECT = re.compile(r'^\[!\] Could not automatically select an Xcode project', re.M)
WRONG = re.compile(r'^\[!\] Invalid `Podfile` file: (?:\S*Podfile:\d+: )?syntax error', re.M)
KOTLIN = re.compile(r'gradlew \S*:generateDummyFramework')

NO_TARGET = re.compile(r'^\[!\] Unable to find a target named `([^`]+)` in project `([^`]+)`(?:, did find ([^\n]+?)\.?)?$', re.M)
LOCKED = re.compile(r'^\[!\] CocoaPods could not find compatible versions for pod "[^\n]+\n  In snapshot \(Podfile\.lock\):\n.*?^ *You should run `pod update ([^`]+)`', re.M | re.S)
NEWER = re.compile(r"^Specs satisfying the `([\w+.-]+)[^\n]*` dependency were found, but they required a higher minimum deployment target", re.M)
OLDER_ONLY = re.compile(r"^\[!\] The plist file at path `(.+)/project\.pbxproj` doesn't exist", re.M)
WANTS = re.compile(r"""\.(?:platform\s*=\s*:ios\s*,|ios\.deployment_target\s*=)\s*['"]([\d.]+)['"]""")


def advice(folder, said):
    """A sentence for the person, or None. SAID: the whole output of `pod install` in FOLDER."""
    unreachable = others.no_network(folder, said, said)
    if unreachable:
        return unreachable
    newer = OLDER_ONLY.search(said)
    if newer and (Path(newer[1]) / 'project.xcproj').is_file():
        return ('CocoaPods 1.16.2 knows only the older format of a project, on a Mac too, and %s is in that of Xcode 27. `flb xcodebuild -project %s -convert-project pbxproj` puts the older one in its place'
                % (newer[1], shlex.quote(newer[1])))
    plugin, file, pod = PLUGIN.search(said), OTHER_FILE.search(said), NEWER.search(said)
    if plugin:
        return ('This puts the plugin into the CocoaPods of these tools: GEM_HOME=%s gem install --no-document %s\nWhen a part of it is written in C, it needs `sudo apt-get install ruby-dev` first' % (
            shlex.quote(str(KIT / 'cocoapods')), plugin[1]))
    if file:
        return ('The address in the podspec of %s gives another file today than the one that the podspec was written for, on a Mac too. A newer version of the package that brings '
                'this podspec has an address that works' % file[1])
    if NO_PROJECT.search(said) and not any(Path(folder).glob('*.xcodeproj')):
        app = Path(folder).parent
        if 'expo' in ((read_json(app / 'package.json') or {}).get('dependencies') or ()):
            return 'There is no Xcode project in %s. `npx expo prebuild --platform ios --clean` in %s deletes that folder and makes it anew, with one' % (folder, app)
        return 'There is no Xcode project in %s. %s' % (folder, not_there.do_as_they_say(not_there.top_of(folder), ['xcodeproj', 'xcodegen']))
    podfile = Path(folder) / 'Podfile'
    if '[!] The Podfile does not contain any dependencies.' in said and podfile.is_file() and not podfile.read_text(errors='replace').strip() and (Path(folder).parent / 'pubspec.yaml').is_file():
        return "%s is empty, so no plug-in of Flutter gets into the app. Delete it: the next build writes Flutter's own" % podfile
    if WRONG.search(said):
        return 'The Podfile itself is wrong there, and CocoaPods refuses it on a Mac too. Mend that line, then build again'
    target, locked = NO_TARGET.search(said), LOCKED.search(said)
    if target:
        return 'The Podfile names the target %s, and %s does not have it%s. CocoaPods refuses that on a Mac too. Write the name of a target of the project into %s, then build again' % (
            target[1], target[2], ', but ' + target[3].replace('`', '') if target[3] else '', Path(folder) / 'Podfile')
    if locked:
        return ('Podfile.lock holds a pod in a version that the packages of the project do not take any more, and CocoaPods refuses that on a Mac too. This changes the version in that file: '
                'cd %s && %s update %s' % (shlex.quote(str(folder)), shlex.quote(str(KIT / 'bin/pod')), ' '.join(map(shlex.quote, locked[1].split()))))
    if KOTLIN.search(said):
        return ('This pod is a module in Kotlin, and flb did not see that before: it reads the folder in the Podfile as it stands there. Write it out, such as '
                ":path => '../shared', then build again")
    if not pod:
        return others.no_program(folder, said, said)
    place = re.search(r'^    %s \(from `([^`]+)`\)' % re.escape(pod[1]), said, re.M)
    place = Path(folder) / place[1] if place else None
    spec = next((one for one in (place, place / (pod[1] + '.podspec')) if one.is_file()), None) if place else None
    wants = WANTS.search(spec.read_text(errors='replace')) if spec else None
    return ('%s needs %s, and the app is made for an older one. A Mac refuses that too. Raise the iOS of the app in both places: `platform :ios, \'%s\'` in %s, and '
            'IPHONEOS_DEPLOYMENT_TARGET (iOS Deployment Target) in the Xcode project' % (pod[1], 'iOS %s' % wants[1] if wants else 'a newer iOS', wants[1] if wants else 'X.Y', Path(folder) / 'Podfile'))


NOT_IN_SYNC, NO_SETTINGS = 'The sandbox is not in sync with the Podfile.lock', 'diff: /Podfile.lock: No such file or directory'
INCLUDE = re.compile(r'or include the `(Target Support Files/[^`]+)` in your build configuration \(`([^`]+)`\)')
NODE = re.compile(r'^\s*export\s+NODE_BINARY=["\']?(/[^"\'\s]+)', re.M)


def after(folder, said, log):
    """The same for a build in FOLDER, where the Podfile is. SAID: the errors as the person read them. LOG: all that `pod install` and the build said."""
    include = INCLUDE.search(log)
    if include and NOT_IN_SYNC in said and NO_SETTINGS in log:      # the script finds that file by a setting of CocoaPods'
        return ('The app does not get the settings of its pods, and `pod install` had warned of it: the project has settings of its own in %s. Write this line at the top of '
                'that file, then build again: #include? "Pods/%s"' % (Path(folder) / include[2], include[1]))
    local = Path(folder) / '.xcode.env.local'
    node = NODE.search(local.read_text(errors='replace')) if local.is_file() else None
    if node and not Path(node[1]).exists() and node[1] in log:
        return '%s names a Node that is not on this machine, %s. That file is meant for one machine alone: delete it, and the Node on your PATH is taken' % (local, node[1])
    return None
