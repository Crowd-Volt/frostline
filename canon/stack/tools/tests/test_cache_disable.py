"""Offline boundary tests. Execute actual source blocks, never a native runner.
Cache admission/carry are fakes; prune runs only in TemporaryDirectory.
"""
import ast
import hashlib
import importlib.util
import os
import json
import time
import secrets
import stat
import subprocess
from pathlib import Path
import sys
import tempfile
from types import ModuleType
from types import SimpleNamespace as NS
import unittest
from typing import Any
from unittest.mock import Mock, patch
from _names import RUNNER_PY
from frostline_tree import launch_prefix

ROOT = Path(__file__).resolve().parents[4]
LAUNCH = ROOT / 'canon/stack/runner/launch.py'
RUNNER = ROOT / RUNNER_PY


def block(path: Path, predicate):
    return next(n for n in ast.walk(ast.parse(path.read_text())) if predicate(n))


def execute(nodes: list[ast.stmt], ctx: dict[str, Any]) -> None:
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<source-boundary>', 'exec'), ctx)


def load_runtime(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / f'runtime/ui-runtime-inputs/{name}.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CacheIdentity(unittest.TestCase):
    def test_installed_inputs_reach_view_and_dyld_keys(self):
        dyld_cache = load_runtime('dyld_cache')
        view_cache = load_runtime('view_cache')
        view_key = block(RUNNER, lambda n: (isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                                             and ast.unparse(n.value.func) == 'view_cache.key'))
        cache_gen = block(RUNNER, lambda n: (isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                                              and ast.unparse(n.value.func) == 'dyld_cache.generation'))
        sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins = {}
            for name in dyld_cache.TOOLS:
                p = root / name
                p.write_bytes(name.encode())
                p.chmod(0o444)
                pins[name] = {'bytes': p.stat().st_size, 'sha256': sha(p)}
            tools_receipt = {'kind': 'frostline-runtime-tools', 'runtime_receipt_sha256': 'base', 'files': pins}
            host_files = dict.fromkeys((*dyld_cache.HOST_REL, 'usr/lib/dyld'), 'support')

            def keys(*, manifest='manifest', provider='original', overlay='kit-v1', base='base',
                     additions='additions', mldr='mldr', files=None):
                # Legacy composed receipts already carry the manifest digest. Provider and kit metadata are expected to vary.
                receipt = json.dumps({'manifest_sha256': manifest, 'tool': {'commit': provider}}).encode()
                (root / 'receipt.json').write_text(json.dumps(dict(tools_receipt, runtime_receipt_sha256=base)))
                ctx: dict[str, Any] = dict(
                    Path=Path, SRC=ROOT / 'runtime', view_cache=view_cache, dyld_cache=dyld_cache, sha=sha,
                    args=NS(runtime_receipt=hashlib.sha256(receipt).hexdigest(),
                            runtime_base_layer_receipt=base, dyld_cache_tools=root, verdict_cache=root / 'verdicts'),
                    runtime=dict(json.loads(receipt), runtime_root=str(root / 'runtime')),
                    base_layer_cache_info={'key': 'layer-verification'}, key_args={},
                    prefix=root / 'dn-12345678/p', env={'FROSTLINE_OVERLAY_VERSION': overlay},
                    record={'runtime_additions': {'receipt_sha256': additions}},
                    files=host_files if files is None else files,
                    build={'artifacts': {'mldr': {'sha256': mldr}}}, h=NS(MLDR='mldr'))
                execute([view_key], ctx)
                ctx['record']['view_cache'] = {'key': ctx['view_key']}
                execute([cache_gen], ctx)
                return ctx['view_key'], dyld_cache.key(ctx['cache_gen'])

            expected = keys()
            for change in ('hook', 'DisplayHost', 'Indium', 'CLI', 'runner', 'kit metadata'):
                with self.subTest(overlay_change=change):
                    self.assertEqual(keys(provider=change, overlay=change), expected)
            for names, same in (((51, 52), False), (('ext4:a', 'ext4:b'), True)):   # a disk that has only a number: a view per number
                with self.subTest(file_system=names):
                    each = []
                    for name in names:
                        with patch.object(view_cache, '_device_token', lambda dev, name=name: name):
                            each.append(keys()[0])
                    self.assertEqual(each[0] == each[1], same)
            for change in ({'manifest': 'new image'}, {'base': 'new base'}, {'mldr': 'new loader'},
                           {'additions': 'new Mach-O or alias in the view'}):
                with self.subTest(runtime_change=change):
                    self.assertNotEqual(keys(**change)[1], expected[1])
            for name in host_files:
                with self.subTest(host_artifact=name):
                    self.assertNotEqual(keys(files=dict(host_files, **{name: 'changed'}))[1], expected[1])
            for name in dyld_cache.TOOLS:
                with self.subTest(builder_input=name):
                    p = root / name
                    prior = p.read_bytes()
                    p.chmod(0o644)
                    p.write_bytes(b'changed')
                    p.chmod(0o444)
                    old_pin = pins[name]
                    pins[name] = {'bytes': p.stat().st_size, 'sha256': sha(p)}
                    self.assertNotEqual(keys()[1], expected[1])
                    p.chmod(0o644)
                    p.write_bytes(prior)
                    p.chmod(0o444)
                    pins[name] = old_pin


class CacheDisable(unittest.TestCase):
    def launch(self, root, variant=''):
        layer = root / 'layer'
        layer.mkdir(exist_ok=True)
        Path(str(layer) + '.tools').mkdir(exist_ok=True)
        node = block(LAUNCH, lambda n: isinstance(n, ast.If) and ast.unparse(n.test).startswith("'runtime_base' in recipe"))
        ctx = dict(os=os, Path=Path, flags=[], tokens=set(variant.split('+')),
                   args=NS(app_directory='fake.app', xct=None),
                   recipe={'runtime_base': {'path': str(layer), 'receipt_sha256': 'receipt'}},
                   sha=lambda p: 'receipt', pcfg=None, overlay_requested=None,
                   FC=NS(protected_dir=lambda cfg, name: root / name))
        execute([node], ctx)
        return ctx['flags']

    def runner(self, root, overlay_doc: dict[str, Any] | None = None, *, refuse: bool = False, winner: bool = False,
               locks: ModuleType | None = None, build: bool = True, wait_s: float | None = None):
        self.carry_waits: list[Any] = []
        self.lock_waits: list[Any] = []
        node = block(RUNNER, lambda n: isinstance(n, ast.If) and ast.unparse(n.test).startswith('args.dyld_cache_root is not None'))
        switch = block(RUNNER, lambda n: isinstance(n, ast.FunctionDef) and n.name == 'fl_switch')
        calls = []

        provider = load_runtime('dyld_cache')
        protection = load_runtime('verdicts').protected

        class Refusal(ValueError):
            pass

        if refuse:
            (root / 'new').mkdir()
        cache = NS(CacheAbsent=provider.CacheAbsent, RebuildRequired=Refusal, HOST_REL=[], GENERATOR='fake', tools=lambda *a: {}, generation=lambda *a: {}, key=lambda g: 'new')
        if wait_s is not None:
            cache.BUILD_LOCK_WAIT_S = wait_s
        if locks is not None:
            cache.CacheBusy = locks.CacheBusy
            if hasattr(locks, 'BUILD_LOCK_WAIT_S'):
                cache.BUILD_LOCK_WAIT_S = locks.BUILD_LOCK_WAIT_S

        def admit(*a, **kw):
            calls.append('admit')
            self.lock_waits.append(kw.get('lock_wait_s'))
            if locks is not None:   # the real lock, for as long as the runner says
                wait_s = kw.get('lock_wait_s')
                with locks._cache_lock(root, timeout=locks.LAUNCH_LOCK_WAIT_S if wait_s is None else wait_s):
                    return {'directory': str(root / 'new')}
            if refuse and calls == ['admit']:
                raise Refusal('cached image content differs')
            if winner and calls == ['admit']:
                try:
                    provider.admit(root, {}, lambda p: 'sha', protection, [], root)
                except provider.CacheAbsent:
                    with provider._cache_lock(root):
                        (root / 'new').mkdir()
                    raise
                self.fail('provider admitted an absent key')
            if not (root / 'new').exists():
                raise provider.CacheAbsent('synthetic miss')
            return {'directory': str(root / 'new')}
        def withdraw(_root: Path, key: str, reason: Exception) -> dict[str, str]:
            calls.append('withdraw')
            self.assertIsInstance(reason, Refusal)
            (_root / key).rmdir()
            return {'withdrawn': key}

        def carry(*a, **kw):
            calls.append('carry')
            self.lock_waits.append(kw.get('lock_wait_s'))
            self.carry_waits.append(kw.get('wait_s'))
            if (root / 'new').exists():
                return {'state': 'already-published'}
            (root / 'new').mkdir()
            calls.append('prune')
            (root / 'historical').unlink()
            return {'state': 'carried'}
        cache.admit, cache.carry, cache.withdraw = admit, carry, withdraw
        cache.link_host = cache.link_roots = lambda *a: []
        ctx = dict(os=os, sys=sys, Path=Path, args=NS(dyld_cache_root=root, dyld_cache_tools=root,
                   runtime_base_layer_receipt='base', runtime_receipt='runtime',
                   daemon_dyld_cache=True, dyld_cache_generate=build),
                   load=lambda *a: cache, SRC=root, sha=lambda p: 'sha',
                   runtime={'manifest_sha256': 'manifest'}, build={'artifacts': {'mldr': {'sha256': 'mldr'}}},
                   h=NS(MLDR='mldr'),
                   record={'view_cache': {'state': 'reused', 'key': 'view'}},
                   env={'DYLD_ROOT_PATH': '/Volumes/SystemRoot/fake'},
                   verdict_module=NS(protected=True), _VERDICTS=NS(enabled=True),
                   core={'capabilities': ['tpidrro-shared-cache']}, files={'usr/lib/dyld': 'dyld'}, guest_roots=[], prefix=root,
                   preparation_stage=lambda *a: None, dyld_cache_pending=None, dyld_cache_leases=[], overlay_doc=overlay_doc)
        execute([switch, node], ctx)
        return calls, ctx

    def test_a_build_waits_for_the_cache_at_each_step_and_an_ordinary_start_at_none(self) -> None:
        """its first look, a cache that it takes over from the last kit, and the one that it has just made"""
        provider = load_runtime('dyld_cache')
        for build, want in ((True, provider.BUILD_LOCK_WAIT_S), (False, None)):
            with self.subTest(build=build), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
                (Path(tmp) / 'historical').touch()
                calls, _ = self.runner(Path(tmp), locks=None, build=build, wait_s=provider.BUILD_LOCK_WAIT_S)
                self.assertEqual(calls, ['admit', 'carry', 'prune', 'admit'])
                self.assertEqual(self.lock_waits, [want] * 3)
        node = block(RUNNER, lambda n: isinstance(n, ast.If) and ast.unparse(n.test) == 'generation == 1 and dyld_cache_pending is not None')
        assert isinstance(node, ast.If)
        waits: list[Any] = []
        record: dict[str, Any] = {'dyld_cache': {}}

        def admit(*_: object, **kw: object) -> dict[str, Any]:
            waits.append(kw.get('lock_wait_s'))
            raise ValueError('far enough')
        ctx = dict(dyld_cache=NS(BUILD_LOCK_WAIT_S=provider.BUILD_LOCK_WAIT_S, generate=lambda *_, **__: {}, admit=admit), generation=1, dyld_cache_pending={},
                   args=NS(dyld_cache_root='', dyld_cache_tools='', verdict_cache=''), sha=None, verdict_module=NS(protected=True), guest_roots=[], prefix='', cache_view='',
                   build={'artifacts': {'mldr': {'path': ''}}}, h=NS(MLDR='mldr'), env={}, run=Path(), S={'dyld_cache_leases': []}, view_binding=None, Path=Path,
                   record=record)
        execute(node.body[:1], ctx)
        self.assertEqual((waits, record['dyld_cache']['state']), ([provider.BUILD_LOCK_WAIT_S], 'generation-failed'))

    def test_the_runner_starts_from_the_view_that_passes(self) -> None:
        """view_cache.passing says which stored view a start takes; the runner has to ask it, and to say what was left aside"""
        node = block(RUNNER, lambda n: isinstance(n, ast.If) and ast.unparse(n.test) == 'view_cache is not None' and 'view_cache.key(' in ast.unparse(n))
        switch = block(RUNNER, lambda n: isinstance(n, ast.FunctionDef) and n.name == 'fl_switch')
        asked: dict[str, Any] = {}

        def install(*a: object, **kw: object) -> tuple[dict[str, Any], dict[str, Any]]:
            asked.update(key=a[4], doc=a[5], aside=kw['aside'], long=kw['long'])
            return {}, {}
        ctx = dict(spill_off=lambda full: full, VIEW_SPILL_KEYS=('links',), VIEW_SPILL_LATE_KEYS=('late',), VIEW_SPILL_MIN=9, view_cache=NS(key=lambda *_: ('first', {'runtime_tree': 't'}), install=install,
                                 passing=lambda state, key, doc: ('other', dict(doc, instead_of=key, state=state), [key])),
                   SRC=Path(), sha=lambda p: 'sha', install_args={}, record={}, resource_view=NS(switched_off=lambda: []), prefix='', revoke=None, overlay_doc=None,
                   view_channel=None, runtime={'runtime_root': '', 'manifest_sha256': 'm'}, _VERDICTS=NS(tree_identity=None), subprocess=subprocess, os=os, sys=sys, Path=Path,
                   args=NS(verdict_cache=Path('/state/verdicts'), view_ls_bundles=False, runtime_base_layer_receipt='', full_record=False), hashlib=hashlib, json=json)
        execute([switch, node], ctx)
        self.assertEqual(asked, {'key': 'other', 'doc': {'runtime_tree': 't', 'instead_of': 'first', 'state': Path('/state')}, 'aside': ['first'],
                                 'long': (('links', 'late'), 9)})
        vars(ctx['args']).update(full_record=True)   # its result.json carries every list
        execute([switch, node], ctx)
        self.assertIsNone(asked['long'])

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

    def test_carry_wait_switch_reaches_the_carry(self) -> None:
        for route in ('', 'env', 'child'):
            with self.subTest(route=route), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True), patch.object(sys, 'argv', ['run.py']):
                if route == 'env':
                    os.environ['FROSTLINE_DYLD_CARRY_WAIT_S'] = '7'
                elif route == 'child':
                    sys.argv += ['--child-env=FROSTLINE_CHILD_ENV_FROSTLINE_DYLD_CARRY_WAIT_S=7']
                self.runner(Path(tmp))
                self.assertEqual(self.carry_waits, ['7' if route else ''])

    def test_a_builds_start_waits_until_another_start_lets_the_cache_go(self) -> None:
        """a start that a person waits for goes on without the cache after half a second; nobody waits for a build's, and it failed for good"""
        provider = load_runtime('dyld_cache')
        hold = ('import fcntl, os, sys, time\nfd = os.open(sys.argv[1], os.O_RDONLY)\nfcntl.flock(fd, fcntl.LOCK_EX)\nprint("held", flush=True)\n'
                'time.sleep(float(sys.argv[2]))\n')
        for build, want in ((True, 'admitted'), (False, 'not-admitted')):
            with self.subTest(build=build), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
                root = Path(tmp)
                (root / 'new').mkdir()
                with subprocess.Popen([sys.executable, '-c', hold, tmp, '2' if build else '60'], stdout=subprocess.PIPE, text=True) as other:
                    assert other.stdout is not None
                    self.assertEqual(other.stdout.readline(), 'held\n')
                    calls, ctx = self.runner(root, locks=provider, build=build)
                    still_held = other.poll() is None
                    other.kill()
                self.assertEqual(ctx['record']['dyld_cache']['state'], want, ctx['record']['dyld_cache'])
                self.assertEqual(still_held, not build)
                self.assertEqual(calls, ['admit'])

    def test_dev_overlay_only_reuses_cache_and_keeps_loader_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            root = Path(tmp)
            overlay = {'artifacts': {'display_host': 'new-display'}}
            (root / 'historical').write_text('keep')
            calls, ctx = self.runner(root, overlay_doc=overlay)
            self.assertEqual(calls, ['admit'])
            self.assertEqual(ctx['record']['dyld_cache']['state'], 'not-admitted')
            self.assertIsNone(ctx['dyld_cache_pending'])
            self.assertEqual((root / 'historical').read_text(), 'keep')
            (root / 'new').mkdir()
            calls, ctx = self.runner(root, overlay_doc=overlay)
            self.assertEqual(calls, ['admit'])
            self.assertEqual(ctx['record']['dyld_cache']['state'], 'admitted')
            self.assertEqual(ctx['env']['DYLD_ROOT_PATH'], '/Volumes/SystemRoot/fake')

    def test_default_generation_still_scheduled_without_carry(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'FROSTLINE_DYLD_CARRY': '0'}, clear=True):
            calls, ctx = self.runner(Path(tmp))
            self.assertEqual(calls, ['admit'])
            self.assertIsNotNone(ctx['dyld_cache_pending'])

    def test_runner_schedules_generation_after_permanent_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'FROSTLINE_DYLD_CARRY': '0'}, clear=True):
            root = Path(tmp)
            calls, ctx = self.runner(root, refuse=True)
            self.assertEqual(calls, ['admit', 'withdraw'])
            self.assertIsNotNone(ctx['dyld_cache_pending'])
            self.assertFalse((root / 'new').exists())

    def test_runner_admits_winner_published_after_miss(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            calls, ctx = self.runner(Path(tmp), winner=True)
            self.assertEqual(calls, ['admit', 'carry', 'admit'])
            self.assertEqual(ctx['record']['dyld_cache']['state'], 'admitted')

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
            build_record = root / 'build.json'
            build_record.write_text(json.dumps({'prefix': str(root / 'dn-12345678/p')}))
            helper = {'os': os, 'json': json, 'Path': Path}   # lane net-replay r2: installed_launch's child-env file step
            exec(compile(ast.Module(body=[block(LAUNCH, lambda n: isinstance(n, ast.FunctionDef) and n.name == 'child_env_to_file')],
                                    type_ignores=[]), '<child_env_to_file>', 'exec'), helper)
            names = block(LAUNCH, lambda n: isinstance(n, ast.FunctionDef) and n.name == 'launch_names')
            exec(compile(ast.Module(body=[names], type_ignores=[]), '<launch_names>', 'exec'), helper)
            trees = [block(LAUNCH, lambda n: isinstance(n, ast.FunctionDef) and n.name == 'view_tree_flags'),
                     block(LAUNCH, lambda n: isinstance(n, ast.Assign) and any(getattr(t, 'id', '') == 'VIEW_TREES' for t in n.targets))]
            exec(compile(ast.Module(body=trees, type_ignores=[]), '<view_tree_flags>', 'exec'), helper)
            held = [block(LAUNCH, lambda n, name=name: isinstance(n, ast.FunctionDef) and n.name == name) for name in ('flag_value', 'held_store')]
            exec(compile(ast.Module(body=held, type_ignores=[]), '<held_store>', 'exec'), helper)
            ctx: dict[str, Any] = dict(os=os, Path=Path, json=json, time=time, secrets=secrets, stat=stat, child_env_to_file=helper['child_env_to_file'],
                       launch_names=helper['launch_names'], view_tree_flags=helper['view_tree_flags'], held_store=helper['held_store'],
                       FL_HOME=root, FL_STATE=root, FL_CACHE=root, flags=flags,
                       launch_prefix=launch_prefix,
                       args=NS(app_directory='fake.app', app_seconds=1, build_record=str(build_record),
                               build_sha256=hashlib.sha256(build_record.read_bytes()).hexdigest()),
                       recipe={'_machine': {'derived': dict.fromkeys(('runtime', 'font', 'coreglyphs', 'extra-fonts', 'icu', 'textinputui', 'runtime-transfer'), entry)},
                               'dns_sd_serve': {'path': 'fake', 'sha256': 'sha'},
                               'kit': {'recipe_content_sha256': 'legacy-kit'}},
                       runner='fake-runner', core_path='fake', core_sha='sha', xct=None,
                       additions_dir='fake', additions_sha='sha', sha=lambda p: 'sha',
                       ksm_plan=lambda tokens: {'merge': None, 'why': 'test'},   # lab 5 r33
                       service_client=lambda helper: None)
            execute(node.body[:end + 1], ctx)
            self.assertNotIn('--dyld-cache-root', ctx['plan']['argv'])
            self.assertNotIn('--dyld-cache-generate', ctx['plan']['argv'])
            self.assertNotIn('FROSTLINE_DYLD_CACHE', ctx['plan']['env'])
            self.assertEqual(ctx['plan']['env']['FROSTLINE_OVERLAY_VERSION'], 'legacy-kit')

    def test_background_off_gates_and_spawn_environment(self):
        source = ROOT / 'canon/stack/tools/frostline_core.py'
        ctx: dict[str, object] = dict(os=os, Path=Path, INSTALLED=True, DEVICE='foreground', BG_DEVICE='bgcache')
        with patch.dict(os.environ, {'FROSTLINE_BG_REORDER': 'off', 'FROSTLINE_DYLD_CACHE': 'off'}):
            for name, args in (('_cache_reorder_kick', ()), ('_cache_lazy', ({}, None)),
                               ('_cache_kick_app', ('app',)), ('_order_queue', ('app', '', None, 'test'))):
                node = block(source, lambda n: isinstance(n, ast.FunctionDef) and n.name == name)
                execute([node], ctx)
                ctx[name](*args)  # Any dependency beyond the guard is intentionally undefined.
            with tempfile.TemporaryDirectory() as tmp:
                popen = Mock(return_value=NS(pid=123))
                import frostline_guard
                ctx.update(AGENT_ROOT=Path(tmp), _bg_busy=lambda: False, _bg_cpus=lambda: '0', G=frostline_guard,
                           sys=sys, CLI_FILE=str(source.with_name("frostline.py")), subprocess=NS(Popen=popen, DEVNULL=-3))
                names = ('_cache_worker_env', '_cache_spawn')
                execute([block(source, lambda n, name=name: isinstance(n, ast.FunctionDef) and n.name == name)
                         for name in names], ctx)
                ctx['_cache_spawn']('fake.app', 'nodyldcache', 'test', ls_only=True)
                env = popen.call_args.kwargs['env']
                self.assertEqual(env['FROSTLINE_BG_REORDER'], 'off')
                self.assertEqual(env['FROSTLINE_DYLD_CACHE'], 'off')


if __name__ == '__main__':
    unittest.main()
