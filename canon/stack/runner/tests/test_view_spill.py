"""lab 2 t174: the resource view record's per-entry lists wait in a file for the life of a launch (run.py spill_view_lists /
restore_view_lists) instead of staying in the runner's heap. Host-only; the functions are read from the source (ast).
Launch teardown: the file is temporary (its one reader is resource_view.after()), so a launch leaves no view spill behind and
result.json keeps only counts (MEASURED lab 6 soak: 207 ended launches held 7.9 GiB of view-record-lists.json)."""
import ast
import hashlib
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from _names import GUEST_HELPERS, RUNNER_PY, guest_helper_ns

HERE = Path(__file__).resolve().parent
RUNNER = HERE.parents[3] / RUNNER_PY


def load():
    src = RUNNER.read_text()
    tree = ast.parse(src)
    want = {'SpilledList', 'VIEW_SPILL_KEYS', 'VIEW_SPILL_MIN', 'VIEW_SPILL_FILE', 'VIEW_SPILL_KEPT', 'spill_view_lists', 'restore_view_lists',
            'VIEW_SPILL_LATE_KEYS', 'spill_view_lists_late', 'view_record_after', 'view_json_default', 'drop_view_spill', 'finish_view_spill',
            '_spill_removal', 'spill_off'} | GUEST_HELPERS
    nodes = []
    for n in tree.body:
        if isinstance(n, (ast.ClassDef, ast.FunctionDef)) and n.name in want:
            nodes.append(n)
        elif isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in want for t in n.targets):
            nodes.append(n)
    compact = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'compact')
    switch = {}
    ns = {**guest_helper_ns(), 'os': os, 'json': json, 'hashlib': hashlib, 'Path': Path, 'fl_switch': lambda name, default='1': switch.get(name, default)}
    exec(compile(ast.Module(nodes + [compact], []), str(RUNNER), 'exec'), ns)
    return ns, switch


class ViewSpillBase(unittest.TestCase):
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
                     'some_list': [{'relative': 's%d' % i} for i in range(5000)]}
        self.original = json.loads(json.dumps(self.view))

    def after_stub(self, seen):
        """resource_view.after() stand-in: reads every list (as the real one does) and returns the record with its verdict."""
        def after(record):
            seen.append({k: type(v).__name__ for k, v in record.items() if k in self.ns['VIEW_SPILL_KEYS']})
            for k in self.ns['VIEW_SPILL_KEYS']:
                for item in record.get(k, []):
                    item['relative']
            return dict(record, resource_view_unchanged=True)
        return after


