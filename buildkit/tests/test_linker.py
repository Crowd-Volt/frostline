"""swb/bin/ld64: relocatable links, the links after them, and what is said when the linker crashes."""
import subprocess
import sys
import unittest

import support
from support import archive, macho

SHOW = '''
import os
words = sys.argv[1:]
with open(words[words.index('-o') + 1], 'wb') as out:
    for name, path in zip(words, words[1:]):
        if name == '-force_load':
            out.write(open(path, 'rb').read())
'''
# an archiver that lists its members, read from the file it is given
LIST = '''
import os, shlex, time
names = shlex.split(open(sys.argv[3][1:]).read())
time.sleep(%s)
open(sys.argv[2], 'wb').write(b'!<arch>\\n' + ''.join(os.path.basename(name) + '\\n' for name in names).encode())
'''


class Linker(support.Case):
    def setUp(self):
        super().setUp()
        self.tools = self.kit()
        self.front = self.tools / 'swb/bin/ld64'
        self.lld = self.stand_in(self.tools / 'llvm23/bin/ld64.lld', SHOW)
        self.ar = self.stand_in(self.tools / 'swift/usr/bin/llvm-ar', LIST % 0)
        self.env = {'XDG_CACHE_HOME': str(self.dir / 'cache')}

    def link(self, *words, **options):
        return self.run_tool(self.front, *words, env=self.env, **options)

    def merged(self, name, *members):
        return self.file(name, archive({one: macho(rest=one.encode()) for one in members}))


class NoLinkerNamed(Linker):
    """swb/bin/ld, which a clang finds that was not told its linker"""
    def test_apples_links_go_to_the_kits_linker(self):
        sdk, front, out = self.sdk('iPhoneSimulator.sdk'), self.tools / 'swb/bin/ld', self.dir / 'out'
        self.run_tool(front, '-demangle', '-dynamic', '-dylib', '-arch', 'arm64', '-ios_simulator_version_min', '15.0', '-syslibroot', sdk, '-o', out, env=self.env)
        self.assertEqual(self.said(self.lld)[-1][3:8], ['-arch', 'arm64', '-platform_version', 'ios-simulator', '15.0'])
        self.assertEqual(self.said(self.lld)[-1][8], '27.3')
        self.run_tool(front, '-arch', 'arm64', '-ios_simulator_version_min', '15.0', '-o', out, env=self.env)
        self.assertEqual(self.said(self.lld)[-1][2:6], ['-platform_version', 'ios-simulator', '15.0', '15.0'], 'without an SDK the oldest version stands for both')
        newer = ['-arch', 'arm64', '-platform_version', 'ios-simulator', '15.0', '27.3', '-o', str(out)]
        self.run_tool(front, *newer, env=self.env)
        self.assertEqual(self.said(self.lld)[-1][:len(newer)], newer)

    def test_a_link_for_this_machine_stays_with_its_linker(self):
        done = self.run_tool(self.tools / 'swb/bin/ld', '-m', 'aarch64linux', '--no-such-option', env=self.env, code=None)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.said(self.lld), [])


