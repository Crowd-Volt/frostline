"""lab 3 v193: `up --standby` / `up APP --warm` are opt-in flags
(a plain `up` never reads a standby), take a plain launch only, and a claim is refused when the app needs a launch decision the standby
did not start with (relaunch --app's rule: a need the standby has and the app lacks is fine)."""
import os
import unittest
from pathlib import Path
from types import SimpleNamespace

from warm_pool_fixture import load

HERE = Path(__file__).resolve().parent


class Fail(Exception):
    def __init__(self, kind, message, **extra):
        super().__init__(message)
        self.kind, self.extra = kind, extra


def _load():
    names = {'_warm_pool_args', '_standby_refusal', 'up_poll_verdict', '_standby_idle_s', '_warm_given'}
    consts = {'STANDBY_REFUSED', 'STANDBY_IDLE_DEFAULT_MIN', 'WARM_DEFAULT_ONLY', 'WARM_PLAIN_ONLY', 'WARM_POOL_CLAIM_MINUTES'}
    return load(HERE.parent / 'frostline_core.py', names, consts, {'os': os, 'Fail': Fail})


NS = _load()
PLAIN = {'standby': False, 'target': None, 'app': None, 'variant': None, 'dev': False, 'clear_state': False,
         'app_arg': [], 'metro': False, 'ephemeral': False}


def args(**kw):
    return SimpleNamespace(**dict(PLAIN, **kw))


class Gate(unittest.TestCase):
    def test_standby_defaults_and_options(self):
        a = args(standby=True, time_scale=1)
        NS['_warm_pool_args'](a)
        self.assertEqual((a.target, a.dev, a.ephemeral, a.variant), ('settings', True, True, 'standby'))
        self.assertEqual(a.minutes, 30 + 60)   # root 12-13: a refill's lifetime (idle + a claim), not up's 23
        a = args(standby=True, standby_idle='0', minutes=None)
        NS['_warm_pool_args'](a)
        self.assertEqual(a.minutes, 60)
        a = args(standby=True, minutes=15)   # a given --minutes stands
        NS['_warm_pool_args'](a)
        self.assertEqual(a.minutes, 15)
        a = args(standby=True, target='IceCubes')
        NS['_warm_pool_args'](a)
        self.assertEqual(a.target, 'IceCubes')
        for kw in ({'variant': 'device'}, {'app_arg': ['-x']}, {'clear_state': True}, {'dev': True}, {'time_scale': 4}):
            with self.assertRaises(Fail):
                NS['_warm_pool_args'](args(standby=True, **kw))
        with self.assertRaises(Fail):   # lab 3 v197: --no-warm is for a launch
            NS['_warm_pool_args'](args(standby=True, no_warm=True))
        with self.assertRaisesRegex(Fail, 'drop --runtime'):   # SEC-3495 C: a standby boots the default runtime only
            NS['_warm_pool_args'](args(standby=True, runtime='ios-99.0-99Z99-arm64'))


class Refusal(unittest.TestCase):
    PROF = {'services': None, 'bridge': None, 'tcc': None, 'scale': 3, 'metal': False}

    def test_same_decisions_claim(self):
        self.assertIsNone(NS['_standby_refusal'](self.PROF, dict(self.PROF), None))

    def test_a_need_the_standby_lacks_is_refused(self):
        for key, value in (('bridge', 'x.dylib'), ('services', 'fileprovider'), ('tcc', ['camera'])):
            why = NS['_standby_refusal'](self.PROF, dict(self.PROF, **{key: value}), None)
            self.assertIn('started without it', why)
        self.assertIn('Metal', NS['_standby_refusal'](self.PROF, dict(self.PROF, metal=True), None))
        self.assertIn('scale', NS['_standby_refusal'](self.PROF, dict(self.PROF, scale=1), None))
        self.assertIn('could not be read', NS['_standby_refusal'](self.PROF, dict(self.PROF, metal=None), None))
        self.assertIn('learned', NS['_standby_refusal'](self.PROF, dict(self.PROF), {'state': 'on'}))

    def test_a_need_only_the_standby_has_is_fine(self):
        full = dict(self.PROF, bridge='y.dylib', metal=True)
        self.assertIsNone(NS['_standby_refusal'](full, dict(self.PROF), None))