class StoredLists(ViewSpillBase):
    """a stored view keeps its long lists in a file beside its record (view_cache._short): a start puts only their counts into its own"""
    def setUp(self):
        super().setUp()
        self.home, self.run_dir = self.dir / 'home', self.dir / 'run'
        self.home.mkdir()
        self.run_dir.mkdir()
        self.file = self.home / 'record-lists-0.json'
        self.lists = {'base_layer_links': [{'relative': 'a%d' % i, 'target': '/build/p/t%d' % i} for i in range(2500)]}
        self.file.write_text(json.dumps(self.lists))
        data = self.file.read_bytes()
        self.view = {'view_root': '/launch/p/runtime-resources', 'spilled_lists': {'path': str(self.file), 'sha256': hashlib.sha256(data).hexdigest(),
                     'bytes': len(data), 'keys': {'base_layer_links': 2500}, 'prefix': ['/build/p/', '/launch/p/']}}

    def test_a_start_writes_nothing_and_its_end_reads_them_for_its_own_folder(self):
        view = self.ns['spill_view_lists'](self.view, self.run_dir)
        self.assertEqual((view['base_layer_links'].count, list(self.run_dir.iterdir())), (2500, []))
        seen = []

        def after(record):
            seen.extend(record['base_layer_links'])
            return dict(record, resource_view_unchanged=True)
        out = self.ns['view_record_after'](view, after, self.run_dir)
        self.assertEqual((len(seen), seen[7]), (2500, {'relative': 'a7', 'target': '/launch/p/t7'}))
        record = {'resource_view': out}
        self.ns['finish_view_spill'](record, self.run_dir)
        self.assertIsInstance(out['base_layer_links'], self.ns['SpilledList'])
        self.assertNotIn('removed', out['spilled_lists'])   # the next launch's too
        self.assertEqual(json.loads(self.file.read_text()), self.lists)

    def test_the_second_start_of_an_ios_with_its_own_library_cache_never_holds_its_links(self):
        # what run.py asks of the stored view (long=): without the links in it they came back into every runner from the second start on, 50 MB a phone,
        # and the late step had nothing to do, since the other lists wait in the view's file already
        install = next(n for n in ast.walk(ast.parse(RUNNER.read_text())) if isinstance(n, ast.Call) and ast.unparse(n.func) == 'view_cache.install')
        asked = next(k.value for k in install.keywords if k.arg == 'long')
        long = eval(compile(ast.Expression(asked), 'long', 'eval'), dict(self.ns, args=SimpleNamespace(full_record=False)))
        sys.path.insert(0, str(RUNNER.parents[1] / 'ui-runtime-inputs'))
        self.addCleanup(sys.path.pop, 0)
        import view_cache
        links = [{'relative': 's%d' % i, 'target': '/build/p/t%d' % i} for i in range(3000)]
        stored = {'build_prefix': '/build/p', 'record': {'view_root': '/build/p/x', 'symlinks': links, 'addition_copies': [{'relative': 'c'}] * 2000},
                  'identity': 'f' * 64, 'entries': 3000, 'built': 1.5}
        (self.home / 'record.json').write_text(json.dumps(stored))
        view_cache._make_short(self.home, stored, long)
        short = view_cache._short(self.home, long)
        self.assertNotIn('symlinks', short['record'])
        view = dict(short['record'], spilled_lists=dict({k: short['lists'][k] for k in ('path', 'sha256', 'bytes', 'keys')}, prefix=['/build/p/', '/launch/p/']))
        record = {'resource_view': self.ns['spill_view_lists'](view, self.run_dir)}
        self.ns['spill_view_lists_late'](record, self.run_dir)
        self.assertEqual((record['resource_view']['symlinks'].count, list(self.run_dir.iterdir())), (3000, []), 'and nothing is written')
        seen = []
        self.ns['view_record_after'](record['resource_view'], lambda r: seen.append(r['symlinks'][7]) or r, self.run_dir)
        self.assertEqual(seen, [{'relative': 's7', 'target': '/launch/p/t7'}])

    def test_a_check_that_fails_says_where_the_lists_are(self):
        def after(record):
            raise AssertionError('base layer link changed')
        with self.assertRaisesRegex(RuntimeError, 'base layer link changed.*record-lists-0.json'):
            self.ns['view_record_after'](self.ns['spill_view_lists'](self.view, self.run_dir), after, self.run_dir)
        self.assertEqual(list(self.run_dir.iterdir()), [])

    def test_changed_lists_are_refused(self):
        view = self.ns['spill_view_lists'](self.view, self.run_dir)
        self.file.write_text(self.file.read_text().replace('t7"', 't8"', 1))
        with self.assertRaisesRegex(RuntimeError, 'changed on disk'):
            self.ns['restore_view_lists'](view)


