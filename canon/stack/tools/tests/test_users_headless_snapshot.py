"""lab 4 L4-0251 (review #6, #459 b): `frostline test --headless` runs a member's bundle from the private snapshot of the
member-made archive, never from the live staged tree that a link can be added to after the readability check."""
from _scratch import scratch_dir
import argparse
import json
import os
import pwd
import tarfile
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
os.environ['FROSTLINE_HOME'] = str(TOOLS.parent)                     # frostline_test resolves the kit at import
os.environ['FROSTLINE_STATE'] = scratch_dir(prefix='lab-l4-0251-')
os.environ['FROSTLINE_NSGUARD'] = '1'   # canon4.37.7.1 (#792): as inside the namespace helper (no sudo re-run in a unit test)
import frostline_users as U   # noqa: E402
import frostline_exec as E    # noqa: E402

ME = pwd.getpwuid(os.getuid()).pw_name


class HeadlessSnapshot(unittest.TestCase):
    def test_headless_target_comes_from_the_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            staged = d / 'stage' / 'xproducts'            # what the client staged as the member
            bundle = staged / 'Logic.xctest'
            bundle.mkdir(parents=True)
            (bundle / 'Info.plist').write_text('member bytes')
            with tarfile.open(str(staged) + '.fl-input.tar', 'w', dereference=True) as tf:   # the client's archive
                tf.add(staged, arcname=staged.name)
            outside = d / 'outside'
            outside.write_text('service-readable decoy')
            canon = d / 'canon'
            canon.mkdir()
            (canon / 'core.json').write_text('{}')         # no XCTest files: test_main stops right after taking its inputs
            outs = U.Outputs(ME, d / 'outputs')
            fl = types.SimpleNamespace(USERS=U, CALLER=ME, CANON=str(canon), R=str(d))
            seen, cleanups = {}, []
            real_snapshot, real_parse = U.snapshot_input, argparse.ArgumentParser.parse_args

            def snapshot(user, path, scratch, cache=None):
                out = real_snapshot(user, path, scratch, cache)
                (bundle / 'late').symlink_to(outside)        # added to the live tree after the check and the snapshot
                return out

            def parse(self, *args, **kw):
                seen['a'] = real_parse(self, *args, **kw)
                return seen['a']
            with mock.patch.object(U, 'stage_open', side_effect=lambda user, path, flags, mode=0o600: os.open(path, flags)), \
                    mock.patch.object(U, 'snapshot_input', side_effect=snapshot), \
                    mock.patch.object(E, 'member', return_value=ME), mock.patch.object(E, 'member_outputs', return_value=outs), \
                    mock.patch.object(argparse.ArgumentParser, 'parse_args', parse), \
                    mock.patch('atexit.register', side_effect=lambda fn, *args: cleanups.append((fn, args))), \
                    mock.patch.object(E, 'say'):
                rc = E.test_main(['--headless', str(bundle), '--path-alias', '/home/m/products=%s' % staged], fl)
            self.assertEqual(rc, E.EXIT_EXEC)                # stopped at the XCTest files check, after the inputs
            a = seen['a']
            snap = Path(a.target)
            self.assertNotEqual(snap, bundle)
            self.assertTrue(str(snap).startswith(str(outs.root)), snap)
            self.assertEqual((snap / 'Info.plist').read_text(), 'member bytes')
            self.assertFalse(os.path.lexists(snap / 'late'))   # the late link never reaches the run
            self.assertEqual(a.path_alias, ['/home/m/products=%s' % snap.parent])
            self.assertEqual(len(cleanups), 1)
            fn, args = cleanups[0]
            fn(*args)
            self.assertFalse(snap.exists())                   # the private snapshot is removed on every exit

    def test_snapshot_failure_refuses_the_run(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            bundle = d / 'stage' / 'Logic.xctest'
            bundle.mkdir(parents=True)                       # staged, but no member-made archive
            fl = types.SimpleNamespace(USERS=U, CALLER=ME, CANON=str(d), R=str(d))
            said = []
            with mock.patch.object(U, 'stage_open', side_effect=lambda user, path, flags, mode=0o600: os.open(path, flags)), \
                    mock.patch.object(E, 'member', return_value=ME), \
                    mock.patch.object(E, 'member_outputs', return_value=U.Outputs(ME, d / 'outputs')), \
                    mock.patch('atexit.register'), mock.patch.object(E, 'say', side_effect=said.append):
                self.assertEqual(E.test_main(['--headless', str(bundle)], fl), E.EXIT_EXEC)
            self.assertTrue(any('snapshot' in m for m in said), said)

    def test_member_reaches_run_after_snapshot_and_environment_checks(self):
        import frostline_test as FT
        import contextlib
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            d = Path(td)
            staged = d / 'stage' / 'products'
            bundle = staged / 'Logic.xctest'
            bundle.mkdir(parents=True)
            with tarfile.open(str(staged) + '.fl-input.tar', 'w') as tf:
                tf.add(staged, arcname=staged.name)
            plat = d / 'platform' / 'resources'
            agent = plat / 'Developer/Library/Xcode/Agents/xctest'
            agent.parent.mkdir(parents=True)
            agent.touch()
            (d / 'tmp').mkdir()
            (d / 'core.json').write_text(json.dumps({'additions_xct': {'path': str(plat.parent)}}))
            helper = d / 'helper.json'
            helper.write_text('{"dylib":"decoy.dylib", "sha256":"decoy"}')
            fl = types.SimpleNamespace(USERS=U, CALLER=ME, MULTI=True, GATED=False, CANON=d, R=d, AGENT_ROOT=d/'agent')
            for obj, key, value in [(U, 'stage_open', lambda user, path, flags, mode=0o600: os.open(path, flags)),
                                    (U, 'is_admin', lambda user: False), (U, 'path_allowed', lambda *a: False),
                                    (U, 'member_may_read', lambda user, path: (_ for _ in ()).throw(U.StageError(13, 'protected service program')) if str(path) == str(agent) else None), (FT, 'HELPER_JSON', helper),
                                    (FT, 'sha', lambda *a: 'decoy'), (E, 'device_session', lambda *a: {'prefix': str(d/'prefix')}),
                                    (E, 'launch_record', lambda *a: ({}, 'mldr')), (E, 'donor_pid', lambda *a: None)]:
                stack.enter_context(mock.patch.object(obj, key, value))
            class ReachedMaps(Exception): pass
            seen = []
            def maps(prefix, specs):
                seen.extend(specs)
                raise ReachedMaps()
            stack.enter_context(mock.patch.object(E, 'Maps', side_effect=maps))
            cleanups = []
            stack.enter_context(mock.patch('atexit.register', side_effect=lambda f,*a: cleanups.append((f,a))))
            try:
                with self.assertRaises(ReachedMaps):
                    E.test_main(['--headless', str(bundle), '--no-same-path'], fl)
                self.assertEqual(len(seen), 1)
                self.assertNotEqual(Path(seen[0]), staged)
                a = E.parse(['--map', seen[0], '--env', 'DYLD_INSERT_LIBRARIES=bad', '--', '/bin/true'])
                a._snapshot_maps = {seen[0]}
                with self.assertRaises(E.ExecError):
                    E.member_paths(a, fl)
                a.env = []
                with self.assertRaises(E.ExecError):
                    a.program = str(agent)
                    E.member_paths(a, fl)
                fd = E.snapshot_map_fd(a, seen[0])
                self.assertEqual(os.fstat(fd).st_uid, os.geteuid())
                os.close(fd)
                self.assertIsNone(E.snapshot_map_fd(a, str(staged)))
                import plistlib
                xr = staged / 'logic.xctestrun'
                for injected in ({'DYLD_INSERT_LIBRARIES': '/service/private.dylib'},
                                 {'DYLD_FRAMEWORK_PATH': '__TESTROOT__/../../outside'},
                                 {'DYLD_ROOT_PATH': '__TESTROOT__'}):
                    xr.write_bytes(plistlib.dumps({'Logic': {'BlueprintName':'Logic', 'TestBundlePath':'__TESTROOT__/Logic.xctest', 'EnvironmentVariables':injected}}))
                    with tarfile.open(str(staged) + '.fl-input.tar', 'w') as tf:
                        tf.add(staged, arcname=staged.name)
                    self.assertEqual(E.test_main(['--headless', str(staged), '--no-same-path'], fl), E.EXIT_EXEC)
                xr.write_bytes(plistlib.dumps({'Logic': {'BlueprintName':'Logic', 'TestBundlePath':str(bundle)}}))
                with tarfile.open(str(staged) + '.fl-input.tar', 'w') as tf:
                    tf.add(staged, arcname=staged.name)
                self.assertEqual(E.test_main(['--headless', str(staged), '--no-same-path'], fl), E.EXIT_EXEC)
            finally:
                for fn,args in cleanups: fn(*args)


if __name__ == '__main__':
    unittest.main()
