"""Code Mode jail containment, broker half (REVIEW-goru-jail).

Hostile envelopes a delegated token's script can send, and the refusal each must get. Plain unit tests: pr_check runs every
tests/test_*.py, so this half needs no worker, kernel or systemd. Each case asserts the refusal AND that no inner CLI call ran
(the CLI runs as the member, unconfined: an argv that reaches it is the escape). Findings 1 and 2 of the review are
test_pinned_token_area_is_not_the_member_area and CanonicalDeviceName. The worker half is goru-worker/goru_containment_test.go.
"""

import contextlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(
    os.environ.get("FROSTLINE_TOOLS") or Path(__file__).resolve().parent.parent
)
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))

import frostline_run as RUN  # noqa: E402
import frostline_run_policy as AUTH  # noqa: E402
import frostline_users as USERS  # noqa: E402

MEMBER, UID, PINNED = "sam", 1000, "u1000-lap1"


class HostileBase(unittest.TestCase):
    scopes = ["drive"]

    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.spool = Path(self.td.name) / "spool"
        stack.enter_context(
            mock.patch.dict(
                os.environ,
                {
                    "XDG_STATE_HOME": self.td.name,
                    "FROSTLINE_JOURNAL": self.td.name + "/j.jsonl",
                },
            )
        )
        stack.enter_context(mock.patch.object(AUTH, "SPOOL", self.spool))
        stack.enter_context(
            mock.patch.object(AUTH, "CONF", Path(self.td.name) / "conf")
        )
        stack.enter_context(
            mock.patch.object(
                AUTH, "room", side_effect=lambda *a, **k: contextlib.nullcontext()
            )
        )
        stack.enter_context(mock.patch.object(USERS, "multi_user", return_value=True))
        stack.enter_context(mock.patch.object(USERS, "is_admin", return_value=False))
        stack.enter_context(
            mock.patch.object(USERS, "own_devices", return_value=[MEMBER])
        )
        stack.enter_context(mock.patch.object(USERS, "tool_device", return_value=None))
        stack.enter_context(mock.patch.object(USERS, "reserved_by", return_value=[]))
        stack.enter_context(mock.patch.object(USERS, "user_uid", return_value=UID))
        stack.enter_context(
            mock.patch("pwd.getpwuid", return_value=mock.Mock(pw_name=MEMBER))
        )
        self.sent: list[list[str]] = []
        self.reply = {"ok": True, "cmd": "x"}

        def cli(argv: list[str], _run_id: str, **_kw: object) -> dict:
            self.sent.append(list(argv))
            return dict(self.reply)

        self.rec = {
            "scopes": list(self.scopes),
            "devices": [PINNED],
            "name": "ci",
            "hash": "c" * 64,
        }
        self.broker = RUN.Broker(
            cli, run_id="hostile", device=PINNED, journal=False, token_policy=self.rec
        )
        self.area = AUTH.area(self.rec).resolve()

    def call(self, path: str, device: str | None = None, **options: object) -> dict:
        args: dict = {"path": path, "options": options}
        if device is not None:
            args["device"] = device
        return self.broker.handle({"op": "device", "args": args})

    def refused(self, reply: dict) -> None:
        self.assertFalse(reply.get("ok"), reply)
        self.assertEqual(self.sent, [], f"an inner CLI call ran: {self.sent}")


