"""What an Expo project's npm packages bring for a Mac, and have for Linux too."""
import json
import re
from pathlib import Path

PLUGIN = re.compile(r'(-load-plugin-executable(?: -Xfrontend)? )"([^"#]+)#(\w+)"')
SCAN = Path(__file__).with_name('expo-scan.js')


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


def node_options(given):
    """NODE_OPTIONS for the scripts of a build, as a line of an .xcconfig, where // would begin a comment: Expo's search for the modules in a project's Swift
    files runs on Linux too (expo-scan.js). GIVEN is what the user has in that variable."""
    value = ' '.join(filter(None, ['--require "%s"' % SCAN, given]))
    while '//' in value:
        value = value.replace('//', '/$()/')
    return value
