"""A matrix whose columns stand in braces, as in half3x3{{1, 0, s}, {1, -c, 0}, {1, 0, c}}. The values are what clang makes of them: every place has a number of its own."""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

MSL = Path(__file__).resolve().parents[1]
CLANG = shutil.which('clang-19')


@unittest.skipUnless(CLANG, 'requires clang-19')
class MatrixColumns(unittest.TestCase):
    def values(self, matrix, columns, rows, before=''):
        """The numbers of MATRIX, column by column, out of a function for each. A vector is written as clang has it: the compiler writes float3(a, b) of a shader so."""
        probes = '\n'.join('float probe%d() { %s %s m = %s; return m[%d][%d]; }' % (c * rows + r, before, 'float%dx%d' % (columns, rows), matrix, c, r) for c in range(columns) for r in range(rows))
        done = subprocess.run([CLANG, '-x', 'clcpp', '-cl-std=clc++2021', '-target', 'spir64', '-Xclang', '-cl-ext=+cl_khr_fp16', '-cl-no-stdinc', '-cl-single-precision-constant', '-O2',
                               '-Wno-everything', '-include', MSL / 'metal_prelude.h', '-S', '-emit-llvm', '-o', '-', '-'], input='using namespace metal;\n' + probes, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr[:2000])
        found = {int(n): float(value) for n, value in re.findall(r'@_Z\d+probe(\d+)v\(\).*?ret float (\S+)', done.stdout, re.S)}
        return [found[n] for n in range(columns * rows)]

    def test_every_shape(self):
        for columns in (2, 3, 4):
            for rows in (2, 3, 4):
                wanted = [float(one) for one in range(1, columns * rows + 1)]
                each = [', '.join('%g' % one for one in wanted[at:at + rows]) for at in range(0, columns * rows, rows)]
                braces, name = '{%s}' % ', '.join('{%s}' % one for one in each), 'float%dx%d' % (columns, rows)
                vector = '(float%d)(%s)' % (rows, each[0])
                for matrix in (braces, name + braces, '%s(%s)' % (name, braces[1:-1]), braces.replace('{%s}' % each[0], vector, 1), '{%s}' % ', '.join('(float%d)(%s)' % (rows, one) for one in each),
                               '%s(%s)' % (name, ', '.join(each))):
                    with self.subTest(matrix):
                        self.assertEqual(self.values(matrix, columns, rows), wanted)

    def test_a_column_of_shorter_vectors(self):
        self.assertEqual(self.values('half3x3{{a, 3}, {4, a}, {7, 8, 9}}', 3, 3, 'float2 a = (float2)(1, 2);'), [1, 2, 3, 4, 1, 2, 7, 8, 9])
        self.assertEqual(self.values('{{a, 0}, {0, a}, {b, b}, {b, 0, 1}}', 4, 4, 'float3 a = (float3)(1, 2, 3); float2 b = (float2)(5, 6);'), [1, 2, 3, 0, 0, 1, 2, 3, 5, 6, 5, 6, 5, 6, 0, 1])

    def test_one_number_is_still_the_diagonal(self):
        self.assertEqual(self.values('float2x2(3)', 2, 2), [3, 0, 0, 3])


if __name__ == '__main__':
    unittest.main()
