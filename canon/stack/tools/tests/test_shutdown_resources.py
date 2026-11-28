"""Shutdown observations never authorize eviction or hide unknown cleanup."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_shutdown as S
from _names import STATE_RUN_DIR


class Resources(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.run = self.state / STATE_RUN_DIR / 'r/20261114T211829Z-aaaa'
        self.run.mkdir(parents=True)
        prefix = str(self.state / 'dn-12345678/p')
        self.session: dict[str, Any] = dict(prefix=prefix, app_run=str(self.run))
        self.generation = 'a' * 64
        self.target = str(self.state / 'sr-aaaaaaaa/p/runtime-resources')
        self.source = str(self.state / 'protected/views' / self.generation / 'runtime-resources')
        self.mount = dict(mount_id='574', root=self.source, target=self.target)
        self.receipt = dict(stable_simulator_root=dict(path=self.target, generation=self.generation,
            state='mounted', named_by='generation', mount=self.mount.copy()), view_cache=dict(key=self.generation),
            resource_view=dict(view_root=prefix + '/runtime-resources',
                view_generation=dict(key=self.generation, home=str(Path(self.source).parent))))
        self.write()

    def write(self):
        (self.run / 'result.json').write_text(json.dumps(self.receipt))

    def inspect(self, rows=None, stopped=True):
        with patch.object(S, 'mount_census', return_value=[self.mount] if rows is None else rows):
            return S.inspect(self.state, self.session, self.run, stopped)

    def test_known_retained_cache_and_repeat(self):
        for _ in range(2):
            out = self.inspect()
            self.assertTrue(out['cleanup_verified'])
            self.assertEqual(out['private_mounts'], 'clean')
            self.assertEqual(out['retained_shared_caches'][0]['mount_id'], '574')

    def test_a_stable_view_fallback_receipt_is_verified_without_a_retained_cache(self) -> None:
        self.receipt['stable_simulator_root'] = dict(path=self.target, state='fallback', generation=self.generation,
            named_by='generation', reason='the mount helper refused rc 2: the shared stable view already has a mount')
        self.write()
        out = self.inspect(rows=[])   # nothing of this launch is mounted: it kept its private view
        self.assertTrue(out['cleanup_verified'])
        self.assertEqual(out['retained_shared_caches'], [])
        self.assertIn('private view', out['shared_cache_identity'])
        self.receipt['stable_simulator_root'].pop('reason')   # a fallback names its reason, or the receipt is not trusted
        self.write()
        self.assertFalse(self.inspect(rows=[])['cleanup_verified'])

    def test_a_launch_without_a_stable_root_is_verified_by_its_private_view(self) -> None:
        """the XCTest runner path (no lsd token, runner/launch.py) records no stable_simulator_root; its down is not a failure"""
        self.receipt['view_cache'] = dict(key=self.generation, state='reused', mount={'mount_id': '395'})
        for absent in (True, False):   # the key left out (as run.py writes it) and written as null
            with self.subTest(absent=absent):
                receipt: dict[str, Any] = self.receipt
                if absent:
                    receipt.pop('stable_simulator_root', None)
                else:
                    receipt['stable_simulator_root'] = None
                self.write()
                out = self.inspect(rows=[])
                self.assertTrue(out['cleanup_verified'], out)
                self.assertEqual(out['errors'], [])
                self.assertEqual(out['retained_shared_caches'], [])
                self.assertIn('no stable simulator root', out['shared_cache_identity'])
        self.receipt['view_cache']['state'] = 'mounted'
        self.write()
        self.assertTrue(self.inspect(rows=[])['cleanup_verified'])

    def test_a_launch_without_a_stable_root_still_needs_a_matching_private_view_and_clean_mounts(self) -> None:
        self.receipt.pop('stable_simulator_root')
        self.receipt['view_cache'] = dict(key=self.generation, state='reused')
        self.write()
        good = json.loads(json.dumps(self.receipt))
        self.assertTrue(self.inspect(rows=[])['cleanup_verified'])
        private = dict(self.mount, target=str(Path(self.state) / 'dn-12345678/p/runtime-resources'))
        self.assertFalse(self.inspect(rows=[private])['cleanup_verified'])   # its private mount is still there
        for label, edit in [('another cache key', lambda r: r['view_cache'].update(key='b' * 64)),
                            ('an unknown cache state', lambda r: r['view_cache'].update(state='stolen')),
                            ('no view cache', lambda r: r.pop('view_cache')),
                            ('another view root', lambda r: r['resource_view'].update(view_root='/elsewhere')),
                            ('another generation home', lambda r: r['resource_view']['view_generation'].update(home='/elsewhere')),
                            ('a malformed key', lambda r: [r['view_cache'].update(key='x'), r['resource_view']['view_generation'].update(key='x')])]:
            with self.subTest(label):
                broken = json.loads(json.dumps(good))
                edit(broken)
                self.receipt.clear()
                self.receipt.update(broken)
                self.write()
                out = self.inspect(rows=[])
                self.assertFalse(out['cleanup_verified'])
                self.assertEqual(out['errors'], ['run-receipt-or-cache-identity-unverified'])

    def test_reused_receipt_has_only_mount_id(self):
        self.receipt['stable_simulator_root'].update(state='reused', mount={'mount_id': '574'})
        self.write()
        self.assertTrue(self.inspect()['cleanup_verified'])

    def test_applied_overlay_reports_private_cleanup_and_reused_view(self) -> None:
        desired = {'display_host': 'b' * 64}
        self.session.update(dev_overlay={'requested': desired, 'applied': desired})
        self.receipt['dev_overlay'] = {'artifacts': desired, 'applied': desired}
        self.receipt['view_cache']['state'] = 'reused'
        stable = self.receipt.pop('stable_simulator_root')
        self.write()
        result = self.inspect()
        self.assertTrue(result['cleanup_verified'], result)
        self.assertEqual(result['retained_shared_caches'], [])
        self.assertEqual(result['private_mounts'], 'clean')
        self.assertFalse(self.inspect(stopped=False)['cleanup_verified'])
        self.receipt['stable_simulator_root'] = stable
        self.write()
        self.assertFalse(self.inspect()['cleanup_verified'])
        self.receipt.pop('stable_simulator_root')
        self.receipt['dev_overlay']['applied'] = {'display_host': 'c' * 64}
        self.write()
        self.assertFalse(self.inspect()['cleanup_verified'])

    def test_busy_private_and_runtime_survivor(self):
        private = dict(self.mount, target=self.session['prefix'] + '/runtime-resources')
        self.assertEqual(self.inspect([private, self.mount])['private_mounts'], 'remaining')
        self.assertFalse(self.inspect([private, self.mount])['cleanup_verified'])
        for state in (False, None):
            self.assertFalse(self.inspect(stopped=state)['cleanup_verified'])

    def test_state_on_its_own_mount(self):
        """canon4.36 (lab 2 on kit r2): mountinfo names a bind mount's root inside its source filesystem"""
        disk = dict(mount_id='40', root='/', target=str(self.state))             # a data disk mounted at the state
        on_disk = '/protected/views/%s/runtime-resources' % self.generation
        row = dict(self.mount, root=on_disk)
        self.assertEqual(S.fs_root([disk], self.source), on_disk)
        for receipt_mount in ({'mount_id': '574'}, dict(self.mount, root=on_disk)):
            self.receipt['stable_simulator_root'].update(state='reused' if len(receipt_mount) == 1 else 'mounted', mount=receipt_mount)
            self.write()
            out = self.inspect([disk, row])
            self.assertTrue(out['cleanup_verified'], out)
            self.assertEqual(out['retained_shared_caches'][0]['source'], self.source)
        bind = dict(mount_id='41', root='/home/u/lab-run/state', target=str(self.state))   # a bind-mounted lab state
        self.receipt['stable_simulator_root'].update(state='reused', mount={'mount_id': '574'})
        self.write()
        self.assertTrue(self.inspect([bind, dict(self.mount, root='/home/u/lab-run/state' + on_disk)])['cleanup_verified'])
        self.assertFalse(self.inspect([bind, self.mount])['cleanup_verified'])   # the unmapped path is no longer the root there
        self.assertFalse(self.inspect([disk, dict(self.mount, root='/elsewhere' + on_disk)])['cleanup_verified'])

    def test_state_without_kit_custody_skips_only_the_receipt_check(self):
        (self.run / 'result.json').write_text('bad')   # a lab-route receipt names views outside protected/
        with patch.object(S, 'mount_census', return_value=[]):
            out = S.inspect(self.state, self.session, self.run, True, custody=False)
            self.assertTrue(out['cleanup_verified'])
            self.assertEqual(out['errors'], [])
            self.assertIn('not-checked', out['shared_cache_identity'])
            self.assertFalse(S.inspect(self.state, self.session, self.run, None, custody=False)['cleanup_verified'])
        private = dict(self.mount, target=self.session['prefix'] + '/runtime-resources')
        with patch.object(S, 'mount_census', return_value=[private]):
            self.assertFalse(S.inspect(self.state, self.session, self.run, True, custody=False)['cleanup_verified'])
        self.assertFalse(self.inspect()['cleanup_verified'])   # with custody the bad receipt still fails

    def test_unknown_stale_and_malformed_receipts(self):
        for key, value in [('root', '/unrelated'), ('target', self.target + '/child')]:
            with self.subTest(key=key):
                self.assertFalse(self.inspect([dict(self.mount, **{key: value})])['cleanup_verified'])
        # canon4.37.7.1: the same mount seen from another mount namespace (the launch tree's, #792) has another ID: verified,
        # and the ID reported is the one of the namespace that was read
        out = self.inspect([dict(self.mount, mount_id='846')])
        self.assertTrue(out['cleanup_verified'], out)
        self.assertEqual(out['retained_shared_caches'][0]['mount_id'], '846')
        (self.run / 'result.json').write_text('bad')
        self.assertFalse(self.inspect()['cleanup_verified'])
        (self.run / 'result.json').unlink()
        self.assertFalse(self.inspect([])['cleanup_verified'])

    def test_inspection_failure_and_unrelated_device_not_exposed(self):
        with patch.object(S, 'mount_census', side_effect=PermissionError):
            out = S.inspect(self.state, self.session, self.run, True)
            self.assertFalse(out['cleanup_verified'])
            self.assertEqual(out['private_mounts'], 'unknown')
        other = dict(self.mount, target=str(self.state / 'dn-87654321/p/runtime-resources'))
        out = self.inspect([self.mount, other])
        self.assertTrue(out['cleanup_verified'])
        self.assertNotIn('87654321', json.dumps(out))
        self.assertEqual(other['target'], str(self.state / 'dn-87654321/p/runtime-resources'))

    def test_wrong_run_mapping_or_generation_fails(self):
        self.session['app_run'] = str(self.run) + '-old'
        self.assertFalse(self.inspect()['cleanup_verified'])
        self.session['app_run'] = str(self.run)
        self.receipt['resource_view']['view_generation']['key'] = 'b' * 64
        self.write()
        self.assertFalse(self.inspect()['cleanup_verified'])


