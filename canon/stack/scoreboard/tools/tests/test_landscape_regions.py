"""C119 screenshots and regions use interface points; a right-side landscape crop must not sample outside the image."""
import ast
import tempfile
from pathlib import Path


def test_region_in_landscape_right_half():
    from PIL import Image
    source = Path(__file__).resolve().parents[2] / 'run.py'
    tree = ast.parse(source.read_text())
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ('point_size', 'pixstats', 'diff_pct')]
    ns = {'STATUS_BAR_PX': 62}
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(source), 'exec'), ns)
    with tempfile.TemporaryDirectory() as d:
        a, b = Path(d) / 'a.png', Path(d) / 'b.png'
        im = Image.new('RGB', (874,402), 'black')
        im.save(a)
        im.paste((255,255,255), (700,40,800,140))
        im.save(b)
        assert ns['diff_pct'](a,b,[700,40,100,100]) == 100
        assert ns['diff_pct'](a,b,[0,40,100,100]) == 0
        assert ns['pixstats'](b,[700,40,100,100])['colors'] == 1
