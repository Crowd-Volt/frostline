"""tooling lane, DOGFOOD-1 items 10, 22, 23: a flow file directly in the home folder, ui-tree --text, and a flow failure that
says what was on screen and where a picture the caller can open is.
Run: python3 -m unittest canon/stack/tools/tests/test_dogfood1_tooling.py"""
import os
import sys
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-df1-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402

# the service CLI, faked: records its argv; FAKE_MODE fail = a step failed (exit 11) after writing the failure picture where
# the client asked and, with --output, the report folder
FAKE = r'''
import json, os, sys
from pathlib import Path
a = sys.argv[1:]
Path(os.environ['FAKE_SEEN']).write_text(json.dumps(a))
flow = Path(a[1])
assert flow.read_text().startswith('appId'), flow
if os.environ.get('FAKE_MODE') == 'fail':
    shot = None
    if '--failure-copy' in a:
        (Path(a[a.index('--failure-copy') + 1]) / 'failure.png').write_bytes(b'\x89PNG fake')
        shot = a[a.index('--failure-as') + 1]
    if '--output' in a:
        out = Path(a[a.index('--output') + 1])
        (out / 'failure.png').write_bytes(b'\x89PNG fake')
        (out / 'report.json').write_text('{}')
        shot = str(out / 'failure.png')
    print(json.dumps({'ok': False, 'cmd': 'flow', 'error': 'flow-failed', 'file': str(flow), 'screenshot': shot,
                      'message': 'step 3 failed. Screenshot: %s' % shot}))
    sys.exit(11)
print(json.dumps({'ok': True, 'cmd': 'flow', 'file': str(flow)}))
'''



class Service(unittest.TestCase):
    def test_failure_tail(self):
        rep = {'visible': ['Hello', 'Tapped 1×'], 'screenshot': '/home/u/flow-failure-1.png'}
        self.assertEqual(F.flow_failure_tail(rep), '. On screen: "Hello", "Tapped 1×". Screenshot: /home/u/flow-failure-1.png')
        self.assertEqual(F.flow_failure_tail({'visible': []}), '. On screen: no labelled element')
        self.assertEqual(F.flow_failure_tail({}), '')
        many = {'visible': ['L%d' % i for i in range(40)], 'visible_more': 5}
        self.assertIn('"L11" (+33 more)', F.flow_failure_tail(many))
        # tapOn's own error already lists what is visible: not said twice
        self.assertEqual(F.flow_failure_tail(rep, "no visible element matches {'text': 'x'} within 10 s; visible: ['Hello']"),
                         '. Screenshot: /home/u/flow-failure-1.png')

    def test_flow_and_ui_tree_options(self):
        p = F.parser()
        a = p.parse_args(['flow', 'x.yaml', '--flow-root', '/home/u', '--failure-as', '/home/u/f.png'])
        self.assertEqual((a.flow_root, a.failure_as), ('/home/u', '/home/u/f.png'))
        self.assertTrue(p.parse_args(['ui-tree', '--text']).text)
        self.assertFalse(p.parse_args(['ui-tree']).text)


if __name__ == '__main__':
    unittest.main()
