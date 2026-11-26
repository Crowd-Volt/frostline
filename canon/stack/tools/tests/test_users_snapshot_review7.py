import ast
import io
import os
import pwd
import tarfile
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock
import frostline_users as U

ME = pwd.getpwuid(os.getuid()).pw_name
TOOLS = Path(__file__).resolve().parents[1]


def header(name, size=0, kind=tarfile.REGTYPE):
    info = tarfile.TarInfo(name)
    info.size, info.type = size, kind
    return info.tobuf(tarfile.USTAR_FORMAT)


class SnapshotBounds(unittest.TestCase):
    def refuse(self, data, exception=None):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'app'
            Path(str(root) + '.fl-input.tar').write_bytes(data)
            scratch = Path(d) / 'private'
            scratch.mkdir()
            with mock.patch.object(U, 'stage_open', side_effect=lambda user, path, flags: os.open(path, flags)):
                with self.assertRaises(U.StageError):
                    if exception:
                        with mock.patch.object(tarfile.TarFile, 'next', side_effect=exception):
                            U.snapshot_input(ME, root, scratch)
                    else:
                        U.snapshot_input(ME, root, scratch)
            self.assertEqual(list(scratch.iterdir()), [])

    def test_large_pax_and_gnu_headers_refused(self):
        for kind in (tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK):
            if kind in (tarfile.XHDTYPE, tarfile.XGLTYPE):
                value = b'x' * (2 << 20)
                size = len(value) + 20
                while True:
                    record = str(size).encode() + b' comment=' + value + b'\n'
                    if len(record) == size:
                        break
                    size = len(record)
                body = record
            else:
                body = b'app\0' + b'\0' * ((2 << 20) - 4)
            padding = b'\0' * (-len(body) % 512)
            self.refuse(header('extended', len(body), kind) + body + padding +
                        header('app', kind=tarfile.DIRTYPE) + b'\0' * 1024)

    def test_sparse_rejected_without_expanding(self):
        entry = tarfile.TarInfo('app/zeros')
        entry.size = 512
        entry.pax_headers = {'GNU.sparse.map': '0,512', 'GNU.sparse.size': str(64 << 20)}
        self.refuse(header('app', kind=tarfile.DIRTYPE) + entry.tobuf(tarfile.PAX_FORMAT) + b'x'*512 + b'\0'*1024)
        self.refuse(header('app/zeros', 0, tarfile.GNUTYPE_SPARSE) + b'\0'*1024)

    def test_truncated_and_invalid_later_headers_rejected(self):
        good = header('app', kind=tarfile.DIRTYPE) + header('app/file', 1) + b'x' + b'\0'*511
        for tail in (b'', b'bad', b'x'*512, b'\0'*512):
            self.refuse(good + tail)

    def test_recursion_error_cleans_extraction(self):
        self.refuse(header('app', kind=tarfile.DIRTYPE) + b'\0'*1024, RecursionError('extended header chain'))

    def test_member_io_discards_outputs_on_unexpected_error(self):
        source = TOOLS / 'frostline_core.py'
        node = next(n for n in ast.parse(source.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == '_member_io')
        with tempfile.TemporaryDirectory() as d:
            users = mock.Mock(Outputs=U.Outputs, StageError=U.StageError)
            users.is_admin.return_value = False
            users.snapshot_input.side_effect = RecursionError('decoy')
            ns: dict[str, Any] = dict(os=os, MULTI=True, GATED=False, USERS=users, CALLER=ME, AGENT_ROOT=Path(d),
                      _member_inputs=lambda a: ['foo'], _member_installed_apps=lambda a: None, _refuse=mock.Mock(side_effect=ValueError('refused')))
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(source), 'exec'), ns)
            with self.assertRaises(ValueError):
                ns['_member_io'](types.SimpleNamespace(cmd='up'))
            self.assertIsNone(ns['OUTS'])
            self.assertEqual(list((Path(d) / 'outputs').iterdir()), [])

    def test_world_readable_up_inputs_are_staged_for_members(self):
        import frostline_client as C
        with tempfile.TemporaryDirectory() as d:
            app = Path(d) / 'App.app'
            app.mkdir()
            for raw in (['up', str(app)], ['up', '--app', str(app)]):
                with mock.patch.object(C, 'team_member', return_value=True), \
                        mock.patch.object(C, 'others_can_read', return_value=True), \
                        mock.patch.object(C, 'others_can_read_tree', return_value=True), \
                        mock.patch.object(C, 'stage_copy', return_value=(Path('/stage/App.app'), None)) as staged, \
                        mock.patch('atexit.register'):
                    result = C.staged_paths(raw, False, False)
                    self.assertIn('/stage/App.app', result)
                    staged.assert_called_once()

    def test_exec_consumes_program_snapshot(self):
        import frostline_exec as E
        with tempfile.TemporaryDirectory() as d:
            program = Path(d) / 'program'
            program.write_text('original')
            a = types.SimpleNamespace(cleanup=None, program=str(program), report=None, diag=None, check=True, json=False)
            outs = U.Outputs(ME, Path(d) / 'outputs')
            users = mock.Mock(StageError=U.StageError)
            private = Path(d) / 'private'
            private.write_text('member bytes')
            users.snapshot_input.return_value = private
            fl = types.SimpleNamespace(USERS=users, CALLER=ME)
            def check(a, fl, rep):
                program.unlink()
                program.symlink_to('/decoy/late')
                self.assertEqual(Path(a.program).read_text(), 'member bytes')
                return 0
            with mock.patch.object(E, 'parse', return_value=a), mock.patch.object(E, 'member_outputs', return_value=outs), \
                    mock.patch.object(E, 'check', side_effect=check):
                self.assertEqual(E.main([], fl), 0)
            users.snapshot_input.assert_called_once()


