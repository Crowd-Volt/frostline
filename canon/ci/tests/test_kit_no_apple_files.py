"""A kit never contains a file whose recorded source is apple.com (make_kit412).

setup/tools.json records where each setup download comes from. `frostline setup` fetches Apple's files from Apple on
the user's machine, so the builder leaves them out of stack/setup/ and refuses a kit that carries one under any name."""
import ast
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

STACK = Path(__file__).resolve().parents[2] / 'stack'
BUILDER = STACK / 'kit/make_kit412.py'
NAMES = ('apple_sourced', 'setup_kit_files', 'apple_sourced_in_kit')


def builder():
    # The builder stages a kit at import time, so only these functions are loaded.
    tree = ast.parse(BUILDER.read_text())
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in NAMES]
    scope = {'json': json}
    exec(compile(tree, str(BUILDER), 'exec'), scope)
    return scope


def tools(entries):
    return json.dumps({'tools': entries})


class NoAppleFiles(unittest.TestCase):
    def setUp(self):
        self.b = builder()
        self.dir = tempfile.TemporaryDirectory()
        self.setup = Path(self.dir.name) / 'setup'
        (self.setup / 'vendor/ipsw').mkdir(parents=True)
        self.cert = b'not the real certificate'
        (self.setup / 'tools.json').write_text(tools({
            'ca': {'file': 'Root.cer', 'url': 'https://www.apple.com/appleca/Root.cer',
                   'sha256': hashlib.sha256(self.cert).hexdigest()},
            'feed': {'file': 'feed.json', 'url': 'https://gdmf.apple.com/v2/assets'},
            'zip': {'linux-arm64': {'url': 'https://www.7-zip.org/a/7z.tar.xz'}},
            'mirror': {'file': 'mirror.bin', 'url': 'https://notapple.com/apple.com/mirror.bin'}}))
        for name, body in (('Root.cer', self.cert), ('feed.json', b'{}'), ('mirror.bin', b'm'),
                           ('images.json', b'{}'), ('vendor/ipsw/ipsw', b'x')):
            (self.setup / name).write_bytes(body)

    def tearDown(self):
        self.dir.cleanup()

    def test_setup_files_from_apple_com_are_left_out(self):
        names = [n for n, _ in self.b['setup_kit_files'](self.setup)]
        self.assertEqual(names, ['images.json', 'mirror.bin', 'tools.json'])

    def test_a_staged_apple_file_is_found_under_any_name(self):
        apple = self.b['apple_sourced'](self.setup)
        files = {'stack/setup/tools.json': 'a' * 64, 'stack/setup/Root.cer': 'b' * 64,
                 'frostline/runtime/x/renamed.der': hashlib.sha256(self.cert).hexdigest()}
        self.assertEqual(self.b['apple_sourced_in_kit'](files, apple),
                         ['frostline/runtime/x/renamed.der', 'stack/setup/Root.cer'])
        self.assertEqual(self.b['apple_sourced_in_kit']({'stack/setup/tools.json': 'a' * 64}, apple), [])

    def test_the_builder_refuses_a_kit_that_carries_one(self):
        source = BUILDER.read_text()
        self.assertIn("for _rel, _p in setup_kit_files(S / 'setup'):", source)
        self.assertIn("apple_sourced_in_kit(files, apple_sourced(S / 'setup'))", source)
        self.assertLess(source.index('apple_sourced_in_kit(files,'), source.index("put('stack/core.json'"))

    def test_every_apple_download_the_tree_records_can_be_matched(self):
        # the guard matches by digest, so each apple.com download the setup records names its file and its sha256
        apple = self.b['apple_sourced'](STACK / 'setup')
        self.assertTrue(apple['files'], 'the tree records no apple.com download: this test no longer checks anything')
        self.assertEqual(len(apple['files']), len(apple['sha256']))
        self.assertTrue(all(len(h) == 64 for h in apple['sha256']))


if __name__ == '__main__':
    unittest.main()
