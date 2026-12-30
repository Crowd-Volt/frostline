"""swb/store.py and the part of swb/bin/fl-clang that uses it: compiled files are kept between checkouts, and never old ones. Stand-ins for clang show what the scripts do around it;
with BKIT_PREFIX the kit's own clang compiles, and every way in which a kept object could be an old one is tried."""
import contextlib
import fcntl
import io
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
import unittest
import unittest.mock
from pathlib import Path

import support

KIT = Path(os.environ.get('BKIT_PREFIX') or '/nowhere')
TARGET = ['-target', 'arm64-apple-ios17.0-simulator']
# A clang whose store is a folder with one file for each command and content of the source. It can hold an error and what ends a compile.
CLANG = '''
import hashlib, os
words = sys.argv[1:]
if '-cc1depscand' in words:
    print(open(%(sums)r).read(), file=sys.stderr); sys.exit(1)
if os.path.exists(%(dead)r) and '-fcas-path' in words: sys.exit(int(open(%(dead)r).read()))
after = dict(zip(words, words[1:]))
source = next(word for word in words if word.endswith(('.c', '.cpp', '.mm')))
content = open(source, 'rb').read()
if '-fcas-path' in words:
    folder = words[words.index('-fcas-path') + 2]
    os.makedirs(folder + '/v1.1', exist_ok=True)
    open(folder + '/lock', 'a').close()
    place = folder + '/v1.1/' + hashlib.sha256(content).hexdigest()
    if '-Rcompile-job-cache' in words: print('remark: compile job cache %%s for: x' %% ('hit' if os.path.exists(place) else 'miss'), file=sys.stderr)
    open(place, 'wb').write(content)
if b'warn' in content: print('a.cpp:1: warning: this', file=sys.stderr)
if '-MF' in after: open(after['-MF'], 'w').write('dependencies: %%s \\\\\\n  /sdk/usr/a.h\\n' %% source)
if '--serialize-diagnostics' in after: open(after['--serialize-diagnostics'], 'w').write('messages of ' + ('nothing' if source.endswith('trial.c') else source))
open(after['-o'], 'wb').write(content)
'''


class StandIns(support.Case):
    def setUp(self):
        super().setUp()
        self.tools = self.kit()
        self.sums, self.dead = self.file('sums', 'cannot open pidfile'), self.dir / 'dead'
        for name in ('clang', 'clang++'):
            self.stand_in(self.tools / 'swift/usr/bin' / name, CLANG % {'sums': str(self.sums), 'dead': str(self.dead)})
        self.clang = self.tools / 'swift/usr/bin/clang'
        self.store = support.load(self.tools / 'swb/store.py')
        self.folder = self.dir / 'kept'

    def one(self, size=1 << 30):
        return self.store.Store(self.folder, self.tools / 'swift/usr', size)

    def during(self, **env):
        """What the page says while a build runs, and then all that was said to the user"""
        said = []
        with self.store.during(self.dir / 'work', {'build': self.dir / 'work', 'project': self.dir / 'App/ios'}, self.tools / 'swift/usr', said.append, {'FL_STORE': str(self.folder), **env}):
            yield (self.dir / 'work/store/page').read_text().splitlines()
        yield said


