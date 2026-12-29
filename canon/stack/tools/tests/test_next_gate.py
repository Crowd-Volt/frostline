"""The one gate of a finished answer: what stands under `next` is one command that runs, and it names the phone of its call."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
_KIT = tempfile.TemporaryDirectory()  # frostline_core looks for a kit when it is read
os.environ.setdefault("FROSTLINE_HOME", _KIT.name)
os.environ.setdefault("FROSTLINE_STATE", _KIT.name)

import frostline_client_main as CLIENT  # noqa: E402
import frostline_core as CORE  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_human as HUMAN  # noqa: E402
import frostline_update as UPDATE  # noqa: E402


def printed(call: Callable[[], object]) -> str:
    """what CALL prints on both streams, also when it ends the process"""
    out = io.StringIO()
    with (
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(out),
        contextlib.suppress(SystemExit),
    ):
        call()
    return out.getvalue()


def answer_of(failure: str) -> dict[str, Any]:
    """what `frostline --device d1 status` answers when its handler runs FAILURE, in a process of its own: main() arms guards that stay"""
    code = (
        f"import sys; sys.argv = ['frostline', '--device', 'd1', 'status']; sys.path.insert(0, {str(HERE)!r})\n"
        "from dataclasses import replace\n"
        "import frostline_core as F\n"
        "from frostline_commands import registry\n"
        f"def boom(a, host):\n    {failure}\n"
        "registry.COMMANDS = tuple(replace(c, handler=boom) if c.name == 'status' else c for c in registry.COMMANDS)\n"
        "F.main()"
    )
    run = subprocess.run(
        [sys.executable, "-B", "-c", code],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        env={**os.environ, "FROSTLINE_OUTPUT": "json"},
        timeout=60,
        check=False,
    )
    if not run.stdout.strip():
        raise AssertionError(run.stderr)
    reply: dict[str, Any] = json.loads(run.stdout.splitlines()[-1])
    return reply


class ATextUnderNext(unittest.TestCase):
    """what no Step of this process wrote: a line of another program, of an older kit, of a record"""

    def test_a_command_stays_and_words_are_a_hint(self) -> None:
        for line, runs in {
            "frostline look": True, "frostline --device d1 wait 'Sign in, now' --timeout 10": True, "frostline tap NAME": True, "chmod a+rX '/a b'": True,
            "sudo frostline team add ana": True, "frostline run show --json": True,
            "frostline setup, then retry": False, "frostline up NAME": False, "frostline down --all --wait": False, "frostline down": False,
            "frostline gc --yes": False, "frostline look; frostline status": False, "frostline lok": False, "frostline look --no-such-option": False,
            "frostline wait 'Sign in": False, "sudo rm -rf /": False, "ask the administrator": False,
        }.items():  # fmt: skip
            with self.subTest(line):
                said = ERR.settled({"ok": False, "next": line, "hint": "it is late"})
                want = {"next": line, "hint": "it is late"} if runs else {"hint": f"it is late; {line}"}  # fmt: skip
                self.assertEqual(said, {"ok": False, **want})

    def test_the_words_beside_a_command_and_the_other_commands(self) -> None:
        said = ERR.settled({"ok": False, "next": "frostline look   (the labels)", "or": ["frostline status", "or wait"]}, "d1")  # fmt: skip
        self.assertEqual(said, {"ok": False, "next": "frostline --device d1 look", "or": ["frostline --device d1 status"], "hint": "the labels; or wait"})  # fmt: skip

    def test_a_page_number_and_an_answers_own_value_stay(self) -> None:
        for answer in ({"ok": True, "next": 7}, {"ok": True, "next": "cursor-2"}):
            self.assertEqual(ERR.settled(dict(answer), "d1"), answer)

    def test_a_reading_leaves_no_duration_behind(self) -> None:
        before = dict(CORE.DUR_ECHO)
        self.assertIsNone(CORE.refused_call(["wait", "Save", "--timeout", "10"]))
        self.assertEqual(dict(CORE.DUR_ECHO), before)


class ALineOfTheInstaller(unittest.TestCase):
    def test_only_a_whole_command_is_one(self) -> None:
        for line, want in {
            "frostline gc --dry-run --free-to 40   (it lists what goes)": {"next": "frostline gc --dry-run --free-to 40", "hint": "it lists what goes"},
            "sudo frostline team add bo   (this machine has a team)": {"next": "sudo frostline team add bo", "hint": "this machine has a team"},
            "frostline gc --yes --free-to 40, then this update again   (--dry-run in place of --yes lists it first)": None,
            "frostline gc --yes --free-to 40": None, "frostline down --all": None, "frostline gc --dry-run, then this update again": None,
            "this machine has a team: sudo frostline team add bo": None, "sudo frostline team add NAME": None, "as me, frostline down --all": None,
            "frostline update.": None, "frostline 'open": None, "": {},
        }.items():  # fmt: skip
            with self.subTest(line):
                self.assertEqual(UPDATE.way_on(line), {"hint": line} if want is None else want)  # fmt: skip


class APathInACommand(unittest.TestCase):
    """the core hands a step a private folder, and the answer names the caller's own"""

    PRIVATE = "/run/frostline/9/flow"

    def said(self, folder: str, answer: dict[str, Any]) -> dict[str, Any]:
        with (
            mock.patch.object(CORE, "PRIVATE_PATHS", {self.PRIVATE: folder}),
            mock.patch.object(CORE, "HUMAN", False),
            mock.patch.object(CORE, "DEVICE", "d1"),
        ):
            reply: dict[str, Any] = json.loads(printed(lambda: CORE.emit(answer)))
        return reply

    def test_the_callers_folder_is_one_word(self) -> None:
        for folder in ("/home/me/my flows", "/home/me/it's mine", "/home/me/flows"):
            with self.subTest(folder):
                file = f"{self.PRIVATE}/login.yaml"
                reply = self.said(folder, {
                    "ok": False, "cmd": "test", "error": "usage", "message": f"no app in {file}",
                    "next": ERR.Step("test", "flow", file, ways=[ERR.Step("look")]),
                })  # fmt: skip
                self.assertEqual(shlex.split(reply["next"]), ["frostline", "--device", "d1", "test", "flow", f"{folder}/login.yaml"])  # fmt: skip
                self.assertEqual(reply["or"], ["frostline --device d1 look"])
                self.assertEqual(reply["message"], f"no app in {folder}/login.yaml")

    def test_a_file_of_the_administrators_is_no_command(self) -> None:
        def hidden(text: str, typed: object = None) -> tuple[str, list[str]]:
            return text.replace("/root/secret", "a file"), ["/root/secret"] if "/root/secret" in text else []  # fmt: skip

        step = ERR.Step("a+rX", "/root/secret/My.app/Info.plist", program="chmod", ways=[ERR.Step("look")])  # fmt: skip
        with mock.patch.object(ERR, "caller_readable", hidden):
            answer: dict[str, Any] = dict(step.said("d1"))
            self.assertEqual(ERR.without_private_files(answer), ["/root/secret"])
            self.assertEqual(answer, {"next": "frostline --device d1 look"})
            alone: dict[str, Any] = {"next": "chmod a+rX /root/secret"}
            ERR.without_private_files(alone)
            self.assertEqual(alone, {"hint": "the way on needs a file that only the administrator can read"})  # fmt: skip

    def test_a_failure_offers_no_command_on_such_a_file(self) -> None:
        said = answer_of(
            "F.ERR.caller_readable = lambda text, **_: (text, ['/x/Info.plist'] if '/x/Info.plist' in str(text) else []); "
            "raise F.Fail('gone', 'no', next=F.ERR.Step('a+r', '/x/Info.plist', program='chmod', ways=[F.ERR.Step('look')]))"
        )
        self.assertEqual((said["next"], said.get("or"), said["admin_only"]), ("frostline --device d1 look", None, ["/x/Info.plist"]))  # fmt: skip


