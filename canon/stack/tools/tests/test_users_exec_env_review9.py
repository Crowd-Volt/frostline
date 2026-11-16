import contextlib
import io
import types
import unittest
from unittest import mock
import frostline_exec as E


class MemberEnvironment(unittest.TestCase):
    def fl(self, admin=False):
        users = mock.Mock()
        users.is_admin.return_value = admin
        return types.SimpleNamespace(MULTI=True, GATED=False, USERS=users, CALLER='alice')

    def test_member_dyld_overrides_refused_before_program_lookup(self):
        for variable in ('DYLD_ROOT_PATH', 'DYLD_INSERT_LIBRARIES', 'DYLD_LIBRARY_PATH'):
            args = types.SimpleNamespace(program='/usr/bin/tool', env=[variable+'=/decoy/service-only'])
            with mock.patch.object(E, 'parse', return_value=args), \
                    mock.patch.object(E, 'member_outputs') as outputs, \
                    mock.patch.object(E.os.path, 'lexists') as lookup, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(E.main([], self.fl()), E.EXIT_EXEC)
            outputs.assert_not_called()
            lookup.assert_not_called()

    def test_member_paths_also_rejects_dyld_overrides(self):
        args = types.SimpleNamespace(env=['DYLD_ROOT_PATH=/decoy'], map=[])
        with self.assertRaisesRegex(E.ExecError, 'DYLD_ROOT_PATH'):
            E.member_paths(args, self.fl())

    def test_ordinary_member_environment_is_preserved(self):
        args = types.SimpleNamespace(env=['APP_MODE=decoy'], map=[], program=None)
        E.member_paths(args, self.fl())

    def test_admin_environment_is_preserved(self):
        args = types.SimpleNamespace(env=['DYLD_ROOT_PATH=/decoy'], map=[])
        E.member_paths(args, self.fl(admin=True))
