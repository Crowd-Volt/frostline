import argparse
from contextlib import AbstractContextManager
import collections
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from tests.test_flow_maestro import F, M
import session_store_fake as SSF  # noqa: E402



def tree(path: Path) -> AbstractContextManager[object]:
    """the folder the core extracted a flow into, and a dry-run plan's bounded reading of it"""
    return mock.patch.multiple(F, FLOW_CORE_TREE=Path(path).parent, FLOW_BOUNDED=True)


class FlowRedaction(unittest.TestCase):
    def test_unicode_short_quote_secrets_preserve_structure(self):
        runner = F._FlowRun(lambda cmd: None, M.Env({'A': 'sëcret', 'B': '42', 'C': '"\\'}))
        row = {'42': ['sëcret 42 "\\', 42, None]}
        self.assertEqual(runner.red(row), {'<redacted>': ['<redacted> <redacted> <redacted>', '<redacted>', None]})

    def test_parse_error_and_metadata_paths_redacted(self):
        a = argparse.Namespace(env_file=[], env=['X=sëcret', 'N=42'], file='sëcret42.yaml', app_id=None, dry_run=True)
        with mock.patch.object(F, 'flow_load', side_effect=F.FlowSpecError('bad sëcret42')):
            with self.assertRaises(F.Fail) as caught:
                F.cmd_flow(a)
        self.assertNotIn('sëcret', caught.exception.message)
        self.assertNotIn('42', json.dumps(caught.exception.extra))
        header = {'_stats': {'files': ['sëcret42'], 'commands': {}}, '_alias': 'sëcret42', 'name': 'sëcret42'}
        with mock.patch.object(F, 'flow_load', return_value=(header, [])):
            self.assertNotIn('sëcret', json.dumps(F.cmd_flow(a), ensure_ascii=False))

    def test_complete_report_redacted_before_write(self):
        with tempfile.TemporaryDirectory() as d:
            a = argparse.Namespace(env_file=[], env=['X=sëcret', 'N=42'], file='sëcret42.yaml', app_id=None,
                                   dry_run=False, output=d)
            header = {'_stats': {'files': ['sëcret42'], 'commands': {}}, '_alias': 'sëcret42',
                      'name': 'sëcret42', 'appId': 'sëcret42'}
            with mock.patch.object(F, 'flow_load', return_value=(header, [])), \
                    mock.patch.object(F, 'read_session', return_value={}), \
                    mock.patch.object(F, 'live_session', return_value={}):
                report = F.cmd_flow(a)
            self.assertNotIn('sëcret', (Path(d) / 'report.json').read_text())
            self.assertNotIn('42', json.dumps(report))

    def test_resident_expression_errors_report_positions_without_excerpts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'plan.yaml'
            secret = 'SUPER_SECRET_TOKEN_999'
            args = argparse.Namespace(file=str(path), app_id=None, app=None, dry_run=True,
                                      env=[], env_file=['-'])
            for expression in ('A' * 25 + '${' + secret, '${@' + secret + '}'):
                with self.subTest(expression=expression), tree(path), \
                        mock.patch.object(F, 'flow_env_file', return_value={'TOKEN': secret}), \
                        mock.patch.object(F, 'read_session', return_value=None):
                    path.write_text('- tapOn: ' + json.dumps(expression))
                    with self.assertRaises(F.Fail) as caught:
                        F.cmd_flow(args)
                    self.assertIn('at character', caught.exception.message)
                    self.assertNotIn('SUPER', caught.exception.message)

    def test_dry_run_of_a_cold_launch_needs_no_app(self) -> None:
        """ci-proof-01 F7: `test flow --dry-run` checks the file only; it refused a flow that launches its app without --app"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'login.yaml'
            path.write_text('appId: com.example\n---\n- launchApp\n- tapOn: Login\n')
            args = argparse.Namespace(file=str(path), app_id=None, app=None, dry_run=True, env=[], env_file=[])
            with tree(path), mock.patch.object(F, 'read_session', return_value=None):
                report = F.cmd_flow(args)
            self.assertTrue(report['ok'] and report['dry_run'] and report['steps'] == 2, report)

    def test_redacts_bytes_in_diagnostics(self) -> None:
        self.assertEqual(M.redact_values(b'known-secret', ['known-secret']), '<redacted>')

    def test_real_flow_transcript_excludes_raw_environment_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            SSF.STORE.put('@solo', {'run': str(run)})
            args = ['test', 'flow', '--env=KEY=inline-fixture', '--env', 'OTHER=separate-fixture',
                    '-eSHORT=short-fixture', 'plan.yaml']
            result = {'cmd': 'flow', 'ok': True}
            with mock.patch.dict(F.CALL, {'argv': args}):
                F.transcript(result)
                self.assertEqual(F.CALL['argv'], args)
            entry = json.loads((run / 'agent-calls.jsonl').read_text())
            self.assertEqual(entry['argv'], ['test', 'flow'])
            self.assertEqual(entry['result'], result)

    def test_dry_run_does_not_create_session_transcript(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            SSF.STORE.put('@solo', {'run': str(run)})
            args = ['test', 'flow', '--dry-run', '--env=KEY=secret-fixture', 'plan.yaml']
            with mock.patch.dict(F.CALL, {'argv': args}):
                F.transcript({'cmd': 'flow', 'dry_run': True})
            self.assertFalse((run / 'agent-calls.jsonl').exists())


class ResidentPlan(unittest.TestCase):
    def test_yaml_composition_limits_and_tags(self) -> None:
        for yaml, expected in (
            ('- &anchor assertTrue', 'anchors'),
            ('- *alias', 'aliases'),
            ('- {<<: {key: value}}', 'merges'),
            ('[' * 65 + 'null' + ']' * 65, 'nesting'),
            ('[' + 'null,' * 50_000 + ']', 'node limit'),
            ('--- null\n--- null\n--- null', 'two YAML documents'),
            ('- !!float .inf', 'finite numbers'),
            ('- !!binary U0VDUkVU', 'unsupported YAML tag'),
            ('- !!timestamp 2026-11-24', 'unsupported YAML tag'),
            ('- !!set {secret: null}', 'unsupported YAML tag'),
            ('- !!omap [{secret: value}]', 'unsupported YAML tag'),
            ('- !!pairs [{secret: value}]', 'unsupported YAML tag'),
            ('- !!value =', 'unsupported YAML tag'),
            ('- !!int 1:30', 'tagged base-60'),
            ('- !!float 1:30.5', 'tagged base-60'),
        ):
            with self.subTest(expected=expected), self.assertRaisesRegex(F.FlowSpecError, expected):
                F._flow_yaml_documents(yaml, Path("/fixture.yml"), bounded=True)
        self.assertEqual(F._flow_yaml_documents('- assertTrue: true', Path('/fixture.yml'), bounded=True),
                         [[{'assertTrue': True}]])

    def test_plan_resolves_maestro_plain_scalars_as_strings(self) -> None:
        # 0123 was typed as 83, 1.10 as 1.1 and yes as True
        for scalar in ('2026-11-24', '=', '1:1:1', '12:30.5', '0123', '007', '1.10', '1_000', '0x1F', '+4915', '.5', '.inf', 'yes', 'No', 'on', 'OFF', 'y'):
            for bounded in (True, False):
                with self.subTest(scalar=scalar, bounded=bounded):
                    self.assertEqual(
                        F._flow_yaml_documents(f'- inputText: {scalar}', Path('/fixture.yml'), bounded=bounded),
                        [[{'inputText': scalar}]],
                    )

    def test_plain_numbers_and_true_and_false_are_what_they_were(self) -> None:
        self.assertEqual(F._flow_yaml_documents('[5, -5, 0, 1.5, true, False, TRUE, null, ~]', Path('/fixture.yml'), bounded=True),
                         [[5, -5, 0, 1.5, True, False, True, None, None]])

    def test_a_key_is_its_text(self) -> None:
        """Maestro's own way to write a condition was refused: its key was read as a boolean"""
        for bounded in (True, False):
            self.assertEqual(F._flow_yaml_documents('{true: a, on: b, no: c, 4: d}', Path('/fixture.yml'), bounded=bounded), [{'true': 'a', 'on': 'b', 'no': 'c', '4': 'd'}])

    def test_switches_are_booleans_whatever_word_they_have(self) -> None:
        def step(text: str) -> object:
            raw = F._flow_yaml_documents(text, Path('/fixture.yml'), bounded=True)[0]
            return F.flow_parse(raw, Path('/fixture.yml'), [], {}, {'files': 1, 'commands': collections.Counter()}, {})[0]['arg']
        self.assertEqual(step('- launchApp: {stopApp: no, clearState: "yes", arguments: {clearState: no, on: yes}}'),
                         {'stopApp': False, 'clearState': True, 'arguments': {'clearState': 'no', 'on': 'yes'}})
        self.assertEqual(step('- tapOn: {text: Yes, enabled: "false", below: {text: No, enabled: on}}'), {'text': 'Yes', 'enabled': False, 'below': {'text': 'No', 'enabled': True}})
        self.assertEqual(step('- assertVisible: On'), {'text': 'On'})
        self.assertEqual(F.flow_switches({'optional': '${X}'}), {'optional': '${X}'}, 'known when it runs')

    def test_regex_literal_has_unambiguous_bracket_parsing(self) -> None:
        for literal in (r'/[a-z]+/g', r'/a\/b/', r'/[/]/'):
            with self.subTest(literal=literal):
                self.assertEqual(M._tokens(literal)[0][0], 're')
        program = """import frostline_maestro as maestro
try:
    maestro._tokens('/' + '[]' * 40)
except maestro.ExprError:
    pass
else:
    raise AssertionError('unterminated regex accepted')
"""
        tools = Path(__file__).resolve().parents[1]
        subprocess.run([sys.executable, '-B', '-c', program], cwd=tools, check=True, timeout=5)

    def test_inventory_errors_are_usage_errors(self) -> None:
        args = argparse.Namespace(file='/caller/plan.yaml', app_id=None, app=None, dry_run=True, env=[], env_file=[])
        header = {'_stats': {'files': 1, 'commands': {}}, '_alias': None}
        with mock.patch.object(F, 'flow_load', return_value=(header, [])), \
                mock.patch.object(M, 'names_used', side_effect=M.ExprError('flow variable inventory exceeds traversal limit')), \
                self.assertRaises(F.Fail) as failed:
            F.cmd_flow(args)
        self.assertEqual(failed.exception.kind, 'usage')
        self.assertIn('inventory exceeds traversal limit', failed.exception.message)

    def test_plan_diagnostics_use_the_callers_filename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            plan_path = Path(directory) / 'visual-coverage.yaml'
            args = argparse.Namespace(file=str(plan_path), app_id=None, app=None, dry_run=True, env=[], env_file=[])
            outputs = {str(plan_path.parent): '/caller'}
            for contents in ('- [', 'not a flow', '- unknownCommand'):
                with self.subTest(contents=contents), tree(plan_path), \
                        mock.patch.object(F, 'PRIVATE_PATHS', outputs), mock.patch.object(F, 'read_session', return_value=None), \
                        self.assertRaises(F.Fail) as failed:
                    plan_path.write_text(contents)
                    F.cmd_flow(args)
                self.assertIn('visual-coverage.yaml', failed.exception.message)
                self.assertNotIn(directory, failed.exception.message)

    def test_plan_refuses_dynamic_or_executable_steps(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'plan.yaml'
            args = argparse.Namespace(file=str(path), app_id=None, app=None, dry_run=True,
                                      env=[], env_file=[])
            for body in (
                '- runFlow: "${FILE}"',
                '- runScript: sub.js',
                '- evalScript: "${CODE}"',
                'name: 7\n---\n- assertTrue: true',
                'appId: false\n---\n- assertTrue: true',
            ):
                with self.subTest(body=body), tree(path), mock.patch.object(F, 'read_session', return_value=None):
                    path.write_text(body)
                    with self.assertRaises(F.Fail) as caught:
                        F.cmd_flow(args)
                    self.assertEqual(caught.exception.kind, 'unsupported')

    def test_a_flow_reads_only_the_files_of_its_own_folder(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / 'flow'
            folder.mkdir()
            path = folder / 'plan.yaml'
            (folder / 'sub.yaml').write_text('- back')
            (Path(directory) / 'outside.yaml').write_text('- back')
            args = argparse.Namespace(file=str(path), app_id=None, app=None, dry_run=True, env=[], env_file=[])
            with tree(path), mock.patch.object(F, 'read_session', return_value=None):
                path.write_text('- runFlow: sub.yaml')
                self.assertEqual(F.cmd_flow(args)['files'], 2)
                path.write_text('- runFlow: ../outside.yaml')
                with self.assertRaises(F.Fail) as caught:
                    F.cmd_flow(args)
                self.assertEqual(caught.exception.kind, 'unsupported')
                self.assertIn("outside the flow's folder", caught.exception.message)

    def test_parser_limits_inline_and_selector_depth_and_total_commands(self) -> None:
        with mock.patch.object(F, 'FLOW_BOUNDED', True), \
                mock.patch.object(F, 'FLOW_MAX_DEPTH', 2), mock.patch.object(F, 'FLOW_MAX_STEPS', 3):
            from collections import Counter

            def parse(items: list[object]) -> object:
                return F.flow_parse(items, Path('/fixture.yml'), [], {}, {'commands': Counter()}, {})

            with self.assertRaisesRegex(F.FlowSpecError, 'inline command nesting'):
                parse([{'runFlow': {'commands': [{'retry': {'commands': [{'assertTrue': True}]}}]}}])
            with self.assertRaisesRegex(F.FlowSpecError, 'selector nesting'):
                parse([{'tapOn': {'above': {'below': {'text': 'fixture'}}}}])
            with self.assertRaisesRegex(F.FlowSpecError, 'command limit'):
                parse([{'assertTrue': True}] * 4)

    def test_inventory_handles_cycles_and_limits_traversal(self) -> None:
        value = ['${VAR}']
        value.append(value)
        self.assertEqual(M.names_used(value), {'VAR'})
        nested: object = '${VAR}'
        for _ in range(66):
            nested = [nested]
        with self.assertRaisesRegex(M.ExprError, 'traversal limit'):
            M.names_used(nested)
        with self.assertRaisesRegex(M.ExprError, 'traversal limit'):
            M.names_used([None] * 50_001)

    def test_dry_run_never_reads_the_live_session_for_evidence(self) -> None:
        words = ['test', 'flow', '--dry-run', '/fixture.yml']
        bounds = []
        with mock.patch.object(F, 'ARGV', words), \
                mock.patch.object(F, 'RUN_OWNER_ONLY', False), \
                mock.patch.object(F, '_core_io'), mock.patch.object(F, 'read_session', return_value={}), \
                mock.patch.object(F, 'live_session') as live, mock.patch.object(F, 'emit'), \
                mock.patch.object(F, 'flow_load', return_value=({'_stats': {'files': 1, 'commands': {}}, '_alias': None}, [])), \
                mock.patch.object(F.G, 'arm', side_effect=lambda cmd, limit, *unused: bounds.append((cmd, limit)) or (lambda: None)), \
                mock.patch.dict(os.environ), self.assertRaises(SystemExit) as finished:
            F.main()   # main() sets this command's environment for its children (_enter_cli): the next module never sees it
        self.assertEqual(finished.exception.code, 0)
        live.assert_not_called()
        self.assertEqual(bounds, [('flow', 30.0)])

    def test_yaml_feature_refusals_are_usage_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'plan.yaml'
            path.write_text('- &sample assertTrue')
            with tree(path), self.assertRaises(F.Fail) as caught:
                F.cmd_flow(argparse.Namespace(file=str(path), app=None, app_id=None, dry_run=True))
            self.assertEqual(caught.exception.kind, 'flow-invalid')
            self.assertIn('anchors', caught.exception.message)

    def test_short_reads_do_not_change_the_plan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'plan.yaml'
            path.write_text('---\n- assertTrue: true\n')
            read = F.os.read

            def short_read(fd: int, size: int) -> bytes:
                return read(fd, min(size, 5))

            with tree(path), mock.patch.object(F.os, 'read', short_read):
                self.assertEqual(F._flow_docs(path), ({}, [{'assertTrue': True}]))
