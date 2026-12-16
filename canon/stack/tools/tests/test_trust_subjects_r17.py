"""lab 5 r17: `frostline trust add-root` files a root under the subject the device's trustd looks up. The expected bytes in
tests/trust_subjects/cases.json were printed by the simulator runtime's own Security framework (NormProbe, run in a device)."""
import base64
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, HERE)
import trust_roots as TR   # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

CASES = os.path.join(HERE, 'trust_subjects', 'cases.json')


@unittest.skipUnless(os.path.exists(CASES), 'tests/trust_subjects/cases.json is not in this copy')
class NormalizedSubject(unittest.TestCase):
    def test_every_case_matches_the_runtime_byte_for_byte(self):
        rows = json.load(open(CASES))
        self.assertGreaterEqual(len(rows), 15)
        for r in rows:
            der = base64.b64decode(r['der'])
            with self.subTest(r['name']):
                self.assertEqual(TR.subject_content(der).hex(), r['subject_content'])
                self.assertEqual(TR.normalized(TR.names(der)[1]).hex(), r['subject_sequence'])
                self.assertTrue(TR.describe(der)['self_issued'])

    def test_the_cases_cover_what_was_wrong(self):
        names = {r['name'] for r in json.load(open(CASES))}
        for want in ('utf8-mixed-case', 'printable-mixed-case', 'printable-many-spaces', 'printable-leading-trailing-space',
                     'utf8-non-ascii', 'multi-valued-rdn', 'mkcert-root', 'corporate-root'):
            self.assertIn(want, names)


@unittest.skipUnless(os.path.exists(CASES), 'tests/trust_subjects/cases.json is not in this copy')
def seed(home: str, roots: str) -> None:
    """the runner's trust store write, in a test folder"""
    data, _record = TR.seed_store(roots)
    store = Path(home) / TR.STORE_REL
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_bytes(data)


