"""swb/same_names.py: two libraries that define one name, under -dead_strip and without it. A stand-in says what ld64.lld says; with BKIT_PREFIX the kit's own linker is asked too."""
import json
import os
import struct
import subprocess
import unittest
from pathlib import Path

import support
from support import archive, macho, universal

KIT = Path(os.environ.get('BKIT_PREFIX') or '/nowhere')
ALTERNATIVE, WEAK, DIVIDED = 0x200, 0x80, 0x2000
# Loads every member of every library that is named, in the order of the command, and stops at two strong definitions of a name as ld64.lld does. A program is what it took: a
# line `NAME VALUE FILE` for each name. A library asked for by an object file is given as --asked=PATH and comes last. The member whose name has "unused" in it is not loaded.
LLD = '''
import os, struct
words, inputs, folders, listed = sys.argv[1:], [], {'-L': [], '-F': []}, ()
def find(kind, end):
    return next((os.path.join(one, end) for one in folders[kind] if os.path.exists(os.path.join(one, end))), None)
for k, word in enumerate(words):
    if word in folders: folders[word].append(words[k + 1])
for k, word in enumerate(words):
    before = words[k - 1] if k else ''
    if word == '-force_load': inputs.append((words[k + 1], '-force_load'))
    elif word.startswith('--asked='): inputs.append((find('-L', os.path.basename(word)) or word[8:], '_asked'))
    elif word.startswith('-l'): inputs.append((find('-L', 'lib%%s.a' %% word[2:]), '_name'))
    elif word == '-framework': inputs.append((find('-F', '%%s.framework/%%s' %% (words[k + 1], words[k + 1])), '_name'))
    elif word == '-filelist': inputs += [(one, None) for one in open(words[k + 1]).read().split()]
    elif not word.startswith('-') and before not in ('-o', '-arch', '-L', '-F', '-framework', '-force_load', '-filelist', '-dependency_info'): inputs.append((word, None))
def parts(path):
    data = open(path, 'rb').read()
    if data[:4] == b'\\xca\\xfe\\xba\\xbe':
        data = data[struct.unpack_from('>I', data, 16)[0]:]
    if data[:4] == b'\\xcf\\xfa\\xed\\xfe': return [(path, data)]
    at, found, names = 8, [], b''
    while at + 60 <= len(data):
        name, size = data[at:at + 16].rstrip(), int(data[at + 48:at + 58])
        body, at = data[at + 60:at + 60 + size], at + 60 + size + (size & 1)
        if name == b'//': names = body
        elif name[1:].isdigit(): found.append((names[int(name[1:]):].split(b'\\n')[0], body))
        else: found.append((name, body))
    return [('%%s(%%s)' %% (path, name.rstrip(b'/').decode()), body) for name, body in found]
have, errors = {}, []
for path, why in inputs:
    for label, body in parts(path):
        if 'unused' in label: continue
        if why and '-why_load' in words: print('%%s forced load of %%s' %% (why, label))
        table, count, strings, _ = struct.unpack_from('<IIII', body, 32 + 152 + 8)
        for k in range(count):
            index, kind, section, about, value = struct.unpack_from('<IBBHQ', body, table + 16 * k)
            name = body[strings + index:].split(b'\\0')[0].decode()
            if kind != 0xf: continue
            if name not in have or have[name][2] and not about & 0x80: have[name] = (value, label, about & 0x80)
            elif not about & 0x80 and not have[name][2]:
                errors.append('duplicate symbol: %%s\\n>>> defined in %%s\\n>>> defined in file.c:7\\n>>>            %%s' %% (name, have[name][1], label))
if '--undefined' in words: errors.append('undefined symbol: _nobody')
limit = None if '--error-limit=0' in words else 20
for one in errors[:limit]: print('ld64.lld: error: ' + one, end='\\n\\n', file=sys.stderr)
if limit and errors[limit:]: print('ld64.lld: error: too many errors emitted, stopping now (use --error-limit=0 to see all errors)', file=sys.stderr)
if errors: sys.exit(1)
print('ld64.lld: warning: a warning of the linker', file=sys.stderr)
if '-dependency_info' in words:
    with open(words[words.index('-dependency_info') + 1], 'wb') as out:
        out.write(b'\\0lld\\0' + b''.join(b'\\x10%%s\\0' %% os.fsencode(path) for path, _ in inputs) + b''.join(b'\\x11%%s/libNo.a\\0' %% os.fsencode(one) for one in folders['-L']))
with open(words[words.index('-o') + 1], 'w') as out:
    for name, (value, label, weak) in sorted(have.items()): print(name, value, label + ' weak' * bool(weak), file=out)
'''.replace('%%', '%')


