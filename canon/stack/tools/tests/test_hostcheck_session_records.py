"""REVIEW-1746 S2: a session.json the one-time import could not take is kept beside where it was, and `doctor --host`
says so. Run: cd canon/stack/tools/tests && PYTHONPATH=.. python3 -m unittest test_hostcheck_session_records"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_hostcheck as HC  # noqa: E402


class KeptSessionRecords(unittest.TestCase):
    def test_records_the_import_kept_aside_are_reported_without_naming_devices(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as top:
            agent = Path(top)
            (agent / "devices" / "alice").mkdir(parents=True)
            (agent / "devices" / "alice" / "session.json").write_text("{}")
            self.assertEqual(HC.session_records_check(agent)["status"], "ok")
            for kept in (
                "devices/alice/session.json.not-imported",
                "devices/alice/session.json.not-imported.1",
                "session.json.not-imported",
            ):
                (agent / kept).write_text("{")
            row = HC.session_records_check(agent)
            self.assertEqual(row["status"], "warn")
            self.assertIn("3 session record(s)", row["saw"])
            self.assertIn("frostline-core", row["fix"])
            self.assertNotIn("alice", row["saw"] + row["fix"])
        self.assertEqual(HC.session_records_check(agent / "gone")["status"], "ok")


if __name__ == "__main__":
    unittest.main()
