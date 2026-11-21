"""Eval run 1, S4: three raw exception texts reached the agent (KeyError('still_region') twice, ValueError("verb '--help' is not available
through cli") once). No error an agent can see is an exception name and a repr, or the bare words "failed" / "Service failed". Each of the
three is a test, the formatters are tested for every common exception type, and a static check keeps repr(e) out of message fields.
Run: python3 -m unittest canon/stack/tools/tests/test_error_texts.py"""
from _scratch import scratch_dir
import importlib.util
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-errtxt-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline as F   # noqa: E402
import frostline_errors as ERR   # noqa: E402

BARE = re.compile(r"^\s*(\w+\.)*\w*(Error|Exception|Exit)\(|^\s*(Service )?failed\.?\s*$", re.I)


def load_mcp():
    spec = importlib.util.spec_from_file_location('frostline_mcp_errtxt', HERE / 'frostline_mcp.py')
    mcp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp)
    return mcp


class Texts(unittest.TestCase):
    def test_the_formatter_never_returns_a_repr_or_a_bare_failure(self):
        for exc in (KeyError('still_region'), AttributeError("'NoneType' object has no attribute 'get'"), TypeError('x'), IndexError('list index out of range'),
                    ValueError('bad'), RuntimeError('boom'), OSError(5, 'Input/output error'), ZeroDivisionError('division by zero'), KeyError()):
            with self.subTest(exc=repr(exc)):
                msg, extra = ERR.unexpected(exc, 'wait-stable')
                self.assertFalse(BARE.search(msg), msg)
                self.assertIn('wait-stable', msg)
                self.assertIn('Frostline fault', msg)
                self.assertIn('frostline report', extra['next'])
        msg, _ = ERR.unexpected(KeyError('still_region'), 'wait-stable')
        self.assertIn('a value was missing: still_region', msg)

    def test_an_animating_screen_with_no_moving_tile_has_a_still_region(self):
        """the KeyError('still_region') of wait_stable {ms: 1500, or_after: 8}"""
        w = {'moving': {'tiles': [], 'pct': 0.0}, 'animating': True, 'settled': False, 'changes': 3}
        with mock.patch.object(F, 'read_action_evidence', lambda s: None):
            out = F._moving_report({}, w, None)
        self.assertEqual(out['still_region'], [])

    def test_cli_with_a_flag_first_says_what_to_do(self):
        """the ValueError("verb '--help' is not available through cli")"""
        mcp = load_mcp()
        for argv in (['--help'], ['-h'], ['help me'], ['--verbose', 'look']):
            with self.subTest(argv=argv):
                result = mcp.call_tool('cli', {'argv': argv})
                record = json.loads(result['content'][-1]['text'].splitlines()[-1])
                self.assertFalse(record['ok'])
                self.assertFalse(BARE.search(record['message']), record['message'])
                self.assertNotIn('ValueError(', record['message'])
                self.assertIn('help tool', record['message'])
                self.assertEqual(record['next']['tool'], 'help')

    def test_a_wrong_kind_of_argument_is_a_sentence(self):
        mcp = load_mcp()
        self.assertNotIn('TypeError(', mcp.usage_message('tap', TypeError("'<' not supported between instances of 'str' and 'int'")))
        self.assertIn('wrong kind', mcp.usage_message('tap', TypeError('x')))
        self.assertEqual(mcp.usage_message('cli', ValueError('argv must be a list')), 'argv must be a list')

    def test_no_message_field_is_filled_with_a_repr(self):
        pattern = re.compile(r"""['"]message['"]\s*:\s*repr\(|message\s*=\s*repr\(""")
        for name in ('frostline.py', 'frostline_mcp.py', 'frostline_client.py', 'frostline_client_main.py', 'frostline_view.py', 'frostline_serve.py', 'frostline_mcp_member.py'):
            text = (HERE / name).read_text()
            self.assertIsNone(pattern.search(text), '%s fills an error message with repr(): use ERR.unexpected or str(e)' % name)

    def test_the_generic_handler_uses_the_formatter(self):
        src = (HERE / 'frostline.py').read_text()
        self.assertIn("msg, extra = ERR.unexpected(e, a.cmd)", src)
        self.assertNotIn("'message': repr(e)[:500]", src)


if __name__ == '__main__':
    unittest.main()
