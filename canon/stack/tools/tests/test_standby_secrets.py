"""`up --secrets` takes the waiting phone. The values are in a file without a name until the phone is this `up`'s alone; the file gets its
name after the claim is written and before the runner is asked, and the request says that there is one, never what or where. Whatever goes
wrong before the runner has the request leaves no value, a phone that may have seen one is free for nobody any more, and a phone that ends
without an app takes its folder along."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from _scratch import scratch_dir  # noqa: E402

os.environ.setdefault("FROSTLINE_HOME", str(HERE.parents[1]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="standby-secrets-"))

import frostline_core as fl  # noqa: E402
import test_warm_pool_r2 as R2  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

VALUE = "hunter2-app-pass"
Record = dict[str, Any]


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.box = box = R2.Box(self)
        self.secrets = box.r / "secrets"
        self.folder = self.secrets / "agent-1"
        self.folder.mkdir(parents=True, mode=0o700)
        given = tempfile.NamedTemporaryFile("w", suffix=".json")
        self.addCleanup(given.close)
        json.dump({"pin": VALUE, "other": "never-asked-for"}, given)
        given.flush()
        self.given = given.name
        box.session["standby"]["secrets_dir"] = self.identity()
        for patch in (
            mock.patch.object(fl, "SECRETS_DIR", self.secrets),
            mock.patch.object(fl, "_net_fakes_text", lambda: None),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def identity(self) -> list[int]:
        st = self.folder.lstat()
        return [st.st_dev, st.st_ino]

    def args(self, **kw: object) -> SimpleNamespace:
        return R2.warm_args(
            **{"secrets": self.given, "secret_env": ["API_KEY=pin"], **kw}
        )

    def host(self, **over: object) -> Record:
        return self.box.ns(
            **{"_claim_secrets": fl._claim_secrets, "Fail": fl.Fail, **over}
        )

    def values(self) -> list[Path]:
        """every file below the box that holds a value"""
        return [
            p
            for p in self.box.root.rglob("*")
            if p.is_file() and VALUE.encode() in p.read_bytes()
        ]


class TheClaim(Case):
    def claimed(self, **over: object) -> tuple[Record, list[tuple[str, list[str]]]]:
        """one claim that the runner answers; what lay in the phone's folder as the claim was written and as the runner was asked"""
        ns, steps = self.host(**over), []
        write, ask = ns["write_session"], ns["control_write"]

        def looked(step: str) -> None:
            steps.append((step, sorted(p.name for p in self.folder.iterdir())))

        def write_session(*a: object, **k: object) -> bool:
            looked("claim")
            return write(*a, **k)

        def control_write(fd: int, name: str, body: Record) -> None:
            looked("request")
            ask(fd, name, body)
            self.box.session.update(state="ready", ready_at=time.time(), ui=True)

        ns.update(write_session=write_session, control_write=control_write)
        self.assertTrue(ns["_up_warm"](self.args())["ok"])
        request = json.loads((self.box.ctl / "frostline-claim.req").read_text())
        return request, steps

    def test_the_file_is_named_once_the_phone_is_its_own(self) -> None:
        request, steps = self.claimed()
        self.assertEqual(steps, [("claim", []), ("request", ["launch.json"])])
        payload = self.folder / "launch.json"
        self.assertEqual(stat.S_IMODE(payload.stat().st_mode), 0o600)
        body = json.loads(payload.read_text())
        self.assertEqual((body["env"], body["args"]), ({"API_KEY": VALUE}, None))
        self.assertIs(request["secrets"], True)

    def test_the_value_is_in_that_file_alone(self) -> None:
        request, _ = self.claimed()
        self.assertEqual(self.values(), [self.folder / "launch.json"])
        self.assertNotIn(VALUE, json.dumps(self.box.session))
        self.assertNotIn(str(self.folder), json.dumps(request))
        self.assertEqual(
            self.box.session["secrets"],
            {"env": ["API_KEY"], "args": [], "file": str(self.folder / "launch.json")},
        )
        self.assertNotIn("never-asked-for", (self.folder / "launch.json").read_text())

    def test_a_claim_without_secrets_says_so(self) -> None:
        ns = self.host()
        ask = ns["control_write"]

        def control_write(fd: int, name: str, body: Record) -> None:
            ask(fd, name, body)
            self.box.session.update(state="ready", ready_at=time.time(), ui=True)

        ns["control_write"] = control_write
        ns["_up_warm"](R2.warm_args())
        request = json.loads((self.box.ctl / "frostline-claim.req").read_text())
        self.assertIs(request["secrets"], False)
        self.assertNotIn("secrets", self.box.session)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_refused_claim_has_written_no_value(self) -> None:
        self.box.decisions["app"] = dict(R2.PROF, metal=True)
        before = self.identity()
        with self.assertRaises(fl.Fail):
            self.host()["_up_warm"](self.args())
        self.assertEqual((self.values(), self.box.writes), ([], []))
        self.assertEqual(
            (self.box.session["state"], self.identity()), ("standby", before)
        )

    def test_a_name_that_the_file_does_not_hold_leaves_the_phone_free(self) -> None:
        with self.assertRaisesRegex(fl.Fail, "no secret named"):
            self.host()["_up_warm"](self.args(secret_env=["API_KEY=pen"]))
        self.assertEqual((self.values(), self.box.writes), ([], []))

    def ends(self, ns: Record) -> None:
        """the phone is free for no other `up`: its record stays a claimed one's, its supervisor is told to end it, and no value is left"""
        self.assertEqual(self.values(), [])
        self.assertEqual(self.box.session["state"], "launching")
        self.assertTrue(self.box.session["standby"]["claimed_at"])
        self.assertTrue((self.box.state / "stop-agent-1").exists())
        for given in (self.args(), R2.warm_args()):
            with self.assertRaises(fl.Fail):
                ns["_up_warm"](given)
        self.assertFalse((self.box.ctl / "frostline-claim.req").exists())

    def test_a_phone_that_has_seen_the_values_is_never_free_again(self) -> None:
        """the disk is full, or somebody ends the `up`, between the file and the request"""
        for error in (OSError(28, "no space"), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                self.setUp()
                ns = self.host()
                ask = ns["control_write"]

                def no_request(
                    fd: int,
                    name: str,
                    body: Record,
                    error: BaseException = error,
                    ask: Callable[..., None] = ask,
                ) -> None:
                    if name != "frostline-claim.req":
                        ask(fd, name, body)
                        return
                    self.assertEqual(self.values(), [self.folder / "launch.json"])
                    raise error

                ns["control_write"] = no_request
                with self.assertRaises(type(error)):
                    ns["_up_warm"](self.args())
                self.assertTrue((self.box.ctl / "teardown").exists())
                self.ends(ns)

    def test_an_up_that_ends_while_the_file_gets_its_name(self) -> None:
        link = cast("Callable[..., None]", os.link)
        ns = self.host()

        def linked(*a: object, **k: object) -> None:
            link(*a, **k)
            raise KeyboardInterrupt

        with (
            mock.patch.object(fl.os, "link", linked),
            self.assertRaises(KeyboardInterrupt),
        ):
            ns["_up_warm"](self.args())
        self.ends(ns)

    def test_a_claim_that_fails_before_the_file_has_a_name_frees_the_phone(
        self,
    ) -> None:
        def show(*_a: object) -> None:
            raise OSError(28, "no space")

        before, ns = self.identity(), self.host(show_to_tree=show)
        with self.assertRaises(OSError):
            ns["_up_warm"](self.args())
        self.assertEqual(self.values(), [])
        self.assertEqual(self.box.session["state"], "standby")
        self.assertNotIn("claimed_at", self.box.session["standby"])
        self.assertIsNone(self.box.session["secrets"])
        self.assertEqual(self.identity(), before)  # the folder that the phone sees
        self.assertIsNone(ns["_claim_secrets_refused"](self.args(), self.box.session))

    def test_a_file_at_the_place_of_the_values_ends_the_phone(self) -> None:
        """a process of the phone made it: this `up` starts plainly once the phone is gone, and no later one meets that phone"""
        planted = self.folder / "launch.json"
        planted.write_text("theirs")
        ns = self.host(_warm_mismatch=lambda *_a: None)
        args, gone = self.args(), []
        with self.assertRaises(fl.Fail) as caught:
            ns["_up_warm"](args)
        self.assertEqual(caught.exception.kind, "no-session")
        self.assertNotIn(VALUE, str(caught.exception))
        self.assertEqual(planted.read_text(), "theirs")  # not ours to take
        self.ends(ns)
        # as `up` goes on from there
        self.box.session.update(state="standby", standby=self.free())
        (self.box.state / "stop-agent-1").unlink()
        pool = R2.load(
            Path(fl.__file__),
            {"_pool_up"},
            {"POOL_LOCK_WAIT_S", "STANDBY_BOOTING"},
            dict(
                ns,
                _app_args_public=lambda _a: [],
                _pool_lock=lambda path, _wait: os.open(path, os.O_RDWR | os.O_CREAT),
                _pool_epoch=lambda **_k: None,
                _pool_cancel_request=lambda: None,
                _pool_wait_gone=lambda s: gone.append(s["id"]) or 0.1,
                _pool_discard=lambda *_a: self.fail("it is claimed"),
            ),
        )
        self.assertIsNone(pool["_pool_up"](args))  # None: a plain start
        self.assertEqual(gone, ["agent-1"])
        self.assertEqual(args._warm["path"], "plain")

    def free(self) -> Record:
        return {"profile_app": "/x/Preferences.app", "secrets_dir": self.identity()}

    def test_no_values_where_a_file_must_have_a_name(self) -> None:
        real = cast("Callable[..., int]", os.open)

        def no_nameless(path: object, flags: int, *a: object, **k: object) -> int:
            if flags & os.O_TMPFILE == os.O_TMPFILE:
                raise OSError(95, "not supported")
            return real(path, flags, *a, **k)

        with (
            mock.patch.object(fl.os, "open", no_nameless),
            self.assertRaises(fl.Fail) as caught,
        ):
            self.host()["_up_warm"](self.args())
        self.assertEqual(caught.exception.kind, "unsupported")  # a plain start
        self.assertEqual((self.values(), self.box.writes), ([], []))

    def test_a_folder_that_was_made_again_is_not_the_phones(self) -> None:
        """a sweep took the phone's folder, or the claim's own file made one: the phone sees the old one and would find nothing"""
        kept = (
            self.secrets / "kept"
        )  # so that the number of the old one is not given out again
        self.folder.rename(kept)
        with self.assertRaisesRegex(fl.Fail, "is gone"):
            self.host()["_up_warm"](self.args())
        self.assertEqual((self.values(), self.box.writes), ([], []))

    def test_what_sends_such_an_up_to_a_plain_start(self) -> None:
        refused = self.host()["_claim_secrets_refused"]
        phone = self.box.session
        self.assertIsNone(refused(self.args(), phone))
        self.assertIsNone(refused(R2.warm_args(), phone))
        for args, record, why in (
            (
                self.args(),
                dict(phone, standby={}),
                "cannot take them",
            ),  # an older kit's phone
            (self.args(), dict(phone, standby={"secrets_dir": [1, 2]}), "is gone"),
            (self.args(), dict(phone, id="agent-2"), "is gone"),
            (
                self.args(secret_env=[]),
                phone,
                "--secrets",
            ),  # the plain start says what is wrong with it
        ):
            self.assertIn(why, refused(args, record) or "")

    def test_what_came_by_stdin_is_there_for_the_plain_start_after_it(self) -> None:
        fl._secrets_stdin.cache_clear()
        self.addCleanup(fl._secrets_stdin.cache_clear)
        source = mock.Mock(read=mock.Mock(side_effect=[json.dumps({"pin": VALUE}), ""]))
        with mock.patch.object(fl.sys, "stdin", source):
            for sid in ("agent-1", "agent-9"):
                pending, kept = fl._launch_secrets(
                    self.args(secrets="-", app_arg=[]), sid
                )
                self.assertEqual(kept["env"], ["API_KEY"])
                pending.unlink()


class ThePhoneThatWaits(Case):
    def supervise(self, **over: object) -> bool:
        stop = self.box.root / "stop"
        stop.write_text("down")
        return self.host(**over)["_supervise_standby"](
            dict(self.box.session), R2.FakeProc(), stop, lambda **_kw: None
        )

    def test_its_folder_goes_with_it_and_what_a_killed_up_left_there(self) -> None:
        outside = self.box.root / "outside"
        outside.mkdir()
        (outside / "theirs").write_text("theirs")
        (self.folder / "launch.json").write_text(VALUE)
        # a process of the phone gave it other names
        os.link(self.folder / "launch.json", self.folder / "again")
        (self.folder / "deep").mkdir()
        os.link(self.folder / "launch.json", self.folder / "deep/copy")
        (self.folder / "deep/link").symlink_to(outside)
        self.assertFalse(self.supervise())
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.values(), [])
        self.assertEqual((outside / "theirs").read_text(), "theirs")

    def test_what_is_not_the_phones_stays(self) -> None:
        outside = self.box.root / "outside"
        outside.mkdir()
        (outside / "launch.json").write_text("theirs")
        self.folder.rmdir()
        self.folder.symlink_to(outside)
        self.supervise()
        self.assertEqual((outside / "launch.json").read_text(), "theirs")

    def test_a_phone_that_was_taken_leaves_the_file_to_its_runner(self) -> None:
        (self.folder / "launch.json").write_text(VALUE)
        (self.box.ctl / "standby.ready").write_text("{}")
        (self.box.ctl / "frostline-claim.taken").write_text("{}")
        self.assertTrue(
            self.host()["_supervise_standby"](
                dict(self.box.session),
                R2.FakeProc(),
                self.box.root / "stop",
                lambda **_kw: None,
            )
        )
        self.assertTrue((self.folder / "launch.json").exists())

    def test_no_sweep_takes_the_folder_of_a_phone_that_still_waits(self) -> None:
        os.utime(self.folder, (1, 1))
        self.box.ctl.rmdir()  # it still boots: the supervisor looks four times a second
        stop, looks = self.box.root / "stop", []

        def poll() -> bool:
            if looks:  # from its second look on
                fl._sweep_launch_secrets()
                stop.write_text("down")
            looks.append(self.folder.is_dir())
            return False

        self.host()["_supervise_standby"](
            dict(self.box.session), R2.FakeProc(poll), stop, lambda **_kw: None
        )
        self.assertEqual(looks, [True, True])

    def test_it_starts_with_an_empty_folder_that_its_record_names(self) -> None:
        fn = fl._standby_secrets_id
        host = mock.Mock(SECRETS_DIR=self.secrets)
        host._standby_secrets_id = fn
        named = up_effects.standby_secrets(host, "agent-5")
        folder = self.secrets / "agent-5"
        st = folder.lstat()
        self.assertEqual(named, [st.st_dev, st.st_ino])
        self.assertEqual(
            (stat.S_IMODE(st.st_mode), list(folder.iterdir())), (0o700, [])
        )
        host.write_session = mock.Mock()
        for standby in (True, False):  # as `up` publishes its record
            record: Record = {"id": "agent-6", "app": None}
            up_effects.publish_session(
                fl.argparse.Namespace(standby=standby, standby_idle_s=0),
                host,
                record,
                None,
                0,
                None,
            )
            self.assertEqual("secrets_dir" in record.get("standby", {}), standby)
            self.assertEqual((self.secrets / "agent-6").is_dir(), True)
        host.SECRETS_DIR = (
            self.box.app / "Info.plist"
        )  # no folder can be made there: a phone that takes no secrets
        self.assertIsNone(up_effects.standby_secrets(host, "agent-5"))


if __name__ == "__main__":
    unittest.main()
