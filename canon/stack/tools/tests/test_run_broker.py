"""Run policy, broker allowlists and caller admission."""

import contextlib
import io
import json
import os
import stat
import struct
import subprocess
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

    def test_code_mode_is_on_by_default_on_every_layout(self) -> None:
        missing = Path(self.td.name) / "no-such-policy"
        ok, msg, src = RUN.policy_status(policy_file=missing)
        self.assertTrue(ok)
        self.assertEqual(src, "default-on")
        self.assertIn("enabled by default", msg)
        self.assertIn("contained worker", msg)

    def test_policy_file_validates_owner_mode_and_content(self) -> None:
        p = Path(self.td.name) / "run-policy"
        p.write_text("on goru\n")
        os.chmod(p, 0o644)
        # Non-root owner fails closed when uid != 0
        if os.geteuid() != 0:
            ok, msg, _ = RUN.policy_status(policy_file=p)
            self.assertFalse(ok)
            self.assertIn("root-owned", msg)

        # Simulate root-owned 0644 file for on / off / garbage / group-writable
        fake_stat_ok = os.stat_result((stat.S_IFREG | 0o644, 0, 0, 1, 0, 0, 3, 0, 0, 0))
        fake_stat_w = os.stat_result((stat.S_IFREG | 0o664, 0, 0, 1, 0, 0, 3, 0, 0, 0))
        parent = os.stat_result((stat.S_IFDIR | 0o755, 0, 0, 1, 0, 0, 3, 0, 0, 0))
        with mock.patch.object(Path, "lstat", side_effect=[parent, fake_stat_ok] * 3):
            self.assertEqual(RUN.policy_status(p)[:1], (True,))
            p.write_text("off\n")
            self.assertEqual(RUN.policy_status(p)[:1], (False,))
            p.write_text("maybe\n")
            self.assertEqual(RUN.policy_status(p)[:1], (False,))
        with mock.patch.object(Path, "lstat", side_effect=[parent, fake_stat_w]):
            self.assertEqual(RUN.policy_status(p)[:1], (False,))

        # Symlink fails closed
        link = Path(self.td.name) / "run-link"
        link.symlink_to(p)
        with mock.patch.object(Path, "lstat", side_effect=[parent, link.lstat()]):
            ok_l, msg_l, _ = RUN.policy_status(link)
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
            mock.patch.object(RUN, "run_script", side_effect=fake_run),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            rc = client.run_as_caller(
                [
                    "run",
                    "--wait",
                    "7",
                    "--timeout",
                    "5",
                    "--lang",
                    "js",
                ],
                True,
                False,
                inline_script="console.log(1)",
            )
        self.assertEqual(rc, 0)
        self.assertEqual(seen["wait"], "7")
        self.assertEqual(seen["lang"], "js")
        self.assertTrue(callable(seen["devices_up"]) and callable(seen["on_start"]))
        import frostline_nsproto

        rows = b'{"devices": [{"device": "a", "state": "ready"}, {"device": "b", "state": "ready"}]}'
        listed = subprocess.CompletedProcess([], 0, rows)
        for answer, base in (
            (
                {"ok": True, "slots": 6},
                6,
            ),  # a team member: the slots, however few devices are up
            ({"ok": True, "free": True}, 2),  # a personal box: the devices up
            (frostline_nsproto.ProtocolError("not reachable"), 2),
        ):
            with (
                mock.patch.object(frostline_nsproto, "call", side_effect=[answer]),
                mock.patch.object(subprocess, "run", return_value=listed),
            ):
                self.assertEqual(seen["devices_up"](), base, answer)

    def test_a_pinned_tokens_run_gives_its_inner_calls_the_pin_marker(self) -> None:
        """the run drops the token's authority before its inner calls start, so each of them (a script's calls and a flow's
        `test flow`) carries the pin marker instead: the front then marks the call pinned for the core. An unpinned token's run,
        an administrator's and the member's own carry none."""
        import frostline_client_main as client
        import frostline_run_policy as auth

        identity = {"uid": os.getuid(), "name": "agent", "hash": "a" * 64}
        authorities = (
            ("pinned", {**identity, "scopes": ["drive"], "devices": ["test1"]}, True),
            ("unpinned", {**identity, "scopes": ["drive"], "devices": []}, False),
            ("admin", {"uid": os.getuid(), "scopes": ["admin"], "devices": []}, False),
            ("own", None, False),
        )
        flow_reply = b'{"ok": true, "cmd": "test", "steps": []}\n'

        seen: list[dict[str, str]] = []

        def script(
            _script: str, exec_cli: Callable[..., dict[str, object]], **_kw: object
        ) -> dict[str, object]:
            exec_cli(["--device", "test1", "state", "list"], "r1")
            return {"ok": True, "cmd": "run", "stdout": "", "calls": 1, "trace": []}

        def capped(
            _argv: list[str], *, env: dict[str, str], **_kw: object
        ) -> tuple[bytes, int, str]:
            seen.append(env)
            return flow_reply, 0, "ok"

        for name, authority, want in authorities:
            for lang in ("js", "flow"):
                with self.subTest(authority=name, lang=lang):
                    seen.clear()
                    given = (
                        {}
                        if authority is None
                        else {auth.MCP_AUTH_ENV: json.dumps(authority)}
                    )
                    with (
                        mock.patch.dict(os.environ, given),
                        mock.patch.object(client, "DEVICE_ARG", "test1"),
                        mock.patch.object(RUN, "run_script", side_effect=script),
                        mock.patch.object(RUN, "run_capped", side_effect=capped),
                        contextlib.redirect_stdout(io.StringIO()),
                        contextlib.redirect_stderr(io.StringIO()),
                    ):
                        os.environ.pop(client.PINNED_ENV, None)
                        rc = client.run_as_caller(
                            ["run", "--lang", lang, "--timeout", "5"],
                            True,
                            False,
                            inline_script="appId: x\n---\n- launchApp",
                        )
                    self.assertEqual(rc, 0)
                    self.assertEqual(len(seen), 1)
                    self.assertNotIn(auth.MCP_AUTH_ENV, seen[0])
                    self.assertEqual(
                        seen[0].get(client.PINNED_ENV) == "1",
                        want,
                        seen[0].get(client.PINNED_ENV),
                    )

    def test_goru_requires_worker_on_every_layout_by_default(self) -> None:
        cli = mock.Mock()
        with tempfile.TemporaryDirectory() as root:
            options = dict(
                lang="js",
                device="fake",
                policy_file=Path(root) / "policy",
                goru_bin=Path(root) / "missing-worker",
            )
            self.assertEqual(
                RUN.run_script("0", cli, **options)["error"],
                "sandbox-unavailable",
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
                    got = RUN.run_script("0", cli, **options)["error"]
                self.assertEqual(got, want, text)
        cli.assert_not_called()


if __name__ == "__main__":
    unittest.main()
