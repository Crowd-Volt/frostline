"""tooling lane (TOOLING-GAP-AUDIT rows 12 and 15): `frostline gc` (plan, pins, safe removal), the disk floor and the host
tools in `frostline doctor`.
Run: python3 -m unittest canon/stack/tools/tests/test_gc.py"""
import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar
from unittest import mock

from _run_gc import run_gc
from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-gc-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_gc as GC  # noqa: E402
import frostline_human as H  # noqa: E402
from _names import STATE_RUN_DIR

BASELINE = '20261031T113315Z-9c74'


class Box(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.runs, self.lr = self.root / 'runs', self.root / STATE_RUN_DIR / 'r'
        self.now = time.time()
        self.mk(self.runs / 'agent-old1', 200)
        self.mk(self.runs / 'agent-old2', 190)
        self.mk(self.runs / 'agent-live', 180)
        self.mk(self.runs / 'agent-pinfile', 170, pin=True)
        self.mk(self.runs / 'agent-recent', 2)
        self.mk(self.lr / BASELINE, 400)
        self.mk(self.lr / '20261110T000000Z-aaaa', 150)
        self.mk(self.lr / '20261117T000000Z-bbbb', 1)

    def tearDown(self):
        self.tmp.cleanup()

    def mk(self, d, age_h, pin=False):
        d.mkdir(parents=True)
        (d / 'stderr.log').write_bytes(b'x' * 8192)
        if pin:
            (d / 'PINNED').write_text('keep: evidence for the report\n')
        t = self.now - age_h * 3600
        for x in list(d.iterdir()) + [d]:
            os.utime(x, (t, t))

    def plan(self, **k):
        return GC.plan(self.runs, self.lr, [str(self.runs / 'agent-live')], GC.pins(self.root, {}), k.get('older', 72), k.get('keep', 0), self.now)


class Plan(Box):
    def test_what_can_go(self):
        pl = self.plan()
        self.assertEqual(sorted(x['name'] for x in pl['remove']), ['20261110T000000Z-aaaa', 'agent-old1', 'agent-old2'])
        self.assertTrue(all(x['bytes'] > 0 for x in pl['remove']))   # bytes on disk: a compressing file system stores 8 KB of x in one block
        self.assertEqual(sorted(Path(p).name for p in pl['kept']['pinned']), [BASELINE, 'agent-pinfile'])
        self.assertEqual([Path(p).name for p in pl['kept']['in_use']], ['agent-live'])
        self.assertEqual(pl['kept']['recent'], 2)

    def test_the_baseline_run_is_never_a_candidate(self):
        for older, keep in ((0, 0), (1, 0), (72, 0)):
            self.assertNotIn(BASELINE, [x['name'] for x in self.plan(older=older, keep=keep)['remove']])
        self.assertIn(BASELINE, GC.ALWAYS_PINNED)

    def test_keep_newest_and_pins_from_file_and_env(self):
        self.assertEqual([x['name'] for x in self.plan(keep=2)['remove'] if x['kind'] == 'run'], ['agent-old1'])   # recent and old2 stay; pinned and live do not count
        (self.root / 'gc-pins.json').write_text(json.dumps(['agent-old1']))
        names = GC.pins(self.root, {'FROSTLINE_GC_PIN': 'agent-old2, x'})
        self.assertTrue({'agent-old1', 'agent-old2', 'x', BASELINE} <= names)
        pl = GC.plan(self.runs, self.lr, [], names, 72, 0, self.now)
        self.assertEqual([x['name'] for x in pl['remove'] if x['kind'] == 'run'], ['agent-live'])


    def test_a_record_still_being_written_stays(self):
        (self.runs / 'agent-old1' / 'stderr.log').write_bytes(b'still growing')   # the folder is 200 h old, its log is not
        self.assertNotIn('agent-old1', [x['name'] for x in self.plan(older=0)['remove']])
        self.assertEqual(self.plan(older=0)['kept']['recent'], 1)   # --older-than 0 means 15 minutes: only the record just written


class PinsFile(Box):
    """A gc-pins.json that cannot be read may name the very run that would go: nothing is removed, and the file is named."""

    UNREADABLE = {   # the file, and what is said of it
        'cut off': (b'["agent-old1", "agent-', 'Unterminated string'), 'empty': (b'', 'Expecting value'), 'no text': (b'["agent-\xff"]', "can't decode"),
        'null': (b'null', 'it is no list of run names'), 'one name': (b'"agent-old1"', 'it is no list of run names'),
        'another key': (b'{"pin": ["agent-old1"]}', 'it has no list under "pins"'),
        'one name under the key': (b'{"pins": "agent-old1"}', 'it is no list of run names'),
        'no names': (b'[{"name": "agent-old1"}]', '{"name": "agent-old1"} is no run name'), 'yes': (b'[true]', 'true is no run name'),
        'brackets without end': (b'[' * 200_000, 'maximum recursion depth exceeded')}

    def setUp(self) -> None:
        super().setUp()
        self.file = self.root / 'gc-pins.json'
        for name, value in (('RUNS', self.runs), ('R', self.root), ('stored_sessions', lambda *_: {})):
            self.enterContext(mock.patch.object(F, name, value))

    def nothing_goes(self, why: str) -> None:
        records = sorted(x for x in self.root.rglob('*') if x.name != GC.AUTO_STAMP)
        for words in (['gc'], ['gc', '--yes', '--keep', '0'], ['gc', '--yes', '--free-to', '100000']):
            with mock.patch.object(GC, 'unused_caches') as caches, self.assertRaises(F.Fail) as refused:
                run_gc(F.parser().parse_args(words))
            caches.assert_not_called()   # it removes them
            self.assertEqual(refused.exception.kind, 'error')
            self.assertIn(f'{self.file} names the runs to keep and cannot be read ({why}', refused.exception.message)
            self.assertIn(str(self.file), refused.exception.extra['hint'])
            self.assertEqual(refused.exception.extra['unreadable'], self.file.name)
        auto = F.auto_gc(force=True)
        self.assertFalse(auto['ran'])
        self.assertIn(str(self.file), auto['error'])
        why, way = F._way_out(1.0, 10.0)
        self.assertIn(str(self.file), why)
        self.assertIn(str(self.file), way.said()['hint'])
        self.assertEqual(sorted(x for x in self.root.rglob('*') if x.name != GC.AUTO_STAMP), records)

    def test_nothing_goes_while_it_cannot_be_read(self) -> None:
        for name, (text, why) in self.UNREADABLE.items():
            with self.subTest(name):
                self.file.write_bytes(text)
                self.nothing_goes('' if name in ('cut off', 'no text') else why)
                with self.assertRaisesRegex(GC.PinsUnreadable, re.escape(why)):
                    GC.pins(self.root, {})

    def test_a_folder_or_a_link_to_nothing_is_no_missing_file(self) -> None:
        self.file.mkdir()
        self.nothing_goes('Is a directory')
        self.file.rmdir()
        self.file.symlink_to(self.root / 'on-a-disk-that-is-away.json')
        self.nothing_goes('No such file')

    def test_a_pipe_or_a_device_in_its_place_holds_nobody_up(self) -> None:
        os.mkfifo(self.file)
        self.nothing_goes('it is no plain file')
        self.file.unlink()
        self.file.symlink_to('/dev/zero')
        self.nothing_goes('it is no plain file')

    def test_doctor_says_it_before_the_disk_is_full(self) -> None:
        import frostline_hostcheck as HC

        def said() -> list[dict[str, Any]]:
            with mock.patch.object(HC.subprocess, 'run', lambda *a, **k: mock.Mock(returncode=0, stdout='', stderr='')), \
                    mock.patch.object(HC, '_runtimes', side_effect=EOFError), contextlib.suppress(EOFError):   # the rows up to the runtime's
                with mock.patch.object(HC, '_check', lambda *a: rows.append(a) or {}):
                    HC.run(SimpleNamespace(state=self.root, installed=False, cache=self.root, stack=self.root))
            return [r for r in rows if r[0] == 'kept runs']

        for text, there in ((None, 0), ('[]', 0), ('["agent-old1"', 1)):
            rows: list[Any] = []
            if text:
                self.file.write_text(text)
            self.assertEqual(len(said()), there, text)
        name, status, saw, fix = said()[0]
        self.assertEqual(status, 'warn')
        self.assertIn(f'{self.file} names the runs to keep and cannot be read', saw)
        self.assertIn(f'write {self.file} as a list', fix)

    def test_a_launch_does_not_try_again_at_once(self) -> None:
        self.file.write_text('["agent-old1"')
        self.assertFalse(F.auto_gc()['ran'])
        stamp = json.loads((self.root / GC.AUTO_STAMP).read_text())
        self.assertLess(abs(stamp['t'] - time.time()), 60)
        self.assertIn(str(self.file), stamp['last']['error'])
        self.assertFalse(stamp['more'], 'the core would try again a minute later')
        self.file.write_text('[]')
        self.assertTrue(F.auto_gc()['ran'], 'the file is mended: a launch on a full disk gets its records back')
        self.assertFalse(F.auto_gc()['ran'], 'the usual wait')

    def test_a_run_is_named_by_its_folder_too(self) -> None:
        for said in (str(self.runs / 'agent-old1'), 'runs/agent-old1', 'agent-old1/', ' agent-old1 '):
            self.file.write_text(json.dumps([said]))
            self.assertEqual(GC.pins(self.root, {}), {BASELINE, 'agent-old1'}, said)
            self.assertEqual(GC.pins(self.root / 'none', {'FROSTLINE_GC_PIN': f'x,{said}'}), {BASELINE, 'agent-old1', 'x'}, said)
        out = run_gc(F.parser().parse_args(['gc', '--yes', '--keep', '0']))
        self.assertEqual((out['removed'], (self.runs / 'agent-old1').is_dir()), (3, True))

    def test_no_file_and_an_empty_list_pin_nothing(self) -> None:
        for text in (None, '[]', '{"pins": []}', '{}', '{"pins": null}'):
            if text is not None:
                self.file.write_text(text)
            self.assertEqual(GC.pins(self.root, {}), {BASELINE})
        self.file.write_text('{"pins": ["agent-old1"]}')
        self.assertEqual(GC.pins(self.root, {}), {BASELINE, 'agent-old1'})
        self.file.write_text('["agent-old1", 20261110]')   # a name without its quotes: 0.2.0 read it, too
        self.assertEqual(GC.pins(self.root, {}), {BASELINE, 'agent-old1', '20261110'})
        out = run_gc(F.parser().parse_args(['gc', '--yes', '--keep', '0']))
        self.assertEqual((out['removed'], (self.runs / 'agent-old1').is_dir()), (3, True))


class Remove(Box):
    def test_removes_exactly_the_plan_and_rechecks(self):
        names = GC.pins(self.root, {})
        pl = self.plan()
        (self.runs / 'agent-old2' / 'KEEP').write_text('pinned after the plan was made\n')
        outside = self.root / 'elsewhere'
        outside.mkdir()
        (self.runs / 'link').symlink_to(outside)
        items = pl['remove'] + [{'kind': 'run', 'path': str(self.runs / 'link')}, {'kind': 'run', 'path': str(outside)},
                                {'kind': 'launch', 'path': str(self.lr / BASELINE)}, {'kind': 'run', 'path': str(self.runs / 'agent-live')},
                                {'kind': 'run', 'path': str(self.runs / '..' / STATE_RUN_DIR)}]
        done, refused = GC.remove(items, self.runs, self.lr, names, [str(self.runs / 'agent-live')])
        self.assertEqual(sorted(x['name'] for x in done), ['20261110T000000Z-aaaa', 'agent-old1'])
        self.assertEqual(len(refused), 6)
        for keep in (self.runs / 'agent-old2', self.runs / 'agent-live', self.lr / BASELINE, outside, self.root / STATE_RUN_DIR, self.runs / 'agent-recent'):
            self.assertTrue(keep.is_dir(), keep)
        self.assertFalse((self.runs / 'agent-old1').exists())

    def test_gc_by_hand_lists_the_kept_icons_of_settings_and_takes_them(self) -> None:
        """the way out when a kept icon is wrong: used today or not"""
        kept = F.CFG.protected / 'icon-sets/abc'
        self.assertTrue(kept.is_relative_to(os.environ['FROSTLINE_STATE']))
        kept.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, kept.parent, ignore_errors=True)
        (kept / 'complete.json').write_text('{}')
        (kept.parent / '.lock').touch()
        with mock.patch.object(F, 'RUNS', self.runs), mock.patch.object(F, 'R', self.root), \
                mock.patch.object(F, 'stored_sessions', lambda *_: {}):
            listed = run_gc(F.parser().parse_args(['gc']))
            self.assertEqual(listed['icon_sets']['sets'], ['abc'])
            self.assertTrue(kept.is_dir())
            self.assertIn('kept icons of Settings: 1 can go', '\n'.join(H.r_gc(F.UIO, listed, None)))
            self.assertEqual(run_gc(F.parser().parse_args(['gc', '--yes']))['icon_sets']['sets'], ['abc'])
            self.assertFalse(kept.exists())
            self.assertNotIn('icon_sets', run_gc(F.parser().parse_args(['gc'])))

    def test_cmd_gc_dry_run_by_default_then_yes(self):
        p = F.parser()
        sess = {'@solo': {'run': str(self.runs / 'agent-live'), 'app_run': str(self.lr / '20261117T000000Z-bbbb')}}
        with mock.patch.object(F, 'RUNS', self.runs), mock.patch.object(F, 'R', self.root), \
                mock.patch.object(F, 'stored_sessions', lambda *_: sess):
            o = run_gc(p.parse_args(['gc', '--keep', '0']))
            self.assertEqual((o['dry_run'], o['count']), (True, 3))
            self.assertTrue((self.runs / 'agent-old1').is_dir())
            self.assertEqual(o['next'].said()['next'], 'frostline gc --keep 0 --yes')
            self.assertIn(BASELINE, o['kept']['pinned_names'])
            self.assertIn('floor_gb', o)
            o = run_gc(p.parse_args(['gc', '--dry-run', '--keep', '0']))
            self.assertTrue(o['dry_run'])
            o = run_gc(p.parse_args(['gc', '--yes', '--keep', '0']))
            self.assertEqual((o['dry_run'], o['removed'], o['refused']), (False, 3, []))
            self.assertFalse((self.runs / 'agent-old1').exists())
            self.assertTrue((self.lr / BASELINE).is_dir())
            self.assertTrue((self.runs / 'agent-pinfile').is_dir())

    def test_cmd_gc_counts_a_private_devices_runs_and_does_not_name_them(self) -> None:
        words = self.root / 'private' / 'devices'
        words.mkdir(parents=True)
        (words / 'hush-1.json').write_text('{}')   # the word itself is the core's (canon/go/private)
        gone, live, pinned = (f'agent-2026110{n}T080000-000000001-hush-1' for n in (1, 2, 3))
        self.mk(self.runs / gone, 210)
        self.mk(self.runs / live, 205)
        self.mk(self.runs / pinned, 207, pin=True)
        sess = {'hush-1': {'run': str(self.runs / live)}}
        p = F.parser()
        take = str(self.lr / gone / 'native' / 'take-1')   # what a killed take left: the run's name is in the middle of its path
        orphans = {'count': 1, 'bytes': 0, 'gb': 0.0, 'folders': [{'path': take, 'bytes': 0}], 'rule': 'r'}
        with mock.patch.object(F, 'RUNS', self.runs), mock.patch.object(F, 'R', self.root), \
                mock.patch.object(F, 'native_raw_orphans', lambda **_: orphans), mock.patch.object(F, 'stored_sessions', lambda *_: sess):
            for argv, count in ((['gc', '--keep', '0'], 'count'), (['gc', '--yes', '--keep', '0'], 'removed')):
                o = run_gc(p.parse_args(argv))
                self.assertNotIn('hush', json.dumps(ERR.settled(o)))
                self.assertEqual(o[count], 5)   # its ended run too: 'agent-live' is nobody's here
                self.assertEqual([x['path'] for x in o['candidates']].count('a run of a private device'), 1)
                self.assertIn('a run of a private device', o['kept']['in_use'])
                self.assertIn('a run of a private device', o['kept']['pinned'])
                self.assertEqual(o['native_raw']['folders'][0]['path'], 'a run of a private device')
            self.assertEqual([(self.runs / n).is_dir() for n in (gone, live, pinned)], [False, True, True])
            key = self.root / 'key'
            key.write_text('k' * 43)
            key.chmod(0o600)
            (words / 'hush-1.json').write_text(json.dumps({'id': 'w1', 'sum': hashlib.sha256(b'k' * 43).hexdigest()}))
            with mock.patch.object(F, 'DEVICE', 'hush-1'):   # no core let this command through to it: its key does, and not its name
                for held, named in (('', False), (str(key), True)):
                    with mock.patch.dict(os.environ, {'FROSTLINE_DEVICE_KEY': held}):
                        self.assertEqual(str(self.runs / live) in run_gc(p.parse_args(['gc', '--keep', '0']))['kept']['in_use'], named)