class ThePhoneOfTheCall(unittest.TestCase):
    """each place that writes a step for its own answer"""

    def test_the_last_gate_of_every_answer(self) -> None:
        with (
            mock.patch.object(CORE, "HUMAN", False),
            mock.patch.object(CORE, "DEVICE", "d1"),
        ):
            out = printed(lambda: CORE.emit({"ok": True, "cmd": "x", "next": ERR.Step("look")}))  # fmt: skip
        self.assertEqual(json.loads(out)["next"], "frostline --device d1 look")

    def test_the_step_of_an_errors_kind(self) -> None:
        said = answer_of("raise F.Fail('timeout', 'it took too long')")
        self.assertEqual(said["next"], CORE.NEXT_BY_KIND["timeout"].said("d1")["next"])

    def test_a_usage_error(self) -> None:
        with (
            mock.patch.object(CORE, "HUMAN", False),
            mock.patch.object(CORE, "DEVICE", "d1"),
            mock.patch.object(CORE, "ARGV", ["frames", "x"]),
            mock.patch.object(CORE, "_ROOT_PARSER", []),
            mock.patch.object(CORE.CU, "usage_extra", return_value={"next": ERR.Step("look")}),
        ):  # fmt: skip
            parser = CORE.parser()
            out = printed(lambda: parser.error("no such verb"))
        self.assertEqual(json.loads(out)["next"], "frostline --device d1 look")

    def test_the_client(self) -> None:
        with mock.patch.object(CLIENT, "DEVICE_ARG", "d1", create=True):
            out = printed(lambda: CLIENT._out_fail("tap", True, "no", ERR.Step("look")))
        self.assertIn("Next:  frostline --device d1 look\n", out)
        self.assertEqual(json.loads(out.splitlines()[-1])["next"], "frostline --device d1 look")  # fmt: skip

    def test_a_removed_name_shows_its_way_on_in_a_terminal(self) -> None:
        message, step = CORE.CU.removed_box_command(["svc", "ls"]) or ("", None)
        out = printed(lambda: CLIENT._out_fail("svc", False, message, step, error="removed"))  # fmt: skip
        self.assertEqual(out, "removed: Run it yourself on your machine: a forward lets the phone reach its port.\n  Next:  frostline net forward --help\n")  # fmt: skip

    def test_the_words_for_a_person(self) -> None:
        plain: Any = SimpleNamespace(mark=lambda _: "x", c=lambda _style, text: text)
        with mock.patch.dict("os.environ", {"FROSTLINE_DEVICE": "d1"}):
            lines = HUMAN.failure(plain, "tap", "timeout", "it took too long", {})
            if not any("--device d1" in line for line in lines):
                self.fail("\n".join(lines))


