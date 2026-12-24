"""frostline derive makes the composed runtime's Mach-O files relative links into the runtime layer (an image or an unpacked
folder alike), so an image's real path is the layer's complete bundle. The linked tree passes the provider's own tree
verifier (arm-inputs/verify_extract.verify_tree) against the manifest derive writes for it.
Run: python3 -m unittest canon/stack/tools/tests/test_derive_layer_links.py"""
import hashlib
import importlib.util
import json
import os
import shutil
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


class RowsStayInTheTree(unittest.TestCase):
    """build_tree writes each row at the path it names, as the person who runs `frostline setup`"""

    def build(self, *rows: dict, link_layer: bool = False) -> list[str]:
        with tempfile.TemporaryDirectory() as d:
            top = Path(d)
            (top / 'layer/usr').mkdir(parents=True)
            (top / 'home').mkdir()
            (top / 'layer/usr/lib').write_bytes(MACHO)
            entries = [dict({'m': 0o755, 't_ns': MT}, **{k: str(top / 'home') if v == 'HOME' else v for k, v in r.items()}) for r in rows]
            try:
                D.build_tree('t', {'entries': entries}, top / 'state/t', top / 'layer', link_layer=link_layer)
            finally:
                self.assertEqual([p.name for p in top.iterdir() if p.name not in ('layer', 'home', 'state')], [])
                self.assertEqual(list((top / 'home').iterdir()), [])
                self.assertEqual((top / 'layer/usr/lib').read_bytes(), MACHO)
            return sorted(p.relative_to(top / 'state/t').as_posix() for p in (top / 'state/t').rglob('*'))

    def test_a_row_outside_the_tree_is_refused(self) -> None:
        lib = {'k': 'f', 'src': 'layer:usr/lib', 'h': hashlib.sha256(MACHO).hexdigest()}
        link = {'p': 'a', 'k': 'l', 'target': 'HOME'}
        self.assertEqual(self.build({'p': 'b', 'k': 'd'}, link, dict(lib, p='b/lib'), dict(lib, p='a.txt')), ['a', 'a.txt', 'b', 'b/lib'])
        for rows in ([dict(lib, p='../../x')], [dict(lib, p='b/../../../x')], [dict(lib, p='/tmp/frostline-derive-test-x')],
                     [dict(lib, p='//tmp/frostline-derive-test-x')], [{'p': '../../x', 'k': 'd'}], [dict(link, p='../../x')],
                     [link, dict(lib, p='a/x')], [link, dict(lib, p='./a//x')], [link, {'p': 'a/x', 'k': 'd'}], [link, dict(lib, p='a')],
                     [{'p': 'b', 'k': 'd'}, dict(link, p='b/a'), dict(lib, p='b/a/c/x')], [dict(lib, p='.')]):
            with self.subTest(rows=rows), self.assertRaisesRegex(SystemExit, 'names a place outside its tree'):
                self.build(*rows)

    def test_a_row_below_a_link_into_the_layer_is_refused(self) -> None:
        lib = {'k': 'f', 'src': 'layer:usr/lib', 'h': hashlib.sha256(MACHO).hexdigest()}
        with self.assertRaisesRegex(SystemExit, 'names a place outside its tree'):
            self.build(dict(lib, p='usr/lib'), dict(lib, p='usr/lib/x'), link_layer=True)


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
                                                              'excluded_contents': [], 'root': {'mode': 0o40755, 'mtime_ns': MT},
                                                              'trailer': True}}

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, dest, link):
        linked = {}
        D.build_tree('runtime', {'entries': self.layout['entries']}, dest, self.layer, link_layer=link, linked=linked)
        return linked

    def test_other_trees_are_copies(self) -> None:
        a = self.out / 'a'
        self.assertEqual(self.build(a, False), {})
        self.assertTrue(all(stat.S_ISREG(m) or stat.S_ISDIR(m) for m, _, _ in snapshot(a).values()))
        self.assertIs(D.linked_layout(self.layout, {}), self.layout)

    def test_runtime_links_only_linkable_macho(self):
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

    def test_a_layer_file_that_is_not_the_pin_is_refused(self) -> None:
        foo = self.layer / 'System/Library/Frameworks/Foo.framework/Foo'
        foo.write_bytes(MACHO[:-1] + bytes([MACHO[-1] ^ 1]))   # same size, other bytes
        with self.assertRaises(SystemExit):
            self.build(self.out / 'simruntime', True)

    def test_a_tree_of_copies_is_made_again_as_links(self) -> None:
        """an update over a kit that derived copies (no layer-links.json), then an unchanged re-derive"""
        dest = self.out
        self.build(dest / 'simruntime', False)
        (dest / 'receipt.json').write_text('{}')
        foo = dest / 'simruntime' / PRE / 'System/Library/Frameworks/Foo.framework/Foo'
        self.assertFalse(foo.is_symlink())
        linked = D.derive_runtime(self.layout, dest, self.layer)
        self.assertEqual(set(linked), {PRE + 'System/Library/Frameworks/Foo.framework/Foo'})
        self.assertTrue(foo.is_symlink())
        before = foo.lstat().st_ino
        self.assertEqual(D.derive_runtime(self.layout, dest, self.layer), linked)
        self.assertEqual(foo.lstat().st_ino, before)
        # a damaged record is made again, not read
        (dest / 'layer-links.json').write_text(json.dumps({'layer': str(self.layer)}))
        self.assertEqual(D.derive_runtime(self.layout, dest, self.layer), linked)

    def verified(self, dest: Path, linked: dict) -> dict:
        assert VE is not None
        lay = D.linked_layout(self.layout, linked)
        return VE.verify_tree(str(dest), [{k: v for k, v in e.items() if k != 'src'} for e in lay['entries']], lay['trailer'])

    def test_the_tree_root_takes_the_manifest_mode_under_any_umask(self) -> None:
        """setup derives under umask 022 and the kit's manifest says 0775 for the root: the launch's tree check refused
        every launch on a fresh box (dogfood 12-14)"""
        self.layout['trailer']['root'] = {'mode': 0o40775, 'mtime_ns': MT}
        for mask in (0o022, 0o002, 0o077):
            with self.subTest(umask=oct(mask)):
                dest = Path(self.tmp.name) / f'u{mask:o}' / 'derived/runtime'
                dest.mkdir(parents=True)
                os.umask(mask)
                try:
                    linked = D.derive_runtime(self.layout, dest, self.layer)
                finally:
                    os.umask(0o022)
                tree = dest / 'simruntime'
                self.assertEqual(stat.S_IMODE(tree.lstat().st_mode), 0o775)
                self.assertEqual(tree.lstat().st_mtime_ns, MT)
                res = self.verified(tree, linked)
                self.assertTrue(res['pass'], res)

    def test_a_tree_whose_root_took_the_umask_is_put_right_on_the_next_derive(self) -> None:
        """a box that installed a kit from before this fix: the unchanged re-derive keeps the tree and fixes its root"""
        self.layout['trailer']['root'] = {'mode': 0o40775, 'mtime_ns': MT}
        dest = self.out
        linked = D.derive_runtime(self.layout, dest, self.layer)
        (dest / 'receipt.json').write_text('{}')
        tree = dest / 'simruntime'
        os.chmod(tree, 0o755)   # what derive made under umask 022
        self.assertEqual(self.verified(tree, linked)['mismatches'], [{'kind': 'mode', 'path': '', 'detail': ''}])
        foo = tree / PRE / 'System/Library/Frameworks/Foo.framework/Foo'
        before = foo.lstat().st_ino
        self.assertEqual(D.derive_runtime(self.layout, dest, self.layer), linked)
        self.assertEqual(foo.lstat().st_ino, before)   # not made again
        self.assertEqual(stat.S_IMODE(tree.lstat().st_mode), 0o775)
        self.assertTrue(self.verified(tree, linked)['pass'])

    def test_the_put_right_never_follows_a_link_put_where_the_tree_was(self) -> None:
        """whoever can write the derived folder can swap the tree for a link: the mode goes on no folder of theirs choosing"""
        self.layout['trailer']['root'] = {'mode': 0o40775, 'mtime_ns': MT}
        dest = self.out
        D.derive_runtime(self.layout, dest, self.layer)
        (dest / 'receipt.json').write_text('{}')
        elsewhere = Path(self.tmp.name) / 'elsewhere'
        elsewhere.mkdir(mode=0o700)
        os.chmod(elsewhere, 0o700)
        shutil.rmtree(dest / 'simruntime')
        (dest / 'simruntime').symlink_to(elsewhere)
        relinked = D.derive_runtime(self.layout, dest, self.layer)
        self.assertEqual(stat.S_IMODE(elsewhere.lstat().st_mode), 0o700)
        self.assertFalse((dest / 'simruntime').is_symlink())   # the link went and the tree was built again
        self.assertTrue(self.verified(dest / 'simruntime', relinked)['pass'])

    def test_a_file_where_the_tree_was_is_built_again_not_passed(self) -> None:
        self.layout['trailer']['root'] = {'mode': 0o40775, 'mtime_ns': MT}
        dest = self.out
        D.derive_runtime(self.layout, dest, self.layer)
        (dest / 'receipt.json').write_text('{}')
        shutil.rmtree(dest / 'simruntime')
        (dest / 'simruntime').write_text('not a tree')
        relinked = D.derive_runtime(self.layout, dest, self.layer)
        self.assertTrue(self.verified(dest / 'simruntime', relinked)['pass'])

    def test_a_state_folder_behind_a_link_still_reaches_the_layer(self) -> None:
        deep = Path(self.tmp.name) / 'disk/a/b/state/derived/runtime'
        deep.mkdir(parents=True)
        short = Path(self.tmp.name) / 'short'
        short.symlink_to(deep)
        D.derive_runtime(self.layout, short, self.layer)
        rel = 'System/Library/Frameworks/Foo.framework/Foo'
        self.assertTrue(os.path.samefile(short / 'simruntime' / PRE / rel, self.layer / rel))


if __name__ == '__main__':
    unittest.main()
