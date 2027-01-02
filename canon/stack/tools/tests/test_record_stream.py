"""Root's recording round, item 1 (11-19): encode as the frames arrive. DisplayHost appends every native frame raw (12.6 MB at 3x) to a
disk file; the tools now follow it, hand each frame to an encoder child and punch a hole over the bytes they used, so the file never
holds more than the frames that wait. These tests run the real recorder against the fake DisplayHost with a fake encoder (no ffmpeg
needed); the real x264 path is proved on a device.
Run: python3 -m unittest canon/stack/tools/tests/test_record_stream.py"""
import json
import os
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True
os.environ.setdefault('FROSTLINE_HOME', str(Path(__file__).resolve().parents[2]))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-rstream-'))
import frostline_record as REC  # noqa: E402
from test_record_live import FakeDisplayHost, H, W, shot  # noqa: E402

FRAME = W * 3 * H * 3 * 4
FAKE = textwrap.dedent('''
    import os, sys, time
    out, frame, gate, die_after = sys.argv[1], int(sys.argv[2]), sys.argv[3], int(sys.argv[4])
    n, firsts, arrive = 0, [], []
    deadline = time.monotonic() + 120
    while gate and not os.path.exists(gate) and time.monotonic() < deadline:   # a stalled encoder: it reads nothing until the gate opens
        time.sleep(0.01)
    while True:
        b = sys.stdin.buffer.read(frame)
        if len(b) < frame:
            break
        n += 1
        arrive.append(time.monotonic())
        firsts.append(b[0])
        if die_after and n >= die_after:
            os._exit(3)
    open(os.path.join(out, 'video.unfinished.mp4'), 'w').write('frames=%d first_bytes=%s' % (n, ','.join(map(str, firsts[:200]))))
    open(os.path.join(out, 'arrivals.txt'), 'w').write(chr(10).join('%.6f' % t for t in arrive))
''')


def fake_cmd(out: Path, gate: str | Path = '', die_after: int = 0) -> Callable[[int, int], list[str]]:
    script = Path(out).parent / 'fake_encoder.py'
    script.write_text(FAKE)
    return lambda w, h: [sys.executable, '-B', str(script), str(out), str(w * h * 4), str(gate), str(die_after)]


def end_when_presented(host: FakeDisplayHost, rec: REC.NativeRecorder, frames: int, gate: Path | None = None) -> None:
    """End REC's take once HOST has presented every one of its FRAMES (and, with GATE, once the take has also read them all, then open
    the gate). A take bounded by seconds ends on a loaded box before the fake host is done (57 of 120 frames, 11-30), and what these
    tests assert is what the recorder does with each present, not that a thread got CPU within a few seconds."""
    def go() -> None:
        try:
            host.join(120)
            deadline = time.monotonic() + 120
            while gate and time.monotonic() < deadline and not (rec.fs and len(rec.fs.all_rows) + rec.fs.failed >= frames):
                time.sleep(0.01)
        finally:
            if gate:
                Path(gate).touch()
            rec.stop = True
    threading.Thread(target=go, daemon=True).start()


def stop_when_encoded(rec: REC.NativeRecorder, frames: int) -> None:
    """end REC's take once its encoder has been given FRAMES frames: mid-take by what was done, not by the wall clock"""
    def go() -> None:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and not (rec.fs and len(rec.fs.kept_rows) >= frames):
            time.sleep(0.005)
        rec.stop = True
    threading.Thread(target=go, daemon=True).start()