class PollVerdict(unittest.TestCase):
    def test_up_stops_at_standby_only_for_a_standby(self):
        v = NS['up_poll_verdict']
        self.assertEqual(v({'id': 's', 'state': 'standby', 'standby': {'profile_app': 'x'}}, 's', True), 'stop')
        self.assertEqual(v({'id': 's', 'state': 'launching'}, 's', True), 'wait')


class ClaimShowsItsOwnEntries(unittest.TestCase):
    """a claim shows the standby's tree the staged app and the app's own saved-data store with its lock file (never the
    device folder), under its own dn-*/v, before the claim is written (frostline_core claim_shown + show_to_tree, asked of
    the namespace service); a refused show fails it and detaches what it showed"""

    def setUp(self) -> None:
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "appdata/default/com.other").mkdir(parents=True)
        self.ns = load(
            Path(__file__).resolve().parent.parent / "frostline_core.py",
            {"claim_shown", "show_to_tree", "hide_from_tree"},
            set(),
            {
                "APPS": self.root / "frostline-apps",
                "APP_DATA": self.root / "appdata",
                "Fail": Fail,
                "Path": Path,
            },
        )

    def show(self, s: dict, shown: list, rc: int = 0, fail_at: int = -1) -> list:
        from unittest import mock

        import frostline_launch

        calls = self.calls = []

        def ask(argv: list) -> tuple:
            calls.append(argv)
            refused = argv[0] == "show" and (fail_at < 0 or len(calls) == fail_at + 1)
            return (rc if refused else 0), "refused: test"

        with mock.patch.object(frostline_launch, "mount_request", ask):
            self.ns["show_to_tree"](s, shown)
        return calls

    def test_the_app_and_the_apps_own_store_are_shown_to_the_standbys_own_namespace(
        self,
    ) -> None:
        shown = self.ns["claim_shown"](
            self.root / "frostline-apps/a1b2", self.root / "appdata/default/com.example.app"
        )
        self.assertEqual(
            shown,
            [
                ("apps", "a1b2"),
                ("appdata", "default/com.example.app"),
                ("appdata", "default/.com.example.app.lock"),
            ],
        )
        self.assertEqual(
            self.show({"prefix": "/st/dn-0123abcd/p"}, shown),
            [
                ["show", "apps", "a1b2", "dn-0123abcd"],
                ["show", "appdata", "default/com.example.app", "dn-0123abcd"],
                ["show", "appdata", "default/.com.example.app.lock", "dn-0123abcd"],
            ],
        )
        # made on the host before the show: the store a folder, its lock a file
        data = self.root / "appdata/default"
        self.assertTrue((data / "com.example.app").is_dir())
        self.assertTrue((data / ".com.example.app.lock").is_file())

    def test_nothing_outside_the_two_containers_is_shown(self) -> None:
        self.assertEqual(
            self.ns["claim_shown"](
                Path("/elsewhere/a1b2"), Path("/st/other/default/com.x")
            ),
            [],
        )
        self.assertEqual(self.show({}, [("apps", "a1b2")]), [])

    def test_a_refused_show_fails_the_claim(self) -> None:
        with self.assertRaises(Fail) as got:
            self.show({"prefix": "/st/dn-0123abcd/p"}, [("apps", "a1b2")], rc=32)
        self.assertEqual(got.exception.kind, "launch-failed")

    def test_a_refused_show_detaches_what_it_showed_before(self) -> None:
        shown = self.ns["claim_shown"](
            self.root / "frostline-apps/a1b2", self.root / "appdata/default/com.example.app"
        )
        with self.assertRaises(Fail):
            self.show({"prefix": "/st/dn-0123abcd/p"}, shown, rc=32, fail_at=2)
        self.assertEqual(
            self.calls[3:],
            [
                ["umount", "/st/dn-0123abcd/v/appdata/default/com.example.app"],
                ["umount", "/st/dn-0123abcd/v/apps/a1b2"],
            ],
        )

    def test_a_store_that_is_a_link_is_not_shown(self) -> None:
        (self.root / "appdata/default/com.link").symlink_to("com.other")
        with self.assertRaises(Fail) as got:
            self.show(
                {"prefix": "/st/dn-0123abcd/p"},
                self.ns["claim_shown"](None, self.root / "appdata/default/com.link"),
            )
        self.assertEqual(got.exception.kind, "launch-failed")
        self.assertEqual(self.calls, [])


if __name__ == '__main__':
    unittest.main()

