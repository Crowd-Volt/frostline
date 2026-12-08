"""Exercise the lab and packaged entry points without any simulator binaries."""
import ast
from dataclasses import replace
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from _names import RUNNER_PY

STACK = Path(__file__).resolve().parents[2]
ROOT = STACK.parents[1]
SOURCE = ROOT / RUNNER_PY
FROZEN = ROOT / 'canon/infra/runtime-verdict10'
ENTRIES = {'runner': 'run.py', 'xct_runner': 'xct-run.py'}


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = load(SOURCE)
launch = load(STACK / 'runner/launch.py')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def install_kit_runners(stage):
    # Execute the real packaging functions without the lab's unrelated build inputs.
    builder = STACK / 'kit/make_kit412.py'
    names = {'sha', 'put', 'put_runner_entrypoints'}
    functions = [node for node in ast.parse(builder.read_text()).body
                 if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = dict(STAGE=stage, S=STACK, Path=Path, hashlib=hashlib, shutil=shutil,
                     os=os, BACKUP=SimpleNamespace(search=lambda name: None))
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(builder), 'exec'), namespace)
    return namespace['put_runner_entrypoints']()


def copy_launch_infrastructure(destination):
    workspace_rel = 'arm-cpu-query/workspace.py'
    workspace = destination / workspace_rel
    workspace.parent.mkdir(parents=True)
    shutil.copyfile(SOURCE.parent.parent / workspace_rel, workspace)
    # No incremental_admission.py here: the runner must start without it (it never landed on main).


def copy_frozen_admission(destination):
    # The frozen verdict10 readers still load incremental_admission.py, and it needs
    # a proof module that is present on the lab only.
    admission = destination / 'arm-workqueue/incremental_admission.py'
    admission.parent.mkdir(exist_ok=True)
    shutil.copyfile(FROZEN / 'arm-workqueue/incremental_admission.py', admission)
    proof = admission.parent / 'incremental/proof.py'
    proof.parent.mkdir()
    proof.write_text("def cli_opt_in(parser): pass\ndef admit(*args): pass\ndef from_cli(*args): pass\n")


