"""`up --date`: the words it takes, the variant token, the launcher's flag, and that a phone on another date is never answered as `already`.

Run: cd canon/stack/tools && python3 -m unittest tests.test_up_date"""

import argparse
import datetime
import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_human as H  # noqa: E402
from frostline_commands import up_effects  # noqa: E402
from frostline_commands.launch_date import HELP, launch_date  # noqa: E402

SPEC = importlib.util.spec_from_file_location(
    "launch_date_under_test", TOOLS.parent / "runner/launch.py"
)
assert SPEC is not None and SPEC.loader is not None
launch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launch)

NOW = datetime.datetime(2027, 1, 2, 10, 30, 15, tzinfo=datetime.UTC)
NEW_YORK = "America/New_York"


def seconds(text: str) -> int:
    return int(datetime.datetime.fromisoformat(text).timestamp())


class Fail(Exception):
    def __init__(self, cls: str, message: str, **fields: object) -> None:
        super().__init__(cls, message)
        self.cls, self.message, self.fields = cls, message, fields


class Words(unittest.TestCase):
    def test_what_each_form_means(self) -> None:
        for value, zone, want, exact in (
            ("2027-12-31 23:58", None, "2027-12-31T23:58:00+00:00", True),
            ("2027-12-31T23:58:30", None, "2027-12-31T23:58:30+00:00", True),
            # the phone's own zone, in winter and in summer
            ("2027-12-31 23:58", NEW_YORK, "2027-12-31T23:58:00-05:00", True),
            ("2027-07-04 09:00", NEW_YORK, "2027-07-04T09:00:00-04:00", True),
            # a zone of its own wins
            ("2027-12-31 23:58Z", NEW_YORK, "2027-12-31T23:58:00+00:00", True),
            ("2027-12-31 23:58+0530", None, "2027-12-31T23:58:00+05:30", True),
            # a day keeps the time of day, there
            ("2024-02-29", None, "2024-02-29T10:30:15+00:00", False),
            ("2024-02-29", NEW_YORK, "2024-02-29T05:30:15-05:00", False),
            ("+3d", None, "2027-01-05T10:30:15+00:00", False),
            ("-2h", NEW_YORK, "2027-01-02T08:30:15+00:00", False),
            ("+45m", None, "2027-01-02T11:15:15+00:00", False),
            ("+1w", None, "2027-01-09T10:30:15+00:00", False),
        ):
            with self.subTest(value=value, zone=zone):
                got = launch_date(value, zone, NOW.timestamp())
                self.assertEqual(got, (seconds(want), exact))

    def test_what_is_no_date_is_refused_with_the_forms(self) -> None:
        for value in (
            "",
            "tomorrow",
            "2027-02-30",
            "2027-12-31 24:30",
            "31.12.2027",
            "3d",
            "+3y",
            "2000-12-31",
            "2038-01-01",
            "+99999w",
            "2027-12-31 23:58 ",
            "\u0662\u0660\u0662\u0667-12-31",
        ):
            with self.subTest(value), self.assertRaises(ValueError) as no:
                launch_date(value, None, NOW.timestamp())
            self.assertEqual(str(no.exception), HELP)


class Launch(unittest.TestCase):
    def token(self, **given: object) -> str:
        a = argparse.Namespace(variant="lean+tz.America.New_York", **given)
        host = mock.Mock(DEVICE_SETTING_FLAGS=(), Fail=Fail)
        up_effects.staged_variant(a, host, [])
        return a.variant

    def test_the_option_is_a_token_the_launcher_accepts(self) -> None:
        got = self.token(date="2027-12-31 23:58")
        want = f"date.{seconds('2027-12-31T23:58:00-05:00')}"
        self.assertEqual(got, "lean+tz.America.New_York+" + want)
        self.assertEqual(launch.check_variant(got)["dropped"], [])
        self.assertEqual(self.token(), "lean+tz.America.New_York")

    def test_no_date_and_a_scale_without_a_clock_page_are_refused(self) -> None:
        for given, words in (
            ({"date": "soon"}, HELP),
            ({"date": "+3d", "time_scale": 65}, "--time-scale of 64 or less"),
        ):
            with self.subTest(given), self.assertRaises(Fail) as no:
                self.token(**given)
            self.assertEqual(no.exception.cls, "usage")
            self.assertIn(words, no.exception.message)
        self.assertIn("date.", self.token(date="+3d", time_scale=64))

    def test_a_recipe_never_replays_it(self) -> None:
        stored = {"variant": "lean+date.1830297480"}
        self.assertEqual(H._recipe_without_diagnostics(stored), {"variant": "lean"})

    def already(self, variant: str, date: str | None) -> bool:
        host = mock.Mock(DEVICE="d1", _DEV_ARG="d1", Fail=Fail, ERR=F.ERR)
        host.read_session.return_value = {
            "id": "s1",
            "state": "ready",
            "app": {"bundle_id": "com.example.demo", "display": "Demo"},
            "variant": variant,
        }
        host.supervisor_alive.return_value = True
        host._holder.return_value = {"app": "Demo", "device": "d1"}
        host._resolve_caller_app.return_value = None
        host.H.norm = str.lower
        a = argparse.Namespace(target="Demo", date=date)
        with mock.patch.object(up_effects.time, "time", NOW.timestamp):
            got = up_effects.running_app_reply(a, host)
        assert got is not None
        return bool(got["already"])

    def test_a_phone_on_another_date_is_not_already_up(self) -> None:
        there = f"lean+date.{seconds('2027-12-31T23:58:00+00:00')}"
        self.assertTrue(self.already("lean", None))
        self.assertTrue(self.already(there, None))
        self.assertTrue(self.already(there, "2027-12-31 23:58"))
        self.assertTrue(self.already(there, "2027-12-31"))
        for variant, date in (
            ("lean", "2027-12-31 23:58"),
            (there, "2027-12-31 23:59"),
            (there, "2028-01-02"),
            (there, "+3d"),
        ):
            with (
                self.subTest(variant=variant, date=date),
                self.assertRaisesRegex(Fail, "Demo is up on another date") as no,
            ):
                self.already(variant, date)
            said = F.ERR.settled(no.exception.fields, "d1")
            self.assertTrue(said["hint"].endswith("start the app again with --date"))


if __name__ == "__main__":
    unittest.main()
