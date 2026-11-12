"""lab 4 L4-0154: run.py restarts a fixture that stopped serving before an attempt, and keeps its old credentials in the scrub."""
import importlib.util, json, os, pathlib, sys, tempfile, unittest

RUN = pathlib.Path(__file__).resolve().parents[2] / 'run.py'
sys.path.insert(0, str(RUN.parent))
spec = importlib.util.spec_from_file_location('sb_run_l40154', RUN)
R = importlib.util.module_from_spec(spec)
spec.loader.exec_module(R)

FAKE = r'''
import json, os, sys
from pathlib import Path
st = Path(os.environ['FAKE_ST']); cmd = sys.argv[1]
d = json.loads(st.read_text()) if st.exists() else {'up': 0, 'serving': False}
if cmd == 'status':
    print(json.dumps({'ok': d['serving'], 'alive': d['serving'], 'serving': d['serving']}))
elif cmd == 'up':
    d['up'] += 1; d['serving'] = True
    sec = st.parent / ('sec%d.json' % d['up']); sec.write_text(json.dumps({'password': 'pw-%d-xyzzy' % d['up']}))
    print(json.dumps({'ok': True, 'secrets': str(sec)}))
elif cmd == 'down':
    d['serving'] = False; print(json.dumps({'ok': True}))
st.write_text(json.dumps(d))
'''


class FixtureRestart(unittest.TestCase):
    def test_restart_when_not_serving(self):
        with tempfile.TemporaryDirectory() as t:
            t = pathlib.Path(t)
            (t / 'fake.py').write_text(FAKE)
            os.environ['FAKE_ST'] = str(t / 'st.json')
            log = []
            flow = {'fixtures': [{'exec': str(t / 'fake.py'), 'name': 'fake'}]}
            R.start_fixtures({'x': flow}, pathlib.Path('/'), log)
            self.assertEqual(R.ensure_fixtures(flow), [])            # serving: nothing to do
            (t / 'st.json').write_text(json.dumps({'up': 1, 'serving': False}))
            done = R.ensure_fixtures(flow)
            self.assertEqual([(x['name'], x['n'], x['ok']) for x in done], [('fake', 1, True)])
            self.assertEqual([e['stage'] for e in log], ['up', 'restart'])
            self.assertTrue({'pw-1-xyzzy', 'pw-2-xyzzy'} <= R.fixture_secrets())   # old credentials stay in the scrub
            R.FIXTURE_RESTARTS['fake'] = R.FIXTURE_RESTART_MAX
            (t / 'st.json').write_text(json.dumps({'up': 2, 'serving': False}))
            self.assertFalse(R.ensure_fixtures(flow)[0]['ok'])       # capped
            R.FIXTURES.clear(); R.PAST_SECRETS.clear(); R.FIXTURE_RESTARTS.clear()


if __name__ == '__main__':
    unittest.main()
