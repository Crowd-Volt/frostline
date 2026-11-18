"""lab 4 DOGFOOD-1 wording findings: #11 paths say they are on the box, #17 no internal words in tool text, #18 short devices /
up / status results, #19 `mcp --connect` names a host the laptop knows."""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', tempfile.mkdtemp(prefix='fl-df1w-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_mcp as M   # noqa: E402
import frostline_human as H   # noqa: E402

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

    def test_path_arguments_say_box(self):
        n = 0
        for name, desc, schema in M.TOOLS:
            for k, v in schema['properties'].items():
                if k in M.PATH_ARGS and v.get('type') == 'string':
                    self.assertIn('on the Frostline box, not the machine you are running on', v['description'], (name, k))
                    n += 1
        self.assertGreater(n, 8)

    def test_short_results(self):
        devs = {'ok': True, 'devices': [{'device': 'd1', 'state': 'ended'}, {'device': 'bob', 'owner': 'bob', 'state': 'ready', 'app': 'X'},
                                        {'device': 'bgcache', 'state': 'ready', 'internal': True}]}
        r = json.loads(M.shape_result('devices', {}, json.dumps(devs), 0))
        self.assertEqual([d['device'] for d in r['devices']], ['bob'])
        self.assertEqual(len(json.loads(M.shape_result('devices', {'all': True}, json.dumps(devs), 0))['devices']), 3)
        up = {'ok': True, 'session': 's', 'state': 'ready', 'up_s': 9.4, 'run': '/var/lib/frostline/runs/s', 'boot': {'t0': 1},
              'mounts': ['x'] * 50}
        short = json.loads(M.shape_result('up', {}, json.dumps(up), 0))
        self.assertNotIn('boot', short); self.assertNotIn('mounts', short); self.assertEqual(short['up_s'], 9.4)
        self.assertIn('boot', json.loads(M.shape_result('up', {'details': True}, json.dumps(up), 0)))
        bad = dict(up, ok=False, error='busy')
        self.assertIn('boot', json.loads(M.shape_result('up', {}, json.dumps(bad), 1)))   # failures keep everything

    def test_paths_are_marked_box(self):
        r = json.loads(M.shape_result('record', {}, json.dumps({'ok': True, 'out': '/var/tmp/x'}), 0))
        self.assertEqual(r['where'], 'box')
        self.assertNotIn('where', json.loads(M.shape_result('tap', {}, json.dumps({'ok': True}), 0)))

    def test_connect_line_uses_a_name(self):
        with mock.patch.dict(os.environ, {'FROSTLINE_CONNECT_HOST': 'team-box', 'SUDO_USER': 'dogfood'}):
            self.assertEqual(H.mcp_line(None), 'claude mcp add frostline -- ssh dogfood@team-box frostline mcp')
        with mock.patch.dict(os.environ, {'FROSTLINE_CONNECT_HOST': ''}), mock.patch.object(H.Path, 'read_text', side_effect=OSError), \
                mock.patch.object(H.subprocess, 'run', return_value=mock.Mock(returncode=0, stdout=json.dumps(
                    {'Self': {'DNSName': 'team-box.tail1234.ts.net.'}}).encode())):
            self.assertEqual(H.connect_host(), 'team-box')
        with mock.patch.dict(os.environ, {'FROSTLINE_CONNECT_HOST': ''}), mock.patch.object(H.Path, 'read_text', side_effect=OSError), \
                mock.patch.object(H.subprocess, 'run', side_effect=FileNotFoundError):
            self.assertEqual(H.connect_host(), H.socket.gethostname())
            self.assertNotRegex(H.connect_host(), r'^\d+\.\d+\.\d+\.\d+$')


if __name__ == '__main__':
    unittest.main()
