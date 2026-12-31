"""Exercise the active kit's real tool-copy block and shutdown import boundary.

Only source tools are staged; this does not build a runtime or qualify a full kit.
"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

STACK = Path(__file__).resolve().parents[2]


class KitShutdownImport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stage = Path(self.tmp.name) / 'kit'
        builder = STACK / 'kit/make_kit412.py'
        tree = ast.parse(builder.read_text())
        # Execute the builder's copy operation, not a second hand-written list.
        nodes = []
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == 'put':
                nodes.append(node)
            elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ('BACKUP', 'TOOLS') for t in node.targets):
                nodes.append(node)
            elif isinstance(node, ast.For) and isinstance(node.iter, ast.Name) and node.iter.id == 'TOOLS':
                nodes.append(node)
        scope = dict(Path=Path, os=os, re=re, shutil=shutil, STAGE=self.stage, S=STACK,
                     put_goru_worker=lambda: None, put_resident_worker=lambda: None)   # the Go builds are the kit's, not this test's
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(builder), 'exec'), scope)
        self.tools = self.stage / 'stack/tools'

    def invoke(self):
        # -I removes checkout/PYTHONPATH fallback. Execute the actual function
        # called by down/status with only session/process discovery doubled.
        script = '''import ast,json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
tree=ast.parse((Path(sys.argv[1])/'frostline_core.py').read_text())
node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='shutdown_resources')
state=Path(sys.argv[2])/'state'
ns=dict(R=state,roots=lambda s:[],own_app_run=lambda s:None,Fail=RuntimeError)
exec(compile(ast.Module(body=[node],type_ignores=[]),'packaged-shutdown','exec'),ns)
print(json.dumps(ns['shutdown_resources']({'prefix':str(state/'dn-12345678/p')})))
'''
        return subprocess.run([sys.executable, '-I', '-B', '-c', script, str(self.tools), self.tmp.name],
                              cwd=self.tmp.name, capture_output=True, text=True, timeout=10)

    def test_packaged_shutdown_import_returns_structured_uncertainty(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        value = json.loads(result.stdout)
        self.assertFalse(value['cleanup_verified'])
        self.assertIn('process-roots-unavailable', value['errors'])
        self.assertEqual((self.tools / 'frostline_shutdown.py').read_bytes(),
                         (STACK / 'tools/frostline_shutdown.py').read_bytes())

    def test_packaged_pixel_quiet_dependency_closure(self):
        # r7: the flow quiet wait reads the activity record through frostline_demand, which the kit must ship
        script = """import ast,sys,struct,os,time,hashlib,json
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import frostline_demand as DEMAND
assert Path(DEMAND.__file__).parent==Path(sys.argv[1]),DEMAND.__file__
p=Path(sys.argv[1])/'frostline_core.py'
tree=ast.parse(p.read_text())
names={'_flow_read_file','flow_frame','_flow_change','flow_settle','status_rows','content_sha','screen_activity','animation_pending','_flow_settle_pixels','_flow_settle_activity','_settle_flow_frame','settle_pixels_on'}
nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
ns=dict(struct=struct,os=os,time=time,hashlib=hashlib,json=json,DEMAND=DEMAND,
        SCREEN_W=402,SCREEN_H=874,ROW=1608,STATUS_ROWS=100,FB_BYTES=402*874*4,
        SETTLE_PIXEL_HZ=15,SETTLE_FRAME_TIMEOUT_S=.5,_FLOW_FRAME_GIVE_UP=2,_FRAME_WAIT_S=None,
        _FLOW_PRESENT=struct.Struct('<IIQQQddIIII'),frames=lambda s: Path(sys.argv[1])/'absent')
exec(compile(ast.Module(body=nodes,type_ignores=[]),str(p),'exec'),ns)
e={}
assert ns['flow_settle']({},1000,.001,evidence=e) is False
assert e['reason']=='capture-unavailable'
"""
        result = subprocess.run([sys.executable, '-I', '-B', '-c', script, str(self.tools)],
                                cwd=self.tmp.name, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.tools / 'frostline.py').read_bytes(), (STACK / 'tools/frostline.py').read_bytes())

    def test_missing_packaged_helper_cannot_fall_back_to_checkout(self):
        (self.tools / 'frostline_shutdown.py').unlink(missing_ok=True)
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No module named 'frostline_shutdown'", result.stderr)


if __name__ == '__main__':
    unittest.main()
