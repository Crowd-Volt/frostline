"""canon4.37.8.4: `flow --app` (and so `recipe` of a project with `app:`) as a member of a shared box. A registry result is admitted (the
registry answers a caller with the caller's own apps, the shared ones and the runtime's Settings app, as for `up NAME`); any other resolved
path needs the caller's own read access. Before, a registry result was checked as a path too, and the app store is under the service
state, which no member can search: a member's `flow --app NAME` was always refused (Errno 13, MEASURED on a team-layout box).
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_flow_app_member"""
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-flowapp-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
from frostline_commands import lifecycle as LC  # noqa: E402

STORE = '/var/lib/frostline/apps'
APPS = [{'name': 'Hello', 'path': STORE + '/Hello.app', 'shared': True, 'bundle_id': 'dev.example.hello'},
        {'name': 'bob/Mine', 'path': STORE + '/bob/Mine.app', 'owner': 'bob', 'bundle_id': 'dev.example.mine'},
        {'name': 'alice/Private', 'path': STORE + '/alice/Private.app', 'owner': 'alice', 'bundle_id': 'dev.example.private'}]




class FlowAppAsMember(unittest.TestCase):
    def setUp(self):
        self.cwd = Path(scratch_dir(prefix='fl-flowapp-cwd-'))
        self.old = os.getcwd()
        os.chdir(self.cwd)
        self.addCleanup(os.chdir, self.old)

    def select(self, app, snapshot=None, admin=False):
        """(what flow_selection chose or the refusal, the paths that went through the caller's read check): the real resolve_app and
        resolve_registry_app over a fixed registry, as member bob"""
        a = types.SimpleNamespace(app=app, variant=None)
        if snapshot:
            a._member_app_snapshot = snapshot
        seen = []

        def may_read(user, path):
            seen.append((user, path))
            raise F.USERS.StageError(13, 'on a shared box an input must be in your own stage or readable by you', str(path))

        with mock.patch.object(F, 'MULTI', True), mock.patch.object(F, 'CALLER', 'bob'), mock.patch.object(F.H, 'CALLER', 'bob'), \
                mock.patch.object(F, 'read_session', return_value=None), \
                mock.patch.object(F.USERS, 'is_admin', return_value=admin), \
                mock.patch.object(F.USERS, 'member_may_read', side_effect=may_read), \
                mock.patch.object(F.H, 'list_apps', return_value=[dict(x) for x in APPS]), \
                mock.patch.object(F.H, 'app_info', return_value={'bundle_id': 'dev.example.app'}):
            try:
                return F.flow_selection(a), seen
            except F.Fail as e:
                if e.kind != 'permission':
                    raise
                return e, seen

    def test_a_registry_result_is_admitted_without_the_read_check(self):
        for name, path in (('Hello', STORE + '/Hello.app'), ('hello', STORE + '/Hello.app'), ('Mine', STORE + '/bob/Mine.app'),
                           ('bob/Mine', STORE + '/bob/Mine.app')):   # the last: her own, as OWNER/NAME
            got, seen = self.select(name)
            self.assertEqual((got, seen), ({'app': path, 'bundle_id': 'dev.example.app'}, []), name)

    def test_another_members_private_app_is_refused_by_owner_slash_name_and_an_admin_keeps_it(self) -> None:
        # root ruling 11-29 (REVIEW-1799): private means private; members share an app by making it shared
        with self.assertRaises(F.Fail):
            self.select('alice/Private')
        got, seen = self.select('alice/Private', admin=True)
        self.assertEqual((got, seen), ({'app': STORE + '/alice/Private.app', 'bundle_id': 'dev.example.app'}, []))

    def test_another_members_app_is_not_found_by_its_bare_name(self):
        with self.assertRaises(F.Fail):
            self.select('Private')

    def test_a_path_is_checked_whatever_it_looks_like(self):
        (self.cwd / 'Local.app').mkdir()
        outside = Path(scratch_dir(prefix='fl-flowapp-other-')) / 'Other.app'
        outside.mkdir()
        for given in ('Local.app', './Local.app', str(outside)):
            got, seen = self.select(given)
            self.assertIsInstance(got, F.Fail, given)
            self.assertEqual(seen, [('bob', str(Path(given).resolve()))], given)

    def test_a_folder_here_named_like_a_registry_app_is_a_path_and_is_checked(self):
        (self.cwd / 'Hello.app').mkdir()   # resolve_app's path branch wins over the registry's Hello: the result is not the registry's
        got, seen = self.select('Hello.app')
        self.assertIsInstance(got, F.Fail)
        self.assertEqual(seen, [('bob', str((self.cwd / 'Hello.app').resolve()))])
        os.rmdir(self.cwd / 'Hello.app')
        got, seen = self.select('Hello.app')   # no such folder: the same string is the registry's Hello
        self.assertEqual((got['app'], seen), (STORE + '/Hello.app', []))

    def test_all_member_entry_points_check_filesystem_results_before_use(self):
        for name in ('Local.app', 'Hello.app'):
            (self.cwd / name).mkdir()
            target = str((self.cwd / name).resolve())
            for argv, call in (
                (['up', name], F._launch_up),   # the lab route's own launch (the runtime's launches run it); the core's `up` never reads the service's disk
                (['up', '--app', name], F._launch_up),
                (['relaunch', '--app', name], lambda a: F._relaunch_stage({}, a)),
                (['push-file', name, '-'], F.cmd_push_file),
                (['data', 'clear', name], lambda a: LC.data(a, F.CommandHost(vars(F)))),
            ):
                with self.subTest(argv=argv), mock.patch.object(F, 'MULTI', True), \
                        mock.patch.object(F, 'CALLER', 'bob'), mock.patch.object(F.USERS, 'is_admin', return_value=False), \
                        mock.patch.object(F, 'APP_DATA', self.cwd / 'empty-data'), \
                        mock.patch.object(F, 'app_data_device', return_value='bob'), \
                        mock.patch.object(F, '_device_host', return_value=True), \
                        mock.patch.object(F.H, 'list_apps', return_value=APPS), \
                        mock.patch.object(F.USERS, 'member_may_read', side_effect=F.USERS.StageError(13, 'unreadable')) as check:
                    with self.assertRaises(F.Fail) as refused:
                        call(F.parser().parse_args(argv))
                    self.assertEqual(refused.exception.kind, 'permission')
                    check.assert_called_once_with('bob', target)

    def test_a_link_into_the_store_is_a_path_too(self):
        target = Path(scratch_dir(prefix='fl-flowapp-store-')) / 'alice' / 'Private.app'
        target.mkdir(parents=True)
        os.symlink(target, self.cwd / 'Trick.app')
        got, seen = self.select('Trick.app')
        self.assertIsInstance(got, F.Fail)
        self.assertEqual(seen, [('bob', str(target.resolve()))])

    def test_the_copy_the_member_process_made_and_an_admin_are_not_checked(self):
        snap = Path(scratch_dir(prefix='fl-flowapp-stage-')) / 'Mine.app'
        snap.mkdir()
        got, seen = self.select(str(snap), snapshot=str(snap.resolve()))
        self.assertEqual((got['app'], seen), (str(snap.resolve()), []))
        (self.cwd / 'Any.app').mkdir()
        got, seen = self.select('Any.app', admin=True)
        self.assertEqual((got['app'], seen), (str((self.cwd / 'Any.app').resolve()), []))


if __name__ == '__main__':
    unittest.main()
