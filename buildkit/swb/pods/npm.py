"""What the npm packages of a React Native or Expo project bring for a Mac, and have for Linux too, and what they write anew in every install."""
import contextlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

PLUGIN = re.compile(r'(-load-plugin-executable(?: -Xfrontend)? )"([^"#]+)#(\w+)"')
SCAN = Path(__file__).with_name('expo-scan.js')


@contextlib.contextmanager
def same_times(folder):
    """Around `pod install`: React Native writes hundreds of source files into FOLDER in every one. Those with the content that they had keep their times, or the next build would
    compile them, and all that includes their headers, for nothing."""
    keep = Path(__file__).resolve().parents[1] / 'bin/keep-times'
    with tempfile.NamedTemporaryFile() as record:
        subprocess.run([keep, 'save', record.name, folder], check=True)
        try:
            yield
        finally:
            subprocess.run([keep, 'restore', record.name], check=True)


def runs_here(path):
    """whether PATH is a program for arm64 Linux"""
    try:
        with open(path, 'rb') as file:
            head = file.read(20)
    except OSError:
        return False
    return head[:4] == b'\x7fELF' and head[18:] == b'\xb7\x00'


def npm_package(file):
    return next((one for one in file.parents if (one / 'package.json').is_file()), None)


def for_linux(plugin):
    """The program for Linux of the Mac's PLUGIN, a file in an npm package, or None. The package names another one for each system among its
    optionalDependencies (@expo/modules-macros-linux-arm64); it has to be of the same version, and its program has the same name."""
    package = npm_package(plugin)
    if not package:
        return None
    says = json.loads((package / 'package.json').read_text())
    for name, version in says.get('optionalDependencies', {}).items():
        for folder in package.resolve().parents:
            other = folder / 'node_modules' / name
            if name.endswith('-linux-arm64') and runs_here(other / plugin.name) and json.loads((other / 'package.json').read_text())['version'] == version:
                return other / plugin.name
    return None


def source_of(plugin, module):
    """The Swift package that PLUGIN with the macros MODULE was made from, when the npm package has it too, with the versions of what it needs (Expo SDK 57), or None"""
    package = npm_package(plugin)
    for manifest in [plugin.with_name('Package.swift'), *(sorted(package.rglob('Package.swift')) if package else [])]:
        if manifest.is_file() and manifest.with_name('Package.resolved').is_file() and re.search(r'\.macro\s*\(\s*name\s*:\s*"%s"' % module, manifest.read_text()):
            return manifest.parent
    return None


def macro_plugins(pods, build):
    """Expo's podspecs write the Mac's program for its macros (@ExpoModule) into the settings of each pod that uses them. Put the one for Linux there, or what
    BUILD(folder of the Swift package, name of the macros) makes. Returns the programs that have neither."""
    missing = set()

    def replace(match):
        plugin = Path(match[2].replace('${PODS_ROOT}', str(pods)).replace('$(PODS_ROOT)', str(pods)))
        found = plugin if runs_here(plugin) else for_linux(plugin)
        if not found and (source := source_of(plugin, match[3])):
            found = build(source, match[3])
        if not found:
            missing.add(str(plugin))
        return '%s"%s#%s"' % (match[1], found, match[3]) if found else match[0]
    for file in sorted(pods.glob('Target Support Files/*/*.xcconfig')):
        text = file.read_text()
        new = PLUGIN.sub(replace, text)
        if new != text:
            file.write_text(new)
    return sorted(missing)


def inside(config):
    """Whether an app of the configuration CONFIG has its JavaScript inside: React Native's own rule (scripts/react-native-xcode.sh)"""
    return 'Debug' not in config or bool(os.environ.get('FORCE_BUNDLING'))


def ready(config):
    """What is missing for an app with its JavaScript inside, or None. It would fail at the end of a long build."""
    if inside(config) and platform.machine() != 'x86_64' and not os.environ.get('HERMES_CLI_PATH') and os.environ.get('USE_HERMES') not in ('0', 'false') \
            and not any(map(shutil.which, ('qemu-x86_64-static', 'qemu-x86_64'))):
        return 'a %s app has its JavaScript inside, compiled by a program that React Native has only for x86-64. qemu runs it here: sudo apt install qemu-user-static' % config
    return None


def no_ios(log):
    """What to say when `npx expo prebuild`, whose words lie in LOG, ended well and made no folder ios"""
    text = 'npx expo prebuild made no folder ios. All it said: %s' % log
    return text if 'This command requires Expo CLI' not in log.read_text(errors='replace') else text + (
        '\nThe Expo of this project is older than SDK 46 and has no such command of its own: the program expo-cli did that, which is not a part of the project. Make the folder ios with it first, then '
        'build again')


def settings():
    """The build settings for the scripts of these projects"""
    return ['NODE_OPTIONS=' + node_options(os.environ.get('NODE_OPTIONS')), 'HERMES_CLI_PATH=' + (os.environ.get('HERMES_CLI_PATH') or str(Path(__file__).with_name('hermesc')))]


def node_options(given):
    """NODE_OPTIONS for the scripts of a build, as a line of an .xcconfig, where // would begin a comment: Expo's search for the modules in a project's Swift
    files runs on Linux too (expo-scan.js). GIVEN is what the user has in that variable."""
    value = ' '.join(filter(None, ['--require "%s"' % SCAN, given]))
    while '//' in value:
        value = value.replace('//', '/$()/')
    return value
