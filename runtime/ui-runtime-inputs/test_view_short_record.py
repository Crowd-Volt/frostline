"""The stored view's record without its long lists: made at the first start on a view, read by every later one. Synthetic files only.
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest test_view_short_record (from runtime/ui-runtime-inputs).
"""
import json
import os
import threading
import unittest
from types import SimpleNamespace

import test_view_left_aside as base
import view_cache as VC

LONG = (('links',), 100)


class ShortRecord(base.LeftAside):
    def build(self, *, prefix, **_):
        return dict(super().build(prefix=prefix), links=[{'target': '%s/%d' % (prefix, i)} for i in range(200)], few=[{'source': prefix + '/x'}])

    def start(self, long=LONG, **kw):
        self.launches += 1
        prefix = self.state.parent / ('dn-%08x' % self.launches) / 'p'
        prefix.mkdir(parents=True)
        record, info = VC.install(SimpleNamespace(install=self.build), {}, prefix, self.state, self.key, dict(base.KEY_DOC), self.identity, long=long, **kw)
        for thread in threading.enumerate():
            if thread.name == 'resource-view-check':
                thread.join(10)
        return str(prefix), record, info

    def home(self):
        return self.views / self.key

    def lists(self):
        return sorted(p.name for p in self.home().iterdir() if p.name.startswith('record-lists-'))

    def test_the_second_start_gets_the_counts_and_the_file(self):
        prefix, whole, _ = self.start()
        self.assertEqual((len(whole['links']), whole['links'][3]), (200, {'target': prefix + '/3'}))
        prefix, record, info = self.start()
        self.assertNotIn('links', record)
        self.assertEqual(record['few'], [{'source': prefix + '/x'}])   # a short list stays, in this start's words
        self.assertEqual(record['view_generation']['identity'], whole['view_generation']['identity'])
        kept = record['spilled_lists']
        text = open(kept['path'], 'rb').read()
        self.assertEqual((kept['keys'], kept['bytes'], kept['sha256']), ({'links': 200}, len(text), VC.hashlib.sha256(text).hexdigest()))
        rows = json.loads(text.decode().replace(*kept['prefix']))['links']
        self.assertEqual((len(rows), rows[3]), (200, {'target': prefix + '/3'}))
        self.assertEqual((info['state'], len(self.lists())), ('reused', 1))

    def test_a_start_that_wants_every_list_gets_every_list(self):
        self.start()
        self.assertEqual(len(self.start(long=None)[1]['links']), 200)

    def test_root_took_the_view_over_and_wrote_its_new_identity(self):
        self.start()
        file = self.home() / 'record.json'   # frostline_store.refresh_view_identity
        doc = json.loads(file.read_text())
        doc['identity'], doc['entries'] = 'f' * 64, 7
        file.write_text(json.dumps(doc))
        record = self.start()[1]
        self.assertIn('spilled_lists', record)
        self.assertEqual((record['view_generation']['identity'], record['view_generation']['entries']), ('f' * 64, 7))

    def test_the_short_record_of_another_build_is_not_taken(self):
        self.start()
        file = self.home() / 'record.json'
        doc = json.loads(file.read_text())
        doc['built'] += 1
        doc['record']['links'] = doc['record']['links'][:150]
        file.write_text(json.dumps(doc))
        self.assertEqual(len(self.start()[1]['links']), 150)
        self.assertEqual(self.start()[1]['spilled_lists']['keys'], {'links': 150})   # and the one of this build took its place

    def test_lists_that_are_gone_or_cut_off_are_read_from_the_record(self):
        self.start()
        file = self.home() / self.lists()[0]
        os.truncate(file, 10)
        self.assertEqual(len(self.start()[1]['links']), 200)
        self.assertIn('spilled_lists', self.start()[1])

    def test_a_view_that_nobody_here_may_write_stays_as_it_is(self):
        self.start(long=None)
        os.chmod(self.home(), 0o500)
        self.addCleanup(os.chmod, self.home(), 0o700)
        if os.access(self.home(), os.W_OK):
            self.skipTest('this account writes everywhere')
        for _ in range(2):
            self.assertEqual(len(self.start()[1]['links']), 200)
        self.assertEqual(self.lists(), [])

    def test_a_start_that_only_reads_makes_none(self):
        self.start(long=None)
        self.assertEqual(len(self.start(read_only=True)[1]['links']), 200)
        self.assertEqual(self.lists(), [])


for name in [n for n in dir(base.LeftAside) if n.startswith('test_')]:   # its rows run in their own file
    setattr(ShortRecord, name, None)

if __name__ == '__main__':
    unittest.main()
