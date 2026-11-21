"""lab 4 L4-0232: root's team-box decisions. (a) a plain command from any caller, admins included, goes to the caller's own
device; the whole-box session only with --solo (admins; refused while other members' devices are up unless --force).
(b) each member's `frostline view` gets its own port. (c) exec --up starts its own tool device (exec-host, a free slot), later
execs find it, and a plain up while only tool devices are up takes a free device.
Run: python3 -m unittest canon/stack/tools/tests/test_team_decisions.py"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True
import frostline_users as U   # noqa: E402
from test_users_security import cli   # noqa: E402


class FakeSupervisor:
    """a process whose argv looks like `frostline.py _supervise SID` (what supervisor_alive checks); killed by its exact PID"""

    def __init__(self, sid):
        self.p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)', '/x/frostline.py', '_supervise', sid])

    def stop(self):
        self.p.kill()
        self.p.wait()


class TeamBase(unittest.TestCase):
    def setUp(self):
        if os.geteuid() == 0:
            self.skipTest('root is no caller')
        self.td = tempfile.TemporaryDirectory()
        self.state = Path(self.td.name)
        (self.state / 'frostline-agent' / 'devices').mkdir(parents=True)
        self.sups = []

    def tearDown(self):
        for s in self.sups:
            s.stop()
        self.td.cleanup()

    def live(self, dev, owner=None, exec_host=False):
        sid = 'agent-test-%s' % dev
        d = self.state / 'frostline-agent' / 'devices' / dev if dev else self.state / 'frostline-agent'
        d.mkdir(parents=True, exist_ok=True)
        sup = FakeSupervisor(sid)
        self.sups.append(sup)
        s = {'id': sid, 'state': 'ready', 'supervisor_pid': sup.p.pid, 'device': dev, 'run': str(self.state / 'runs' / sid)}
        if exec_host:
            s['exec_host'] = {'idle_s': 1800, 'bound_s': 3600}
        (d / 'session.json').write_text(json.dumps(s))
        if owner:
            U.claim(d, owner)
        time.sleep(0.05)



class Team(TeamBase):
    def test_a_plain_command_goes_to_own_device_admins_too(self):
        for who, dev in (('flalice', 'flalice'), ('carol', 'carol')):
            rc, out, _ = cli(['down'], caller=who, state=self.state)   # acts on (and claims) the caller's own device
            self.assertNotEqual(out.get('error'), 'permission', out)
            self.assertEqual(U.read_owner(self.state / 'frostline-agent' / 'devices' / dev), who)
            self.assertFalse((self.state / 'frostline-agent' / 'owner.json').exists())

    def test_a_solo_is_for_admins(self):
        rc, out, _ = cli(['up', 'settings', '--solo'], caller='flalice', state=self.state)
        self.assertEqual(out.get('error'), 'permission')
        self.assertIn('solo session', out.get('message', ''))

    def test_a_solo_refused_while_members_devices_are_up(self):
        self.live('flbob', 'flbob')
        rc, out, _ = cli(['up', 'settings', '--solo'], caller='carol', state=self.state)
        self.assertEqual(out.get('error'), 'permission')
        self.assertEqual(out.get('devices'), ['flbob'])
        rc, out, _ = cli(['up', 'settings', '--solo', '--force'], caller='carol', state=self.state)
        self.assertNotEqual(out.get('error'), 'permission')   # past the gate (this test state has no kit to launch)
        rc, out, _ = cli(['status', '--solo'], caller='carol', state=self.state)
        self.assertEqual(out.get('error'), 'permission')
        rc, out, _ = cli(['status', '--solo'], caller=None, state=self.state)
        self.assertNotEqual(out.get('error'), 'permission')
        self.assertIsNone(out.get('device'))

    def test_c_plain_up_moves_off_tool_devices(self):
        src = (HERE / 'frostline.py').read_text()
        i = src.index('def cmd_up(a):')
        body = src[i:i + 12000]
        self.assertLess(body.index("_DEV_ARG = 'auto'"), body.index("if _DEV_ARG == 'auto':   # lab 4 L4-0097"))
        self.assertIn("all(x.get('exec_host') or x.get('xct') for _, x in live)", body)

    def test_c_exec_finds_and_starts_tool_devices(self):
        import frostline_exec as E
        self.live('d3', exec_host=True)
        self.live('d4')
        fl = mock.Mock()
        sys.path.insert(0, str(HERE))
        fl.live_sessions = lambda: [(p, json.loads(p.read_text())) for p in (self.state / 'frostline-agent' / 'devices').glob('*/session.json')]
        self.assertEqual(E.tool_device(fl), 'd3')
        src = (HERE / 'frostline_exec.py').read_text()
        self.assertIn("own = [] if fl.DEVICE else ['--device', 'auto']", src)
        self.assertIn("+ (['--exec-host'] if own else [])", src)


class P1ToolDeviceOwner(TeamBase):
    """#443 review P1: tool_device() picked any member's exec-host device (an admin's exec --solo landed in Alice's)"""

    def test_only_the_callers_own_tool_device(self):
        import frostline_exec as E
        self.live('d3', 'flalice', exec_host=True)
        devs = self.state / 'frostline-agent' / 'devices'

        def fl(caller):
            return mock.Mock(MULTI=True, CALLER=caller, USERS=U,
                             live_sessions=lambda: [(p, json.loads(p.read_text())) for p in devs.glob('*/session.json')])
        with mock.patch.object(U, 'is_admin', lambda u: u in (None, 'carol')), mock.patch.object(U, 'members', lambda: []):
            self.assertIsNone(E.tool_device(fl('carol')))       # the admin's exec never lands in Alice's device
            self.assertIsNone(E.tool_device(fl('flbob')))
            self.assertEqual(E.tool_device(fl('flalice')), 'd3')
        self.live('d4', exec_host=True)                          # no owner: nobody's on a shared box
        with mock.patch.object(U, 'is_admin', lambda u: u in (None, 'carol')), mock.patch.object(U, 'members', lambda: []):
            self.assertIsNone(E.tool_device(fl('carol')))