class ViewSpill(ViewSpillBase):
    def test_big_lists_leave_memory_and_come_back_identical(self):
        view = self.ns['spill_view_lists'](self.view, self.dir)
        self.assertIsInstance(view['base_layer_links'], self.ns['SpilledList'])
        self.assertIsInstance(view['base_layer_hardlinks'], self.ns['SpilledList'])
        self.assertEqual(len(view['bundle_executable_links']), 10, 'a short list stays')
        self.assertEqual(len(view['some_list']), 5000, 'only the named lists spill')
        self.assertEqual(view['spilled_lists']['keys'], {'base_layer_links': 2500, 'base_layer_hardlinks': 2100})
        restored = self.ns['restore_view_lists'](view)
        self.assertEqual(restored, self.original)

    def links(self, n):
        return [{'relative': 'System/Library/x/%d' % i, 'target': '/Volumes/SystemRoot/t/%d' % i} for i in range(n)]

    def test_the_links_of_an_ios_with_its_own_library_cache_leave_memory_after_the_start(self):
        # iOS 27.2: 61,677 links and no base_layer_links; they stayed in every runner, 50 MB a phone
        record = {'resource_view': {'view_root': '/p', 'symlinks': self.links(61677)}}
        view = record['resource_view'] = self.ns['spill_view_lists'](record['resource_view'], self.dir)
        self.assertEqual((len(view['symlinks']), list(self.dir.iterdir())), (61677, []), 'nothing is written on the way to the first picture')
        self.ns['spill_view_lists_late'](record, self.dir)
        view = record['resource_view']
        self.assertIsInstance(view['symlinks'], self.ns['SpilledList'])
        self.assertEqual(self.ns['compact'](view)['symlinks'], {'elided': 'list', 'count': 61677})
        self.ns['spill_view_lists_late'](record, self.dir)   # the next look finds them gone already
        seen = []
        out = self.ns['view_record_after'](view, lambda r: seen.append(r['symlinks']) or dict(r, resource_view_unchanged=True), self.dir)
        self.assertEqual(seen, [self.links(61677)], 'the check at the end reads the real links')
        self.assertTrue(out['spilled_lists']['removed'])
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_the_late_step_leaves_everything_else_as_it_is(self):
        few = {'view_root': '/p', 'symlinks': self.links(1141)}   # iOS 26.5 has a few beside its base layer's links
        for view, full in ((dict(few), False), ({'symlinks': self.links(3000)}, True), (None, False)):
            record = {'resource_view': view}
            before = json.loads(json.dumps(record))
            self.ns['spill_view_lists_late'](record, self.dir, full)
            self.assertEqual(record, before)
        self.ns['spill_view_lists_late']({}, self.dir)
        self.assertEqual(list(self.dir.iterdir()), [])
        both = {'resource_view': self.ns['spill_view_lists'](dict(self.view, symlinks=self.links(3000)), self.dir)}
        self.ns['spill_view_lists_late'](both, self.dir)   # there is one file, and it is taken: the first lists are not lost
        self.assertEqual(self.ns['restore_view_lists'](both['resource_view']), dict(self.original, symlinks=self.links(3000)))

    def test_a_full_disk_after_the_start_does_not_end_the_phone(self):
        record = {'resource_view': {'symlinks': self.links(3000)}}
        self.ns['spill_view_lists_late'](record, self.dir / 'gone')
        self.assertEqual(record, {'resource_view': {'symlinks': self.links(3000)}})

    def test_the_late_step_comes_when_the_start_is_over_and_before_the_heap_is_given_back(self):
        text = RUNNER.read_text()
        step = "if len(snapshots) >= 4 and 'runner_heap_trim_settled' not in record:"
        first, late, trim = text.index(step), text.index('spill_view_lists_late(record, run, args.full_record)'), text.index("record['runner_heap_trim_settled'] = release_free_heap()")
        self.assertEqual(text.count(step), 2)
        self.assertLess(first, late)
        self.assertLess(late, text.index('_why = runner_park(S, locals())'), 'a runner that parks does not hand them over')
        self.assertLess(late, trim)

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
        self.ns['spill_view_lists'](self.view, self.dir)   # SEC-H2: the link is replaced by the spill, never written through
        self.assertEqual((self.dir / 'victim').read_text(), 'keep')
        self.assertFalse((self.dir / self.ns['VIEW_SPILL_FILE']).is_symlink())

    def test_result_json_keeps_its_elided_counts(self):
        view = self.ns['spill_view_lists'](self.view, self.dir)
        out = self.ns['compact'](view)
        self.assertEqual(out['base_layer_links'], {'elided': 'list', 'count': 2500})
        self.assertEqual(out['some_list'], {'elided': 'list', 'count': 5000})
        self.assertEqual(out['view_root'], '/p/runtime-resources')

    def test_off_switch_and_small_views_do_nothing(self):
        self.switch['FROSTLINE_VIEW_SPILL'] = '0'
        self.assertEqual(self.ns['spill_view_lists'](self.view, self.dir), self.original)
        self.switch.clear()
        small = {'base_layer_links': [{'relative': 'x'}] * 10}
        self.assertEqual(self.ns['spill_view_lists'](small, self.dir), {'base_layer_links': [{'relative': 'x'}] * 10})
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_after_round_trip_when_spilled(self):
        seen = []
        view = self.ns['spill_view_lists'](self.view, self.dir)
        out = self.ns['view_record_after'](view, self.after_stub(seen), self.dir)
        self.assertEqual(seen, [{'base_layer_links': 'list', 'base_layer_hardlinks': 'list', 'bundle_executable_links': 'list'}],
                         'after() reads real lists')
        self.assertIsInstance(out['base_layer_links'], self.ns['SpilledList'], 'the verified record keeps counts, not lists')
        self.assertEqual(out['base_layer_links'].count, 2500)
        self.assertEqual(out['spilled_lists']['keys'], {'base_layer_links': 2500, 'base_layer_hardlinks': 2100})
        self.assertTrue(out['spilled_lists']['removed'])
        self.assertGreater(out['spilled_lists']['removed_bytes'], 0)
        self.assertTrue(out['resource_view_unchanged'])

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
        self.assertEqual(list(self.dir.iterdir()), [])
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
        self.assertEqual(text.count('spill_view_lists('), 3, 'the definition, the install site and the late step; nothing spills again after after()')
        self.assertIn("json.dumps(out, separators=(',', ':'), default=view_json_default)", text)