class Hostile(HostileBase):
    # ---- device selection --------------------------------------------------------------------------------------------
    def test_d_on_another_device_is_refused(self) -> None:
        for name in ("lap2", "u1000-lap2", "u1001-lap1", "bob", "d1"):
            with self.subTest(name=name):
                self.sent.clear()
                self.refused(self.call("logs", device=name, tail=5))

    def test_d_on_invalid_names_are_refused(self) -> None:
        for name in ("../lap1", "lap1 --all", "-x", "a" * 41, "", 7, None):
            with self.subTest(name=name):
                self.sent.clear()
                reply = self.broker.handle(
                    {
                        "op": "device",
                        "args": {"path": "logs", "options": {}, "device": name},
                    }
                )
                self.refused(reply)

    def test_d_on_maps_like_the_core(self) -> None:
        """finding 2: the CLI must receive the exact pinned name, never a name the core may map elsewhere"""
        self.call("logs", device="lap1", tail=5)
        sent = [
            argv[argv.index("--device") + 1] for argv in self.sent if "--device" in argv
        ]
        self.assertTrue(all(name in self.rec["devices"] for name in sent), sent)

    def test_device_list_shows_only_the_pinned_device(self) -> None:
        self.reply = {
            "ok": True,
            "cmd": "devices",
            "devices": [
                {"device": PINNED},
                {"device": "u1000-lap2"},
                {"device": "bob"},
            ],
        }
        reply = self.call("device.list")
        self.assertEqual([row["device"] for row in reply["devices"]], [PINNED])

    # ---- envelope and operation allowlist ----------------------------------------------------------------------------
    def test_unknown_operations_end_the_run(self) -> None:
        for request in (
            {"op": "exec", "args": {}},
            {"op": "device", "args": {"path": "__proto__", "options": {}}},
            {"op": "device", "args": {"path": "on", "options": {"name": "x"}}},
            {"op": "device", "args": {"path": "logs", "options": {}, "extra": 1}},
            {"op": "tap", "args": {"x": 1, "y": 1}, "smuggled": True},
            [],
            "x",
            None,
        ):
            with self.subTest(request=request):
                broker = RUN.Broker(
                    lambda *a, **k: self.fail("CLI ran"),
                    run_id="h",
                    device=PINNED,
                    journal=False,
                    token_policy=self.rec,
                )
                self.assertFalse(broker.handle(request).get("ok"))
                self.assertIsNotNone(
                    broker.first_failure, "a malformed envelope must end the run"
                )

    def test_admin_only_verbs_and_options_are_refused(self) -> None:
        cases = [
            ("device.trustAddRoot", {"certificate": "out/c.pem"}),
            ("test.xctest", {"project": "out/p"}),
            ("up", {"app": "Demo", "from": "x"}),
            ("state.pushFile", {"app": "Demo", "source": "out/a"}),
        ]
        for path, options in cases:
            with self.subTest(path=path):
                self.sent.clear()
                self.refused(self.call(path, **options))

    # ---- paths -------------------------------------------------------------------------------------------------------
    def test_paths_stay_in_the_token_area(self) -> None:
        outside = Path(self.td.name) / "outside"
        outside.mkdir()
        workspace = self.area / "out" / ".code"
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "link").symlink_to(outside)
        for output in (
            "out/../../x",
            "../x",
            "out/.artifacts/x",
            "out/.code/x",
            "out/link/x",
            "~/x",
            "-x",
            "out/" + "a" * 240,
        ):
            with self.subTest(output=output):
                self.sent.clear()
                reply = self.call("motion.stop", output=output)
                self.refused(reply)
        self.assertEqual(list(outside.iterdir()), [])

    def test_absolute_paths_name_a_file_in_the_area(self) -> None:
        import frostline_run_verbs as VERBS

        self.assertEqual(
            VERBS.caller_path("PI", "/home/sam/.ssh/id_ed25519"), "out/id_ed25519"
        )
        self.assertTrue(
            VERBS.artifact_path(self.area, "out/id_ed25519").startswith(
                str(self.area) + "/"
            )
        )

    def test_artifacts_cannot_name_another_area(self) -> None:
        for artifact_id in (
            "../ci2/out/.artifacts/" + "0" * 32,
            "0" * 32 + "/../x",
            "/etc/passwd",
            "0" * 31,
            7,
        ):
            with self.subTest(artifact_id=artifact_id):
                reply = self.broker.handle(
                    {"op": "artifacts", "args": {"action": "read", "id": artifact_id}}
                )
                self.refused(reply)

    def test_pinned_token_area_is_not_the_member_area(self) -> None:
        """B1 (REVIEW-1712b-1716-1650) and finding 1: a token's artifacts live in its own area, never STATE/code-mode-files"""
        member_area = (Path(self.td.name) / "frostline" / "code-mode-files").resolve()
        self.assertNotEqual(RUN.artifact_root(self.rec, RUN.state_dir()), member_area)
        self.assertEqual(
            RUN.artifact_root(self.rec, RUN.state_dir()).parent, self.spool.resolve()
        )
        nameless = {k: v for k, v in self.rec.items() if k not in ("name", "hash")}
        with self.assertRaises(
            AUTH.Refused,
            msg="a scoped authority without name and hash must not get any area",
        ):
            RUN.artifact_root(nameless, RUN.state_dir())
        with self.assertRaises(AUTH.Refused, msg="and no broker"):
            RUN.Broker(
                lambda *a, **k: self.fail("CLI ran"),
                run_id="h",
                device=PINNED,
                journal=False,
                token_policy=nameless,
            )

    # ---- network -----------------------------------------------------------------------------------------------------
    def test_net_probe_refuses_bad_urls_before_the_cli(self) -> None:
        for url in (
            "file:///etc/passwd",
            "http://user:pw@example.com/",
            "gopher://x/",
            "http://exa mple.com/",
            "http://" + "a" * 300 + ".com/",
        ):
            with self.subTest(url=url):
                self.sent.clear()
                self.refused(self.call("net.probe", url=url))

    def test_net_probe_classifies_metadata_and_local(self) -> None:
        from frostline_net_probe import address_class

        for host in (
            "169.254.169.254",
            "metadata.google.internal",
            "168.63.129.16",
            "fd00:ec2::254",
            "0.0.0.0",
            "::ffff:169.254.169.254",
            "64:ff9b::a9fe:a9fe",
        ):
            self.assertEqual(address_class(host), "blocked", host)
        for host in (
            "localhost",
            "127.0.0.1",
            "10.0.0.1",
            "192.168.1.1",
            "100.64.0.1",
            "::1",
            "fe80::1",
        ):
            self.assertEqual(address_class(host), "restricted", host)

    # ---- budgets -----------------------------------------------------------------------------------------------------
    def test_call_budget_ends_the_run(self) -> None:
        broker = RUN.Broker(
            lambda *a, **k: {
                "ok": True,
                "cmd": "logs",
                "source": "js",
                "cursor": "0:0:0",
                "lines": [],
                "truncated": False,
            },
            run_id="h",
            device=PINNED,
            journal=False,
            token_policy=self.rec,
            max_calls=3,
        )
        for _ in range(3):
            broker.handle({"op": "device", "args": {"path": "logs", "options": {}}})
        self.assertEqual(
            broker.handle({"op": "device", "args": {"path": "logs", "options": {}}})[
                "error"
            ],
            "call-limit",
        )
        self.assertEqual(
            broker.handle({"op": "device", "args": {"path": "logs", "options": {}}})[
                "error"
            ],
            "run-stopped",
        )


