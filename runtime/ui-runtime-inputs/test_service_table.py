"""The table of iOS's own services (service_table.py): what it takes from a runtime's launch lists, and how it is kept. How DisplayHost reads it:
arm-display/tests/test_service_table.py."""
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import service_table as T  # noqa: E402


def lay(root, folder, label, program='/bin/one', **job):
    file = Path(root) / 'System/Library' / folder / ('%s.plist' % label)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(plistlib.dumps(dict({'Label': label, 'Program': program, 'MachServices': {label: True}}, **job)))
    (Path(root) / program.lstrip('/')).parent.mkdir(parents=True, exist_ok=True)
    (Path(root) / program.lstrip('/')).write_bytes(b'')


class FromTheLaunchLists(unittest.TestCase):
    def rows(self, d):
        return {r['label']: r for r in T.jobs(d)}

    def test_each_job_is_there_with_what_an_apps_question_does(self):
        with tempfile.TemporaryDirectory() as d:
            lay(d, 'LaunchDaemons', 'com.apple.calaccessd')
            lay(d, 'LaunchDaemons', 'com.apple.apsd')
            lay(d, 'LaunchDaemons', 'com.apple.backboardd')
            lay(d, 'LaunchDaemons', 'com.apple.fontservicesd')
            lay(d, 'LaunchDaemons', 'com.apple.mobile.installd')
            lay(d, 'LaunchAngels', 'com.apple.sharing.airdropui')
            (Path(d) / 'System/Library/LaunchDaemons/empty.plist').write_bytes(b'')   # iOS 26.5 has some
            rows = self.rows(d)
        self.assertEqual({k.removeprefix('com.apple.'): r['state'] for k, r in rows.items() if r['program']},
                         {'calaccessd': '', 'apsd': 'never', 'backboardd': 'played', 'fontservicesd': 'every-start', 'mobile.installd': 'launch', 'sharing.airdropui': 'never'})
        self.assertEqual(rows['com.apple.calaccessd']['reached'], 'EventKit')
        for r in rows.values():
            self.assertEqual(bool(r['state']), bool(r['why']), r['label'])

    def test_a_list_that_asks_for_a_feature_is_decided_as_launchd_does(self):
        with tempfile.TemporaryDirectory() as d:
            flags = Path(d) / 'System/Library/FeatureFlags/Domain'
            flags.mkdir(parents=True)
            (flags / 'Media.plist').write_bytes(plistlib.dumps({'call': {'Enabled': True}, 'text': {'Enabled': False}}))
            lay(d, 'LaunchDaemons', 'com.apple.m', MachServices={
                'com.apple.%s' % name: {'#IfFeatureFlagEnabled': 'Media/' + name, '#Then': True} for name in ('call', 'text', 'nobody')} | {
                'com.apple.not-text': {'#IfFeatureFlagDisabled': 'Media/text', '#Then': True},
                'com.apple.either': {'#IfFeatureFlagEnabled': 'Media/text', '#Then': True, '#Else': {'#IfFeatureFlagEnabled': 'Media/call', '#Then': True}}})
            self.assertEqual(self.rows(d)['com.apple.m']['names'], ['com.apple.call', 'com.apple.either', 'com.apple.not-text'])

    def test_names_that_launchd_starts_nothing_for_are_quiet(self):
        with tempfile.TemporaryDirectory() as d:
            lay(d, 'LaunchDaemons', 'com.apple.a', MachServices={'com.apple.a': True, 'com.apple.a.view': {'_ExperimentalNonLaunching': True},
                                                                  'com.apple.a.hidden': {'HideUntilCheckIn': True}, 'com.apple.a.off': False, 'com.apple.logd': True})
            row = self.rows(d)['com.apple.a']
        self.assertEqual(row['names'], ['com.apple.a', 'com.apple.a.hidden', 'com.apple.a.view', 'com.apple.logd'])
        self.assertEqual(row['quiet'], {'com.apple.a.view', 'com.apple.a.hidden', 'com.apple.logd'})

    def test_an_xpc_service_of_a_framework_has_its_bundles_name(self):
        with tempfile.TemporaryDirectory() as d:
            for name, info in (('A', {'CFBundleIdentifier': 'com.apple.a', 'CFBundleExecutable': 'aa'}), ('B', {'CFBundleIdentifier': 'com.apple.b'}), ('C', {})):
                bundle = Path(d) / ('System/Library/PrivateFrameworks/K.framework/XPCServices/%s.xpc' % name)
                bundle.mkdir(parents=True)
                (bundle / 'Info.plist').write_bytes(plistlib.dumps(info))
                (bundle / info.get('CFBundleExecutable', name)).write_bytes(b'')
            rows = self.rows(d)
        self.assertEqual({k: (r['kind'], r['tag'], r['reached'], r['state']) for k, r in rows.items() if r['program']},
                         {'com.apple.a': ('x', 'aa', 'K', ''), 'com.apple.b': ('x', 'b', 'K', '')})


