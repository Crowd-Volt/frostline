"""lane net-replay r2 (root ruling C, REVIEW-1285 finding 13): frostline_netlock.py, the replay egress lock, with a fake nft and
a fake cgroup root. The real rule is measured on a device box."""

from __future__ import annotations

import io
import json
import os
import sys
import threading
import unittest
from pathlib import Path
from typing import Any

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_netlock as L  # noqa: E402


class FakeNft:
    def __init__(self, fail_add: bool = False) -> None:
        self.rules_: dict[int, tuple[str, str, int]] = {}
        self.next = 10
        self.fail_add = fail_add
        self.deleted: list[int] = []
        self.tables = 0

    def ensure_table(self) -> None:
        self.tables += 1

    def add(self, text: str) -> int:
        if self.fail_add:
            raise L.Refused("nft add rule: Operation not permitted")
        self.next += 1
        self.rules_[self.next] = (text, text.split('comment "')[1].rstrip('"'), 0)
        return self.next

    def rules(self) -> list[tuple[int, str, int]]:
        return [(h, c, p) for h, (t, c, p) in self.rules_.items()]

    def delete(self, handle: int) -> None:
        self.deleted.append(handle)
        self.rules_.pop(handle, None)


class NetLock(unittest.TestCase):
    def setUp(self) -> None:
        self.root = scratch_dir(cleanup=self.addCleanup, prefix="fl-netlock-")
        self.cg = "/user.slice/user-999.slice/app.slice/ios-linux-app-h85-I-x.service"
        os.makedirs(self.root + self.cg)

    def run_lock(
        self,
        nft: L.RuleBackend,
        cgroup: str | None = None,
        uid: int | None = None,
        stdin_text: str = "",
    ) -> tuple[int | None, list[dict[str, Any]]]:
        r, w = os.pipe()
        os.write(w, stdin_text.encode())
        os.close(w)
        out = io.StringIO()
        with os.fdopen(r) as stdin:
            rc = L.lock(
                cgroup or self.cg,
                os.getuid() if uid is None else uid,
                nft=nft,
                stdin=stdin,
                out=out,
                root=self.root,
                poll_s=0.05,
            )
        return rc, [json.loads(line) for line in out.getvalue().splitlines()]

    def test_rules_are_reject_only_for_the_cgroup_and_removed_at_the_end(self) -> None:
        nft = FakeNft()
        rc, lines = self.run_lock(nft)
        self.assertEqual(rc, 0)
        self.assertEqual(lines[0], {"locked": True, "rules": 2})
        self.assertEqual(lines[-1], {"locked": False, "blocked": 0, "end": "stdin"})
        self.assertEqual(nft.rules(), [])
        self.assertEqual(sorted(nft.deleted), [11, 12])
        texts = L.rule_texts(self.cg.strip("/"), 5, "fl-netlock pid=1 start=2 uid=3")
        self.assertTrue(
            all(
                t.startswith(
                    'socket cgroupv2 level 5 "user.slice/user-999.slice/app.slice/'
                )
                for t in texts
            )
        )
        self.assertTrue(
            all(" counter reject comment " in t and "accept" not in t for t in texts)
        )
        self.assertIn("ip daddr != 127.0.0.0/8", texts[0])
        self.assertIn("ip6 daddr != ::1", texts[1])

    def test_counts_reported_and_cgroup_gone_ends_it(self) -> None:
        nft = FakeNft()
        r, w = os.pipe()
        out = io.StringIO()

        def bump() -> None:
            import time

            for _ in range(100):
                if nft.rules_:
                    break
                time.sleep(0.01)
            for h in nft.rules_:
                text, comment, _ = nft.rules_[h]
                nft.rules_[h] = (text, comment, 3)
            time.sleep(0.2)
            os.rmdir(self.root + self.cg)

        t = threading.Thread(target=bump)
        t.start()
        with os.fdopen(r) as stdin:
            rc = L.lock(
                self.cg,
                os.getuid(),
                nft=nft,
                stdin=stdin,
                out=out,
                root=self.root,
                poll_s=0.05,
            )
        t.join()
        os.close(w)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertIn({"blocked": 6}, lines)
        self.assertEqual(
            lines[-1], {"locked": False, "blocked": 6, "end": "cgroup-gone"}
        )
        self.assertEqual(rc, 0)

    def test_refused_not_yours_link_or_bad_path_and_fail_closed(self) -> None:
        self.assertEqual(
            self.run_lock(FakeNft(), uid=os.getuid() + 1)[1],
            [{"locked": False, "error": f"cgroup {self.cg} is not yours"}],
        )
        os.symlink(self.root + "/user.slice", self.root + "/link.slice")
        for bad in (
            "/link.slice/user-999.slice",
            "/user.slice/../etc",
            "relative",
            '/a"b',
            "/nope.slice",
        ):
            rc, lines = self.run_lock(FakeNft(), cgroup=bad)
            self.assertEqual((rc, lines[0]["locked"]), (2, False), bad)
        rc, lines = self.run_lock(FakeNft(fail_add=True))
        self.assertEqual(
            (rc, lines),
            (1, [{"locked": False, "error": "nft add rule: Operation not permitted"}]),
        )

    def test_sweep_removes_dead_helpers_rules_only(self) -> None:
        nft = FakeNft()
        me = L.start_time(os.getpid())
        assert me is not None
        nft.rules_ = {
            1: ("x", f"fl-netlock pid={os.getpid()} start={me} uid=1", 0),
            2: ("y", f"fl-netlock pid={os.getpid()} start={me + 1} uid=1", 0),
            3: ("z", "someone else", 0),
        }
        self.assertEqual(L.sweep(nft), 1)
        self.assertEqual(sorted(nft.rules_), [1, 3])

    def test_mount_helper_routes_the_verb(self) -> None:
        src = (HERE / "frostline_mount.py").read_text()
        self.assertIn("if argv[:1] == ['net-lock']:", src)
        self.assertIn("from frostline_netlock import main as net_lock", src)


if __name__ == "__main__":
    unittest.main()
