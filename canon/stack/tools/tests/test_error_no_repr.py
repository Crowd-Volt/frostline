"""Eval run 1, S4: three raw exception texts reached the agent (KeyError('still_region') twice, ValueError("verb '--help' is not available
through cli") once). No error an agent can see is an exception name and a repr, or the bare words "failed" / "Service failed". Each of the
three is a test, the formatters are tested for every common exception type, and a static check keeps repr(e) out of message fields.
Run: python3 -m unittest canon/stack/tools/tests/test_error_texts.py"""

import os
import re
import sys
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-errtxt-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_corecall as CC  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_sessions as SS  # noqa: E402

BARE = re.compile(
    r"^\s*(\w+\.)*\w*(Error|Exception|Exit)\(|^\s*(Service )?failed\.?\s*$", re.I
)


class Texts(unittest.TestCase):
    def test_the_formatter_never_returns_a_repr_or_a_bare_failure(self):
        for exc in (
            KeyError("still_region"),
            AttributeError("'NoneType' object has no attribute 'get'"),
            TypeError("x"),
            IndexError("list index out of range"),
            ValueError("bad"),
            RuntimeError("boom"),
            OSError(5, "Input/output error"),
            ZeroDivisionError("division by zero"),
            KeyError(),
        ):
            with self.subTest(exc=repr(exc)):
                msg, extra = ERR.unexpected(exc, "wait-stable")
                self.assertFalse(BARE.search(msg), msg)
                self.assertIn("wait-stable", msg)
                self.assertIn("Frostline fault", msg)
                self.assertEqual(
                    extra["next"].said()["next"], "frostline report --out /tmp"
                )
        msg, _ = ERR.unexpected(KeyError("still_region"), "wait-stable")
        self.assertIn("a value was missing: still_region", msg)

    def test_a_core_that_gave_no_answer_is_no_fault_to_report(self) -> None:
        """a slow disk: "This is a Frostline fault", and the next step was a report"""
        for cause, says in (
            (TimeoutError("timed out"), "did not answer in time. It runs"),
            (ConnectionRefusedError(111, "Connection refused"), "took no call"),
        ):
            call = CC.CoreCallError(5, f"the session store did not answer: {cause}")
            call.__cause__ = cause
            exc = SS.SessionStoreError(5, str(call))
            exc.__cause__ = call
            msg, extra = ERR.unexpected(exc, "up")
            self.assertIn(says, msg)
            self.assertNotIn("Frostline fault", msg)
            self.assertIn(
                "SessionStoreError", msg
            )  # a cache build knows a lost core by it
            self.assertEqual(extra["next"].said()["next"], "frostline status")

    def test_no_message_field_is_filled_with_a_repr(self):
        pattern = re.compile(r"""['"]message['"]\s*:\s*repr\(|message\s*=\s*repr\(""")
        for name in ("frostline.py", "frostline_client.py", "frostline_client_main.py"):
            text = (HERE / name).read_text()
            self.assertIsNone(
                pattern.search(text),
                "%s fills an error message with repr(): use ERR.unexpected or str(e)"
                % name,
            )

    def test_the_generic_handler_uses_the_formatter(self):
        src = (HERE / "frostline_core.py").read_text()
        self.assertIn("msg, extra = ERR.unexpected(e, a.cmd)", src)
        self.assertNotIn("'message': repr(e)[:500]", src)


if __name__ == "__main__":
    unittest.main()
