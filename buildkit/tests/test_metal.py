"""Metal shaders: which functions a library has, which it lacks and why, and the newer ways to write an entry point (swb/metal, metal/)."""
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

import support

LIBRARY, FORMS, FRONT = support.load('swb/metal/library.py', 'library'), support.load('swb/metal/forms.py', 'forms'), support.load('swb/metal/front.py', 'metal_front')
LEFT = support.load('swb/left_out.py', 'left_out')
HEAD = '#include <metal_stdlib>\nusing namespace metal;\n'
CODE = b'BC\xc0\xde'
NEEDS = ('clang-19', 'clang++-19', 'llvm-config-19', 'llvm-dis-19', 'patch')


class Libraries(support.Case):
    def test_what_goes_in_comes_out(self):
        entries = [('corner', 0, CODE + b'0'), ('ink', 1, CODE + b'1'), ('fill', 2, CODE + b'22')]
        data = LIBRARY.container(entries)
        self.assertEqual(LIBRARY.functions(data), entries)
        self.assertEqual(struct.unpack_from('<Q', data, 16)[0], len(data))
        for wrong in (b'', b'MTLB', b'MTLB' + bytes(84), data[:-3]):
            with self.subTest(len(wrong)), self.assertRaises(ValueError):
                LIBRARY.functions(wrong)

    def test_a_library_says_what_it_lacks(self):
        empty = LIBRARY.container([])
        why = {**{'f_%04d' % i: 'no bfloat' for i in range(9000)}, 'warm': 'an effect'}
        data = LIBRARY.with_missing(empty, why)
        self.assertEqual((LIBRARY.missing(data), LIBRARY.missing(empty), LIBRARY.functions(data)), (why, {}, []))
        self.assertEqual(struct.unpack_from('<Q', data, 16)[0], len(data), 'the head names the length of the whole file')
        self.assertEqual(LIBRARY.in_words(why, (), 'A.app/a.metallib'), ['A.app/a.metallib does not have f_0000 and 8999 more functions: no bfloat', 'A.app/a.metallib does not have warm: an effect'])
        self.assertEqual(LIBRARY.in_words({'warm': 'why'}, {'warm'}), ['the phone cannot run warm of the library: why'])
        self.assertEqual(LIBRARY.in_words({'a\x1b[31mb': 'why'}), ['the library does not have a[31mb: why'], 'names come out of sources, and a terminal obeys')

    def test_two_objects_become_one_library(self):
        def one(name, missing=()):
            return LIBRARY.make_object([('kernel', name)] if name else [], CODE, LIBRARY.container([(name, 2, CODE)]) if name else b'', [], False, dict(missing))
        with self.assertRaisesRegex(FRONT.Stop, 'a.air and b.air both have a function fill'):
            FRONT.link([one('fill'), one('fill')], ['a.air', 'b.air'])
        with self.assertRaisesRegex(FRONT.Stop, 'both have a function fill'):
            FRONT.link([one('fill'), one('', {'fill': 'no bfloat'})], ['a.air', 'b.air'])
        data = FRONT.link([one('', {'warm': 'x'}), one('', {'wave': 'y'})], ['a.air', 'b.air'])
        self.assertEqual((LIBRARY.functions(data), LIBRARY.missing(data)), ([], {'warm': 'x', 'wave': 'y'}))


class Said(support.Case):
    def test_every_build_says_it_and_not_only_the_first(self):
        there, folder = self.file('A.app/default.metallib', 'x'), self.dir / 'left'
        with unittest.mock.patch.dict(os.environ, FL_LEFT_OUT=str(folder)):
            LEFT.say(there, ['one', 'two'])
            LEFT.say(self.dir / 'gone', ['three'])
            for _ in 1, 2:
                self.assertEqual(LEFT.told(folder), ['one', 'two'], 'a file that is not there any more has nothing to say')
            LEFT.say(there, [])
            self.assertEqual(LEFT.told(folder), [])
        self.assertEqual(LEFT.told(self.dir / 'never'), [])
        self.assertEqual(LEFT.short('/x/Products/Debug/Shop.app/PlugIns/W.appex/default.metallib'), 'Shop.app/PlugIns/W.appex/default.metallib')
        self.assertEqual(LEFT.short('/x/default.metallib'), 'default.metallib')


