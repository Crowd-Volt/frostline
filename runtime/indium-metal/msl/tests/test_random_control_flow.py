"""Random control flow, value by value: the same body is compiled as C++ for this machine and as a Metal kernel that goes through flmslc.py,
Iridium and Indium to a Vulkan driver, and every thread must write the same four numbers. A kernel may be refused, never wrong.

Loops with several ways out are where the control flow passes went wrong without a word: 1 kernel in 20 of this kind wrote other numbers
before loop-simplify ran in front of structurizecfg (indium-patches 0103). The bodies depend on the seeds alone, so a failure repeats:
its kernel is in the message. The check always takes the same ones. Others, and more: FL_RANDOM_KERNELS=20000 FL_RANDOM_FROM=1000 (the
first seed; a seed makes 16 kernels).

Four seeds more hold a loop that a `case` enters in the middle. structurizecfg takes only loops with one way in, and dropped such a one:
nearly every kernel of this kind was wrong before fix-irreducible ran first.

What a body can hold: loops in loops with a count from the input, with a second condition or as do-while; break, continue and return in
any of them; if and else; switch with cases that fall through; one loop with cases inside; arithmetic on uints, and an index that depends
on the thread. What it cannot: pointers other than the two buffers, floats, textures, threadgroup memory, calls, goto."""
import concurrent.futures
import importlib.util
import os
import random
import struct
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('random_control_flow_compiler', HERE.parent / 'flmslc.py')
FLMSLC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(FLMSLC)

THREADS, WORDS, KERNELS = 48, 8, 16   # threads of a run, input words of a thread, kernels of a library
KEEP = '#define KEEP out[i] = uint4(a, b, c * 31u + p, d)\n'
HEAD = '    const device uint *in = all + i * 8u; uint a = in[0], b = in[1] & 15u, c = 0u, d = i, p = in[2] & 7u;\n'
HOST = '''#include <cstdio>
typedef unsigned uint;
struct uint4 { uint v[4]; uint4() = default; uint4(uint a, uint b, uint c, uint d) : v{a, b, c, d} {} };
#define device
'''


class Body:
    """one body over the numbers a b c d, the index p into the thread's input words, and the counters of the loops around"""

    def __init__(self, seed: str) -> None:
        self.random, self.loops, self.lines = random.Random(seed), 0, []
        self.counters: list[str] = []
        while not self.loops:
            self.lines = []
            self.block(1, 4, 5)

    def put(self, indent: int, text: str) -> None:
        self.lines.append('    ' * indent + text)

    def value(self) -> str:
        words = ['a', 'b', 'c', 'd', 'p', 'i', 'in[p]', 'in[(p + 1u) & 7u]', f'in[{self.random.randrange(WORDS)}u]', f'{self.random.randrange(9)}u']
        return self.random.choice(words + self.counters[-1:] + self.counters)

    def condition(self) -> str:
        masks = self.random.choice([1, 3, 7]), self.random.choice([1, 3, 7])
        one = f'({self.value()} & {masks[0]}u) {self.random.choice(["==", "!=", "<", ">"])} ({self.value()} & {masks[1]}u)'
        return one if self.random.random() < .75 else f'({one}) {self.random.choice(["&&", "||"])} ({self.condition()})'

    def assign(self, indent: int) -> None:
        name = self.random.choice(['a', 'a', 'b', 'b', 'c', 'd', 'p'])
        forms = ['p = ({1}) & 7u;'] if name == 'p' else ['{0} = {1};', '{0} += {1};', '{0} = {0} * 5u + {1};', '{0} ^= {1};']
        self.put(indent, self.random.choice(forms).format(name, self.value()))

    def way_out(self, indent: int) -> None:
        self.put(indent, f'if ({self.condition()}) {{')
        if self.random.random() < .8:
            self.assign(indent + 1)
        self.put(indent + 1, self.random.choice(['break;', 'break;', 'continue;', 'KEEP; return;'] if self.counters else ['KEEP; return;']))
        self.put(indent, '}')

    def block(self, indent: int, depth: int, most: int) -> None:
        for _ in range(self.random.randint(1, most)):
            kind = self.random.random() if depth else 0
            next(make for below, make in self.KINDS if kind < below)(self, indent, depth - 1)

    def branch(self, indent: int, depth: int) -> None:
        self.put(indent, f'if ({self.condition()}) {{')
        self.block(indent + 1, depth, 2)
        if self.random.random() < .5:
            self.put(indent, '} else {')
            self.block(indent + 1, depth, 2)
        self.put(indent, '}')

    def switch(self, indent: int, depth: int) -> None:   # cases that fall through; a break leaves the switch alone, a continue the loop's turn
        self.put(indent, f'switch ({self.value()} & 3u) {{')
        for label in self.random.sample(['case 0u:', 'case 1u:', 'case 2u:', 'default:'], self.random.randint(2, 4)):
            self.put(indent, label + ' {')
            self.block(indent + 1, depth, 2)
            self.put(indent, '} break;' if self.random.random() < .6 else '}')
        self.put(indent, '}')

    def loop(self, indent: int, depth: int) -> None:
        k, most = f'k{self.loops}', self.random.choice([f'({self.value()} & 7u)', f'{self.random.randint(2, 6)}u', '(i & 15u)'])
        self.loops += 1
        self.counters.append(k)
        form = self.random.random()
        also = f' && ({self.condition()})' if .6 <= form < .85 else ''
        self.put(indent, f'for (uint {k} = 0u; {k} < {most}{also}; ++{k}) {{' if form < .85 else f'uint {k} = 0u; do {{')
        self.block(indent + 1, depth, 3)
        if self.random.random() < .6:
            self.way_out(indent + 1)
        self.put(indent, '}' if form < .85 else f'}} while (++{k} < {most});')
        self.counters.pop()

    KINDS: tuple[tuple[float, Callable[['Body', int, int], None]], ...] = (
        (.3, lambda self, indent, _: self.assign(indent)), (.5, branch), (.68, lambda self, indent, _: self.way_out(indent)), (.76, switch), (1, loop))


