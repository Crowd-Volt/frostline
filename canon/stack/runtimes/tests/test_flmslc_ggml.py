"""pr_check unit tests for flmslc's ggml fixes (Findings 1-5 and A-D of PR #1982) and Iridium patch 0075.
Runs in pr_check without requiring clang-19, FLMSL_PLUGIN, or mslrun (check-pool runners do not install LLVM 19)."""
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
MSL = ROOT / 'runtime/indium-metal/msl'
PATCHES = ROOT / 'runtime/indium-metal/indium-patches'


def _load_flmslc():
    spec = importlib.util.spec_from_file_location('pr_check_flmslc', MSL / 'flmslc.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FlmslcGgmlUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = _load_flmslc()

    # Finding 1 + D: promote @llvm.global_ctors functions to section "air.static_init", refuse silent drops
    def test_promote_global_ctors_attaches_air_static_init_and_strips_ctors(self):
        ir = (
            '@llvm.global_ctors = appending global [1 x { i32, ptr, ptr }] '
            '[{ i32, ptr, ptr } { i32 65535, ptr @_GLOBAL__sub_I_rewritten.metal, ptr null }]\n'
            '@N = internal addrspace(2) global i32 0, align 4\n'
            'define internal void @_GLOBAL__sub_I_rewritten.metal() #0 !kernel_arg_addr_space !6 {\n'
            'entry:\n'
            '  store i32 16, ptr addrspace(2) @N, align 4\n'
            '  ret void\n'
            '}\n'
        )
        out = self.m.promote_global_ctors(ir)
        self.assertNotIn('@llvm.global_ctors', out)
        self.assertRegex(out, re.compile(r'^define internal void @_GLOBAL__sub_I_rewritten\.metal\(\) #0 section "air\.static_init"', re.M))

    def test_promote_global_ctors_refuses_silent_drop(self):
        bad_irs = [
            # Missing ctor definition
            '@llvm.global_ctors = appending global [1 x { i32, ptr, ptr }] [{ i32, ptr, ptr } { i32 65535, ptr @missing_ctor, ptr null }]\n',
            # Ctor already has a conflicting section
            (
                '@llvm.global_ctors = appending global [1 x { i32, ptr, ptr }] [{ i32, ptr, ptr } { i32 65535, ptr @c, ptr null }]\n'
                'define internal void @c() section "other" {\n  ret void\n}\n'
            ),
            # Unparseable ctor list count mismatch
            '@llvm.global_ctors = appending global [2 x { i32, ptr, ptr }] [{ i32, ptr, ptr } { i32 65535, ptr @c, ptr null }]\n',
            # Non-null comdat/data pointer
            (
                '@llvm.global_ctors = appending global [1 x { i32, ptr, ptr }] [{ i32, ptr, ptr } { i32 65535, ptr @c, ptr @comdat }]\n'
                'define internal void @c() {\n  ret void\n}\n'
            ),
        ]
        for ir in bad_irs:
            with self.subTest(ir=ir[:60]), self.assertRaises(self.m.CompileError):
                self.m.promote_global_ctors(ir)

    # Finding 2: half_storage skips .__f() on writes, keeps it on reads
    def test_half_storage_skips_f_on_writes(self):
        src = 'struct Block { half d; };\nvoid f(device Block *b, int i) { b[i].d = 1.5; b[i].d += 2.0; float x = b[i].d + 1.0; }\n'
        structs = self.m.find_structs(src)
        out = self.m.half_storage(src, structs)
        self.assertIn('b[i].d = 1.5;', out)
        self.assertIn('b[i].d += 2.0;', out)
        self.assertIn('b[i].d.__f() + 1.0', out)

    # Narrow type aliases are named, never expanded: the audit refuses them where they lay out memory
    def test_narrow_alias_names_follow_typedefs_using_and_chains(self):
        src = (
            'using a = half; typedef a b; typedef const half c; typedef half d, e[4]; using f = array<half, 4>;\n'
            'enum g : ushort { z }; typedef half (*fn)(int); typedef texture2d<half> tex; typedef float other;\n'
            'typedef struct { half x; } rec; typedef device const ::__msl::hstore1 *ptr; typedef void (call_t)(half);\n'
        )
        self.assertEqual(self.m.narrow_alias_names(self.m._mask_code(src)), {'a', 'b', 'c', 'd', 'e', 'f', 'g', 'fn', 'call_t'})

    def test_aliases_are_refused_in_memory_and_left_alone_elsewhere(self):
        for src in ('typedef half h; void k(device const h *p) {}', 'typedef half h; struct S { h a; };',
                    'using h = half4; void k(constant h w[2]) {}', 'typedef half h; template<class T=h> void f() {}'):
            with self.subTest(src=src), self.assertRaises(self.m.CompileError):
                self.m.refuse_unsupported_narrow(src, {})
        for src in ('typedef half h; void f() { int h = 7; int x = (h)+1; }', 'typedef half H; float H(float x) { return H(x); }',
                    'typedef half W; template<int W> int g() { return (W)-1; }',
                    'typedef half h; void f(thread h &x) { h y[4] = {x}; }'):
            with self.subTest(src=src):
                self.m.refuse_unsupported_narrow(src, {})

    def test_flmslc_has_no_narrow_alias_expansion(self):
        self.assertFalse(hasattr(self.m, 'narrow_aliases'))

    def test_half_matrices_get_metal_storage(self):
        src = 'struct S { half3x3 a; array<half4x4, 2> b; half2x4 c{}; };\nvoid k(constant half3x2 *p) { sizeof(half3x3); alignof(half4x2); }\n'
        out = self.m.narrow_sizes(self.m.half_pointers(self.m.half_storage(src, self.m.find_structs(src))))
        for text in ('__msl::hmat3x3 a;', 'array<::__msl::hmat4x4, 2> b;', '__msl::hmat2x4 c{};', '__msl::hmat3x2 *p',
                     '((size_t)24)', '((size_t)4)'):
            self.assertIn(text, out)

    def test_records_are_found_whatever_their_header_and_member_order(self):
        for src in ('struct S final { half a; };', 'struct [[maybe_unused]] S { half a; };',
                    'template<> struct S<float> { half a; };', 'struct S : B<int> { half a; };',
                    'struct S { void f() {} half a; };', 'struct S { S() : x{1} {} half a; };',
                    'struct S { half3x3 m{}; void f() { } half a; };', 'struct S { decltype(half(0)) a; };',
                    'struct S { template<class T = float> T f(T x) { return x; } half a; };',
                    'template<class T> struct depthParams { T a; }; void k(device depthParams<half> *p) {}',
                    'void k(constant half w[4]) {}'):
            with self.subTest(src=src), self.assertRaises(self.m.CompileError):
                self.m.refuse_unsupported_narrow(src, {})
        self.m.refuse_unsupported_narrow('struct S { half get() const { half a = 1; return a; } float b; };', {})

    # simd.h's 16-bit names are typedefs; the rewrites take them for their types only while nothing else declares them
    def test_simd_header_names_are_typedefs_the_rewrites_see_through(self):
        header = (MSL / 'stub-include/simd/simd.h').read_text()
        self.assertNotRegex(header, r'(?m)^\s*#\s*define\s+(?:vector|simd|matrix)_')
        names = self.m.simd16_names(header)
        self.assertEqual(len(names), 36)
        out = self.m.narrow_layouts(header + 'void f(device const simd::vector_half4 *p) { int n = sizeof(::simd::simd_ushort2); }', {})
        self.assertIn('device const ::__msl::hstore4 *p', out)
        self.assertIn('int n = ((size_t)4);', out)
        for quiet in ('// int vector_half4;\n', '/* struct vector_half4 {}; */\n', 'static_assert(1, "int vector_half4;");\n',
                      'void g() { auto v = vector_half4(1); thread vector_half4 &r = v; (void)sizeof(vector_half4); }\n',
                      'void g(float4 x) { return static_cast<vector_half4>(x); }\n'):
            with self.subTest(quiet=quiet):
                self.assertIn('vector_half4', self.m.simd16_names(header + quiet))
        for declared in ('struct vector_half4 { int a; };', 'namespace N { using vector_half4 = int4; }',
                         'void f() { { typedef int vector_half4; } }', 'template<class vector_half4> void f();',
                         'template<int vector_half4> void f();', 'void f() { int vector_half4 = 0; }',
                         'void f() { float4 vector_half4(1.0f); }', 'void f() { int vector_half4 [[maybe_unused]]; }', 'void f(int *p) { int *(vector_half4) = p; }',
                         'void f(int x, int *vector_half4);', 'enum { vector_half4 = 3 };', 'using N::vector_half4;',
                         'namespace vector_half4 {}', 'struct S { int a, vector_half4; };'):
            with self.subTest(declared=declared):
                src = header + declared + '\nvoid g(device const vector_half4 *p);'
                self.assertNotIn('vector_half4', self.m.simd16_names(src))
                self.assertIn('device const vector_half4 *p', self.m.narrow_layouts(src, {}))
                with self.assertRaisesRegex(self.m.CompileError, 'unsupported 16-bit'):
                    self.m.refuse_unsupported_narrow(self.m.narrow_layouts(src, {}), {})

    def test_member_named_like_a_simd_name_is_not_its_type(self):
        for src in ('struct S { int vector_half2; };', 'struct S { float x, simd_half3[2]; };', 'struct S { int *vector_short2; float y; };'):
            with self.subTest(src=src):
                self.m.refuse_unsupported_narrow(src, {})

    def test_16_bit_types_named_indirectly_are_refused(self):
        enum = 'enum E : short { A = 1 }; '
        for src in ('struct S { decltype(M_PI_H) a; };', 'struct S { decltype(unpack_snorm2x16_to_half(0u)) a; };',
                    enum + 'struct S { enum E a; };', enum + 'void f(device const enum E *p);',
                    enum + 'void f(device char *p) { auto q = (device const enum E *)p; }', enum + 'int n = sizeof(enum E);',
                    'struct S { enum F : short { Z } z; };', 'struct S { half (a); };', 'struct S { half3x3 (m); };',
                    'struct S { float l; half a, (x); };', 'typedef half (H); void f(device const H *p);',
                    'typedef short ((H))[2]; struct S { H a; };', 'typedef half (G), (H); int n = sizeof(H);'):
            with self.subTest(src=src), self.assertRaisesRegex(self.m.CompileError, 'unsupported 16-bit'):
                self.m.refuse_unsupported_narrow(src, {})
        for src in ('struct S { enum F : int { Z } z; float b; };', 'struct S { enum F : short { Z }; float b; };',
                    'struct S { S(int) {} float a; };', 'typedef float (F); void f(device const F *p);'):
            with self.subTest(src=src):
                self.m.refuse_unsupported_narrow(src, {})

    # Finding C: refuse_unsupported_narrow rejects surviving 16-bit non-value shapes
    def test_refuse_unsupported_narrow_shapes(self):
        bad = [
            'void k(device const vec<half, 2> *p) {}',
            'void k(device const vec<short, 4> *p) {}',
            'void k(threadgroup half2x2 *p) {}',
            'struct S { half2x2 m; };',
            'void k(device int *o) { o[0] = sizeof(half2x2); }',
            'struct S { half a; alignas(4) half b; };',
            'struct S { __attribute__((aligned(4))) half b; };',
            'struct S { alignas(4) short b; };',
            'struct __attribute__((packed)) S { uchar a; half b; };',
            'union U { half a; float b; };',
            'class C { public: half a; };',
            'template<class T> struct S { T a; }; void k(device const S<half> *s) {}',
            'void k(device const void *p) { float x = rd<half>(p); }',
            'void k(device const half *p) { device const half (&a)[4] = *(device const half (*)[4])p; }',
            'void k(const device half *p) {}',
            'void k(half const device *p) {}',
            'void k(device const unsigned short *p) {}',
        ]
        for src in bad:
            with self.subTest(src=src), self.assertRaises(self.m.CompileError):
                self.m.refuse_unsupported_narrow(src, {})

    # Finding 3b: short_storage rewrites shortN*/ushortN* pointers/refs
    def test_short_storage_handles_vector_pointers(self):
        src = 'void f(device const short4 *a, constant ushort2 *b, threadgroup short3 *c, device short *d) {}'
        out = self.m.short_storage(src)
        self.assertIn('device const ::__msl::s16store4 *a', out)
        self.assertIn('constant ::__msl::u16store2 *b', out)
        self.assertIn('threadgroup ::__msl::s16store3 *c', out)
        self.assertIn('device ::__msl::s16store *d', out)

    # Finding 4 + A: derived constant globals instead of token rewriting; bool normalizes via != 0
    def test_function_constants_emit_derived_globals_without_token_renaming(self):
        src = (
            'constant bool flag [[function_constant(0)]];\n'
            'constant int n [[function_constant(1)]];\n'
            'static int f(int n) { return n; }\n'
            'kernel void k(device int *o [[buffer(0)]]) { int n = 5; o[0] = flag ? n : f(7); }\n'
        )
        out, found = self.m.function_constants(src)
        self.assertEqual(found, [('flag', 'i8', '0'), ('n', 'i32', '1')])
        self.assertIn('extern constant uchar __flmsl_fc_flag;\nconstant bool flag __asm__("__flmsl_fcv_flag") = ((bool)(__flmsl_fc_flag != 0));', out)
        self.assertIn('extern constant int __flmsl_fc_n;\nconstant int n __asm__("__flmsl_fcv_n") = ((int)__flmsl_fc_n);', out)
        # Local/parameter uses of `n` and `flag` are left verbatim for clang's lexical scoping.
        self.assertIn('static int f(int n) { return n; }', out)
        self.assertIn('int n = 5; o[0] = flag ? n : f(7);', out)

    def test_function_constant_queries_are_rebound_in_the_ir_only_for_constants(self):
        call = '  %c = call zeroext i1 @air.is_function_constant_defined(ptr addrspace(2) noundef nonnull %s) #3\n'
        found = [('n', 'i32', '0')]
        out = self.m.bind_function_constant_queries(call.replace('%s', '@__flmsl_fcv_n'), found)
        self.assertIn('@air.is_function_constant_defined(ptr addrspace(2) noundef @__flmsl_fc_n) #3', out)
        for other in ('@other', '%p'):
            with self.subTest(operand=other), self.assertRaises(self.m.CompileError):
                self.m.bind_function_constant_queries(call.replace('%s', other), found)

    # Finding 5a: threadgroup half* / short* emit narrow air.arg_type_name when size is 2
    def test_threadgroup_half_and_short_wrapper_metadata_uses_narrow_type_name(self):
        src = (
            'kernel void k(threadgroup half *sh [[threadgroup(0)]], threadgroup short *ss [[threadgroup(1)]], '
            'device float *out [[buffer(0)]]) { out[0] = sh[0] + ss[0]; }\n'
        )
        structs = self.m.find_structs(src)
        entries = self.m.find_entries(src)
        gen = self.m.Gen()
        self.m.plan(entries, structs, gen, {})
        vals = {}
        for g, expr in gen.evals:
            if expr in ('0', '1'):
                vals[g] = int(expr)
            elif 'half' in expr or 'short' in expr:
                vals[g] = 2
            else:
                vals[g] = 4
        entries[0]['impl_ret'] = 'void'
        entries[0]['impl_params'] = ['ptr addrspace(3) %0', 'ptr addrspace(3) %1', 'ptr addrspace(1) %2']
        gen.mdbase = 10
        wr = self.m.gen_wrappers(entries, vals, gen)
        self.assertIn('!"air.address_space", i32 3, !"air.arg_type_size", i32 2, !"air.arg_type_align_size", i32 2, !"air.arg_type_name", !"half"', wr)
        self.assertIn('!"air.address_space", i32 3, !"air.arg_type_size", i32 2, !"air.arg_type_align_size", i32 2, !"air.arg_type_name", !"short"', wr)

    # Finding 5b: duplicate or out-of-range pointer threadgroup slots refused in gen_wrappers
    def test_duplicate_and_out_of_range_threadgroup_pointer_slots_refused(self):
        for slot0, slot1 in ((0, 0), (0, 31), (-1, 0)):
            src = (
                f'kernel void k(threadgroup float *a [[threadgroup({slot0})]], '
                f'threadgroup float *b [[threadgroup({slot1})]], device float *out [[buffer(0)]]) {{ out[0] = a[0] + b[0]; }}\n'
            )
            structs = self.m.find_structs(src)
            entries = self.m.find_entries(src)
            gen = self.m.Gen()
            self.m.plan(entries, structs, gen, {})
            vals = {g: (int(expr) if re.fullmatch(r'-?\d+', expr.strip()) else 4) for g, expr in gen.evals}
            entries[0]['impl_ret'] = 'void'
            entries[0]['impl_params'] = ['ptr addrspace(3) %0', 'ptr addrspace(3) %1', 'ptr addrspace(1) %2']
            gen.mdbase = 10
            with self.subTest(slots=(slot0, slot1)), self.assertRaises(self.m.UnsupportedThreadgroupMemory):
                self.m.gen_wrappers(entries, vals, gen)

    # Finding 5c: Iridium 0075 fixes (elementAlignment, strict scalar/vector filter, single-field unwrap)
    def test_iridium_byte_threadgroup_patch_alignment_and_type_filter(self):
        patches = sorted(PATCHES.glob('*-size-a-byte-typed-threadgroup-argument-*.patch'))
        self.assertEqual(len(patches), 1)
        text = patches[0].read_text()
        self.assertIn('ThreadgroupArgumentInfo { location, stride, align,', text)
        self.assertIn('unwrapSingleFieldStruct', text)
        self.assertIn('w == 16 || w == 32 || w == 64', text)


if __name__ == '__main__':
    unittest.main()
