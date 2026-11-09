#!/usr/bin/env python3
"""lab 2 wave 1: build stack/additions-car = stack/additions-glass + the 25 genuine 23F77 CoreUI files (tar from the Mac job,
paths relative to RuntimeRoot, hashes checked against MANIFEST.md). Prints the new receipt sha256."""
import hashlib, json, os, re, shutil, sys, tarfile
from pathlib import Path
src_tar, manifest, base, out = map(Path, sys.argv[1:5])
def sha(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()
want = {m.group(1): (int(m.group(2)), m.group(3)) for m in re.finditer(r'\| `([^`]+)` \| (\d+) \| `([0-9a-f]{64})` \|', manifest.read_text())}
assert len(want) == 25, len(want)
assert not out.exists()
shutil.copytree(base, out, symlinks=False)
for d, _, _ in os.walk(out):
    os.chmod(d, 0o755)
os.chmod(out / 'receipt.json', 0o644)
rec = json.loads((out / 'receipt.json').read_text())
have = {r['relative'] for r in rec['resources']}
ORIGIN = ('/Library/Developer/CoreSimulator/Volumes/iOS_23F77/Library/Developer/CoreSimulator/Profiles/Runtimes/'
          'iOS 26.5.simruntime/Contents/Resources/RuntimeRoot/')
added = 0
with tarfile.open(src_tar) as tf:
    for m in tf.getmembers():
        if not m.isfile():
            continue
        rel = m.name.lstrip('./')
        rel = rel[rel.index('System/'):] if 'System/' in rel else rel
        assert rel in want and rel not in have, rel
        data = tf.extractfile(m).read()
        assert len(data) == want[rel][0] and hashlib.sha256(data).hexdigest() == want[rel][1], rel
        dst = out / 'resources' / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        exe = bool(m.mode & 0o111)
        os.chmod(dst, 0o555 if exe else 0o444)
        row = {'relative': rel, 'size': len(data), 'sha256': want[rel][1],
               'origin': ORIGIN + rel + ' (Mac job coreui-car, archive fa3962b9, 2026-11-05)'}
        if exe:
            row['mode'] = 0o555
        rec['resources'].append(row); added += 1
assert added == 25, added
for d, _, _ in os.walk(out):
    os.chmod(d, 0o755)
rec['resources_reason'] += (' lab 2 wave 1 (additions-car): + the genuine 23F77 CoreUI DesignLibrary-iOS.bundle (Info.plist, binary, '
                            'iOS/CarPlay/tvOS/watchOS Repositories/*.car) and DesignLibrary.framework/Assets.car: the named system colour '
                            'repositories UIDynamicCatalogSystemColor resolves through (without them labelColor, systemBlue, tintColor are clear).')
(out / 'receipt.json').write_text(json.dumps(rec, indent=2, sort_keys=True) + '\n')
print(sha(out / 'receipt.json'), added)