class ViewSpillTeardown(ViewSpillBase):
    """The spill is for the life of a launch only."""

    def dir_bytes(self):
        return sum(os.lstat(p).st_blocks * 512 for p in self.dir.rglob('*'))

    def full_launch_view(self):
        # the base layer of a real launch: 67,755 link entries (run.py spill_view_lists docstring)
        view = dict(self.view)
        view['base_layer_links'] = [{'relative': 'System/Library/x/%d' % i, 'target': '../../t/%d' % i} for i in range(67755)]
        return view

    def test_launch_then_teardown_leaves_no_view_spill(self):
        view = self.ns['spill_view_lists'](self.full_launch_view(), self.dir)
        spill = self.dir / self.ns['VIEW_SPILL_FILE']
        self.assertGreater(spill.stat().st_size, 4 * 1024 * 1024, 'the launch really wrote a large spill')
        record = {'resource_view': self.ns['view_record_after'](view, self.after_stub([]), self.dir)}
        self.ns['finish_view_spill'](record, self.dir)
        self.assertFalse(spill.exists())
        self.assertLess(self.dir_bytes(), 4096, 'no view spill (or anything else over one block) is left in the run directory')
        text = json.dumps(self.ns['compact'](record), separators=(',', ':'))
        self.assertLess(len(text), 2048, 'result.json keeps counts only')
        self.assertEqual(json.loads(text)['resource_view']['spilled_lists']['keys']['base_layer_links'], 67755)

    def test_a_failed_check_keeps_the_spill_and_the_error_names_it(self):
        # the spill is the only record of what the view held when after() refuses ('ICU copy set changed' names no file)
        view = self.ns['spill_view_lists'](self.view, self.dir)
        record = {'resource_view': view}
        spill = self.dir / self.ns['VIEW_SPILL_FILE']

        def broken(_):
            raise AssertionError('ICU copy set changed')

        with self.assertRaises(RuntimeError) as caught:
            self.ns['view_record_after'](view, broken, self.dir)
        self.assertIn('ICU copy set changed', str(caught.exception))
        self.assertIn(str(spill), str(caught.exception), 'the failure message names the kept file')
        self.assertTrue(spill.exists())
        self.assertTrue(record['resource_view']['spilled_lists']['kept_for_diagnosis'])
        self.assertTrue((self.dir / self.ns['VIEW_SPILL_KEPT']).is_file(), 'the marker `frostline gc` retention reads')
        self.assertEqual(self.ns['finish_view_spill'](record, self.dir), 0, 'the runner end leaves it')
        self.assertTrue(spill.exists(), 'normal retention removes it later')

    def test_a_check_that_fails_without_a_spill_raises_as_before(self):
        def broken(_):
            raise AssertionError('plain')

        with self.assertRaises(AssertionError):
            self.ns['view_record_after'](dict(self.view), broken, self.dir, True)

    def test_a_failed_restore_keeps_the_spill_too(self):
        view = self.ns['spill_view_lists'](self.view, self.dir)
        spill = self.dir / self.ns['VIEW_SPILL_FILE']
        spill.write_bytes(spill.read_bytes().replace(b'a1"', b'a9"', 1))
        with self.assertRaises(RuntimeError) as caught:
            self.ns['view_record_after'](view, self.after_stub([]), self.dir)
        self.assertIn(str(spill), str(caught.exception))
        self.assertTrue(spill.exists())

    def test_end_of_life_with_nothing_spilled_is_a_no_op(self):
        for record in ({}, {'resource_view': None}, {'resource_view': {'base_layer_links': []}}):
            self.assertEqual(self.ns['finish_view_spill'](record, self.dir), 0)
            self.assertEqual(self.ns['finish_view_spill'](record, None), 0)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_full_record_keeps_its_lists_and_nothing_is_deleted(self):
        view = self.ns['spill_view_lists'](self.view, self.dir, True)
        (self.dir / 'take.mp4').write_bytes(b'user artifact')
        out = self.ns['view_record_after'](view, self.after_stub([]), self.dir, True)
        self.ns['finish_view_spill']({'resource_view': out}, self.dir)
        self.assertEqual(len(out['base_layer_links']), 2500)
        self.assertEqual([p.name for p in self.dir.iterdir()], ['take.mp4'], 'only the spill file is ever removed')

    def test_teardown_removes_only_the_spill_never_what_a_user_kept(self):
        view = self.ns['spill_view_lists'](self.view, self.dir)
        for name in ('result.json', 'take', 'record.json'):
            (self.dir / name).write_text('kept')
        self.ns['view_record_after'](view, self.after_stub([]), self.dir)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ['record.json', 'result.json', 'take'])

    def test_a_link_in_the_spills_place_is_unlinked_not_followed(self):
        (self.dir / 'victim').write_text('keep')
        os.symlink(self.dir / 'victim', self.dir / self.ns['VIEW_SPILL_FILE'])
        self.assertEqual(self.ns['drop_view_spill'](self.dir), len(str(self.dir / 'victim')))
        self.assertEqual((self.dir / 'victim').read_text(), 'keep')
        self.assertFalse((self.dir / self.ns['VIEW_SPILL_FILE']).is_symlink())

    def test_an_unremovable_spill_is_said_in_the_record(self):
        view = self.ns['spill_view_lists'](self.view, self.dir)
        self.ns['drop_view_spill'].__globals__['os'] = mock_os = type('O', (), {'__getattr__': lambda _self, name: getattr(os, name)})()
        mock_os.unlink = lambda p: (_ for _ in ()).throw(PermissionError(13, 'denied'))
        try:
            self.assertIsNone(self.ns['drop_view_spill'](self.dir))
            out = self.ns['view_record_after'](view, self.after_stub([]), self.dir)
        finally:
            self.ns['drop_view_spill'].__globals__['os'] = os
        self.assertEqual({k: out['spilled_lists'][k] for k in ('removed', 'removal_failed')}, {'removed': False, 'removal_failed': True})

    def test_a_second_restore_after_teardown_says_so(self):
        view = self.ns['spill_view_lists'](self.view, self.dir)
        out = self.ns['view_record_after'](view, self.after_stub([]), self.dir)
        with self.assertRaises(RuntimeError) as caught:
            self.ns['restore_view_lists'](out)
        self.assertIn('removed when the launch ended', str(caught.exception))


class ReadersOfTheSpill(unittest.TestCase):
    """Guard: the only reader of the file is restore_view_lists(); every other consumer reads the counts in the record."""

    def setUp(self):
        if not RUNNER.is_file():
            self.skipTest(RUNNER_PY + ' is outside this buildkit-only copy')
        self.text = RUNNER.read_text()

    def test_one_reader_of_the_file(self):
        self.assertEqual(self.text.count("guest_read(Path(spilled['path']).parent, spilled['path'], spilled['bytes'])"), 1)
        self.assertEqual(self.text.count('VIEW_SPILL_FILE'), 4, 'the constant, its writer, its remover and the kept-file check')

    def test_runner_end_always_drops_it(self):
        end = self.text[self.text.index('def _runner_end(S):'):self.text.index('def main(config=DEFAULT_CONFIG):')]
        self.assertIn('finish_view_spill(record, run)', end)
        self.assertIn("spilled.get('kept_for_diagnosis')", self.text[self.text.index('def finish_view_spill'):self.text.index('def view_json_default')])
        self.assertLess(end.index('view_record_after'), end.index('finish_view_spill(record, run)'))
        self.assertLess(end.index('finish_view_spill(record, run)'), end.index('save()'))


if __name__ == '__main__':
    unittest.main()
