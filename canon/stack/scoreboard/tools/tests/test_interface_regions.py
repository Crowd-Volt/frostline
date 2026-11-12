"""L4-0166: region points follow upright screenshots, including landscape games."""
import ast
import tempfile
import unittest
from pathlib import Path
from PIL import Image, ImageDraw

class InterfaceRegions(unittest.TestCase):
    def test_landscape_region_uses_interface_points(self):
        path=Path(__file__).resolve().parents[2]/'run.py'
        fns=[n for n in ast.parse(path.read_text()).body if isinstance(n,ast.FunctionDef) and n.name in ('point_size','diff_pct','pixstats')]
        ns={'STATUS_BAR_PX':62};exec(compile(ast.Module(body=fns,type_ignores=[]),str(path),'exec'),ns)
        with tempfile.TemporaryDirectory() as d:
            a,b=Path(d)/'a.png',Path(d)/'b.png'
            im=Image.new('RGB',(874,402));im.save(a)
            ImageDraw.Draw(im).rectangle((600,120,799,199),fill='white');im.save(b)
            self.assertEqual(ns['diff_pct'](a,b,[600,120,200,80]),100)
            self.assertEqual(ns['diff_pct'](a,b,[0,120,200,80]),0)
            self.assertTrue(ns['pixstats'](b,[600,120,200,80])['blank'])
            im.resize((1748,804)).save(b)
            Image.new('RGB',(1748,804)).save(a)
            self.assertEqual(ns['diff_pct'](a,b,[600,120,200,80]),100)
            im=Image.new('RGB',(402,874));im.save(a)
            ImageDraw.Draw(im).rectangle((100,200,199,299),fill='white');im.save(b)
            self.assertEqual(ns['diff_pct'](a,b,[100,200,100,100]),100)

if __name__=='__main__':unittest.main()
