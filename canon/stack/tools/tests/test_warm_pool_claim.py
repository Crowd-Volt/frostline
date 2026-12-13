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


if __name__ == '__main__':
    unittest.main()