class TheFile(unittest.TestCase):
    def test_it_is_made_once_for_a_runtime_and_kept_from_others(self):
        with tempfile.TemporaryDirectory() as d:
            lay(Path(d) / 'root', 'LaunchDaemons', 'com.apple.a')
            kept = Path(d) / 'kept'
            old = kept / 'services-of-a-kit-long-gone.table'
            kept.mkdir()
            old.write_bytes(b'')
            os.utime(old, (time.time() - 40 * 86400,) * 2)
            first, again, other = (T.ensure(kept, Path(d) / 'root', seal) for seal in ('one', 'one', 'two'))
            self.assertEqual([x['cache'] for x in (first, again, other)], ['made', 'hit', 'made'])
            self.assertEqual((first['path'], first['sha256']), (again['path'], again['sha256']))
            self.assertNotEqual(first['path'], other['path'])
            self.assertEqual(os.stat(first['path']).st_mode & 0o777, 0o600)
            self.assertFalse(old.exists())
            # one that phones start with stays, however long ago it was made: a phone that waits for its app opens it hours after its own start
            os.utime(first['path'], (time.time() - 40 * 86400,) * 2)
            self.assertEqual([T.ensure(kept, Path(d) / 'root', seal)['cache'] for seal in ('one', 'three')], ['hit', 'made'])
            self.assertTrue(Path(first['path']).exists())
            Path(first['path']).write_bytes(b'cut')   # a machine that lost power
            self.assertEqual(T.ensure(kept, Path(d) / 'root', 'one')['cache'], 'made')
            self.assertEqual([x for x in os.listdir(kept) if x.startswith('.')], [])

    def test_another_version_of_this_program_makes_its_own(self):
        """The rules are in the program: with the runtime's digest alone in the name, a service that a new version holds back would still start."""
        with tempfile.TemporaryDirectory() as d:
            lay(Path(d) / 'root', 'LaunchDaemons', 'com.apple.a')
            here = T.ensure(Path(d) / 'kept', Path(d) / 'root', 'one')
            newer = Path(d) / 'service_table.py'
            newer.write_bytes(Path(T.__file__).read_bytes() + b'# newer\n')
            with mock.patch.object(T, '__file__', str(newer)):
                there = T.ensure(Path(d) / 'kept', Path(d) / 'root', 'one')
        self.assertEqual(there['cache'], 'made')
        self.assertNotEqual(here['path'], there['path'])

    def test_the_words_of_the_short_lists_fit_a_line(self):
        for rule in (T.NEVER, T.PLAYED, T.EVERY_START, T.REACHED_BY):
            for label, words in rule.items():
                self.assertRegex(label, r'^[A-Za-z0-9._-]+$')
                self.assertRegex(words, r'^[^\t\n"]{3,140}$', label)
        self.assertFalse(set(T.LAUNCHS_OWN) & (set(T.NEVER) | set(T.PLAYED) | set(T.EVERY_START)))
        self.assertFalse(set(T.FOR_AN_APP_ALONE) & (set(T.NEVER) | set(T.PLAYED) | set(T.EVERY_START) | set(T.LAUNCHS_OWN)))
        self.assertEqual(len(set(T.FOR_AN_APP_ALONE)), len(T.FOR_AN_APP_ALONE))
        self.assertFalse({'sleepd', 'dmd'} & set(T.FOR_AN_APP_ALONE), 'healthd and ScreenTimeAgent look these names up without pause where nobody has them')
        self.assertFalse(set(T.ONLINE) & (set(T.NEVER) | set(T.PLAYED) | set(T.EVERY_START) | set(T.LAUNCHS_OWN)))
        self.assertEqual(set(T.ONLINE) - set(T.DOES_WITHOUT), set(), 'a service that the phone did not have before finds no server: nothing of it leaves the phone')
        self.assertFalse(set(T.NEVER) & set(T.PLAYED) | set(T.PLAYED) & set(T.EVERY_START) | set(T.NEVER) & set(T.EVERY_START))

    def test_what_would_tell_apple_something_or_take_the_machine_has_its_line(self):
        """A line that is lost in a merge starts the service, and no phone shows it: the app is answered then. So these stand here once more."""
        self.assertEqual({'ap.adprivacyd', 'ap.promotedcontentd', 'ap.PromotedContentJetService', 'webkit.adattributiond', 'rtcreportingd', 'geoanalyticsd', 'parsec-fbf', 'parsecd',
                          'securityuploadd', 'feedbackd', 'diagnosticextensionsd', 'iCloudDriveCore.telemetry-disk-checker', 'proactive.AppleIntelligenceReportingProcessingService',
                          'metricmeasurement.MetricMeasurementHelper', 'triald', 'trial.TrialArchivingService', 'SiriTTSService.TrialProxy', 'mlhostd', 'mlruntimed', 'amsengagementd',
                          'apsd', 'cloudd', 'passd', 'backgroundassets.user', 'identityservicesd', 'ids_simd', 'ids.IDSCredentialsAgent', 'mobileassetd', 'MobileAsset.ManifestStorageService',
                          'MobileAsset.DownloadService.Builtin', 'assetsubscriptiond', 'cloudphotod', 'assetsd.nebulad', 'photoanalysisd', 'suggestd', 'intelligenceplatformd',
                          'knowledgeconstructiond', 'siriknowledged', 'siriinferenced', 'peopled', 'biomesyncd', 'modelmanagerd', 'logd'} - set(T.NEVER), set())
        self.assertLessEqual({'appleaccountd', 'dasd', 'biomed', 'syncdefaultsd', 'mediaremoted'}, set(T.FOR_AN_APP_ALONE))
        self.assertNotIn('homed', T.DOES_WITHOUT)
        self.assertLessEqual({'com.apple.passd.in-app-payment', 'com.apple.geoanalyticsd', 'com.apple.logd', 'com.apple.runningboard'}, set(T.QUIET_NAMES))

    def test_a_field_that_would_break_its_line_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            lay(d, 'LaunchDaemons', 'com.apple.a', ProgramArguments=['a', 'one\ttwo'])
            self.assertRaisesRegex(ValueError, 'control character', T.table, T.jobs(d))
            lay(d, 'LaunchDaemons', 'com.apple.a', ProgramArguments=['a', 'one|two'])
            self.assertRaisesRegex(ValueError, 'the sign that divides them', T.table, T.jobs(d))


