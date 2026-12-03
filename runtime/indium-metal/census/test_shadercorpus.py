#!/usr/bin/env python3
"""Offline checks for shadercorpus.py (no Indium, no lavapipe): signatures, flmslc error parsing, SPIR-V interface reflection,
MSL string extraction. python3 -m unittest test_shadercorpus"""
import os, struct, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shadercorpus as c


def spv(words):
    return struct.pack('<%dI' % len(words), *words)


def op(code, *args):
    return [((len(args) + 1) << 16) | code, *args]


class Signatures(unittest.TestCase):
    def test_intrinsic_type_suffix_collapses(self):
        a = c.signature('translate', 'TODO: support actual function calls (name = llvm.umin.i8)')
        b = c.signature('translate', 'TODO: support actual function calls (name = llvm.umin.i64)')
        self.assertEqual(a, b)
        self.assertIn('llvm.umin.*', a)

    def test_compile_keeps_the_missing_name(self):
        s = c.signature('compile', "CompileError: error: no member named 'fast_sqrt' in 'metal::precise'")
        self.assertIn("'fast_sqrt'", s)

    def test_translate_drops_names_and_numbers(self):
        a = c.signature('translate', "unsupported LLVM value kind 5 (i32 %12)")
        b = c.signature('translate', "unsupported LLVM value kind 5 (i32 %foo)")
        self.assertEqual(a, b)

    def test_kernel_name_dropped(self):
        a = c.signature('compile', "CompileError: kernel_a: parameter ntg has no supported attribute [('x', None)]")
        b = c.signature('compile', "CompileError: kernel_b: parameter tptg has no supported attribute [('x', None)]")
        self.assertEqual(a, b)


class CompileErrors(unittest.TestCase):
    def test_clang_line_wins_over_traceback(self):
        err = "Traceback (most recent call last):\n  File \"x\", line 1\nCompileError: clang-19 -x failed:\n/t/a.metal:3:4: error: use of undeclared identifier 'foo'\n"
        self.assertEqual(c.compile_error(err), "CompileError: error: use of undeclared identifier 'foo'")

    def test_threadgroup_extent_list_dropped(self):
        err = "flmslc.UnsupportedThreadgroupMemory: threadgroup pointer parameter has no known allocation extent (shmem, kernel k): k"
        self.assertEqual(c.compile_error(err), 'UnsupportedThreadgroupMemory: threadgroup pointer parameter has no known allocation extent')


class Reflection(unittest.TestCase):
    def test_vertex_inputs_and_fragment_outputs(self):
        w = [0x07230203, 0x10500, 0, 100, 0]
        w += op(22, 1, 32)            # %1 float
        w += op(23, 2, 1, 2)          # %2 float2
        w += op(21, 3, 32, 0)         # %3 uint
        w += op(23, 4, 3, 4)          # %4 uint4
        w += op(32, 5, 1, 2)          # %5 ptr Input float2
        w += op(32, 6, 3, 4)          # %6 ptr Output uint4
        w += op(32, 7, 3, 1)          # %7 ptr Output float
        w += op(71, 10, 30, 3)        # %10 Location 3
        w += op(71, 11, 30, 0)        # %11 Location 0
        w += op(71, 12, 11, 22)       # %12 BuiltIn FragDepth
        w += op(59, 5, 10, 1)         # %10 Input
        w += op(59, 6, 11, 3)         # %11 Output
        w += op(59, 7, 12, 3)         # %12 Output (builtin)
        with tempfile.NamedTemporaryFile(suffix='.spv', delete=False) as f:
            f.write(spv(w))
        try:
            iface, depth = c.spv_interface(f.name)
        finally:
            os.unlink(f.name)
        self.assertEqual(iface, {('in', 3): ('f', 2), ('out', 0): ('u', 4)})
        self.assertTrue(depth)
        self.assertEqual(c.VFMT[iface[('in', 3)]], 'Float2')
        self.assertEqual(c.PFMT[iface[('out', 0)][0]], 'RGBA32Uint')


class MslStrings(unittest.TestCase):
    def test_program_kept_fragment_skipped(self):
        prog = b'#include <metal_stdlib>\nusing namespace metal;\nfragment float4 f0(float4 p [[position]]) { return p; }\n'
        frag = b'#include <metal_stdlib>\nstruct U { float a; };\n'
        blob = b'\xcf\xfa\xed\xfe' + b'\0' * 5000 + prog + b'\0' + frag + b'\0' * 100
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'App')
            open(p, 'wb').write(blob)
            got = c.msl_strings(p, os.path.join(d, 'msl'))
            self.assertEqual(len(got), 1)
            self.assertEqual(open(got[0][1], 'rb').read(), prog)

    def test_a_program_with_no_nul_ends_where_the_next_blob_starts(self):
        # LOVE keeps its shaders with their lengths: SPIR-V follows the text at once, after another blob before it
        prog = b'#include <metal_stdlib>\nusing namespace metal;\n\tfragment float4 f0(float4 p [[position]]) { return p; }\r\n'
        spirv = b'\x03\x02#\x07\x00\x00\x01\x00'
        blob = b'\xcf\xfa\xed\xfe' + b'\0' * 5000 + spirv[:4] + prog + spirv + b'\0' * 100
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'App')
            open(p, 'wb').write(blob)
            got = c.msl_strings(p, os.path.join(d, 'msl'))
            self.assertEqual([open(g[1], 'rb').read() for g in got], [prog])


if __name__ == '__main__':
    unittest.main()
