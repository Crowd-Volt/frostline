"""A frame whose scene moves to a newer epoch while it renders is dropped and drawn again; it never ends the render lane.

MEASURED (alpha-4.38.33.1, lab XCUITest loop of portrait/landscapeLeft/landscapeRight rotations): when a rotation's settings
apply (a new owned-scene epoch) landed while a frame was being rendered, DisplayHost's owned render lane ended for good, so the
compositor kept the old orientation's tree for the rest of the run. XCUITest taps then hit-tested that stale tree: in
landscapeRight they found no context and typed nothing (the canary's lost "i"). It ended at two points of the same race:
the copy gate refused the old snapshot (ESTALE, "Owner lease gate/copy failed") or the copy finished and the host saw the
epoch had moved ("Owned target changed during the copy").

Host-only: owned_scene_snapshot.c and its header are compiled with the host C compiler; the Objective-C call sites
(host_scene.m ownedSample, genuine_ca_output.m's copy gate) are read for the wiring. No Apple frameworks.
"""
import ctypes
import errno
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
FB = ROOT / 'runtime/arm-frontboard-provider'
GCA = ROOT / 'runtime/arm-genuine-ca'

SHIM = r'''
#include "owned_scene_snapshot.h"
#include <stdlib.h>
#include <string.h>
static int copies;
static int count_copy(void *unused) { (void)unused; copies++; return 0; }
/* A live authority with one published portrait snapshot at its first epoch; out = that snapshot. */
CVOwnedSceneAuthority *make(CVOwnedSceneSnapshot *out) {
    CVOwnedSceneAuthority *a = calloc(1, sizeof(*a));
    if (cv_owned_scene_init(a, 402, 874)) return NULL;
    uint64_t e = 0; cv_owned_scene_epoch(a, &e);
    CVOwnedSceneSnapshot s; memset(&s, 0, sizeof(s));
    s.epoch = e;
    s.geometry = (CVGCAOwnedPortraitGeometry){.policy = CVGCAOwnedPortraitIdentityV1, .settings_epoch = e,
        .scene_frame = {0, 0, 402, 874}, .scene_bounds = {0, 0, 402, 874}, .interface_orientation = 1, .scale = 1,
        .scene_to_display = {1, 0, 0, 1, 0, 0}};
    s.count = 1;
    s.layers[0] = (CVGCAOwnedPortraitLayer){.context_id = 7, .render_id = 9, .level = 0, .ordinal = 0, .type_raw = 1,
        .is_ca_context = 1, .transform = {1, 0, 0, 1, 0, 0}};
    if (cv_owned_scene_publish(a, &s)) return NULL;
    *out = s; return a;
}
int begin(CVOwnedSceneAuthority *a) { uint64_t e = 0; return cv_owned_scene_begin_update(a, &e); }
void retire(CVOwnedSceneAuthority *a) { cv_owned_scene_retire(a); }
int with(CVOwnedSceneAuthority *a, const CVOwnedSceneSnapshot *s, int *called) {
    copies = 0; int e = cv_owned_scene_with_snapshot(a, s, count_copy, NULL); *called = copies; return e;
}
int outcome(int authority, int copied, int retryable, int same_target_after, int lease_valid_after,
            unsigned long long snapshot_epoch, int epoch_error, unsigned long long epoch_now) {
    return cv_owned_frame_outcome(authority, copied, retryable, same_target_after, lease_valid_after,
                                  snapshot_epoch, epoch_error, epoch_now);
}
int credited(void) { return CV_OWNED_FRAME_CREDITED; }
int dropped(void) { return CV_OWNED_FRAME_DROPPED; }
int retired(void) { return CV_OWNED_FRAME_RETIRE; }
'''


def body(text, signature):
    """The body of the method or function whose definition starts with `signature`, by brace matching."""
    start = text.index(signature)
    depth, i = 0, text.index('{', start)
    begin = i
    while True:
        depth += {'{': 1, '}': -1}.get(text[i], 0)
        if depth == 0:
            return text[begin:i + 1]
        i += 1


class OwnedSnapshotGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='owned-frame-')
        src = Path(cls.tmp.name) / 'shim.c'
        src.write_text(SHIM)
        lib = Path(cls.tmp.name) / 'shim.so'
        subprocess.run([os.environ.get('CC', 'cc'), '-std=c11', '-D_GNU_SOURCE', '-Wall', '-Werror', '-shared', '-fPIC',
                        '-I', str(FB), '-I', str(GCA), str(src), str(FB / 'owned_scene_snapshot.c'), '-o', str(lib),
                        '-lpthread', '-lm'], check=True)
        cls.lib = ctypes.CDLL(str(lib))
        cls.lib.make.restype = ctypes.c_void_p
        cls.lib.make.argtypes = [ctypes.c_void_p]
        for f in (cls.lib.begin, cls.lib.retire):
            f.argtypes = [ctypes.c_void_p]
        cls.lib['with'].argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        cls.lib.outcome.argtypes = [ctypes.c_int] * 5 + [ctypes.c_ulonglong, ctypes.c_int, ctypes.c_ulonglong]
        cls.CREDITED, cls.DROPPED, cls.RETIRE = cls.lib.credited(), cls.lib.dropped(), cls.lib.retired()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def gate(self, prepare=None):
        snap = ctypes.create_string_buffer(65536)
        a = self.lib.make(snap)
        self.assertTrue(a)
        if prepare:
            prepare(a)
        called = ctypes.c_int(-1)
        return self.lib['with'](a, snap, ctypes.byref(called)), called.value

    def test_current_snapshot_copies(self):
        self.assertEqual(self.gate(), (0, 1))

    def test_superseded_snapshot_is_refused_as_retryable(self):
        # a rotation's settings apply between the frame's capture and its copy: nothing is copied, and the refusal says
        # "render again" (EAGAIN), not "retired" (ESTALE)
        self.assertEqual(self.gate(self.lib.begin), (errno.EAGAIN, 0))

    def test_snapshot_newer_than_the_authority_still_ends(self):
        snap = ctypes.create_string_buffer(65536)
        a = self.lib.make(snap)
        ctypes.c_uint64.from_buffer(snap, 0).value += 1   # the snapshot's epoch (first field) ahead of the authority's
        called = ctypes.c_int(-1)
        self.assertEqual((self.lib['with'](a, snap, ctypes.byref(called)), called.value), (errno.ESTALE, 0))

    def test_retired_authority_still_ends(self):
        self.assertEqual(self.gate(self.lib.retire), (errno.ESTALE, 0))

    def test_outcomes(self):
        o = self.lib.outcome
        self.assertEqual(o(1, 1, 0, 1, 1, 5, 0, 5), self.CREDITED)
        # copied, but the scene moved to a newer epoch during the frame: dropped, the next tick draws the new epoch
        self.assertEqual(o(1, 1, 0, 0, 1, 5, 0, 6), self.DROPPED)
        # copied while the lease changed, or with no newer epoch to explain the change: the lane ends as before
        self.assertEqual(o(1, 1, 0, 0, 0, 5, 0, 6), self.RETIRE)
        self.assertEqual(o(1, 1, 0, 0, 1, 5, 0, 5), self.RETIRE)
        self.assertEqual(o(1, 1, 0, 0, 1, 5, errno.ESTALE, 0), self.RETIRE)
        self.assertEqual(o(0, 1, 0, 0, 1, 5, 0, 6), self.RETIRE)
        # not copied: the module's own disposition decides
        self.assertEqual(o(1, 0, 1, 0, 0, 5, 0, 6), self.DROPPED)
        self.assertEqual(o(1, 0, 0, 0, 0, 5, 0, 6), self.RETIRE)
        # a frame newer than the authority (a re-made authority) and a frame with no epoch (host passes EPROTO) still end it
        self.assertEqual(o(1, 1, 0, 0, 1, 6, 0, 5), self.RETIRE)
        self.assertEqual(o(1, 1, 0, 0, 1, 0, errno.EPROTO, 6), self.RETIRE)

    def test_only_the_superseded_case_changed(self):
        """Every input against ownedSample's rule before this change: the one difference is a copied frame the scene outran."""
        o, changed = self.lib.outcome, 0
        epochs = (0, 1, 5, 6, 2**64 - 1)
        for authority in (0, 1):
            for copied in (0, 1):
                for retryable in (0, 1):
                    for same in (0, 1):
                        for lease in (0, 1):
                            for err in (0, errno.ESTALE):
                                for snap in epochs:
                                    for now in epochs:
                                        same_target = authority and not err and same and snap == now
                                        old = (self.CREDITED if copied and same_target else
                                               self.RETIRE if (not copied and not retryable) or (copied and not same_target)
                                               else self.DROPPED)
                                        new = o(authority, copied, retryable, same, lease, snap, err, now)
                                        if new != old:
                                            changed += 1
                                            self.assertEqual((old, new), (self.RETIRE, self.DROPPED))
                                            self.assertTrue(copied and authority and not err and lease and snap < now)
        self.assertGreater(changed, 0)


