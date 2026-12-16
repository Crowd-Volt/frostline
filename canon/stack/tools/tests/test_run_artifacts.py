"""Own and retrieve complete code-mode outputs from more than one run. The broker's side is Go (codemode/run
core_artifacts_linux_test.go); what stays here is the Python policy, store and caller verb."""

import io
import json
import os
import tempfile
import unittest
from collections.abc import Callable
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

import frostline_artifacts as art
import frostline_client_main as client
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

    def test_a_named_scoped_authority_is_decoded_with_its_name(self) -> None:
        """The MCP broker sends the token's name and id (REVIEW-1712b B1); the area it picks is Go (codemode/run
        core_artifacts_linux_test.go)."""
        decoded = auth.mcp_run_auth(
            json.dumps({**self.alice, "uid": os.getuid()}), os.getuid()
        )
        self.assertEqual(decoded["name"], "alice")

    def test_a_delegated_authority_without_a_name_and_id_is_refused(self) -> None:
        """REVIEW-goru-jail finding 1: a non-admin or pinned authority that arrives without a valid name and id is refused;
        the broker's own refusal and its area are Go (codemode/run core_artifacts_linux_test.go, cli/coderun
        auth_port_test.go)."""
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
                with self.assertRaises(ValueError):
                    auth.mcp_run_auth(
                        json.dumps({**authority, "uid": os.getuid()}), os.getuid()
                    )
        # an unpinned administrator keeps the shared area
        admin = {"scopes": ["admin"], "devices": []}
        self.assertEqual(
            auth.mcp_run_auth(json.dumps({**admin, "uid": 7}), 7), {**admin, "uid": 7}
        )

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

    def test_artifacts_refuses_a_bad_option_in_json(self) -> None:
        for verb, call in (
            ("artifacts", lambda: client.artifacts_as_caller(["--no-such-option-fl"])),
        ):
            rc, reply = self.answer(call)
            self.assertEqual(rc, 2)
            self.assertEqual(
                (reply["ok"], reply["cmd"], reply["error"]), (False, verb, "usage")
            )
            self.assertTrue(reply["message"])
