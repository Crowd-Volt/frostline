#!/usr/bin/env python3
"""One genuine offscreen UIKit attempt using an explicitly authenticated experimental host core."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import queue
import secrets
import signal
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
_workspace_spec = importlib.util.spec_from_file_location('runtime_workspace', HERE.parent / 'arm-cpu-query/workspace.py')
workspace = importlib.util.module_from_spec(_workspace_spec)
_workspace_spec.loader.exec_module(workspace)
LAB = Path('/home/user/work/ios-linux-lab')
FROZEN = LAB / 'arm-hello/tool/015d75f57f53'
FORMAL = LAB / 'arm-hello/exec/20261029T183832Z-07be2e/result.json'
PIN = '015d75f57f53dc386d877b53483ef89b89c21ffc'
RECEIPT = '411636ccb17fe63a95f508d3a6d421c28a5cf1e8c8d924631961b9ee25684912'
MANIFEST = '55185df4497d794b68e9aa4036038a5099d387aaacbc171441f59c30d274a25b'
LIMITS = ['/usr/bin/taskset', '-c', '4,5', '/usr/bin/prlimit', '--as=12884901888', '--', '/usr/bin/nice', '-n', '10']
ARTIFACTS = {
    'src/startup/mldr/mldr': '8a733fb4285ef7a91dd58a139b2a40b3da29613a2a2681b8a031b428fcc7ebe5',
    'src/external/darlingserver/darlingserver': '5df8b0dd68565dd757b28430e41fec3d6696ecac2647b57f2166c9ffba4417b7',
    'src/external/dyld/dyld': '6115d78d6e5dc7bdecaf6f028335ce1e752c7a0d907a7f6c94c973863d708d8f',
    'src/external/xnu/darling/src/libsystem_kernel/libsystem_kernel.dylib': '1a8171d7f7c40e3f55be1962ae83c28c89ae0b73748c18b1bdace4ac544aed5a',
    'src/external/libplatform/libsystem_platform.dylib': '52512e9fd9eda3d3bd72673fd05ef877c33668a184a0b6a48dbe5bfd66f55e72',
    'src/external/libpthread/src/libsystem_pthread.dylib': '390afad2669b14076d17e52f92212a01116042c033cc22b6da922c2444d3c8ff',
}


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def selected_runtime(args, h, run, command):
    runtime = {'receipt_sha256': RECEIPT, 'manifest_sha256': MANIFEST}   # the launch's input is these pins, not a lab run record
    rt = h.LOCK['runtime']
    assert RECEIPT == sha(Path(rt['transfer']) / 'receipt.json')
    receipt = json.loads((Path(rt['transfer']) / 'receipt.json').read_text())
    assert MANIFEST == receipt['manifest']['sha256']
    runtime['manifest'] = h.load_manifest(rt['transfer'], receipt)
    if args.runtime_composition is None:
        return runtime

    directory = args.runtime_composition.resolve(strict=True)
    receipt_path = directory / 'receipt.json'
    assert sha(receipt_path) == args.runtime_receipt, 'new runtime receipt differs from explicit pin'
    combined = json.loads(receipt_path.read_text())
    assert combined['kind'] == 'ui-runtime-diagnostic-input-composition'
    assert combined['base']['receipt_sha256'] == RECEIPT
    assert combined['base']['manifest_sha256'] == MANIFEST
    assert combined['full_receipt_sha256'] == 'a33d16727f7a2c041e16f80b71f6e6cebc4de5ac88ba9b33536d172daa62b231'
    assert combined['full_manifest_sha256'] == '0bd90aa92eb39b568660ac9878b064740f8d26c52a7b67590e4e3a811880bcb9'
    assert combined['shared_base_file_inodes'] == 0
    tree = directory / 'simruntime'
    root = tree / 'Contents/Resources/RuntimeRoot'
    assert combined['tree'] == str(tree) and combined['runtime_root'] == str(root)
    for relative, expected in combined['tool']['files_sha256'].items():
        path = HERE.parent.parent / relative
        assert path.resolve().is_relative_to(HERE.parent.parent.resolve())
        assert sha(path) == expected, 'input verifier source differs from composition receipt'
    command('runtime-before', [sys.executable, '-B', '-I', HERE.parent / 'ui-runtime-inputs/inputs.py',
                              'verify', '--directory', directory, '--receipt', args.runtime_receipt,
                              '--out', run / 'runtime-before.json'])
    verified = json.loads((run / 'runtime-before.json').read_text())
    assert verified['pass'] and verified['receipt_sha256'] == args.runtime_receipt
    manifest = directory / 'manifest.jsonl'
    assert sha(manifest) == combined['manifest_sha256'] == verified['manifest_sha256']
    entries = [json.loads(line) for line in manifest.read_text().splitlines()]
    entries = {entry['path']: entry for entry in entries if 'path' in entry}
    for relative in ('usr/lib/dyld_sim', 'usr/lib/system/libdyld.dylib'):
        key = 'Contents/Resources/RuntimeRoot/' + relative
        assert entries[key]['sha256'] == runtime['manifest'][key]['sha256'] == sha(tree / key)
    for relative in ('System/Library/Frameworks/UIKit.framework/UIKit',
                     'System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore'):
        key = 'Contents/Resources/RuntimeRoot/' + relative
        assert entries[key]['sha256'] == sha(tree / key)
    return {'receipt_sha256': args.runtime_receipt, 'manifest_sha256': combined['manifest_sha256'],
            'tree': str(tree), 'runtime_root': str(root), 'manifest': entries,
            'composition_directory': str(directory), 'base_receipt_sha256': RECEIPT,
            'qualification': combined['qualification'], 'resources': combined['resources'],
            'verify_before': {'path': str(run / 'runtime-before.json'), 'sha256': sha(run / 'runtime-before.json')}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime-composition', type=Path)
    parser.add_argument('--runtime-receipt')
    parser.add_argument('--core-record', type=Path)
    parser.add_argument('--core-sha256')
    parser.add_argument('--runtime-additions', type=Path)
    parser.add_argument('--runtime-additions-receipt')
    parser.add_argument('--font-input', type=Path)
    parser.add_argument('--font-receipt')
    args = parser.parse_args()
    if (args.font_input is None) != (args.font_receipt is None):
        parser.error('font directory and receipt are required together')
    if (args.runtime_additions is None) != (args.runtime_additions_receipt is None):
        parser.error('runtime additions directory and receipt are required together')
    if (args.runtime_composition is None) != (args.runtime_receipt is None):
        parser.error('--runtime-composition and --runtime-receipt are required together')
    if (args.core_record is None) != (args.core_sha256 is None):
        parser.error('--core-record and --core-sha256 are required together')
    assert platform.system() == 'Linux' and platform.machine() == 'aarch64'
    run = workspace.output_root() / 'ui-frame-probe/r' / (time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + secrets.token_hex(2))
    run.mkdir(parents=True, exist_ok=False)
    print(str(run), flush=True)
    result = {'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
              'host': dict(zip(('sysname', 'nodename', 'release', 'version', 'machine'), os.uname())),
              'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=HERE).decode().strip(),
              'sources': {p.name: sha(p) for p in (HERE / 'frame.m', HERE / 'run.py')},
              'formal_h16_result': str(FORMAL), 'formal_h16_sha256': sha(FORMAL),
              'default_identity': '20.6.0 (baseline default; no default-profile replay in this diagnostic)',
              'selected_identity': 'experimental-darwin23: 23.0.0; Linux kernel unchanged',
              'tpidrro_mode': 'experimental-tpidrro-fault-emulation', 'steps': [], 'pixels': False}

    def save():
        (run / 'result.json').write_text(json.dumps(result, indent=2) + '\n')

    def command(name, args):
        argv = LIMITS + list(map(str, args))
        step = {'name': name, 'argv': argv, 'timeout_seconds': 90}
        result['steps'].append(step)
        save()
        with (run / (name + '.stdout')).open('xb') as out, (run / (name + '.stderr')).open('xb') as err:
            p = subprocess.Popen(argv, stdout=out, stderr=err, start_new_session=True)
            try:
                step['exit'] = p.wait(timeout=90)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                step['exit'] = p.wait()
                step['timed_out'] = True
        save()
        if step['exit']:
            raise RuntimeError(name + ' failed; see preserved logs')

    try:
        assert subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=FROZEN).decode().strip() == PIN
        assert not subprocess.check_output(['git', 'status', '--porcelain'], cwd=FROZEN,
                                           env={**os.environ, 'GIT_OPTIONAL_LOCKS': '0'}).strip()
        spec = importlib.util.spec_from_file_location('frozen_hello', FROZEN / 'runtime/arm-hello/hello.py')
        h = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(h)
        h.limits = lambda: LIMITS.copy()
        formal = json.loads(FORMAL.read_text())
        assert formal['tool']['commit'] == PIN and formal['build']['label'] == 'h16'
        result['build'] = build = formal['build']
        for key, expected in ARTIFACTS.items():
            assert build['artifacts'][key]['sha256'] == expected == sha(build['artifacts'][key]['path'])
        if args.core_record is not None:
            assert sha(args.core_record) == args.core_sha256
            candidate = json.loads(args.core_record.read_text())
            assert candidate['kind'] in ('arm-cpu-query-core-build', 'arm-workqueue-core-build') and candidate['passed'] is True
            assert candidate['status'] == 'built_not_executed'
            assert candidate['inputs']['baseline_hello_commit'] == PIN
            assert candidate['inputs']['baseline_hello_lock_sha256'] == sha(FROZEN / 'runtime/arm-hello/hello.lock.json')
            allowed_chains = {'arm-cpu-query-core-build': [['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93']], 'arm-workqueue-core-build': [['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203'], ['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203', '468cdc22e8837462e1ecb0659253d15be3ecd7891744c498fcd2d7df70dbfdc8', '2e9c8090a59c3d85a7ddae48f1f611aa05f6a70600c632c3e9f9010a4ecf46a9', 'd4dde8b584e086f76f50d10448096f4aa972dcb88c12d3966a1aae3d104ff93a', '6249b5a1f603c5f7f59a088f603a1646e2aa3849c9c755ebb4401d7c0000baac', '448c4163b084c8c8976e505e9c9aeb92cee28dc77db889ce15fd3907321cec31'], ['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203', '468cdc22e8837462e1ecb0659253d15be3ecd7891744c498fcd2d7df70dbfdc8', '2e9c8090a59c3d85a7ddae48f1f611aa05f6a70600c632c3e9f9010a4ecf46a9', 'd4dde8b584e086f76f50d10448096f4aa972dcb88c12d3966a1aae3d104ff93a', '6249b5a1f603c5f7f59a088f603a1646e2aa3849c9c755ebb4401d7c0000baac', '448c4163b084c8c8976e505e9c9aeb92cee28dc77db889ce15fd3907321cec31', 'ba36e0fbf7a5a3cf3a3d454e93488b88cbd66dec089b8338d77b727d20b2a2a1'], ['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203', '468cdc22e8837462e1ecb0659253d15be3ecd7891744c498fcd2d7df70dbfdc8', '2e9c8090a59c3d85a7ddae48f1f611aa05f6a70600c632c3e9f9010a4ecf46a9', 'd4dde8b584e086f76f50d10448096f4aa972dcb88c12d3966a1aae3d104ff93a', '6249b5a1f603c5f7f59a088f603a1646e2aa3849c9c755ebb4401d7c0000baac', '448c4163b084c8c8976e505e9c9aeb92cee28dc77db889ce15fd3907321cec31', 'ba36e0fbf7a5a3cf3a3d454e93488b88cbd66dec089b8338d77b727d20b2a2a1', '4bfb575bab3dbca06dcd81c18c8db04326441e23d32c764ffbeb5f80ef13db46', '3e0e63994cb2c218e59d8b0ac46ad341d510afcbc372b9b13b91159c6333ac3b'], ['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203', '468cdc22e8837462e1ecb0659253d15be3ecd7891744c498fcd2d7df70dbfdc8', '2e9c8090a59c3d85a7ddae48f1f611aa05f6a70600c632c3e9f9010a4ecf46a9', 'd4dde8b584e086f76f50d10448096f4aa972dcb88c12d3966a1aae3d104ff93a', '6249b5a1f603c5f7f59a088f603a1646e2aa3849c9c755ebb4401d7c0000baac', '448c4163b084c8c8976e505e9c9aeb92cee28dc77db889ce15fd3907321cec31', 'ba36e0fbf7a5a3cf3a3d454e93488b88cbd66dec089b8338d77b727d20b2a2a1', '4bfb575bab3dbca06dcd81c18c8db04326441e23d32c764ffbeb5f80ef13db46', '3e0e63994cb2c218e59d8b0ac46ad341d510afcbc372b9b13b91159c6333ac3b', '259325705dc9a71a1d8e79cd645c3c97ecaa6274df36ed3f9f79bc77f8d39a37'], ['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203', '468cdc22e8837462e1ecb0659253d15be3ecd7891744c498fcd2d7df70dbfdc8', '2e9c8090a59c3d85a7ddae48f1f611aa05f6a70600c632c3e9f9010a4ecf46a9', 'd4dde8b584e086f76f50d10448096f4aa972dcb88c12d3966a1aae3d104ff93a', '6249b5a1f603c5f7f59a088f603a1646e2aa3849c9c755ebb4401d7c0000baac', '448c4163b084c8c8976e505e9c9aeb92cee28dc77db889ce15fd3907321cec31', 'ba36e0fbf7a5a3cf3a3d454e93488b88cbd66dec089b8338d77b727d20b2a2a1', '4bfb575bab3dbca06dcd81c18c8db04326441e23d32c764ffbeb5f80ef13db46', '3e0e63994cb2c218e59d8b0ac46ad341d510afcbc372b9b13b91159c6333ac3b', '259325705dc9a71a1d8e79cd645c3c97ecaa6274df36ed3f9f79bc77f8d39a37', 'b63ee50cf5bc3f649b90a66116ac5777e43fa1f6e0ee60ce85c35c2616bd433a'], ['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203', '468cdc22e8837462e1ecb0659253d15be3ecd7891744c498fcd2d7df70dbfdc8', '2e9c8090a59c3d85a7ddae48f1f611aa05f6a70600c632c3e9f9010a4ecf46a9', 'd4dde8b584e086f76f50d10448096f4aa972dcb88c12d3966a1aae3d104ff93a', '6249b5a1f603c5f7f59a088f603a1646e2aa3849c9c755ebb4401d7c0000baac', '448c4163b084c8c8976e505e9c9aeb92cee28dc77db889ce15fd3907321cec31', 'ba36e0fbf7a5a3cf3a3d454e93488b88cbd66dec089b8338d77b727d20b2a2a1', '4bfb575bab3dbca06dcd81c18c8db04326441e23d32c764ffbeb5f80ef13db46', '3e0e63994cb2c218e59d8b0ac46ad341d510afcbc372b9b13b91159c6333ac3b', '259325705dc9a71a1d8e79cd645c3c97ecaa6274df36ed3f9f79bc77f8d39a37', 'b63ee50cf5bc3f649b90a66116ac5777e43fa1f6e0ee60ce85c35c2616bd433a', '834fe553e7a43d15f391c4394e70b211b9210c5f6c88912b43e0ef0e0e5bc165'], ['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203', '468cdc22e8837462e1ecb0659253d15be3ecd7891744c498fcd2d7df70dbfdc8', '2e9c8090a59c3d85a7ddae48f1f611aa05f6a70600c632c3e9f9010a4ecf46a9', 'd4dde8b584e086f76f50d10448096f4aa972dcb88c12d3966a1aae3d104ff93a', '6249b5a1f603c5f7f59a088f603a1646e2aa3849c9c755ebb4401d7c0000baac', '448c4163b084c8c8976e505e9c9aeb92cee28dc77db889ce15fd3907321cec31', 'ba36e0fbf7a5a3cf3a3d454e93488b88cbd66dec089b8338d77b727d20b2a2a1', '4bfb575bab3dbca06dcd81c18c8db04326441e23d32c764ffbeb5f80ef13db46', '3e0e63994cb2c218e59d8b0ac46ad341d510afcbc372b9b13b91159c6333ac3b', '259325705dc9a71a1d8e79cd645c3c97ecaa6274df36ed3f9f79bc77f8d39a37', 'b63ee50cf5bc3f649b90a66116ac5777e43fa1f6e0ee60ce85c35c2616bd433a', '834fe553e7a43d15f391c4394e70b211b9210c5f6c88912b43e0ef0e0e5bc165', 'eef391c06482eb9ca93aab38c56ac14cf2852b1a0032565c2235946b852ea78d'], ['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203', '468cdc22e8837462e1ecb0659253d15be3ecd7891744c498fcd2d7df70dbfdc8', '2e9c8090a59c3d85a7ddae48f1f611aa05f6a70600c632c3e9f9010a4ecf46a9', 'd4dde8b584e086f76f50d10448096f4aa972dcb88c12d3966a1aae3d104ff93a', '6249b5a1f603c5f7f59a088f603a1646e2aa3849c9c755ebb4401d7c0000baac', '448c4163b084c8c8976e505e9c9aeb92cee28dc77db889ce15fd3907321cec31', 'ba36e0fbf7a5a3cf3a3d454e93488b88cbd66dec089b8338d77b727d20b2a2a1', '4bfb575bab3dbca06dcd81c18c8db04326441e23d32c764ffbeb5f80ef13db46', '3e0e63994cb2c218e59d8b0ac46ad341d510afcbc372b9b13b91159c6333ac3b', '259325705dc9a71a1d8e79cd645c3c97ecaa6274df36ed3f9f79bc77f8d39a37', 'b63ee50cf5bc3f649b90a66116ac5777e43fa1f6e0ee60ce85c35c2616bd433a', '834fe553e7a43d15f391c4394e70b211b9210c5f6c88912b43e0ef0e0e5bc165', 'eef391c06482eb9ca93aab38c56ac14cf2852b1a0032565c2235946b852ea78d', '830d10c6d97a8bba2b20d09214f00f586b8eb55939f61d4b2f0f97d2998c8a42', 'a58835bbbab93ad2275d5b16bd522fd172ba5a90ba7535edcbf69f9ab2cb804d'], ['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203', '468cdc22e8837462e1ecb0659253d15be3ecd7891744c498fcd2d7df70dbfdc8', '2e9c8090a59c3d85a7ddae48f1f611aa05f6a70600c632c3e9f9010a4ecf46a9', 'd4dde8b584e086f76f50d10448096f4aa972dcb88c12d3966a1aae3d104ff93a', '6249b5a1f603c5f7f59a088f603a1646e2aa3849c9c755ebb4401d7c0000baac', '448c4163b084c8c8976e505e9c9aeb92cee28dc77db889ce15fd3907321cec31', 'ba36e0fbf7a5a3cf3a3d454e93488b88cbd66dec089b8338d77b727d20b2a2a1', '4bfb575bab3dbca06dcd81c18c8db04326441e23d32c764ffbeb5f80ef13db46', '3e0e63994cb2c218e59d8b0ac46ad341d510afcbc372b9b13b91159c6333ac3b', '259325705dc9a71a1d8e79cd645c3c97ecaa6274df36ed3f9f79bc77f8d39a37', 'b63ee50cf5bc3f649b90a66116ac5777e43fa1f6e0ee60ce85c35c2616bd433a', '834fe553e7a43d15f391c4394e70b211b9210c5f6c88912b43e0ef0e0e5bc165', 'eef391c06482eb9ca93aab38c56ac14cf2852b1a0032565c2235946b852ea78d', '830d10c6d97a8bba2b20d09214f00f586b8eb55939f61d4b2f0f97d2998c8a42', 'a58835bbbab93ad2275d5b16bd522fd172ba5a90ba7535edcbf69f9ab2cb804d', '2578f12ca99a8ec051638d5c20c961b22b5511317817a094ff67c03cd6e477b5'], ['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203', '468cdc22e8837462e1ecb0659253d15be3ecd7891744c498fcd2d7df70dbfdc8', '2e9c8090a59c3d85a7ddae48f1f611aa05f6a70600c632c3e9f9010a4ecf46a9', 'd4dde8b584e086f76f50d10448096f4aa972dcb88c12d3966a1aae3d104ff93a', '6249b5a1f603c5f7f59a088f603a1646e2aa3849c9c755ebb4401d7c0000baac', '448c4163b084c8c8976e505e9c9aeb92cee28dc77db889ce15fd3907321cec31', 'ba36e0fbf7a5a3cf3a3d454e93488b88cbd66dec089b8338d77b727d20b2a2a1', '4bfb575bab3dbca06dcd81c18c8db04326441e23d32c764ffbeb5f80ef13db46', '3e0e63994cb2c218e59d8b0ac46ad341d510afcbc372b9b13b91159c6333ac3b', '259325705dc9a71a1d8e79cd645c3c97ecaa6274df36ed3f9f79bc77f8d39a37', 'b63ee50cf5bc3f649b90a66116ac5777e43fa1f6e0ee60ce85c35c2616bd433a', '834fe553e7a43d15f391c4394e70b211b9210c5f6c88912b43e0ef0e0e5bc165', 'eef391c06482eb9ca93aab38c56ac14cf2852b1a0032565c2235946b852ea78d', '830d10c6d97a8bba2b20d09214f00f586b8eb55939f61d4b2f0f97d2998c8a42', 'a58835bbbab93ad2275d5b16bd522fd172ba5a90ba7535edcbf69f9ab2cb804d', '2578f12ca99a8ec051638d5c20c961b22b5511317817a094ff67c03cd6e477b5', '2080799ac208e4e6a1919bc4c335de222595cd1d8bedd4b48b8124de1795300c'], ['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203', '468cdc22e8837462e1ecb0659253d15be3ecd7891744c498fcd2d7df70dbfdc8', '2e9c8090a59c3d85a7ddae48f1f611aa05f6a70600c632c3e9f9010a4ecf46a9', 'd4dde8b584e086f76f50d10448096f4aa972dcb88c12d3966a1aae3d104ff93a', '6249b5a1f603c5f7f59a088f603a1646e2aa3849c9c755ebb4401d7c0000baac', '448c4163b084c8c8976e505e9c9aeb92cee28dc77db889ce15fd3907321cec31', 'ba36e0fbf7a5a3cf3a3d454e93488b88cbd66dec089b8338d77b727d20b2a2a1', '4bfb575bab3dbca06dcd81c18c8db04326441e23d32c764ffbeb5f80ef13db46', '3e0e63994cb2c218e59d8b0ac46ad341d510afcbc372b9b13b91159c6333ac3b', '259325705dc9a71a1d8e79cd645c3c97ecaa6274df36ed3f9f79bc77f8d39a37', 'b63ee50cf5bc3f649b90a66116ac5777e43fa1f6e0ee60ce85c35c2616bd433a', '834fe553e7a43d15f391c4394e70b211b9210c5f6c88912b43e0ef0e0e5bc165', 'eef391c06482eb9ca93aab38c56ac14cf2852b1a0032565c2235946b852ea78d', '830d10c6d97a8bba2b20d09214f00f586b8eb55939f61d4b2f0f97d2998c8a42', 'a58835bbbab93ad2275d5b16bd522fd172ba5a90ba7535edcbf69f9ab2cb804d', '2578f12ca99a8ec051638d5c20c961b22b5511317817a094ff67c03cd6e477b5', '2080799ac208e4e6a1919bc4c335de222595cd1d8bedd4b48b8124de1795300c', '62927ae7ba334d6b870c78ed813c59d938b56c0feddaceb861b794c476dde05b', 'c0b406ab3edf7d29741520d2f7d7101c8bb83d31eb81f27ea3f983c848b643fb'], ['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203', '468cdc22e8837462e1ecb0659253d15be3ecd7891744c498fcd2d7df70dbfdc8', '2e9c8090a59c3d85a7ddae48f1f611aa05f6a70600c632c3e9f9010a4ecf46a9', 'd4dde8b584e086f76f50d10448096f4aa972dcb88c12d3966a1aae3d104ff93a', '6249b5a1f603c5f7f59a088f603a1646e2aa3849c9c755ebb4401d7c0000baac', '448c4163b084c8c8976e505e9c9aeb92cee28dc77db889ce15fd3907321cec31', 'ba36e0fbf7a5a3cf3a3d454e93488b88cbd66dec089b8338d77b727d20b2a2a1', '4bfb575bab3dbca06dcd81c18c8db04326441e23d32c764ffbeb5f80ef13db46', '3e0e63994cb2c218e59d8b0ac46ad341d510afcbc372b9b13b91159c6333ac3b', '259325705dc9a71a1d8e79cd645c3c97ecaa6274df36ed3f9f79bc77f8d39a37', 'b63ee50cf5bc3f649b90a66116ac5777e43fa1f6e0ee60ce85c35c2616bd433a', '834fe553e7a43d15f391c4394e70b211b9210c5f6c88912b43e0ef0e0e5bc165', 'eef391c06482eb9ca93aab38c56ac14cf2852b1a0032565c2235946b852ea78d', '830d10c6d97a8bba2b20d09214f00f586b8eb55939f61d4b2f0f97d2998c8a42', 'a58835bbbab93ad2275d5b16bd522fd172ba5a90ba7535edcbf69f9ab2cb804d', '2578f12ca99a8ec051638d5c20c961b22b5511317817a094ff67c03cd6e477b5', '2080799ac208e4e6a1919bc4c335de222595cd1d8bedd4b48b8124de1795300c', '62927ae7ba334d6b870c78ed813c59d938b56c0feddaceb861b794c476dde05b', 'c0b406ab3edf7d29741520d2f7d7101c8bb83d31eb81f27ea3f983c848b643fb', '28def929247ec4a27f15ec0040249e02b5b49374c242ef5b7623b0987b58786b', '9eda4638409b480126bcd3d058db6a61b3f3efca92654dd77c3e2c027f2da8e2'], ['0af5983801704f966e660aa1c76ccf5ea38330f4aee910e1d6b0becfe2c3ea93', '79fed914e40d024b160edfd3339d3255a56a33676dda5e190e8e0214370df203', '468cdc22e8837462e1ecb0659253d15be3ecd7891744c498fcd2d7df70dbfdc8', '2e9c8090a59c3d85a7ddae48f1f611aa05f6a70600c632c3e9f9010a4ecf46a9', 'd4dde8b584e086f76f50d10448096f4aa972dcb88c12d3966a1aae3d104ff93a', '6249b5a1f603c5f7f59a088f603a1646e2aa3849c9c755ebb4401d7c0000baac', '448c4163b084c8c8976e505e9c9aeb92cee28dc77db889ce15fd3907321cec31', 'ba36e0fbf7a5a3cf3a3d454e93488b88cbd66dec089b8338d77b727d20b2a2a1', '4bfb575bab3dbca06dcd81c18c8db04326441e23d32c764ffbeb5f80ef13db46', '3e0e63994cb2c218e59d8b0ac46ad341d510afcbc372b9b13b91159c6333ac3b', '259325705dc9a71a1d8e79cd645c3c97ecaa6274df36ed3f9f79bc77f8d39a37', 'b63ee50cf5bc3f649b90a66116ac5777e43fa1f6e0ee60ce85c35c2616bd433a', '834fe553e7a43d15f391c4394e70b211b9210c5f6c88912b43e0ef0e0e5bc165', 'eef391c06482eb9ca93aab38c56ac14cf2852b1a0032565c2235946b852ea78d', '830d10c6d97a8bba2b20d09214f00f586b8eb55939f61d4b2f0f97d2998c8a42', 'a58835bbbab93ad2275d5b16bd522fd172ba5a90ba7535edcbf69f9ab2cb804d', '2578f12ca99a8ec051638d5c20c961b22b5511317817a094ff67c03cd6e477b5', '2080799ac208e4e6a1919bc4c335de222595cd1d8bedd4b48b8124de1795300c', '62927ae7ba334d6b870c78ed813c59d938b56c0feddaceb861b794c476dde05b', 'c0b406ab3edf7d29741520d2f7d7101c8bb83d31eb81f27ea3f983c848b643fb', '28def929247ec4a27f15ec0040249e02b5b49374c242ef5b7623b0987b58786b', '9eda4638409b480126bcd3d058db6a61b3f3efca92654dd77c3e2c027f2da8e2', 'a061ce462faf9a605547fe6dbcb4cb6086b80a01615241f7e3f5502a3ec409af', '4cbd4a2600d028d6352bc1b99cfafb86d3997b62334676c665932eeab5da4d4b']]}
            base_count = len(h.LOCK['patches'])
            assert candidate['effective_patches'][:base_count] == h.LOCK['patches']
            actual_chain = [p['sha256'] for p in candidate['effective_patches'][base_count:]]
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['29af6651b29f0f65fd26f191a94d104232eae6ef2b5a8c7e65b5e4ab560c1010'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['8681965cc82e71942f0da378bfbf5ea6de4990b4584f57b5fa29e4deb66a9322'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['c906e927392909f78e4687f8a6e4fd3080fb3c088de9e6e7c49000d2e719d819'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['6bd31beb8f917110c8051f257b05f4b0939107243a8a8fe52012d793f00e45d7'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['b08986b982dcd0e79dabec54f8519c6fab8c241ea8e3b1f71901cd254749d951'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['aa6ff33ecfc005d3eab5e9f99ffdcd9b6e830d33afa55c15888167c3c5648e95'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['3f3141f857cdeec38a9742524b0dc8a20287dc53b8b35a4154a54743c4419109'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['63c12f2934f95d2ab08ddaf818d9c426b8bbfe9423c9456a6eeab40b22f3f850'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['8f3a3338eff9726951e13d11759265bfc3ec8ccfa773e8b38e6230730872cc6b', 'a50cc19fa4940efded26c479ef3668c2935c185df53eb1e60439d3b9d3559e6d'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['07bab1ada2c1e575773c0923beccda26936ba39c63ec953797dc5de556719d8d', '565e728c33ffa33cd82df0ef9c0be72302368e97a3e8764fa7cd37f835338a69'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['23926243c5f5172647d47f7d6fffd179c1d371bfa76e45ed46c74e178bb4545b'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['8e6e3343f0946ea74f1c8255368b45750a044f23988fef408a1388b602021887', '0617f48d1eaeae0971c3d9d076364ec67d9554eeab9c16b5df421cf5dff4b292'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1][:-1]+['0868ecb62ab74bfc5a9dbe003b28803e887ac1e34abc7df523be79e64cb8162b'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['7322d54b681b36c44b2150b1c53b1ef346cd4aafb3598d96c17b04064ad8d539'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['99b85b39f7d68a86e863821866d0931af220955ce2adb0b62c5d48c993ba7668', 'd2d36d887294a7595fc20d3ff534725c6d50d460669a00ed58197d2e6b6ff403', '5823528b5476ed5e1a6db4d72897144058cf7f973be22f2fc6baa02bcbcc2aae'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['73c009a1437a22ce8ae4b3e1c41a27f5efd21de645b546f8a8484f6f22ac06c2', 'ec0625e7786ebb519053d387ac53a95731f4978d19abc3496700b90c33c67ff8'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['57459beaeab2c019c002420023c155460b8d2aaf1d726763d2528e8f1e4caa1a', '422947772763416c13e6af53c43c79bc0343a58ea82936b564e6b819fc365f21'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['9f2145bba2cc7f799def06ecb7af5b77b2a7d898cf455523ec479ea629dd7996', 'f48254ac9f06f8dd0f0722b9df4e38d2dded3c49523467d8939b446f40f22bd8'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['9c1e8e881ff298a622f8e1236b2081b7654054cb449c4de4982ffc130e8101e6'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['b504747cbb9c1e2db05eae523c9ddbc8fb481dbfe2ccedf8f37ba33d3688579c'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['ed271a5ad467c74d8b8cd79d2d06b7f46a34a5bf9833615e0d26cf6ce0d11890'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['3a33072042c852cd1cc1a650261fc034d88eabf6b656cc6167791a0711df70ff'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['a8fa0861683506a35e46ff6abf9ad05c2ecc00a466fd90b3c02f5ae5a8c641a3'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['f575a709d6939f61738c9c1703a305e41cf0d76d077f40e237e351a14bc39e2d'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['fae19e4b17e3c2eb5fd859467841d6b585f2e4cbbbde725b25081b0efb27a569'])
            allowed_chains['arm-workqueue-core-build'].append(allowed_chains['arm-workqueue-core-build'][-1]+['3186d7b1e49ef375f50d76d7128d01a287c0ed9a3775ff96c39d08826dbbcf94'])
            assert actual_chain in allowed_chains[candidate['kind']]
            build = candidate['build']
            component = 'arm-cpu-query' if candidate['kind'] == 'arm-cpu-query-core-build' else 'arm-workqueue'
            allowed_build_roots = {root / component / 'build' for root in workspace.allowed_roots()}
            assert any(Path(build['build_tree']).resolve().is_relative_to(root) for root in allowed_build_roots), 'core build is outside the historical or explicit owned output workspace'
            assert set(build['artifacts']) == set(ARTIFACTS)
            for entry in build['artifacts'].values():
                assert Path(entry['path']).resolve().is_relative_to(Path(build['build_tree']).resolve())
                assert sha(entry['path']) == entry['sha256']
            result['build'] = build
            result['core_record'] = {'path': str(args.core_record), 'sha256': args.core_sha256,
                                     'source_commit': candidate['source_commit'],
                                     'scope': 'New diagnostic host core with CPU-query ABI repair and, when selected, experimental Linux workqueue QoS/event delivery; h16 formal qualification is historical.'}
        runtime = selected_runtime(args, h, run, command)
        result['runtime'] = {k: v for k, v in runtime.items() if k != 'manifest'}
        # Use the already-pinned tree and verify each actual mapped file below, not the hello suite.
        lane = h.LOCK['compiler']
        root = Path(h.native_root(lane['root'], need=True))   # the box's compiler lane (hello's one resolver)
        sdk = root / lane['sdk']
        clang, ld = root / lane['clang'], root / lane['ld']
        result['compiler'] = {'clang': str(clang), 'clang_sha256': sha(clang), 'ld': str(ld), 'ld_sha256': sha(ld),
                              'sdk': str(sdk), 'sdk_settings_sha256': sha(sdk / 'SDKSettings.json'),
                              'formal_tree_pins': formal['compiler_lane']['trees']}
        spec = importlib.util.spec_from_file_location('frostline_runtime_pins_ufp', HERE.parent / 'ui-runtime-inputs/runtime_pins.py')
        pins = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pins)
        link_min, link_sdk = pins.LINK_VERSIONS   # the default runtime's descriptor: RECEIPT and MANIFEST pin its transfer
        command('compile', [clang, '-target', 'arm64-apple-ios%s-simulator' % link_min, '-isysroot', sdk,
                            '-fobjc-arc', '-fblocks', '-fno-modules', '-O0', '-g', '-c', HERE / 'frame.m', '-o', run / 'frame.o'])
        command('link', [ld, '-arch', 'arm64', '-platform_version', 'ios-simulator', link_min, link_sdk, '-syslibroot', sdk,
                         '-undefined', 'error', '-twolevel_namespace', run / 'frame.o', '-o', run / 'frame',
                         '-lSystem', '-lobjc', '-framework', 'Foundation', '-framework', 'UIKit',
                         '-framework', 'QuartzCore', '-framework', 'CoreGraphics'])
        result['native_header'] = h.describe_fixture(str(run / 'frame'))
        assert result['native_header']['cpusubtype'] == 0
        prefix, files = h.make_prefix(str(run), build, str(run / 'frame'))
        if args.runtime_additions is not None:
            spec = importlib.util.spec_from_file_location('runtime_additions', HERE.parent / 'ui-runtime-inputs/additions.py')
            additions = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(additions)
            result['runtime_additions'] = additions.install(args.runtime_additions, args.runtime_additions_receipt, prefix, files)
        (Path(prefix) / 'frames').mkdir()
        (Path(prefix) / 'shared-resources').mkdir(mode=0o700)
        result['prefix'] = prefix
        result['prefix_files'] = files
        if args.font_input is not None:
            resource_spec = importlib.util.spec_from_file_location('resource_view', HERE.parent / 'ui-runtime-inputs/resource_view.py')
            resource_view = importlib.util.module_from_spec(resource_spec)
            resource_spec.loader.exec_module(resource_view)
            result['resource_view'] = resource_view.install(args.font_input, args.font_receipt, prefix, runtime['runtime_root'])
        env = h.base_env(prefix, runtime, {h.PROFILE_VARIABLE: 'experimental-darwin23', h.EMULATION_VARIABLE: h.EMULATION})
        env['SIMULATOR_ROOT'] = env['DYLD_ROOT_PATH']
        env['SIMULATOR_SHARED_RESOURCES_DIRECTORY'] = '/shared-resources'
        result['launch_context'] = 'Experimental offscreen launch: genuine runtime root and private empty writable shared-resources directory; no CoreSimulator service or device identity asserted.'
        if result.get('resource_view'):
            env['SIMULATOR_ROOT'] = env['IPHONE_SIMULATOR_ROOT'] = '/Volumes/SystemRoot' + result['resource_view']['view_root']
        nonce = secrets.token_hex(8)
        argv = LIMITS + [build['artifacts'][h.MLDR]['path'], prefix + '/bin/hello', nonce]
        result['launch'] = {'argv': argv, 'env': env, 'nonce': nonce, 'timeout_seconds': 60}
        save()
        with h.Server(str(run), build, prefix) as server:
            p = subprocess.Popen(argv, cwd=run, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, start_new_session=True)
            result['launch']['pid'] = p.pid
            lines = queue.Queue()
            out = h.Drain(p.stdout, str(run / 'stdout.log'), lines)
            err = h.Drain(p.stderr, str(run / 'stderr.log'))
            out.start(); err.start()
            deadline = time.monotonic() + 60
            image_lines = []
            while time.monotonic() < deadline:
                try:
                    line = lines.get(timeout=0.1)
                except queue.Empty:
                    continue
                if line is None:
                    break
                if line.startswith(b'ui-frame-image '):
                    image_lines.append(line.decode().replace('ui-frame-image ', 'arm-hello-image ', 1))
                if line == b'ui-frame-observe':
                    maps = Path('/proc/%d/maps' % p.pid).read_text()
                    (run / ('maps-%d.txt' % len(result.get('map_snapshots', [])))).write_text(maps)
                    images, _ = h.parse_images(image_lines)
                    result.setdefault('map_snapshots', []).append({'maps': maps, 'images': images})
                    image_lines = []
                    p.stdin.write(b'\n'); p.stdin.flush()
            try:
                result['launch']['exit'] = p.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                result['launch']['exit'] = p.wait()
                result['launch']['timed_out'] = True
            out.join(2); err.join(2)
        result['server'] = server.record
        text = (run / 'stdout.log').read_text(errors='replace')
        for snapshot in result.pop('map_snapshots', []):
            result.setdefault('bindings', []).append(h.bind(snapshot['maps'], snapshot['images'], prefix, runtime, files, {}))
        result['frames'] = {name: {'sha256': sha(path), 'bytes': path.stat().st_size, 'path': str(path)}
                            for name in ('before', 'after') if (path := Path(prefix) / 'frames' / (name + '.rgba')).exists()}
        if result.get('resource_view'):
            result['resource_view'] = resource_view.after(result['resource_view'])
        if result.get('runtime_additions'):
            result['runtime_additions'] = additions.after(result['runtime_additions'])
        if args.runtime_composition is not None:
            command('runtime-after', [sys.executable, '-B', '-I', HERE.parent / 'ui-runtime-inputs/inputs.py',
                                     'verify', '--directory', args.runtime_composition.resolve(),
                                     '--receipt', args.runtime_receipt, '--out', run / 'runtime-after.json'])
            result['runtime']['verify_after'] = {'path': str(run / 'runtime-after.json'),
                                                  'sha256': sha(run / 'runtime-after.json')}
        if args.core_record is not None:
            assert sha(args.core_record) == args.core_sha256
            for entry in build['artifacts'].values():
                assert sha(entry['path']) == entry['sha256']
            result['core_record']['artifacts_unchanged_after'] = True
        complete = ('ui-frame-complete nonce=%s action-count=1 offscreen=1 actual-window=0 actual-input=0' % nonce)
        result['pixels'] = (result['launch']['exit'] == 0 and len(result['frames']) == 2
                            and all(f['bytes'] == 819200 for f in result['frames'].values())
                            and len({f['sha256'] for f in result['frames'].values()}) == 2
                            and complete in text.splitlines() and bool(result.get('bindings'))
                            and not any(binding['problems'] for binding in result['bindings']))
        result['status'] = 'pixels' if result['pixels'] else 'blocked'
        result['stderr_tail'] = (run / 'stderr.log').read_text(errors='replace')[-16000:]
        result['stdout_tail'] = text[-16000:]
    except Exception as e:
        result['status'] = 'blocked'
        result['error'] = repr(e)
        import traceback
        result['traceback'] = traceback.format_exc()
    finally:
        result['finished_utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        save()
        print(json.dumps({k: result[k] for k in ('status', 'pixels', 'finished_utc')}), flush=True)
    return 0 if result['pixels'] else 1


if __name__ == '__main__':
    sys.exit(main())