class Relocatable(Linker):
    def test_objects_go_into_an_archive_and_each_content_once(self):
        first, second = self.file('a/x.o', macho(rest=b'1')), self.file('b/x.o', macho(rest=b'2'))
        again = self.file('c/y.o', macho(rest=b'1'))
        inner = self.merged('Other.o', 'one.o', 'a-member-with-a-long-name.o')
        self.link('-r', '-arch', 'arm64', first, second, again, inner, '-o', self.dir / 'Out.o')
        self.assertEqual((self.dir / 'Out.o').read_text().splitlines()[1:], ['x.o', 'x.o', 'one.o', 'a-member-with-a-long-name.o'])

    def test_long_names_of_both_kinds_of_archives(self):
        front = support.load('swb/bin/ld64', 'front')
        members = {'short.o': b'123', 'a-member-with-a-long-name.o': b'4567'}
        for bsd in (False, True):
            path = self.file('lib.o', archive(members, bsd))
            self.assertEqual(dict(front.members(path)), members)

    def test_an_option_that_could_change_the_objects_stops_the_link(self):
        one = self.file('a.o', macho())
        for words in (['-exported_symbols_list', 'names'], ['-x'], ['-alias', 'a', 'b'], ['-mllvm', '-other']):
            done = self.link('-r', one, *words, '-o', self.dir / 'Out.o', code=1)
            self.assertIn('does not know', done.stderr)

    def test_libraries_are_left_to_the_link_of_the_program(self):
        one, library = self.file('a.o', macho()), self.file('Kit.framework/Kit', macho(kind=6))
        self.link('-r', one, library, self.file('libz.tbd', '--- !tapi-tbd\n'), self.file('libx.a', archive({})), '-framework', 'UIKit', '-lz', '-F/x', '-L', '/y', '-o', self.dir / 'Out.o')
        self.assertEqual((self.dir / 'Out.o').read_text().splitlines()[1:], ['a.o'])
        self.assertIn('does not know', self.link('-r', one, self.file('text', 'words'), '-o', self.dir / 'Out.o', code=1).stderr)

    def test_only_objects_of_one_processor(self):
        done = self.link('-r', self.file('u.o', support.universal(macho(), macho())), '-o', self.dir / 'Out.o', code=1)
        self.assertIn('u.o', done.stderr)

    def test_what_was_read_is_written_down(self):
        one, listed = self.file('a.o', macho()), self.file('list', 'b.o\n')
        self.file('sub/b.o', macho(rest=b'b'))
        self.link('-r', one, '-filelist', '%s,%s' % (listed, self.dir / 'sub'), '-dependency_info', self.dir / 'info', '-o', self.dir / 'Out.o')
        self.assertEqual((self.dir / 'info').read_bytes(), b'\0ld64\0\x10%s\0\x10%s\0\x40%s\0' % tuple(str(self.dir / name).encode() for name in ('a.o', 'sub/b.o', 'Out.o')))