class EnteredInTheMiddle(Body):
    """a switch whose cases lie inside a loop, the one way Metal has into the middle of a loop, between two ordinary blocks"""

    def __init__(self, seed: str) -> None:
        super().__init__(seed)
        self.loops, self.lines = 0, []
        self.block(1, 1, 2)
        k = f'k{self.loops}'
        self.loops += 1
        self.counters.append(k)
        head, tail = self.random.choice([(f'while (++{k} < {self.random.randint(3, 7)}u) {{', '}'), ('do {', f'}} while (++{k} < {self.random.randint(2, 6)}u);'),
                                         (f'for (; {k} < (in[3] & 7u); ++{k}) {{', '}')])
        self.put(1, f'uint {k} = 0u;')
        self.put(1, f'switch ({self.value()} & 3u) {{')
        self.put(2, head)
        self.assign(3)
        for label in self.random.sample(['case 0u:', 'case 1u:', 'case 2u:', 'default:'], self.random.randint(2, 4)):
            self.put(3, label + ' {')
            self.block(4, 2, 2)
            if self.random.random() < .5:
                self.way_out(4)
            self.put(3, '}')
        self.put(2, tail)
        self.put(1, '}')
        self.counters.pop()
        self.block(1, 1, 2)


def functions(kind: str, bodies: list[str]) -> str:
    return ''.join(f'{kind} void f{k}{ARGUMENTS[kind]} {{\n{HEAD}{body}\n    KEEP;\n}}\n' for k, body in enumerate(bodies))


ARGUMENTS = {'kernel': '(const device uint *all [[buffer(0)]], device uint4 *out [[buffer(1)]], uint i [[thread_position_in_grid]])',
             'static': '(const uint *all, uint4 *out, uint i)'}
MAIN = f'''int main() {{
    static uint in[{THREADS * WORDS}]; static uint4 out[{THREADS}];
    if (fread(in, 4, {THREADS * WORDS}, stdin) != {THREADS * WORDS}) return 1;
    void (*all[])(const uint *, uint4 *, uint) = {{{', '.join(f'f{k}' for k in range(KERNELS))}}};
    for (auto f : all) {{ for (uint i = 0; i < {THREADS}u; i++) f(in, out, i); fwrite(out, 16, {THREADS}, stdout); }}
}}
'''


