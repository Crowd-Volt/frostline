"""L1 of a private note: a default MCP result carries what the next decision needs. The records below are
built from the fields and masked examples MEASURED on the DJ session of 2026-11-18 (a private note,
section 2); the byte limits are the budget: a default result that grows past its limit fails here."""
import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
spec = importlib.util.spec_from_file_location('fl_mcp_lean', HERE / 'frostline_mcp.py')
mcp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mcp)

HEX = '9f' * 32
TIME = {'base': 'app', 'scale': 1, 'durations': {'settle_timeout': {'app_ms': 5000.0, 'wall_ms': 5000.0, 'given': '5.0'},
                                                 'wait': {'app_ms': 0.0, 'wall_ms': 0.0, 'given': '0'}}}
EFFECT = {'screen_changed': True, 'tree_changed': True, 'target_hittable': True, 'covered': False, 'target': 'Enter URL manually'}
RECORDS = {
    'tap_label': {'ok': True, 'cmd': 'tap-label', 'label': 'Enter URL manually', 'tap': [201.0, 297.0], 'plan': 41, 'injector': 'hid',
                  'settle': {'waited_ms': 203, 'stable': True}, 'settle_ms': 203, 'settled': True, 'effect': EFFECT,
                  'frame': [20.0, 280.0, 362.0, 34.0], 'cls': 'RCTTextView', 'candidates': 1, 'time': TIME, 'ms': 412.3},
    'tap': {'ok': True, 'cmd': 'tap', 'x': 201.0, 'y': 297.0, 'plan': 42, 'injector': 'hid', 'settle_ms': 180, 'settled': True,
            'effect': dict(EFFECT, target=None), 'time': TIME, 'ms': 301.2},
    'type': {'ok': True, 'cmd': 'type', 'chars': 21, 'verified': True, 'plan': 43, 'injector': 'hid', 'settle_ms': 240, 'settled': True,
             'effect': EFFECT, 'time': TIME, 'ms': 911.0},
    'wait_stable': {'ok': True, 'cmd': 'wait-stable', 'stable': True, 'sha256': HEX, 'waited_ms': 705, 'stable_ms': 500, 'changes': 2,
                    'checks': 31, 'polls': 4, 'time': TIME, 'ms': 733.1},
    'wait_for': {'ok': True, 'cmd': 'wait-for', 'label': 'Development Build', 'gone': True, 'polls': 3, 'checks': 12, 'time': TIME, 'ms': 512.9},
    'look': {'ok': True, 'cmd': 'look', 'w': 402, 'h': 874, 'scale': 1, 'native': False, 'app_scale': 3, 'png_bytes': 74838, 'sha256': HEX,
             'content_sha256': HEX, 'blank_pct': 61.2, 'dominant_colour': '#000000', 'changed_vs_last': True, 'verdict': 'changed',
             'state': 'ready', 'ms': 240.0},
    'down': {'ok': True, 'cmd': 'down', 'session': '20261118T163254Z-1a2b', 'state': 'ended', 'reason': 'down', 'down_s': 4.2,
             'shutdown_resources': {'runtime_stopped': True, 'private_mounts': 'clean', 'retained_shared_caches': [
                 {'path': '/var/lib/frostline/sr-7adf/runtime-resources', 'generation': HEX, 'mount_id': '368',
                  'source': '/var/lib/frostline/protected/views/%s/runtime-resources' % HEX,
                  'retention_policy': 'runner retains stable simulator root across launches',
                  'ownership': 'shared; receipt proves use, not an exclusive lease'}], 'errors': [], 'cleanup_verified': True},
             'darling_procs_on_host': 0, 'leftover': [], 'reaped': [], 'ms': 4310.0},
    'up': {'ok': True, 'cmd': 'up', 'session': '20261118T163254Z-1a2b', 'device': 'amelia', 'state': 'ready', 'ready_by': 'ui-ready',
           'up_s': 55.1, 'moved': False, 'app': {'display': 'Sample App', 'source': '/var/lib/frostline/apps/amelia/DJ.app',
                                                 'dir': '/var/lib/frostline/frostline-apps/%s' % HEX, 'receipt_sha256': HEX,
                                                 'bundle_id': 'com.example.sampleapp', 'executable': 'SampleApp', 'app_name': 'DJ.app'},
           'boot': {'t0': 'frostline up', 'dns_build_start': 1.28, 'darlingserver': None, 'milestones': {}},
           'phases': {'prepare_s': 0.8, 'device_boot_s': 35.4, 'install_s': 0.12, 'launch_s': 17.1,
                      'first_frame_s': 1.2, 'settle_s': 0.4, 'cache_admitted': False}, 'ms': 55120.0},
}
# bytes: the session's median for the tool (section 1 of the measurement) -> the limit a default result must stay under
BUDGET = {'tap_label': (588, 168), 'tap': (377, 140), 'type': (430, 140), 'wait_stable': (622, 120), 'wait_for': (310, 140),
          'look': (642, 200), 'down': (926, 160), 'up': (731, 350)}


def shaped(name, record, code=0, **args):
    return mcp.shape_result(name, args, json.dumps(record), code)


