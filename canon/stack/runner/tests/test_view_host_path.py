"""run.py _view_host_path: the host file behind a guest path in the resource view, through the view's own links: an escape
(/Volumes/SystemRoot/<host path>), an escape through one of the view's folder links (.d/<number>), a link inside the view."""
import ast
import os
import tempfile
import unittest
from pathlib import Path

from _names import RUNNER_PY

RUNNER = Path(__file__).resolve().parents[4] / RUNNER_PY


class ViewHostPath(unittest.TestCase):
    def setUp(self):
        node = next(n for n in ast.parse(RUNNER.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == '_view_host_path')
        ns = {'os': os, 'Path': Path}
        exec(compile(ast.Module([node], []), str(RUNNER), 'exec'), ns)
        self.follow = ns['_view_host_path']
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name).resolve()
        self.view = self.work / 'view'
        self.strings = self.work / 'layer/A.framework/en.lproj/Localizable.strings'
        self.strings.parent.mkdir(parents=True)
        self.strings.write_text('text')
        self.bundle = self.view / 'System/A.framework'
        self.bundle.mkdir(parents=True)
        (self.view / '.d').mkdir()
        (self.view / '.d/0').symlink_to('/Volumes/SystemRoot%s/layer/A.framework' % self.work)

    def test_an_escape_with_its_whole_text(self):
        (self.bundle / 'en.lproj').symlink_to('/Volumes/SystemRoot%s' % self.strings.parent)
        self.assertEqual(self.follow(self.view, '/System/A.framework/en.lproj/Localizable.strings'), self.strings)

    def test_an_escape_through_a_folder_link(self):
        (self.bundle / 'en.lproj').symlink_to('../../.d/0/en.lproj')
        self.assertEqual(self.follow(self.view, '/System/A.framework/en.lproj/Localizable.strings'), self.strings)
        (self.view / 'B.framework').symlink_to('System/A.framework')   # a link inside the view before it
        self.assertEqual(self.follow(self.view, '/B.framework/en.lproj/Localizable.strings'), self.strings)

    def test_a_relative_link_out_of_the_view(self):
        (self.bundle / 'en.lproj').symlink_to('../../../layer/A.framework/en.lproj')
        self.assertEqual(self.follow(self.view, '/System/A.framework/en.lproj/Localizable.strings'), self.strings)


if __name__ == '__main__':
    unittest.main()