class Doctor(unittest.TestCase):
    def test_floor(self):
        self.assertEqual(GC.floor_check(59, 50)[0], 'ok')
        st, saw, fix = GC.floor_check(52.4, 50)
        self.assertEqual(st, 'warn')
        self.assertIn('2.4 GB of room', saw)
        st, saw, fix = GC.floor_check(41, 50)
        self.assertEqual((st, saw), ('fail', '41 GB free; launches refuse below 50 GB'))
        self.assertTrue(fix.startswith('frostline gc --free-to 52   (it lists'), fix)

    def test_host_tools_and_one_install_line(self):
        rows = GC.host_tools(have=lambda how: None if how[1] in ('ffmpeg', 'ffprobe', 'zstd', 'PIL') else '/usr/bin/x')
        self.assertEqual([r['tool'] for r in rows if not r['present']], ['ffmpeg', 'ffprobe', 'zstd', 'Pillow (python3-pil)'])
        self.assertEqual(GC.install_line(rows), 'sudo apt-get update && sudo apt-get install -y ffmpeg zstd python3-pil')
        self.assertIsNone(GC.install_line(GC.host_tools(have=lambda how: 'x')))
        for r in rows:
            self.assertTrue(r['needed_by'] and r['install'].startswith('sudo apt-get install -y '))

    def test_a_lib_row_needs_every_library_it_names(self) -> None:
        # SEC-3478 F7: a host with LLVM 19 but no libdrm is not ready for the kit's lavapipe
        how = next(h for _, h, _, _ in GC.HOST_TOOLS if h[0] == 'lib')
        self.assertEqual(how[1:], ('libLLVM.so.19.1', 'libdrm.so.2'))
        have = {'/usr/lib/aarch64-linux-gnu/libLLVM.so.19.1', '/usr/lib/libdrm.so.2'}
        with mock.patch.object(GC.os.path, 'exists', lambda p: p in have):
            self.assertEqual(GC._have(how), '/usr/lib/aarch64-linux-gnu/libLLVM.so.19.1')
        with mock.patch.object(GC.os.path, 'exists', lambda p: p in have - {'/usr/lib/libdrm.so.2'}):
            self.assertIsNone(GC._have(how))
        rows = GC.host_tools(have=lambda h: None if h is how else '/usr/bin/x')
        self.assertEqual(GC.install_line(rows), 'sudo apt-get update && sudo apt-get install -y libllvm19 libdrm2')

    def test_hostcheck_carries_both(self):
        import frostline_hostcheck as HC
        with mock.patch.object(HC.subprocess, 'run', lambda *a, **k: mock.Mock(returncode=0, stdout='', stderr='')):
            r = HC.run(F.CFG, lambda: None)
        names = [c['name'] for c in r['checks']]
        self.assertIn('disk floor', names)
        self.assertIn('host tools', names)
        self.assertEqual(len(r['host_tools']), len(GC.HOST_TOOLS))