class HostileInstall(Hostile):
    scopes = ["install"]

    def test_push_file_sources_stay_in_the_area(self) -> None:
        for source in (
            "../../.ssh/id_ed25519",
            "out/../../../etc/shadow",
            "~/.ssh/id_ed25519",
            "-rf",
        ):
            with self.subTest(source=source):
                self.sent.clear()
                self.refused(self.call("state.pushFile", app="Demo", source=source))

    def test_device_list_shows_only_the_pinned_device(self) -> None:
        self.refused(self.call("device.list"))  # devices needs drive

    def test_admin_only_verbs_and_options_are_refused(self) -> None:
        for path, options in (
            ("device.trustAddRoot", {"certificate": "out/c.pem"}),
            ("up", {"app": "Demo"}),
        ):
            with self.subTest(path=path):
                self.sent.clear()
                self.refused(self.call(path, **options))


class CanonicalDeviceName(HostileBase):
    """finding 2: d.on(NAME) is resolved once, the way the core resolves --device NAME for the member; the pin is checked
    against that name and the CLI receives it, in every typed route, direct op and watch"""

    def broker_for(
        self, rows: list | None, pin: str = PINNED, scopes: tuple = ("drive",)
    ) -> RUN.Broker:
        self.rec = {
            "scopes": list(scopes),
            "devices": [pin],
            "name": "ci",
            "hash": "c" * 64,
        }
        self.sent.clear()
        return RUN.Broker(
            lambda argv, _id, **_kw: (
                self.sent.append(list(argv))
                or {
                    "ok": True,
                    "cmd": "x",
                    "source": "js",
                    "cursor": "0:0:0",
                    "lines": [],
                    "truncated": False,
                }
            ),
            run_id="canon",
            device=pin,
            journal=False,
            token_policy=self.rec,
            devices=None if rows is None else (lambda: rows),
        )

    def sent_devices(self) -> list[str]:
        return [
            argv[argv.index("--device") + 1] for argv in self.sent if "--device" in argv
        ]

    def on(self, broker: RUN.Broker, path: str, name: str, **options: object) -> dict:
        return broker.handle(
            {"op": "device", "args": {"path": path, "options": options, "device": name}}
        )

    def test_a_short_name_the_core_puts_in_the_namespace_reaches_the_pinned_device_by_its_namespaced_name(
        self,
    ) -> None:
        broker = self.broker_for([])
        self.assertTrue(self.on(broker, "logs", "lap1", tail=5)["ok"])
        self.assertEqual(self.sent_devices(), [PINNED])

    def test_a_plain_device_the_member_owns_is_not_the_pinned_namespaced_one(
        self,
    ) -> None:
        broker = self.broker_for([{"device": "lap1", "owner": MEMBER}])
        self.assertFalse(self.on(broker, "logs", "lap1", tail=5).get("ok"))
        self.assertEqual(self.sent, [])

    def test_a_pin_stored_plain_follows_the_owner_record_both_ways(self) -> None:
        owned = self.broker_for([{"device": "lap1", "owner": MEMBER}], pin="lap1")
        self.assertTrue(self.on(owned, "logs", "lap1", tail=5)["ok"])
        self.assertEqual(self.sent_devices(), ["lap1"])
        gone = self.broker_for(
            [], pin="lap1"
        )  # the owner record went away: the core now maps lap1 to u1000-lap1
        self.assertFalse(self.on(gone, "logs", "lap1", tail=5).get("ok"))
        self.assertEqual(self.sent, [])

    def test_every_route_checks_and_sends_the_same_name(self) -> None:
        broker = self.broker_for([], scopes=("drive", "install"))
        for path, options in (("logs", {"tail": 5}), ("status", {})):
            with self.subTest(path=path):
                self.sent.clear()
                reply = self.on(broker, path, "lap1", **options)
                self.assertTrue(reply["ok"], reply)
                self.assertEqual(set(self.sent_devices()), {PINNED}, self.sent)
        (self.area / "out").mkdir(parents=True, exist_ok=True)
        (self.area / "out" / "a").write_text("x")
        self.sent.clear()
        reply = self.on(broker, "state.pushFile", "lap1", app="Demo", source="out/a")
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(self.sent_devices(), [PINNED])

    def test_the_run_device_spelled_another_way_is_still_the_run_device(self) -> None:
        broker = self.broker_for([])
        self.on(broker, "logs", PINNED, tail=5)
        self.assertEqual(self.sent_devices(), [PINNED])

    def test_a_pinned_run_that_cannot_tell_who_owns_a_name_refuses_it(self) -> None:
        broker = self.broker_for(None)
        with mock.patch.object(
            USERS, "read_owner", side_effect=USERS.OwnerStoreError("no answer")
        ):
            self.assertFalse(self.on(broker, "logs", "lap1", tail=5).get("ok"))
        self.assertEqual(self.sent, [])

    def test_a_name_too_long_once_prefixed_is_refused_before_the_cli(self) -> None:
        broker = self.broker_for([])
        self.assertFalse(self.on(broker, "logs", "a" * 20, tail=5).get("ok"))
        self.assertEqual(self.sent, [])


class PipedFlow(unittest.TestCase):
    def test_runflow_and_retry_files_are_refused(self) -> None:
        for text in (
            "appId: a\n---\n- runFlow: other.yaml\n",
            "appId: a\n---\n- runFlow: {file: /home/sam/x.yaml}\n",
            "appId: a\n---\n- retry: {file: x.yaml}\n",
            "x: &a {runFlow: {file: y}}\ny: *a\n",
        ):
            with self.subTest(text=text):
                self.assertIsNotNone(AUTH.piped_flow_refusal(text))
        self.assertIsNone(
            AUTH.piped_flow_refusal(
                "appId: a\n---\n- runFlow: {commands: [{tapOn: OK}]}\n"
            )
        )


if __name__ == "__main__":
    unittest.main()
