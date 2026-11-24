"""Run policy, broker allowlists and caller admission."""

import contextlib
import io
import json
import os
import stat
import struct
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))

import frostline_run as RUN  # noqa: E402 - test imports from the tools directory


def _root_lstat(path: Path) -> os.stat_result:
    """lstat for a root-owned 0644 policy file inside a root-owned 0755 directory; the parsing stays real."""
    kind, mode = (stat.S_IFDIR, 0o755) if path.is_dir() else (stat.S_IFREG, 0o644)
    return os.stat_result((kind | mode, 0, 0, 1, 0, 0, 3, 0, 0, 0))


class RunPolicy(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.td.name})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_single_owner_on_team_off_by_default(self) -> None:
        missing = Path(self.td.name) / "no-such-policy"
        ok_s, _, src_s = RUN.policy_status(multi_user=False, policy_file=missing)
        self.assertTrue(ok_s)
        self.assertEqual(src_s, "single-default-on")
        ok_t, msg_t, src_t = RUN.policy_status(multi_user=True, policy_file=missing)
        self.assertFalse(ok_t)
        self.assertEqual(src_t, "team-default-off")
        self.assertIn(str(missing), msg_t)

    def test_policy_file_validates_owner_mode_and_content(self) -> None:
        p = Path(self.td.name) / "run-policy"
        p.write_text("on goru\n")
        os.chmod(p, 0o644)
        # Non-root owner fails closed when uid != 0
        if os.geteuid() != 0:
            ok, msg, _ = RUN.policy_status(multi_user=True, policy_file=p)
            self.assertFalse(ok)
            self.assertIn("root-owned", msg)

        # Simulate root-owned 0644 file for on / off / garbage / group-writable
        fake_stat_ok = os.stat_result((stat.S_IFREG | 0o644, 0, 0, 1, 0, 0, 3, 0, 0, 0))
        fake_stat_w = os.stat_result((stat.S_IFREG | 0o664, 0, 0, 1, 0, 0, 3, 0, 0, 0))
        parent = os.stat_result((stat.S_IFDIR | 0o755, 0, 0, 1, 0, 0, 3, 0, 0, 0))
        with mock.patch.object(Path, "lstat", side_effect=[parent, fake_stat_ok] * 3):
            self.assertEqual(RUN.policy_status(True, p)[:1], (True,))
            p.write_text("off\n")
            self.assertEqual(RUN.policy_status(False, p)[:1], (False,))
            p.write_text("maybe\n")
            self.assertEqual(RUN.policy_status(True, p)[:1], (False,))
        with mock.patch.object(Path, "lstat", side_effect=[parent, fake_stat_w]):
            self.assertEqual(RUN.policy_status(True, p)[:1], (False,))

        # Symlink fails closed
        link = Path(self.td.name) / "run-link"
        link.symlink_to(p)
        with mock.patch.object(Path, "lstat", side_effect=[parent, link.lstat()]):
            ok_l, msg_l, _ = RUN.policy_status(True, link)
        self.assertFalse(ok_l)
        self.assertIn("symlink", msg_l)

    def test_preflight_errors_share_the_result_budget(self) -> None:
        cli = mock.Mock()
        long_error = "Ω" * 2550
        with mock.patch.object(
            RUN, "policy_status", return_value=(False, long_error, "policy-error")
        ):
            result = RUN.run_script("console.log(1)", cli, out_tokens=256)
        self.assertEqual(result["error"], "disabled")
        self.assertTrue(result["truncated"])
        self.assertLessEqual(RUN.result_size(result), 256)
        cli.assert_not_called()

    def test_caller_permission_error_shares_the_result_budget(self) -> None:
        import frostline_client_main as client
        import frostline_users as member
        import frostline_users as users

        output = io.StringIO()
        with (
            mock.patch.object(member, "member_process_problem", return_value=None),
            mock.patch.object(users, "multi_user", return_value=True),
            mock.patch.object(
                RUN, "policy_status", return_value=(True, "", "explicit-on")
            ),
            mock.patch.object(client, "run_device", side_effect=ValueError("Ω" * 2550)),
            mock.patch.object(RUN, "run_script") as script,
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            rc = client.run_as_caller(
                ["run", "-c", "print(1)", "--out-tokens", "256"], True, False
            )
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(output.getvalue())["error"], "permission")
        self.assertLessEqual(len(output.getvalue().rstrip().encode()), 256)
        script.assert_not_called()

    def test_minimum_budget_covers_the_full_failure_record(self) -> None:
        result = RUN.cap_result(
            dict(
                ok=False,
                cmd="run",
                run_id="r-0123456789ab",
                stdout="Ω" * 200,
                calls=2000,
                trace=[{"verb": "rows", "ms": 98}] * 2000,
                truncated=False,
                wall_ms=123456.7,
                error="E" * 40,
                message="Ω" * 2500,
                line=10,
            ),
            256,
        )
        self.assertFalse(result["ok"])
        self.assertTrue(result["truncated"])
        self.assertEqual(result["error"], "E" * 40)
        self.assertEqual(result["trace_omitted"] + len(result["trace"]), 2000)
        self.assertLessEqual(RUN.result_size(result), 256)


