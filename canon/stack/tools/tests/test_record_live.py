"""lab 5 r6 (plan part C): the recorder never leaves a caller with a silent, empty take. Both recorders keep the frame on
the screen at the start, publish DIR/live.json while they run, say `still` when nothing moved, and can start their clock
at the first new frame (--start-on-motion). The native recorder runs against a fake DisplayHost that honours the switch
file the way genuine_ca_output.m does (frames only while something is presented)."""
import json
import re
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import frostline_record as REC  # noqa: E402
from test_record import FakeCompositor, W, H, N  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


def run_in_thread(rec):
    box = {}

    def go():
        try:
            box['summ'] = rec.run()
        except Exception as e:   # noqa: BLE001 (the test asserts on it)
            box['error'] = e
    t = threading.Thread(target=go)
    t.start()
    return t, box


class ProgressTest(unittest.TestCase):
    def test_only_a_tree_change_during_the_frame_gap_is_reported(self):
        messages = []
        tree_changed = mock.Mock(return_value=False)
        with tempfile.TemporaryDirectory() as out, mock.patch.object(threading.Thread, 'start'):
            live = REC.Live(out, 20, ts_n=6, progress=messages.append, tree_changed=tree_changed)
            live.update('waiting-for-motion', 1, age_ns=1_400_000_000, elapsed_s=0)
            live._publish(live.latest)
            tree_changed.assert_not_called()
            live.update('recording', 1, age_ns=1_400_000_000, elapsed_s=1.25)
            live._publish(live.latest)
            self.assertIsNone(live.frame_gap)
            tree_changed.return_value = True
            live._publish(live.latest)
            self.assertEqual(live.frame_gap, {'state': 'tree-changed-without-frames', 'app_s': 1.25, 'wall_s': 7.5})
            self.assertIn('no new frame for 1.2 app s while the tree changed', messages[-1])
            tree_changed.assert_called_with(live.latest['updated_unix'] - 7.5, live.latest['updated_unix'])
            live.update('recording', 2, age_ns=100_000_000, elapsed_s=2)
            live._publish(live.latest)
            self.assertNotIn('frame_progress', json.loads((Path(out) / 'live.json').read_text()))
            self.assertEqual(live.frame_gap['app_s'], 1.25)