class Wiring(unittest.TestCase):
    def test_owned_sample_decides_by_the_outcome_rule(self):
        sample = body((FB / 'host_scene.m').read_text(), '- (void)ownedSample:')
        self.assertTrue('cv_owned_frame_outcome(' in sample, 'ownedSample does not decide by cv_owned_frame_outcome')
        self.assertFalse('Owned target changed during the copy' in sample, 'ownedSample still ends the lane on any target change')

    def test_owned_sample_wires_the_rule_exactly(self):
        text = (FB / 'host_scene.m').read_text()
        sample = body(text, '- (void)ownedSample:')
        flat = re.sub(r'\s+', ' ', sample)
        for need in ('retryable=!copied && [frameError.userInfo[@"owned_portrait_snapshot_retryable"] isEqual:@YES] && '
                     '[frameError.userInfo[@"owned_portrait_snapshot_lane_retired"] isEqual:@NO];',
                     'cv_owned_frame_outcome(authority,copied,retryable,[bridgeRow[@"same_target_after"] isEqual:@YES], '
                     '[bridgeRow[@"lease_valid_after"] isEqual:@YES],frameEpoch.unsignedLongLongValue,'
                     'epochError ?: (frameEpoch ? 0 : EPROTO),epochNow);',
                     'BOOL sameTarget=outcome==CV_OWNED_FRAME_CREDITED;',
                     'if (outcome==CV_OWNED_FRAME_RETIRE) [self endRenderLane:'):
            self.assertTrue(need in flat, 'ownedSample drifted from: ' + need[:70])
        end = body(text, '- (void)endRenderLane:')
        self.assertTrue('_followRenderEnded=YES' in end and 'frostline-render-lane ended' in end, 'endRenderLane no longer ends the lane loudly')
        gca = (GCA / 'genuine_ca_output.m').read_text()
        self.assertEqual(len(re.findall(r'cvLaneRetired\(&_currentRetired', gca)), 2, 'a lane retirement no longer says so')

    def test_owned_sample_says_when_frames_keep_being_dropped(self):
        sample = body((FB / 'host_scene.m').read_text(), '- (void)ownedSample:')
        self.assertTrue('frame superseded run=' in sample and 'owned_portrait_snapshot_superseded' in sample,
                        'a scene that keeps outrunning its frames would draw nothing without a word')

    def test_copy_gate_refusal_for_a_newer_epoch_is_retryable(self):
        text = (GCA / 'genuine_ca_output.m').read_text()
        render = body(text, '- (NSDictionary *)renderReservedRoot:')
        m = re.search(r'if\(e==EAGAIN && calls==0 && _portraitMode && _currentCalling && _currentMode\) \{(.*?)return nil;\}', render, re.S)
        self.assertTrue(m, 'the copy gate treats a newer epoch (EAGAIN) as fatal, or outside the owned lane')
        self.assertIn('_currentReadbackPending=YES;', m.group(1))
        self.assertIn('owned_portrait_snapshot_superseded', m.group(1))
        owned = body(text, '- (NSDictionary *)renderOwnedPortraitSceneSnapshot:')
        self.assertTrue('keep=_currentReadbackPending' in owned, 'renderOwnedPortraitSceneSnapshot no longer keeps a retryable lane')


if __name__ == '__main__':
    unittest.main()