class RandomControlFlow(unittest.TestCase):
    def outcomes(self, kind: type[Body], seed: int, folder: Path, setting: dict[str, str]) -> list[str]:
        """'right', 'refused' or what is wrong, for each kernel of SEED"""
        bodies = ['\n'.join(kind(f'{seed}/{k}').lines) for k in range(KERNELS)]
        chance = random.Random(f'input {seed}')
        words = [chance.choice([chance.randrange(10), chance.randrange(10), chance.getrandbits(32)]) for _ in range(THREADS * WORDS)]
        given = struct.pack(f'<{len(words)}I', *words)
        (folder / 'host.cpp').write_text(HOST + KEEP + functions('static', bodies) + MAIN)
        subprocess.run([FLMSLC.CLANG, '-x', 'c++', '-w', '-O1', '-o', folder / 'host', folder / 'host.cpp'], check=True)
        want = subprocess.run([folder / 'host'], input=given, capture_output=True, check=True).stdout
        library, _, _ = FLMSLC.compile_msl('#include <metal_stdlib>\nusing namespace metal;\n' + KEEP + functions('kernel', bodies), keep=str(folder / 'compile'))
        (folder / 'k.metallib').write_bytes(library)
        (folder / 'in').write_bytes(given)
        (folder / 'out').write_bytes(b'\xee' * 16 * THREADS)
        done = subprocess.run([os.environ['FL_METAL_RUNKERNEL'], folder / 'k.metallib', ','.join(f'f{k}' for k in range(KERNELS)), str(THREADS), '8', '0',
                               folder / 'in', folder / 'out'], env=os.environ | setting, capture_output=True, text=True, timeout=120)
        result = []
        for k, body in enumerate(bodies):
            if f'leaving out f{k}:' in done.stderr:
                result.append('refused')
                continue
            file = folder / f'out.f{k}'
            got, right = file.read_bytes() if file.exists() else b'', want[16 * THREADS * k:16 * THREADS * (k + 1)]
            wrong = [i for i in range(THREADS) if got[16 * i:16 * i + 16] != right[16 * i:16 * i + 16]]
            what = f'threads {wrong} are wrong' if file.exists() else f'exit {done.returncode}, no values: {done.stderr[-500:]}'
            result.append(f'kernel {k} of seed {seed}: {what}\n{HEAD}{body}' if wrong else 'right')
        return result

    def test_every_kernel_is_right_or_refused(self) -> None:
        self.right_or_refused(Body, 320)

    def test_a_loop_that_is_entered_in_the_middle(self) -> None:
        self.right_or_refused(EnteredInTheMiddle, 64)

    def test_the_same_when_no_loop_is_unrolled(self) -> None:
        """As a very large function is translated (Indium 0106)"""
        for kind in (Body, EnteredInTheMiddle):
            with self.subTest(kind.__name__):
                self.right_or_refused(kind, 64, {'FROSTLINE_IRIDIUM_UNROLL_BLOCKS': '0'})

    def right_or_refused(self, kind: type[Body], kernels: int, setting: dict[str, str] | None = None) -> None:
        first, count = int(os.environ.get('FL_RANDOM_FROM', '0')), -(-int(os.environ.get('FL_RANDOM_KERNELS', kernels)) // KERNELS)

        def one(seed: int) -> list[str]:
            with tempfile.TemporaryDirectory(prefix='random-control-flow-') as folder:
                return self.outcomes(kind, seed, Path(folder), setting or {})
        with concurrent.futures.ThreadPoolExecutor(int(os.environ.get('FL_RANDOM_JOBS', '2'))) as pool:
            outcomes = [text for texts in pool.map(one, range(first, first + count)) for text in texts]
        print(f'{kind.__name__}, seeds {first} to {first + count - 1}: {len(outcomes)} kernels, {outcomes.count("right")} right, {outcomes.count("refused")} refused', flush=True)
        wrong = [text for text in outcomes if text not in ('right', 'refused')]
        self.assertFalse(wrong, f'{len(wrong)} of {len(outcomes)} kernels, the first one:\n{wrong[0] if wrong else ""}')
        self.assertGreater(outcomes.count('right'), .8 * len(outcomes), 'most of them must run, or this test looks at nothing')


if __name__ == '__main__':
    unittest.main()
