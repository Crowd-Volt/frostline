"""The translator's own programs (test/ in the Indium tree, with the patch series), as far as nothing else on GitHub asks for what they hold:

- linked-functions: a function that a pipeline links, also behind a constant that is on or off (0098, 0102), each value compared;
- vft-values: function table entries used as values, one of them linked with a constant of its own (0107);
- pointer-phi-loop: a pointer that has no value on one way into a merge (0108);
- census-gaps: among others a vector read and written at the place a comparison picks (0101);
- draw-parameters-sample-mask: 16-bit instance_id and base_instance (0101);
- written-textures: which textures a kernel writes, asked of the pipeline (0104);
- texture-levels: a kernel writes, reads and measures a level that it chooses (0110);
- buffer-textures: a texture over the memory of a buffer, every byte of the buffer compared (0111);
- caller-memory: a buffer over the caller's own memory, written after the buffer was made (0123);
- kernel-variants: a large kernel keeps only the variant its constants choose, and the values stay (0112, 0114);
- buffer-arrays: a parameter that is an array of buffers (0113);
- endless-loop: a loop that no path leaves (0115);
- absent-texture-array: an array of textures that the constants leave out (0116);
- absent-imageblock: tile memory that the constants leave out, in a fragment function, every pixel compared (0124);
- threadgroup-places: vectors in threadgroup memory of scalars, and a choice of places in it (0117);
- wait-until-executed: a wait for the GPU that a completed handler can make (0105); no shader of its own;
- slow-function: a function that takes long to translate is named in the log (0106); no shader of its own.

spirv-val reads every module they make: a driver may draw a module that is not valid as if nothing were wrong.

constant-list.cpp is ours, not the translator's: a list of function constants that is used again for the next variant (fl_constant_list.h).

And the net under the loops (0103): loop-refusal.cpp takes the passes away that keep a loop whole, and the loop must be refused then."""
import importlib.util
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('translator_programs_compiler', HERE.parent / 'flmslc.py')
FLMSLC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(FLMSLC)

LLVM = '19'
SEARCHES = ('search_keeps_an_index', 'search_returns_from_the_loop', 'search_has_two_more_ways_out', 'search_in_a_search')


def output(*command: object, **more) -> str:
    return subprocess.run([str(word) for word in command], capture_output=True, text=True, check=True, **more).stdout


class TranslatorPrograms(unittest.TestCase):
    def setUp(self) -> None:
        self.tools = Path(os.environ['FL_METAL_RUNKERNEL']).parent   # where canon/ci/test_tools.py put libindium.so and the tree it is from
        self.tree = self.tools / 'indium'
        scratch = tempfile.TemporaryDirectory(prefix='translator-programs-')
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)

    def compile(self, name: str, *words: object) -> Path:
        program = self.dir / name
        include = [f'-I{self.tree / "include"}', f'-I{self.tree / "private-include"}', f'-I{output(f"llvm-config-{LLVM}", "--includedir").strip()}']
        done = subprocess.run([f'clang++-{LLVM}', '-std=c++17', '-O1', '-w', *include, *map(str, words), '-o', str(program)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        return program

    def test_the_programs_of_the_translator(self) -> None:
        names = ['linked-functions', 'vft-values', 'pointer-phi-loop', 'census-gaps', 'written-textures', 'texture-levels', 'buffer-textures', 'caller-memory', 'kernel-variants', 'buffer-arrays',
                 'endless-loop', 'absent-texture-array', 'absent-imageblock', 'threadgroup-places', 'wait-until-executed', 'slow-function']
        done = subprocess.run(['sh', self.tree / 'test/run-air-tests.sh', *names], env=dict(os.environ, INDIUM_BUILD=str(self.tools)),
                              capture_output=True, text=True, timeout=300)
        text = done.stdout + done.stderr
        self.assertEqual(done.returncode, 0, text[-3000:])
        self.assertNotIn('SKIP', text)
        for name in names:   # "NAME: ok pass=N fail=0 spirv-val=M"
            said = re.search(rf'^{name}: ok pass=(\d+) fail=0 spirv-val=(\d+)$', done.stdout, re.M)
            self.assertIsNotNone(said, text[-3000:])
            self.assertTrue(int(said[1]) and (int(said[2]) or name in ('wait-until-executed', 'slow-function')), text[-3000:])

    def test_a_16_bit_instance_id(self) -> None:
        source = self.tree / 'src/iridium'
        program = self.compile('draw-parameters', f'-DHOST_LLVM_LIBNAME="libLLVM.so.{LLVM}.1"', self.tree / 'test/draw-parameters-sample-mask/draw-parameters-sample-mask.cpp',
                               source / 'spirv.cpp', source / 'dynamic-llvm.cpp', source / 'slow-function.cpp', '-ldl', f'-L{output(f"llvm-config-{LLVM}", "--libdir").strip()}', f'-lLLVM-{LLVM}')
        for name in ('base-instance', 'base-vertex', 'ushort-instance', 'sample-mask'):
            with self.subTest(name):
                module = self.dir / f'{name}.spv'
                for command in ([program, name, module], ['spirv-val', '--target-env', 'vulkan1.3', module]):
                    done = subprocess.run(command, capture_output=True, text=True, timeout=60)
                    self.assertEqual(done.returncode, 0, (done.stdout + done.stderr)[-2000:])

    def test_constants_that_are_set_again_have_their_new_value(self) -> None:
        library, _, _ = FLMSLC.compile_msl((HERE / 'constant-list.metal').read_text(), keep=str(self.dir / 'compile'))
        (self.dir / 'constants.metallib').write_bytes(library)
        program = self.compile('constant-list', HERE / 'constant-list.cpp', f'-L{self.tools}', f'-Wl,-rpath,{self.tools}', '-lindium', '-liridium', '-lpthread')
        done = subprocess.run([program, self.dir / 'constants.metallib'], capture_output=True, text=True, timeout=120)
        lines = done.stdout.splitlines()
        self.assertEqual((done.returncode, [line for line in lines if not line.endswith(': right')], len(lines)), (0, [], 18), done.stdout + done.stderr[-2000:])

    def test_a_loop_that_a_pass_leaves_repeating_on_a_constant_is_refused(self) -> None:
        library, _, _ = FLMSLC.compile_msl((HERE / 'kernel-values.metal').read_text(), keep=str(self.dir / 'compile'))
        (self.dir / 'values.metallib').write_bytes(library)
        program = self.compile('loop-refusal', HERE / 'loop-refusal.cpp', f'-L{self.tools}', f'-Wl,-rpath,{self.tools}', '-liridium', '-ldl')
        for name in SEARCHES:
            with self.subTest(name):
                done = subprocess.run([program, self.dir / 'values.metallib', name], capture_output=True, text=True, timeout=60)
                self.assertEqual((done.returncode, done.stdout.splitlines()), (0, ['with the passes: translated', 'without: refused']), done.stderr[-2000:])
                self.assertIn(f'translating {name} failed: loop repeats on a constant', done.stderr)


if __name__ == '__main__':
    unittest.main()