class Around(StandIns):
    """What the store does before and after a build"""
    def setUp(self):
        super().setUp()
        self.used = self.store.used
        self.store.used = lambda folder: sum(one.stat().st_size for one in folder.rglob('*') if one.is_file())      # some file systems count the blocks of a new file seconds later

    def filled(self, one, **sizes):
        """The store ONE with a generation v1.N of each of SIZES, v1_N=SIZE"""
        self.file(one.inside / 'lock')
        for name, size in sizes.items():
            self.file(one.inside / name.replace('_', '.') / 'data', os.urandom(size))
        return one

    def kept(self, one):
        return sorted(path.name for path in one.inside.iterdir() if path.is_dir())

    # ------------------------------------------------------------ its size
    def test_sizes_as_a_person_writes_them(self):
        for text, size in (('10G', 10 << 30), ('500M', 500 << 20), ('1.5gb', 3 << 29), ('2GiB', 2 << 30), ('0', 0), ('1T', 1 << 40), ('lots', None), ('-1G', None), ('G', None)):
            self.assertEqual(self.store.bytes_of(text), size, text)
        self.assertEqual(self.store.wanted({}), 10 << 30)
        self.assertEqual(self.store.wanted({'FLB_STORE': '0'}), 0)
        with self.assertRaisesRegex(ValueError, "FLB_STORE is a size such as 10G, or 0 for no store; 'lots' is not"):
            self.store.wanted({'FLB_STORE': 'lots'})

    def test_a_long_file_with_little_in_it_counts_for_what_is_in_it(self):
        with open(self.file('a/long'), 'wb') as out:
            out.truncate(1 << 32)
        self.file('a/short', b'x' * 100)
        self.assertLess(self.used(self.dir / 'a'), 1 << 20)

    def test_the_older_generation_goes_when_there_is_no_room(self):
        one = self.filled(self.one(1 << 20), v1_1=400_000, v1_2=500_000)
        self.assertIsNone(one.fit_in())
        self.assertEqual(self.kept(one), ['v1.1', 'v1.2'], 'there is room for both')
        one = self.filled(self.one(1 << 20), v1_1=700_000)
        self.assertIsNone(one.fit_in())
        self.assertEqual(self.kept(one), ['v1.2'])

    def test_a_new_generation_begins_at_half_of_the_size(self):
        one = self.filled(self.one(1 << 20), v1_9=600_000)
        one.fit_in()
        self.assertEqual(self.kept(one), ['v1.10', 'v1.9'])
        self.filled(one, v1_10=600_000).fit_in()
        self.assertEqual(self.kept(one), ['v1.10', 'v1.11'], 'by number, and 10 comes after 9')

    def test_never_more_than_two_generations(self):
        one = self.filled(self.one(), v1_1=10, v1_2=10, v1_3=10, v1_4=10)
        one.fit_in()
        self.assertEqual(self.kept(one), ['v1.3', 'v1.4'])

    def test_a_build_that_is_larger_than_the_store(self):
        one = self.filled(self.one(1 << 20), v1_1=3_000_000)
        self.assertRegex(one.fit_in(), r'holds 1 MB, and this build alone filled 2 MB of it, so nothing is kept. FLB_STORE=1G makes it larger')
        self.assertLess(self.store.used(self.folder), 100_000)

    def test_a_store_that_somebody_uses_is_left_alone(self):
        one = self.filled(self.one(1 << 20), v1_1=3_000_000)
        with open(one.inside / 'lock') as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)                    # as clang does while it runs
            self.assertIsNone(one.fit_in())
        self.assertEqual(self.kept(one), ['v1.1'])
        self.assertIsNotNone(one.fit_in())

    def test_the_stores_of_other_compilers_go_first_and_the_oldest_of_them(self):
        one = self.filled(self.one(1 << 20), v1_1=300_000)
        for number, name in enumerate(('newer', 'older')):
            self.file(self.folder / name / 'store/v1.1/data', os.urandom(500_000))
            os.utime(self.folder / name, (1000 - number, 1000 - number))
        self.assertIsNone(one.fit_in())
        self.assertEqual({path.name for path in self.folder.iterdir()}, {one.place.name, 'newer'})

    def test_a_disk_that_is_nearly_full(self):
        one = self.filled(self.one(1 << 30), v1_1=600_000, v1_2=600_000)
        with unittest.mock.patch.object(self.store.shutil, 'disk_usage', return_value=unittest.mock.Mock(free=600_000)):
            self.assertIsNone(one.fit_in())
            self.assertEqual(self.kept(one)[0], 'v1.2', 'half of what it has and what is free is all that it may take')
            shutil.rmtree(one.inside)
            self.assertIn('the disk has little room left', self.filled(one, v1_1=700_000).fit_in())
        self.assertLess(self.store.used(self.folder), 100_000)

    # ------------------------------------------------------------ whether it can be used
    def test_it_is_looked_at_once_after_every_restart(self):
        one = self.one()
        self.assertIsNone(one.ready())
        calls = len(self.said(self.clang))
        os.utime(one.place, (5, 5))
        self.assertIsNone(one.ready())
        self.assertGreater(one.place.stat().st_mtime, 5, 'the one that was used last goes last')
        self.assertEqual(len(self.said(self.clang)), calls)
        (one.place / 'checked').write_text('another start of the machine')
        self.assertIsNone(one.ready())
        self.assertIn('-cc1depscand', [words[0] for words in self.said(self.clang)[calls:]])

    def test_a_damaged_store_is_thrown_away(self):
        one = self.one()
        one.ready()
        old = self.file(one.inside / 'v1.1/old')
        (one.place / 'checked').unlink()
        one.ready()
        self.assertTrue(old.exists())
        self.sums.write_text('bad record')
        (one.place / 'checked').unlink()
        self.assertIsNone(one.ready())
        self.assertFalse(old.exists())

    def test_clang_puts_a_damaged_store_aside_itself(self):
        one = self.one()
        one.ready()
        self.file(one.inside / 'corrupt.0.v1.1/old')
        (one.place / 'checked').unlink()
        one.ready()
        self.assertFalse((one.inside / 'corrupt.0.v1.1').exists())

    def test_a_clang_that_cannot(self):
        self.dead.write_text('1')
        self.assertIn('clang cannot use a store in', self.one().ready())
        (page, said) = self.during()
        self.assertEqual(page[0], '')
        self.assertIn('warning: this build goes without the store of compiled files: clang cannot', said[0])

    def test_the_reason_is_no_place_in_clang(self):
        for said, told in (('LLVM ERROR: no room\n#0 0x01 main (/kit/clang+0x1)\n#1 0x02 _start (/kit/clang+0x2)\n', 'LLVM ERROR: no room'), ('PLEASE submit\n #0 0x01 _start (/kit/clang+0x1)\n', 'it crashed (exit status 1)'),
                           ('a\nfile too large\n', 'file too large'), ('', 'it does not say why (exit status 1)')):
            with self.subTest(said):
                self.assertEqual(self.store.reason(subprocess.CompletedProcess([], 1, '', said)), told)

    def test_the_folder_is_the_users_alone(self):
        self.folder.mkdir()
        for mode in 0o777, 0o755:
            self.folder.chmod(mode)
            self.assertIsNone(self.one().ready())
            self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        with unittest.mock.patch.object(self.store.os, 'getuid', return_value=os.getuid() + 1):
            self.assertIn('is not a folder of yours', self.one().ready())
        shutil.rmtree(self.folder)
        self.folder.symlink_to(self.file('elsewhere/x').parent)
        self.assertIn('is not a folder of yours', self.one().ready())

    def test_each_compiler_has_its_own(self):
        before = self.one().place
        self.assertEqual(self.one().place, before)
        (self.tools / 'swift.built-from').write_text('Swift 9')
        other = self.one().place
        self.assertNotEqual(other, before)
        os.utime(self.clang, (5, 5))
        self.assertNotEqual(self.one().place, other)

    # ------------------------------------------------------------ around a build
    def test_the_page(self):
        page, _ = self.during()
        one, work = self.one(), self.dir / 'work'
        self.assertEqual(page[:4], [str(one.inside), str(one.place / 'silence.dia'), str(work / 'store/known'), str(work / 'store/tally')])
        self.assertEqual(page[4:7], ['/^build=%s' % work, '/^project=%s' % (self.dir / 'App/ios'), '/^above=%s' % (self.dir / 'App')])
        self.assertEqual(page[7], '/^above2=%s' % self.dir)
        self.assertNotIn('/', [one.partition('=')[2] for one in page[4:]])

    def test_folders_with_odd_places(self):
        one = self.one()
        for data, named in (self.dir / 'work/dd', False), (self.dir / 'elsewhere', True):
            one.page(self.dir / 'work', {'build': self.dir / 'work', 'data': data, 'project': Path('/App')})
            lines = (self.dir / 'work/store/page').read_text().splitlines()
            self.assertEqual([line for line in lines if line.startswith('/^data=')], ['/^data=%s' % data] if named else [])
            self.assertEqual(lines[-1], '/^project=/App', 'nothing is above it but /')
        one.page(self.dir / 'work', {'build': self.dir / 'work', 'project': self.dir / 'two\nlines'})
        self.assertEqual((self.dir / 'work/store/page').read_text().splitlines()[0], '')

    def test_the_page_is_written_when_it_changes_only(self):
        for _ in self.during():
            pass
        place = self.dir / 'work/store/page'
        os.utime(place, (5, 5))
        for _ in self.during():
            pass
        self.assertEqual(place.stat().st_mtime, 5)

    def test_without_a_store_the_page_says_so_and_the_place_stays(self):
        for env in ({'FLB_STORE': '0'}, {'FL_STORE': ''}):
            page, said = self.during(**env)
            self.assertEqual((page[0], said), ('', []))
            self.assertFalse(self.folder.exists())
        page, said = self.during(FLB_STORE='lots')
        self.assertEqual(page[0], '')
        self.assertIn("FLB_STORE is a size such as 10G, or 0 for no store; 'lots' is not", said[0])

    def test_what_a_build_says_at_its_end(self):
        running = self.during()
        next(running)
        self.file('work/store/tally', 'hit\nhit\nmiss\nwithout\n')
        self.assertEqual(next(running), ['2 of 4 files of C++ and Objective-C++ came from the store of compiled files'])
        self.assertEqual(self.during() and list(self.during())[1], [], 'the next build counts anew')
        listener = support.load('swb/listen.py').Listener()
        self.assertEqual(listener.hear('build: 2 of 4 files of C++ and Objective-C++ came from the store of compiled files\n'), (False, 'flb: 2 of 4 files of C++ and Objective-C++ came from the store of compiled files'))
        self.assertIn('warning: this build', listener.hear('build: warning: this build goes without the store of compiled files: x\n')[1])

    def test_the_command(self):
        flb = support.load('flb')

        def call(*words):
            with unittest.mock.patch.object(sys, 'argv', ['flb', *words]):
                flb.main()
        self.file(self.dir / 'cache/compiled/a/data', os.urandom(3 << 20))
        with unittest.mock.patch.object(flb.ours('store'), 'used', return_value=3 << 20), unittest.mock.patch.dict(os.environ, {'FLB_CACHE': str(self.dir / 'cache'), 'FLB_STORE': '2G'}), contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            call('store')
            self.assertRegex(out.getvalue(), '/cache/compiled holds 3 MB and may hold 2.0 GB\n$')
            del os.environ['FLB_STORE']
            call('store')
            self.assertRegex(out.getvalue(), 'may hold 10.0 GB; FLB_STORE=20G makes it larger\n$')
            call('store', '--clear')
            self.assertEqual(os.listdir(self.dir / 'cache'), [])
            call('store', '--clear')
            self.assertIn('the store is empty', err.getvalue())