class Filed(unittest.TestCase):
    def test_per_device_root_cap_allows_replacing_an_existing_root(self) -> None:
        rows = json.loads(Path(CASES).read_text())
        first, next_root = (base64.b64decode(row['der']) for row in rows[:2])
        with tempfile.TemporaryDirectory() as directory:
            roots = Path(directory)
            existing = TR.add(roots, first)
            for i in range(TR.MAX_DEVICE_ROOTS - 1):
                (roots / f'{i}.der').write_bytes(first)
            self.assertEqual(TR.add(roots, first)['sha256'], existing['sha256'])
            with self.assertRaisesRegex(ValueError, f'already has {TR.MAX_DEVICE_ROOTS}'):
                TR.add(roots, next_root)

    def test_seeded_store_is_filed_and_an_old_kit_row_is_stale(self):
        import sqlite3
        import tempfile
        rows = {r['name']: base64.b64decode(r['der']) for r in json.load(open(CASES))}
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)   # the pr_check's temp scan fails on leftovers
        roots, home = os.path.join(d, 'roots'), os.path.join(d, 'home')
        TR.add(roots, rows['mkcert-root'])
        self.assertEqual(TR.filed(home, rows['mkcert-root']), 'no')
        seed(home, roots)
        self.assertEqual(TR.filed(home, rows['mkcert-root']), 'yes')
        self.assertEqual(TR.filed(home, rows['corporate-root']), 'no')
        db = sqlite3.connect(os.path.join(home, TR.STORE_REL))
        db.execute('UPDATE tsettings SET subj=?', (b'filed by an older kit',))
        db.commit()
        db.close()
        self.assertEqual(TR.filed(home, rows['mkcert-root']), 'stale')

    def test_a_store_without_the_guest_users_row_is_not_filed(self) -> None:
        """D355: trustd asks as the guest's user (501); a store with rows for other users only (kits before #3219) trusts nothing"""
        import sqlite3
        rows = {r['name']: base64.b64decode(r['der']) for r in json.load(open(CASES))}
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        roots, home = os.path.join(d, 'roots'), os.path.join(d, 'home')
        TR.add(roots, rows['mkcert-root'])
        seed(home, roots)
        self.assertEqual(TR.filed(home, rows['mkcert-root']), 'yes')
        db = sqlite3.connect(os.path.join(home, TR.STORE_REL))
        db.execute('DELETE FROM tsettings WHERE uuid=?', (TR.user_uuid(501),))
        db.commit()
        db.close()
        self.assertEqual(TR.filed(home, rows['mkcert-root']), 'no')

    def test_a_link_fifo_or_swapped_folder_at_the_store_is_not_read(self) -> None:
        import sqlite3
        import threading
        rows = {r['name']: base64.b64decode(r['der']) for r in json.load(open(CASES))}
        for what in ('link to a filed store', 'fifo', 'swapped folder'):
            with self.subTest(what=what):
                d = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, d, ignore_errors=True)
                roots, home, host = (os.path.join(d, n) for n in ('roots', 'launch/r/20261213T000000Z-abcd/p/Users/runner', 'host'))
                TR.add(roots, rows['mkcert-root'])
                seed(host, roots)   # a filed store outside the device home
                store = os.path.join(home, TR.STORE_REL)
                os.makedirs(os.path.dirname(store))
                if what == 'fifo':
                    os.mkfifo(store)
                elif what == 'swapped folder':   # trustd's folder made a link after the check
                    os.rmdir(os.path.dirname(store))
                    os.symlink(os.path.dirname(os.path.join(host, TR.STORE_REL)), os.path.dirname(store))
                else:
                    os.symlink(os.path.join(host, TR.STORE_REL), store)
                sqlite3.connect(os.path.join(host, TR.STORE_REL)).close()
                with unittest.mock.patch.object(TR, 'device_store', lambda h: Path(os.path.abspath(h)) / TR.STORE_REL):
                    box: list[str | None] = []
                    t = threading.Thread(target=lambda box=box, home=home: box.append(TR.filed(home, rows['mkcert-root'])), daemon=True)
                    t.start()
                    t.join(10)
                self.assertEqual(box, [None], 'a refused store is unreadable, never the host file and never a wait')

    def test_a_store_the_device_made_into_a_view_is_refused_within_the_deadline(self) -> None:
        import sqlite3
        import threading
        import time
        rows = {r['name']: base64.b64decode(r['der']) for r in json.load(open(CASES))}
        stores = {
            'endless view': "CREATE VIEW tsettings AS WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) "
                            "SELECT x AS sha256, x AS subj FROM c",
            'trigger': "CREATE TABLE tsettings(sha256 BLOB, subj BLOB); CREATE TABLE log(x); "
                       "CREATE TRIGGER t AFTER INSERT ON log BEGIN SELECT 1; END",
        }
        for what, sql in stores.items():
            with self.subTest(what=what):
                d = tempfile.mkdtemp()
                self.addCleanup(shutil.rmtree, d, ignore_errors=True)
                home = os.path.join(d, 'launch/r/20261213T000000Z-abcd/p/Users/runner')
                store = os.path.join(home, TR.STORE_REL)
                os.makedirs(os.path.dirname(store))
                db = sqlite3.connect(store)
                db.executescript(sql)
                db.close()
                box: list[str | None] = []
                t0 = time.monotonic()
                t = threading.Thread(target=lambda box=box, home=home: box.append(TR.filed(home, rows['mkcert-root'])), daemon=True)
                t.start()
                t.join(TR.TRUST_QUERY_S + 3)
                self.assertEqual(box, [None], 'the device-made store ran past the deadline or was answered')
                self.assertLess(time.monotonic() - t0, TR.TRUST_QUERY_S + 3)

    def store_home(self) -> tuple[str, dict[str, bytes]]:
        rows = {r['name']: base64.b64decode(r['der']) for r in json.load(open(CASES))}
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        roots, home = os.path.join(d, 'roots'), os.path.join(d, 'launch/r/20261213T000000Z-abcd/p/Users/runner')
        TR.add(roots, rows['mkcert-root'])
        seed(home, roots)
        return home, rows

    def test_a_subject_of_another_type_is_stale(self) -> None:
        import sqlite3
        home, rows = self.store_home()
        store = os.path.join(home, TR.STORE_REL)
        for subj in (None, 'text', 7, 1 << 40):
            with self.subTest(subj=subj):
                os.unlink(store)
                db = sqlite3.connect(store)   # the device's own schema: subj of any type
                try:
                    db.execute('CREATE TABLE tsettings(sha256 BLOB, subj, uuid BLOB)')   # filed asks for the guest user's row
                    db.execute('INSERT INTO tsettings VALUES (?, ?, ?)', (hashlib.sha256(rows['mkcert-root']).digest(), subj, TR.user_uuid(501)))
                    db.commit()
                finally:
                    db.close()
                self.assertEqual(TR.filed(home, rows['mkcert-root']), 'stale')

    def test_a_root_only_in_the_live_write_ahead_log_is_filed(self) -> None:
        """the device's trustd keeps its store in WAL mode: a root it filed after the last checkpoint is only in -wal"""
        import sqlite3
        home, rows = self.store_home()
        store = os.path.join(home, TR.STORE_REL)
        db = sqlite3.connect(store)
        (subj,) = db.execute('SELECT subj FROM tsettings').fetchone()
        self.assertEqual(db.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))
        db.execute('UPDATE tsettings SET subj=?', (b'filed by an older kit',))
        db.commit()
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        db.execute('PRAGMA wal_autocheckpoint=0')
        db.execute('UPDATE tsettings SET subj=?', (subj,))
        db.commit()   # the writer stays open: no checkpoint, the main file still has the old row
        try:
            self.assertGreater(os.path.getsize(store + '-wal'), 0)
            self.assertEqual(TR.filed(home, rows['mkcert-root']), 'yes')
        finally:
            db.close()

    def test_unmeasured_string_types_are_named(self):
        rows = {r['name']: base64.b64decode(r['der']) for r in json.load(open(CASES))}
        self.assertEqual(TR.unmeasured_types(rows['corporate-root']), [])
        self.assertEqual(TR.unmeasured_types(rows['ad-cs-root']), [])
        t61 = rows['printable-mixed-case'].replace(b'\x13\x12Lab5 r17 Test Root', b'\x14\x12Lab5 r17 Test Root')
        self.assertEqual(TR.unmeasured_types(t61), ['T61String'])



class DeviceRoots(unittest.TestCase):
    def test_named_devices_do_not_inherit_solo_or_each_others_roots(self):
        with tempfile.TemporaryDirectory() as directory:
            with open(CASES) as cases:
                der = base64.b64decode(json.load(cases)[0]['der'])
            solo = TR.device_roots(directory)
            first = TR.device_roots(directory, 'first')
            second = TR.device_roots(directory, 'second')
            TR.add(solo, der)
            self.assertEqual(TR.listing(first), [])
            TR.add(first, der)
            self.assertEqual(TR.listing(second), [])
            self.assertEqual(len(TR.listing(first)), 1)

    def test_device_roots_and_live_database_refuse_symlinks_outside_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            outside = Path(directory) / 'outside'
            outside.mkdir()
            roots = TR.device_roots(directory, 'first')
            roots.parent.mkdir(parents=True)
            roots.symlink_to(outside)
            with self.assertRaises(ValueError):
                TR.device_roots(directory, 'first')
            home = Path(directory) / 'home'
            home.mkdir()
            (home / 'private').symlink_to(outside)
            with self.assertRaises(ValueError):
                TR.device_store(home)


if __name__ == '__main__':
    unittest.main()