class UnusedViews(unittest.TestCase):
    """the store's answer holds shared caches and views; people read which is which"""

    answer: ClassVar[dict[str, object]] = {
        "count": 3,
        "gb": 5.4,
        "accounts": [
            {
                "removed": ["c" * 64],
                "views": {"removed": ["a" * 64, "b" * 64], "bytes": 2.1e9},
            },
            {"removed": []},
        ],
    }

    def test_the_words_of_a_command(self) -> None:
        self.assertEqual(
            GC.unused_words(self.answer), "1 shared cache and 2 views no kit uses"
        )
        self.assertEqual(
            GC.unused_words({"count": 2, "accounts": [{"removed": ["c", "d"]}]}),
            "2 shared caches no kit uses",
        )
        one = {"count": 1, "accounts": [{"views": {"removed": ["a"], "bytes": 1}}]}
        self.assertEqual(GC.unused_words(one), "1 view no kit uses")

    def lines(self, caches: dict[str, object], dry_run: bool = True) -> list[str]:
        import frostline_human as H

        ui = types.SimpleNamespace(mark=str, c=lambda _colour, text: text)
        return H.r_gc(ui, {"dry_run": dry_run, "shared_caches": caches}, None)

    def test_the_list_names_each_view_and_the_size(self) -> None:
        said = self.lines(self.answer)
        self.assertIn(
            "shared caches no installed kit or device uses: 1 can go, 3.30 GB", said
        )
        self.assertIn(
            f"views no installed kit or device uses: 2 can go, 2.10 GB  {'a' * 12}, {'b' * 12}",
            said,
        )
        self.assertIn(
            f"views no installed kit or device uses: 2 removed, 2.10 GB  {'a' * 12}, {'b' * 12}",
            self.lines(self.answer, dry_run=False),
        )
        without = self.lines({"count": 0, "gb": 0.0, "accounts": []})
        self.assertFalse([line for line in without if line.startswith("views")])


if __name__ == '__main__':
    unittest.main()
