# Cache trie metadata fixtures

`lab4.json` contains path/index and alias metadata plus measured numeric layout
from mirror `inbox/lab3/lab4-t87-cachegen-fail/c4353/` (2026-11-14, sealed 4.35.3).
It contains no cache, Mach-O, receipt manifest, or signature bytes. Its original
entries are the captured final trie restricted to the captured image names.
The synthetic sparse files reproduce mapping addresses, lengths, offsets and
main-tail capacities. The unsigned subcache ends at its last mapped byte;
synthetic signature coverage is tested separately with Python-created blobs.

Measured original trie: 130120 bytes. Re-encoding the captured entries produces
130339 bytes due to packing differences. Both have 2887 image entries. Adding
90 of 93 requested aliases produces exactly 132799 bytes and 2977 entries.
The largest eligible main tail is 114688 bytes, a shortfall of 18111 bytes.

`main-layout.json` is the main lab's captured successful final-source numeric
layout from `inbox/lab3/canon436-cache-evidence/cache-layout-final-source.json`.
It records 74689 final bytes and 118784 eligible bytes. The compatibility test
uses generated paths of that final encoded size and compares every output byte
with the previous placement algorithm, including signed-page hashes. This is
not a replay of the main lab's original binary or complete path inventory.

Run from the repository root:

```
python3 -m unittest discover -s runtime/ui-runtime-inputs -p 'test_dyld_cache*.py' -v
```

To demonstrate the old failure, load the base revision's `dyld_cache.py` as
`sys.modules['dyld_cache']` before running
`TrieAllocation.test_lab4_captured_geometry`. It raises the original
`no read-only padding large enough for the path trie with aliases` error.

Format reference: Apple's [cache header and mapping definitions](https://github.com/apple-oss-distributions/dyld/blob/main/include/mach-o/dyld_cache_format.h).
All binary test data is synthesized in Python. Real generation/admission and
independent review remain required before seal or hotfix approval.
