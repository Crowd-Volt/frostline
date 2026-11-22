"""lab 2 t174: the resource view record's per-entry lists wait in a file for the life of a launch (run.py spill_view_lists /
restore_view_lists) instead of staying in the runner's heap. Host-only; the functions are read from the source (ast)."""
import ast
import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from _names import RUNNER_PY

HERE = Path(__file__).resolve().parent
RUNNER = HERE.parents[3] / RUNNER_PY


def load():
    src = RUNNER.read_text()
    tree = ast.parse(src)
    want = {'SpilledList', 'VIEW_SPILL_KEYS', 'VIEW_SPILL_MIN', 'VIEW_SPILL_FILE', 'spill_view_lists', 'restore_view_lists',
            'view_record_after', 'view_json_default'}
    nodes = []
    for n in tree.body:
        if isinstance(n, (ast.ClassDef, ast.FunctionDef)) and n.name in want:
            nodes.append(n)
        elif isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in want for t in n.targets):
            nodes.append(n)
    compact = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'compact')
    switch = {}
    ns = {'os': os, 'json': json, 'hashlib': hashlib, 'Path': Path, 'fl_switch': lambda name, default='1': switch.get(name, default)}
    exec(compile(ast.Module(nodes + [compact], []), str(RUNNER), 'exec'), ns)
    return ns, switch


