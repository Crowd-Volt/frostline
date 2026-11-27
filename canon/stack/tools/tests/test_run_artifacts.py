"""Own and retrieve complete code-mode outputs from more than one run."""

import base64
import io
import json
import os
import tarfile
import tempfile
import unittest
from collections.abc import Callable
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import frostline_artifacts as art
import frostline_client_main as client
import frostline_run as run
import frostline_run_policy as auth


class RunArtifactTests(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.object(auth, "SPOOL", self.home / "spool"))
        self.enterContext(mock.patch.object(auth, "CONF", self.home / "conf"))
        self.enterContext(mock.patch.object(auth, "room"))
        self.alice = {
            "name": "alice",
            "hash": "a" * 64,
            "scopes": ["drive"],
            "devices": ["test1"],
        }
        self.bob = {
            "name": "bob",
            "hash": "b" * 64,
            "scopes": ["drive"],
            "devices": ["test2"],
        }

    @staticmethod
    def cli(argv: list[str], run_id: str, **kwargs: object) -> dict[str, Any]:
        verb = argv[3]
        if verb == "screenshot":
            Path(argv[-1]).write_bytes(b"screenshot-fixture")
        elif verb == "record":
            output = Path(argv[-1])
            # The manifest emits options before the target; _generic_call
            # appends a cap by default, so this fixture always supplies a cap.
            output.mkdir(parents=True)
            (output / "frames.bin").write_bytes(b"frame\x00" * 50000)
            (output / "frames.json").write_text('{"frames": 120}')
        elif verb == "snapshot":
            output = Path(
                next(arg.partition("=")[2] for arg in argv if arg.startswith("--out="))
            )
            output.mkdir(parents=True)
            (output / "snapshot.tar").write_bytes(b"all-snapshot-bytes")
            return {
                "ok": True,
                "processes": [{"role": "app", "threads": 4, "path": "/private/raw"}],
            }
        return {"ok": True}

    def broker(self, policy: dict[str, Any], run_id: str) -> run.Broker:
        return run.Broker(
            self.cli,
            run_id=run_id,
            device=policy["devices"][0],
            token_policy=policy,
            journal=False,
        )

    @staticmethod
    def verb(
        broker: run.Broker, verb: str, path: str, **flags: object
    ) -> dict[str, Any]:
        return broker._generic_call(
            {"name": verb, "args": {"pos": [path], "flags": flags}}, 1, 0
        )

    @staticmethod
    def artifacts(broker: run.Broker, action: str, **options: object) -> dict[str, Any]:
        return broker.handle({"op": "artifacts", "args": {"action": action, **options}})

    def test_a_named_scoped_authority_never_uses_the_shared_area(self) -> None:
        """The MCP broker sends the token's name and id (REVIEW-1712b B1): its files are its own, never the member's shared
        state/code-mode-files, where a pinned token could list every device's takes and reports."""
        from frostline_run_verbs import artifact_root

        shared = artifact_root(None, self.home / "state")
        mine = artifact_root(self.alice, self.home / "state")
        self.assertNotEqual(mine, shared)
        self.assertEqual(mine.parent, (self.home / "spool").resolve())
        self.assertEqual(mine.name, "alice-" + "a" * 12)
        self.assertNotEqual(mine, artifact_root(self.bob, self.home / "state"))
        decoded = auth.mcp_run_auth(
            json.dumps({**self.alice, "uid": os.getuid()}), os.getuid()
        )
        self.assertEqual(decoded["name"], "alice")

    def test_a_delegated_authority_without_a_name_and_id_is_refused_never_given_the_shared_area(
        self,
    ) -> None:
        """REVIEW-goru-jail finding 1: a non-admin or pinned authority that arrives without a valid name and id fails the
        run (permission) before any worker starts; it never falls back to state/code-mode-files."""
        from frostline_run_verbs import artifact_root

        good = {"name": "alice", "hash": "a" * 64}
        for authority in (
            {"scopes": ["drive"], "devices": []},
            {"scopes": ["drive"], "devices": ["test1"]},
            {"scopes": ["install"], "devices": []},
            {"scopes": ["admin"], "devices": ["test1"]},
            {"scopes": ["drive"], "devices": ["test1"], "name": "alice"},
            {"scopes": ["drive"], "devices": ["test1"], "hash": "a" * 64},
            {
                "scopes": ["drive"],
                "devices": ["test1"],
                "name": "alice",
                "hash": "A" * 64,
            },
            {
                "scopes": ["drive"],
                "devices": ["test1"],
                "name": "../x",
                "hash": "a" * 64,
            },
            {"scopes": ["drive"], "devices": ["test1"], **good, "hash": "a" * 63},
        ):
            with self.subTest(authority=authority):
                with self.assertRaises(auth.Refused):
                    artifact_root(authority, self.home / "state")
                with self.assertRaises(auth.Refused):
                    run.Broker(
                        self.cli,
                        run_id="r",
                        device="test1",
                        token_policy=authority,
                        journal=False,
                    )
                with self.assertRaises(ValueError):
                    auth.mcp_run_auth(
                        json.dumps({**authority, "uid": os.getuid()}), os.getuid()
                    )
        # an unpinned administrator, and a call with no authority at all, keep the shared area
        admin = {"scopes": ["admin"], "devices": []}
        shared = artifact_root(None, self.home / "state")
        self.assertEqual(artifact_root(admin, self.home / "state"), shared)
        self.assertEqual(
            auth.mcp_run_auth(json.dumps({**admin, "uid": 7}), 7), {**admin, "uid": 7}
        )
        run.Broker(
            self.cli, run_id="r", device="test1", token_policy=admin, journal=False
        )

    def test_a_front_that_sends_no_name_and_id_fails_the_run_before_any_worker_starts(
        self,
    ) -> None:
        authority = {"uid": os.getuid(), "scopes": ["drive"], "devices": ["test1"]}
        output = io.StringIO()
        with (
            mock.patch.dict(os.environ, {auth.MCP_AUTH_ENV: json.dumps(authority)}),
            mock.patch.object(run, "run_script") as started,
            redirect_stdout(output),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            self.assertNotEqual(
                client.run_as_caller(["run", "-c", "d.look()"], True, False), 0
            )
        self.assertEqual(
            json.loads(output.getvalue().strip().splitlines()[-1])["error"],
            "permission",
        )
        started.assert_not_called()

    def test_a_token_made_again_under_the_same_name_starts_with_no_files_and_no_apps(
        self,
    ) -> None:
        """REVIEW-goru-jail finding 1.3: the area, the app list and the quota ledger key on the credential's id"""
        again = {**self.alice, "hash": "c" * 64}
        first, second = auth.area(self.alice), auth.area(again)
        self.assertNotEqual(first, second)
        self.assertEqual({first.parent, second.parent}, {(self.home / "spool")})
        for folder in (first.name, second.name):
            self.assertRegex(folder, r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
            self.assertTrue(folder.startswith("alice-"))
        self.assertIn("a" * 12, first.name)
        self.assertNotEqual(auth.token_id(self.alice), auth.token_id(again))
        (first / "out").mkdir()
        (first / "out" / "old.png").write_bytes(b"x")
        self.assertEqual(list(second.iterdir()), [])
        self.assertNotEqual(auth._apps_file(self.alice), auth._apps_file(again))

    def test_scoped_member_lists_across_runs_and_reads_one_range_at_a_time(
        self,
    ) -> None:
        first, second = (
            self.broker(self.alice, "script-one"),
            self.broker(self.alice, "script-two"),
        )
        shot = self.verb(first, "screenshot", "out/shot.png")["artifact"]
        take = self.verb(second, "record", "out/movie", **{"max-mb": 10})["artifact"]
        self.assertEqual((shot["run"], take["run"]), ("script-one", "script-two"))
        self.assertEqual(set(shot), {"id", "kind", "bytes", "created", "run"})
        self.assertEqual(take["kind"], "recording")
        self.assertGreater(take["bytes"], 4 * art.MAX_RANGE)
        page = self.artifacts(second, "list", limit=1)
        self.assertEqual(page["artifacts"], [take])
        self.assertEqual(
            self.artifacts(second, "list", cursor=page["next"])["artifacts"], [shot]
        )
        self.assertEqual(
            self.artifacts(second, "read", id=shot["id"])["data_b64"],
            base64.b64encode(b"screenshot-fixture").decode(),
        )
        take_bytes = io.BytesIO()
        offset = 0
        with mock.patch.object(art.os, "pread", wraps=art.os.pread) as pread:
            while offset is not None:
                chunk = self.artifacts(
                    second,
                    "read",
                    id=take["id"],
                    range={"offset": offset, "length": art.MAX_RANGE},
                )
                self.assertEqual(chunk["offset"], offset)
                take_bytes.write(base64.b64decode(chunk["data_b64"]))
                offset = chunk["next"]
            self.assertTrue(
                all(call.args[1] <= art.MAX_RANGE for call in pread.call_args_list)
            )
            self.assertGreater(pread.call_count, 4)
        take_bytes.seek(0)
        with tarfile.open(fileobj=take_bytes, mode="r:") as tar:
            frames, metadata = (
                tar.extractfile("frames.bin"),
                tar.extractfile("frames.json"),
            )
            assert frames is not None and metadata is not None
            self.assertEqual(frames.read(), b"frame\x00" * 50000)
            self.assertEqual(json.load(metadata), {"frames": 120})
        other = self.broker(self.bob, "script-three")
        self.assertEqual(self.artifacts(other, "list")["artifacts"], [])
        self.assertEqual(
            self.artifacts(other, "read", id=shot["id"])["error"], "not-found"
        )
        self.assertEqual(
            self.artifacts(other, "list", cursor=take["id"])["error"], "not-found"
        )
        self.assertEqual(
            self.artifacts(
                second, "read", id=take["id"], range={"length": art.MAX_RANGE + 1}
            )["error"],
            "usage",
        )

    def test_snapshot_is_delivered_via_the_caller_artifacts_verb(self) -> None:
        broker = self.broker(self.alice, "snapshot-script")
        snapshot = broker.handle({"op": "snapshot", "args": {}})
        item = snapshot["artifact"]
        self.assertEqual(snapshot["processes"], [{"role": "app", "threads": 4}])
        self.assertEqual(item["kind"], "snapshot")
        self.assertNotIn("/private/raw", json.dumps(snapshot))
        root = auth.area(self.alice)

        def invoke(argv: list[str], input_data: bytes | None = None) -> SimpleNamespace:
            self.assertEqual(argv[:2], ["--json", "artifacts"])
            buffer = io.StringIO()
            policy = dict(self.alice, uid=os.getuid())
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        auth.MCP_AUTH_ENV: json.dumps(policy),
                        "XDG_STATE_HOME": str(self.home),
                    },
                ),
                redirect_stdout(buffer),
            ):
                rc = client.artifacts_as_caller(argv[2:])
            return SimpleNamespace(stdout=buffer.getvalue().encode(), returncode=rc)

        # The MCP resources frostline://artifacts[/ID] (Go front) call these two caller verbs.
        listed = invoke(["--json", "artifacts", "list"])
        self.assertEqual(listed.returncode, 0)
        self.assertEqual(
            json.loads(listed.stdout.splitlines()[-1])["artifacts"], [item]
        )
        read = invoke(
            ["--json", "artifacts", "read", item["id"], "--offset=4", "--length=8"]
        )
        self.assertEqual(read.returncode, 0)
        self.assertEqual(
            base64.b64decode(json.loads(read.stdout.splitlines()[-1])["data_b64"]),
            b"snapshot",
        )
        self.assertEqual(
            art.cli(root, ["read", item["id"], "--offset=4", "--length=8"])["next"], 12
        )

    def test_links_and_failed_publications_leave_no_readable_handle(self) -> None:
        root = auth.area(self.alice)
        path = root / "out" / art.WORKSPACE / "take"
        path.mkdir(parents=True)
        secret = self.home / "private"
        secret.write_text("private")
        (path / "alias").symlink_to(secret)
        with self.assertRaisesRegex(art.ArtifactError, "link"):
            art.publish(root, path, "take", "r")
        self.assertEqual(art.list_artifacts(root)["artifacts"], [])


class CallerVerbUsageTests(unittest.TestCase):
    """A bad option to a caller verb is one JSON usage error and exit 2, as every other verb answers (contract suite)."""

    def answer(self, call: Callable[[], object]) -> tuple[object, dict[str, Any]]:
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as stop:
            call()
        return stop.exception.code, json.loads(out.getvalue().strip().splitlines()[-1])

    def test_artifacts_and_watch_refuse_a_bad_option_in_json(self) -> None:
        for verb, call in (
            ("artifacts", lambda: client.artifacts_as_caller(["--no-such-option-fl"])),
            ("watch", lambda: client.watch_as_caller(["--no-such-option-fl"], False)),
            (
                "watch",
                lambda: client.watch_as_caller(["--scale", "no-such-choice-fl"], False),
            ),
        ):
            rc, reply = self.answer(call)
            self.assertEqual(rc, 2)
            self.assertEqual(
                (reply["ok"], reply["cmd"], reply["error"]), (False, verb, "usage")
            )
            self.assertTrue(reply["message"])