class ARealRuntime(unittest.TestCase):
    """Only where an iOS runtime is installed: the files are Apple's."""

    def test_every_launch_list_and_every_line_of_the_short_lists_is_true_of_it(self):
        roots = sorted(Path(os.environ.get('FROSTLINE_STORE', '/var/lib/frostline-store')).glob('cache/runtimes/ios-26.5-*/RuntimeRoot'))
        if not roots:
            self.skipTest('no iOS 26.5 runtime here')
        rows = T.jobs(roots[0])
        have = {r['label'].removeprefix('com.apple.') for r in rows}
        for rule in (T.NEVER, T.PLAYED, T.EVERY_START, T.REACHED_BY, T.LAUNCHS_OWN, T.FOR_AN_APP_ALONE, T.ONLINE, T.DOES_WITHOUT):
            self.assertEqual([x for x in rule if x not in have], [])
        named = set()
        for r in rows:
            named |= set(r['names'])
        for file in (roots[0] / 'System/Library').glob('Launch*/*.plist'):
            job = T._plist(file) or {}
            if 'Label' in job and not job.get('Disabled') and 'LimitLoadToSessionType' not in job and '_LimitLoadToVariant' not in job:
                self.assertEqual([n for n, v in (job.get('MachServices') or {}).items() if v is not False and '#Then' not in str(v) and n not in named], [], file.name)
        # asked for by every app, every web view, every file picker, every test: nothing starts, and the names are not the app's own question
        states = {r['label']: r['state'] for r in rows}
        self.assertEqual({states['com.apple.' + x] for x in ('fontservicesd', 'webprivacyd', 'appprotectiond', 'distnoted.xpc.daemon')}, {'every-start'})
        # iCloud's service by each of its names, so that no app starts it by another door
        icloud = next(r for r in rows if r['label'] == 'com.apple.cloudd')
        self.assertEqual((icloud['state'], icloud['reached'], icloud['names']), ('never', 'CloudKit', ['com.apple.cloudasset.cloudd', 'com.apple.cloudd', 'com.apple.cloudd.cache-delete']))
        # Wallet's too: an app that asks for its passes on its main thread stood still for more than a second while it started
        wallet = next(r for r in rows if r['label'] == 'com.apple.passd')
        self.assertEqual((wallet['state'], wallet['reached']), ('never', 'PassKit (Apple Pay, Wallet)'))
        self.assertLessEqual({'com.apple.passd.library', 'com.apple.passd.payment'}, set(wallet['names']))
        # and the one that fetches an app's own downloads: it starts and answers nobody, and the app waits for good
        downloads = next(r for r in rows if r['label'] == 'com.apple.backgroundassets.user')
        self.assertEqual((downloads['state'], downloads['reached']), ('never', 'BackgroundAssets'))
        self.assertIn('com.apple.backgroundassets.user', downloads['names'])
        self.assertGreater(len(rows), 400)
        self.assertLess(len(T.table(rows)), 400000)
        shown = subprocess.run([sys.executable, '-B', '-I', str(HERE / 'service_table.py'), str(roots[0]), '--json'], capture_output=True, text=True, check=True)
        self.assertEqual(len(json.loads(shown.stdout)), len(rows))

    def test_the_frameworks_that_run_a_service_for_its_program_are_reached(self):
        """xpc_service_role.m puts its own xpc_main in place of libxpc's where the program or one of these frameworks calls it. One that is not on
        its list ends its helper at once: "An XPC service cannot be launched directly"."""
        root = next(iter(sorted(Path(os.environ.get('FROSTLINE_STORE', '/var/lib/frostline-store')).glob('cache/runtimes/ios-26.5-*/RuntimeRoot'))), None)
        role = (HERE.parent / 'linux-xpc-service/xpc_service_role.m').read_text()
        said = role[role.index('{.symbol = "xpc_main"'):]
        named = re.findall(r'"(/\w+\.framework/\w+)"', said[:said.index('NULL}}')])
        self.assertIn('/BiomeFoundation.framework/BiomeFoundation', named)
        self.assertLess(len(named), int(re.search(r'const char \*images\[(\d+)\]', role)[1]))
        for name in named if root else ():
            files = [f for kind in ('Frameworks', 'PrivateFrameworks') for f in (root / 'System/Library' / kind / name.lstrip('/'),) if f.is_file()]
            self.assertTrue(files, name)
            # BoardServices and PlugInKit reach it by another way (their own methods end in it)
            if name.split('/')[-1] not in ('BoardServices', 'PlugInKit'):
                self.assertTrue(any(b'_xpc_main\0' in f.read_bytes() for f in files), name)


if __name__ == '__main__':
    unittest.main()