class AnUpWhosePlaceIsTaken(unittest.TestCase):
    def step(self, session: dict[str, Any] | None = None, same_app: bool = False, exited: bool = False, argv: tuple[str, ...] = ("up", "Demo")) -> dict[str, Any]:  # fmt: skip
        with (
            mock.patch.object(CORE, "DEVICE", "d1"),
            mock.patch.object(CORE, "TYPED_UP", list(argv)),
        ):
            return dict(CORE.busy_next(session, same_app, exited).said("d1"))

    def test_it_starts_no_other_phone_and_ends_none(self) -> None:
        for session, same_app, want in (
            (None, False, "frostline --device d1 status"),
            ({"state": "ready"}, True, "frostline --device d1 look"),
            ({"state": "stopping"}, True, "frostline --device d1 wait --for device-gone --timeout 120"),
        ):  # fmt: skip
            said = self.step(session, same_app)
            self.assertEqual((said["next"], said.get("or")), (want, None))
            self.assertTrue(said["hint"])

    def test_a_phone_on_another_ios_is_no_way_on(self) -> None:
        """`up --runtime 27.2` of the app that this phone runs on iOS 26.5 was told to go on with it there"""
        key = "ios-99.0-99Z99-arm64"
        for variant, asked, two in (
            ("lean", None, None),
            (f"runtime.{key}+lean", key, None),
            ("lean", key, ("26.5", "99.0")),
            (f"runtime.{key}", None, ("99.0", "26.5")),
        ):
            with self.subTest(variant=variant, asked=asked):
                self.assertEqual(CORE.other_ios({"variant": variant}, asked), two)
        with mock.patch.object(CORE, "DEVICE", "d1"):
            said = CORE.busy_next({}, True, True, ("26.5", "99.0")).said("d1")
        self.assertEqual(said["next"], "frostline --device d1 status")
        self.assertTrue(
            said["hint"].startswith(
                "d1 runs iOS 26.5: for iOS 99.0 give the up another"
            ),
            said,
        )

    def test_an_app_that_has_exited_is_started_again_where_it_was(self) -> None:
        said = self.step({"state": "ready"}, same_app=True, exited=True)
        self.assertEqual(
            (said["next"], said["or"]),
            ("frostline --device d1 relaunch", ["frostline --device d1 autopsy"]),
        )
        self.assertEqual(
            self.step({"state": "ready"}, exited=True)["next"],
            "frostline --device d1 status",
        )  # another app was asked for

    def test_an_answer_never_repeats_an_apps_argument(self) -> None:
        secret = ("up", "Demo", "--app-arg", "--token=S3CRET")
        self.assertNotIn("S3CRET", str(self.step(argv=secret)))
        for typed in (secret, ("up", "Demo", "--app-arg=--token=S3CRET")):
            with mock.patch.object(CORE, "TYPED_UP", list(typed)):
                said = CORE._same_up_on_device(device="auto").said("d1")
            self.assertEqual(said, {"hint": "type the same line again with --device auto"})  # fmt: skip
        with mock.patch.object(
            CORE, "TYPED_UP", ["up", "--runtime=ios-99.0-99Z99-arm64", "--", "Demo"]
        ):  # as the core hands it over
            said = CORE._same_up_on_device(device="auto").said("d1")
        self.assertEqual(said["next"], "frostline --device auto up Demo --runtime 99.0")
        with mock.patch.object(CORE, "TYPED_UP", ["up", "Demo", "--", "--app-arg"]):
            self.assertIn("next", CORE._same_up_on_device(device="auto").said("d1"))


