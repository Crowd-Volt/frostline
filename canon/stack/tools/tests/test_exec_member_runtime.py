"""lab 4 t102: on a team box a member's `frostline exec -- /usr/bin/<runtime tool>` was refused ("needs a member-produced
snapshot"): the device's runtime-resources view links into the runtime cache (machine.json runtime_base.path), outside
the device prefix. The team layout below is the measured one (a team box on 4.37.6.1, one member)."""
import json
import os
import tempfile
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_exec as E   # noqa: E402


class TeamLayout(unittest.TestCase):
    def setUp(self):
        old_umask = os.umask(0o022)   # the layout under test must not be group-writable, whatever the caller's umask (002 on the lab tree failed 3 tests)
        self.addCleanup(os.umask, old_umask)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name).resolve()
        original_lstat = Path.lstat

        def fixture_lstat(path):
            info = original_lstat(path)
            if path in self.t.parents:
                return types.SimpleNamespace(st_mode=info.st_mode & ~0o022, st_uid=0)
            return info

        patch = mock.patch.object(Path, 'lstat', fixture_lstat)
        patch.start()
        self.addCleanup(patch.stop)
        self.R = self.t / 'var/lib/frostline'
        rt = self.R / 'cache/runtimes/ios-26.5-23F77-arm64'
        (rt / 'RuntimeRoot/usr/bin').mkdir(parents=True)
        (rt / 'RuntimeRoot/usr/bin/xmllint').write_text('runtime tool')
        (self.R / 'machine.json').write_text(json.dumps({'runtime_base': {'path': str(rt)}}))
        view = self.R / 'protected/views/abc/runtime-resources/usr'
        view.mkdir(parents=True)
        os.symlink(str(rt / 'RuntimeRoot/usr/bin'), str(view / 'bin'))   # the view links into the runtime cache
        self.prefix = self.R / 'dn-1/p'
        self.prefix.mkdir(parents=True)
        os.symlink(str(view.parent), str(self.prefix / 'runtime-resources'))   # stands in for the bind mount
        self.member = self.t / 'home/flm1'
        self.member.mkdir(parents=True)
        (self.member / 'tool').write_text('member file')
        self.fl = types.SimpleNamespace(R=str(self.R))

    def roots(self):
        return [str(self.prefix), str(self.prefix / 'runtime-resources')] + E.runtime_base_roots(self.fl)

    def test_runtime_tool_is_from_the_runtime(self):
        self.assertTrue(E.in_runtime(str(self.prefix / 'runtime-resources/usr/bin/xmllint'), self.roots()))

    def test_without_the_runtime_base_it_was_refused(self):   # the 4.37.6.1 behaviour, MEASURED on the team box
        self.assertFalse(E.in_runtime(str(self.prefix / 'runtime-resources/usr/bin/xmllint'),
                                      [str(self.prefix), str(self.prefix / 'runtime-resources')]))

    def test_member_file_still_needs_a_snapshot(self):
        self.assertFalse(E.in_runtime(str(self.member / 'tool'), self.roots()))

    def test_link_in_the_prefix_to_a_member_file_still_needs_a_snapshot(self):
        os.symlink(str(self.member / 'tool'), str(self.prefix / 'evil'))
        self.assertFalse(E.in_runtime(str(self.prefix / 'evil'), self.roots()))

    def test_no_machine_json_adds_nothing(self):
        (self.R / 'machine.json').unlink()
        self.assertEqual(E.runtime_base_roots(self.fl), [])

    def test_runtime_base_owned_by_service_is_trusted(self):
        self.assertTrue(E.runtime_base_roots(self.fl))

    def test_writable_cache_ancestor_is_refused(self):
        (self.R / 'cache').chmod(0o775)
        self.assertEqual(E.runtime_base_roots(self.fl), [])

    def test_root_slash_never_counts(self):
        (self.R / 'machine.json').write_text(json.dumps({'runtime_base': {'path': '/'}}))
        self.assertEqual(E.runtime_base_roots(self.fl), [])


if __name__ == '__main__':
    unittest.main()
