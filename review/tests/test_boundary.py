"""review/ is a product layer: it may use Frostline's public CLI/MCP/HTTP surface and the bundle spec, never canon's code."""
from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

REVIEW = Path(__file__).resolve().parents[1]
# core's own files: a product reads them only through the CLI
PRIVATE_PATHS = ('/var/lib/' + 'frostline', '.local/state/' + 'frostline', '/opt/' + 'frostline-kits', 'stack/' + 'tools')
CORE_MODULE_PREFIXES = ('frostline_', 'frostline', 'canon', 'stack', 'valtools', 'monitor', 'verbs')


def imported(tree: ast.AST) -> set[str]:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.add(node.module)
    return out


class BoundaryTests(unittest.TestCase):
    def test_review_code_never_imports_core(self):
        own = {p.stem for p in REVIEW.rglob('*.py')}
        bad = []
        for p in sorted(REVIEW.rglob('*.py')):
            rel = p.relative_to(REVIEW).as_posix()
            text = p.read_text()
            for mod in imported(ast.parse(text)):
                top = mod.split('.')[0]
                if top in own:
                    continue
                if top.startswith(CORE_MODULE_PREFIXES):
                    bad.append('%s imports %s' % (rel, mod))
            if re.search(r'sys\.path\.\w+\([^)\n]*canon', text):
                bad.append('%s puts a canon/ path on sys.path' % rel)
            for private in PRIVATE_PATHS:
                if private in text:
                    bad.append('%s reads core files under %s' % (rel, private))
        self.assertEqual(bad, [], 'review/ may only use the public CLI/MCP/HTTP surface (review/README.md)')


if __name__ == '__main__':
    unittest.main()