def thing(flags=DIVIDED, categories=False, section=b'__text', **names):
    """An object with one SECTION, in which NAMES are defined: name=(where, what the entry says) or name=where. L_name is one that stays in the object."""
    text, table, symbols = b'', b'\0', b''
    for name, about in names.items():
        value, says = about if isinstance(about, tuple) else (about, 0)
        symbols += struct.pack('<IBBHQ', len(table), 0xe if name.startswith('L_') else 0xf, 1, says, value)
        table += b'_' + name.encode() + b'\0'
    text = b'\0' * 64
    at = 32 + 152 + 24
    section = struct.pack('<16s16sQQIIIIIIII', b'__objc_catlist' if categories else section, b'__DATA' if categories else b'__TEXT', 0, len(text), at, 0, 0, 0, 0, 0, 0, 0)
    commands = struct.pack('<II16sQQQQIIII', 0x19, 152, b'', 0, len(text), at, len(text), 7, 7, 1, 0) + section
    commands += struct.pack('<IIIIII', 2, 24, at + len(text), len(names), at + len(text) + len(symbols), len(table))
    whole = macho(commands=commands, count=2, rest=text + symbols + table)
    return whole[:24] + struct.pack('<I', flags) + whole[28:]


class SameNames(support.Case):
    def setUp(self):
        super().setUp()
        self.tools = self.kit()
        self.lld = self.stand_in(self.tools / 'llvm23/bin/ld64.lld', LLD)
        self.main = self.file('main.o', thing(main=0))
        self.a, self.b = self.library('A', a=thing(twice=1, a=20)), self.library('B', b=thing(twice=2, b=20))

    def library(self, name, **members):
        return self.file('lib/lib%s.a' % name, archive({one + '.o': data for one, data in members.items()}))

    def link(self, *words, code=0, strip=True):
        self.out = self.dir / 'App'
        return self.run_tool(self.tools / 'swb/bin/ld64', *['-dead_strip'] * strip, '-arch', 'arm64', '-dependency_info', self.dir / 'info', '-L', self.dir / 'lib', self.main, *words, '-o', self.out, code=code)

    def took(self):
        """{name: (where its definition stood, file)} of the program. A copy counts as its library."""
        lines = self.out.read_text().replace('info.same-names/L/', 'lib/').replace(str(self.dir) + '/', '').splitlines()
        return {name: (int(value), file) for name, value, file in (line.split(' ', 2) for line in lines)}

    def links(self):
        return len(self.said(self.lld))

    def test_the_first_on_the_command_stays_and_both_are_named_once(self):
        done = self.link('-lA', '-lB')
        self.assertEqual(self.took()['_twice'], (1, 'lib/libA.a(a.o)'))
        self.assertIn('_b', self.took())
        warning, = [line for line in done.stderr.splitlines() if 'both have' in line]
        self.assertTrue(warning.startswith('ld: warning: the same name is defined in two places: libA.a(a.o) and libB.a(b.o) both have _twice. The program has the first one; Xcode'), warning)
        self.assertNotIn('error', done.stderr)
        self.assertEqual(done.stderr.count('a warning of the linker'), 1)
        self.assertEqual(done.stdout, '')                                                   # -why_load was our question
        self.link('-lB', '-lA')
        self.assertEqual(self.took()['_twice'], (2, 'lib/libB.a(b.o)'))

    def test_only_the_first_link_fails_before_it_succeeds(self):
        self.link('-lA', '-lB')
        self.assertEqual(self.links(), 2)
        self.link('-lA', '-lB')
        self.assertEqual(self.links(), 3)
        self.library('B', b=thing(more=0, twice=7, b=20), c=thing(c=0))                      # compiled again
        done = self.link('-lA', '-lB')
        self.assertEqual(self.links(), 4)
        self.assertEqual((self.took()['_twice'], '_c' in self.took()), ((1, 'lib/libA.a(a.o)'), True))
        self.assertIn('both have _twice', done.stderr)

    def test_another_library_with_the_same_size_and_time(self):
        """as an archive that gives every file one time brings it with the next version"""
        os.utime(self.b, (1000, 1000))
        self.link('-lA', '-lB')
        self.library('B', b=thing(twice=2, b=21))
        os.utime(self.b, (1000, 1000))
        self.link('-lA', '-lB')
        self.assertEqual(self.took()['_b'], (21, 'lib/libB.a(b.o)'))

    def test_a_library_that_is_loaded_in_any_case(self):
        self.assertIn("The program has the first one, as with Apple's linker. If ", self.link('-force_load', self.b, '-lA').stderr)
        self.assertEqual(self.took()['_twice'], (2, 'lib/libB.a(b.o)'))
        self.link('-lA', '-force_load', self.b)
        self.assertEqual(self.took()['_twice'], (1, 'lib/libA.a(a.o)'))
        self.assertIn('-force_load', self.said(self.lld)[-1])
        both = self.link('-force_load', self.a, '-force_load', self.b, code=1)                  # what was written down at the link before is no excuse
        self.assertIn('error: duplicate symbol: _twice', both.stderr)

    def test_two_members_of_one_library(self):
        self.library('Both', a=thing(twice=1, a=20), a_longer_name_than_sixteen=thing(twice=2, b=20))
        self.link('-lBoth')
        self.assertEqual(self.took()['_twice'], (1, 'lib/libBoth.a(a.o)'))
        self.file('lib/libBoth.a', archive({'x.o': thing(twice=1, a=20)}) + archive({'x.o': thing(twice=2, b=20)})[8:])
        self.assertIn('libBoth.a(x.o) and libBoth.a(x.o)', self.link('-lBoth').stderr)
        self.assertEqual(self.took()['_twice'][0], 1)

    def test_errors_that_stay_errors(self):
        a, b = self.file('a.o', thing(twice=1)), self.file('b.o', thing(twice=2))
        self.library('Category', a=thing(categories=True, twice=1))
        self.library('Other', b=thing(categories=True, twice=2))
        self.library('One', a=thing(**{'OBJC_CLASS_$_One': 9, 'twice': 1}))
        self.library('Two', b=thing(**{'OBJC_CLASS_$_Two': 9, 'twice': 2}))
        self.library('Alike', x=thing(twice=1))
        self.file('lib/libAlike.a', archive({'x.o': thing(first=9)}) + archive({'x.o': thing(twice=1)})[8:])
        self.library('Swift', a=thing(section=b'__swift5_types', twice=1))
        self.library('Swift2', b=thing(section=b'__swift5_proto', twice=2))
        for words in (('-lA', '-lB', '--undefined'), (a, b), ('-lA', a, b), ('-force_load', self.a, '-force_load', self.b), ('-all_load', '-lA', '-lB'), ('-ObjC', '-lCategory', '-lOther'), ('-ObjC', '-lSwift', '-lSwift2'), ('-ObjC', '-lOne', '-lTwo'), ('-lAlike', '-lB'), (a, '-force_load', self.b)):
            with self.subTest(words=[str(word) for word in words]):
                before = self.links()
                self.assertIn('error: duplicate symbol: _twice', self.link(*words, code=1).stderr)
                self.assertEqual(self.links(), before + 1)
        self.assertIn('error: duplicate symbol', self.link('-lA', '-lB', strip=False, code=1).stderr)
        self.assertNotIn('--dead-strip-duplicates', self.said(self.lld)[-1])
        self.link('-lCategory', '-lOther')                                                  # without -ObjC they wait to be asked for
        self.link('-lSwift', '-lSwift2')
        self.link('-lOne', '-lTwo')

    def test_what_would_take_another_name_with_it_stays_an_error(self):
        for name, other in (('a class', {'OBJC_CLASS_$_Twice': 2, 'twice': 1}), ('a second name for the same place', {'twice': 2, 'own': 2}), ('an entry inside', {'twice': 2, 'own': (6, ALTERNATIVE)}),
                            ('is one itself', {'L_whole': 0, 'twice': (2, ALTERNATIVE)}), ('not divided', {'flags': 0, 'twice': 2})):
            with self.subTest(name):
                self.library('A', a=thing(**{'twice': 1, 'OBJC_CLASS_$_Twice': 9}))
                self.library('B', b=thing(**other))
                self.assertIn('error: duplicate symbol: _twice', self.link('-lA', '-lB', code=1).stderr)
        self.library('B', b=thing(L_begin=2, twice=2, own=(9, 0), inner=(12, ALTERNATIVE)))       # a label of the object's own, and an entry inside another function
        self.link('-lA', '-lB')

    def test_all_names_of_two_objects_at_once(self):
        names = {'n%d' % k: k for k in range(30)}
        self.library('A', a=thing(**names))
        self.library('B', b=thing(**names, b=50), c=thing(n3=9, c=50))
        done = self.link('-lA', '-lB')
        warning, = [line for line in done.stderr.splitlines() if 'both have' in line]
        self.assertRegex(warning, r'libA\.a and libB\.a both have _n\d+ and 30 more\.')
        self.assertEqual({file for _, file in self.took().values()}, {'main.o', 'lib/libA.a(a.o)', 'lib/libB.a(b.o)', 'lib/libB.a(c.o)'})
        self.assertEqual(self.links(), 3)                                                   # lld names twenty at a time

    def test_two_copies_of_a_large_library(self):
        self.library('A', **{'a%d' % k: thing(**{'n%d' % k: 1}) for k in range(700)})
        self.library('B', **{'b%d' % k: thing(**{'n%d' % k: 2, 'own%d' % k: 20}) for k in range(700)})
        done = self.link('-lA', '-lB')
        self.assertEqual(self.links(), 3)
        self.assertEqual({value for name, (value, _) in self.took().items() if name.startswith('_n')}, {1})
        self.assertEqual(done.stderr.count('both have'), 1)

    def test_an_object_a_framework_and_a_library_that_an_object_asks_for(self):
        one = self.file('one.o', thing(twice=3, one=20))
        self.link('-lA', one)
        self.assertEqual(self.took()['_twice'], (1, 'lib/libA.a(a.o)'))
        listed = self.file('App.LinkFileList', '%s\n' % one)
        self.link('-lA', '-filelist', listed)
        self.assertEqual((self.took()['_twice'], '_one' in self.took()), ((1, 'lib/libA.a(a.o)'), True))
        self.assertEqual(listed.read_text(), '%s\n' % one)
        self.file('lib/Kit.framework/Kit', universal(archive({'k.o': thing(twice=4, k=20)})))
        self.link('-lA', '-F', self.dir / 'lib', '-framework', 'Kit')
        self.assertEqual((self.took()['_twice'], '_k' in self.took()), ((1, 'lib/libA.a(a.o)'), True))
        self.link('--asked=%s' % self.a, '-lB')
        self.assertEqual(self.took()['_twice'], (2, 'lib/libB.a(b.o)'))

    def test_one_of_the_two_is_not_loaded_any_more(self):
        self.link('-lA', '-lB')
        self.library('A', unused=thing(twice=1, a=20), a=thing(other=0))
        self.library('A', a=thing(other=0))
        done = self.link('-lA', '-lB')
        self.assertEqual(self.took()['_twice'], (2, 'lib/libB.a(b.o)'))                      # and not weak
        self.assertNotIn('both have', done.stderr)
        self.library('A', a=thing(twice=1, a=20))
        self.link('-lA', '-lB')
        self.link('-lB')
        self.assertEqual(self.took()['_twice'], (2, 'lib/libB.a(b.o)'))
        self.assertEqual([one.name for one in self.dir.glob('*same-names.json')], [])
        self.link('-lB')
        self.assertNotIn('same-names', ' '.join(self.said(self.lld)[-1]))                     # nor is an old copy found by its name

    def test_an_object_that_is_not_in_the_link_any_more(self):
        one = self.file('one.o', thing(twice=3, one=20))
        self.link(one, '-lA')
        self.assertEqual(self.took()['_twice'], (3, 'one.o'))
        done = self.link('-lA')                                                             # the object is still there, but nobody names it
        self.assertEqual(self.took()['_twice'], (1, 'lib/libA.a(a.o)'))
        self.assertNotIn('both have', done.stderr)

    def test_a_definition_that_is_weak_already(self):
        """Of a weak and a strong definition every linker takes the strong one, wherever it stands."""
        self.library('A', a=thing(twice=1, inline=(5, WEAK)))
        self.library('B', b=thing(twice=2, inline=6))
        done = self.link('-lA', '-lB')
        self.assertEqual((self.took()['_twice'], self.took()['_inline']), ((1, 'lib/libA.a(a.o)'), (6, 'lib/libB.a(b.o)')))
        self.assertIn('both have _twice.', done.stderr)

    def test_a_link_without_such_names_is_as_it_was(self):
        self.link('-lA')
        self.assertEqual(self.links(), 1)
        self.assertEqual([word for word in self.said(self.lld)[0] if word.startswith('--')], ['--dead-strip-duplicates'])
        self.assertEqual([one.name for one in self.dir.iterdir() if 'same' in one.name], [])

    def test_the_build_is_told_of_the_libraries_and_not_of_the_copies(self):
        self.link('-lA', '-lB')
        entries = (self.dir / 'info').read_bytes().split(b'\0')
        self.assertIn(b'\x10' + str(self.b).encode(), entries)
        self.assertNotIn(b'same-names', b''.join(entries))
        self.assertIn(b'\x11' + str(self.dir / 'lib/libNo.a').encode(), entries)

    def test_why_load_of_the_command_is_answered(self):
        self.assertIn('_name forced load of %s(b.o)' % self.b, self.link('-lA', '-lB', '-why_load').stdout)

    def test_a_record_that_cannot_be_read_is_none(self):
        self.file('info.same-names.json', '{"pairs": 7')
        self.link('-lA', '-lB')
        self.assertEqual(self.took()['_twice'][0], 1)
        self.assertEqual(len(json.loads((self.dir / 'info.same-names.json').read_text())['pairs']), 1)


