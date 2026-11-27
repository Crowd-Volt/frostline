"""lab 2 t160: structure of the #852 scene-client getter after the round 7 review (text-level; runtime Objective-C cannot run on the host).
Each test pins one of the four defects: the getter captures the identity and key once and the worker resolves the captured identity
(rebind), publication has its own handler and the group leave is the outermost finally (stranded reservation), the instance description
comes from the genuine handle with no fallback (missing evidence), and every caller waits on the attempt's group (concurrent getters)."""
import re
import unittest
from pathlib import Path

SRC = (Path(__file__).resolve().parents[4] / 'runtime/demoapp-launch/text_input.m').read_text()


def body(name):
    i = SRC.index(name)
    j = SRC.index('\nstatic ', i + 10)
    return SRC[i:j]


class SceneClientRework(unittest.TestCase):
    def test_rebind_resolver_uses_the_captured_identity(self):
        resolver = body('static id fsc_resolve_scene(id scene, id ident, NSString *sid) {')
        self.assertNotIn('definition.clientIdentity', resolver)
        self.assertNotIn('valueForKeyPath', resolver)
        getter = body('static id fsc_client_handle(id scene, SEL _cmd) {')
        self.assertIn('key = [[ident description] copy]', getter)
        self.assertIn('fsc_work(scene, ident, sid, key, grp)', getter)

    def test_rebind_key_is_checked_again_after_the_wait(self):
        getter = body('static id fsc_client_handle(id scene, SEL _cmd) {')
        self.assertLess(getter.index('dispatch_group_wait'), getter.index('![now isEqualToString:key]'))
        self.assertLess(getter.index('![now isEqualToString:key]'), getter.rindex('fsc_ready_for(scene, key)'))

    def test_publication_has_its_own_handler_and_the_leave_is_outermost(self):
        work = body('static void fsc_work(id scene, id ident, NSString *sid, NSString *key, dispatch_group_t grp) {')
        self.assertEqual(work.count('@finally'), 1)
        self.assertIn('removeObjectForKey:key', work)
        self.assertGreater(work.index('@finally'), work.index('removeObjectForKey:key'))
        self.assertGreater(work.index('dispatch_group_leave(grp)'), work.index('@finally'))
        self.assertEqual(work.count('dispatch_group_leave'), 1)

    def test_instance_description_comes_from_the_genuine_handle_with_no_fallback(self):
        inst = body('static NSString *fsc_instance_desc(id proxy) {')
        self.assertIn('@"real"', inst)
        self.assertNotIn('@"description"', inst)
        self.assertIn('return d.length ? d : nil;', inst)

    def test_a_sibling_guests_pid_counts_as_alive_under_the_signal_scope(self):
        """#1049: the scene's client is another guest, so kill(pid, 0) answers EPERM while it lives."""
        ready = body('static id fsc_ready_for(id scene, NSString *key) {')
        self.assertIn('(kill((pid_t)pid, 0) == 0 || errno == EPERM)', ready)

    def test_every_caller_waits_on_the_attempts_group(self):
        getter = body('static id fsc_client_handle(id scene, SEL _cmd) {')
        self.assertIn('dispatch_group_wait(grp', getter)
        self.assertNotIn('dispatch_semaphore', getter)
        self.assertIn('rec[4]', getter)          # a later caller joins the running attempt's group
        self.assertIn('dispatch_once', body('static dispatch_queue_t fsc_queue_get(void) {'))

    def test_review_f1_attempt_age_bounds_later_callers_and_abandons_old_attempts(self):
        getter = body('static id fsc_client_handle(id scene, SEL _cmd) {')
        self.assertIn('FSC_ABANDON_MS', getter)
        self.assertIn('left > 0 ? dispatch_time(DISPATCH_TIME_NOW, (int64_t)(left * NSEC_PER_MSEC)) : DISPATCH_TIME_NOW', getter)
        self.assertIn('#define FSC_ABANDON_MS 10000', SRC)
        self.assertIn('a failed entry is not cached', SRC)
        self.assertNotIn('retried once', SRC)

    def test_review_f2_a_scene_that_is_not_hosted_never_reaches_the_map_or_the_queue(self):
        getter = body('static id fsc_client_handle(id scene, SEL _cmd) {')
        pred = body('static BOOL fsc_is_hosted(NSString *sid, NSString *idesc) {')
        self.assertIn('UIHostedScene-', pred)
        self.assertIn('xpcservice<', pred)
        gate = getter.index('fsc_is_hosted(sid, key)')
        for later in ('fsc_ready_for(scene, key)', '@synchronized (scene)', 'fsc_queue_get()', 'dispatch_group_create'):
            self.assertLess(gate, getter.index(later), later)        # the filter runs first, on the caller's thread
        self.assertIn('fsc_is_hosted(sid, idesc)', body('static id fsc_resolve_scene(id scene, id ident, NSString *sid) {'))

    def test_leftovers_are_gone(self):
        self.assertNotIn('fsc_pid_start', SRC)
        self.assertNotIn('the cache entry (association): {proxy', SRC)


if __name__ == '__main__':
    unittest.main()
