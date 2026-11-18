"""canon4.26: frostline derive on a runtime image host links the composed runtime's Mach-O files into the layer image; on an
unpacked layer (and with FROSTLINE_DERIVE_LAYER_LINKS=0) its output is the copy tree, unchanged. The linked tree passes the
provider's own tree verifier (arm-inputs/verify_extract.verify_tree) against the manifest derive writes for it.
Run: python3 -m unittest canon/stack/tools/tests/test_derive_layer_links.py"""
import hashlib
import importlib.util
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
REPO = TOOLS.parents[2]
spec = importlib.util.spec_from_file_location('frostline_derive_t', TOOLS / 'frostline_derive.py')
D = importlib.util.module_from_spec(spec)
spec.loader.exec_module(D)
sys.path.insert(0, str(REPO / 'runtime/arm-inputs'))
try:
    import verify_extract as VE   # noqa: E402
except ImportError:   # a lab stack tree without the repo's runtime/arm-inputs
    VE = None

PRE = 'Contents/Resources/RuntimeRoot/'
MT = 1778107543000000000
MACHO = b'\xcf\xfa\xed\xfe' + b'\x0c\x00\x00\x01' + os.urandom(4000)
FILES = {   # layer-relative path -> bytes
    'System/Library/Frameworks/Foo.framework/Foo': MACHO,
    'System/Library/Frameworks/Foo.framework/Info.plist': b'<plist/>',
    'System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore': MACHO[:2000],
    'usr/lib/system/libdyld.dylib': MACHO[:3000],
}


def tree_entries(dirs_mode=0o40755):
    entries, dirs = [], set()
    for rel in FILES:
        parts = (PRE + rel).split('/')
        for i in range(1, len(parts)):
            dirs.add('/'.join(parts[:i]))
    for d in sorted(dirs):
        entries.append({'path': d, 'type': 'dir', 'mode': dirs_mode, 'mtime_ns': MT, 'uid': 0, 'gid': 0})
    for rel, data in sorted(FILES.items()):
        entries.append({'path': PRE + rel, 'type': 'file', 'mode': 0o100644, 'mtime_ns': MT, 'uid': 0, 'gid': 0, 'size': len(data),
                        'sha256': hashlib.sha256(data).hexdigest(), 'src': 'layer:' + rel})
    return sorted(entries, key=lambda e: e['path'])


def snapshot(root):
    out = {}
    for dp, dns, fns in os.walk(root):
        for n in dns + fns:
            p = Path(dp) / n
            st = p.lstat()
            out[str(p.relative_to(root))] = (st.st_mode, st.st_mtime_ns,
                                              os.readlink(p) if p.is_symlink() else p.read_bytes() if p.is_file() else None)
    return out


@unittest.skipIf(VE is None, "runtime/arm-inputs (verify_extract) is not in this tree")
class DeriveLayerLinks(unittest.TestCase):
    def setUp(self):
        # the tree verifier checks folder modes, and the folders made here take the caller's umask (0002 on a plain Ubuntu
        # login made the root 0775 and failed the test for a reason that is not the code's)
        self.addCleanup(os.umask, os.umask(0o022))
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.layer = t / 'cache/runtimes/k/RuntimeRoot'
        for rel, data in FILES.items():
            (self.layer / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.layer / rel).write_bytes(data)
        self.out = t / 'derived/runtime'
        self.out.mkdir(parents=True)
        self.layout = {'entries': tree_entries(), 'trailer': {'counts': {'dir': 0, 'file': len(FILES), 'symlink': 0},
                                                              'excluded_contents': [], 'root': {'mode': 0o40755}, 'trailer': True}}

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, dest, link):
        linked = {}
        D.build_tree('runtime', {'entries': self.layout['entries']}, dest, self.layer, link_layer=link, linked=linked)
        return linked

    def test_unpacked_layer_output_is_unchanged(self):
        """link_layer=False (an ext4 layer, or the kill-switch) builds exactly the copy tree, and the layout is not rewritten"""
        a, b = self.out / 'a', self.out / 'b'
        self.assertEqual(self.build(a, False), {})
        self.build(b, False)
        self.assertEqual(snapshot(a), snapshot(b))
        self.assertTrue(all(stat.S_ISREG(m) or stat.S_ISDIR(m) for m, _, _ in snapshot(a).values()))
        self.assertIs(D.linked_layout(self.layout, {}), self.layout)

    def test_image_layer_links_only_linkable_macho(self):
        dest = self.out / 'simruntime'
        linked = self.build(dest, True)
        self.assertEqual(set(linked), {PRE + 'System/Library/Frameworks/Foo.framework/Foo'})   # keep set, usr/lib, plist copied
        foo = dest / PRE / 'System/Library/Frameworks/Foo.framework/Foo'
        self.assertTrue(foo.is_symlink() and not os.path.isabs(os.readlink(foo)))
        self.assertEqual(foo.read_bytes(), FILES['System/Library/Frameworks/Foo.framework/Foo'])
        self.assertEqual(foo.lstat().st_mtime_ns, MT)
        for rel in ('System/Library/Frameworks/Foo.framework/Info.plist', 'System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore',
                    'usr/lib/system/libdyld.dylib'):
            p = dest / PRE / rel
            self.assertTrue(stat.S_ISREG(p.lstat().st_mode), rel)
        # the provider's tree verifier accepts the linked tree against the manifest derive writes for it
        lay = D.linked_layout(self.layout, linked)
        self.assertEqual(lay['trailer']['counts'], {'dir': 0, 'file': len(FILES) - 1, 'symlink': 1})
        entries = [{k: v for k, v in e.items() if k != 'src'} for e in lay['entries']]
        res = VE.verify_tree(str(dest), entries, lay['trailer'])
        self.assertTrue(res['pass'], res)
        # and refuses a link that points elsewhere
        os.unlink(foo)
        os.symlink('/etc/passwd', foo)
        os.utime(foo, ns=(MT, MT), follow_symlinks=False)
        self.assertFalse(VE.verify_tree(str(dest), entries, lay['trailer'])['pass'])

    def test_size_mismatch_refused(self):
        (self.layer / 'System/Library/Frameworks/Foo.framework/Foo').write_bytes(MACHO + b'x')
        with self.assertRaises(SystemExit):
            self.build(self.out / 'simruntime', True)

    def test_layer_is_image_needs_squashfs_mount(self):
        self.assertFalse(D.layer_is_image(self.layer))
        self.assertFalse(D.layer_is_image(Path('/')))


if __name__ == '__main__':
    unittest.main()
