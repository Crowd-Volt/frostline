"""Offline boundary tests. Execute actual source blocks, never a native runner.
Cache admission/carry are fakes; prune runs only in TemporaryDirectory.
"""
import ast
import os
import json
import time
import secrets
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
from _names import RUNNER_PY

ROOT = Path(__file__).resolve().parents[4]
LAUNCH = ROOT / 'canon/stack/runner/launch.py'
RUNNER = ROOT / RUNNER_PY


def block(path, predicate):
    return next(n for n in ast.walk(ast.parse(path.read_text())) if predicate(n))


def execute(nodes, ctx):
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<source-boundary>', 'exec'), ctx)


class CacheDisable(unittest.TestCase):
    def launch(self, root, variant=''):
        layer = root / 'layer'
        layer.mkdir(exist_ok=True)
        Path(str(layer) + '.tools').mkdir(exist_ok=True)
        node = block(LAUNCH, lambda n: isinstance(n, ast.If) and ast.unparse(n.test).startswith("'runtime_base' in recipe"))
        ctx = dict(os=os, Path=Path, flags=[], tokens=set(variant.split('+')),
                   args=NS(app_directory='fake.app', xct=None),
                   recipe={'runtime_base': {'path': str(layer), 'receipt_sha256': 'receipt'}},
                   sha=lambda p: 'receipt', pcfg=None,
                   FC=NS(protected_dir=lambda cfg, name: root / name))
        execute([node], ctx)
        return ctx['flags']

    def runner(self, root):
        node = block(RUNNER, lambda n: isinstance(n, ast.If) and ast.unparse(n.test).startswith('args.dyld_cache_root is not None'))
        switch = block(RUNNER, lambda n: isinstance(n, ast.FunctionDef) and n.name == 'fl_switch')
        calls = []
        cache = NS(HOST_REL=[], GENERATOR='fake', tools=lambda *a: {}, generation=lambda *a: {}, key=lambda g: 'new')
        def admit(*a, **kw):
            calls.append('admit')
            if not (root / 'new').exists():
                raise FileNotFoundError('synthetic miss')
            return {'directory': str(root / 'new')}
        def carry(*a, **kw):
            calls.append('carry')
            (root / 'new').mkdir()
            calls.append('prune')
            (root / 'historical').unlink()
            return {'state': 'carried'}
        cache.admit, cache.carry = admit, carry
        cache.link_host = cache.link_roots = lambda *a: []
        ctx = dict(os=os, sys=sys, Path=Path, args=NS(dyld_cache_root=root, dyld_cache_tools=root,
                   runtime_base_layer_receipt='base', runtime_receipt='runtime', dyld_admission_verdict='off',
                   daemon_dyld_cache=True, dyld_cache_generate=True),
                   load=lambda *a: cache, SRC=root, sha=lambda p: 'sha',
                   record={'view_cache': {'state': 'reused', 'key': 'view'}},
                   env={'DYLD_ROOT_PATH': '/Volumes/SystemRoot/fake'},
                   verdict_module=NS(protected=True), _VERDICTS=NS(enabled=True),
                   core={'capabilities': ['tpidrro-shared-cache']}, files={}, guest_roots=[], prefix=root,
                   preparation_stage=lambda *a: None, dyld_cache_pending=None)
        execute([switch, node], ctx)
        return calls, ctx

    def test_explicit_off_actual_launch_construction(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'FROSTLINE_DYLD_CACHE': 'off', 'FROSTLINE_DYLD_CACHE_GENERATE': '1'}):
            flags = self.launch(Path(tmp))
            self.assertNotIn('--dyld-cache-root', flags)
            self.assertNotIn('--dyld-cache-generate', flags)

    def test_runner_off_blocks_carry_prune_and_pending_generation(self):
        for child in (False, True):
            with self.subTest(child=child), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'FROSTLINE_DYLD_CARRY': '1'}, clear=True), patch.object(sys, 'argv', ['run.py']):
                if child:
                    sys.argv += ['--child-env=FROSTLINE_CHILD_ENV_FROSTLINE_DYLD_CACHE=off']
                else:
                    os.environ['FROSTLINE_DYLD_CACHE'] = 'off'
                root = Path(tmp)
                (root / 'historical').write_text('preserve')
                calls, ctx = self.runner(root)
                self.assertEqual(calls, [])
                self.assertIsNone(ctx['dyld_cache_pending'])
                self.assertEqual((root / 'historical').read_text(), 'preserve')

    def test_default_and_variant_controls(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            root = Path(tmp)
            self.assertIn('--dyld-cache-root', self.launch(root))
            self.assertNotIn('--dyld-cache-root', self.launch(root, 'nodyldcache'))
            (root / 'historical').write_text('synthetic')
            calls, ctx = self.runner(root)
            self.assertEqual(calls, ['admit', 'carry', 'prune', 'admit'])
            self.assertEqual(ctx['record']['dyld_cache']['state'], 'admitted')

    def test_default_generation_still_scheduled_without_carry(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'FROSTLINE_DYLD_CARRY': '0'}, clear=True):
            calls, ctx = self.runner(Path(tmp))
            self.assertEqual(calls, ['admit'])
            self.assertIsNotNone(ctx['dyld_cache_pending'])

    def test_installed_plan_keeps_disable_when_environment_is_sanitized(self):
        node = block(LAUNCH, lambda n: isinstance(n, ast.FunctionDef) and n.name == 'installed_launch')
        # Stop at the plan assignment: no systemd, worker or native process can start.
        end = next(i for i, n in enumerate(node.body) if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'plan' for t in n.targets))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'FROSTLINE_DYLD_CACHE': 'off', 'FROSTLINE_DYLD_CACHE_GENERATE': '1'}):
            root = Path(tmp)
            (root / 'frostline').mkdir()
            (root / 'frostline/PROVIDER-HEAD').write_text('synthetic')
            flags = ['--cpu-list', '0'] + self.launch(root)
            entry = {'path': 'fake', 'receipt_sha256': 'receipt'}
            ctx = dict(os=os, Path=Path, json=json, time=time, secrets=secrets,
                       FL_HOME=root, FL_STATE=root, FL_CACHE=root, flags=flags,
                       args=NS(app_directory='fake.app', app_seconds=1, build_record='fake', build_sha256='sha'),
                       recipe={'_machine': {'derived': dict.fromkeys(('runtime', 'font', 'coreglyphs', 'extra-fonts', 'icu', 'textinputui'), entry)},
                               'dns_sd_serve': {'path': 'fake', 'sha256': 'sha'}},
                       runner='fake-runner', core_path='fake', core_sha='sha', xct=None,
                       additions_dir='fake', additions_sha='sha', sha=lambda p: 'sha')
            execute(node.body[:end + 1], ctx)
            self.assertNotIn('--dyld-cache-root', ctx['plan']['argv'])
            self.assertNotIn('--dyld-cache-generate', ctx['plan']['argv'])
            self.assertNotIn('FROSTLINE_DYLD_CACHE', ctx['plan']['env'])

    def test_generated_and_packaged_guards_survive_standard_substitutions(self):
        def subs(path, name):
            node = block(ROOT / path, lambda n: isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in n.targets))
            return ast.literal_eval(node.value)
        def apply(text, pairs):
            for old, new in pairs:
                self.assertEqual(text.count(old), 1, old[:80])
                text = text.replace(old, new)
            compile(text, '<generated-runner>', 'exec')
            self.assertIn("fl_switch('FROSTLINE_DYLD_CACHE', 'on') != 'off'", text)
            return text
        lab = apply(RUNNER.read_text(), subs('canon/stack/runner/gen_runner.py', 'SUBS'))
        xct = apply(lab, subs('canon/stack/runner/gen_xct49.py', 'SUBS'))
        kit = subs('canon/stack/kit/make_kit412.py', 'KIT_RUNNER')
        apply(lab, kit)
        apply(xct, kit)

    def test_background_off_gates_and_spawn_environment(self):
        source = ROOT / 'canon/stack/tools/frostline.py'
        ctx = dict(os=os, Path=Path, INSTALLED=True, DEVICE='foreground', BG_DEVICE='bgcache')
        with patch.dict(os.environ, {'FROSTLINE_BG_REORDER': 'off', 'FROSTLINE_DYLD_CACHE': 'off'}):
            for name, args in (('_cache_reorder_kick', ()), ('_cache_lazy', ({}, None)),
                               ('cmd_cache_kick', (None,)), ('_order_queue', ('app', '', None, 'test'))):
                node = block(source, lambda n: isinstance(n, ast.FunctionDef) and n.name == name)
                execute([node], ctx)
                ctx[name](*args)  # Any dependency beyond the guard is intentionally undefined.
            with tempfile.TemporaryDirectory() as tmp:
                popen = Mock(return_value=NS(pid=123))
                ctx.update(AGENT_ROOT=Path(tmp), _bg_busy=lambda: False, _bg_cpus=lambda: '0',
                           sys=sys, __file__=str(source), subprocess=NS(Popen=popen, DEVNULL=-3))
                node = block(source, lambda n: isinstance(n, ast.FunctionDef) and n.name == '_cache_spawn')
                execute([node], ctx)
                ctx['_cache_spawn']('fake.app', 'nodyldcache', 'test', ls_only=True)
                env = popen.call_args.kwargs['env']
                self.assertEqual(env['FROSTLINE_BG_REORDER'], 'off')
                self.assertEqual(env['FROSTLINE_DYLD_CACHE'], 'off')


if __name__ == '__main__':
    unittest.main()