class Budget(unittest.TestCase):
    def test_every_default_result_is_under_its_byte_limit(self):
        for name, (was, limit) in BUDGET.items():
            with self.subTest(tool=name):
                text = shaped(name, RECORDS[name])
                self.assertLessEqual(len(text.encode()), limit, '%s: %d B, limit %d (the session median was %d): %s' % (
                    name, len(text.encode()), limit, was, text))
                self.assertTrue(json.loads(text)['ok'])

    def test_the_whole_fixture_set_shrinks_by_more_than_half(self):
        before = sum(len(json.dumps(r).encode()) for r in RECORDS.values())
        after = sum(len(shaped(n, r).encode()) for n, r in RECORDS.items())
        self.assertLess(after, before * 0.45, '%d -> %d B' % (before, after))


class Kept(unittest.TestCase):
    def test_what_the_next_decision_needs_stays(self):
        r = json.loads(shaped('tap_label', RECORDS['tap_label']))
        self.assertEqual(r, {'ok': True, 'label': 'Enter URL manually', 'tap': [201.0, 297.0], 'settled': True,
                             'effect': {'screen_changed': True, 'covered': False}})
        self.assertEqual(json.loads(shaped('look', RECORDS['look'])), {'ok': True, 'blank_pct': 61.2, 'changed_vs_last': True, 'verdict': 'changed', 'state': 'ready'})
        self.assertEqual(json.loads(shaped('up', RECORDS['up']))['app'], {'display': 'Sample App', 'bundle_id': 'com.example.sampleapp'})
        self.assertEqual(json.loads(shaped('up', RECORDS['up']))['phases'], RECORDS['up']['phases'])
        self.assertNotIn('where', json.loads(shaped('up', RECORDS['up'])))   # no path left to say "on the box" about

    def test_only_returns_settle_duration_and_pinned_action_rows(self):
        row = {'ref': '@e1~s2', 'role': 'button', 'label': 'Next', 'c': [20, 30]}
        rec = dict(RECORDS['tap'], gen=2, rows=[row])
        self.assertEqual(json.loads(shaped('tap', rec))['settle_ms'], 180)
        self.assertEqual(json.loads(shaped('tap', rec))['rows'], [row])

    def test_a_target_that_was_not_hittable_and_a_slowed_device_are_still_said(self):
        rec = dict(RECORDS['tap_label'], effect=dict(EFFECT, target_hittable=False, covered=True),
                   time=dict(TIME, scale=8), time_scale=8)
        r = json.loads(shaped('tap_label', rec))
        self.assertEqual(r['effect'], {'screen_changed': True, 'covered': True, 'target_hittable': False})
        self.assertEqual(r['time']['scale'], 8)

    def test_down_is_one_line_unless_something_was_left(self):
        self.assertNotIn('shutdown_resources', json.loads(shaped('down', RECORDS['down'])))
        dirty = dict(RECORDS['down'], leftover=[4242], shutdown_resources=dict(RECORDS['down']['shutdown_resources'], errors=['umount: busy']))
        r = json.loads(shaped('down', dirty))
        self.assertEqual(r['leftover'], [4242])
        self.assertEqual(r['shutdown_resources']['errors'], ['umount: busy'])

    def test_a_failure_keeps_its_record(self):
        fail = {'ok': False, 'cmd': 'up', 'error': 'launch-failed', 'message': 'app exited before first UI', 'next': 'frostline doctor --last',
                'reason': 'app exited before first UI', 'state': 'ready', 'boot': {'t0': 'frostline up', 'milestones': {}},
                'ns_prune': {'x': 1}, 'app_cpus': [0, 1], 'ms': 8300.0}
        r = json.loads(shaped('up', fail, code=8))
        self.assertEqual({k: r[k] for k in ('error', 'message', 'reason')},
                         {k: fail[k] for k in ('error', 'message', 'reason')})
        self.assertEqual(r['next'], {'tool': 'cli', 'arguments': {'argv': ['doctor', '--last']}})
        for k in ('ms', 'cmd'):
            self.assertNotIn(k, r)
        self.assertIn('boot', r)   # a failure keeps its record (DOGFOOD-1 #18): only what every result repeats goes


class Verbose(unittest.TestCase):
    def test_verbose_and_details_return_the_cli_record(self):
        for name in ('tap_label', 'down', 'wait_stable'):
            got = json.loads(shaped(name, RECORDS[name], verbose=True))
            got.pop('where', None)   # a record that names paths says they are on the box
            self.assertEqual(got, RECORDS[name])
        full = json.loads(shaped('up', RECORDS['up'], details=True))
        self.assertEqual(full['boot'], RECORDS['up']['boot'])
        self.assertEqual(full['where'], 'box')

    def test_every_tool_takes_verbose_and_the_instructions_say_so(self):
        for name, _d, schema in mcp.TOOLS:
            self.assertEqual(schema['properties']['verbose']['type'], 'boolean', name)
        self.assertIn('verbose: true', mcp.INSTRUCTIONS)

    def test_results_are_compact_json(self):
        self.assertNotIn(': ', shaped('tap', RECORDS['tap']))
        self.assertNotIn(', ', shaped('wait_for', RECORDS['wait_for']).replace('Development Build', ''))


if __name__ == '__main__':
    unittest.main()