class Stream(unittest.TestCase):
    def setUp(self):
        self.saved, REC.ffmpeg = REC.ffmpeg, lambda: None
        self.addCleanup(lambda: setattr(REC, 'ffmpeg', self.saved))

        def remux(argv, out, redact) -> None:   # no ffmpeg here: the fake encoder's file stands for the finished MP4 (test_record_video.py)
            (Path(out) / REC.VIDEO).write_bytes((Path(out) / REC.VIDEO_UNFINISHED).read_bytes())

        patch = mock.patch.object(REC, '_write_video', remux)
        patch.start()
        self.addCleanup(patch.stop)
        self.d = Path(tempfile.mkdtemp(prefix='fl-rs-'))
        self.addCleanup(lambda: __import__('shutil').rmtree(self.d, ignore_errors=True))
        self.fr, self.host, self.out = self.d / 'frames', self.d / 'host', self.d / 'out'
        self.fr.mkdir()
        self.out.mkdir()

    def take(self, frames: int = 40, die_after: int = 0, behind_limit: int = 96, interval_ms: float | None = None, mode: str = 'fast',
             stop_at: int | None = None, release: bool = True, stalled: bool = False, spacing_ns: int | None = None) -> dict[str, Any]:
        """one take over a host that presents FRAMES frames. It ends when they are all presented, or once the encoder was given STOP_AT
        frames; its own clock (120 s) only keeps a broken recorder from hanging the test. STALLED: the encoder reads nothing until the take
        has read every present. SPACING_NS: the present times are that far apart, however long the host took to write each frame."""
        dh = FakeDisplayHost(self.fr, frames, 0.1)
        dh.spacing_ns = spacing_ns
        gate = self.d / 'encoder-gate' if stalled else None
        rec = REC.NativeRecorder(self.fr, self.host, self.out, 120.0, first_frame=shot, interval_ms=interval_ms,
                                 stream={'mode': mode, 'cmd': fake_cmd(self.out, gate or '', die_after), 'behind_limit': behind_limit, 'release': release})
        dh.hold_for(rec)
        dh.start()
        if stop_at:
            stop_when_encoded(rec, stop_at)
        else:
            end_when_presented(dh, rec, frames, gate)
        return rec.run()

    def fed(self):
        t = (self.out / REC.VIDEO).read_text()
        return int(t.split()[0].split('=')[1])

    def test_every_frame_goes_to_the_encoder_and_the_raw_file_is_released(self):
        summ = self.take(frames=40)
        e = summ['encode']
        self.assertEqual((e['mode'], e['frames_encoded'], e['frames_skipped_encoder_behind'], e['encoder_kept_up']), ('fast', 40, 0, True))
        self.assertEqual(self.fed(), 41)   # the screen at the start is video frame 0, then the 40 presented frames
        self.assertTrue(e['raw_released'])
        self.assertLess(e['raw_disk_bytes_at_end'], 4 * FRAME)   # the file was 40 frames long (40 x 12.6 MB at 3x): almost none of it is on disk
        self.assertEqual(summ['frames'], 41)
        self.assertEqual(summ['video'], str(self.out / 'video.mp4'))
        self.assertEqual(summ['encode_status'], 'ok')
        self.assertFalse((self.out / REC.VIDEO_UNFINISHED).exists())   # the live encoder's file goes once the MP4 is finished
        self.assertFalse((self.out / 'frames.ffconcat').exists())   # no PNG list for a take with no PNGs
        meta = json.loads((self.out / 'frames.json').read_text())
        self.assertEqual(len(meta['frames']), 41)
        self.assertEqual(meta['encode']['frames_encoded'], 40)

    def ended_by_the_phone(self, folded: bool) -> dict[str, Any]:
        """a take that DisplayHost ends (native-rec.done) once its 12 frames are there; FOLDED: the next picture is another screen's"""
        dh = FakeDisplayHost(self.fr, 12, 0.1)
        rec = REC.NativeRecorder(self.fr, self.host, self.out, 120.0, first_frame=shot,
                                 stream={'mode': 'fast', 'cmd': fake_cmd(self.out), 'behind_limit': 96, 'release': True})
        dh.hold_for(rec)
        dh.start()

        def end() -> None:
            dh.join(120)
            next(self.host.rglob(REC.NATIVE_RAW)).with_name(REC.NATIVE_DONE).touch()
            if folded:   # its size is told after the take has ended
                time.sleep(0.3)
                present = self.fr / 'display.present'
                was = list(REC.HDR.unpack(present.read_bytes()[:REC.HDR.size]))
                was[7], was[8] = was[8], was[7] + 1
                present.write_bytes(REC.HDR.pack(*was).ljust(4096, b'\0'))

        threading.Thread(target=end, daemon=True).start()
        return rec.run()

    def test_a_take_ends_when_the_phone_is_folded_and_says_so(self) -> None:
        """a phone with two screens folded mid-take: one recording has one size, so DisplayHost ends it and the frames so far are the
        recording; the summary says why it is short"""
        s = self.ended_by_the_phone(folded=True)
        self.assertEqual((s['ended_by'], s['error'], self.fed() >= 12), ('folded', REC.FOLDED, True), s)

    def test_a_take_that_was_cut_short_on_a_phone_that_lay_still_names_no_fold(self) -> None:
        s = self.ended_by_the_phone(folded=False)
        self.assertEqual((s['ended_by'], self.fed() >= 12), ('cut-short', True), s)
        self.assertEqual(s['error'], REC.CUT_SHORT)

    def test_a_burst_read_at_once_keeps_its_spacing_in_the_video(self):
        now = 1_080_000_000
        written = []

        def sleep(seconds):
            nonlocal now
            now += round(seconds * 1e9)

        clock = SimpleNamespace(CLOCK_MONOTONIC=time.CLOCK_MONOTONIC,
                                clock_gettime_ns=lambda _: now, monotonic=lambda: now / 1e9,
                                monotonic_ns=lambda: now, sleep=sleep)
        self.host.mkdir()
        (self.host / REC.NATIVE_RAW).write_bytes(bytes(20))
        stream = REC.FrameStream(self.host, self.out, 'fast', pace=lambda ns: ns)
        stream.w = stream.h = 1
        stream.reader_done = True
        stamps = [1_000_000_000 + i * 16_000_000 for i in range(4)]
        stamps.insert(0, 900_000_000)   # already later than its delay: written at once, never held
        stream.pending = [(i, [str(i), str(ns)]) for i, ns in enumerate(stamps)]
        stream.proc = SimpleNamespace(stdin=SimpleNamespace(write=lambda data: written.append(now), flush=lambda: None))
        try:
            with mock.patch.object(REC, 'time', clock):
                stream._feed()
        finally:
            if getattr(stream, '_rawfd', -1) >= 0:
                os.close(stream._rawfd)
        self.assertIsNone(stream.error)
        self.assertEqual(written, [1_080_000_000] + [ns + round(REC.PACE_DELAY_S * 1e9) for ns in stamps[1:]])

    def test_each_frame_is_written_a_fixed_delay_after_it_was_presented(self):
        """over real processes: never early, and never held longer than the delay. The exact write time of every frame is the virtual-clock
        test above. Here the arrival at the encoder bounds it from below; from above, the hold is what the writer itself chose (its
        sleeps: on a starved box every frame is already late, and none is held). The arrival also pays for the encoder process's start
        and its reads of the pipe: on a loaded check runner the median frame arrived 1.2-1.9 s after its present (12-10), so no wall
        bound on arrival tells a held frame from a busy box."""
        held, sleep = [], REC.time.sleep

        def feed_sleep(seconds: float) -> None:
            if sys._getframe(1).f_code.co_name == '_feed':   # noqa: SLF001 - the writer's own holds, not the reader's polls
                held.append(seconds)
            sleep(seconds)
        clock = SimpleNamespace(**{name: getattr(time, name) for name in dir(time) if not name.startswith('__')})
        clock.sleep = feed_sleep
        with mock.patch.object(REC, 'time', clock):
            self.take(frames=60)
        rows = [r for r in json.loads((self.out / 'frames.json').read_text())['frames'] if not r.get('before_start')]
        arrive = [float(x) for x in (self.out / 'arrivals.txt').read_text().split()][1:]
        self.assertEqual(len(rows), len(arrive))
        lags = [a - r['present_ns'] / 1e9 for a, r in zip(arrive, rows)]
        self.assertGreater(min(lags), REC.PACE_DELAY_S - 0.01)   # never early: the delay is what keeps a burst's spacing
        self.assertLessEqual(max(held, default=0), REC.PACE_DELAY_S)   # never held past it: a later frame is written at once

    def test_released_only_when_asked_and_counted_against_max_mb_when_not(self):
        summ = self.take(frames=30, release=False)
        e = summ['encode']
        self.assertFalse(e['raw_released'])   # off by default (RELEASE_NOTE: it stalled DisplayHost on one kit)
        self.assertIn('raw_disk_bytes_at_end', e)   # reported either way (this file system may compress the fake frames to nothing)
        fs = REC.FrameStream(self.host, self.out, 'fast')
        self.assertEqual(fs.bytes_out(), 0)   # nothing written yet
        (self.host).mkdir(exist_ok=True)
        (self.host / REC.NATIVE_RAW).write_bytes(b'x' * 1000)
        self.assertEqual(fs.bytes_out(), 1000)   # unreleased raw is what the safety stop counts
        (self.out / REC.VIDEO_UNFINISHED).write_bytes(b'v' * 77)
        self.assertEqual(REC.FrameStream(self.host, self.out, 'fast', release=True).bytes_out(), 77)   # released: the live video counts

    def test_frames_reach_the_encoder_in_present_order(self):
        self.take(frames=30)
        firsts = [int(x) for x in (self.out / REC.VIDEO).read_text().split('first_bytes=')[1].split(',')]
        self.assertEqual(firsts[1:], [i % 256 for i in range(30)])   # the fake host fills frame i with byte i

    def test_fps_cap_keeps_one_frame_per_interval_and_releases_the_rest_unread(self):
        summ = self.take(frames=120, interval_ms=100, spacing_ns=10_000_000)   # 10 ms apart: every tenth present is kept
        e = summ['encode']
        self.assertEqual((e['frames_encoded'], e['frames_capped_by_fps']), (12, 108))
        self.assertEqual(self.fed(), e['frames_encoded'] + 1)
        self.assertEqual(e['frames_encoded'] + e['frames_capped_by_fps'], 120)
        self.assertEqual(summ['fps_cap']['every_ms'], 100.0)

    def test_an_encoder_that_cannot_keep_up_is_reported_with_numbers_and_the_disk_stays_bounded(self):
        summ = self.take(frames=150, behind_limit=6, stalled=True)
        e = summ['encode']
        self.assertFalse(e['encoder_kept_up'])
        self.assertGreater(e['frames_skipped_encoder_behind'], 20)
        self.assertEqual(e['behind_max'], 6)
        self.assertEqual(e['frames_encoded'] + e['frames_skipped_encoder_behind'], 150)   # nothing vanishes: every frame is one or the other
        self.assertEqual(len(e['skipped_app_ns']), 2)
        self.assertEqual(self.fed(), e['frames_encoded'] + 1)

    def test_stopping_mid_take_leaves_a_finished_file_holding_every_frame_encoded_so_far(self):
        summ = self.take(frames=400, stop_at=10)
        self.assertEqual(summ['ended_by'], 'stop')
        self.assertTrue((self.out / REC.VIDEO).exists())   # the encoder was closed, not abandoned: the file is whole
        self.assertEqual(self.fed(), summ['encode']['frames_encoded'] + 1)
        self.assertGreaterEqual(summ['encode']['frames_encoded'], 10)
        self.assertLess(summ['encode']['frames_encoded'], 400)

    def test_a_dead_encoder_is_reported_and_the_take_still_returns(self):
        t0 = time.monotonic()
        summ = self.take(frames=60, die_after=5)
        self.assertLess(time.monotonic() - t0, 90)   # the take returns: its own 120 s clock is not what ended it
        self.assertIn('encoder', summ['encode'].get('error', '') + str(summ['encode'].get('encoder_exit', '')))
        self.assertEqual(summ['encode']['encoder_exit'], 3)

    def test_cpu_of_the_encoder_is_reported(self):
        summ = self.take(frames=20)
        self.assertIn('encode_cpu_ms_per_frame', summ['encode'])
        self.assertGreaterEqual(summ['encode']['encode_cpu_ms_per_frame'], 0)

    def test_full_mode_hands_the_encoder_every_frame_and_no_video_is_named(self):
        summ = self.take(frames=15, mode='full')
        self.assertEqual(summ['encode']['mode'], 'full')
        self.assertNotIn('video', summ)
        self.assertIn('lossless', summ['pixel_format'])
        self.assertTrue((self.out / 'frames.ffconcat').exists())


