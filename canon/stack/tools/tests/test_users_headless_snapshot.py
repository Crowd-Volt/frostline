"""`frostline test --headless` runs only the private copy of the products the core staged (lab 4 L4-0251: never a member's live
tree, which a link can be added to after a check), maps nothing outside that copy, and holds a member's run to the member rules."""
from _scratch import scratch_dir
import json
import os
import pwd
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
    def test_a_staged_run_maps_nothing_outside_the_cores_copy(self):
        """The folder of the bundle is mapped writable into the device: a link in the staged products that leads elsewhere is
        refused for everyone, not only where the run knows it serves a member."""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            staged = d / 'core' / 'products'
            staged.mkdir(parents=True)
            (staged / 'Inside.xctest').mkdir()
            (d / 'elsewhere' / 'Outside.xctest').mkdir(parents=True)
            (staged / 'Link.xctest').symlink_to(d / 'elsewhere' / 'Outside.xctest')
            canon = d / 'canon'
            canon.mkdir()
            (canon / 'core.json').write_text('{}')   # no XCTest files: a run that passed the inputs stops there
            fl = types.SimpleNamespace(USERS=U, CALLER=ME, CANON=str(canon), R=str(d))
            for name, want in (('Link', 'must stay inside'), ('Inside', 'XCTest needs the Xcode XCTest files')):
                said = []
                with mock.patch.object(E, 'say', side_effect=said.append):
                    rc = E.test_main(['--headless', '--staged', str(staged), str(staged / (name + '.xctest'))], fl)
                self.assertEqual(rc, E.EXIT_EXEC)
                self.assertIn(want, said[-1], name)

    def test_a_run_without_the_cores_copy_is_refused(self):
        said = []
        with mock.patch.object(E, 'say', side_effect=said.append):
            rc = E.test_main(['--headless', '/home/member/Logic.xctest'], types.SimpleNamespace(USERS=U, CALLER=ME))
        self.assertEqual(rc, E.EXIT_EXEC)
        self.assertIn('the core staged', said[-1])

    def test_member_reaches_run_after_the_staged_and_environment_checks(self):
        import frostline_test as FT
        import contextlib
        with tempfile.TemporaryDirectory() as td, contextlib.ExitStack() as stack:
            d = Path(td)
            staged = d / 'stage' / 'products'
            bundle = staged / 'Logic.xctest'
            bundle.mkdir(parents=True)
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
            run = ['--headless', '--staged', str(staged), '--no-same-path']
            with self.assertRaises(ReachedMaps):
                E.test_main(run + [str(bundle)], fl)
            self.assertEqual(seen, [str(staged)])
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
            self.assertIsNone(E.snapshot_map_fd(a, str(bundle)))
            import plistlib
            xr = staged / 'logic.xctestrun'
            for injected in ({'DYLD_INSERT_LIBRARIES': '/service/private.dylib'},
                             {'DYLD_FRAMEWORK_PATH': '__TESTROOT__/../../outside'},
                             {'DYLD_ROOT_PATH': '__TESTROOT__'}):
                xr.write_bytes(plistlib.dumps({'Logic': {'BlueprintName': 'Logic', 'TestBundlePath': '__TESTROOT__/Logic.xctest',
                                                         'EnvironmentVariables': injected}}))
                self.assertEqual(E.test_main(run + [str(staged)], fl), E.EXIT_EXEC)
            xr.write_bytes(plistlib.dumps({'Logic': {'BlueprintName': 'Logic', 'TestBundlePath': str(bundle)}}))
            self.assertEqual(E.test_main(run + [str(staged)], fl), E.EXIT_EXEC)
            self.assertEqual(len(seen), 1)

if __name__ == '__main__':
    unittest.main()