class TheOlderFieldOfTheOtherWays(unittest.TestCase):
    """next_options was in four refusals of 0.2.0, and scripts read it. It stays beside `or` for one release; the version after that has neither the
    field, nor this class, nor the sentence in docs/agents.md"""

    def full(self) -> dict[str, object]:
        with (
            mock.patch.object(CORE, "DEVICE", "d1"),
            mock.patch.object(CORE, "device_budget", return_value={}),
            mock.patch.object(CORE, "_holders", return_value=[]),
            mock.patch.object(CORE, "_capacity_why", return_value="no memory"),
            self.assertRaises(CORE.Fail) as refused,
        ):
            CORE.capacity_check(evict=False)
        return refused.exception.extra

    def test_each_still_has_it(self) -> None:
        # what 0.2.0 wrote there, without its words behind a command, and without the end of somebody's device on a full box
        for name, (extra, of_020) in {
            "home-not-ready": (ERR.home_not_ready(60, {}, None)[1], ["down", "autopsy"]),
            "launch-ended-early": (ERR.launch_ended_early(None)[1], ["logs --launcher"]),
            "verify-failed": (ERR.verify_failed("kit_verify.py", "kit verify: PROBLEM a file differs")[1], ["setup --derive", "doctor"]),
            "full": (self.full(), ["device list"]),
        }.items():  # fmt: skip
            with self.subTest(name):
                said = ERR.settled(extra, "d1")
                calls = [
                    line.removeprefix("frostline ").removeprefix("--device d1 ")
                    for line in said["next_options"]
                ]
                self.assertEqual(calls, of_020)
                for line in said["next_options"]:
                    self.assertIsNotNone(ERR.words_of(line), line)
                    self.assertIn(line, [said["next"], *said.get("or", [])])

    def test_no_new_refusal_gets_it(self) -> None:
        tools = Path(CORE.__file__).parent
        writes = {
            path.name: found
            for path in sorted(
                [*tools.glob("frostline*.py"), *tools.glob("frostline_commands/*.py")]
            )
            if (
                found := len(
                    re.findall(
                        r"(?:'next_options'|\"next_options\"): |\bnext_options=",
                        path.read_text(),
                    )
                )
            )
        }
        self.assertEqual(writes, {"frostline_core.py": 1, "frostline_errors.py": 3})


if __name__ == "__main__":
    unittest.main()