class RunnerEntryPoints(unittest.TestCase):
    def stage(self, home, installed):
        wrapper_dir = home / 'stack/runner'
        wrapper_dir.mkdir(parents=True)
        source = home / 'frostline' / RUNNER_PY
        source.parent.mkdir(parents=True)
        shutil.copyfile(SOURCE, source)
        config = runner.stack_config(home, wrapper_dir / 'run.py', installed=installed, xctest=False)
        copy_launch_infrastructure(config.infrastructure)
        if installed:
            entries = install_kit_runners(home)
        else:
            for name in ('entrypoint.py', 'gen_runner.py', 'gen_xct49.py'):
                shutil.copyfile(STACK / 'runner' / name, wrapper_dir / name)
            entries = {}
            for key, installer in (('runner', 'gen_runner.py'), ('xct_runner', 'gen_xct49.py')):
                result = subprocess.check_output([sys.executable, '-B', '-I', str(wrapper_dir / installer)], text=True)
                note = json.loads(result)
                expected = wrapper_dir / ENTRIES[key]
                self.assertEqual(json.loads(Path(str(expected) + '.gen.json').read_text()), note)
                self.assertEqual(note['source'], str(source))
                entries[key] = {'path': note['output'], 'sha256': note['output_sha256'],
                                'implementation_sha256': note['source_sha256']}
        return wrapper_dir, source, entries

    def test_lab_and_kit_use_same_source_cli_and_pin(self):
        help_text = {}
        with tempfile.TemporaryDirectory() as scratch:
            for installed in (False, True):
                home = Path(scratch) / ('installed kit' if installed else 'frostline-canon3')
                wrapper_dir, source, entries = self.stage(home, installed)
                env = dict(os.environ)
                env.pop('FROSTLINE_HOME', None)
                if installed:
                    env['FROSTLINE_HOME'] = str(home)
                for key, name in ENTRIES.items():
                    with self.subTest(installed=installed, entrypoint=name):
                        wrapper = wrapper_dir / name
                        entry = dict(entries[key], path=entries[key]['path'].replace('${HOME}', str(home)))
                        resolved = launch.verified_runner(entry, home if installed else None)
                        self.assertEqual(resolved, (str(wrapper), digest(wrapper), str(source)))
                        self.assertEqual(wrapper.read_bytes(), (STACK / 'runner/entrypoint.py').read_bytes())
                        self.assertIn('FROSTLINE_DYLD_CACHE', launch.runner_switches(resolved[2]))
                        result = subprocess.check_output([sys.executable, '-B', '-I', str(wrapper), '--help'],
                                                         env=env, text=True)
                        for flag in ('--lab-census', '--app-argument',
                                     '--app-receipt-sha256', '--runtime-receipt'):
                            self.assertIn(flag, result)
                        self.assertEqual('--xct XCT' in result, key == 'xct_runner')
                        if installed:
                            self.assertEqual(result, help_text[key])
                        else:
                            help_text[key] = result
                with self.assertRaisesRegex(AssertionError, 'reseal'):
                    launch.verified_runner({'path': entry['path'], 'sha256': entry['sha256']}, None)
                source.write_text('print("changed")\n')
                with self.assertRaisesRegex(AssertionError, 'implementation differs'):
                    launch.verified_runner(entry, home if installed else None)
                wrapper.write_text('print("changed")\n')
                with self.assertRaisesRegex(AssertionError, 'runner differs'):
                    launch.verified_runner(entry, home if installed else None)

    def test_config_keeps_lab_and_installed_paths_and_app_only_limit(self):
        lab = Path('/run/ios-linux-lab-1000/frostline-canon3')
        kit = Path('/opt/frostline')
        for home, installed, infrastructure, inputs in (
            (lab, False, lab.parent / 'tool/fastloop-app5-taskBfix/runtime-verdict10', runner.LAB_INPUTS),
            (kit, True, kit / 'infra/runtime-verdict10', kit / 'infra/ios-linux-lab'),
        ):
            entrypoint = home / 'stack/runner/xct-run.py'
            config = runner.stack_config(home, entrypoint, installed=installed, xctest=True)
            self.assertEqual(config.infrastructure, infrastructure)
            self.assertEqual(config.source_root, home / 'frostline/runtime')
            self.assertEqual(config.lab_inputs, inputs)
            self.assertEqual(config.entrypoint, entrypoint)
            self.assertEqual(config.census_source, lab / 'stack/tools/census.m')
            self.assertEqual(runner.launch_limits('6,7', config.app_nofile), (
                ['taskset', '-c', '6,7', 'prlimit', '--as=12884901888', '--', 'nice', '-n', '10'],
                ['taskset', '-c', '6,7', 'prlimit', '--as=34359738368', '--nofile=4096', '--', 'nice', '-n', '10'],
            ))
        plain = runner.DEFAULT_CONFIG
        self.assertEqual(plain.infrastructure, SOURCE.parent.parent)
        self.assertIsNone(plain.census_source)
        self.assertNotIn('--nofile=4096', runner.launch_limits('6,7', plain.app_nofile)[1])

    def test_receipt_admission_requires_a_matching_xct_config_for_xct_hosts(self):
        with tempfile.TemporaryDirectory() as scratch:
            app = Path(scratch)
            receipt = app / 'receipt.json'
            for kind in ('existing-real-demoapp-simulator-product-input', 'frostline-generic-simulator-app-input'):
                receipt.write_text(json.dumps({'kind': kind}))
                self.assertEqual(runner.app_launch_receipt(app, digest(receipt), None, {}), ({'kind': kind}, None))
            receipt.write_text(json.dumps({'kind': 'frostline-xctest-host-input'}))
            pin = digest(receipt)
            with self.assertRaises(AssertionError):
                runner.app_launch_receipt(app, pin, None, {})
            xct_path = app / 'xct.json'
            config = {'app_receipt_sha256': pin, 'mode': 'logic'}
            xct_path.write_text(json.dumps(config))
            record = {}
            body, xct = runner.app_launch_receipt(app, pin, xct_path, record)
            self.assertEqual(body['kind'], 'frostline-xctest-host-input')
            self.assertEqual(xct, config)
            self.assertEqual(record['xct'], dict(config, config=str(xct_path), config_sha256=digest(xct_path)))
            with self.assertRaises(AssertionError):
                runner.app_launch_receipt(app, '0' * 64, xct_path, {})
            xct_path.write_text(json.dumps(dict(config, app_receipt_sha256='0' * 64)))
            with self.assertRaises(AssertionError):
                runner.app_launch_receipt(app, pin, xct_path, {})

    def test_host_and_logic_xct_argv_and_environment(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            app = root / 'App.app'
            view = root / 'sim'
            agent = view / 'Developer/Library/Xcode/Agents/xctest'
            agent.parent.mkdir(parents=True)
            agent.touch()
            copied = root / 'prefix/frostline-tests/Unit.xctest'
            darwin_app = '/Volumes/SystemRoot' + str(app)
            for mode in ('hosted', 'logic'):
                xct = {'mode': mode, 'env': {'XCT_CONFIG': '@SIMROOT@/Config'},
                       'child_env': {'DYLD_INSERT_LIBRARIES': '@APPDIR@/test.dylib', 'XCTestBundlePath': '@APP@/Unit.xctest'}}
                env = {'SIMULATOR_ROOT': str(view), 'FROSTLINE_CHILD_ENV_DYLD_INSERT_LIBRARIES': 'indium'}
                record = {'resource_view': {'view_root': str(view)}}
                actual = runner.configure_xct_launch(xct, ['mldr', str(app / 'App'), '@APP@/Unit.xctest'],
                                                     env, app, 'App', True, copied, record)
                expected_image = str(agent if mode == 'logic' else app / 'App')
                self.assertEqual(actual, ['mldr', expected_image, darwin_app + '/Unit.xctest'])
                self.assertEqual(record['xct_launch']['argv'], actual)
                self.assertEqual(record['xct_paths'], {'darwin_app': darwin_app, 'simulator_root': str(view)})
                self.assertEqual(env['FROSTLINE_CHILD_ENV_DYLD_INSERT_LIBRARIES'],
                                 'indium:/Volumes/SystemRoot' + str(root / 'test.dylib'))
                expected_bundle = '/Volumes/SystemRoot' + str(copied) if mode == 'hosted' else darwin_app + '/Unit.xctest'
                self.assertEqual(env['FROSTLINE_CHILD_ENV_XCTestBundlePath'], expected_bundle)
                key = 'FROSTLINE_CHILD_ENV_XCT_CONFIG' if mode == 'logic' else 'XCT_CONFIG'
                self.assertEqual(env[key], str(view / 'Config'))
                self.assertNotIn('FROSTLINE_CHILD_ENV_XCT_CONFIG' if mode == 'hosted' else 'XCT_CONFIG', env)

    def test_lab_census_is_linked_in_both_glass_modes(self):
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch)
            census_source = home / 'stack/tools/census.m'
            census_source.parent.mkdir(parents=True)
            census_source.write_text('/* test source */')
            config = runner.stack_config(home, home / 'stack/runner/run.py', installed=False, xctest=False)
            config = replace(config, source_root=SOURCE.parent.parent)
            prefix = home / 'prefix'
            flags = prefix / 'runtime-resources/System/Library/FeatureFlags/GlobalDisclosures.plist'
            flags.parent.mkdir(parents=True)
            flags.touch()
            parser = runner.launch_parser(config)
            launch_args = ['--core-record', 'core.json', '--core-sha256', 'core-sha', '--app-directory', 'Fixture.app',
                           '--runtime-composition', 'runtime.json', '--runtime-receipt', 'runtime-sha',
                           '--software-display', '--ui-observer', '--lab-census']
            for glass_flags, glass_objects in ((['--glass'], ['glass_hint.o', 'glass_probe.o']),
                                               ([], ['glass_shim.o'])):
                with self.subTest(glass=bool(glass_flags)):
                    args = parser.parse_args(launch_args + glass_flags)
                    commands = []
                    record = {}
                    objects = runner.compile_glass_observers(args, config, lambda *args: commands.append(args),
                                                             'clang', 'SDK', home, prefix, record)
                    self.assertEqual(objects, [home / name for name in [*glass_objects, 'census.o']])
                    self.assertEqual(commands[-1][0], 'lab-census-compile')
                    self.assertEqual(record['lab_census']['source_sha256'], digest(census_source))

    def test_census_command_and_dns_child_stop_record(self):
        with tempfile.TemporaryDirectory() as scratch:
            run = Path(scratch)
            source = run / 'census.m'
            source.touch()
            command = []
            record = {}
            obj = runner.compile_lab_census(lambda *args: command.append(args), 'clang', 'SDK', run, source, record)
            self.assertEqual(obj, run / 'census.o')
            self.assertEqual(command, [('lab-census-compile', [
                'clang', '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', 'SDK', '-fobjc-arc',
                '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-c', source, '-o', obj,
            ])])
            self.assertEqual(record['lab_census']['source_sha256'], digest(source))
            self.assertEqual(record['lab_census']['interval_seconds'], 60)
            # D314: the hold serve.py parks in is non-dumpable, so the tree's hidepid /proc hides it: the runner reads none of
            # it and signals its own child, whose SIGTERM path stops mdnsd and writes result.json
            serve = Mock(pid=400)
            with patch.object(Path, 'read_text', autospec=True, side_effect=FileNotFoundError) as reads, \
                    patch.object(runner.os, 'kill') as kill:
                runner.stop_xct_dns(serve, record)
            reads.assert_not_called()
            kill.assert_not_called()
            serve.send_signal.assert_called_once_with(runner.signal.SIGTERM)
            self.assertEqual(record['xct_dns_early_stop'], {'serve_pid': 400, 'sigterm': 'serve'})

    @unittest.skipUnless((FROZEN / 'ui-frame-probe/run.py').is_file()
                         and (SOURCE.parent.parent / 'ui-frame-probe/run.py').is_file(),
                         'the public export omits the lab UI-frame readers')
    def test_verdict10_and_provider_ui_readers_keep_receipt_contract(self):
        for root in (SOURCE.parent.parent, FROZEN):
            with self.subTest(root=root), tempfile.TemporaryDirectory() as scratch:
                transfer = Path(scratch)
                if root == FROZEN:
                    root = transfer / 'infra/runtime-verdict10'
                    copy_launch_infrastructure(root)
                    copy_frozen_admission(root)
                    frozen_reader = root / 'ui-frame-probe/run.py'
                    frozen_reader.parent.mkdir()
                    shutil.copyfile(FROZEN / 'ui-frame-probe/run.py', frozen_reader)
                reader = runner.load('ui_runtime_reader', root / 'ui-frame-probe/run.py')
                receipt = transfer / 'receipt.json'
                receipt.write_text(json.dumps({'manifest': {'sha256': reader.MANIFEST}}))
                harness = SimpleNamespace(LOCK={'runtime': {'transfer': str(transfer)}},
                                          load_manifest=lambda d, r: {'entry': 'synthetic'})
                formal = {'runtime': {'receipt_sha256': digest(receipt), 'manifest_sha256': reader.MANIFEST}}
                with patch.object(reader, 'RECEIPT', digest(receipt)):
                    actual = reader.selected_runtime(SimpleNamespace(runtime_composition=None), harness,
                                                     formal, transfer, None)
                    self.assertEqual(actual, dict(formal['runtime'], manifest={'entry': 'synthetic'}))
                    receipt.write_text('{}')
                    with self.assertRaises(AssertionError):
                        reader.selected_runtime(SimpleNamespace(runtime_composition=None), harness, formal, transfer, None)
