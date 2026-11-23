"""frame-step r5: step 0 of every freeze was dropped on every lab 5 device (r4 device-day, B9 candidate + #1284 fix kit
b016ab5b4eb7): "N compositions for one render request (coalesced or extra); N presents for one render request".

Cause (from genuine_ca_output.m and the r4 evidence): DisplayHost sets the ack's count and composed only when it acknowledges a
request (cvstep_ack). A park, the input gate and the sync count republish them unchanged, so at a freeze they are the previous
take's release, or 0 on a device that never took one. The runner compared step 0 with that receipt, so step 0 counted every live
composition since then (r4 fix-2: 47 compositions and 4 presents on a Settings freeze after a tap; fs4b: an unchanged step 0 with
compositions). The fake DisplayHost never rendered live, so the host tests could not see it. Each test marked so fails on #1284
head 28334e4d1. Host-only.
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_frame_step_r5"""
import importlib.util
import json
import os
import struct
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

_spec = importlib.util.spec_from_file_location('frame_step_r3', Path(__file__).with_name('test_frame_step_r3.py'))
R3 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R3)
FrameStep = R3.FrameStep
FLCO = 0x4f434c46


class LiveDH(R3.DH):
    """the fake DisplayHost after it has rendered live: display.present carries the present count and the L4-0164 compose count
    (byte 64), while its ack still holds what the last acknowledgement wrote (ack=(count, composed))"""

    def __init__(self, frames, page_path, live=(12, 40), ack=(0, 0), **kw):
        super().__init__(frames, page_path, **kw)
        self.present, self.composed = live
        self._write_present()
        self.publish(count=ack[0], composed=ack[1])

    def _write_present(self, media=0.0, count=None):
        super()._write_present(media, count)
        c = getattr(self, 'composed', 0)
        if c:
            with open(self.frames / 'display.present', 'r+b') as f:
                f.seek(64)
                f.write(struct.pack('<IIQQQ', FLCO, 1, 2 * c, c, 0))

    def live_render(self):
        """a render nobody asked for (the paced chain running on its own)"""
        self.present += 1
        self.composed += 1
        self._write_present()


class StepZeroBaseline(R3.Freeze):
    def rows(self, rid='f1'):
        return [json.loads(x) for x in (self.ctl_dir / ('frostline-frame-step-%s.jsonl' % rid)).read_text().splitlines()]

    def test_a_device_that_rendered_live_steps_exact_from_step_0(self):   # fails on 28334e4d1
        fs, _ = self.freeze(dh=LiveDH(self.frames, self.path))
        r = self.cmd({'op': 'step', 'n': 3}, 'a')
        self.assertEqual((r['presented'], r['exact'], r['dropped'], r['frame_exact']), (3, 3, [], True), r['frames'][0])
        base = self.rows()[0]['base']
        self.assertEqual(base, {'ack_present': 0, 'ack_composed': 0, 'present': 12, 'composed': 40})
        self.assertNotIn('base', self.rows()[1])
        self.assertTrue(self.end(fs)['frame_exact'])

    def test_a_second_freeze_is_compared_with_the_counts_now_not_the_last_release(self):   # fails on 28334e4d1
        fs, _ = self.freeze(dh=LiveDH(self.frames, self.path, live=(30, 77), ack=(5, 9)))
        r = self.cmd({'op': 'step'}, 'a')
        self.assertEqual((r['presented'], r['frame_exact']), (1, True), r['frames'][0])
        self.assertEqual(self.end(fs)['base'], {'ack_present': 5, 'ack_composed': 9, 'present': 30, 'composed': 77})

    def test_a_fixed_takes_frame_0_is_compared_with_the_counts_now(self):   # fails on 28334e4d1
        dh = LiveDH(self.frames, self.path)
        reply, _ = self.take({'frames': 3, 'vsync_split': False}, dh=dh, cls=R3.B.QuietFrameStep)
        self.assertEqual((reply['missed'], reply.get('inexact_steps', 0)), (0, 0), reply.get('inexact'))

    def test_a_render_nobody_asked_for_while_frozen_still_makes_step_0_inexact(self):
        fs, dh = self.freeze(dh=LiveDH(self.frames, self.path))
        dh.live_render()
        r = self.cmd({'op': 'step'}, 'a')
        self.assertFalse(r['frame_exact'])
        self.assertIn('2 compositions for one render request', ' '.join(r['frames'][0]['inexact']))
        self.assertFalse(self.end(fs)['frame_exact'])


class LiveCounts(unittest.TestCase):
    """FrameStep._live_counts reads display.present (guest-writable) only as a whole, even record"""

    def counts(self, head=(0x52504c46, 1, 4, 12), ext=(FLCO, 1, 6, 40)):
        with tempfile.TemporaryFile() as f:
            f.write(struct.pack('<IIQQ', *head).ljust(64, b'\0') + (struct.pack('<IIQQ', *ext) if ext else b'').ljust(32, b'\0'))
            f.flush()
            return FrameStep._live_counts(SimpleNamespace(pres_fd=f.fileno(), PRESENT_MAGIC=FrameStep.PRESENT_MAGIC, COMPOSE_MAGIC=FrameStep.COMPOSE_MAGIC))

    def test_whole_records(self):
        self.assertEqual(self.counts(), (12, 40))
        self.assertEqual(self.counts(ext=None), (12, 0))   # nothing has composed yet

    def test_anything_else_is_unread(self):
        t0 = time.monotonic()
        self.assertIsNone(self.counts(head=(0x52504c46, 1, 5, 12)))   # the present mid-write
        self.assertIsNone(self.counts(ext=(FLCO, 1, 7, 40)))   # the compose counter mid-write
        self.assertLess(time.monotonic() - t0, 2)
        self.assertIsNone(self.counts(head=(0x52504c46, 2, 4, 12)))
        self.assertIsNone(self.counts(ext=(0x12345678, 1, 6, 40)))
        self.assertIsNone(self.counts(head=(0, 0, 0, 0)))

    def test_an_unread_baseline_keeps_the_ack_and_says_so(self):
        fs = SimpleNamespace(_live_counts=lambda: None)
        rec = FrameStep._baseline(fs, {'count': 3, 'composed': 4, 'ack': 9})
        self.assertEqual(rec, {'count': 3, 'composed': 4, 'ack': 9})
        self.assertEqual(fs.base, {'ack_present': 3, 'ack_composed': 4, 'unread': True})


if __name__ == '__main__':
    unittest.main()
