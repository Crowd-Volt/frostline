"""R12 (DJ ask 4): on a team box one member can run the same app on several of their devices at once. Saved app data is keyed by
the account for the account's default device ('@bob', what was saved before stays there) and by account and device for every other
device of theirs ('@bob@bob-2'); two sessions on ONE device's data are still refused; an admin's --force acts on the owner's data of
that device. The concurrent cases run real processes (one `up`'s data step each) against one state folder.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_app_data_per_device"""
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-adperdev-'))
sys.dont_write_bytecode = True
_argv = sys.argv
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402
import frostline_users as U  # noqa: E402
import session_store_fake as SSF  # noqa: E402
from owner_store_fake import owner_store  # noqa: E402

sys.argv = _argv

BUNDLE = 'com.example.app'
CHILD = textwrap.dedent('''
    import json, os, sys, time
    sys.path.insert(0, %r)
    sys.dont_write_bytecode = True
    import frostline_users as U
    U.multi_user = lambda: True
    sys.path.insert(0, %r)
    import owner_store_fake, session_store_fake
    U.owner_call = owner_store_fake.FakeOwners().call   # no owners recorded: the core's store is not running under test
    U.members = lambda: json.loads(os.environ['T_MEMBERS'])
    U.is_admin = lambda u: u is None or u == 'root' or u in json.loads(os.environ.get('T_ADMINS', '[]'))
    sys.argv = ['frostline.py', '--device', os.environ['T_DEVICE'], 'status']
    import frostline_core as F
    F.supervisor_alive = lambda s: s.get('state') not in ('ended', 'failed')   # the fake sessions below have no supervisor
    name, bundle, sid = F.DEVICE, os.environ['T_BUNDLE'], os.environ['T_SID']
    store = F.app_data_store(bundle)
    if os.environ.get('T_HOLD') == '1':   # this launch is a live session on its device, with its data step already done
        F.STATE.mkdir(parents=True, exist_ok=True)
        F.write_session({'id': sid, 'state': 'ready', 'app_data': {'store': str(store), 'device': F.app_data_device()},
                         't_up': time.time(), 'device': name})
    barrier = os.environ.get('T_BARRIER')
    if barrier:   # every launch of the group holds its session before any of them looks for a holder
        deadline = time.time() + 30
        while len([p for p in os.listdir(barrier) if p.startswith('ready-')]) < int(os.environ['T_GROUP']) and time.time() < deadline:
            time.sleep(0.05)
    out = {'device': name, 'key': F.app_data_device(), 'store': str(store)}
    try:
        F.app_data_holder(store, sid, bundle)
        out['holder'] = None
    except F.Fail as e:
        out['holder'] = {'kind': e.kind, 'message': e.message, 'next': e.extra.get('next')}
    print(json.dumps(out))
''') % (str(HERE), str(Path(__file__).resolve().parent))


