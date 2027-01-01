"""The runner starts a runtime whose libraries exist only in the cache it brings itself (iOS 27.2): nothing composed, every process on
that cache, each framework that DisplayHost opens known by its UUID in the cache's own table. What a composed runtime (iOS 26.5) gets
stays what it was. The statements of main() are taken from its source and run with fakes; no Apple bytes, nothing is started."""
import ast
import contextlib
import hashlib
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
RUN = ROOT / 'runtime/app-runner/run.py'
sys.path.insert(0, str(ROOT / 'runtime/ui-runtime-inputs'))
import test_own_cache as synthetic   # noqa: E402

spec = importlib.util.spec_from_file_location('runner_own_cache', RUN)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
MAIN = next(n for n in ast.parse(RUN.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == 'main')
BUILD = '24B8117'
ROW = dict(synthetic.ROW, images={'/System/Library/%s/%s.framework/%s' % ('Frameworks' if n == 'QuartzCore' else 'PrivateFrameworks', n, n):
                                  '%02x' % i * 16 for i, n in enumerate(sorted(runner.PROVIDER_PINNED_FRAMEWORKS), 1)})
FLAGS = {'BoardServices': 'LINUX_DISPLAY_UIS_BOARD_SERVICES', 'UIKitServices': 'LINUX_DISPLAY_UIS_UIKIT_SERVICES', 'BaseBoard': 'LINUX_DISPLAY_FB_BASEBOARD',
         'FrontBoardServices': 'LINUX_DISPLAY_FB_FRONTBOARDSERVICES', 'QuartzCore': 'LINUX_DISPLAY_FB_QUARTZCORE', 'UIKitCore': 'LINUX_DISPLAY_FB_UIKITCORE'}


def statement(words, says=''):
    """The one `if` of main() whose test is WORDS and which SAYS this."""
    found = [n for n in ast.walk(MAIN) if isinstance(n, ast.If) and ast.unparse(n.test) == words and says in ast.unparse(n)]
    assert len(found) == 1, (words, len(found))
    return found[0]


def execute(node, ctx):
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(RUN), 'exec'), ctx)

LAUNCHER = r"""
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
static int dh_islands_ready(char *why, size_t n) { if (!getenv("NO_ROOM")) return 0; snprintf(why, n, "no room"); return 1; }
static int _NSGetExecutablePath(char *self, uint32_t *n) { snprintf(self, *n, "/self"); return 0; }
static int again(const char *self, char **argv) {
  (void)argv; fprintf(stderr, "AGAIN %s cache=%s\n", self, getenv("DYLD_SHARED_CACHE_DIR") ? "kept" : "gone"); exit(0); }
#define execv again
int main(int argc, char **argv) { (void)argc;
BLOCK
 fprintf(stderr, "GOES ON\n"); (void)argv; return 0; }
"""