@unittest.skipUnless((KIT / 'llvm23/bin/ld64.lld').exists(), 'BKIT_PREFIX names no kit')
class WithTheLinkerItself(support.Case):
    def setUp(self):
        super().setUp()
        self.tools = self.kit()                             # the scripts of this checkout with the compilers of the kit
        for part in ('swift', 'llvm18', 'llvm23'):
            (self.tools / part).symlink_to(KIT / part)
        for name, text in {'main': 'int first(void), second(void); int entry(void) { return first() + second(); }',
                           'a': 'int also = 5; int twice(void) { return 111; } int first(void) { return twice() + also; }',
                           'b': 'int also = 6; int twice(void) { return 222; } int second(void) { return twice() + also; }'}.items():
            self.run_tool(KIT / 'swift/usr/bin/clang', '-target', 'arm64-apple-ios15.0-simulator', '-g', '-c', self.file(name + '.c', text), '-o', self.dir / (name + '.o'))
        for library, members in (('A', 'a'), ('B', 'b'), ('Both', 'ab')):
            self.run_tool(KIT / 'swift/usr/bin/llvm-ar', 'rcs', self.dir / ('lib%s.a' % library), *(self.dir / (one + '.o') for one in members))

    def link(self, *words, code=0):
        return self.run_tool(self.tools / 'swb/bin/ld64', '-arch', 'arm64', '-platform_version', 'ios-simulator', '15.0', '27.3', '-dylib', '-exported_symbol', '_entry', '-L', self.dir, self.dir / 'main.o',
                             *words, '-o', self.dir / 'out', code=code, env={'XDG_CACHE_HOME': str(self.dir / 'cache')})

    def number(self):
        """What the program's function twice() returns"""
        code = self.run_tool(KIT / 'llvm18/bin/llvm-objdump', '--macho', '-d', '--no-show-raw-insn', self.dir / 'out').stdout
        return code.partition('\n_twice:\n')[2].splitlines()[0].split('#')[1]

    def test_the_first_stays(self):
        a, b = self.dir / 'libA.a', self.dir / 'libB.a'
        for words, stays in ((('-lA', '-lB'), 111), (('-lB', '-lA'), 222), (('-force_load', b, '-lA'), 222), (('-lA', '-force_load', b), 111), (('-lBoth',), 111)):
            with self.subTest([str(word) for word in words]):
                done = self.link('-dead_strip', *words)
                self.assertEqual(self.number(), hex(stays))
                self.assertRegex(done.stderr, r'both have _\w+ and 1 more\.')
        for words in (('-lA', '-lB'), ('-dead_strip', '-force_load', a, '-force_load', b)):
            self.assertIn('error: duplicate symbol: _twice', self.link(*words, code=1).stderr)
        names = subprocess.run([KIT / 'llvm18/bin/llvm-nm', '-m', self.dir / 'out'], capture_output=True, text=True).stdout
        self.assertNotIn(' weak ', names)


if __name__ == '__main__':
    unittest.main()
