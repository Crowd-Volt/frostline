"""review/preview: whatever an app or a pull request calls its things, the page and the comment show it as typed. No device."""
from __future__ import annotations

import contextlib
import html
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'preview'))
import diff as D     # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_preview import CLOCK, bundle, row     # noqa: E402

PLAIN = 'QQ'   # stands for the stranger's word in the page and the comment that have only plain ones
WORDS = ('<b>', '"\'x=', '</p><h1>', '|a|', '`id`', '[x](y)', '![x](y)', '**b**', '<!--', '&lt;', '@octocat', '%s{0}', '\\|')


class AStrangersWords(unittest.TestCase):
    def written(self, word: str, devices: int, broke: bool) -> tuple[str, str]:
        """the page and the comment when WORD is in every name and text a bundle has"""
        with tempfile.TemporaryDirectory() as tmp:
            root, args = Path(tmp), []
            for n in range(devices):
                for side, extra in (('base', 'gone'), ('head', 'more')):
                    rows = {k: [CLOCK, row(word + k, 120), row('9 min ago' if side == 'base' else '5 min ago', 300)] for k in ('same', extra)}
                    rows['home'] = [row(word + side + str(n), 120), row(word + 'kept', 300)]   # (a change of its own on each device: then the head names them)
                    at = {k: word + k for k in ('step', 'cmd', 'target', 'error')} if broke and side == 'head' else None
                    b = bundle(root / f'{side}{n}', rows, rev=word, device=word + 'device%d' % n, broke=at, declared=['same', 'home', 'more'])
                    doc = json.loads((b / 'bundle.json').read_text())
                    doc['app']['name'] = doc['title'] = word + 'app'
                    for c in doc['checkpoints']:
                        c['label'] = word + c['id']
                    for a in doc['actions']:
                        a['target'] = {'label': word + 'button'}
                    (b / 'bundle.json').write_text(json.dumps(doc))
                    args += ['--' + side, str(b)]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(D.main([*args, '--out', str(root / 'out'), '--note', word + 'note']), 0)
            return tuple(re.sub(r'\b[0-9a-f]{16}\b', 'KEY', (root / 'out' / f).read_text()) for f in ('index.html', 'summary.md'))

    def test_they_are_shown_as_typed_everywhere(self) -> None:
        for devices in (1, 2):
            for broke in (False, True):
                page, comment = self.written(PLAIN, devices, broke)
                for word in WORDS:
                    with self.subTest(word, devices=devices, broke=broke):
                        got = self.written(word, devices, broke)
                        self.assertEqual(got[0], page.replace(PLAIN, html.escape(word)))
                        self.assertEqual(got[1], comment.replace(PLAIN, D.md(word)))


if __name__ == '__main__':
    unittest.main()
