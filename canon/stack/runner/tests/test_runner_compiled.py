"""The kit's runner comes compiled (make_kit412.put_compiled): its entry point runs that byte code, only for this very source and
this Python, and compiles the source as before otherwise. The builder's own function makes it here, for a small stand-in runner."""
import ast
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

STACK = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(STACK / 'tools'))
import frostline_hostcheck as HC  # noqa: E402

BUILDER = STACK / 'kit/make_kit412.py'
STAND_IN = '''"""a runner"""
def stack_config(home, entrypoint, installed, xctest):
    return 'ONE'


def main(config):
    if config == 'fails':
        raise ValueError(config)
    print(config)
'''
# the entry point in this process, with every compilation of the runner's source counted (Python's own audit event)
DRIVER = '''
import json, runpy, sys
wrapper, compiled = sys.argv[1], []
sys.addaudithook(lambda name, args: compiled.append(args[1]) if name == 'compile' and str(args[1]).endswith('app-runner/run.py') else None)
try:
    runpy.run_path(wrapper, run_name='__main__')
except SystemExit:
    pass
print(json.dumps(len(compiled)))
'''


def builder(stage):
    """put_compiled and RUNNER of the kit builder, for STAGE, without the builder's unrelated inputs."""
    body = [n for n in ast.parse(BUILDER.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == 'put_compiled'
            or isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', None) == 'RUNNER']
    names = dict(STAGE=stage, Path=Path, subprocess=subprocess, sys=sys)
    exec(compile(ast.Module(body=body, type_ignores=[]), str(BUILDER), 'exec'), names)
    return names


class CompiledRunner(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = Path(t.name) / 'kit'
        self.source, self.compiled = self.kit(self.home)

    def kit(self, home):
        b = builder(home)
        source, wrapper = home / b['RUNNER'], home / 'stack/runner/run.py'
        for p, text in ((source, STAND_IN), (wrapper, (STACK / 'runner/entrypoint.py').read_text())):
            p.parent.mkdir(parents=True)
            p.write_text(text)
        return source, home / b['put_compiled'](b['RUNNER'])

    def run_runner(self):
        """(what the runner printed, how often its source was compiled, stderr) of the entry point, started as a device's is."""
        r = subprocess.run([sys.executable, '-B', '-I', '-c', DRIVER, str(self.home / 'stack/runner/run.py')], text=True,
                           capture_output=True, env=dict(os.environ, FROSTLINE_HOME=str(self.home)))
        lines = r.stdout.splitlines()
        return lines[0] if len(lines) == 2 else None, json.loads(lines[-1]) if lines else None, r.stderr

    def files(self):
        return {str(p): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None) for p in sorted(self.home.rglob('*'))}

    def test_the_byte_code_runs_and_nothing_is_written(self):
        before = self.files()
        self.assertEqual(self.run_runner(), ('ONE', 0, ''))
        self.assertEqual(self.files(), before)
        self.compiled.unlink()   # the count does see a compilation
        self.assertEqual(self.run_runner(), ('ONE', 1, ''))
        self.assertFalse(self.compiled.exists())

    def test_a_changed_source_runs_the_new_code(self):
        stat = self.source.stat()
        self.source.write_text(STAND_IN.replace("'ONE'", "'TWO'"))   # same size, same time: only its content tells
        os.utime(self.source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(self.source.stat().st_size, stat.st_size)
        before = self.files()
        self.assertEqual(self.run_runner(), ('TWO', 1, ''))
        self.assertEqual(self.files(), before)

    def test_another_python_compiles_the_source_and_doctor_says_so(self):
        with mock.patch.object(sys, 'pycache_prefix', '/elsewhere'):   # as the command line sets it for itself
            self.assertIsNone(HC.compiled_check(self.home))
        data = self.compiled.read_bytes()
        self.compiled.write_bytes(b'\0\0\r\n' + data[4:])   # the version's name on another version's code
        self.assertEqual(self.run_runner(), ('ONE', 1, ''))
        self.assertEqual(HC.compiled_check(self.home)['status'], 'ok')
        self.compiled.unlink()
        self.assertIsNone(HC.compiled_check(self.home))   # a kit without the file: nothing to say
        self.compiled.with_name('run.cpython-399.pyc').write_bytes(data)
        self.assertEqual(self.run_runner(), ('ONE', 1, ''))
        row = HC.compiled_check(self.home)
        self.assertEqual((row['name'], row['status'], row['fix']), ('python', 'ok', None))
        self.assertIn('compiled for cpython-399', row['saw'])

    def test_an_error_names_the_file_and_the_line_of_this_kit(self):
        # the kit was built somewhere else, so the byte code holds no path of the machine that made it
        self.assertNotIn(str(self.home).encode(), self.compiled.read_bytes())
        entry = self.home / 'stack/runner/run.py'
        entry.write_text(entry.read_text().replace('runner.main(config)', "runner.main('fails')"))
        printed, compiled, error = self.run_runner()
        self.assertEqual((printed, compiled), (None, None))
        self.assertIn('File "%s", line 8, in main\n    raise ValueError(config)' % self.source, error)

    def test_the_same_source_gives_the_same_bytes(self):
        want = self.compiled.read_bytes()
        self.assertEqual(want[:4], importlib.util.MAGIC_NUMBER)
        self.assertEqual(int.from_bytes(want[4:8], 'little'), 0b11)   # by the source's hash, and checked at every import
        for n in range(3):   # each process has its own hash seed
            _source, compiled = self.kit(self.home.with_name('again%d' % n))
            self.assertEqual(compiled.read_bytes(), want)

    def test_the_import_only_kit_allows_it_its_source_s_pins_only(self):
        spec = importlib.util.spec_from_file_location('kit_variant', STACK / 'kit/kit_variant.py')
        variant = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(variant)
        rel, source = str(self.compiled.relative_to(self.home)), str(self.source.relative_to(self.home))
        allow = {source: {b'a', b'b'}}
        self.assertEqual(variant.pin_problems({source: {b'a', b'b'}, rel: {b'a'}}, {}, allow, {}), [])
        self.assertIn(rel, variant.pin_problems({source: {b'a', b'b'}, rel: {b'c'}}, {}, allow, {})[0])
        self.assertIn(rel, variant.pin_problems({rel: {b'a'}}, {}, {}, {})[0])


if __name__ == '__main__':
    unittest.main()
