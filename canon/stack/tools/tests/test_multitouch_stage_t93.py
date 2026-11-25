"""Exercise caller-opened multitouch input through the shared-box service handler."""
import io
import os
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_client_outputs import FCL
from test_push_secrets import fl

GESTURE = b'{"fingers": [[[0, 1, 2], [100, 3, 4]]]}'


class MultitouchStage(unittest.TestCase):
    def run_main(self, argv: list[str], dispatch: Callable[..., SimpleNamespace]) -> int:
        with (
            patch.object(FCL.sys, 'argv', ['frostline'] + argv),
            patch.object(FCL, 'team_member', return_value=True),
            patch.object(FCL, 'stage_member_input_args', side_effect=lambda raw, argv: raw),
            patch.object(fl.G, 'detach_stdin'),
            patch.object(FCL, 'handover', side_effect=AssertionError('gesture path reached the normal sudo handover')),
            patch.object(FCL.subprocess, 'run', side_effect=dispatch),
            self.assertRaises(SystemExit) as result,
        ):
            FCL.main()
        code = result.exception.code
        assert isinstance(code, int)
        return code

    def test_private_member_file_reaches_service_and_plays(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            source = Path(home) / 'swipe.json'
            source.touch(mode=0o600)
            source.write_bytes(GESTURE)
            self.assertEqual(source.stat().st_mode & 0o777, 0o600)

            def dispatch(args: list[str], *, input: bytes, env: dict[str, str]) -> SimpleNamespace:
                self.assertEqual(args[args.index('multitouch'):], ['multitouch', '-', '--semantics', 'xctest'])
                self.assertNotIn(str(source), args)
                self.assertEqual(input, GESTURE)
                parsed = fl.parser(command='multitouch').parse_args(args[args.index('multitouch'):])
                stdin = io.TextIOWrapper(io.BytesIO(input))
                with (
                    patch.object(fl, 'MULTI', True),
                    patch.object(fl, 'GATED', False),
                    patch.object(fl, 'CALLER', 'member'),
                    patch.object(fl, 'OUTS', None),
                    patch.object(fl.USERS, 'is_admin', return_value=False),
                    patch.object(fl.USERS, 'stage_open', side_effect=AssertionError('service opened a path')),
                    patch.object(fl.sys, 'stdin', stdin),
                    patch.object(fl, 'live_session', return_value={}),
                    patch.object(fl, 'screen_size', return_value=(390, 844)),
                    patch.object(fl, 'scene_orientation', return_value='portrait'),
                    patch.object(fl, 'send_plan', return_value=(1, {'status': 'done'})) as send,
                    patch.object(fl.FRAME, 'plan_done', return_value=True),
                ):
                    fl._member_io(parsed)
                    result = fl.cmd_multitouch(parsed)
                send.assert_called_once()
                self.assertTrue(result['ok'])
                self.assertEqual(result['semantics'], 'xctest')
                self.assertEqual(result['duration_ms'], 100)
                return SimpleNamespace(returncode=0)

            self.assertEqual(self.run_main(['--json', 'multitouch', str(source), '--semantics', 'xctest'], dispatch), 0)

    def test_path_scanner_options_match_parser(self) -> None:
        parser = fl.parser(command='multitouch')
        actions = fl.CU._sub(parser).choices['multitouch']._actions
        self.assertEqual(
            set(FCL.MULTITOUCH_VALUE_OPTIONS),
            {flag for action in actions if action.nargs != 0 for flag in action.option_strings},
        )
        self.assertEqual(
            set(FCL.MULTITOUCH_SWITCHES),
            {flag for action in actions if action.nargs == 0 for flag in action.option_strings},
        )

    def test_options_before_path_and_end_of_options(self) -> None:
        self.assertEqual(FCL.multitouch_path_index(['--sem', 'xctest', '--', '-file']), 3)
        self.assertEqual(FCL.multitouch_path_index(['--surprise-key=key', '--no-wait', 'file']), 2)
        self.assertTrue(fl.G.needs_stdin(['multitouch', '--', '-']))

    def test_nonregular_and_oversized_sources_never_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            fifo = Path(home) / 'pipe'
            os.mkfifo(fifo)
            oversized = Path(home) / 'large'
            with oversized.open('wb') as f:
                f.truncate(fl.G.MULTITOUCH_INPUT_BYTES + 1)
            link = Path(home) / 'link'
            link.symlink_to(oversized)
            for source in (fifo, link, oversized):
                with self.subTest(source=source), patch.object(FCL, '_out_fail', return_value=125) as fail:
                    self.assertEqual(self.run_main(['multitouch', str(source)], self.fail), 125)
                    fail.assert_called_once()

    def test_service_caps_stdin(self) -> None:
        stdin = io.TextIOWrapper(io.BytesIO(b' ' * fl.G.MULTITOUCH_INPUT_BYTES + b'0'))
        with (
            patch.object(fl.sys, 'stdin', stdin),
            patch.object(fl, 'live_session', return_value={}),
            patch.object(fl, 'screen_size', return_value=(390, 844)),
            self.assertRaisesRegex(fl.Fail, 'exceeds 16 MiB'),
        ):
            fl.cmd_multitouch(SimpleNamespace(path='-'))
