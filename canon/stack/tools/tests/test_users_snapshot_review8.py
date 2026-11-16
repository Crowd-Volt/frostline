import io
import os
import pwd
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import frostline_users as U
import frostline_exec as E

ME = pwd.getpwuid(os.getuid()).pw_name


def pax(kind=tarfile.XHDTYPE, size=60000):
    value = b'x' * size
    length = len(value) + 20
    while True:
        body = str(length).encode() + b' comment=' + value + b'\n'
        if len(body) == length:
            break
        length = len(body)
    entry = tarfile.TarInfo('pax')
    entry.type, entry.size = kind, len(body)
    return entry.tobuf(tarfile.USTAR_FORMAT) + body + b'\0' * (-len(body) % 512)


def header(name, kind=tarfile.REGTYPE):
    entry = tarfile.TarInfo(name)
    entry.type = kind
    return entry.tobuf(tarfile.USTAR_FORMAT)


class MetadataBudget(unittest.TestCase):
    def extract(self, data, accepted=False):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'app'
            Path(str(path) + '.fl-input.tar').write_bytes(data)
            private = Path(d) / 'private'
            private.mkdir()
            with mock.patch.object(U, 'stage_open', side_effect=lambda user, path, flags: os.open(path, flags)):
                if accepted:
                    U.snapshot_input(ME, path, private)
                else:
                    with self.assertRaises(U.StageError):
                        U.snapshot_input(ME, path, private)
                    self.assertEqual(list(private.iterdir()), [])

    def test_global_and_large_individual_headers_refused(self):
        for ext in (pax(tarfile.XGLTYPE, 1), pax(size=65536)):
            self.extract(ext + header('app', tarfile.DIRTYPE) + b'\0'*1024)

    def test_consecutive_header_budget(self):
        self.extract(pax(size=10)*5 + header('app', tarfile.DIRTYPE) + b'\0'*1024)

    def test_cumulative_archive_metadata_budget(self):
        # Each header fits the single-header cap; the archive crosses 16 MiB.
        data = header('app', tarfile.DIRTYPE)
        data += b''.join(pax() + header('app/f%d' % n) for n in range(280))
        self.extract(data + b'\0'*1024)

    def test_tarinfo_history_does_not_retain_pax_metadata(self):
        original = tarfile.TarFile.next
        retained = []
        def next_entry(archive):
            retained.append(len(archive.members))
            return original(archive)
        data = header('app', tarfile.DIRTYPE)
        data += b''.join(pax(size=100) + header('app/f%d' % n) for n in range(30))
        with mock.patch.object(tarfile.TarFile, 'next', next_entry):
            self.extract(data + b'\0'*1024, accepted=True)
        self.assertLessEqual(max(retained), 1)


class ProgramPaths(unittest.TestCase):
    def test_parent_components_refused_before_resolving_runtime_paths(self):
        for program in ('/usr/../../x', '/System/../x', 'relative/../x'):
            with mock.patch.object(E.os.path, 'isfile') as opened:
                with self.assertRaises(E.ExecError):
                    E.resolve_program(program, mock.Mock(), '/prefix', {})
                opened.assert_not_called()