class Commands(support.Case):
    def command(self, *words, tool='metal'):
        return FRONT.Command(tool, list(words))

    def test_what_the_engine_gives(self):
        one = self.command('-c', '-target', 'air64-apple-ios17.0-simulator', '-Iinclude', '-DVALUE=2', '-MMD', '-MT', 'dependencies', '-MF', 'a.dat', '-serialize-diagnostics', 'a.dia', '-gline-tables-only',
                           '-frecord-sources', '-std=ios-metal2.4', '-fmetal-math-mode=fast', '-fmetal-math-fp32-functions=precise', '-Werror', '-index-store-path', 'x', '-fmodules=none', '-isysroot', '/sdk', 'a.metal', '-o', 'a.air')
        self.assertEqual((one.inputs, one.preprocessor, one.version, one.math, one.precise, one.warnings, one.diagnostics, one.sdk), (['a.metal'], ['-Iinclude', '-DVALUE=2'], '240', 'fast', 'precise', ['-Werror'], 'a.dia', '/sdk'))
        self.assertEqual(one.dependencies, ['-MMD', '-MT', 'dependencies', '-MF', 'a.dat'])

    def test_each_ios_has_its_language(self):
        for system, version in (('9.0', '110'), ('15.0', '240'), ('16.4', '300'), ('17.0', '310'), ('18.0', '320'), ('26.0', '400'), ('27.1', '410')):
            with self.subTest(system):
                self.assertEqual(self.command('-target', 'air64-apple-ios%s-simulator' % system, '-c', 'a.metal', '-o', 'a').version, version)

    def test_words_it_does_not_know_stop(self):
        for words, says in ((['-not-an-option'], '-not-an-option'), (['-std=metal9.0'], 'metal9.0'), (['-std=macos-metal2.4'], 'macos'), (['-target', 'air64-apple-macos15.0'], 'simulator only'), (['-MF'], 'needs a value'),
                            (['-Wnot-a-warning', '-Werror'], '-Wnot-a-warning'), (['b.metal'], 'one source file'), (['x.metallib'], 'finished library')):
            with self.subTest(words), self.assertRaisesRegex(FRONT.Stop, says):
                self.command('-c' if 'x.metallib' not in words else '-O2', 'a.metal', '-o', 'a.air', *words)
        with self.assertRaisesRegex(FRONT.Stop, 'takes what `metal -c` made'):
            self.command('a.metal', '-o', 'a.metallib', tool='metallib')
        self.assertEqual(self.command('-c', 'a.metal', '-o', 'a', '-Wsome-new-warning').warnings, [])

    def test_words_that_lie_in_a_file(self):
        more = self.file('more', "-DA='two words'\n-c")
        self.assertEqual(self.command('@%s' % more, 'a.metal', '-o', 'a').preprocessor, ['-DA=two words'])
        self.file('self', '@%s' % (self.dir / 'self'))
        with self.assertRaisesRegex(FRONT.Stop, 'reads itself'):
            self.command('@%s' % (self.dir / 'self'))

    def test_a_kit_without_the_part_says_what_to_do(self):
        tools = self.kit() / 'swb/bin'
        for tool in 'metal', 'metallib':
            said = self.run_tool(tools / tool, '-c', 'a.metal', '-o', 'a.air', code=1, env={'FL_METAL': ''}).stderr
            self.assertEqual(said, 'a.metal:1:1: error: Metal shaders need a part that this kit does not have: run buildkit/toolchain/setup.sh again\n')


class Names(support.Case):
    def test_effects_and_core_image(self):
        source = '[[ stitchable ]] half4 warm(float2 p, half4 c) { return c; }\n[[stitchable]]\nfloat2\nwave(float2 p) { return p; }\n// [[stitchable]] half4 old(float2 p);\nfloat2 helper(float2 p) { return p; }\n'
        self.assertEqual(FRONT.functions_not_made(source, False), {'warm': FRONT.STITCHABLE, 'wave': FRONT.STITCHABLE})
        source = '''extern "C" float4 one(coreimage::sample_t s) { if (s.r > 0) { return s; } return s; }
static float helper(float x) { return x; }
extern "C" { namespace coreimage {
    float4 two(sampler from, float t) { if (t > 1) { t = 1; } return from.sample(from.coord()); }
    float2 three(destination d) { for (int i = 0; i < 2; i++) { helper(i); } return d.coord(); }
}}
float4 four(float x) { return x; }
'''
        self.assertEqual(FRONT.functions_not_made(source, True), dict.fromkeys(('one', 'two', 'three'), FRONT.CORE_IMAGE))
        self.assertEqual(FRONT.functions_not_made(source, False), {})

    def test_an_entry_point_however_it_is_written(self):
        rest = '(device T* p [[buffer(0)]]) { p[0] = 1; }\n'
        for head, name in (('kernel void a', 'a'), ('[[kernel, max_total_threads_per_threadgroup(64)]] void a', 'a'), ('kernel [[max_total_threads_per_threadgroup(64)]] void a', 'a'), ('[[host_name("x")]] kernel void a', 'x'),
                           ('template [[kernel, host_name("x")]] void many<T>', 'x'), ('# 7 "kernel.metal"\n[[host_name(\n"x"\n"y")]] [[kernel]] void a', 'xy'), ('[[visible]] float a', 'a'),
                           ('[[intersection(bounding_box)]] bool a', 'a'), ('[[mesh]] void a', 'a'), ('fragment [[early_fragment_tests]] float4 a', 'a'), ('fragment typename Id<vec<float, 4>>::type a', 'a')):
            with self.subTest(head):
                self.assertEqual(FRONT.entry_points('struct S { T v; };\n' + head + rest), [name])
        for text in ('kernel void a(device T* p [[buffer(0)]]);', 'float f(float4 vertex) { if (vertex.x > 0) { return 1; } return 0; }', 'template <typename T> [[kernel]] void a(device T* p [[buffer(0)]]) { }',
                     'struct [[object]] Payload;', 'float helper(device T* p [[buffer(object)]]) { return 1; }'):
            with self.subTest(text):
                self.assertEqual(FRONT.entry_points(text), [])
        self.assertEqual(FRONT.entry_points('template [[kernel]] void many<float, 2>(device float* p [[buffer(0)]]);\ntemplate [[kernel]] decltype(many<half, 2>) many<half, 2>;\n'), ['many'])