class ViewSpill(unittest.TestCase):
    def setUp(self):
        if not RUNNER.is_file():
            self.skipTest(RUNNER_PY + ' is outside this buildkit-only copy')
        self.ns, self.switch = load()
        self.dir = Path(tempfile.mkdtemp(prefix='viewspill-'))
        self.addCleanup(lambda: __import__('shutil').rmtree(self.dir, True))
        self.view = {'view_root': '/p/runtime-resources', 'base_layer': {'root': '/layer'},
                     'base_layer_links': [{'relative': 'a%d' % i, 'target': 't%d' % i} for i in range(2500)],
                     'base_layer_hardlinks': [{'relative': 'h%d' % i} for i in range(2100)],
                     'bundle_executable_links': [{'relative': 'b%d' % i} for i in range(10)],
                     'symlinks': [{'relative': 's%d' % i} for i in range(5000)]}
        self.original = json.loads(json.dumps(self.view))

    def test_big_lists_leave_memory_and_come_back_identical(self):
        view = self.ns['spill_view_lists'](self.view, self.dir)
        self.assertIsInstance(view['base_layer_links'], self.ns['SpilledList'])
        self.assertIsInstance(view['base_layer_hardlinks'], self.ns['SpilledList'])
        self.assertEqual(len(view['bundle_executable_links']), 10, 'a short list stays')
        self.assertEqual(len(view['symlinks']), 5000, 'only the named lists spill')
        self.assertEqual(view['spilled_lists']['keys'], {'base_layer_links': 2500, 'base_layer_hardlinks': 2100})
        restored = self.ns['restore_view_lists'](view)
        self.assertEqual(restored, self.original)

    def test_the_file_is_private_and_matches_its_digest(self):
        view = self.ns['spill_view_lists'](self.view, self.dir)
        path = Path(view['spilled_lists']['path'])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), view['spilled_lists']['sha256'])

    def test_a_changed_file_is_refused(self):
        view = self.ns['spill_view_lists'](self.view, self.dir)
        path = Path(view['spilled_lists']['path'])
        path.write_bytes(path.read_bytes().replace(b'a1"', b'a9"', 1))
        with self.assertRaises(RuntimeError):
            self.ns['restore_view_lists'](view)

    def test_a_symlink_in_the_way_is_not_followed(self):
        (self.dir / 'victim').write_text('keep')
        os.symlink(self.dir / 'victim', self.dir / self.ns['VIEW_SPILL_FILE'])
        with self.assertRaises(OSError):
            self.ns['spill_view_lists'](self.view, self.dir)
        self.assertEqual((self.dir / 'victim').read_text(), 'keep')

    def test_result_json_keeps_its_elided_counts(self):
        view = self.ns['spill_view_lists'](self.view, self.dir)
        out = self.ns['compact'](view)
        self.assertEqual(out['base_layer_links'], {'elided': 'list', 'count': 2500})
        self.assertEqual(out['symlinks'], {'elided': 'list', 'count': 5000})
        self.assertEqual(out['view_root'], '/p/runtime-resources')

    def test_off_switch_and_small_views_do_nothing(self):
        self.switch['FROSTLINE_VIEW_SPILL'] = '0'
        self.assertEqual(self.ns['spill_view_lists'](self.view, self.dir), self.original)
        self.switch.clear()
        small = {'base_layer_links': [{'relative': 'x'}] * 10}
        self.assertEqual(self.ns['spill_view_lists'](small, self.dir), {'base_layer_links': [{'relative': 'x'}] * 10})
        self.assertEqual(list(self.dir.iterdir()), [])

    def after_stub(self, seen):
        """resource_view.after() stand-in: reads every list (as the real one does) and returns the record with its verdict."""
        def after(record):
            seen.append({k: type(v).__name__ for k, v in record.items() if k in self.ns['VIEW_SPILL_KEYS']})
            for k in self.ns['VIEW_SPILL_KEYS']:
                for item in record.get(k, []):
                    item['relative']
            return dict(record, resource_view_unchanged=True)
        return after

    def test_after_round_trip_when_spilled(self):
        seen = []
        view = self.ns['spill_view_lists'](self.view, self.dir)
        out = self.ns['view_record_after'](view, self.after_stub(seen), self.dir)
        self.assertEqual(seen, [{'base_layer_links': 'list', 'base_layer_hardlinks': 'list', 'bundle_executable_links': 'list'}],
                         'after() reads real lists')
        self.assertIsInstance(out['base_layer_links'], self.ns['SpilledList'], 'the verified record is spilled again')
        self.assertEqual(self.ns['restore_view_lists'](out), dict(self.original, resource_view_unchanged=True))

    def test_full_record_is_never_spilled_and_serializes_as_before(self):
        # the bug: the spill after after() ran even for --full-record, and result.json's save() then died on the SpilledList
        seen = []
        view = self.ns['spill_view_lists'](self.view, self.dir, True)
        self.assertEqual(view, self.original)
        out = self.ns['view_record_after'](view, self.after_stub(seen), self.dir, True)
        self.assertNotIn('spilled_lists', out)
        self.assertFalse(any(isinstance(v, self.ns['SpilledList']) for v in out.values()))
        self.assertEqual(list(self.dir.iterdir()), [], 'no spill file for --full-record')
        want = json.dumps(dict(self.original, resource_view_unchanged=True), separators=(',', ':'))
        self.assertEqual(json.dumps(out, separators=(',', ':'), default=self.ns['view_json_default']), want)
        self.assertEqual(json.dumps(out, separators=(',', ':')), want, 'plain json.dumps, no hook needed')

    def test_a_spilled_list_in_a_serializer_is_an_elision_marker_not_a_crash(self):
        view = self.ns['spill_view_lists'](self.view, self.dir)
        with self.assertRaises(TypeError):
            json.dumps(view)
        text = json.dumps(view, default=self.ns['view_json_default'])
        self.assertEqual(json.loads(text)['base_layer_links'], {'elided': 'list', 'count': 2500})
        with self.assertRaises(TypeError):
            json.dumps({'x': object()}, default=self.ns['view_json_default'])

    def test_run_record_serialization_both_ways(self):
        # compact() is what save() applies without --full-record: spilled and plain lists give the same text
        spilled = self.ns['spill_view_lists'](json.loads(json.dumps(self.view)), self.dir)
        spilled = self.ns['view_record_after'](spilled, self.after_stub([]), self.dir)
        plain = self.ns['view_record_after'](json.loads(json.dumps(self.view)), self.after_stub([]), self.dir, True)
        a, b = self.ns['compact'](spilled), self.ns['compact'](plain)
        a.pop('spilled_lists')
        self.assertEqual(a['base_layer_links'], {'elided': 'list', 'count': 2500})
        self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))

    def test_every_call_site_passes_full_record_and_after_sees_restored_lists(self):
        text = RUNNER.read_text()
        calls = [l.strip() for l in text.splitlines() if 'resource_view.after' in l and not l.strip().startswith('#')]
        calls = [l for l in calls if "record['resource_view']" in l]
        self.assertEqual(len(calls), 2)
        for line in calls:
            self.assertIn("view_record_after(record['resource_view'], resource_view.after, run, args.full_record)", line)
        self.assertIn("spill_view_lists(record['resource_view'], run, args.full_record)", text)
        self.assertEqual(text.count('spill_view_lists('), 3, 'the definition, the helper and the install site; no other spill')
        self.assertIn("json.dumps(out, separators=(',', ':'), default=view_json_default)", text)


if __name__ == '__main__':
    unittest.main()
