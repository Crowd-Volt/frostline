"""xct-dyld-cache-2 (F1): a carry's check and copy hold no namespace lock; one carry per key; only the publication is locked.
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest test_dyld_carry_lock (from runtime/ui-runtime-inputs).

Before: carry() held the account's exclusive dyld namespace lock from donor selection to publication, so during a copy-carry
(MEASURED lab 5: 3124 MB, 29.9 s) every other launch was refused admission as busy and ran uncached, plain launches included.
A carrier here is a forked process paused inside its copy (the first file it places), as a 3 GB copy is.
"""
import fcntl
import json
import multiprocessing
import os
import shutil
import signal
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import dyld_cache as cache
import test_dyld_cache_cross_mount as xm


class CarryLock(unittest.TestCase):
    def setUp(self):
        xm.CrossMountCarry.setUp(self)   # a published generation (self.gen) and its view
        self.new = dict(self.gen, view='xct-view')
        self.final = self.root / cache.key(self.new)
        self.ctx = multiprocessing.get_context('fork')
        self.copying = self.ctx.Event()
        signals = tempfile.TemporaryDirectory()   # resume is a file: a killed waiter on an Event would hang its set()
        self.addCleanup(signals.cleanup)
        self.resume_file = Path(signals.name) / 'resume'
        self.outcome = Path(signals.name) / 'outcome'
        self.carrier = None
        self.addCleanup(self.stop_carrier)

    admit = xm.CrossMountCarry.admit

    def carry(self, gen=None, wait_s=None):
        return cache.carry(self.root, gen or self.new, cache._file_sha256, lambda *_: None, [], self.view, wait_s=wait_s)

    def start_carrier(self):
        """A process carrying self.new from a donor on another mount, paused at its first copied file until self.resume."""
        place = cache.store_carry.place

        def paused(src, dst, copy):
            self.copying.set()
            deadline = time.monotonic() + 20
            while not self.resume_file.exists():
                if time.monotonic() > deadline:
                    raise TimeoutError('the test did not resume the copy')
                time.sleep(0.01)
            return place(src, dst, copy)

        def run():
            try:
                with xm.across(self.directory), mock.patch.object(cache.store_carry, 'place', paused):
                    result = self.carry()
            except Exception as error:
                self.outcome.write_text(repr(error))
                os._exit(1)
            self.outcome.write_text(json.dumps(result, default=str))
            os._exit(0 if result['state'] == 'carried' and result['copied'] else 3)

        self.carrier = self.ctx.Process(target=run)
        self.carrier.start()
        self.assertTrue(self.copying.wait(20), 'the carrier never reached its copy')

    def resume(self):
        self.resume_file.touch()

    def stop_carrier(self):
        self.resume()
        if self.carrier is not None:
            self.carrier.join(20)
            if self.carrier.is_alive():
                self.carrier.kill()
                self.carrier.join()

    def partials(self):
        return sorted(p.name for p in self.root.iterdir() if '.carry-' in p.name or p.name.endswith('.carrying'))

    def test_a_second_launch_of_the_key_waits_for_the_carry_and_does_not_copy(self):
        self.start_carrier()
        out, copies = {}, []
        real = cache.store_carry.place

        def counted(*a):
            copies.append(a)
            return real(*a)

        def second():
            with xm.across(self.directory), mock.patch.object(cache.store_carry, 'place', counted):
                out['result'] = self.carry()

        waiter = threading.Thread(target=second)
        waiter.start()
        time.sleep(0.5)
        self.assertTrue(waiter.is_alive(), 'the second launch did not wait: %s' % out)
        self.resume()
        waiter.join(30)
        self.carrier.join(30)
        self.assertEqual(self.carrier.exitcode, 0)
        self.assertEqual(out['result']['state'], 'already-published')
        self.assertGreater(out['result']['waited_s'], 0.4)
        self.assertEqual(copies, [])
        self.assertEqual(self.admit(self.new, read_only=True)['key'], self.final.name)
        self.assertEqual(self.partials(), [])   # no staging folder, no lock file left

    def test_a_build_waits_for_each_lock_that_it_takes(self):
        """an admission that has to move a cache takes a second lock, and a carry one to publish"""
        real, asked = cache._cache_lock, []

        def lock(root, mode=cache.fcntl.LOCK_EX, *, timeout=None):
            if mode == cache.fcntl.LOCK_EX and timeout:   # 0: a clean-up that is left out when somebody is there
                asked.append(timeout)
            return real(root, mode, timeout=timeout)
        moved = [cache.MovedCache('moved'), {'key': 'k'}]
        for wait_s, want in ((None, cache.LAUNCH_LOCK_WAIT_S), (cache.BUILD_LOCK_WAIT_S, cache.BUILD_LOCK_WAIT_S)):
            with mock.patch.object(cache, '_cache_lock', lock), mock.patch.object(cache, '_admit', side_effect=list(moved)), mock.patch.object(cache, 'note_kit'):
                cache.admit(self.root, self.new, None, None, [], self.view, lock_wait_s=wait_s)
            self.assertEqual(asked, [want])
            asked.clear()
        for wait_s, want in ((None, cache.store_carry.PUBLISH_LOCK_WAIT_S), (cache.BUILD_LOCK_WAIT_S, cache.BUILD_LOCK_WAIT_S)):
            gen = dict(self.new, view='view-%s' % want)
            with xm.across(self.directory), mock.patch.object(cache, '_cache_lock', lock):
                result = cache.carry(self.root, gen, cache._file_sha256, lambda *_: None, [], self.view, lock_wait_s=wait_s)
            self.assertEqual((result['state'], asked), ('carried', [want]))
            asked.clear()

    def test_a_plain_admission_during_a_carry_is_not_busy(self):
        self.start_carrier()
        started = time.monotonic()
        admitted = self.admit(read_only=True)   # the plain view's published key; before F1: CacheBusy after 0.5 s
        self.assertEqual(admitted['key'], self.directory.name)
        self.assertLess(time.monotonic() - started, cache.LAUNCH_LOCK_WAIT_S)
        self.assertTrue(self.carrier.is_alive())
        self.assertFalse(self.final.exists())
        self.resume()
        self.carrier.join(30)
        self.assertEqual(self.carrier.exitcode, 0)

    def test_a_carry_killed_mid_copy_publishes_nothing_and_frees_the_key(self):
        self.start_carrier()
        os.kill(self.carrier.pid, signal.SIGKILL)   # the process this test started
        self.carrier.join(20)
        self.assertEqual(self.carrier.exitcode, -signal.SIGKILL)
        self.assertFalse(self.final.exists())   # no half-published key
        left = self.partials()
        self.assertTrue([n for n in left if n.startswith('%s.carry-%d-' % (self.final.name, self.carrier.pid))], left)
        with xm.across(self.directory):
            result = self.carry(wait_s='0')   # no wait: the dead carrier's lock is free
        self.assertEqual(result['state'], 'carried')
        self.assertEqual(result['waited_s'], 0)
        self.assertEqual(self.partials(), [])   # its partial reaped, its lock file gone
        self.assertEqual(self.admit(self.new, read_only=True)['key'], self.final.name)

    def test_a_wait_past_its_limit_runs_uncached(self):
        self.assertEqual(cache.store_carry.carry_wait_s(None), 180.0)
        self.start_carrier()
        started = time.monotonic()
        with self.assertRaisesRegex(cache.CacheBusy, 'carried this generation for over'):
            self.carry(wait_s='0.6')
        self.assertLess(abs(time.monotonic() - started - 0.6), 0.5)
        self.assertFalse(self.final.exists())
        self.resume()
        self.carrier.join(30)
        self.assertEqual(self.carrier.exitcode, 0)   # the carrier is unaffected
        self.assertEqual(self.admit(self.new, read_only=True)['key'], self.final.name)

    def test_a_launch_beside_a_paused_carry_goes_on_at_once_when_told_not_to_wait(self):
        # `up` pauses the background job and passes 0 (up_effects.start_supervisor); the job goes on when that launch is up
        self.start_carrier()
        os.kill(self.carrier.pid, signal.SIGSTOP)   # the process this test started, as systemd's freeze leaves it
        self.addCleanup(lambda: self.carrier.is_alive() and os.kill(self.carrier.pid, signal.SIGCONT))
        self.resume()   # it would go on if it could
        started = time.monotonic()
        with self.assertRaises(cache.CacheBusy):
            self.carry(wait_s='0')
        self.assertLess(time.monotonic() - started, 2)
        self.assertFalse(self.final.exists())
        os.kill(self.carrier.pid, signal.SIGCONT)
        self.carrier.join(30)
        self.assertEqual(self.carrier.exitcode, 0)
        self.assertEqual(self.admit(self.new, read_only=True)['key'], self.final.name)   # the next launch has the cache

    def test_the_donor_is_leased_while_it_is_copied(self):
        self.start_carrier()
        with mock.patch.object(cache, 'KEEP_GENERATIONS', 0), mock.patch.dict(os.environ, {'FROSTLINE_DYLD_PRUNE_KEEP_ROLLBACK': '0'}):
            self.assertEqual(cache.prune(self.root, '1' * 64), [])   # it would retire the donor, but the carry leases it
        self.assertTrue(self.directory.is_dir())
        self.resume()
        self.carrier.join(30)
        self.assertEqual(self.carrier.exitcode, 0)
        receipt = json.loads((self.final / 'receipt.json').read_text())
        self.assertEqual(receipt['carried']['from'], self.directory.name)

    def test_a_donor_replaced_mid_copy_refuses_the_carry(self):
        self.start_carrier()
        aside = self.directory.with_name('aside')
        os.rename(self.directory, aside)   # another tree under the donor's name (a raw rename: the lease only stops retire and the store)
        shutil.copytree(aside, self.directory, symlinks=True)
        self.resume()
        self.carrier.join(30)
        self.assertEqual(self.carrier.exitcode, 1)
        self.assertIn('cache donor changed before publication', self.outcome.read_text())
        self.assertFalse(self.final.exists())
        self.assertEqual(self.partials(), [])

    def test_a_waiter_sees_the_published_key_while_an_admission_holds_the_shared_lock(self):
        self.start_carrier()
        self.resume()
        self.carrier.join(30)
        self.assertEqual(self.carrier.exitcode, 0)
        with cache._cache_lock(self.root, fcntl.LOCK_SH):   # as the carrier's own admission does while it hashes the new copy
            self.assertEqual(self.carry()['state'], 'already-published')

    def test_a_late_arrival_does_not_carry_beside_a_woken_waiter(self):
        """The holder unlinks the lock file before it lets go: a waiter woken on the old file must move to the new one, or a launch
        arriving later (which creates a new file) would carry the same key at the same time."""
        key = 'a' * 64
        holding, release, inside, leave = (threading.Event() for _ in range(4))

        def holder():
            with cache.store_carry.key_lock(self.root, key, 5, cache.CacheBusy):
                holding.set()
                release.wait(10)

        def waiter():
            with cache.store_carry.key_lock(self.root, key, 10, cache.CacheBusy):
                inside.set()
                leave.wait(10)

        threads = [threading.Thread(target=holder), threading.Thread(target=waiter)]
        threads[0].start()
        self.assertTrue(holding.wait(5))
        threads[1].start()
        time.sleep(0.3)   # the waiter has opened the holder's file
        release.set()
        self.assertTrue(inside.wait(5))
        try:
            with self.assertRaises(cache.CacheBusy):
                with cache.store_carry.key_lock(self.root, key, 0, cache.CacheBusy):
                    pass
        finally:
            leave.set()
            for t in threads:
                t.join(10)
        self.assertEqual(self.partials(), [])

    def test_a_dead_carriers_lock_file_is_reaped_and_a_held_one_kept(self):
        stale = self.root / ('.%s.carrying' % ('b' * 64))
        stale.touch()
        with cache.store_carry.key_lock(self.root, 'c' * 64, 0, cache.CacheBusy):
            with xm.across(self.directory):
                self.assertEqual(self.carry()['state'], 'carried')
            self.assertFalse(stale.exists())
            self.assertTrue((self.root / ('.%s.carrying' % ('c' * 64))).exists())

    def test_an_admission_gives_up_after_its_budget(self):
        held, done = self.ctx.Event(), Path(self.resume_file.parent) / 'done'

        def hold():
            with cache._cache_lock(self.root):
                held.set()
                while not done.exists():
                    time.sleep(0.01)
            os._exit(0)

        holder = self.ctx.Process(target=hold)
        holder.start()
        try:
            self.assertTrue(held.wait(10))
            started = time.monotonic()
            with self.assertRaisesRegex(cache.CacheBusy, 'namespace is busy'):
                self.admit(read_only=True)
            self.assertLess(time.monotonic() - started, cache.LAUNCH_LOCK_WAIT_S + 0.5)
        finally:
            done.touch()
            holder.join(10)

    def test_retire_keeps_its_lease_through_the_rename(self):
        """A carry leases its donor without the namespace lock: a prune between its lease check and its rename must still hold it."""
        at_rename, go, out = threading.Event(), threading.Event(), {}
        real = os.rename

        def slow(src, dst, *a, **k):
            if str(src) == str(self.directory):
                at_rename.set()
                go.wait(5)
            return real(src, dst, *a, **k)

        with mock.patch.object(os, 'rename', slow):
            retire = threading.Thread(target=lambda: out.setdefault('r', cache._retire(self.directory, cache._instance(self.directory))))
            retire.start()
            try:
                self.assertTrue(at_rename.wait(5))
                with self.assertRaises(BlockingIOError):
                    cache._generation_lock(self.directory, fcntl.LOCK_SH)
            finally:
                go.set()
                retire.join(10)
        self.assertEqual(out['r'], '')
        self.assertFalse(self.directory.exists())

    def test_a_refused_donor_is_released_at_once_and_the_donor_before_prune(self):
        bad = self.root / ('e' * 64)   # a newer candidate whose receipt names another key: refused
        shutil.copytree(self.directory, bad, symlinks=True)
        later = time.time() + 60
        os.utime(bad, (later, later))
        self.start_carrier()
        fd = cache._generation_lock(bad, fcntl.LOCK_EX)   # free while the good donor is still being copied
        os.close(fd)
        self.resume()
        self.carrier.join(30)
        self.assertEqual(self.carrier.exitcode, 0)
        self.assertIn('invalid donor receipt', ' '.join(json.loads(self.outcome.read_text())['refused']))
        shutil.rmtree(bad)
        with mock.patch.object(cache, 'KEEP_GENERATIONS', 1), mock.patch.dict(os.environ, {'FROSTLINE_DYLD_PRUNE_KEEP_ROLLBACK': '0'}):
            other = dict(self.gen, view='third-view')
            result = self.carry(other)   # same mount: a link carry from the newest donor, then prune keeps only its own key
        self.assertEqual(result['state'], 'carried')
        self.assertTrue(set(result['pruned']) >= {self.directory.name, self.final.name}, result['pruned'])   # its donor too

    def test_the_start_reap_does_not_wait_on_an_admission(self):
        holding, first = threading.Event(), []
        real = cache.store_carry.place

        def admission():   # an admission holds the shared lock while it hashes a new copy
            with cache._cache_lock(self.root, fcntl.LOCK_SH):
                holding.set()
                time.sleep(1.0)

        def placed(*a):
            first.append(time.monotonic())
            return real(*a)

        shared = threading.Thread(target=admission)
        shared.start()
        self.assertTrue(holding.wait(5))
        started = time.monotonic()
        try:
            with xm.across(self.directory), mock.patch.object(cache.store_carry, 'place', placed):
                result = self.carry()
        finally:
            shared.join(10)
        self.assertEqual(result['state'], 'carried')   # its publication waited for the admission
        self.assertLess(first[0] - started, 0.3)   # the copy began at once: the reap was skipped, not waited for

    def test_a_waiter_returns_once_the_key_is_published(self):
        holding, release = threading.Event(), threading.Event()

        def holder():   # a carrier still pruning after it published
            with cache.store_carry.key_lock(self.root, self.final.name, 5, cache.CacheBusy):
                holding.set()
                release.wait(10)

        t = threading.Thread(target=holder)
        t.start()
        try:
            self.assertTrue(holding.wait(5))
            self.final.mkdir()
            started = time.monotonic()
            self.assertEqual(self.carry()['state'], 'already-published')
            self.assertLess(time.monotonic() - started, 1.0)
        finally:
            release.set()
            t.join(10)

    def test_a_waiter_that_sees_the_key_waits_out_the_carriers_prune(self):
        holding, release, pruning = threading.Event(), threading.Event(), threading.Event()

        def carrier():   # published, still holding the namespace lock for its prune
            with cache.store_carry.key_lock(self.root, self.final.name, 5, cache.CacheBusy):
                with cache._cache_lock(self.root):
                    self.final.mkdir()
                    holding.set()
                    time.sleep(1.0)
                pruning.set()
                release.wait(10)

        t = threading.Thread(target=carrier)
        t.start()
        try:
            self.assertTrue(holding.wait(5))
            self.assertEqual(self.carry()['state'], 'already-published')
            self.assertTrue(pruning.is_set())   # it returned only once the prune let go: its admission is not refused as busy
        finally:
            release.set()
            t.join(10)

    def test_a_donor_whose_folder_moved_under_its_lease_is_refused(self):
        def swapped(path, mode):   # the lease lands on the old folder, then another tree takes the name
            fd = cache._generation_lock(path, mode)
            os.rename(path, path.with_name('aside'))
            path.mkdir()
            return fd

        fds = len(os.listdir('/proc/self/fd'))
        with self.assertRaisesRegex(ValueError, 'moved while it was leased'):
            cache.store_carry.lease_donor(self.directory, swapped, cache._instance)
        self.assertEqual(len(os.listdir('/proc/self/fd')), fds)

    def test_a_builds_start_waits_for_the_lock_and_a_persons_does_not(self):
        """MEASURED 12-25 on two machines: a build's start was refused as busy after half a second, and the build was a failed one"""
        held, go = self.ctx.Event(), self.ctx.Event()

        def hold():
            with cache._cache_lock(self.root):   # as a start that repairs the cache, or root that moves it into the store
                held.set()
                go.wait(30)
        holder = self.ctx.Process(target=hold)
        holder.start()
        self.addCleanup(holder.join, 20)
        self.addCleanup(go.set)
        self.assertTrue(held.wait(20))
        started = time.monotonic()
        with self.assertRaises(cache.CacheBusy):
            self.admit()
        self.assertLess(time.monotonic() - started, 5)
        timer = threading.Timer(1.5, go.set)
        timer.start()
        self.addCleanup(timer.join)
        started = time.monotonic()
        self.assertEqual(self.admit(lock_wait_s=cache.BUILD_LOCK_WAIT_S)['key'], self.directory.name)
        self.assertGreater(time.monotonic() - started, 1)   # it did wait
        self.assertGreater(cache.BUILD_LOCK_WAIT_S, 60)

    def test_the_wait_switch(self):
        for value, want in (('0', 0.0), ('12.5', 12.5), ('-3', 0.0), ('soon', 180.0), ('inf', 180.0), ('nan', 180.0), ('9999', 600.0), ('', 180.0)):
            self.assertEqual(cache.store_carry.carry_wait_s(value), want)


if __name__ == '__main__':
    unittest.main()