class Front(StandIns):
    """swb/bin/fl-clang with a stand-in for clang"""
    def setUp(self):
        super().setUp()
        self.front = support.load('swb/bin/fl-clang', 'front')
        self.real = self.tools / 'swift/usr/bin/clang++'
        self.work, self.source = self.dir / 'work', self.file('App/ios/a.cpp', 'int a;')
        for _ in self.during():
            pass
        self.past()

    def past(self):
        """The sources were saved a while ago"""
        time.sleep(0.05)

    def compile(self, *more, code=0, page=None, source=None):
        out = self.dir / 'o'
        words = [*TARGET, '-isysroot', '/sdk', '-MMD', '-MT', 'dependencies', '-MF', out / 'a.d', '--serialize-diagnostics', out / 'a.dia', '-c', source or self.source, '-o', out / 'a.o', *more]
        out.mkdir(exist_ok=True)
        before = len(self.said(self.real))
        done = self.run_tool(self.tools / 'swb/bin/fl-clang++', *words, *([] if page == '' else [self.store.PAGE + str(page or self.work / 'store/page')]), code=code)
        self.calls = self.said(self.real)[before:]
        return done

    def tally(self):
        return self.store.tally(self.work)

    def test_what_a_compile_through_the_store_is_told(self):
        self.compile()
        [words] = self.calls
        for word in ('-fdepscan=inline', '-fdepscan-prefix-map-sdk=/^sdk', '-fcache-compile-job', '-Rcompile-job-cache', '-MD'):
            self.assertIn(word, words)
        self.assertEqual(words[words.index('/^project') - 2:words.index('/^project')], ['-fdepscan-prefix-map', str(self.dir / 'App/ios')])
        self.assertFalse([word for word in words if word.startswith(self.store.PAGE) or word in ('-MMD', '--serialize-diagnostics')], 'the remarks would be in the messages')
        self.assertEqual((self.tally(), (self.dir / 'o/a.o').read_text()), ({'hit': 0, 'miss': 1, 'without': 0}, 'int a;'))
        self.assertEqual((self.dir / 'o/a.dia').read_text(), 'messages of nothing')
        self.assertEqual((self.dir / 'o/a.d').read_text().split(), ['dependencies:', '\\', str(self.source)], 'the headers of the SDK are left out, as with -MMD')
        self.compile()
        self.assertEqual(self.tally()['hit'], 1)

    def test_a_compile_that_says_something(self):
        self.source.write_text('int warn;')
        self.past()
        for _ in range(2):
            done = self.compile()
            self.assertEqual(done.stderr, 'a.cpp:1: warning: this\n')
            self.assertEqual((self.dir / 'o/a.dia').read_text(), 'messages of %s' % self.source)
            self.assertEqual(['-Rcompile-job-cache' in words for words in self.calls], [True, False])

    def test_a_store_that_fails_costs_time_and_not_the_build(self):
        page = self.work / 'store/page'
        for status in 1, 70:
            self.dead.write_text(str(status))
            self.compile()
            self.assertEqual(['-fcas-path' in words for words in self.calls], [True, False])
        self.dead.unlink()
        for gone in page, self.one().place / 'silence.dia':
            text = gone.read_text()
            gone.unlink()
            self.compile()
            self.assertNotIn('-fcas-path', self.calls[-1])
            self.assertEqual((self.dir / 'o/a.o').read_text(), 'int a;')
            gone.write_text(text)
        page.write_text('nothing\n')
        self.compile()
        self.assertNotIn('-fcas-path', self.calls[-1])
        self.compile(page='')
        self.assertNotIn('-fcas-path', self.calls[-1])

    def test_a_page_without_a_store(self):
        for _ in self.during(FLB_STORE='0'):
            pass
        self.compile()
        [words] = self.calls
        self.assertFalse([word for word in words if 'depscan' in word])
        self.assertEqual(self.tally(), {'hit': 0, 'miss': 0, 'without': 0})

    def test_the_last_page_counts(self):
        """what OTHER_CFLAGS says for tests comes behind the store's page"""
        self.compile(self.store.PAGE + str(self.work / 'store/page'), self.store.PAGE + self.store.NONE, page='')
        self.assertNotIn('-fcas-path', self.calls[-1])
        self.assertFalse([word for word in self.calls[-1] if 'depscan' in word])

    def test_which_commands_fit(self):
        words = [*TARGET, '-x', 'objective-c++', '-ivfsoverlay', 'o.yaml', '-DA=1', '-I', 'x', '-MMD', '-MF', 'a.d', '-c', 'a.mm', '-o', 'a.o']
        self.assertTrue(self.front.fit(words))
        for more in (['-fmodules'], ['-fcxx-modules'], ['-include-pch', 'p.pch'], ['-fplugin=x.so'], ['-Xclang', '-load'], ['-fprofile-instr-use=a'], ['--coverage'], ['-E'], ['-S'], ['-emit-llvm'], ['-gsplit-dwarf'],
                     ['-save-temps'], ['-ftime-trace'], ['-index-store-path', 'i'], ['b.mm'], ['-frandomize-layout-seed-file=s']):
            self.assertFalse(self.front.fit(words + more), more)
        for left_out in '-c', '-MMD', '-target':
            self.assertFalse(self.front.fit([word for word in words if word != left_out]), left_out)
        self.assertFalse(self.front.fit([word.replace('objective-c++', 'assembler-with-cpp').replace('a.mm', 'a.S') for word in words]))

    def test_what_the_key_does_not_hold(self):
        for text in ('asm(".incbin \\"a.bin\\"");', '#if __has_embed("a")', 'const char *t = __TIMESTAMP__;', 'asm(".include \\"a.inc\\"");', '.include "a.inc"'):
            self.assertTrue(self.front.not_in_the_key(text.encode()), text)
        for text in ('int a;', '#include "a.h"', 'self.include("a")', 'x.include (a)', 'const char *t = __TIME__;'):
            self.assertFalse(self.front.not_in_the_key(text.encode()), text)
        self.source.write_text('asm(".incbin \\"a.bin\\"");')
        self.past()
        for _ in range(2):
            self.compile()
            self.assertNotIn('-fcas-path', self.calls[-1], 'the object could hold the old a.bin')
        self.assertEqual(self.tally(), {'hit': 0, 'miss': 0, 'without': 2})

    def test_a_file_that_was_looked_at_is_not_read_again_until_it_changes(self):
        self.source.write_text('int a;'.ljust(13))
        self.past()
        self.compile()
        known = (self.work / 'store/known').read_text()
        self.compile()
        self.assertEqual((self.work / 'store/known').read_text(), known)
        self.source.write_text('__TIMESTAMP__')
        self.past()
        self.compile()
        self.assertEqual(self.tally()['without'], 1)

    def test_a_file_that_is_saved_during_the_compile(self):
        """clang read the older text, or a mixture of both, and nothing would compile it again"""
        times = self.dir / 'times'
        self.stand_in(self.real, 'if not os.path.exists(%r):\n    open(%r, "w").close(); open(%r, "a").write(" int b;")\n' % ((str(times),) * 2 + (str(self.source),)) + 'import time; time.sleep(0.05)')
        text = CLANG % {'sums': str(self.sums), 'dead': str(self.dead)}
        record, _, save = self.real.read_text().partition('if not os.path')
        self.real.write_text(record + 'import os\n' + text + 'if not os.path' + save)
        self.compile()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual((self.dir / 'o/a.o').read_text(), 'int a; int b;')

    def test_a_file_that_is_saved_again_and_again(self):
        self.stand_in(self.real, 'import os\n' + CLANG % {'sums': str(self.sums), 'dead': str(self.dead)} + 'os.utime(%r, (5, 5))' % str(self.source))
        self.compile()
        self.assertEqual(['-fcas-path' in words for words in self.calls], [True, True, True, False])

    def test_a_list_of_headers_with_odd_names(self):
        odd, sdk = self.file('App/ios/a b#c$d.h'), self.dir / 'sdk'
        self.past()
        self.file('sdk/SDKSettings.json')
        listed = self.file('list', 'dependencies: %s %s/x.h \\\n %s/SDKSettings.json\n' % (str(odd).replace(' ', '\\ ').replace('#', '\\#').replace('$', '$$'), sdk, sdk))
        look = lambda began: self.front.look_through(str(listed), str(self.dir / 'known'), began, (str(sdk) + '/',))
        self.assertEqual(look(odd.stat().st_ctime_ns), 'again', 'the SDK was changed since')
        self.assertEqual(look(time.time_ns()), 'fit')
        self.assertTrue((self.dir / 'known').read_text().splitlines()[0].endswith(' %s' % odd))
        self.assertNotIn('/x.h', listed.read_text())

    def test_a_response_file(self):
        self.file('words', '-DA="x y" -DB\n')
        self.file('plain', '-DC -DD\n')
        self.compile('@%s' % (self.dir / 'words'), '@%s' % (self.dir / 'plain'))
        self.assertTrue({'-DA=x y', '-DB', '-DC', '-DD'} <= set(self.calls[0]))

    def test_an_error_in_the_code_is_said_once_and_as_ever(self):
        text = self.real.read_text()
        self.real.write_text(text + "\nprint('a.cpp:1: error: no', file=sys.stderr); sys.exit(1)\n")
        done = self.compile(code=1)
        self.assertEqual(done.stderr, 'a.cpp:1: error: no\n')
        self.assertEqual((self.dir / 'o/a.dia').read_text(), 'messages of %s' % self.source)