class Pieces(unittest.TestCase):
    def test_punch_hole_releases_the_disk_and_keeps_the_size(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'raw'
            fd = os.open(p, os.O_RDWR | os.O_CREAT)
            os.write(fd, os.urandom(8 << 20))
            os.fsync(fd)
            before = os.fstat(fd).st_blocks * 512
            ok = REC.punch_hole(fd, 0, 8 << 20)
            st = os.fstat(fd)
            os.close(fd)
            if not ok or before < (8 << 20) // 2:
                self.skipTest('this file system cannot punch holes, or does not account blocks at once')
            self.assertEqual(st.st_size, 8 << 20)
            self.assertLess(st.st_blocks * 512, before // 4)

    def test_the_encoder_command_lines(self):
        saved, REC.ffmpeg = REC.ffmpeg, lambda: '/usr/bin/ffmpeg'
        try:
            fast = REC.encoder_command('fast', 1206, 2622, '/o', ts_n=6)
            self.assertIn('-use_wallclock_as_timestamps', fast)
            self.assertEqual(fast[fast.index('-vf') + 1], 'setpts=PTS/6,pad=ceil(iw/2)*2:ceil(ih/2)*2,' + REC.VIDEO_COLOUR_VF)
            self.assertEqual(fast[fast.index('-colorspace') + 1], 'bt709')   # tagged as converted: test_record_colour.py
            self.assertEqual(fast[fast.index('-crf') + 1], '23')
            self.assertEqual(fast[fast.index('-preset') + 1], 'ultrafast')
            self.assertEqual(fast[fast.index('-pix_fmt', fast.index('-crf')) + 1], 'yuv420p')
            self.assertEqual(fast[-1], '/o/video.unfinished.mp4')
            full = REC.encoder_command('full', 1206, 2622, '/o', start_number=1)
            self.assertEqual(full[-1], '/o/frames/%06d.png')
            self.assertNotIn('libx264', full)
            one = REC.encoder_command('fast', 1110, 105, '/o', ts_n=1)   # a watched element's odd crop: yuv420p takes even sides only
            self.assertEqual(one[one.index('-vf') + 1], 'pad=ceil(iw/2)*2:ceil(ih/2)*2,' + REC.VIDEO_COLOUR_VF)
            REC.ffmpeg = lambda: None
            self.assertIsNone(REC.encoder_command('fast', 4, 4, '/o'))
        finally:
            REC.ffmpeg = saved

    def test_without_ffmpeg_a_take_stays_as_before_and_says_so(self):
        import frostline_core as F
        a = F.parser().parse_args(['record', '/tmp/x', '--native'])
        saved, REC.ffmpeg = REC.ffmpeg, lambda: None
        try:
            cfg, note = F.record_stream(a)
        finally:
            REC.ffmpeg = saved
        self.assertIsNone(cfg)
        self.assertIn('ffmpeg is not installed', note)

    def test_quality_selection(self):
        import frostline_core as F
        saved, REC.ffmpeg = REC.ffmpeg, lambda: '/usr/bin/ffmpeg'
        try:
            def cfg(*argv):
                return F.record_stream(F.parser().parse_args(['record', '/tmp/x'] + list(argv)))
            self.assertEqual(cfg('--native')[0], {'mode': 'fast', 'release': False})
            self.assertEqual(cfg('--native', '--strip')[0], {'mode': 'full', 'release': False})   # the strip reads frames
            self.assertIn('this take is full', cfg('--native', '--strip')[1])
            self.assertEqual(cfg('--seconds', '3'), (None, None))                # not --native: the composed recorder
        finally:
            REC.ffmpeg = saved


if __name__ == '__main__':
    unittest.main()
