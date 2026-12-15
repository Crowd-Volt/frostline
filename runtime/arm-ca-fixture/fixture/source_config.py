"""Static, source-only build-plan emitter. Does NOT build, link, launch or SSH.
The native owner supplies existing core/gate/toolchain pins; no defaults for them.
All output stays in a new child of this owned directory. No deletions/overwrites.

owner.json schema: {"pins": {name: {"path": absolute_path, "sha256": hex}},
"sdk_root": absolute_path, "sdk_version": "26.5.0", "sdk_build": "23F81a"}.
Required pin names: core, gates, native_lock, clang, ld, sdk_settings, quartzcore.
The existing native qualification owner must validate complete SDK/Swift/cctools
trees against native_lock; a single SDKSettings hash is not a tree qualification.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
EVIDENCE = HERE.parents[2] / 'canon/infra/evidence/arm-ca-fixture/api-evidence.json'   # lab evidence, a checkout file: never in a kit
QC = '674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51'
TARGET = 'arm64-apple-ios15.1-simulator'

def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1024*1024), b''):
            h.update(block)
    return h.hexdigest()

def configure(owner, output):
    d = json.loads(owner.read_text())
    if (d['sdk_version'],d['sdk_build']) != ('26.5.0','23F81a'):
        raise ValueError('wrong SDK; runtime build 23F77 is not SDK build 23F81a')
    names = {'core','gates','native_lock','clang','ld','sdk_settings','quartzcore'}
    pins = d['pins']
    if set(pins) != names:
        raise ValueError('all exact core/gate/toolchain/SDK/QuartzCore pins are mandatory')
    for name, pin in pins.items():
        p = Path(pin['path'])
        if not p.is_absolute() or not p.is_file() or not re.fullmatch('[0-9a-f]{64}',pin['sha256']):
            raise ValueError('unbound absolute pin: '+name)
        if sha(p) != pin['sha256']:
            raise ValueError('pin mismatch: '+name)
    if pins['quartzcore']['sha256'] != QC:
        raise ValueError('wrong QuartzCore')
    sdk = Path(d['sdk_root']).resolve(strict=True)
    if not sdk.is_absolute() or not Path(pins['sdk_settings']['path']).resolve().is_relative_to(sdk):
        raise ValueError('SDK settings do not belong to selected SDK')
    # Refuse placeholders and non-normal toolchain metadata before making output.
    native = json.loads(Path(pins['native_lock']['path']).read_text())
    if (pins['native_lock']['sha256'] != '0451e49c1e4a7a2280030c8e14f826d7931f1a45eb7ea15de50dee1bdf9a3d2a' or
        native.get('host') != 'aarch64-unknown-linux-gnu' or
        native.get('llvm_revision') != '82cdc19fa54d566969527b56f587ea8ea30bef51' or
        native.get('sdk_version') != '26.5.0' or native.get('sdk_build') != '23F81a'):
        raise ValueError('not the pinned Linux Clang/cctools/SDK acquisition lock')
    if pins['sdk_settings']['sha256'] != '038a8a5fb9ac4ba60db102748ed117bf674cf64545cce8092eec0c6c44048adc':
        raise ValueError('not the qualified SDKSettings file')
    evidence = json.loads((EVIDENCE).read_text())
    if evidence['image_sha256'] != QC:
        raise ValueError('missing static ABI evidence')
    output = output.absolute()
    if output.exists() or not output.parent.resolve().is_relative_to(HERE):
        raise ValueError('output must be fresh and confined to the owned directory')
    fixture_sha = sha(HERE/'ca_fixture.m')
    binding = {'schema':1,'scope':'fixture_only','target':TARGET,'sdk_version':'26.5.0',
        'sdk_build':'23F81a','quartzcore_sha256':QC,'fixture_sha256':fixture_sha,
        'header_sha256':sha(HERE/'ca_fixture_api.h'),'pins':pins,
        'required_owner_preflight':'existing Linux normal-lane tree/core/gate qualification; no Mac execution',
        'static_evidence_sha256':sha(EVIDENCE)}
    binding_bytes = (json.dumps(binding,sort_keys=True,indent=2)+'\n').encode()
    binding_sha = hashlib.sha256(binding_bytes).hexdigest()
    obj, binary = output/'ca_fixture.o', output/'ca_fixture'
    cc = [pins['clang']['path'],'-target',TARGET,'-isysroot',str(sdk),
        '-fobjc-arc','-fblocks','-O0','-g','-Wall','-Wextra',
        '-DCV_SOURCE_SHA256="'+fixture_sha+'"','-DCV_BINDING_SHA256="'+binding_sha+'"',
        '-c',str(HERE/'ca_fixture.m'),'-o',str(obj)]
    ld = [pins['ld']['path'],'-arch','arm64','-platform_version','ios-simulator','15.1','26.5',
        '-syslibroot',str(sdk),'-undefined','error','-twolevel_namespace',
        '-no_adhoc_codesign','-pie','-o',str(binary),str(obj),'-lSystem','-lobjc',
        '-framework','Foundation','-framework','CoreFoundation','-framework','QuartzCore','-framework','CoreGraphics']
    plan = {'scope':'source_only_unexecuted_commands','compile_argv':cc,'link_argv':ld,
        'syntax_only_argv':[x for x in cc[:cc.index('-c')]]+['-fsyntax-only',str(HERE/'ca_fixture.m')],
        'fixture_argv':[str(binary),'--fixture-only',str(output/'binding.json'),
            '/NATIVE_OWNER_FRESH_PREFIX/ca-fixture','FRESH_32_LOWERCASE_HEX_NONCE'],
        'fixture_environment':{'CA_FORCE_LOCAL_SERVER':'1'},
        'native_owner_constraints':['Linux arm64 pinned normal lane only; never launch on Mac',
            'existing core and gates remain native-owner responsibilities',
            'fresh prefix, bounded external 30s deadline, preserve stdout/stderr/raw exit or signal',
            'reject loader failure, timeout, missing ordered events or any refused event',
            'independently hash both 4096-byte BGRA files, check opaque red/green -> blue/green and unequal bytes',
            'static software route must be confirmed by native-owner read-only trace before claiming backend pass',
            'fixture never counts as Demoapp/UI/display/input acceptance']}
    output.mkdir(mode=0o700)
    (output/'binding.json').write_bytes(binding_bytes)
    (output/'build-plan.json').write_text(json.dumps(plan,indent=2)+'\n')
    return {'status':'source_plan_only','binding_sha256':binding_sha,'path':str(output)}

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--owner-pins',type=Path,required=True)
    ap.add_argument('--output',type=Path,required=True)
    a=ap.parse_args()
    try:
        print(json.dumps(configure(a.owner_pins,a.output)))
    except (ValueError,KeyError,OSError,TypeError) as e:
        print(json.dumps({'status':'refused','stage':'source_configuration','reason':str(e)}),file=sys.stderr)
        return 65
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