class PublicPaths(unittest.TestCase):
    setUp = Resources.setUp
    write = Resources.write
    def cli(self, state='ended'):
        import ast
        import time
        import types
        source = Path(__file__).resolve().parents[1] / 'frostline_core.py'
        names = {'shutdown_resources', 'Fail', 'reap_dead_session'} | {'stop_requester', '_proc_ppid_uid', '_proc_comm', '_why_text', 'note_stop', 'session_started', '_epoch_text', 'down_mismatch', '_down_addressed', '_standby_claim_held', '_down_ask', 'STOP_REQUESTS', 'STOP_REQUESTS_MAX_BYTES'}
        nodes = [n for n in ast.parse(source.read_text()).body if getattr(n, 'name', None) in names
                 or (isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', None) in names)]
        session = dict(self.session, id='selected', run=str(self.run), state=state, t_up=0)
        ns = dict(json=json, Path=Path, R=self.state, STATE=self.state, time=time, os=__import__('os'),
            roots=lambda s: [s['prefix']], own_app_run=lambda s: self.run, _run_created=lambda p: 1,
            read_session=lambda: session, supervisor_alive=lambda s: False, RUN_OWNER_ONLY=False,
            killrun=lambda s, sig: [], reap_leftovers=lambda s: ([], []), release_dead_mounts=lambda s: None,
            cmd_status_config=lambda: {}, DEVICE='selected', BG_DEVICE='bgcache', RECIPE=self.state / 'missing',
            _device_host=lambda s: None, _shared_cache_state=lambda *a: {},
            _keep_audio=lambda s: None, app_pid=lambda s: None, _drop_launch_secrets=lambda s: None, _sweep_launch_secrets=lambda: None,
            write_session=lambda *a, **k: None, _comm=lambda p: b'', T_START=time.time(),
            _learn_services_at_down=lambda *a: None, _trace_abort=lambda s: None,
            _cache_reorder_kick=lambda: {'state': 'scheduled', 'kind': 'cache-builder'},
            _bg_release_if_due=lambda: None, _bg_hold=lambda: None,
            stop_execs=lambda **k: [], require_read=lambda s, device=None: s,
            re=__import__('re'), contextlib=__import__('contextlib'), CALLER=None, sys=__import__('sys'),
            math=__import__('math'), stat=__import__('stat'), fcntl=__import__('fcntl'),
            _pool_down_cancel=lambda *_: (session, None), _pool_request_refill=lambda *a: None)
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'), ns)
        from frostline_commands.host import Host
        from frostline_commands.lifecycle import down

        ns['cmd_down'] = lambda args: down(args, Host(ns, entry_file=str(source)))
        return ns, types.SimpleNamespace(timeout=1)

    def status(self, namespace: dict[str, object]) -> dict[str, object]:
        from frostline_commands.host import Host
        from frostline_commands.status import StatusArgs, run

        return run(StatusArgs(), Host(namespace))

    def test_actual_public_down_status_and_repeat(self):
        ns, args = self.cli()
        with patch.object(S, 'mount_census', return_value=[self.mount]):
            for _ in range(2):
                out = ns['cmd_down'](args)
                self.assertTrue(out['ok'])
                self.assertTrue(out['shutdown_resources']['runtime_stopped'])
            self.assertEqual(self.status(ns)['shutdown_resources'], out['shutdown_resources'])

    def test_active_dead_supervisor_and_cache_builder_separate(self):
        ns, args = self.cli('running')
        with patch.object(S, 'mount_census', return_value=[self.mount]):
            out = ns['cmd_down'](args)
        self.assertTrue(out['ok'])
        self.assertEqual(out['order_records']['kind'], 'cache-builder')
        self.assertTrue(out['shutdown_resources']['runtime_stopped'])

    def test_public_ended_label_not_cleanup_and_status_denied(self):
        ns, args = self.cli()
        with patch.object(S, 'mount_census', side_effect=PermissionError):
            self.assertFalse(ns['cmd_down'](args)['ok'])
        def denied(*args):
            raise ns['Fail']('cleanup-failed', 'denied')
        ns['killrun'] = denied
        with patch.object(S, 'mount_census', return_value=[self.mount]):
            out = self.status(ns)['shutdown_resources']
            assert isinstance(out, dict)
            self.assertIsNone(out['runtime_stopped'])
            self.assertFalse(out['cleanup_verified'])

    def assert_unverified(self, rows=None):
        ns, args = self.cli()
        with patch.object(S, 'mount_census', return_value=[self.mount] if rows is None else rows):
            out = ns['cmd_down'](args)
        self.assertFalse(out['ok'])
        self.assertTrue(out['shutdown_resources']['runtime_stopped'])
        self.assertFalse(out['shutdown_resources']['cleanup_verified'])
        self.assertTrue(out['shutdown_resources']['errors'])

    def test_private_and_dns_aliases_cannot_hide_mounts(self):
        other = self.state / 'dn-87654321'
        other.mkdir()
        private = Path(self.session['prefix']).parent
        private.symlink_to(other, target_is_directory=True)
        self.assert_unverified([self.mount, dict(self.mount, target=str(other / 'p/runtime-resources'))])
        private.unlink()
        dns = self.state / 'arm-dnssd'
        dns.symlink_to(other, target_is_directory=True)
        self.assert_unverified([self.mount, dict(self.mount,
            target=str(other / 'task7-dn-12345678/runtime-resources'))])

    def test_receipt_and_run_ancestry_aliases_refused(self):
        receipt = self.run / 'result.json'
        foreign = self.state / 'foreign.json'
        receipt.rename(foreign)
        receipt.symlink_to(foreign)
        self.assert_unverified()
        receipt.unlink()
        foreign.rename(receipt)
        moved = self.state / 'foreign-run'
        self.run.rename(moved)
        self.run.symlink_to(moved, target_is_directory=True)
        self.assert_unverified()

    def test_receipt_contradictions_and_malformed_shapes_are_structured(self):
        original = json.dumps(self.receipt)
        cases = [
            ('name-without-key', lambda r: r['stable_simulator_root'].update(named_by='ls_content_key')),
            ('wrong-name-basis', lambda r: r.update(ls_content_key='a' * 64)),
            ('mounted-omissions', lambda r: r['stable_simulator_root'].update(mount={'mount_id': '574'})),
            ('view-source', lambda r: r['view_cache'].update(mount={'mount_id': '511', 'root': '/other',
                'target': self.session['prefix'] + '/runtime-resources'})),
            ('view-target', lambda r: r['view_cache'].update(mount={'mount_id': '511', 'root': self.source,
                'target': '/other-device'})),
        ]
        for label, change in cases:
            with self.subTest(label=label):
                self.receipt = json.loads(original)
                change(self.receipt)
                self.write()
                self.assert_unverified()
        for value in ([], None, 'bad', 7):
            for field in ('stable_simulator_root', 'resource_view', 'view_cache', 'stable_mount', 'view_mount'):
                with self.subTest(value=value, field=field):
                    self.receipt = json.loads(original)
                    if field == 'stable_mount':
                        self.receipt['stable_simulator_root']['mount'] = value
                    elif field == 'view_mount':
                        self.receipt['view_cache']['mount'] = value
                    else:
                        self.receipt[field] = value
                    self.write()
                    self.assert_unverified()

    def test_private_historical_mount_id_does_not_require_remaining_mount(self):
        self.receipt['view_cache']['mount'] = dict(mount_id='511', root=self.source,
            target=self.session['prefix'] + '/runtime-resources')
        self.write()
        ns, args = self.cli()
        with patch.object(S, 'mount_census', return_value=[self.mount]):
            self.assertTrue(ns['cmd_down'](args)['ok'])

    def test_utf8_byte_limit_refuses_public_receipt(self):
        self.receipt['padding'] = '\u00e9' * (3 * 1024 * 1024)
        (self.run / 'result.json').write_text(json.dumps(self.receipt, ensure_ascii=False), encoding='utf-8')
        self.assert_unverified()

    def test_bounded_reader_counts_bytes_and_rejects_bad_utf8(self):
        path = self.run / 'bounded'
        path.write_bytes('\u00e9\u00e9'.encode('utf-8'))
        self.assertEqual(S.read_bounded(path, 4), '\u00e9\u00e9')
        with self.assertRaises(ValueError):
            S.read_bounded(path, 3)
        path.write_bytes(b'\xff')
        with self.assertRaises(ValueError):
            S.read_bounded(path, 4)


if __name__ == '__main__':
    unittest.main()
