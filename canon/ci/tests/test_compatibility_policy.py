"""Ratchet shipped compatibility shims and expire release rollback switches."""

import ast
import os
import re
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SOURCE_DIRS = ('canon/stack/tools', 'canon/stack/runner', 'canon/stack/kit',
               'canon/stack/runtimes', 'runtime/demoapp-launch', 'runtime/ui-runtime-inputs')
SOURCE_SUFFIXES = {'.py', '.go', '.sh'}

SCHEMA = r'(?:\bschema(?:_version)?\b|\[["\']schema(?:_version)?["\']\])'
VERSION = r"""(?:\d+|["']v?\d+(?:\.\d+)*["'])"""
PATTERNS = {
    'alias table': re.compile(
        r'(?m)^[ 	]*(?:ALIASES|(?:CLI|VERB|FLAG|LEGACY|COMPAT|DEPRECATED)_ALIASES)'
        r'[ \t]*=[ \t]*(?:\{[^}]*\}|[^\n]*)'
    ),
    'legacy flag': re.compile(r"""["']--legacy(?:-[\w-]+)?(?=["'])"""),
    'schema fallback': re.compile(
        SCHEMA + r'\s+(?:not )?in\s*[({\[]\s*' + VERSION + r'\s*,\s*' + VERSION
        + r"""|\.get\(\s*["']schema(?:_version)?["']\s*,\s*""" + VERSION
        + r"""|["']runtime_receipts["']"""
    ),
}

# Exact B8 shims that already have removals in flight. A cap on the old
# matches lets those branches land independently without permitting new rows.
PENDING_REMOVAL = {
    ('canon/stack/tools/frostline_cliux.py', 'alias table',
     "ALIASES = {'list': 'apps', 'ls': 'apps', 'ui': 'ui-tree', 'tree': 'ui-tree', 'log': 'logs', 'stop': 'down'}"): 1,
    ('canon/stack/tools/frostline_wait.py', 'alias table',
     "ALIASES = {'home': 'ready', 'up': 'ready', 'down': 'device-gone', 'gone': 'device-gone', 'cache': 'cache-ready', "
     "'idle': 'background-idle', 'job': 'run-done', 'run': 'run-done', 'first-frame': 'first-ui'}"): 1,
    ('canon/stack/tools/frostline_setup.py', 'legacy flag', "'--legacy"): 1,
    ('canon/stack/tools/frostline.py', 'schema fallback', "'runtime_receipts'"): 1,
}
ROLLBACK_EXPIRY = {
    'FROSTLINE_BACK_FAST': (4, 37, 17),
    'FROSTLINE_FLOW_FAST_SETTLE': (4, 37, 17),
    'FROSTLINE_TRACE_ABORT_ON_REFUSAL': (4, 37, 17),
    'FROSTLINE_GO_WORKER': (4, 37, 18),
}


def release_version():
    versions = [os.environ.get('FROSTLINE_KIT_RELEASE', '')]
    label = ROOT / 'canon/LABEL'
    if label.is_file():
        versions.append(label.read_text().strip())
    for notes in (ROOT / 'canon/valtools').glob('c*/WHATS-NEW.md'):
        with notes.open() as f:
            versions.append(f.readline())
    parsed = (re.search(r'\b(?:canon)?(\d+)\.(\d+)\.(\d+)\b', version) for version in versions)
    return max((tuple(map(int, match.groups())) for match in parsed if match), default=(0, 0, 0))


def production_sources():
    for directory in SOURCE_DIRS:
        for path in (ROOT / directory).rglob('*'):
            if path.suffix in SOURCE_SUFFIXES and not path.name.startswith('test_') and not {'tests', 'fixtures', 'vendor'} & set(path.parts):
                yield path


class CompatibilityPolicy(unittest.TestCase):
    def test_no_new_compatibility_shims(self):
        seen = Counter()
        release = release_version()
        violations = []
        for path in production_sources():
            text = path.read_text(encoding='utf-8')
            relative = path.relative_to(ROOT).as_posix()
            for rule, pattern in PATTERNS.items():
                for match in pattern.finditer(text):
                    key = relative, rule, ' '.join(match.group().split())
                    seen[key] += 1
                    if seen[key] > PENDING_REMOVAL.get(key, 0):
                        line = text.count('\n', 0, match.start()) + 1
                        violations.append(f'{relative}:{line}: {rule}')
            if path.suffix == '.py' and 'add_parser' in text and 'aliases' in text:
                for call in ast.walk(ast.parse(text, filename=relative)):
                    if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                            and call.func.attr == 'add_parser' and any(kw.arg == 'aliases' for kw in call.keywords)):
                        violations.append(f'{relative}:{call.lineno}: parser aliases')
            for switch, expiry in ROLLBACK_EXPIRY.items():
                if release >= expiry and re.search(r'\b' + switch + r'\b', text):
                    violations.append(f'{relative}: {switch} expired in {".".join(map(str, expiry))}')
        self.assertEqual(violations, [], '\n'.join(violations))


if __name__ == '__main__':
    unittest.main()