def child(state, device, caller='flbob', sid=None, hold=True, barrier=None, group=None, members=('flbob', 'flalice'), env=None):
    e = {k: v for k, v in os.environ.items() if not k.startswith(('FROSTLINE_', 'SUDO_'))}
    e.update(FROSTLINE_HOME=str(state), FROSTLINE_STATE=str(state), SUDO_USER=caller, T_DEVICE=device, T_BUNDLE=BUNDLE,
             FL_FAKE_SESSIONS=os.environ.get('FL_FAKE_SESSIONS') or str(Path(state) / 'fake-sessions.json'),
             T_SID=sid or 'sid-' + device, T_HOLD='1' if hold else '0', T_MEMBERS=json.dumps(list(members)), OS_ACTIVITY_MODE='disable')
    if barrier:
        e.update(T_BARRIER=str(barrier), T_GROUP=str(group))
    e.update(env or {})
    return subprocess.Popen([sys.executable, '-B', '-c', CHILD], env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def finish(proc):
    out, err = proc.communicate(timeout=90)
    lines = [line for line in out.splitlines() if line.startswith('{')]
    assert lines, 'no answer: %s' % err[-600:]
    return json.loads(lines[-1])


class Keys(unittest.TestCase):
    """the key of a device's data, in this process"""
    def key(self, caller, device, members=('bob', 'alice', 'carol'), admins=('carol',), owner=None, force=False):
        with tempfile.TemporaryDirectory() as d, owner_store() as store:
            agent = Path(d)
            if owner:
                (agent / 'devices' / device).mkdir(parents=True)
                store.claim(agent / 'devices' / device, owner)
            with mock.patch.object(F, 'MULTI', True), mock.patch.object(F, 'CALLER', caller), mock.patch.object(F, 'DEVICE', device), \
                    mock.patch.object(F, 'AGENT_ROOT', agent), mock.patch.object(F, 'OWNER_FORCE', force), \
                    mock.patch.object(U, 'members', lambda: list(members)), mock.patch.object(U, 'is_admin', lambda u: u in admins):
                return F.app_data_device()

    def test_the_default_device_keeps_the_account_key_every_other_device_adds_its_name(self):
        self.assertEqual(self.key('bob', 'bob'), '@bob')                      # saved before devices had data of their own
        self.assertEqual(self.key('bob', None), '@bob')                       # a solo launch of the member
        for n in (2, 3, 4):
            self.assertEqual(self.key('bob', 'bob-%d' % n), '@bob@bob-%d' % n)
        self.assertEqual(self.key('alice', 'alice'), '@alice')
        self.assertEqual(self.key('bob', 'd3'), '@bob@d3')                    # a numbered slot is a device like another

    def test_keys_of_different_accounts_and_devices_never_meet(self):
        keys = {self.key(u, d) for u, d in (('bob', 'bob'), ('bob', 'bob-2'), ('bob', 'bob-3'), ('alice', 'alice'), ('alice', 'alice-2'))}
        self.assertEqual(len(keys), 5)
        self.assertNotRegex('@', U.DEVICE_RE)
        for account in ('bob', 'bob2', 'bobby', 'bob.smith'):
            self.assertIsNone(re.fullmatch(U.OWNER_RE, account + '@x'))
        self.assertIsNone(re.fullmatch(U.DEVICE_RE, 'bob@bob-2'))

    def test_a_box_without_accounts_is_unchanged(self):
        with mock.patch.object(F, 'MULTI', False), mock.patch.object(F, '_DEV_ARG', None):
            self.assertEqual(F.app_data_device(), 'default')
        with mock.patch.object(F, 'MULTI', False), mock.patch.object(F, '_DEV_ARG', 'auto'):
            self.assertEqual(F.app_data_device(), 'default')
        with mock.patch.object(F, 'MULTI', False), mock.patch.object(F, '_DEV_ARG', 'd2'):
            self.assertEqual(F.app_data_device(), 'd2')

    def test_an_admins_force_acts_on_the_owners_data_of_that_device_and_only_with_force(self):
        self.assertEqual(self.key('carol', 'bob', owner='bob', force=True), '@bob')
        self.assertEqual(self.key('carol', 'bob-2', owner='bob', force=True), '@bob@bob-2')
        self.assertEqual(self.key('carol', 'bob-2', owner='bob', force=False), '@carol@bob-2')
        self.assertEqual(self.key('alice', 'bob-2', owner='bob', force=True), '@alice@bob-2')   # not an admin: --force changes nothing
        self.assertEqual(self.key('carol', 'carol'), '@carol')

    def test_the_busy_advice_points_at_another_device_of_the_members_own(self):
        with mock.patch.object(F, 'MULTI', True), mock.patch.object(F, '_DEV_ARG', 'bob'), mock.patch.object(F, 'CALLER', 'bob'), \
                mock.patch.object(U, 'members', lambda: ['bob', 'alice']):
            advice = F.app_data_busy_next('bob')
            elsewhere = F.app_data_busy_next('bob-2')
        self.assertIn('frostline --device bob down', advice)
        self.assertIn('another device of yours (frostline --device bob-2 up ...)', advice)
        self.assertIn('another device of yours (frostline --device bob up ...)', elsewhere)
        self.assertIn('--ephemeral', advice)
        self.assertNotIn('does not help', advice)
        self.assertNotIn('--device NAME', advice)


class Concurrent(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.state = Path(self.td.name)
        os.environ['FL_FAKE_SESSIONS'] = str(self.state / 'fake-sessions.json')   # the children share the session store
        self.addCleanup(os.environ.pop, 'FL_FAKE_SESSIONS', None)
        (self.state / 'frostline-agent' / 'devices').mkdir(parents=True)
        self.barrier = self.state / 'barrier'
        self.barrier.mkdir()

    def run_group(self, devices, caller='flbob'):
        """one `up`'s data step per device, all at once: each child holds its session, the parent marks it ready, and no child asks
        who holds a store before all are ready"""
        procs = [child(self.state, d, caller=caller, barrier=self.barrier, group=len(devices)) for d in devices]
        import time
        deadline = time.time() + 40
        marked = set()
        while len(marked) < len(devices) and time.time() < deadline:
            for d in devices:
                if d not in marked and SSF.STORE.get(d):
                    (self.barrier / ('ready-' + d)).write_text('')
                    marked.add(d)
            time.sleep(0.05)
        return [finish(p) for p in procs]

    def test_one_member_four_devices_the_same_app_four_concurrent_ups_each_with_its_own_data(self):
        devices = ['flbob', 'flbob-2', 'flbob-3', 'flbob-4']
        answers = self.run_group(devices)
        self.assertEqual([a['holder'] for a in answers], [None] * 4, answers)
        keys = {a['device']: a['key'] for a in answers}
        self.assertEqual(keys, {'flbob': '@flbob', 'flbob-2': '@flbob@flbob-2', 'flbob-3': '@flbob@flbob-3', 'flbob-4': '@flbob@flbob-4'})
        self.assertEqual(len({a['store'] for a in answers}), 4)
        for a in answers:
            self.assertEqual(a['store'], str(self.state / 'appdata' / a['key'] / BUNDLE))

    def test_a_second_up_on_the_same_device_is_still_refused_and_a_neighbour_device_is_not(self):
        self.run_group(['flbob', 'flbob-2', 'flbob-3', 'flbob-4'])
        again = finish(child(self.state, 'flbob-3', sid='sid-second', hold=False))
        self.assertEqual(again['holder']['kind'], 'busy', again)
        self.assertIn('saved data is in use by another session on flbob-3', again['holder']['message'])
        self.assertIn('another device of yours', again['holder']['next'])
        fifth = finish(child(self.state, 'flbob-5', sid='sid-fifth', hold=False))   # a device nobody holds: free
        self.assertIsNone(fifth['holder'])
        self.assertEqual(fifth['key'], '@flbob@flbob-5')

    def test_what_was_saved_before_stays_with_the_default_device(self):
        old = self.state / 'appdata' / '@flbob' / BUNDLE / 'home' / 'Documents'
        old.mkdir(parents=True)
        (old / 'note.txt').write_text('saved before')
        default = finish(child(self.state, 'flbob', hold=False))
        second = finish(child(self.state, 'flbob-2', hold=False))
        self.assertEqual(default['store'], str(old.parent.parent))
        self.assertTrue((Path(default['store']) / 'home' / 'Documents' / 'note.txt').is_file())
        self.assertFalse(Path(second['store']).exists())

    def test_two_members_do_not_meet_either(self):
        a = finish(child(self.state, 'flbob', caller='flbob'))
        b = finish(child(self.state, 'flalice', caller='flalice', sid='sid-alice'))
        self.assertEqual((a['holder'], b['holder']), (None, None))
        self.assertNotEqual(a['store'], b['store'])

    def test_data_list_shows_a_members_every_device_and_nobody_elses(self):
        for key in ('@flbob', '@flbob@flbob-2', '@flbob@flbob-3', '@flalice', '@flalice@flalice-2', '@flbobby'):
            (self.state / 'appdata' / key / BUNDLE).mkdir(parents=True)
        import argparse

        from frostline_commands import lifecycle as LC
        from test_wait import F as FC  # noqa: I001

        def listed(caller: str) -> list[str]:
            with mock.patch.object(FC, 'MULTI', True), mock.patch.object(FC, 'CALLER', caller), mock.patch.object(FC.USERS, 'is_admin', return_value=False), \
                    mock.patch.object(FC, 'APP_DATA', self.state / 'appdata'):
                out = json.loads(json.dumps(LC.data(argparse.Namespace(action='list', all=False, target=None), FC.CommandHost(vars(FC)))))
            return sorted(r['device'] for r in out['data'])
        self.assertEqual(listed('flbob'), ['@flbob', '@flbob@flbob-2', '@flbob@flbob-3'])
        self.assertEqual(listed('flalice'), ['@flalice', '@flalice@flalice-2'])


if __name__ == '__main__':
    unittest.main()
