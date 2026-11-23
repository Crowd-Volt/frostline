import contextlib
import ast
import fcntl
import json
import inspect
import os
from pathlib import Path
import tempfile
import unittest


class SessionMerge(unittest.TestCase):
    def test_repin_survives_stale_parent_write(self):
        src = Path(__file__).resolve().parents[1] / 'frostline_core.py'
        names = {'write_session', 'session_lock', '_boot_id'}
        nodes = [n for n in ast.parse(src.read_text()).body
                 if isinstance(n, ast.FunctionDef) and n.name in names]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'session.json'
            ns = dict(SESSION=p, STATE=p.parent, os=os, json=json, fcntl=fcntl,
                      contextlib=contextlib, Path=Path)
            exec(compile(ast.Module(body=nodes, type_ignores=[]), str(src), 'exec'), ns)
            stale = dict(id='s', cpus=[0, 1, 2, 3], cpu_budget={'slots': 1})
            def save(row, fields=None):
                if 'fields' in inspect.signature(ns['write_session']).parameters:
                    ns['write_session'](row, fields=fields)
                else:
                    ns['write_session'](row)
            save(stale)
            repinned = dict(stale, cpus=[0, 1], cpu_budget={'slots': 2})
            save(repinned, fields=('cpus', 'cpu_budget'))
            stale['supervisor_pid'] = 123
            save(stale, fields=('supervisor_pid',))
            row = json.loads(p.read_text())
            self.assertEqual(row['cpus'], [0, 1])
            self.assertEqual(row['cpu_budget'], {'slots': 2})
            self.assertEqual(row['supervisor_pid'], 123)