class OneXTest(unittest.TestCase):
    def test_still_screen_keeps_one_frame_and_says_still(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / 'frames', Path(d) / 'out'
            fr.mkdir()
            FakeCompositor(fr, 0, 0.01)   # header and framebuffer only: nothing is ever presented
            lines = []
            s = REC.Recorder(fr, out, 0.5, progress=lines.append).run()
            self.assertEqual((s['frames'], s['changed_frames'], s['still']), (1, 0, True))
            self.assertTrue((out / 'frames' / '000000.png').exists())
            live = json.loads((out / 'live.json').read_text())
            self.assertEqual((live['state'], live['frames_written'], live['still']), ('done', 1, True))
            self.assertTrue(any(l.startswith('frostline record: recording') for l in lines), lines)
            self.assertIn('never changed in 0.5 app s', REC.still_message(0.5, 1, 1))
            self.assertIn('(8 s wall at time scale 16)', REC.still_message(0.5, 16, 1))

    def test_start_on_motion_starts_the_clock_at_the_first_new_frame(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / 'frames', Path(d) / 'out'
            fr.mkdir()
            rec = REC.Recorder(fr, out, 0.6, start_on_motion=True, motion_timeout=5.0)
            # the compositor presents the next frame once the recorder has taken this one: what is asserted is what the recorder
            # does with each present, not that its thread gets CPU within 10 ms on a loaded box (29 != 30, open-source lane #938)
            comp = FakeCompositor(fr, 30, 1 / 100.0, taken=lambda: rec.rows[-1]['count'] if rec.rows else 0)
            t, box = run_in_thread(rec)

            def state() -> str | None:
                try:
                    return json.loads((out / 'live.json').read_text())['state']
                except (OSError, ValueError):
                    return None
            while state() != 'waiting-for-motion' and t.is_alive():
                time.sleep(0.005)
            # counted from the recorder's own wait: from the thread's start, a loaded box read 333 ms of the 500 (12-04)
            time.sleep(0.5)   # longer than a take without --start-on-motion would leave for the motion
            self.assertEqual(state(), 'waiting-for-motion')
            comp.start()
            comp.join()
            t.join(10)
            s = box['summ']
            rows = json.loads((out / 'frames.json').read_text())['frames']
            self.assertTrue(rows[0].get('before_start'))
            self.assertEqual(rows[0]['t_ms'], 0.0)
            self.assertAlmostEqual(rows[1]['t_ms'], 1000.0 / 60, delta=0.01)   # the still frame is shown for one period
            self.assertEqual(s['changed_frames'], 30)
            self.assertFalse(s['still'])
            self.assertTrue(s['start']['motion_seen'])
            self.assertGreater(s['start']['waited_ms'], 400)
            self.assertGreater(s['seconds'], 0.5)   # the 0.6 s clock ran from the motion, not from the call

    def test_start_on_motion_gives_up_after_the_motion_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / 'frames', Path(d) / 'out'
            fr.mkdir()
            FakeCompositor(fr, 0, 0.01)
            s = REC.Recorder(fr, out, 30.0, start_on_motion=True, motion_timeout=0.4).run()
            self.assertEqual((s['frames'], s['still'], s['start']['motion_seen']), (1, True, False))
            self.assertEqual(s['start']['waited_ms'], 400.0)   # it ended by the motion timeout, not by the take's 30 s


def stop_once_it_saw_presents(rec: REC.NativeRecorder, spread_s: float) -> None:
    """end REC's take once its own looks at the present counter have seen it move over SPREAD_S: what the take then answers
    depends on what the recorder saw, not on how many looks and presents a loaded box fits into a fixed take. A look is
    timed as the take's loop times it, at the top of its turn (its `now`, read just before _idx_frames), not when the look
    ran: a stalled stat in between made the last look late, and 0.5 s here was under the take's own 0.3 s (12-11)"""
    present, idx, seen, turn = rec._present, rec._idx_frames, [], [None]

    def counted() -> int:
        turn[0] = time.monotonic()
        return idx()

    def looked() -> tuple[int | None, int | None]:
        count, at = present()
        if not seen or count != seen[-1][0]:
            seen.append((count, time.monotonic() if turn[0] is None else turn[0]))
            if len(seen) > 2 and seen[-1][1] - seen[1][1] >= spread_s:
                rec.stop = True
        return count, at
    rec._idx_frames, rec._present = counted, looked


class FakeDisplayHost(threading.Thread):
    """presents FRAMES frames after DELAY s; while the switch file exists every presented frame goes to the take's
    native-rec.raw/.idx (the switch names the directory as the device sees it: /Volumes/SystemRoot + host path)"""
    S = 3   # native scale
    take: threading.Event | None = None
    frames_left = True
    spacing_ns = None   # set: present times are this far apart from the first, whatever the host's own pace was
    first_ns = None

    def __init__(self, fr, frames, delay, recorder=True):
        super().__init__(daemon=True)
        self.fr, self.frames, self.delay, self.recorder = Path(fr), frames, delay, recorder
        (self.fr / 'display.present').write_bytes(b'\0' * 4096)
        self.count = 7
        self._header(123456789)

    def _header(self, ns):
        b = struct.pack('<IIQQQddIIII', REC.MAGIC, 1, 0, self.count, ns, 0.0, 0.0, W, H, self.S, 0)
        with open(self.fr / 'display.present', 'r+b') as f:
            f.write(b)

    raw = idx = None

    def hold_for(self, rec: REC.NativeRecorder) -> None:
        """count `delay` from when REC's take has started, not from start(): its clock is running and it has taken the screen at
        the start (a present before that is the screen at the start, and one during the first-frame render drops that frame).
        However long the recorder takes to get there, the motion comes at least `delay` into the take."""
        take = self.take = threading.Event()
        keep_first = rec._keep_first

        def kept(first: tuple[bytes, int, int, int]) -> None:
            keep_first(first)
            take.set()
        rec._keep_first = kept

    def run(self) -> None:
        take = self.take
        if take and not take.wait(60):
            return   # the take never started: the test fails on what the recorder says
        time.sleep(self.delay)
        for _ in range(self.frames):
            if not self.frames_left:
                break
            try:
                self.present_one()
            except FileNotFoundError:
                break   # the test ended its take early and removed the folder
            time.sleep(0.01)
        self.close()

    def present_one(self) -> None:
        w, h = W * self.S, H * self.S
        self.count += 1
        ns = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
        if self.spacing_ns:
            self.first_ns = self.first_ns or ns
            ns = self.first_ns + (self.count - 8) * self.spacing_ns
        self._header(ns)
        sw = self.fr / REC.NATIVE_SWITCH
        if self.recorder and sw.exists():
            if self.raw is None:
                host = Path(sw.read_text().split()[1][len('/Volumes/SystemRoot'):])
                self.raw, self.idx = open(host / REC.NATIVE_RAW, 'wb'), open(host / REC.NATIVE_IDX, 'w')
                self.idx.write('native-rec v1 w=%d h=%d scale=%d\n' % (w, h, self.S))
            self.raw.write(bytes([(self.count - 8) % 256, 0, 0, 255]) * (w * h))   # the first present (count 8) is 0
            self.raw.flush()
            self.idx.write('%d %d 0.0 0.4 0.3 1\n' % (self.count, ns))
            self.idx.flush()

    def close(self) -> None:
        if self.raw:
            self.raw.close()
            self.idx.close()


def shot():
    return b'\x10\x20\x30\xff' * (W * 3 * H * 3), W * 3, H * 3, 3


class BoundedRecorder(unittest.TestCase):
    def test_rejects_a_frame_that_would_exceed_bytes_before_queuing(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            frames, output = Path(scratch) / 'frames', Path(scratch) / 'out'
            frames.mkdir()
            frame_bytes = W * H * 4
            (frames / 'display.rgba').write_bytes(bytes(frame_bytes))
            recorder = REC.Recorder(frames, output, 1.0, raw=True, size=(W, H), byte_limit=frame_bytes - 1)
            recorder.run()
            self.assertEqual((output / 'frames.raw').stat().st_size, 0)
            self.assertEqual(recorder.rows, [])

    def test_a_take_ends_at_the_frames_it_has_room_for(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            frames, output = Path(scratch) / 'frames', Path(scratch) / 'out'
            frames.mkdir()
            screen = frames / 'display.rgba'
            screen.write_bytes(bytes(W * H * 4))
            recorder = REC.Recorder(frames, output, 20.0, size=(W, H), max_frames=3)
            done = threading.Event()

            def draw() -> None:
                shade = 0
                while not done.is_set():
                    shade += 1
                    new = frames / 'next.rgba'
                    new.write_bytes(bytes([shade % 256]) * (W * H * 4))
                    new.replace(screen)
                    time.sleep(0.01)

            drawing = threading.Thread(target=draw)
            drawing.start()
            try:
                summary = recorder.run()
            finally:
                done.set()
                drawing.join()
            self.assertEqual(summary['frames'], 3)
            self.assertEqual(len(list((output / 'frames').iterdir())), 3)
            self.assertIn('stopped at 3 frames', summary['error'])

    def test_the_frames_a_take_has_room_for_are_the_cores_note_without_its_other_files(self) -> None:
        room = (Path(REC.__file__).resolve().parents[2] / 'go/domain/room/take.go').read_text()
        beside = re.search(r'frameEntriesSlop = (\d+)', room)
        assert beside is not None
        self.assertEqual(REC.HELD_BESIDE_FRAMES, int(beside[1]))
        with tempfile.TemporaryDirectory() as scratch:
            note = Path(scratch) / 'sizing'
            for body, want in (('512 3230\n', 3230 - REC.HELD_BESIDE_FRAMES), ('512 3230 512\n', 3230 - REC.HELD_BESIDE_FRAMES), ('512 50000\n', 50000 - REC.HELD_BESIDE_FRAMES),
                               ('512 1\n', 1), ('512\n', REC.MAX_FRAMES), ('not a note', REC.MAX_FRAMES)):
                note.write_text(body)
                self.assertEqual(REC.held_frames(scratch), want, body)
            note.unlink()
            self.assertEqual(REC.held_frames(scratch), REC.MAX_FRAMES)
        self.assertEqual(REC.held_frames(None), REC.MAX_FRAMES)

    def test_delayed_worker_cannot_lock_a_recreated_take(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            work = Path(scratch) / 'take'
            work.mkdir(mode=0o700)
            (work / 'identity.json').write_text(json.dumps({'instance': 'previous', 'session_id': 'same-session'}))
            (work / 'worker.lock').touch(mode=0o600)
            work.rename(Path(scratch) / 'retired')
            work.mkdir(mode=0o700)
            identity = work / 'identity.json'
            identity.write_text(json.dumps({'instance': 'replacement', 'session_id': 'same-session'}))
            identity.chmod(0o600)
            (work / 'worker.lock').touch(mode=0o600)
            with self.assertRaisesRegex(ValueError, 'instance changed'), \
                    REC.core_worker_lease(str(work), 'previous', 'same-session'):
                self.fail('delayed worker bound a replacement')
            with self.assertRaisesRegex(ValueError, 'instance changed'), \
                    REC.core_worker_lease(str(work), 'replacement', 'old-session'):
                self.fail('worker bound a different session')

    def test_worker_lease_refuses_an_exclusive_pin(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            worker_lock = Path(scratch) / 'worker.lock'
            worker_lock.touch(mode=0o600)
            identity = Path(scratch) / 'identity.json'
            identity.write_text(json.dumps({'instance': 'instance', 'session_id': 'session'}))
            identity.chmod(0o600)
            with worker_lock.open('rb') as holder:
                REC.fcntl.flock(holder.fileno(), REC.fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError), REC.core_worker_lease(scratch, 'instance', 'session'):
                    self.fail('worker ignored an exclusive cleanup lock')

    def test_reauthorizes_before_opening_a_replacement_frame(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            frames = Path(scratch) / 'frames'
            frames.mkdir()
            current = frames / 'display.rgba'
            replacement = frames / 'replacement'
            pixels = bytes(W * H * 4)
            current.write_bytes(pixels)
            replacement.write_bytes(pixels)
            checks = 0

            def authorize() -> None:
                nonlocal checks
                if sys._getframe(1).f_code.co_name == 'opened':
                    if checks == 2:
                        raise RuntimeError('replacement permission revoked')
                    return
                checks += 1
                if checks == 2:
                    replacement.replace(current)

            # The recording is cut short by the exception on the loop's first pass, so its length is only a ceiling. It was 0.05 s,
            # and a recorder that stalled 50 ms before that pass (a loaded box: 1 run in 100) ended the loop before the check that
            # swaps the frame in, and raised nothing. A regression that stopped re-authorizing would run the whole 30 s and fail.
            recorder = REC.Recorder(frames, Path(scratch) / 'out', 30.0, size=(W, H),
                                    authorize=authorize, byte_limit=1024 * 1024)
            with self.assertRaisesRegex(RuntimeError, 'replacement permission revoked'):
                recorder.run()
            # nothing of a take that raised still writes into its folder (the cleanup here met a live.json being written)
            self.assertFalse(recorder.live.thread.is_alive())

    def test_authorizes_before_opening_the_source(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            recorder = REC.Recorder(scratch, scratch, 1.0, byte_limit=10,
                                    authorize=mock.Mock(side_effect=PermissionError))
            with mock.patch.object(REC, 'read_header', side_effect=AssertionError('read before authorization')) as read_header, \
                    self.assertRaises(PermissionError):
                recorder.run()
            read_header.assert_not_called()

    def test_pending_frame_bytes_reduce_the_next_reservation(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            recorder = REC.Recorder(scratch, scratch, 1.0, raw=True, byte_limit=10)
            self.assertEqual(recorder._reserve_frame(b'123456'), 6)
            self.assertIsNone(recorder._reserve_frame(b'12345'))
            self.assertEqual(recorder._reserve_frame(b'1234'), 4)


class RevocationStopsCapture(unittest.TestCase):
    """#897 finding 9: a take admitted before a revoke stops acquiring frames at the next check and raises the refusal"""

    class Revoked(Exception):
        pass

    def authorizer(self, allowed_checks):
        calls = [0]

        def authorize():
            calls[0] += 1
            if calls[0] > allowed_checks:
                raise self.Revoked('revoked')
        return authorize, calls

    def test_the_composed_recorder_stops_when_the_grant_goes(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / 'frames', Path(d) / 'out'
            fr.mkdir()
            comp = FakeCompositor(fr, 200, 1 / 100.0)
            authorize, calls = self.authorizer(3)
            comp.start()
            started = time.monotonic()
            with self.assertRaises(self.Revoked):
                REC.Recorder(fr, out, 30.0, authorize=authorize).run()
            comp.join()
            self.assertLess(time.monotonic() - started, 5.0)   # not the 30 s the take asked for
            self.assertLess(len(list((out / 'frames').glob('*.png'))), 200)

    def test_the_native_recorder_stops_when_the_grant_goes(self):
        saved, REC.ffmpeg = REC.ffmpeg, lambda: None
        self.addCleanup(lambda: setattr(REC, 'ffmpeg', saved))
        with tempfile.TemporaryDirectory() as d:
            fr, host, out = Path(d) / 'frames', Path(d) / 'host', Path(d) / 'out'
            fr.mkdir()
            dh = FakeDisplayHost(fr, 200, 0.2)
            dh.start()
            authorize, calls = self.authorizer(4)
            started = time.monotonic()
            with self.assertRaises(self.Revoked):
                REC.NativeRecorder(fr, host, out, 30.0, first_frame=shot, authorize=authorize).run()
            self.assertLess(time.monotonic() - started, 5.0)


class NativeTest(unittest.TestCase):
    def setUp(self):
        self._ffmpeg, REC.ffmpeg = REC.ffmpeg, lambda: None   # the pure-Python conversion: no host tool in the test
        self.addCleanup(lambda: setattr(REC, 'ffmpeg', self._ffmpeg))

    def test_still_screen_keeps_the_first_frame(self):
        with tempfile.TemporaryDirectory() as d:
            fr, host, out = Path(d) / 'frames', Path(d) / 'host', Path(d) / 'out'
            fr.mkdir()
            FakeDisplayHost(fr, 0, 0)
            s = REC.NativeRecorder(fr, host, out, 0.4, first_frame=shot).run()
            self.assertEqual((s['frames'], s['changed_frames'], s['still'], s['width'], s['scale']), (1, 0, True, W * 3, 3))
            self.assertTrue((out / 'frames' / '000000.png').exists())
            rows = json.loads((out / 'frames.json').read_text())['frames']
            self.assertEqual((rows[0]['count'], rows[0]['t_ms']), (7, 0.0))
            self.assertEqual(json.loads((out / 'live.json').read_text())['state'], 'done')
            self.assertFalse(host.exists())

    def test_capped_native_take_reports_app_time_from_zero_through_encoding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            host, out = root / 'host', root / 'take'
            clock = mock.Mock(wraps=time, CLOCK_MONOTONIC=time.CLOCK_MONOTONIC)
            now = 100.0

            def sleep(_delay: float) -> None:
                nonlocal now
                now += 1.0

            def native_switch(enabled: bool) -> None:
                if not enabled:
                    (host / REC.NATIVE_DONE).touch()

            clock.monotonic.side_effect = lambda: now
            clock.sleep.side_effect = sleep
            recorder = REC.NativeRecorder(root, host, out, 8.0, time_scale=(2, 0), stream={'mode': 'full'}, watchdog=False)
            sink = mock.Mock()
            sink.bytes_out.return_value = 0
            sink.kept_rows = []
            sink.finish.side_effect = lambda _seconds, *, tick: tick(0) or True
            summary = {'frames': 1, 'presented': 1, 'missed': 0, 'seconds': 2.0, 'still': True}
            with (mock.patch.object(REC, 'time', clock), mock.patch.object(REC, 'Live') as live,
                  mock.patch.object(REC, 'MAX_SECONDS', 4),
                  mock.patch.object(recorder, '_switch', side_effect=native_switch),
                  mock.patch.object(recorder, '_start_stream', side_effect=lambda _: setattr(recorder, 'fs', sink)),
                  mock.patch.object(recorder, '_idx_frames', return_value=1),
                  mock.patch.object(recorder, 'convert', return_value=summary),
                  mock.patch.object(recorder, '_cleanup')):
                live.return_value.frame_gap = None
                recorder.run()
            elapsed = [(call.args[0], call.kwargs['elapsed_s']) for call in live.return_value.update.call_args_list]
            self.assertEqual(elapsed, [('recording', 0.0), ('recording', 0.5), ('recording', 1.0),
                                       ('recording', 1.5), ('encoding', 2.0)])

    def test_first_frame_then_every_presented_frame(self):
        with tempfile.TemporaryDirectory() as d:
            fr, host, out = Path(d) / 'frames', Path(d) / 'host', Path(d) / 'out'
            fr.mkdir()
            dh = FakeDisplayHost(fr, 20, 0.3)
            # a long window ended by the take's own stop once DisplayHost has presented everything: a fixed 1 s window ended before the
            # 20 frames on a loaded box (11 != 21)
            rec = REC.NativeRecorder(fr, host, out, 60.0, first_frame=shot)
            dh.hold_for(rec)
            dh.start()
            threading.Thread(target=lambda: (dh.join(), setattr(rec, 'stop', True)), daemon=True).start()
            s = rec.run()
            rows = json.loads((out / 'frames.json').read_text())['frames']
            self.assertEqual((s['frames'], s['changed_frames'], s['missed'], s['still']), (21, 20, 0, False))
            self.assertTrue(rows[0]['before_start'])
            self.assertGreater(rows[1]['t_ms'], 250)   # the still frame is held until the motion: the clock ran from the call
            self.assertEqual(len(list((out / 'frames').glob('*.png'))), 21)
            self.assertGreater(s['window_ms'], 250)

    def test_start_on_motion_and_raw(self):
        with tempfile.TemporaryDirectory() as d:
            fr, host, out = Path(d) / 'frames', Path(d) / 'host', Path(d) / 'out'
            fr.mkdir()
            dh = FakeDisplayHost(fr, 20, 0.5)
            rec = REC.NativeRecorder(fr, host, out, 60.0, raw=True, first_frame=shot, start_on_motion=True, motion_timeout=60)
            dh.hold_for(rec)
            dh.start()
            threading.Thread(target=lambda: (dh.join(), setattr(rec, 'stop', True)), daemon=True).start()
            s = rec.run()
            rows = json.loads((out / 'frames.json').read_text())['frames']
            self.assertAlmostEqual(rows[1]['t_ms'], 1000.0 / 60, delta=0.01)
            self.assertEqual(s['changed_frames'], 20)
            self.assertGreater(s['start']['waited_ms'], 300)
            size = (out / 'frames.raw').stat().st_size
            self.assertEqual(size, 21 * W * 3 * H * 3 * 4)
            with open(out / 'frames.raw', 'rb') as f:
                self.assertEqual(f.read(4), b'\x30\x20\x10\xff')   # frame 0 is BGRA like the rest
            self.assertFalse((out / 'frame0.bgra').exists())

    def test_motion_timeout_is_a_still_take(self):
        with tempfile.TemporaryDirectory() as d:
            fr, host, out = Path(d) / 'frames', Path(d) / 'host', Path(d) / 'out'
            fr.mkdir()
            FakeDisplayHost(fr, 0, 0)
            s = REC.NativeRecorder(fr, host, out, 30, first_frame=shot, start_on_motion=True, motion_timeout=0.3).run()
            self.assertEqual((s['ended_by'], s['still'], s['frames'], s['start']['motion_seen']), ('motion-timeout', True, 1, False))

    def test_presented_frames_with_no_recorder_is_unsupported_not_still(self):
        with tempfile.TemporaryDirectory() as d:
            fr, host, out = Path(d) / 'frames', Path(d) / 'host', Path(d) / 'out'
            fr.mkdir()
            # a kit before #678: presents, records nothing
            dh = FakeDisplayHost(fr, 6000, 0.1, recorder=False)
            rec = REC.NativeRecorder(fr, host, out, 60.0, first_frame=shot)
            dh.hold_for(rec)
            stop_once_it_saw_presents(rec, spread_s=0.5)
            dh.start()
            self.addCleanup(dh.join, 30)
            self.addCleanup(setattr, dh, 'frames_left', False)
            with self.assertRaises(REC.NativeUnsupported) as e:
                rec.run()
            self.assertIn('no native recorder', str(e.exception))
            self.assertFalse(rec.live.thread.is_alive())

    def test_a_lone_unrecorded_present_is_a_still_take_not_unsupported(self):
        with tempfile.TemporaryDirectory() as d:
            fr, host, out = Path(d) / 'frames', Path(d) / 'host', Path(d) / 'out'
            fr.mkdir()
            dh = FakeDisplayHost(fr, 2, 0.2, recorder=False)   # two presents inside DisplayHost's 100 ms look for the switch
            rec = REC.NativeRecorder(fr, host, out, 0.6, first_frame=shot)
            dh.hold_for(rec)
            dh.start()
            s = rec.run()
            self.assertEqual((s['still'], s['frames'], s['unrecorded_presents']), (True, 1, 2))

    def test_first_frame_rendered_while_presenting_is_not_used(self):
        with tempfile.TemporaryDirectory() as d:
            fr, host, out = Path(d) / 'frames', Path(d) / 'host', Path(d) / 'out'
            fr.mkdir()
            dh = FakeDisplayHost(fr, 0, 0)   # never started: the screen presents exactly while the first frame is rendered
            self.addCleanup(dh.close)

            def slow_shot():
                for _ in range(40):
                    dh.present_one()
                rec.stop = True
                return shot()
            rec = REC.NativeRecorder(fr, host, out, 60.0, first_frame=slow_shot)
            s = rec.run()
            self.assertIn('not used', s['first_frame'])
            rows = json.loads((out / 'frames.json').read_text())['frames']
            self.assertFalse(rows[0].get('before_start'))
            self.assertEqual((s['frames'], s['changed_frames']), (40, 40))
            self.assertEqual(sorted(p.name for p in (out / 'frames').glob('*.png'))[0], '000000.png')


if __name__ == '__main__':
    unittest.main()