class P4Solo(TeamBase):
    """#443 review P4: sys.argv.remove('--solo') took a tool's own --solo argument after `exec ... --`"""

    def test_a_tools_solo_argument_is_the_tools(self):
        for args in (['exec', '--', '/bin/echo', '--solo'], ['exec', '/bin/echo', '--solo'],
                     ['exec', '--map', '/x', '/bin/echo', '--solo'], ['flow', 'x.yaml', '--', '--solo']):
            rc, out, text = cli(args, caller='flalice', state=self.state)
            self.assertNotIn('solo session', text, args)   # not taken as the CLI's --solo (members are refused that)

    def test_the_clis_solo_is_still_taken(self):
        for args in (['--solo', 'status'], ['status', '--solo'], ['exec', '--solo', '--check'], ['up', 'settings', '--solo']):
            rc, out, text = cli(args, caller='flalice', state=self.state)
            self.assertEqual(out.get('error'), 'permission', args)
            self.assertIn('solo', out.get('message', ''), args)

    def test_quickstart_wording(self):
        q = (HERE.parents[1] / 'docs' / 'ALPHA-QUICKSTART.md').read_text()
        self.assertNotIn('starts a tool device of its own (a free slot', q)
        self.assertIn('`frostline exec --up` starts its app on your own\ndevice', q)


class ViewPorts(unittest.TestCase):
    def test_b_member_ports(self):
        import frostline_view as V
        with mock.patch.object(U, 'caller', lambda: 'flalice'), mock.patch.object(U, 'multi_user', lambda: True), \
                mock.patch('pwd.getpwnam', lambda n: mock.Mock(pw_uid={'flalice': 1001, 'flbob': 1002}[n])):
            a = V.member_port_range()
        with mock.patch.object(U, 'caller', lambda: 'flbob'), mock.patch.object(U, 'multi_user', lambda: True), \
                mock.patch('pwd.getpwnam', lambda n: mock.Mock(pw_uid={'flalice': 1001, 'flbob': 1002}[n])):
            b = V.member_port_range()
        self.assertEqual((a[0], b[0]), (7449, 7450))
        self.assertEqual(len(a), 20)
        with mock.patch.object(U, 'caller', lambda: None):
            self.assertIsNone(V.member_port_range())   # single user: 7447 as before


if __name__ == '__main__':
    unittest.main()