def older(text, make=True):
    said, left = FORMS.older(text, FRONT.without_lines(text), lambda what: bool(re.search(r'\b(?:%s)\b' % FORMS.NARROW, what)), make)
    return said, [name for name, _ in left]


class Forms(support.Case):
    ONE = 'template <typename T, int N = 2> [[kernel]] void a(device T* p [[buffer(N)]], constant vec<T, N>& q, uint [[threads_per_grid]]) { T kernel = 1; }\n'

    def same(self, text, want, left=()):
        said, out = older(text)
        plain = ' '.join(re.sub(r'\[\[(?:kernel|vertex|fragment|host_name.*?)\]\]', '', said).split())
        self.assertEqual(plain.replace(' ;', ';'), ' '.join(want.split()).replace(' ;', ';'))
        self.assertEqual((out, said.count('\n')), (list(left), text.count('\n')), 'every line stays on its line')

    def test_a_function(self):
        self.same('[[kernel]] void a(device T* p [[buffer(0)]]) { b(); }', 'kernel void a(device T* p [[buffer(0)]]) { b(); }')
        self.same('[[early_fragment_tests]] [[fragment]]\nfloat4 a() { }', '[[early_fragment_tests]] fragment float4 a() { }')
        self.same('[[host_name("b" "2")]] kernel void a() { }', 'kernel void b2() { }')
        self.same('kernel void a(device T*);\nkernel void a(device T* p) { }', 'void a(device T*); kernel void a(device T* p) { }')
        for text in ('kernel void a(device T* p [[buffer(0)]]) { }', 'struct Vertex { float4 vertex; };\nfloat f(float4 vertex) { return vertex.x; }', 'namespace n { kernel void a() { } }', 'template <typename T> T f(T kernel) { return kernel; }\ntemplate float f<float>(float);'):
            with self.subTest(text):
                self.assertEqual(older(text), (text, []))

    def test_an_instance_of_a_template(self):
        plain = self.ONE.replace('[[kernel]]', '')
        made = 'device float* p [[buffer(2)]], constant float2& q, uint fl_2 [[threads_per_grid]]'
        for text in ('template [[host_name("b")]] [[kernel]] decltype(a<float>) a<float>;', 'template [[host_name("b")]]\n[[kernel]] decltype(a<float>)\na<float>;'):
            with self.subTest(text):
                self.same(self.ONE + text, plain + 'kernel void b(%s) { return a<float>(p, q, fl_2); };' % made)
        self.same(self.ONE + 'template [[kernel]] decltype(a<int, 3>) a<int, 3>;', plain + 'kernel void a(device int* p [[buffer(3)]], constant int3& q, uint fl_2 [[threads_per_grid]]) { return a<int, 3>(p, q, fl_2); };')
        one = 'template <typename T> kernel void a(device T* p [[buffer(0)]], uint i) { }\n'
        self.same(one + 'template [[host_name("b")]] kernel void a(device int *, uint);', one.replace('kernel ', '') + 'kernel void b(device int * p [[buffer(0)]], uint i) { return a<>(p, i); };')

    def test_an_instance_over_sixteen_bits_is_left_out(self):
        self.same(self.ONE + 'template [[host_name("b")]] [[kernel]] decltype(a<half>) a<half>;', self.ONE.replace('[[kernel]]', '') + ';', ['b'])

    def test_what_is_not_made_is_taken_out_and_named(self):
        pack = 'template <typename... T> [[kernel]] void a(device float* p) { }\n'
        for text, name in ((pack + 'template [[host_name("b")]] [[kernel]] void a<int>(device float*);', 'b'), ('template [[host_name("b")]] kernel void none(device int*);', 'b'), ('[[visible]] float b(float x) { return x; }', 'b'),
                           (self.ONE + 'template [[host_name("b c")]] [[kernel]] decltype(a<float>) a<float>;', 'b c'), ('namespace n { [[kernel]] void b() { } }', 'b')):
            with self.subTest(text):
                said, left = older(text)
                self.assertNotRegex(re.sub(r'\[\[.*?\]\]', '', said), r'template\s+\w|kernel void (?!a\(\))|vertex')
                self.assertEqual((left, FRONT.entry_points(text)), ([], [name]))