HEADER = '#pragma once\ninline int amount() { return 1; }\n#define WORD "one"\n'
SOURCE = '''#include "a.h"
#include <sdk.h>
#if __has_include("later.h")
#include "later.h"
#endif
#ifndef MORE
#define MORE 0
#endif
int one() { return amount() + MORE + SDK; }
const char *word() { return WORD; }
'''


@unittest.skipUnless((KIT / 'swift/usr/bin/clang++').is_file(), 'BKIT_PREFIX names no kit')
class NeverOld(support.Case):
    """The kit's own clang. Every object is compared with the one that a compile without a store makes."""
    def setUp(self):
        super().setUp()
        self.tools = self.kit()
        (self.tools / 'swift').symlink_to((KIT / 'swift').resolve())
        self.store = support.load(self.tools / 'swb/store.py')
        self.folder, self.checkouts = self.dir / 'kept', (self.dir / 'one/App', self.dir / 'another/place/App')
        for one in self.checkouts:
            for name, text in (('a.cpp', SOURCE), ('second/a.h', HEADER), ('first/empty.h', '')):
                self.file(one / name, text)
        self.file('sdk/usr/include/sdk.h', '#define SDK 100\n')
        self.file('sdk/SDKSettings.json', '{"Version": "27.3", "MaximumDeploymentTarget": "27.3.99", "CanonicalName": "iphonesimulator27.3"}')
        self.runs = [self.build(one) for one in self.checkouts]
        self.past()

    def build(self, checkout):
        """A build of CHECKOUT that has begun: its folder"""
        work = self.dir / ('work-of-%s' % checkout.relative_to(self.dir).parts[0])
        running = self.store.during(work, {'build': work, 'project': checkout}, self.tools / 'swift/usr', lambda said: self.assertNotIn('warning', said), {'FL_STORE': str(self.folder)})
        running.__enter__()
        self.addCleanup(running.__exit__, None, None, None)
        return work

    def past(self):
        time.sleep(0.05)

    def words(self, number, out, source='a.cpp', more=(), store=True):
        at = self.checkouts[number]
        return [str(word) for word in (self.tools / 'swb/bin/fl-clang++', *TARGET, '-isysroot', self.dir / 'sdk', '-std=c++20', '-O0', '-I', at / 'first', '-I', at / 'second', '-I', self.runs[number] / 'made',
                                       '-MMD', '-MT', 'dependencies', '-MF', out / 'a.d', '--serialize-diagnostics', out / 'a.dia', *more, '-c', at / source, '-o', out / 'a.o',
                                       *([self.store.PAGE + str(self.runs[number] / 'store/page')] if store else []))]

    def test_clang_takes_the_words_itself(self):
        """The engine's scanner and the scripts of a project see them before bin/fl-clang does"""
        for page in str(self.runs[0] / 'store/page'), self.store.NONE:
            done = subprocess.run([self.tools / 'swift/usr/bin/clang++', *TARGET, self.store.PAGE + page, '-fsyntax-only', '-x', 'c++', '/dev/null'], capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stderr), (0, ''))

    def compile(self, number=0, store=True, code=0, **more):
        """(what the store did, the object) of a compile in checkout NUMBER"""
        out, before = self.dir / ('out' if store else 'plain'), self.store.tally(self.runs[number])
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir()
        self.said = subprocess.run(self.words(number, out, store=store, **more), capture_output=True, text=True, cwd=self.checkouts[number])
        self.assertEqual(self.said.returncode, code, self.said.stderr)
        after = self.store.tally(self.runs[number])
        return next((one for one in after if after[one] > before[one]), None), (out / 'a.o').read_bytes() if code == 0 else None

    def right(self, how, number=0, **more):
        """Compile through the store, which has to do HOW, and without it: the same object"""
        did, made = self.compile(number, **more)
        _, plain = self.compile(number, store=False, **more)
        self.assertEqual(made, plain, 'the store gave another object than a compile makes')
        self.assertEqual(did, how)
        return made

    def test_another_checkout(self):
        self.right('miss')
        self.right('hit', 1)
        self.assertEqual((self.dir / 'out/a.dia').read_bytes(), (self.dir / 'plain/a.dia').read_bytes())
        listed, plain = ([word for word in (self.dir / one / 'a.d').read_text().split() if word != '\\'] for one in ('out', 'plain'))
        self.assertEqual(listed, plain)
        self.assertIn(str(self.checkouts[1] / 'second/a.h'), (self.dir / 'out/a.d').read_text())

    def test_a_debugger_finds_one_name_for_both_checkouts(self):
        objects = [self.compile(number, more=['-g'])[1] for number in (0, 1)]
        self.assertEqual(self.store.tally(self.runs[1])['hit'], 1)
        self.assertEqual(*objects)
        self.assertIn(b'/^project', objects[0])
        self.assertNotIn(str(self.dir).encode(), objects[0])

    def test_what_changes_the_object_is_compiled(self):
        """each change is made in the second checkout, after the first has filled the store"""
        two, seen = self.checkouts[1], [self.right('miss'), self.right('hit', 1)][:1]

        def changed(what, *files, more=(), new=True):
            """FILES: (path, text); another object comes out when NEW"""
            with self.subTest(what):
                before = {path: path.read_text() if path.exists() else None for path, _ in files}
                for path, text in files:
                    self.file(path, text)
                self.past()
                made = self.right('miss', 1, more=more)
                self.assertTrue(made not in seen or not new, 'this case shows nothing')
                seen.append(made)
                self.right('hit', 1, more=more)
                for path, text in before.items():
                    self.file(path, text) if text is not None else path.unlink()
                self.past()
                self.right('hit', 1)
        changed('a header', (two / 'second/a.h', HEADER.replace('return 1', 'return 2')))
        changed('a macro in a header', (two / 'second/a.h', HEADER.replace('"one"', '"two"')))
        changed('the source', (two / 'a.cpp', SOURCE + 'int more;\n'))
        changed('a header that was not there', (two / 'second/later.h', 'int later;\n'))
        changed('a header that lies in the way', (two / 'first/a.h', HEADER.replace('return 1', 'return 3')))
        changed('a header that a script makes', (self.runs[1] / 'made/later.h', 'int made;\n'))
        changed('a header of the SDK', (self.dir / 'sdk/usr/include/sdk.h', '#define SDK 200\n'))
        changed('the version of the SDK', (self.dir / 'sdk/SDKSettings.json', '{"Version": "27.4", "MaximumDeploymentTarget": "27.4.99", "CanonicalName": "iphonesimulator27.4"}'))
        changed('a macro of the command', more=['-DMORE=7'])
        changed('another macro of the command', more=['-DMORE=8'])
        changed('a macro taken away', more=['-DMORE=7', '-UMORE'], new=False)
        changed('the optimizer', more=['-O2'])
        changed('the oldest iOS', more=['-target', 'arm64-apple-ios18.0-simulator'])
        changed('a check of the stack', more=['-fstack-protector-all'])
        changed('a file of the command', (two / 'forced.h', 'int forced;\n'), more=['-include', str(two / 'forced.h')])

    def test_a_file_that_a_sanitizer_reads(self):
        listed = self.checkouts[0] / 'ignored'
        more = ['-fsanitize=signed-integer-overflow', '-fsanitize-trap=signed-integer-overflow', '-fsanitize-ignorelist=%s' % listed]
        objects = []
        for text in 'fun:nothing\n', 'fun:*one*\n':
            self.file(listed, text)
            self.past()
            did, made = self.compile(more=more)
            self.assertEqual(did, 'miss')
            objects.append(made)
        self.assertNotEqual(*objects)

    def test_two_projects_with_one_name(self):
        """the same command and the same place in the project, and another file"""
        self.right('miss')
        self.file(self.checkouts[1] / 'a.cpp', SOURCE.replace('one()', 'two()'))
        self.past()
        self.assertIn(b'two', self.right('miss', 1))

    def test_two_files_of_one_content(self):
        """each says its own name"""
        for name in 'x/n.cpp', 'y/n.cpp':
            self.file(self.checkouts[0] / name, 'const char *here() { return __FILE__; }\n')
        self.past()
        for how, name in (('miss', 'x/n.cpp'), ('miss', 'y/n.cpp'), ('hit', 'x/n.cpp')):
            did, made = self.compile(source=name)
            self.assertEqual(did, how)
            self.assertIn(b'/^project/%s\0' % name.encode(), made)

    def test_another_compiler(self):
        self.right('miss')
        place = self.runs[0] / 'store/page'
        text = place.read_text()
        (self.tools / 'swift.built-from').write_text('another')
        self.build(self.checkouts[0])
        self.assertNotEqual(place.read_text(), text)
        self.right('miss')

    def test_what_the_key_does_not_hold(self):
        for name, source, how in (('incbin', 'asm(".section __TEXT,__data\\n.incbin \\"%s\\"\\n");\n', 'without'), ('include', 'asm(".include \\"%s\\"");\n', 'without'),
                                  ('embed', '#if __has_embed("%s")\nint yes;\n#endif\nconst char d[] = {\n#embed "%s"\n};\nconst char *read() { return d; }\n', 'without')):
            with self.subTest(name):
                data = self.checkouts[0] / 'data'
                self.file(self.checkouts[0] / 'b.cpp', source.replace('%s', str(data)))
                objects = []
                for text in '.byte 1\n', '.byte 2\n':
                    self.file(data, text)
                    self.past()
                    objects.append(self.right(how, source='b.cpp', more=['-Wno-c23-extensions', '-Wno-unknown-warning-option']))
                    self.right(how, source='b.cpp', more=['-Wno-c23-extensions', '-Wno-unknown-warning-option'])
                self.assertNotEqual(*objects)

    def test_the_time(self):
        self.file(self.checkouts[0] / 'b.cpp', 'const char *when() { return __TIMESTAMP__; }\n')
        self.file(self.checkouts[0] / 'c.cpp', 'const char *when() { return __DATE__ __TIME__; }\n')
        self.past()
        for when in 1_600_000_000, 1_700_000_000:
            os.utime(self.checkouts[0] / 'b.cpp', (when, when))
            self.assertIn(time.strftime('%Y', time.localtime(when)).encode(), self.right('without', source='b.cpp'))
        self.compile(source='c.cpp')
        self.assertEqual(self.compile(source='c.cpp')[0], 'without')

    def test_messages_are_said_again(self):
        self.file(self.checkouts[0] / 'b.cpp', 'int f() { int unused = 0; return 1; }\n')
        self.file(self.checkouts[1] / 'b.cpp', 'int f() { int unused = 0; return 1; }\n')
        self.past()
        for how, number in ('miss', 0), ('hit', 1):
            self.assertEqual(self.compile(number, source='b.cpp', more=['-Wall'])[0], how)
            said, messages = self.said.stderr, (self.dir / 'out/a.dia').read_bytes()
            self.assertIn("%s:1:15: warning: unused variable" % (self.checkouts[number] / 'b.cpp'), said)
            self.compile(number, store=False, source='b.cpp', more=['-Wall'])
            self.assertEqual((said, messages), (self.said.stderr, (self.dir / 'plain/a.dia').read_bytes()))

    def test_an_error_in_the_code(self):
        self.file(self.checkouts[0] / 'b.cpp', 'int f() { return none; }\n')
        self.past()
        self.compile(source='b.cpp', code=1)
        said, messages = self.said.stderr, (self.dir / 'out/a.dia').read_bytes()
        self.compile(source='b.cpp', store=False, code=1)
        self.assertEqual((said, messages), (self.said.stderr, (self.dir / 'plain/a.dia').read_bytes()))
        self.assertEqual(said.count('undeclared identifier'), 1)

    # ------------------------------------------------------------ the store itself
    def many(self, count, mark='', long=3000):
        """COUNT sources, each with an object of its own"""
        for one in self.checkouts:
            for number in range(count):
                self.file(one / ('many/%s%d.cpp' % (mark, number)), '#include "a.h"\nint %s%d() { return %d + amount(); }\nchar room%s%d[] = "%s";\n' % (mark or 'f', number, number, mark, number, '%d.' % number * long))
        self.past()
        return ['many/%s%d.cpp' % (mark, number) for number in range(count)]

    def start(self, number, source):
        out = self.dir / 'at-once' / str(number) / source.replace('/', '-')
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        return out, subprocess.Popen(self.words(number, out, source), cwd=self.checkouts[number], stderr=subprocess.PIPE, start_new_session=True)

    def test_a_write_that_was_cut_off(self):
        """compiles that are killed at any moment, again and again; then everything is compiled and compared"""
        sources, dice = self.many(12), random.Random(4)
        for _ in range(4):
            running = [self.start(number % 2, one)[1] for number, one in enumerate(sources)]
            for one in running:
                time.sleep(dice.random() * 0.03)
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(one.pid, signal.SIGKILL)
            for one in running:
                one.communicate()
        for source in sources:
            for number in (0, 1):
                made, plain = self.compile(number, source=source)[1], self.compile(number, store=False, source=source)[1]
                self.assertEqual(made, plain, source)
        self.assertGreaterEqual(self.store.tally(self.runs[1])['hit'], 12)

    def test_a_store_that_lost_its_last_writes(self):
        """After the machine lost its power a file can have its length and not its content. The first build after a start of the machine looks at everything."""
        sources = self.many(3, long=50_000)                    # such an object is a file of its own in the store
        for source in sources:
            self.compile(source=source)
        one = self.store.Store(self.folder, self.tools / 'swift/usr', 1 << 30)
        (one.place / 'checked').write_text('the machine was started again')
        self.assertIsNone(one.ready())
        self.right('hit', source=sources[0])                    # all was well, and clang writes down itself that it has looked
        kept = sorted(path for path in one.inside.rglob('*.leaf') if path.stat().st_size > 100_000)
        self.assertTrue(kept)
        for path in kept:
            data = bytearray(path.read_bytes())
            data[4096:8192] = bytes(4096)
            path.write_bytes(data)
        (one.place / 'checked').write_text('the machine was started again')
        self.assertIsNone(one.ready())
        for source in sources:
            self.right('miss', source=source)

    def test_two_builds_at_once(self):
        sources = self.many(10)
        for _ in range(2):
            running = [(number, source, *self.start(number, source)) for source in sources for number in (0, 1)]
            for number, source, out, child in running:
                self.assertEqual((child.communicate()[1], child.returncode), (b'', 0))
            for number, source, out, _ in running:
                self.assertEqual((out / 'a.o').read_bytes(), self.compile(number, store=False, source=source)[1])
        self.assertEqual([self.store.tally(one)['hit'] >= 10 for one in self.runs], [True, True], 'the second time all are there')

    def test_one_build_makes_room_while_another_one_compiles(self):
        one = self.store.Store(self.folder, self.tools / 'swift/usr', 200_000)
        sources = self.many(10)
        for _ in range(3):
            running = [(source, *self.start(0, source)) for source in sources]
            while any(child.poll() is None for _, _, child in running):
                one.fit_in()
            for source, out, child in running:
                self.assertEqual((child.communicate()[1], child.returncode), (b'', 0))
                self.assertEqual((out / 'a.o').read_bytes(), self.compile(store=False, source=source)[1])

    def test_the_size_is_kept(self):
        one = self.store.Store(self.folder, self.tools / 'swift/usr', 3_000_000)
        filled = 0
        for turn in 'abcdef':
            for source in self.many(12, turn):
                filled += len(self.compile(source=source)[1])
            os.sync()
            one.fit_in()
            self.assertLessEqual(self.store.used(self.folder), one.size)
            self.assertLessEqual(len(self.store.generations(one.inside)), 2)
        for source in self.many(12, 'f'):
            self.assertEqual(self.compile(source=source)[1], self.compile(store=False, source=source)[1])
        self.assertEqual(self.store.tally(self.runs[0])['hit'], 12, 'what was used last is still there')

    def test_a_build_that_is_stopped_leaves_no_compiler(self):
        out, child = self.start(0, 'a.cpp')
        while child.poll() is None and not Path('/proc/%d/task/%d/children' % (child.pid, child.pid)).read_text():
            pass                                                # until clang runs
        os.killpg(child.pid, signal.SIGINT)
        self.assertEqual((child.communicate()[1], child.returncode), (b'', -signal.SIGINT))


if __name__ == '__main__':
    unittest.main()
