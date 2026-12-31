"""An object whose sections may not be divided, with the method lists of several classes in one: ld64.lld would spoil them, and gets the option that
leaves them as they are (swb/method_lists.py). The object files here are written by the test, and the linker is a stand-in."""
import struct
import sys

from support import ROOT, Case, unittest
from test_selector_names import DYLIB, X86, fat, lib, obj

sys.path.insert(0, str(ROOT / 'swb'))
import method_lists as m                    # noqa: E402

ARM64 = m.CPU['arm64']


def lists(*names, divided=False, cpu=ARM64, asks=()):
    """an object file with these symbols"""
    whole = bytearray(obj(*asks, sends=names, cpu=cpu).replace(b'_objc_msgSend$', b''))
    struct.pack_into('<I', whole, 24, 0x2000 if divided else 0)
    return bytes(whole)


CLASS, OTHER = '__OBJC_$_CLASS_METHODS_Code', '__OBJC_CLASS_RO_$_Code'


class Asked(Case):
    def options(self, *args, arch='arm64'):
        return m.options(['-arch', arch, '-F' + str(self.dir / 'F'), '-L', str(self.dir / 'L'), *map(str, args)])

    def test_an_object_that_may_not_be_divided_and_has_a_method_list(self):
        for name in CLASS, '__OBJC_$_INSTANCE_METHODS_Code', '__OBJC_$_CATEGORY_INSTANCE_METHODS_Code_$_More', '__OBJC_$_CATEGORY_CLASS_METHODS_Code_$_More':
            self.assertTrue(m.undivided(lists(OTHER, name), ARM64), name)
            self.assertFalse(m.undivided(lists(OTHER, name, divided=True), ARM64), name)
        self.assertFalse(m.undivided(lists(OTHER, '_main'), ARM64))         # as from an assembler: nothing in it to spoil

    def test_wherever_the_link_has_it(self):
        good, bad = lists(CLASS, divided=True), lists(CLASS); main = self.file('main.o', good)
        self.file('F/One.framework/One', fat(x86=lib(obj(cpu=X86)), arm64=bad)); self.file('L/libsome.a', lib(good, bad)); self.file('list', str(self.file('listed.o', bad)) + '\n')
        for way in ['-framework', 'One'], ['-weak_framework', 'One'], ['-lsome'], ['-force_load', self.dir / 'L/libsome.a'], ['-filelist', self.dir / 'list'], [self.dir / 'listed.o'], []:
            self.assertEqual(self.options(main, *way), [m.LONG], way)       # with no word of it, an object may ask for it
        self.assertEqual(self.options(main, '-lsome', arch='x86_64'), [])

    def test_other_links_stay_as_they_are(self):
        main = self.file('main.o', lists(CLASS, divided=True)); self.file('F/Fine.framework/Fine', lib(lists(CLASS, divided=True), lists('_plain')))
        self.file('F/Dynamic.framework/Dynamic', DYLIB + CLASS.encode()); self.file('F/Old.framework/Old', fat(x86=lists(CLASS, cpu=X86)))
        self.assertEqual(self.options(main, '-framework', 'Fine', '-framework', 'Dynamic', '-framework', 'Old', '-framework', 'Missing', '-lnone', self.dir / 'no file.o'), [])

    def test_files_that_are_cut_off(self):
        whole = lists(CLASS, asks=[('-framework', 'UIKit')])
        for size in range(len(whole)): m.undivided(whole[:size], ARM64); m.undivided(lib(whole)[:size], ARM64)
        self.assertFalse(m.undivided(struct.pack('<IIIIIIII', 0xfeedfacf, ARM64, 0, 1, 1 << 31, 0, 0, 0) + bytes(4096), ARM64))       # many commands of no size

    def test_the_linker_gets_the_option(self):
        tool, lld = self.kit() / 'swb/bin/ld64', self.stand_in(self.dir / 'kit/llvm23/bin/ld64.lld')
        for text, wanted in (lists(CLASS), 1), (lists(CLASS, divided=True), 0):
            self.run_tool(sys.executable, tool, '-arch', 'arm64', self.file('main.o', text), '-o', self.dir / 'App')
            self.assertEqual(self.said(lld)[-1].count(m.LONG), wanted)


if __name__ == '__main__':
    unittest.main()
