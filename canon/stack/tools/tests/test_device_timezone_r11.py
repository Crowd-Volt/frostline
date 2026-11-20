"""lab 5 r11: the device time zone. frostline up --timezone ZONE (default: the caller's TZ, else the host's zone) becomes
the launch.py token tz.<ZONE with . for />; run.py gives the device /etc/localtime and the zone database.
Run: python3 -m unittest canon/stack/tools/tests/test_device_timezone_r11.py"""
from _scratch import scratch_dir
import argparse
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-tz-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline as F   # noqa: E402
import frostline_mcp as M   # noqa: E402
from _names import RUNNER_PY

LAUNCH = HERE.parent / 'runner/launch.py'
RUNPY = HERE.parent.parent.parent / RUNNER_PY
HAVE_DB = (Path('/usr/share/zoneinfo') / 'America/New_York').is_file()


def variant(timezone=None, variant='', host=None):
    a = argparse.Namespace(variant=variant, timezone=timezone)
    with mock.patch.object(F, 'host_timezone', lambda env=None: host):
        F._timezone_variant(a)
    return a.variant


@unittest.skipUnless(HAVE_DB, 'this host has no zone database (tzdata)')
class Cli(unittest.TestCase):
    def test_flag(self):
        self.assertEqual(variant('America/New_York'), 'tz.America.New_York')
        self.assertEqual(variant('Asia/Kathmandu', 'uisdark'), 'uisdark+tz.Asia.Kathmandu')
        self.assertEqual(variant('America/Argentina/Buenos_Aires'), 'tz.America.Argentina.Buenos_Aires')

    def test_utc_is_no_token(self):
        for z in ('UTC', 'Etc/UTC', 'GMT'):
            self.assertEqual(variant(z, host='Europe/Paris'), '')
        self.assertEqual(variant(None, host=None), '')
        self.assertEqual(variant(None, host='Etc/UTC'), '')

    def test_default_follows_host(self):
        self.assertEqual(variant(None, host='Europe/Paris'), 'tz.Europe.Paris')
        self.assertEqual(variant('Asia/Tokyo', host='Europe/Paris'), 'tz.Asia.Tokyo')

    def test_token_given(self):
        self.assertEqual(variant(None, 'tz.Asia.Tokyo', host='Europe/Paris'), 'tz.Asia.Tokyo')
        with self.assertRaises(F.Fail):
            variant('Europe/Paris', 'tz.Asia.Tokyo')

    def test_refusals(self):
        for z in ('New York', 'America/Nowhere', '../etc/passwd', '/etc/passwd', 'America', 'zone.tab', 'Etc/GMT+5', ''):
            with self.assertRaises(F.Fail, msg=z):
                variant(z)

    def test_host_timezone(self):
        self.assertEqual(F.host_timezone({'TZ': 'Asia/Tokyo'}), 'Asia/Tokyo')
        self.assertEqual(F.host_timezone({'TZ': ':Asia/Tokyo'}), 'Asia/Tokyo')
        self.assertEqual(F.host_timezone({'TZ': 'UTC'}), 'UTC')
        with mock.patch.object(os, 'readlink', lambda p: '/usr/share/zoneinfo/Europe/Paris'):
            self.assertEqual(F.host_timezone({}), 'Europe/Paris')
            self.assertEqual(F.host_timezone({'TZ': 'EST5EDT,M3.2.0,M11.1.0'}), 'Europe/Paris')   # not a zone name: the host's zone

    def test_mcp(self):
        self.assertEqual(M.argv_for('up', {'app': 'Demo', 'timezone': 'America/New_York'})[-1], '--timezone=America/New_York')
        self.assertNotIn('timezone', ' '.join(M.argv_for('up', {'app': 'Demo'})))


class LaunchTokens(unittest.TestCase):
    """the launch.py token block, run on its own (launch.py needs a kit to import)"""
    def block(self, v):
        src = LAUNCH.read_text()
        start = src.index("    tzs = [t for t in tokens if t.startswith('tz.')]")
        end = src.index("    tokens -= set(tzs)\n") + len("    tokens -= set(tzs)\n")
        ns = {'re': re}
        exec('def f(args, tokens):\n' + src[start:end] + '    return device_timezone, tokens\n', ns)
        return ns['f'](argparse.Namespace(variant=v), set(v.split('+')) if v else set())

    def test_tokens(self):
        self.assertEqual(self.block(''), (None, set()))
        self.assertEqual(self.block('tz.America.New_York+uisdark'), ('America/New_York', {'uisdark'}))
        self.assertEqual(self.block('tz.America.Argentina.Buenos_Aires')[0], 'America/Argentina/Buenos_Aires')

    def test_bad_token(self):
        for v in ('tz.', 'tz.a.b.c.d', 'tz.America/New_York', 'tz.A.B+tz.C.D'):
            with self.assertRaises(AssertionError, msg=v):
                self.block(v)

    def test_flag_reaches_run_py(self):
        self.assertIn("flags += ['--device-timezone', device_timezone] if device_timezone else []", LAUNCH.read_text())


@unittest.skipUnless(HAVE_DB, 'this host has no zone database (tzdata)')
class RunPyFiles(unittest.TestCase):
    """the run.py block, run on its own"""
    def files(self, prefix, zone):
        src = RUNPY.read_text()
        start = src.index('        if args.device_timezone:\n')
        end = src.index('        # lab 4 t92 (board v2 cause 4)')
        ns = {'Path': Path, 'os': os, 're': re, 'shutil': shutil, 'time': time}
        exec('def f(args, prefix, record):\n' + src[start:end], ns)
        rec = {}
        ns['f'](argparse.Namespace(device_timezone=zone), prefix, rec)
        return rec.get('device_timezone')

    def test_absent_writes_nothing(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertIsNone(self.files(t, None))
            self.assertEqual(os.listdir(t), [])

    def test_device_files(self):
        with tempfile.TemporaryDirectory() as t:
            rec = self.files(t, 'America/New_York')
            self.assertEqual(rec['zone'], 'America/New_York')
            self.assertEqual(os.readlink(Path(t) / 'etc/localtime'), '/var/db/timezone/zoneinfo/America/New_York')
            self.assertEqual(os.readlink(Path(t) / 'var/db/timezone/zoneinfo'), '/usr/share/zoneinfo')
            z = Path(t) / 'usr/share/zoneinfo'
            self.assertEqual((z / 'America/New_York').read_bytes()[:4], b'TZif')
            self.assertFalse((z / 'America/New_York').is_symlink())
            self.assertFalse((z / 'posix').exists() or (z / 'right').exists())
            # a second launch on the same device with another zone moves the link and keeps the database
            self.assertEqual(self.files(t, 'Asia/Tokyo')['zone'], 'Asia/Tokyo')
            self.assertEqual(os.readlink(Path(t) / 'etc/localtime'), '/var/db/timezone/zoneinfo/Asia/Tokyo')

    def test_unknown_zone(self):
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaises(SystemExit):
                self.files(t, 'America/Nowhere')


if __name__ == '__main__':
    unittest.main()
