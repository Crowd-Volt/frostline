"""What a kernel writes when it runs: kernel-values.metal goes through flmslc.py, Iridium and Indium to a Vulkan driver, and every value is
compared with one computed here. The other tests of this folder look at the library or at the SPIR-V, and none of them would see a value
that is wrong."""
import importlib.util
import math
import os
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('kernel_values_compiler', HERE.parent / 'flmslc.py')
FLMSLC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(FLMSLC)


def pack(form, rows):
    return b''.join(struct.pack('<' + form, *row) for row in rows)


def unpack(form, data):
    return [tuple(row) for row in struct.iter_unpack('<' + form, data)]


class Refused(Exception):
    """the translator left the kernel out and said so"""


class KernelValues(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = tempfile.TemporaryDirectory(prefix='kernel-values-')
        cls.addClassCleanup(scratch.cleanup)
        cls.dir = Path(scratch.name)
        library, _, _ = FLMSLC.compile_msl((HERE / 'kernel-values.metal').read_text(), keep=str(cls.dir / 'compile'))
        (cls.dir / 'values.metallib').write_bytes(library)

    def run_kernel(self, name, threads, group, *buffers, local=0, library='values'):
        """the BUFFERS as kernel NAME left them"""
        paths = [self.dir / f'{name}-{i}' for i in range(len(buffers))]
        for path, data in zip(paths, buffers, strict=True):
            path.write_bytes(data)
        done = subprocess.run([os.environ['FL_METAL_RUNKERNEL'], str(self.dir / f'{library}.metallib'), name, str(threads), str(group), str(local),
                               *map(str, paths)], capture_output=True, text=True, timeout=60)
        if done.returncode == 1 and f'leaving out {name}:' in done.stderr:
            raise Refused(done.stderr[-2000:])
        self.assertEqual((done.returncode, done.stdout.strip().splitlines()[-1:]), (0, ['ran']), done.stderr[-2000:])
        return [path.read_bytes() for path in paths]

    def test_16_bit_fields_keep_their_places_and_their_neighbours(self):
        rows = [(1.5, 65535, -7, 250, 2.0, 0.25), (-0.5, 1, 32767, 0, -3.0, 8.0), (1024.0, 40000, -32767, 7, 0.5, 0.5)]
        form = 'eHhBxee'   # half, ushort, short, uchar, (a byte nobody owns), half2: 12 bytes
        self.assertEqual(struct.calcsize('<' + form), 12)
        items, sums = self.run_kernel('narrow_fields', 3, 1, pack(form, rows), bytes(4 * 3))
        self.assertEqual([x for x, in unpack('f', sums)], [a + b + c + d + e * f for a, b, c, d, e, f in rows])
        self.assertEqual(unpack(form, items), [(a * 2, b, -c, d, f, e) for a, b, c, d, e, f in rows])

    def test_threads_of_a_group_share_its_memory(self):
        values = [7 * i + 1 for i in range(32)]
        _, out = self.run_kernel('group_memory', 32, 8, pack('I', [(v,) for v in values]), bytes(4 * 32), local=4 * 8)
        self.assertEqual([x for x, in unpack('I', out)], [3 * values[i // 8 * 8 + (i + 1) % 8] for i in range(32)])

    def test_a_grid_that_is_no_multiple_of_the_group_runs_each_thread_once(self):
        unseen = (0xffffffff,) * 4
        seen, ran = self.run_kernel('uneven_grid', 10, 4, pack('4I', [unseen] * 12), bytes(4))
        self.assertEqual(unpack('4I', seen), [(i, i // 4, i % 4, 4 if i < 8 else 2) for i in range(10)] + [unseen] * 2)
        self.assertEqual(unpack('I', ran), [(10,)])

    def test_a_switch_in_a_loop(self):
        def steps(x):
            n = 0
            while x > 1:
                n += 1
                if n > 9:
                    return -1
                x = {0: lambda x: x // 4, 1: lambda x: (x + 1) // 2, 2: lambda x: x // 2, 3: lambda x: (x - 1) // 2}[x & 3](x)
            return n
        values = [-5, *range(24), 63, 97, 255, 1000, 1023, 2047, 4096, 65535]
        want = [steps(x) for x in values]
        self.assertEqual(set(want), {-1, *range(10)})   # every length there is, and the way out
        _, out = self.run_kernel('branches', len(values), 1, pack('i', [(v,) for v in values]), bytes(4 * len(values)))
        self.assertEqual([x for x, in unpack('i', out)], want)

    def test_a_comparison_picks_the_element_of_a_vector(self):
        rows = [(1.0, 2.0, 0.0), (3.0, 4.0, 1.0), (5.0, 6.0, 0.5), (7.0, 8.0, 0.75)]
        _, out = self.run_kernel('index_by_a_comparison', len(rows), 1, pack('3f4x', rows), bytes(16 * len(rows)))
        self.assertEqual(unpack('3f4x', out), [(b, a, 9.0) if z > 0.5 else (a, 9.0, b) for a, b, z in rows])

    # seven stops, and 80 threads that each look for their own number
    STOPS = (0, 8, 16, 32, 48, 64, 65)

    def search(self, name, library='values'):
        items = pack('4ffi8x', [(k + 1, 10 * k, 0, 1, at, k + 1 if at != self.STOPS[-1] else -1) for k, at in enumerate(self.STOPS)])
        *_, out = self.run_kernel(name, 80, 8, items, pack('i', [(len(self.STOPS),)]), bytes(16 * 80), library=library)
        return unpack('4f', out)

    def found(self, third=lambda i: 0):
        return [(self.STOPS.index(i) + 1, 10 * self.STOPS.index(i), 0, 1) if i in self.STOPS else (-1, i, third(i), 1) for i in range(80)]

    def test_a_search_that_leaves_its_loop_early_finds_every_element(self):
        for name in ('search_keeps_an_index', 'search_returns_from_the_loop', 'search_in_a_search'):
            with self.subTest(name):
                self.assertEqual(self.search(name), self.found())
        self.assertEqual(self.search('search_has_two_more_ways_out'), self.found(third=lambda i: sum(at < i for at in self.STOPS)))

    def test_a_loop_that_a_case_enters_in_the_middle(self):
        def value(entry, s):
            if entry == 3:
                return s
            turn = 0
            while True:
                if entry == 0:
                    s = s * 5 & 0xffffffff
                if entry <= 1:
                    s = s + 3 & 0xffffffff
                    if s & 64:
                        return s
                s = s + turn & 0xffffffff
                turn += 1
                if turn >= 6:
                    return s
                s, entry = s ^ 9, 0
        entries = [(7 * i + i // 5) & 0xff for i in range(80)]
        self.assertEqual({x & 3 for x in entries}, {0, 1, 2, 3})
        _, out = self.run_kernel('case_in_a_loop', len(entries), 8, pack('I', [(x,) for x in entries]), bytes(4 * len(entries)))
        self.assertEqual([x for x, in unpack('I', out)], [value(x & 3, i) for i, x in enumerate(entries)])

    def test_a_search_with_a_pointer_is_refused_or_right(self):
        library, _, _ = FLMSLC.compile_msl((HERE / 'kernel-refusals.metal').read_text(), keep=str(self.dir / 'compile-refusals'))
        (self.dir / 'refusals.metallib').write_bytes(library)
        for name in ('search_keeps_a_pointer', 'search_keeps_the_value', 'search_steps_a_pointer', 'search_follows_a_list'):
            with self.subTest(name):
                try:
                    values = self.search(name, library='refusals')
                except Refused:
                    continue
                self.assertEqual(values, self.found())

    def test_a_matrix_is_stored_by_columns(self):
        columns, v, s = ((1, 2, 3), (4, 5, 6), (7, 8, 10)), (2, -1, 0.5), 4
        data = b''.join(struct.pack('<3f4x', *c) for c in columns) + struct.pack('<3f4x', *v) + struct.pack('<f12x', s)
        _, out = self.run_kernel('matrices', 1, 1, data, bytes(24))
        self.assertEqual(unpack('3f', out), [tuple(s * sum(columns[c][r] * v[c] for c in range(3)) for r in range(3)),
                                             tuple(sum(columns[c][r] * v[r] for r in range(3)) for c in range(3))])

    def test_round_goes_away_from_zero_at_a_half_and_rint_to_the_even_one(self):
        values = [0.5, 1.5, 2.5, -0.5, -1.5, -2.5, 2.4, -2.6, 7.0, 8388609.0]
        _, out = self.run_kernel('rounding', len(values), 1, pack('f', [(v,) for v in values]), bytes(16 * len(values)))
        got = unpack('4f', out)
        exact = [struct.unpack('<f', struct.pack('<f', v))[0] for v in values]
        self.assertEqual(got, [(math.copysign(math.floor(abs(x) + 0.5) if abs(x) < 2**23 else abs(x), x), float(round(x)), float(math.trunc(x)),
                                float(math.floor(x))) for x in exact])

    def test_functions_on_bits(self):
        values = [0, 1, 0x80000000, 0xffffffff, 0x12345678, 0x00f0f00f]
        _, out = self.run_kernel('bits', len(values), 1, pack('I', [(v,) for v in values]), bytes(16 * len(values)))
        self.assertEqual(unpack('4I', out), [(x.bit_count(), 32 - x.bit_length(), int(f'{x:032b}'[::-1], 2), x >> 5 & 0x1ff) for x in values])


if __name__ == '__main__':
    unittest.main()
