"""A stored view that did not pass its check and that its account may not remove. Synthetic files only.
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest test_view_left_aside (from runtime/ui-runtime-inputs).

A view in the shared store is root's and mounted read-only at its key: the rename that puts a wrong one away fails (EBUSY), and the next
launch takes another view. Here the mount point is a rename that is refused.
"""
import errno
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import verdicts
import view_cache as VC

KEY_DOC = {'version': 1, 'namespace': 'state', 'identity': VC.IDENTITY_KIND, 'runtime_tree': 'tree', 'base_key': 'base'}


class LeftAside(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / 'state'
        self.views = self.state / 'views'
        self.views.mkdir(parents=True)
        self.key = VC.hashlib.sha256(json.dumps(KEY_DOC, sort_keys=True).encode()).hexdigest()
        self.published = set()   # the keys that are root's
        self.built, self.ended, self.launches = [], [], 0
        self.identity = verdicts.Store(Path(tmp.name) / 'verdicts', [], read_only=True).tree_identity
        real = os.rename

        def rename(src, dst, **kw):
            if Path(src).parent == self.views and Path(src).name in self.published:
                raise OSError(errno.EBUSY, os.strerror(errno.EBUSY), str(src))
            return real(src, dst, **kw)
        for patch in (mock.patch.object(os, 'rename', rename), mock.patch.object(VC.time, 'sleep', lambda s: None),
                      mock.patch.object(VC, '_mount', lambda view, target, channel=None: {'root': str(view), 'target': str(target)})):
            patch.start()
            self.addCleanup(patch.stop)

    def build(self, *, prefix, **_):
        self.built.append(prefix)
        top = Path(prefix) / 'runtime-resources'
        (top / 'usr').mkdir(parents=True)
        (top / 'usr/file').write_text('iOS')
        return {'view_root': str(top)}

    def launch(self, state=None, **kw):
        """one start, as run.py makes it, up to the end of its check: (the view's key, what the runner records, why it was ended or None)"""
        self.launches += 1
        prefix = self.state.parent / ('dn-%08x' % self.launches) / 'p'
        prefix.mkdir(parents=True)
        state = state or self.state
        key, doc, aside = self.key, dict(KEY_DOC), {}
        if hasattr(VC, 'passing'):   # not in the versions before it: there each launch takes the same key
            key, doc, left = VC.passing(state, key, doc)
            aside = {'aside': left}
        ended = []
        _, info = VC.install(SimpleNamespace(install=self.build), {}, prefix, state, key, doc, self.identity, revoke=ended.append, **aside, **kw)
        for thread in threading.enumerate():
            if thread.name == 'resource-view-check':
                thread.join(10)
        return key, info, (ended or [None])[0]

    def spoil(self, key):
        """somebody changes a file of the view; what it was is returned"""
        file = self.views / key / 'runtime-resources/usr/file'
        was = file.stat()
        os.utime(file.parent, ns=(was.st_atime_ns, 1))
        return was

    def wrong_and_published(self):
        key, _, ended = self.launch()
        self.assertEqual((key, ended), (self.key, None))
        self.published.add(key)
        self.spoil(key)
        key, _, ended = self.launch()
        self.assertEqual(key, self.key)
        self.assertIn('differs from its build identity', ended)

    def notes(self):
        return sorted(p.name for p in self.views.iterdir() if p.name.startswith('.aside-'))

    def test_the_start_after_it_takes_another_view_and_so_does_the_next(self):
        self.wrong_and_published()
        other, info, ended = self.launch()
        self.assertIsNone(ended)   # before: ended again, and so on for ever
        self.assertEqual(self.notes(), [VC.ASIDE % self.key])
        self.assertNotEqual(other, self.key)
        self.assertEqual((info['state'], info['left_aside']), ('built', [self.key]))
        again, info, ended = self.launch()
        self.assertEqual((again, info['state'], ended, len(self.built)), (other, 'reused', None, 2))
        self.assertEqual(json.loads((self.views / other / 'donor.json').read_text())['key']['instead_of'], self.key)

    def test_a_view_of_ones_own_is_put_away_as_before(self):
        self.launch()
        self.spoil(self.key)
        self.assertIsNotNone(self.launch()[2])
        self.assertEqual(self.notes(), [])
        key, info, ended = self.launch()
        self.assertEqual((key, info['state'], ended), (self.key, 'built', None))
        self.assertNotIn('left_aside', info)

    def test_a_view_that_was_made_anew_is_taken_at_once(self):
        self.wrong_and_published()
        other = self.launch()[0]
        record = self.views / self.key / 'record.json'
        doc = json.loads(record.read_text())
        doc['identity'] = VC._link_tolerant(self.identity)(self.views / self.key / 'runtime-resources')[0]   # as frostline_store publishes it
        record.with_name('new').write_text(json.dumps(doc))
        os.replace(record.with_name('new'), record)
        key, _, ended = self.launch()
        self.assertEqual((key, ended), (self.key, None))
        self.assertNotEqual(key, other)

    def test_a_view_whose_files_are_right_again_is_taken_after_one_more_look(self):
        self.launch()
        file = self.views / self.key / 'runtime-resources/usr/file'
        os.link(file, self.state.parent / 'sealed')   # a file with other links is known by its size and time, not by its ctime
        file_time = file.stat().st_mtime_ns
        record = self.views / self.key / 'record.json'
        doc = json.loads(record.read_text())
        doc['identity'] = VC._link_tolerant(self.identity)(self.views / self.key / 'runtime-resources')[0]
        record.write_text(json.dumps(doc))
        self.published.add(self.key)
        os.utime(file, ns=(1, 1))
        self.assertIsNotNone(self.launch()[2])
        other = self.launch()[0]
        self.assertNotEqual(other, self.key)
        self.assertEqual(self.launch()[0], other)   # still wrong
        os.utime(file, ns=(1, file_time))
        self.assertEqual(self.launch()[0], other)   # this start looks at it again, beside its own check
        self.assertEqual(self.notes(), [])
        key, _, ended = self.launch()
        self.assertEqual((key, ended), (self.key, None))

    def test_two_starts_that_find_it_at_once_leave_one_note_and_one_other_view(self):
        self.launch()
        self.published.add(self.key)
        self.spoil(self.key)
        gate, real = threading.Barrier(2), VC._leave_aside

        def together(*a):
            gate.wait(10)
            real(*a)
        with mock.patch.object(VC, '_leave_aside', together), mock.patch.object(VC, '_mount', lambda *a: {}):
            stamp, right = VC._record_stamp(self.views / self.key), json.loads((self.views / self.key / 'record.json').read_text())['identity']
            for _ in range(2):
                VC._background_check(self.views / self.key, right, VC._link_tolerant(self.identity), self.ended.append, stamp=stamp)
            for thread in threading.enumerate():
                if thread.name == 'resource-view-check':
                    thread.join(10)
        self.assertEqual((len(self.ended), self.notes()), (2, [VC.ASIDE % self.key]))
        choice = VC.passing(self.state, self.key, dict(KEY_DOC))
        results, gate = [], threading.Barrier(2)
        build = self.build

        def slow(**kw):
            gate.wait(10)   # both are at it: neither finds the other's
            return build(**kw)

        def start(n):
            prefix = self.state.parent / ('dn-%08x' % (0xa0 + n)) / 'p'
            prefix.mkdir(parents=True)
            results.append(VC.install(SimpleNamespace(install=slow), {}, prefix, self.state, *choice[:2], self.identity, aside=choice[2])[1]['state'])
        starts = [threading.Thread(target=start, args=(n,)) for n in range(2)]
        for t in starts:
            t.start()
        for t in starts:
            t.join(20)
        self.assertEqual(sorted(results), ['built', 'built-concurrently'])
        self.assertEqual(sorted(p.name for p in self.views.iterdir() if not p.name.startswith('.')), sorted([self.key, choice[0]]))

    def test_another_accounts_views_hear_nothing_of_it(self):
        self.wrong_and_published()
        theirs = self.state.parent / 'theirs'
        (theirs / 'views').mkdir(parents=True)
        self.assertEqual(self.launch(state=theirs)[0], self.key)

    def test_after_three_wrong_ones_no_stored_view_is_taken(self):
        self.wrong_and_published()
        for _ in range(VC.MOST_OTHERS):
            key = self.launch()[0]
            self.published.add(key)
            self.spoil(key)
            self.assertIsNotNone(self.launch()[2])
        stored = sorted(self.views.iterdir())
        with self.assertRaisesRegex(OSError, '3 stored views in a row'):   # run.py then builds this launch's own
            self.launch()
        self.assertEqual(sorted(self.views.iterdir()), stored)
        # root's clean-up removed them: the first one is built again, under its own key
        self.published.clear()
        for key in [p for p in self.views.iterdir() if p.is_dir()]:
            VC.shutil.rmtree(key)
        self.assertEqual(self.launch()[0], self.key)

    def test_three_that_are_right_again_are_taken_again(self):
        """no start has a stored view of its own then, so none had a check that looks at them, and root removes none that is right"""
        times = {}
        key = self.key
        for _ in range(1 + VC.MOST_OTHERS):
            key = self.launch()[0]
            file = self.views / key / 'runtime-resources/usr/file'
            os.link(file, self.state.parent / key)   # a file with other links is known by its size and time, not by its ctime
            record = self.views / key / 'record.json'
            doc = json.loads(record.read_text())
            doc['identity'] = VC._link_tolerant(self.identity)(self.views / key / 'runtime-resources')[0]
            record.write_text(json.dumps(doc))
            times[file] = file.stat().st_mtime_ns
            self.published.add(key)
            os.utime(file, ns=(1, 1))
            self.assertIsNotNone(self.launch()[2])
        self.assertEqual(len(self.notes()), 3)

        def refused(**kw):
            with self.assertRaisesRegex(OSError, '3 stored views in a row'):
                self.launch(**kw)
            for thread in threading.enumerate():
                if thread.name == 'resource-view-check':
                    thread.join(10)
        refused()
        self.assertEqual(len(self.notes()), 3)   # still wrong
        for file, was in times.items():
            os.utime(file, ns=(1, was))
        refused(read_only=True)
        self.assertEqual(len(self.notes()), 3)   # it changes nothing
        refused()
        self.assertEqual(self.notes(), [])
        key, _, ended = self.launch()
        self.assertEqual((key, ended), (self.key, None))

    def test_the_other_one_stays_in_use_when_the_wrong_one_is_removed(self):
        self.wrong_and_published()
        other = self.launch()[0]
        VC.shutil.rmtree(self.views / self.key)
        self.assertEqual(self.launch()[0], other)   # no 2 GB are built for nothing

    def test_a_wrong_view_lends_nothing_to_the_next_one(self):
        self.wrong_and_published()
        key, doc, _ = VC.passing(self.state, self.key, dict(KEY_DOC))
        self.assertIsNone(VC._donor(self.views, key, doc))
        self.launch()
        self.assertEqual(VC._donor(self.views, 'f' * 64, doc), self.views / key)

    def test_a_start_that_changes_nothing_leaves_no_note(self):
        """a developer's overlay start reads the stored views and writes nothing beside them"""
        self.launch()
        self.published.add(self.key)
        self.spoil(self.key)
        self.assertIsNotNone(self.launch(read_only=True)[2])
        self.assertEqual(self.notes(), [])
        self.assertIsNotNone(self.launch()[2])   # an ordinary one leaves it, and builds another view
        self.launch()
        with mock.patch.object(VC, '_look_again', side_effect=AssertionError('it looked, and would take a note away')) as look:
            self.assertIsNone(self.launch(read_only=True)[2])
        look.assert_not_called()

    @unittest.skipIf(os.getuid() == 0, 'root writes everywhere')
    def test_a_note_that_cannot_be_written_never_keeps_the_phone_up(self):
        self.launch()
        self.published.add(self.key)
        self.spoil(self.key)
        self.views.chmod(0o555)
        self.addCleanup(self.views.chmod, 0o755)
        self.assertIn('differs', self.launch()[2])
        self.assertEqual(self.notes(), [])


if __name__ == '__main__':
    unittest.main()
