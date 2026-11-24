"""lab 4 DOGFOOD-1 wording findings: #11 paths say they are on the box, #17 no internal words in tool text, #18 short devices /
up / status results, #19 `mcp --connect` names a host the laptop knows."""
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-df1w-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_human as H  # noqa: E402
import frostline_mcp as M  # noqa: E402

INTERNAL = re.compile(r'\blab \d|\bL4-\d|\bC\d{3}\b|canon4|LAUNCH\.lock|DisplayHost|darlingserver|\bDarling\b|on this host|this box')


def texts(x):
    if isinstance(x, dict):
        for k, v in x.items():
            if k == 'description' and isinstance(v, str):
                yield v
            else:
                yield from texts(v)
    elif isinstance(x, list):
        for v in x:
            yield from texts(v)


class Wording(unittest.TestCase):
    def test_no_internal_words(self):
        for name, desc, schema in M.TOOLS:
            for s in [desc] + list(texts(schema)):
                self.assertIsNone(INTERNAL.search(s), '%s: %s' % (name, s[:120]))




    def test_cli_devices_hides_ended_unless_all(self):
        import frostline_core as F
        rows = [({'id': 'a', 'state': 'ready', 'device': 'd1'}, True), ({'id': 'b', 'state': 'ended', 'device': 'd2'}, False),
                ({'id': 'c', 'state': 'ready', 'device': F.BG_DEVICE}, True), ({'id': 'd', 'state': 'ready', 'device': 'd3'}, False)]
        files = []
        for i, (rec, _) in enumerate(rows):
            m = mock.Mock(); m.read_text.return_value = json.dumps(rec); m.parent = mock.Mock(); m.parent.name = rec['device']
            files.append(m)
        alive = {json.dumps(r): ok for r, ok in rows}
        with mock.patch.object(F, 'session_files', return_value=files), \
                mock.patch.object(F, 'supervisor_alive', side_effect=lambda s: alive[json.dumps(s)]), \
                mock.patch.object(F.USERS, 'read_owner', return_value=None), mock.patch.object(F, '_bg_frozen_rec', return_value=None):
            short = F.cmd_devices(mock.Mock(all=False))
            full = F.cmd_devices(mock.Mock(all=True))
        self.assertEqual([d['session'] for d in short['devices']], ['a', 'd'])   # d is orphaned: it stays, it needs a down
        self.assertEqual(short['not_listed'], '2 ended or internal (--all lists them)')
        self.assertEqual(len(full['devices']), 4); self.assertNotIn('not_listed', full)
        self.assertEqual(short['live'], full['live'])

    def test_connect_line_uses_a_name(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_CONNECT_HOST': 'team-box', 'SUDO_USER': 'dogfood'}):
            self.assertEqual(H.mcp_line(None), 'claude mcp add frostline -- ssh dogfood@team-box frostline mcp')
        with mock.patch.dict(os.environ, {'FROSTLINE_CONNECT_HOST': ''}), mock.patch.object(H.Path, 'read_text', side_effect=OSError), \
                mock.patch.object(subprocess, 'run', return_value=mock.Mock(returncode=0, stdout=json.dumps(
                    {'Self': {'DNSName': 'team-box.tail1234' + '.ts.net.'}}).encode())):
            self.assertEqual(H.connect_host(), 'team-box')
        with mock.patch.dict(os.environ, {'FROSTLINE_CONNECT_HOST': ''}), mock.patch.object(H.Path, 'read_text', side_effect=OSError), \
                mock.patch.object(subprocess, 'run', side_effect=FileNotFoundError):
            self.assertEqual(H.connect_host(), socket.gethostname())
            self.assertNotRegex(H.connect_host(), r'^\d+\.\d+\.\d+\.\d+$')


if __name__ == '__main__':
    unittest.main()
