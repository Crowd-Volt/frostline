#!/usr/bin/env python3
"""Compile the Swift modules of the SDK once, so that no build has to do it.

An SDK has its Swift modules as text (.swiftinterface). A compiler that meets one compiles it first, which costs the first build minutes. Xcode comes with
all of them compiled; here setup.sh does it with the user's SDK. They go to the place in the kit's resource folder where the compiler looks by itself:
    KIT/darwin-resource/iphonesimulator/prebuilt-modules/VERSION/NAME.swiftmodule/arm64-apple-ios-simulator.swiftmodule
or, for the SDK of an iPhone, iphoneos and arm64e-apple-ios.swiftmodule: that SDK describes its modules for arm64e alone, and the compiler takes those for arm64 too.
Each module records its inputs by content and not by time, so it stays good when the SDK is copied. Swift has a tool for this (swift-build-sdk-interfaces),
which starts 128 compilers at once and takes no resource folder.

usage: prebuild-modules.py KIT SDK [--jobs N]"""
import argparse
import concurrent.futures as cf
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path[:0] = [str(one / 'swb') for one in Path(__file__).resolve().parents[1:3]]       # in the kit, or in the source
import platforms  # noqa: E402

INTERFACES = {'iphonesimulator': ('arm64-apple-ios-simulator.swiftinterface',), 'iphoneos': ('arm64-apple-ios.swiftinterface', 'arm64e-apple-ios.swiftinterface')}


def names(sdk, interfaces):
    return sorted({Path(folder).name.removesuffix('.swiftmodule') for folder, _, files in os.walk(sdk) if set(interfaces) & set(files)})


def scan(frontend, common, target, work, modules):
    """{module: (its interface, the Swift modules it needs)}, as the compiler sees them"""
    source, answer = work / 'imports.swift', work / 'deps.json'
    source.write_text(''.join(f'import {name}\n' for name in modules))
    subprocess.run([frontend, '-scan-dependencies', source, '-o', answer, '-target', target, *common, '-enable-cross-import-overlays',
                    '-prebuilt-module-cache-path', work / 'none', '-module-load-mode', 'only-interface'], check=True)
    graph = json.loads(answer.read_text())
    found = {}
    for key, module in zip(graph['modules'][::2], graph['modules'][1::2]):
        interface = module.get('details', {}).get('swift', {}).get('moduleInterfacePath')
        if 'swift' in key and interface and key['swift'] != graph.get('mainModuleName'):
            found[key['swift']] = interface, [one['swift'] for one in module.get('directDependencies', []) if 'swift' in one]
    return {name: (interface, [one for one in dict.fromkeys(needs) if one in found]) for name, (interface, needs) in found.items()}     # it may name one twice


def compile_one(frontend, common, out, name, interface):
    """None, or what the compiler said"""
    module = out / f'{name}.swiftmodule' / Path(interface).with_suffix('.swiftmodule').name
    module.parent.mkdir(parents=True, exist_ok=True)
    pending = module.with_suffix(f'.{os.getpid()}')
    ran = subprocess.run([frontend, '-compile-module-from-interface', interface, '-module-name', name, '-o', pending, *common,
                          '-prebuilt-module-cache-path', out, '-serialize-parseable-module-interface-dependency-hashes', '-bad-file-descriptor-retry-count', '30',
                          *(['-parse-stdlib'] if name == 'Swift' else [])], capture_output=True, text=True)
    if ran.returncode:
        pending.unlink(missing_ok=True)
        return ran.stderr or f'exit {ran.returncode}'
    pending.replace(module)
    return None


def build(graph, jobs, one):
    """Run ONE(name) for every module of GRAPH, each as soon as the modules it needs are done. {name: what went wrong}"""
    waiting = {name: len(needs) for name, (_, needs) in graph.items()}
    users = {name: [user for user, (_, needs) in graph.items() if name in needs] for name in graph}
    wrong, done = {}, set()
    with cf.ThreadPoolExecutor(jobs) as pool:
        running = {pool.submit(one, name): name for name, left in waiting.items() if not left}
        while running:
            finished, _ = cf.wait(running, return_when=cf.FIRST_COMPLETED)
            for future in finished:
                name = running.pop(future)
                done.add(name)
                if future.result():
                    wrong[name] = future.result()
                for user in users[name]:
                    waiting[user] -= 1
                    if not waiting[user]:
                        running[pool.submit(one, user)] = user
    if len(done) != len(graph):
        raise SystemExit(f'prebuild-modules: these modules need each other: {sorted(set(graph) - done)}')
    return wrong


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('kit', type=Path)
    parser.add_argument('sdk', type=lambda path: Path(path).resolve())
    parser.add_argument('--jobs', type=int, default=4)
    args = parser.parse_args()
    version = json.loads((args.sdk / 'SDKSettings.json').read_text())['Version']
    platform, resources = platforms.of(args.sdk), args.kit / 'darwin-resource'
    out = resources / platform.name / 'prebuilt-modules' / version
    frontend = args.kit / 'swift/usr/bin/swift-frontend'
    begun = time.time()
    with tempfile.TemporaryDirectory(prefix='buildkit-modules-') as folder:
        work = Path(folder)
        common = ['-sdk', args.sdk, '-resource-dir', resources, '-I', resources / 'shims', '-module-cache-path', work / 'cache']
        graph = scan(frontend, common, f'arm64-apple-ios{version}{platform.end}', work, names(args.sdk, INTERFACES[platform.name]))
        out.mkdir(parents=True, exist_ok=True)
        wrong = build(graph, args.jobs, lambda name: compile_one(frontend, common, out, name, graph[name][0]))
    shutil.copy(args.sdk / 'System/Library/CoreServices/SystemVersion.plist', out)
    # Not fatal: the compiler makes such a module by itself when an app imports it, and says then what is wrong with it.
    for name, said in sorted(wrong.items()):
        print(f'not compiled: {name}: ' + ' | '.join(line for line in said.splitlines() if 'error:' in line)[:600])
    print(f'{len(graph) - len(wrong)} of {len(graph)} modules in {time.time() - begun:.0f} s')
    if len(wrong) == len(graph):
        raise SystemExit('prebuild-modules: not one module could be compiled')


if __name__ == '__main__':
    main()