class Part(support.Case):
    """The compiler itself, made by metal/build.sh of this checkout"""
    @classmethod
    def setUpClass(cls):
        missing = [one for one in NEEDS if shutil.which(one) is None]
        if missing:
            raise unittest.SkipTest('needs ' + ', '.join(missing))
        if not os.environ.get('FL_METAL') and not Path(subprocess.check_output(['llvm-config-19', '--includedir'], text=True).strip(), 'llvm/IR/Module.h').is_file():
            raise unittest.SkipTest('the headers of LLVM 19 are not here (llvm-19-dev)')
        cls.part = Path(os.environ.get('FL_METAL') or tempfile.mkdtemp(prefix='buildkit-metal-') + '/metal')
        if not os.environ.get('FL_METAL'):
            cls.addClassCleanup(shutil.rmtree, cls.part.parent, ignore_errors=True)
            done = subprocess.run([str(support.ROOT / 'metal/build.sh'), str(cls.part), '--no-translator'], capture_output=True, text=True)
            if done.returncode:
                raise AssertionError(done.stderr[-3000:])

    def metal(self, text, *words, name='a', code=0):
        source, out = self.file(name + '.metal', HEAD + text), self.dir / (name + '.air')
        done = self.run_tool(support.ROOT / 'swb/metal/front.py', '-target', 'air64-apple-ios17.0-simulator', '-c', source, '-o', out, *words, code=code, env={'FL_METAL': str(self.part)})
        return done.stderr if code else LIBRARY.read_object(out.read_bytes())

    def words(self, one):
        """The code of an object in LLVM's words, without the file's name"""
        done = subprocess.run(['llvm-dis-19', '-'], input=one['code'], capture_output=True, check=True)
        return re.sub(r'(?m)^(source_filename|; ModuleID).*\n', '', done.stdout.decode())

    def test_from_a_source_to_a_library(self):
        self.metal('kernel void fill(device float *p [[buffer(0)]], uint i [[thread_position_in_grid]]) { p[i] = 1; }\n[[stitchable]] half4 odd(float2 p, half4 c, texture3d<half> t) { return c; }\n')
        self.metal('struct Corner { float4 at [[position]]; };\nvertex Corner corner(uint i [[vertex_id]]) { Corner c; c.at = float4(i); return c; }\nfragment half4 ink(Corner in [[stage_in]]) { return half4(1); }\n', name='b')
        left = self.dir / 'left'
        for _ in 1, 2:
            done = self.run_tool(self.link('metallib'), self.dir / 'a.air', self.dir / 'b.air', '-o', self.dir / 'A.app/default.metallib', env={'FL_METAL': str(self.part), 'FL_LEFT_OUT': str(left)})
            self.assertNotIn('warning', done.stderr)
        data = (self.dir / 'A.app/default.metallib').read_bytes()
        self.assertEqual([(name, kind) for name, kind, _ in LIBRARY.functions(data)], [('fill', 2), ('corner', 0), ('ink', 1)])
        said, = LEFT.told(left)
        self.assertRegex(said, r'^Metal: A.app/default.metallib does not have odd: ')

    def link(self, name):
        path = self.dir / name
        if not path.is_symlink():
            path.symlink_to(support.ROOT / 'swb/metal/front.py')
        return path

    def test_a_mistake_stops_with_its_place(self):
        said = self.metal('\nkernel void a(device float *p [[buffer(0)]]) { p[0] = nothing; }\n', code=1)
        self.assertRegex(said, r"a\.metal:4:\d+: error: use of undeclared identifier 'nothing'")
        self.assertFalse((self.dir / 'a.air').exists())

    def test_what_is_not_made_is_named_and_the_rest_is_there(self):
        why = {'bfloat': FRONT.BFLOAT, 'rotate': FRONT.WHOLE}
        for text in ('kernel void a(device bfloat *p [[buffer(0)]]) { p[0] += 1; }\nkernel void b(device float *p [[buffer(0)]]) { p[0] = 1; }\n', 'kernel void a(device ushort *p [[buffer(0)]]) { p[0] = rotate(p[0], ushort(3)); }\n'):
            with self.subTest(text):
                one = self.metal(text)
                self.assertEqual((one['entries'], set(one['missing'].values())), ([], {next(reason for word, reason in why.items() if word in text)}))
        one = self.metal('constant bool on [[function_constant(0)]];\nkernel void plain(device float* p [[buffer(0)]]) { p[0] = 1; }\n[[kernel]] void optional(device float* p [[buffer(0), function_constant(on)]]) { }\n')
        self.assertEqual(([name for _, name in one['entries']], one['missing']), (['plain'], {'optional': FRONT.UNREAD}))

    def test_an_instance_over_bfloat_takes_no_other_with_it(self):
        text = ('template <typename T> [[kernel]] void twice(device T* p [[buffer(0)]], uint i [[thread_position_in_grid]]) { p[i] = p[i] + p[i]; }\n'
                '#define EACH(T) template [[host_name("twice_" #T)]] [[kernel]] decltype(twice<T>) twice<T>;\nEACH(float) EACH(int) EACH(half) EACH(bfloat)\n')
        one = self.metal(text)
        self.assertEqual(([name for _, name in one['entries']], one['missing']), (['twice_float', 'twice_int'], {'twice_half': FRONT.NARROW, 'twice_bfloat': FRONT.BFLOAT}))
        one = self.metal(text + 'float whole(bfloat x) { return float(x); }\n')
        self.assertEqual((one['entries'], set(one['missing'].values())), ([], {FRONT.BFLOAT}), 'no other type stands in for it')

    def test_an_instance_that_is_not_made_takes_no_other_with_it(self):
        text = ('struct Add { template <typename T> T operator()(T x, T y) { return x + y; } };\nstruct Odd { template <typename T> T operator()(T x, T y) { return nothing(x, y); } float nothing(float x, float y) { return y; } };\n'
                'template <typename T, typename Op> [[kernel]] void both(device T* a [[buffer(0)]], uint i [[thread_position_in_grid]]) { a[i] = Op()(a[i], a[0]); }\n'
                '#define EACH(op, T) template [[host_name("both_" #op "_" #T)]] [[kernel]] decltype(both<T, op>) both<T, op>;\n'
                '#define ALL(op) EACH(op, int) EACH(op, float) EACH(op, long) EACH(op, half)\nALL(Add) ALL(Odd)\nkernel void plain(device float *a [[buffer(0)]]) { a[0] = 1; }\n')
        one = self.metal(text.replace('float nothing(float x, float y) { return y; }', 'int nothing(device int *x) { return 0; }'))
        self.assertEqual({name for _, name in one['entries']}, {'both_Add_int', 'both_Add_float', 'both_Add_long', 'plain'})
        self.assertEqual({name: why.partition(':')[0] for name, why in one['missing'].items()},
                         {**{'both_%s_half' % op: FRONT.NARROW for op in ('Add', 'Odd')}, **{'both_Odd_' + t: FRONT.NOT_MADE.partition(':')[0] for t in ('int', 'float', 'long')}})
        self.assertRegex(one['missing']['both_Odd_long'], 'does not make it: too many arguments')
        self.assertEqual(len(self.metal(text)['entries']), 7, 'as it is written, all but those over half are made')

    def test_a_mistake_beside_an_instance_is_told_with_its_place(self):
        text = ('template <typename T> [[kernel]] void twice(device T* p [[buffer(0)]], uint i [[thread_position_in_grid]]) { p[i] = p[i] + p[i]; }\ntemplate [[host_name("whole")]] [[kernel]] decltype(twice<int>) twice<int>;\n'
                'kernel void wrong(device float *a [[buffer(0)]]) { a[0] = nowhere; }\n')
        self.assertRegex(self.metal(text, code=1), r"a\.metal:\d+:\d+: error: use of undeclared identifier 'nowhere'")
        one = self.metal(text + 'template [[host_name("half")]] [[kernel]] decltype(twice<half>) twice<half>;\n')          # here it can be this compiler's own: half is float for it
        self.assertEqual(one['entries'], [])
        self.assertRegex(one['missing']['wrong'], r"^this compiler does not make it: a\.metal, line \d+: use of undeclared identifier 'nowhere'$")

    def test_what_this_compiler_lacks_takes_only_its_function(self):
        """The source is right, and so the build goes on. A name that Metal does not have stays a mistake."""
        fine = 'kernel void fine(device float *p [[buffer(0)]]) { p[0] = 1; }\n'
        text = (fine + 'kernel void counts(device uint *p [[buffer(0)]],\n    threadgroup atomic_uint *t [[threadgroup(0)]])\n{\n    p[0] = 1;\n    atomic_store_explicit(t, 0u, memory_order_relaxed);\n}\n'
                'fragment float4 edge(float4 at [[position]], uint id [[primitive_id]]) { return id; }\nkernel void both(device float *p [[buffer(0)]]) { p[0] = quad_sum(p[1]); }\n'
                'kernel void depths(depth2d<float> t [[texture(0)]], device float *p [[buffer(0)]]) { constexpr sampler s; p[0] = t.sample(s, float2(0)); }\n')
        one = self.metal(text); lines = {name: text[:text.index(name + '(')].count('\n') + 1 + HEAD.count('\n') for name in ('counts', 'both', 'depths')}
        self.assertEqual([name for _, name in one['entries']], ['fine'])
        self.assertEqual(one['missing'], {'counts': FRONT.LACKED % ('atomic_store_explicit of Metal with such arguments', 'a.metal, line %d' % (lines['counts'] + 4)), 'edge': FRONT.LACKED % ('[[primitive_id]]', 'a parameter of edge'),
                                          'both': FRONT.LACKED % ('quad_sum of Metal', 'a.metal, line %d' % lines['both']), 'depths': FRONT.LACKED % ('sample of metal::depth2d<float>', 'a.metal, line %d' % lines['depths'])})
        one = self.metal('float helper(float x) { return quad_max(x); }\n' + fine)
        self.assertEqual((one['entries'], list(one['missing'])), ([], ['fine']), 'in a function that others call')
        one = self.metal('#include <metal_raytracing>\nusing namespace raytracing;\nstruct Args { texture2d<float> t [[id(0)]]; };\nkernel void inside(constant Args &g [[buffer(0)]], device float *p [[buffer(1)]]) { p[0] = g.t.read(uint2(0)).x; }\n'
                         'kernel void traced(device float *p [[buffer(0)]]) { ray r; p[0] = r.max_distance; }\n' + fine)
        self.assertEqual(([name for _, name in one['entries']], sorted(one['missing'])), (['fine'], ['inside', 'traced']))
        self.assertRegex(self.metal(text + 'kernel void typo(device float *p [[buffer(0)]]) { p[0] = quad_summ(p[1]); }\n', code=1), r"a\.metal:\d+:\d+: error: use of undeclared identifier 'quad_summ'")

    def test_the_other_names_of_a_type_are_the_type(self):
        """The phone's translator reads int64_t as a vector of 64 and refuses it."""
        one = self.metal('typedef int64_t Count;\nkernel void a(device float *p [[buffer(0)]], constant int64_t *q [[buffer(1)]], constant size_t &n [[buffer(2)]], constant Count &c [[buffer(3)]], device uint64_t *u [[buffer(4)]], constant int8_t *s [[buffer(5)]]) { p[0] = q[n] + c + s[1] + abs(s[2]); u[0] = n; }\n')
        self.assertEqual(re.findall(r'!"air.arg_type_name", !"(\w+)"', self.words(one)), ['float', 'long', 'ulong', 'Count', 'ulong', 'char'])

    def test_a_newer_form_is_the_same_function(self):
        text = '[[kernel]] void filled(device float* p [[buffer(0)]], threadgroup float* t [[threadgroup(0)]], uint i [[thread_position_in_grid]]) { threadgroup float own[4]; own[i % 4] = 1; t[i] = own[0]; p[i] = t[i]; }\n'
        self.assertEqual(self.words(self.metal(text)), self.words(self.metal(text.replace('[[kernel]]', 'kernel'), name='b')))

    def test_a_record_with_a_method_is_copied_out_of_constant_memory(self):
        self.assertEqual(self.metal('struct Spring { float k; packed_float3 rest; float at(float t) const { return k * t; } };\nconstant Spring springs[2] = {{1, {0, 1, 2}}, {2, {3, 4, 5}}};\n'
                                    'kernel void a(device float *p [[buffer(0)]], uint i [[thread_position_in_grid]]) { Spring one = springs[i % 2]; p[i] = one.at(p[i]) + one.rest[1]; }\n')['missing'], {})

    def test_a_record_whose_method_compares(self):
        """`x > y` in a method closes no template."""
        one = self.metal('template <typename T> struct Largest { T operator()(T x, T y) { return x > y ? x : y; } bool less(T x, T y) { for (int i = 0; i < 2; ++i) { if (x < y) return true; } return false; } T kept; };\n'
                         'kernel void a(device float *p [[buffer(0)]], uint i [[thread_position_in_grid]]) { Largest<float> op; op.kept = 1; p[i] = op(p[i], op.kept); }\n')
        self.assertEqual((one['entries'], one['missing']), ([['kernel', 'a']], {}))

    def test_one_name_for_two_entry_points_is_the_sources_mistake(self):
        """The compiler takes one of two functions away when `half` and `float` are one type to it, but never an entry point."""
        said = self.metal('kernel void a(device float *p [[buffer(0)]]) { p[0] = 1; }\nkernel void b(device float *p [[buffer(0)]]) { p[0] = 1; }\nkernel void a(device float *p [[buffer(0)]]) { p[0] = 2; }\n', code=1)
        self.assertRegex(said, r"a\.metal:5:\d+: error: redefinition of 'a'")

    def test_a_loop_stays_a_loop(self):
        """The phone's translator has no llvm.vector.reduce.smax, which a vectorized loop ends in."""
        said = self.words(self.metal('kernel void a(device int *p [[buffer(0)]], uint i [[thread_position_in_grid]]) { int most = p[i]; for (int k = 0; k < 7; ++k) { int one = p[(i * 4 + k) % 64]; most = most > one ? most : one; } p[i] = most; }\n'))
        self.assertIn('smax', said)
        self.assertNotIn('vector.reduce', said)

    def test_whole_numbers(self):
        """The numbers are looked at where clang works them out: a constant that is wrong does not compile."""
        checks = [('rotate(0x80000001u, 1u)', '3u'), ('rotate(int(0x80000001u), 4)', '0x18'), ('rotate(5u, 32u)', '5u'), ('mulhi(0xffffffffu, 2u)', '1u'), ('mulhi(-3, 5)', '-1'), ('madhi(0x40000000, 8, 7)', '9'),
                  ('addsat(0xfffffff0u, 0x20u)', '0xffffffffu'), ('addsat(2147483647, 1)', '2147483647'), ('subsat(3u, 5u)', '0u'), ('subsat(-2147483647, 5)', '(-2147483647 - 1)'), ('madsat(65536u, 65536u, 1u)', '0xffffffffu'),
                  ('madsat(-65536, 65536, 1)', '(-2147483647 - 1)'), ('absdiff(-3, 5)', '8u'), ('absdiff(uint2(1, 9), uint2(4, 2)).y', '7u'), ('uint(isordered(float2(1), float2(2)).y)', '1u'), ('uint(isunordered(float3(1), float3(2)).z)', '0u'), ('mulhi(int3(1, -3, 5), int3(5)).y', '-1')]
        self.hold(checks)

    def test_whole_numbers_of_eight_bits_and_of_sixty_four(self):
        top, low = '(~0ul >> 1)', '(1ul << 63)'
        self.hold([('uint(addsat(uchar(200), uchar(100)))', '255'), ('int(addsat(char(100), char(100)))', '127'), ('int(subsat(char(-100), char(100)))', '-128'), ('uint(subsat(uchar(3), uchar(5)))', '0'), ('int(madsat(char(-100), char(3), char(5)))', '-128'),
                   ('uint(rotate(uchar(0x81), uchar(1)))', '3'), ('int(rotate(char(0x40), char(1)))', '-128'), ('uint(rotate(uchar(5), uchar(8)))', '5'), ('uint(mulhi(uchar(200), uchar(200)))', '156'), ('int(mulhi(char(-128), char(127)))', '-64'), ('uint(madhi(uchar(200), uchar(200), uchar(200)))', '100'),
                   ('uint(absdiff(char(-100), char(100)))', '200'), ('int(hadd(char(-3), char(0)))', '-2'), ('uint(rhadd(uchar(255), uchar(254)))', '255'), ('uint(addsat(uchar4(200), uchar4(1, 2, 3, 100)).w)', '255'), ('int(select(char2(1, 2), char2(3, 4), char2(1, 2) < char2(2, 1)).x)', '3'),
                   ('min(5l, -7l)', '-7l'), ('max(ulong2(1, 9), ulong2(4, 2)).y', '9ul'), ('clamp(-5l, 0l, 9l)', '0l'), ('abs(long3(1, -2, 3)).y', '2l'), ('rotate(1ul, 63ul)', low), ('rotate(5ul, 64ul)', '5ul'), ('median3(3l, 9l, 5l)', '5l'),
                   ('ulong(addsat(long(%s), 1l))' % top, top), ('ulong(addsat(long(%s), -1l))' % low, low), ('ulong(subsat(long(%s), 1l))' % low, low), ('addsat(~0ul, 2ul)', '~0ul'), ('subsat(1ul, 2ul)', '0ul'), ('addsat(-3l, 5l)', '2l'), ('absdiff(-3l, 5l)', '8ul'),
                   ('mulhi(~0ul, ~0ul)', '~0ul - 1'), ('mulhi(-3l, 5l)', '-1l'), ('mulhi(1ul << 40, 1ul << 40)', '1ul << 16'), ('madhi(1l << 40, 1l << 40, 7l)', '65543l'), ('hadd(-3l, 0l)', '-2l'), ('rhadd(~0ul, ~0ul - 1)', '~0ul'), ('select(long2(1, 2), long2(3, 4), long2(1, 2) < long2(2, 1)).x', '3l')])

    def test_what_asks_how_wide_a_number_is_needs_the_width(self):
        for call in ('clz(ushort(p[1]))', 'popcount(q[1])', 'reverse_bits(q[1])', 'ctz(short(p[1]))'):
            with self.subTest(call):
                one = self.metal('kernel void a(device uint *p [[buffer(0)]], device ushort *q [[buffer(1)]]) { p[0] = %s; }\n' % call)
                self.assertEqual((one['entries'], set(one['missing'].values())), ([], {FRONT.WHOLE}))

    def hold(self, checks, before=''):
        body = ''.join('  p[%d] = (%s) == (%s) ? 7u : 0u;\n' % (i, *one) for i, one in enumerate(checks))
        said = self.words(self.metal(before + 'kernel void a(device uint *p [[buffer(0)]]) {\n%s}\n' % body))
        self.assertEqual(len(re.findall(r'store (?:i32 7|<\d+ x i32> splat \(i32 7\)|<\d+ x i32> <(?:i32 7(?:, )?)+>)', said)), len(re.findall(r'\bstore\b', said)), said)
        self.assertIn('7', said)

    def test_true_is_one_in_every_lane(self):
        """The values are those that Metal's own compiler gives (the example's n_relational). clang alone has -1 for true in a vector."""
        first, second = 'constant float4 X = float4(1, 5, 3, 0);\n', 'constant float4 Y = float4(2, 2, 3, 1);\n'
        lanes = [('float4(X < Y)', (1, 0, 0, 1)), ('float4(!(X < Y))', (0, 1, 1, 0)), ('float4((X < Y) & (X > 0))', (1, 0, 0, 0)), ('float4((X < Y) && (X > 0))', (1, 0, 0, 0)), ('float4((X < Y) || (X > 2))', (1, 1, 1, 1)),
                 ('float4(int4(X) < int4(Y))', (1, 0, 0, 1)), ('float4(int4(X - 2) < 0)', (1, 0, 0, 1)), ('float4(int4(X < Y) * 3)', (3, 0, 0, 3)), ('float4(half4(X) < half4(Y))', (1, 0, 0, 1)), ('float4(char4(X) < char4(Y))', (1, 0, 0, 1)),
                 ('float4(-int4(X < Y))', (-1, 0, 0, -1)), ('float4(bool4(X < Y).wzyx)', (1, 0, 0, 1)), ('select(X, Y, X < Y)', (2, 5, 3, 1)), ('((X < Y) ? X : Y)', (1, 2, 3, 0)), ('(bool4(1, 0, 1, 0) ? X : Y)', (1, 2, 3, 1)),
                 ('float4(bool4(X))', (1, 1, 1, 0)), ('float4(bool4(X * 0.25))', (1, 1, 1, 0)), ('float4(bool4(int4(X) & 2))', (0, 0, 1, 0)), ('float4(bool4(2, 0, 1, 3))', (1, 0, 1, 1)), ('float4(bool4(X.xy, true, 7))', (1, 1, 1, 1)), ('float4(bool4(2))', (1, 1, 1, 1))]
        self.hold([('%s.%s' % (words, 'xyzw'[i]), '%d' % value) for words, values in lanes for i, value in enumerate(values)], first + second)

    def test_a_conversion_to_sixteen_bits_keeps_sixteen(self):
        lanes = [('int4(ushort4(uint4(X) + 65535u))', (0, 4, 2, 65535)), ('int4(short4(int4(X) + 32767))', (-32768, -32764, -32766, 32767)), ('int4(ushort(uint(X.y) * 20000u))', (34464,) * 4), ('int4(static_cast<short>(int(X.y) * 10000))', (-15536,) * 4),
                 ('int4(ushort4(X))', (1, 5, 3, 0)), ('int4(short4(-X))', (-1, -5, -3, 0)), ('int4(ushort4(70000, 1, 2, 65536))', (4464, 1, 2, 0)), ('int4(int2(1, 5), int2(short2(-1, 40000)))', (1, 5, -1, -25536))]
        self.hold([('%s.%s' % (words, 'xyzw'[i]), '%d' % value) for words, values in lanes for i, value in enumerate(values)], 'constant float4 X = float4(1, 5, 3, 0);\n')


if __name__ == '__main__':
    unittest.main()
