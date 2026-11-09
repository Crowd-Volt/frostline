#!/usr/bin/env python3
"""canon4.9 H11: stack/additions-xct = canon additions-glass (796 rows, receipt b235d601, origins unchanged) + the genuine Xcode
26.6 (17F113) iPhoneSimulator platform XCTest files under Developer/ (platform-relative), from the mirror's pinned archives:
  a private note         (144 files, each = its MANIFEST.md size and sha256)
  a private note (lib_TestingInterop.dylib, _Testing_Foundation(.framework/Info.plist): the genuine
                                             arm64 slices, each = its MANIFEST.md sha256; lab 3 verdict23 used stand-ins)
Same composition as lab 3 additions-glass-xct4 (943 rows). Used only by `frostline test` (never by up/flows).
  make_additions_xct49.py OUT"""
import hashlib, importlib.util, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path
C = Path('/run/ios-linux-lab-1000/frostline-canon3')
M = Path('/a private note')
spec = importlib.util.spec_from_file_location('additions', C / 'frostline/runtime/ui-runtime-inputs/additions.py')
add = importlib.util.module_from_spec(spec); spec.loader.exec_module(add)
out = Path(sys.argv[1])
base = C / 'stack/additions-glass'; BASE_RECEIPT = 'b235d6011d1c9ca879f7267e831ec35a3ccc082b788acc78218effb9b5bf639e'
PINS = {'xctest': '4af3cc8d919494c9', 'testing': 'a2ee1274e75d9a5c'}   # archive sha256 prefixes (mirror)
rec = add.verify(base, BASE_RECEIPT)
sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
work = Path(tempfile.mkdtemp(prefix='addxct-', dir='/run/ios-linux-lab-1000/tmp'))
xa, ta = M / 'xctest/xctest-runtime-additions.tar.gz', M / 'xctest-testing/xctest-testing.tar.gz'
assert sha(xa).startswith(PINS['xctest']) and sha(ta).startswith(PINS['testing']), 'archive pins'
(work / 'x').mkdir(); (work / 't').mkdir()
subprocess.run(['tar', 'xzf', str(xa), '-C', str(work / 'x')], check=True, stderr=subprocess.DEVNULL)
subprocess.run(['tar', 'xzf', str(ta), '-C', str(work / 't')], check=True, stderr=subprocess.DEVNULL)
rows = {}
for line in (M / 'xctest/MANIFEST.md').read_text().splitlines():
    m = re.match(r'^\| (\S.*?) \| (\d+) \| ([0-9a-f]{64}) \|$', line)
    if m: rows[m.group(1)] = (int(m.group(2)), m.group(3))
src = work / 'x'
files = sorted(str(p.relative_to(src)) for p in src.rglob('*') if p.is_file() and not p.name.startswith('._') and p.name != 'MANIFEST.md')
assert set(files) == set(rows), (set(files) ^ set(rows))
TP = 'Contents/Developer/Platforms/iPhoneSimulator.platform/Developer/'
tmani = {l.split('  ', 1)[1]: l.split('  ', 1)[0] for l in (M / 'xctest-testing/MANIFEST.md').read_text().splitlines()
         if re.match(r'^[0-9a-f]{64}  Contents/', l)}
TESTING = ['usr/lib/lib_TestingInterop.dylib', 'Library/Frameworks/_Testing_Foundation.framework/_Testing_Foundation',
           'Library/Frameworks/_Testing_Foundation.framework/Info.plist']
tpl = out.parent / (out.name + '-template'); shutil.rmtree(tpl, ignore_errors=True); tpl.mkdir()
origin_map = []
for r in rec['resources']:
    d = tpl / r['relative']; d.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(r['source'], d); os.chmod(d, 0o755 if r['mode'] == 0o555 else 0o644)
    origin_map.append((r['relative'], r['origin']))
XC = '/Applications/Xcode.app/Contents/Developer/Platforms/iPhoneSimulator.platform/Developer/'
for f in files:
    size, digest = rows[f]
    assert (src / f).stat().st_size == size and sha(src / f) == digest, f
    d = tpl / 'Developer' / f; d.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src / f, d); os.chmod(d, 0o755 if (src / f).stat().st_mode & 0o111 else 0o644)
    origin_map.append(('Developer/' + f, 'Xcode 26.6 (17F113) ' + XC + f + ' (mirror a private note MANIFEST.md sha256 ' + digest + ')'))
for f in TESTING:
    p = work / 't' / TP / f; digest = tmani[TP + f]
    assert sha(p) == digest, f
    d = tpl / 'Developer' / f; assert not d.exists(), f; d.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(p, d); os.chmod(d, 0o755 if f.endswith(('.dylib', '_Testing_Foundation')) else 0o644)
    origin_map.append(('Developer/' + f, 'Xcode 26.6 (17F113) ' + XC + f + ' genuine arm64 slice (mirror a private note MANIFEST.md sha256 ' + digest + ')'))
reason = (json.loads((base / 'receipt.json').read_text())['resources_reason'] +
          ' canon4.9 frostline test: plus the genuine Xcode 26.6 (17F113) iPhoneSimulator platform XCTest and Swift Testing files '
          '(XCTest/XCTestCore/XCUIAutomation/XCTAutomationSupport/XCTestSupport/XCUnit/Testing frameworks, libXCTestBundleInject, '
          'libXCTestSwiftSupport, lib_TestingInterop, _Testing_Foundation, the xctest agent) at their platform-relative paths under '
          'Developer/ (DYLD_FRAMEWORK_PATH/DYLD_LIBRARY_PATH of the test process, as xcodebuild test-without-building).')
digest, count = add.make('/home/user/work/ios-linux-lab/runtime-memory-20261031T033747Z-cda818/input/addons/trampolines',
                         tpl, out, '(unused)', origin_map, reason)
shutil.rmtree(tpl); shutil.rmtree(work)
new = {r['relative']: r for r in add.verify(out, digest)['resources']}
same = sum(1 for r in rec['resources'] if {k: new[r['relative']].get(k) for k in ('size', 'sha256', 'origin', 'mode')} ==
           {k: r.get(k) for k in ('size', 'sha256', 'origin', 'mode')})
print(json.dumps({'out': str(out), 'receipt_sha256': digest, 'resources': count, 'canon_rows_unchanged': same,
                  'canon_rows': len(rec['resources']), 'xctest_rows': len(files), 'testing_rows': len(TESTING)}))