class CoreArchive(unittest.TestCase):
    def extract(self, data: bytes, destination: Path) -> None:
        destination.mkdir()
        with tempfile.TemporaryFile() as archive:
            archive.write(data)
            archive.seek(0)
            U._extract_input_archive(archive.fileno(), destination, len(data), root_name=None, allow_links=True)

    def test_relative_archive_links(self) -> None:
        link = tarfile.TarInfo('link')
        link.type, link.linkname = tarfile.SYMTYPE, 'member'
        payload = header('member', 1) + b'x' + b'\0' * 511
        with tempfile.TemporaryDirectory() as parent:
            work = Path(parent) / 'private'
            self.extract(payload + link.tobuf() + b'\0' * 1024, work)
            self.assertEqual((work / 'link').read_bytes(), b'x')
            self.assertEqual((work / 'member').stat().st_mode & 0o777, 0o600)

    def test_escape_links_and_excess_depth_refused(self) -> None:
        link = tarfile.TarInfo('link')
        link.type, link.linkname = tarfile.SYMTYPE, '../outside'
        hidden = tarfile.TarInfo('inside')
        hidden.type, hidden.linkname = tarfile.SYMTYPE, 'link'
        for body in (hidden.tobuf() + link.tobuf(), header('/'.join(['d'] * 33))):
            with tempfile.TemporaryDirectory() as parent, self.assertRaises(ValueError):
                self.extract(body + b'\0' * 1024, Path(parent) / 'private')


    def test_link_graph_cannot_escape_after_substitution(self) -> None:
        inner = tarfile.TarInfo('deep/inside')
        inner.type, inner.linkname = tarfile.SYMTYPE, '..'
        alias = tarfile.TarInfo('alias')
        alias.type, alias.linkname = tarfile.SYMTYPE, 'deep/inside/../..'
        with tempfile.TemporaryDirectory() as parent, self.assertRaisesRegex(ValueError, 'leaves the bundle'):
            self.extract(inner.tobuf() + alias.tobuf() + b'\0' * 1024, Path(parent) / 'private')