class BrokerAllowlistAndJournal(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.jpath = Path(self.td.name) / "journal.jsonl"
        self.env = mock.patch.dict(
            os.environ,
            {"XDG_STATE_HOME": self.td.name, "FROSTLINE_JOURNAL": str(self.jpath)},
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_broker_refuses_disallowed_ops_and_paths_and_logs_journal(self) -> None:
        seen = []

        def fake_cli(argv: list[str], run_id: str) -> dict[str, Any]:
            seen.append((argv, run_id))
            if "look" in argv:
                return {
                    "ok": True,
                    "rows": [
                        {
                            "ref": "@e1~s1",
                            "role": "button",
                            "label": "Past",
                            "c": [201.0, 822.0],
                        }
                    ],
                }
            return {"ok": True, "settled": True, "settle_ms": 120}

        for bad in (
            {"op": "exec", "args": {"argv": ["id"]}},
            {"op": "add", "args": {"source": "/etc/passwd"}},
            {"op": "flow", "args": {"file": "/tmp/x.yaml"}},
            {"op": "recipe", "args": {"name": "../secret"}},
            {"op": "recipe", "args": {"name": "/etc/passwd"}},
            {"op": "svc", "args": {"action": "up", "name": "two words"}},
            {"op": "take", "args": {"action": "stop", "dir": "/tmp/not-mine"}},
        ):
            b = RUN.Broker(
                fake_cli, run_id="r-test1", device="d1", max_calls=10, journal=True
            )
            r = b.handle(bad)
            self.assertFalse(r["ok"], bad)
            self.assertEqual(r["error"], "usage", bad)
            self.assertEqual(b.handle({"op": "rows"})["error"], "run-stopped")
        self.assertEqual(seen, [])  # NONE of the hostile calls reached the CLI!

        # Allowed typed calls succeed and write journal rows
        b = RUN.Broker(
            fake_cli, run_id="r-test1", device="d1", max_calls=10, journal=True
        )
        r1 = b.handle({"op": "look", "args": {}})
        self.assertTrue(r1["ok"])
        self.assertEqual(
            seen[-1][0], ["--json", "--device", "d1", "look", "--broker-frame"]
        )
        self.assertEqual(seen[-1][1], "r-test1")

        jrows = [json.loads(line) for line in self.jpath.read_text().splitlines()]
        self.assertEqual(len(jrows), 8)  # 7 refused + 1 ok
        self.assertTrue(
            all(
                row["kind"] == "run_call" and row["run_id"] == "r-test1"
                for row in jrows
            )
        )

    def test_named_operations_reject_trailing_newlines(self) -> None:
        cli = mock.Mock()
        for op, args in (
            ("recipe", {"name": "ok\n"}),
            ("svc", {"action": "up", "name": "a\n"}),
            ("key", {"name": "a\n"}),
        ):
            broker = RUN.Broker(cli, run_id="r-test", journal=False)
            self.assertEqual(broker.handle({"op": op, "args": args})["error"], "usage")
        cli.assert_not_called()

    def test_deep_broker_frame_is_a_validation_error(self) -> None:
        frame = b"[" * 30000 + b"]" * 30000
        sock = mock.Mock()
        sock.recv.side_effect = [struct.pack("!I", len(frame)), frame]
        old_limit = sys.getrecursionlimit()
        self.addCleanup(sys.setrecursionlimit, old_limit)
        sys.setrecursionlimit(1000)
        with self.assertRaisesRegex(ValueError, "nesting"):
            RUN.recv_frame(sock)

    def test_run_recipe_variables_need_a_header_declaration(self) -> None:
        import frostline_recipes as recipes

        recipe = self.jpath.with_suffix(".yaml")
        recipe.write_text(
            "appId: example\nenv:\n  LABEL: Default\n---\n- assertVisible: ${LABEL}\n"
        )
        recipes.check_run_env({"file": recipe}, ["-e", "LABEL=New value"])
        with self.assertRaisesRegex(recipes.RecipeError, "variables declared"):
            recipes.check_run_env({"file": recipe}, ["-e", "PATH=/foo"])

    def test_member_devices_up_counts_own_live_devices_only(self) -> None:
        import frostline_client_main as client

        rows = {
            "devices": [
                {"device": "a", "owner": "sam", "state": "ready"},
                {"device": "b", "owner": "sam", "state": "launching"},
                {"device": "c", "owner": "sam", "state": "ended"},
                {"device": "d", "owner": "lee", "state": "ready"},
                {"device": "e", "owner": "sam", "state": "orphaned"},
                {"device": "bg", "owner": None, "internal": True, "state": "ready"},
                {"device": None, "owner": None, "state": "ready"},
            ]
        }
        self.assertEqual(
            client.member_devices_up(rows, "sam"), 3
        )  # a, b and the owner-less solo session
        self.assertEqual(client.member_devices_up({}, "sam"), 1)
        self.assertEqual(
            client.member_devices_up(
                {"devices": [{"device": "d", "owner": "lee", "state": "ready"}]}, "sam"
            ),
            1,
        )

    def test_run_cli_wait_restarts_the_inner_call_deadline_when_the_run_starts(
        self,
    ) -> None:
        import frostline_client_main as client
        import frostline_users as member
        import frostline_users as users

        seen = {}

        def fake_run(
            script: str,
            exec_cli: Callable[..., dict[str, Any]],
            **kw: Callable[[], None],
        ) -> dict[str, Any]:
            seen.update(kw)
            kw["on_start"]()
            return {
                "ok": True,
                "cmd": "run",
                "stdout": "",
                "calls": 0,
                "trace": [],
                "truncated": False,
                "wall_ms": 1,
            }

        with (
            mock.patch.object(member, "member_process_problem", return_value=None),
            mock.patch.object(users, "multi_user", return_value=False),
            mock.patch.object(RUN, "run_script", side_effect=fake_run),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            rc = client.run_as_caller(
                [
                    "run",
                    "-c",
                    "console.log(1)",
                    "--wait",
                    "7",
                    "--timeout",
                    "5",
                    "--lang",
                    "js",
                ],
                True,
                False,
            )
        self.assertEqual(rc, 0)
        self.assertEqual(seen["wait"], "7")
        self.assertEqual(seen["lang"], "js")
        self.assertTrue(callable(seen["devices_up"]) and callable(seen["on_start"]))

    def test_goru_requires_worker_and_keeps_team_default_off(self) -> None:
        cli = mock.Mock()
        with tempfile.TemporaryDirectory() as root:
            options = dict(
                lang="js",
                device="fake",
                policy_file=Path(root) / "policy",
                goru_bin=Path(root) / "missing-worker",
            )
            self.assertEqual(
                RUN.run_script("0", cli, multi_user=True, **options)["error"],
                "disabled",
            )
            self.assertEqual(
                RUN.run_script("0", cli, **options)["error"], "sandbox-unavailable"
            )
        cli.assert_not_called()

    def test_goru_never_launches_an_unverified_executable(self) -> None:
        """Security review of the goru stack, finding 1: a staged executable at the worker path is not run."""
        with tempfile.TemporaryDirectory() as root:
            marker = Path(root) / "ran"
            worker = Path(root) / "frostline-goru"
            worker.write_text(f"#!/bin/sh\ntouch {marker}\n")
            worker.chmod(0o755)
            res = RUN.run_script(
                "console.log(1)",
                lambda *a: {"ok": True},
                lang="js",
                device="fake",
                policy_file=Path(root) / "policy",
                goru_bin=worker,
                journal=False,
            )
            self.assertEqual(res["error"], "sandbox-unavailable")
            self.assertFalse(marker.exists())

    def test_team_policy_on_does_not_enable_goru_without_its_own_word(self) -> None:
        cli = mock.Mock()
        with tempfile.TemporaryDirectory() as root:
            policy = Path(root) / "run" / "policy"
            policy.parent.mkdir()
            options = dict(
                lang="js",
                device="fake",
                policy_file=policy,
                goru_bin=Path(root) / "missing-worker",
            )
            # The policy file must be root-owned: fake only the ownership, never the parsing.
            for text, want in (
                ("on", "disabled"),
                ("on goru", "sandbox-unavailable"),
                ("off goru", "disabled"),
                ("on goru extra", "disabled"),
            ):
                policy.write_text(text + "\n")
                with mock.patch.object(Path, "lstat", _root_lstat):
                    got = RUN.run_script("0", cli, multi_user=True, **options)["error"]
                self.assertEqual(got, want, text)
        cli.assert_not_called()


if __name__ == "__main__":
    unittest.main()