class Program(Linker):
    def test_such_an_archive_is_linked_whole_and_before_the_libraries(self):
        merged, main = self.merged('Package.o', 'p.o'), self.file('main.o', macho())
        listed = self.file('obj/App.LinkFileList', '%s\n%s\n' % (merged, main))
        self.link('-arch', 'arm64', '-object_path_lto', self.dir / 'App_lto.o', '-filelist', listed, '-lOther', '-o', self.dir / 'App')
        words, = self.said(self.lld)
        self.assertEqual(words[words.index('-force_load') + 1], str(merged))
        self.assertLess(words.index('-force_load'), words.index('-lOther'))
        self.assertEqual(words[words.index('-object_path_lto') + 1], str(self.dir / 'App_lto.o'))
        self.assertEqual((self.dir / words[words.index('-filelist') + 1]).read_text(), '%s\n' % main)

    def test_two_that_share_objects_become_one_beside_the_list_of_inputs(self):
        a, b = self.merged('A.o', 'a.o', 'shared.o'), self.merged('B.o', 'b.o', 'shared.o')
        listed = self.file('obj/App.LinkFileList', '%s\n%s\n' % (a, b))
        for _ in range(2):
            self.link('-filelist', listed, '-lOther', '-o', self.dir / 'App')
            self.assertEqual((self.dir / 'App').read_text().splitlines()[1:], ['a.o', 'shared.o', 'b.o'])
        first, second = self.said(self.lld)
        self.assertEqual(first, second)                                                     # the debug information names the place
        self.assertEqual(first.count('-force_load'), 1)
        self.assertTrue(first[first.index('-force_load') + 1].startswith(str(self.dir / 'obj')))

    def test_nothing_of_the_link_goes_into_the_product(self):
        a, b = self.merged('A.o', 'a.o'), self.merged('B.o', 'b.o')
        (self.dir / 'Kit.framework').mkdir()
        self.link(a, b, '-o', self.dir / 'Kit.framework/Kit')
        self.assertEqual([one.name for one in (self.dir / 'Kit.framework').iterdir()], ['Kit'])
        words, = self.said(self.lld)
        self.assertTrue(words[words.index('-force_load') + 1].startswith(str(self.dir / 'cache/buildkit/links')))

    def test_two_links_of_one_folder_at_once_each_get_their_own_objects(self):
        self.stand_in(self.ar, LIST % 0.3)
        running = []
        for name in 'AB':
            inputs = [self.merged('%s%d.o' % (name, number), '%s_%d.o' % (name, number)) for number in (1, 2)]
            running.append(subprocess.Popen([self.front, '-object_path_lto', self.dir / 'obj/x_lto.o', *inputs, '-o', self.dir / name]))
        self.assertEqual([one.wait() for one in running], [0, 0])
        for name in 'AB':
            self.assertEqual((self.dir / name).read_text().splitlines()[1:], ['%s_1.o' % name, '%s_2.o' % name])

    def test_a_framework_in_other_capitals_is_found_as_on_a_macs_disk(self):
        self.stand_in(self.tools / 'llvm23/bin/ld64.lld', 'print(*sys.argv[1:])')
        for name in ('One/ComposeApp', 'One/Exact', 'Two/exact', 'One/Pair', 'Two/PAIR', 'sdk/System/Library/Frameworks/UIKit'):
            (self.dir / (name + '.framework')).mkdir(parents=True)
        place = ['-F' + str(self.dir / 'One'), '-F', self.dir / 'Two', '-F/not/there', '-syslibroot', self.dir / 'sdk', '-o', self.dir / 'App']
        done = self.link(*place, '-framework', 'composeApp', '-weak_framework', 'uikit', '-framework', 'Exact', '-needed_framework', 'exact', '-framework', 'pair', '-framework', 'none', '-ObjC')
        self.assertIn('-framework ComposeApp -weak_framework UIKit -framework Exact -needed_framework exact -framework pair -framework none -ObjC', done.stdout)
        self.assertEqual(done.stderr.splitlines(), ['warning: the framework composeApp is called ComposeApp on this disk; a Mac does not tell them apart',
                                                    'warning: the framework uikit is called UIKit on this disk; a Mac does not tell them apart'])

    def test_words_that_choose_one_of_apples_two_linkers_are_no_library(self):
        out = self.dir / 'App'
        self.link('-ld_classic', '-ld_new', '-ld64', '-o', out, 'one.o', '-framework', '-ld_classic', '-ld_classic_sync')
        self.assertEqual(self.said(self.lld)[-1][:6], ['-o', str(out), 'one.o', '-framework', '-ld_classic', '-ld_classic_sync'], 'a value and a library of a longer name stay')
        self.link('-r', '-ld_classic', '-o', self.dir / 'whole.o', self.file('a.o', macho()))

    def test_a_long_command_comes_as_a_file(self):
        merged = self.merged('Package.o', 'p.o')
        self.link('@%s' % self.file('words', '%s -o "%s"' % (merged, self.dir / 'App')))
        self.assertIn('-force_load', self.said(self.lld)[0])

    def test_a_linker_that_crashes_is_said_to(self):
        for signal, said in ((11, 'ld64.lld itself crashed (signal 11)'), (6, 'ld64.lld itself crashed (signal 6)'), (9, 'ended from outside (signal 9), often for want of memory')):
            self.stand_in(self.lld, 'import os, resource; resource.setrlimit(resource.RLIMIT_CORE, (0, 0)); os.kill(os.getpid(), %d)' % signal)
            done = self.link(self.file('main.o', macho()), '-o', self.dir / 'App', code=128 + signal)
            self.assertIn(said, done.stderr)


class Strays(unittest.TestCase):
    def test_a_value_that_ends_like_an_object_is_no_input(self):
        front = support.load('swb/bin/ld64', 'front')
        self.assertLess({'-o', '-object_path_lto', '-force_load'}, front.VALUED)


if __name__ == '__main__':
    sys.exit(unittest.main())
