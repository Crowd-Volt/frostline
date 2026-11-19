"""Opt-in boundary check using isolated fixture files and two OS identities."""
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(os.geteuid() == 0, 'needs two synthetic UIDs')
class MemberReport(unittest.TestCase):
    def test_bad_destination_is_a_tool_error(self):
        self.check_report(False)

    def test_published_report_belongs_to_the_caller(self):
        self.check_report(True)

    def check_report(self, good_destination):
        caller, service = 900001, 900002
        for uid in (caller, service):
            try:
                pwd.getpwuid(uid)
            except KeyError:
                continue
            self.skipTest('synthetic UID already exists')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            root.chmod(0o711)
            tools = root / 'tools'
            tools.mkdir(mode=0o755)
            for source in Path(__file__).resolve().parents[1].glob('*.py'):
                shutil.copyfile(source, tools / source.name)
            stages = root / 'stages'
            stages.mkdir(mode=0o711)
            os.chown(stages, caller, caller)
            stage = stages / 'stage'
            stage.mkdir(mode=0o777)
            stage.chmod(0o777)  # the fixture's fake service writes here, the caller owns the staging directory
            os.chown(stage, caller, caller)
            destination = root / 'destination'
            if good_destination:
                destination.mkdir()
            else:
                destination.touch()
            os.chown(destination, caller, caller)
            subprocess.run([sys.executable, '-c', 'from pathlib import Path; Path("report.tar.gz").write_bytes(b"fixture")'],
                           cwd=stage, user=service, group=service, extra_groups=[], check=True, timeout=5)
            script = """
import contextlib, io, json, os, subprocess, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import frostline_client as client
from frostline_mcp_member import local_reply
stage, destination = sys.argv[2:]
os.environ['FROSTLINE_HOME'] = str(Path(stage).parents[1])
os.environ['FROSTLINE_STATE'] = str(Path(stage).parent)
def invoke(argv):
    class Stream(io.StringIO):
        def __init__(self):
            super().__init__()
            self.buffer = io.BytesIO()
    captured = Stream()
    server = [sys.executable, '-c', 'import json,sys; print(json.dumps({"ok": True, "path": sys.argv[1]}))',
              str(Path(stage) / 'report.tar.gz')]
    with patch.object(client, 'sudo_argv', return_value=server), \
            contextlib.redirect_stdout(captured), contextlib.redirect_stderr(io.StringIO()):
        code = client.outputs_as_caller(argv, 'report', True, False)
    return subprocess.CompletedProcess(argv, code, captured.buffer.getvalue() or captured.getvalue().encode())
request = {"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"report","arguments":{"out":destination}}}
with patch.object(client, 'private_stage', return_value=Path(stage)) as private_stage:
    print(local_reply(request, invoke, None).decode())
    if not Path(destination).is_dir():
        private_stage.assert_not_called()
"""
            result = subprocess.run([sys.executable, '-B', '-c', script, str(tools), str(stage), str(destination)],
                                    cwd=root, user=caller, group=caller, extra_groups=[], capture_output=True,
                                    check=True, timeout=5)
            reply = json.loads(result.stdout)['result']
            self.assertEqual(reply['isError'], not good_destination)
            self.assertEqual(json.loads(reply['content'][0]['text'])['ok'], good_destination)
            if good_destination:
                output = destination / 'report.tar.gz'
                self.assertEqual(output.read_bytes(), b'fixture')
                self.assertEqual(output.stat().st_uid, caller)
                self.assertFalse(stage.exists())
            else:
                self.assertEqual((stage / 'report.tar.gz').read_bytes(), b'fixture')
                self.assertEqual((stage / 'report.tar.gz').stat().st_uid, service)
