"""frostline doctor --host: a member's serve port held by another account (REVIEW-1684b A4)."""

import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_hostcheck as HC  # noqa: E402

HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
UIDS = {"alice": 1001, "bob": 1002}


def row(port: int, uid: int, state: str = "0A") -> str:
    return f"   0: 0100007F:{port:04X} 00000000:0000 {state} 00000000:00000000 00:00000000 00000000  {uid:4d}        0 12345 1 0000000000000000 100 0 0 10 0\n"


class ServePortCheck(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "ports").write_text('{"alice": 7401, "bob": 7402}')
        (self.dir / "impl").write_text("go\n")
        self.tcp = [self.dir / "tcp", self.dir / "tcp6"]

    def run_check(self) -> dict[str, Any] | None:
        return HC.serve_port_check(
            str(self.dir / "ports"),
            str(self.dir / "impl"),
            tuple(str(p) for p in self.tcp),
            lambda n: UIDS[n],
        )

    def check(self) -> dict[str, Any]:
        r = self.run_check()
        assert r is not None
        return r

    def listen(self, *rows: str) -> None:
        self.tcp[0].write_text(HEADER + "".join(rows))

    def test_each_port_held_by_its_own_account_is_ok(self) -> None:
        self.listen(row(7401, 1001), row(7402, 1002))
        self.assertEqual(self.check()["status"], "ok")

    def test_a_port_nobody_listens_on_is_ok(self) -> None:
        self.listen()
        self.assertEqual(self.check()["status"], "ok")

    def test_another_uid_on_a_members_port_warns_and_names_both(self) -> None:
        self.listen(row(7401, 1002), row(7402, 1002))
        r = self.check()
        self.assertEqual(r["status"], "warn")
        self.assertIn("alice's port 7401 is held by uid 1002", r["saw"])
        self.assertNotIn("bob's port", r["saw"])
        self.assertIn("frostline-serve@alice", r["fix"])

    def test_ipv6_listeners_count_and_connections_do_not(self) -> None:
        self.tcp[1].write_text(HEADER + row(7401, 1002).replace("0100007F", "0" * 32))
        self.listen(row(7402, 1001, state="01"))
        r = self.check()
        self.assertEqual(r["status"], "warn")
        self.assertIn("alice's port 7401", r["saw"])
        self.assertNotIn("bob's port", r["saw"])

    def test_no_check_unless_the_go_serve_is_selected_and_a_map_exists(self) -> None:
        self.listen(row(7401, 1002))
        (self.dir / "impl").write_text("python\n")
        self.assertIsNone(self.run_check())
        (self.dir / "impl").unlink()
        self.assertIsNone(self.run_check())
        (self.dir / "impl").write_text("go\n")
        (self.dir / "ports").unlink()
        self.assertIsNone(self.run_check())


if __name__ == "__main__":
    unittest.main()