class OwnCacheLaunch(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.layer = Path(t.name).resolve() / 'KEY.simruntime/Contents/Resources'
        self.cache = self.layer / 'RuntimeRoot' / ROW['directory']
        self.cache.mkdir(parents=True)
        (self.cache / ROW['stem']).write_bytes(synthetic.cache_file(ROW['uuid'], [], ROW['images']))
        patch = mock.patch.object(runner, 'load', self.load)
        patch.start()
        self.addCleanup(patch.stop)

    def load(self, name, path):
        if name == 'runtime_pins':
            return types.SimpleNamespace(OWN_CACHES={BUILD: ROW})
        if name in ('runtime_workspace', 'device_profile'):
            return types.SimpleNamespace()
        return {'runtime_own_cache': synthetic.own_cache, 'dh_cache_pins': types.SimpleNamespace(own_islands=lambda d: 'ROOM IN ' + d)}[name]

    def args(self, build=BUILD, **more):
        raw = json.dumps({'runtime_build': build, 'inventory_sha256': 'f' * 64}).encode()
        (self.layer / 'receipt.json').write_bytes(raw)
        return types.SimpleNamespace(**{'runtime_base_layer': self.layer, 'runtime_base_layer_receipt': hashlib.sha256(raw).hexdigest(),
                                        'runtime_composition': None, 'runtime_receipt': None, **more})

    def test_the_sealed_layer_says_which_runtime_brings_its_cache(self):
        self.assertEqual(runner.own_cache_row(self.args(), ROOT), ROW)
        self.assertIsNone(runner.own_cache_row(self.args('23F77'), ROOT))
        self.assertIsNone(runner.own_cache_row(types.SimpleNamespace(runtime_base_layer=None), ROOT))
        with self.assertRaisesRegex(AssertionError, 'receipt differs'):
            runner.own_cache_row(self.args(runtime_base_layer_receipt='0' * 64), ROOT)

    def test_only_such_a_runtime_runs_without_a_composed_one(self):
        argv = ['run.py', '--core-record', 'c', '--core-sha256', 'c', '--app-directory', 'a', '--font-input', 'f', '--font-receipt', 'f']
        for build, more, words in (('23F77', [], '--runtime-composition and --runtime-receipt are required'),
                                   (BUILD, ['--runtime-receipt', 'r'], 'directory and receipt are required together'),
                                   (BUILD, ['--runtime-composition', 'r'], 'directory and receipt are required together')):
            a = self.args(build)
            layer = ['--runtime-base-layer', str(a.runtime_base_layer), '--runtime-base-layer-receipt', a.runtime_base_layer_receipt]
            err = io.StringIO()
            with self.subTest(build=build, more=more), mock.patch.object(sys, 'argv', argv + layer + more), contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit):
                    runner.main()
                self.assertIn(words, err.getvalue())

    def test_the_layer_is_the_whole_runtime(self):
        r = runner.sealed_runtime(self.args())
        self.assertEqual((r['runtime_root'], r['manifest_sha256']), (str(self.layer / 'RuntimeRoot'), 'f' * 64))
        ctx = {'own_row': ROW, 'args': self.args(), 'integrity': {}, 'sealed_runtime': runner.sealed_runtime}
        execute(statement('own_row is None'), ctx)
        self.assertEqual((ctx['runtime'], ctx['integrity']), (r, {'runtime_tree': 'sealed:' + 'f' * 64}))
        chosen = types.SimpleNamespace(selected_runtime=lambda *a: ('composed', a))
        ctx = {'own_row': None, 'args': 1, 'h': 2, 'run': 3, 'command': 4, 'u': chosen, 'integrity': {}}
        execute(statement('own_row is None'), ctx)
        self.assertEqual((ctx['runtime'], ctx['integrity']), (('composed', (1, 2, 3, 4)), {}))   # 26.5 asks what it always asked

    def frameworks(self, runtime_root, cache, sha=lambda p: None):
        """main()'s block that names DisplayHost's frameworks -> (inputs, env); it is cut before the part that starts nothing here"""
        node = statement('args.uis_initialization', 'framework_pins = {')
        end = next(i for i, n in enumerate(node.body) if isinstance(n, ast.If) and ast.unparse(n.test) == 'args.frontboard_host_scene' and i > 3)
        host = node.body[end]
        loop = next(n for n in host.body if isinstance(n, ast.For))
        body = node.body[:end] + [loop]
        args = types.SimpleNamespace(frontboard_host_scene=True, hid_delivery_transport_refusal=True)
        ctx = {'args': args, 'runtime': {'runtime_root': str(runtime_root)}, 'runtime_cache': cache, 'own_cache': synthetic.own_cache, 'own_row': ROW, 'env': {},
               'sha': sha, 'checked_file': runner.checked_file, 'Path': Path, 'PROVIDER_PINNED_FRAMEWORKS': runner.PROVIDER_PINNED_FRAMEWORKS, 'cached_frameworks': runner.cached_frameworks}
        for n in body:
            execute(n, ctx)
        return ctx['framework_inputs'], ctx['env']

    def test_a_composed_runtimes_frameworks_are_files_with_todays_hashes(self):
        want = {'BoardServices': '2ab610ba', 'UIKitServices': 'a06f3f3e', 'BaseBoard': 'e4c4e2f5', 'FrontBoardServices': 'a24a988d', 'QuartzCore': '674b61f7',
                'UIKitCore': 'f5177ba6', 'BackBoardServices': '3e8daebe'}
        with tempfile.TemporaryDirectory() as t:
            for install in ROW['images']:
                p = Path(t + install)
                p.parent.mkdir(parents=True)
                p.write_bytes(b'x')
            asked = {}

            def sha(path):   # the block compares with its own pin: answer it, and keep what was asked
                pins = next(n for n in ast.walk(MAIN) if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == 'framework_pins')
                table = {k.value: v.value for k, v in zip(pins.value.keys, pins.value.values)}
                for n in ast.walk(MAIN):
                    if isinstance(n, ast.Call) and ast.unparse(n.func) == 'framework_pins.update':
                        table.update({k.value: v.value for k, v in zip(n.args[0].keys, n.args[0].values)})
                    if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "framework_pins['BackBoardServices']":
                        table['BackBoardServices'] = n.value.value
                asked[path.name] = table[path.name]
                return table[path.name]
            self.assertEqual(self.frameworks(t, None, sha)[1]['LINUX_DISPLAY_CHECKED_FILES'], '')   # they changed moments before: DisplayHost reads them
            with mock.patch.object(runner, 'CHECKED_FILE_YOUNG_NS', 0):
                inputs, env = self.frameworks(t, None, sha)
            self.assertEqual({k: v[:8] for k, v in asked.items()}, want)
            for name, flag in FLAGS.items():
                install = next(i for i in ROW['images'] if i.endswith('/' + name))
                self.assertEqual(env[flag], '/Volumes/SystemRoot' + t + install)
                self.assertEqual(inputs[name], {'path': t + install, 'sha256': asked[name], 'bytes': 1})
            self.assertEqual({row.split()[0] for row in env['LINUX_DISPLAY_CHECKED_FILES'].split(';') if row}, set(asked.values()))
            with self.assertRaisesRegex(AssertionError, 'differs from the pinned UIS input'):
                self.frameworks(t, None, lambda p: '0' * 64)

    def test_the_display_host_opens_the_uikitcore_that_the_library_cache_was_built_from(self):
        """the view's copy of the same bytes: the loader finds it in the cache, and does not load the runtime's own file beside it"""
        relative = 'System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore'
        node = statement("runtime_cache is None and env.get('LINUX_DISPLAY_FB_UIKITCORE')")
        before = '/Volumes/SystemRoot/runtime/' + relative
        with tempfile.TemporaryDirectory() as t:
            copy = Path(t) / relative
            copy.parent.mkdir(parents=True)
            copy.write_bytes(b'x')
            rows, bytes_are = [], ['f5']
            old = mock.patch.object(runner, 'CHECKED_FILE_YOUNG_NS', 0)   # the copy is as old as the view
            old.start()
            self.addCleanup(old.stop)

            def named(view, cache=None, env=None):
                inputs = {'UIKitCore': {'path': '/runtime/' + relative, 'sha256': 'f5', 'bytes': 1}}
                ctx = {'env': {'LINUX_DISPLAY_FB_UIKITCORE': before} if env is None else env, 'runtime_cache': cache, 'framework_inputs': inputs,
                       'record': {'resource_view': view}, 'Path': Path, 'checked_file': runner.checked_file, 'sha': lambda p: bytes_are[0]}
                execute(node, ctx)
                rows.append(ctx['env'].get('LINUX_DISPLAY_CHECKED_FILES'))
                return ctx['env'].get('LINUX_DISPLAY_FB_UIKITCORE'), inputs['UIKitCore']
            same = {'dyld_root': t, 'image_copies': [{'relative': 'other', 'sha256': 'f5'}, {'relative': relative, 'sha256': 'f5'}]}
            self.assertEqual(named(same), ('/Volumes/SystemRoot' + str(copy), {'path': str(copy), 'sha256': 'f5', 'bytes': 1}))
            self.assertRegex(rows[-1], r'\Af5 %d 1 [0-9]+\.[0-9]{9} [0-9]+\.[0-9]{9};\Z' % copy.stat().st_ino)   # and need not read it again
            bytes_are[0] = '00'   # the copy is not what the view says: DisplayHost reads it itself, and refuses it
            self.assertEqual((named(same)[0], rows[-1]), ('/Volumes/SystemRoot' + str(copy), ''))
            kept = (before, {'path': '/runtime/' + relative, 'sha256': 'f5', 'bytes': 1})
            for view in ({'view_root': t}, dict(same, image_copies=[{'relative': relative, 'sha256': '00'}]), dict(same, dyld_root='/nowhere'), dict(same, dyld_root=None)):
                self.assertEqual(named(view), kept)   # no copy, other bytes, or no file: the runtime's own, as before
            self.assertEqual(named(same, cache=ROW), kept)   # a runtime that brings its cache is asked by the install name
            self.assertIsNone(named(same, env={})[0])

    def test_a_cached_runtimes_frameworks_are_named_and_known_by_uuid(self):
        cache = synthetic.own_cache.admit(self.layer / 'RuntimeRoot', ROW)
        inputs, env = self.frameworks('/nowhere', cache)
        self.assertEqual(set(inputs), set(runner.PROVIDER_PINNED_FRAMEWORKS))
        for name, flag in FLAGS.items():
            install = next(i for i in ROW['images'] if i.endswith('/' + name))
            self.assertEqual(env[flag], install)
            self.assertEqual(inputs[name], {'path': install, 'uuid': ROW['images'][install], 'cache': ROW['uuid']})
        other = dict(cache, images=dict(cache['images'], **{'/System/Library/Frameworks/QuartzCore.framework/QuartzCore': '9' * 32}))
        with self.assertRaisesRegex(synthetic.own_cache.Refused, r'QuartzCore of this iOS runtime is %s' % ('9' * 32)):
            self.frameworks('/nowhere', other)
        with mock.patch.dict(ROW['images'], clear=True), self.assertRaisesRegex(synthetic.own_cache.Refused, 'has no row for'):
            self.frameworks('/nowhere', cache)

    def test_every_process_maps_the_runtimes_own_cache(self):
        cache = synthetic.own_cache.admit(self.layer / 'RuntimeRoot', ROW)
        stages = []
        with tempfile.NamedTemporaryFile() as f:
            ctx = {'runtime_cache': cache, 'env': {}, 'record': {}, 'load': self.load, 'SRC': Path(f.name).parent, 'sha': lambda p: 'digest',
                   'preparation_stage': stages.append}
            execute(self.admission(), ctx)
        where = '/Volumes/SystemRoot' + str(self.cache)
        self.assertEqual(ctx['env'], {'LINUX_CHILD_DYLD_CACHE_DIR': where, 'LINUX_DAEMON_DYLD_CACHE': '1', 'DYLD_SHARED_CACHE_DIR': where,
                                      'DYLD_SHARED_REGION': 'private', 'LINUX_DISPLAYHOST_DYLD_CACHE': 'required',
                                      'LINUX_DISPLAYHOST_ISLANDS': 'ROOM IN ' + str(self.cache)})
        self.assertEqual({k: ctx['record']['dyld_cache'][k] for k in ('state', 'own', 'key')}, {'state': 'admitted', 'own': True, 'key': ROW['uuid']})
        self.assertEqual(stages, ['dyld-cache-admitted'])

    def test_displayhost_never_runs_again_without_a_cache_that_is_required(self):
        """launcher.c: a cache built here (26.5, "1") may be left; the runtime's own ("required") may not, the start ends there"""
        cc = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
        if not cc:
            self.skipTest('no C compiler')
        source = (ROOT / 'runtime/arm-display/launcher.c').read_text()
        start = source.index(' { const char *dh=getenv("LINUX_DISPLAYHOST_DYLD_CACHE");')
        block = source[start:source.index('\n    } } }\n', start) + len('\n    } } }\n')]
        with tempfile.TemporaryDirectory() as t:
            c, exe = Path(t) / 't.c', Path(t) / 't'
            c.write_text(LAUNCHER.replace('BLOCK', block))
            subprocess.run([cc, '-Wall', '-Werror', '-o', str(exe), str(c)], check=True, stdin=subprocess.DEVNULL)
            for value, room, code, words in ((None, False, 0, 'GOES ON'), ('1', True, 0, 'islands ready pid=N GOES ON'), ('required', True, 0, 'islands ready pid=N GOES ON'),
                                             ('1', False, 0, 'uncached retry pid=N: no room AGAIN /self cache=gone'), ('required', False, 7, 'refused pid=N: no room')):
                env = {'DYLD_SHARED_CACHE_DIR': '/c', **({'LINUX_DISPLAYHOST_DYLD_CACHE': value} if value else {}), **({} if room else {'NO_ROOM': '1'})}
                with self.subTest(value=value, room=room):
                    p = subprocess.Popen([str(exe)], env=env, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
                    said = ' '.join(p.communicate()[1].replace('pid=%d' % p.pid, 'pid=N').replace('frostline-dhcache ', '').split())
                    self.assertEqual((p.returncode, said), (code, words))

    def admission(self):
        """the `if runtime_cache is not None` whose other half is 26.5's admission of a cache built here"""
        found = [n for n in ast.walk(MAIN) if isinstance(n, ast.If) and ast.unparse(n.test) == 'runtime_cache is not None' and n.orelse]
        self.assertEqual(len(found), 1)
        self.assertEqual(ast.unparse(found[0].orelse[0].test), "args.dyld_cache_root is not None and fl_switch('FROSTLINE_DYLD_CACHE', 'on') != 'off'")
        return found[0]


if __name__ == '__main__':
    unittest.main()
