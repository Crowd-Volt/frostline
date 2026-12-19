"""ios27-r1 R1a: the runtime-input checks and the frame probe look their pins up by the record's own build, not by "is it
the default". 26.5 keeps exactly what main did (every record main accepted is accepted with the same pins, every record it
refused is refused); a second complete runtime (a fake 99Z99 descriptor, no Apple bytes) is checked against its own row."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fake_runtime as F   # noqa: E402

REPO = F.RUNTIMES.parents[2]
INPUTS = REPO / 'runtime/ui-runtime-inputs'
PROBE = REPO / 'runtime/ui-frame-probe/run.py'
FILES = ('ui-runtime-inputs/runtime_pins.py', 'ui-runtime-inputs/resource_view.py', 'ui-runtime-inputs/textinputui.py')
B8 = {'source_full_manifest_sha256': '0bd90aa92eb39b568660ac9878b064740f8d26c52a7b67590e4e3a811880bcb9',
      'source_full_receipt_sha256': 'a33d16727f7a2c041e16f80b71f6e6cebc4de5ac88ba9b33536d172daa62b231'}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def record(version, build, pins=B8):
    return dict(pins, runtime_version=version, runtime_build=build)


def accepts(m, r):
    """main's check, in the order verify() runs it: a pinned build, then both receipt fields equal to that build's pins."""
    pins = m._pinned_runtime(r)
    return bool(pins) and all(r[k] == pins[k] for k in B8)


class Tree:
    def __init__(self, test, docs):
        t = tempfile.TemporaryDirectory()
        test.addCleanup(t.cleanup)
        self.root = F.kit_tree(Path(t.name) / 'C', docs, FILES)

    def module(self, name, rel):
        return load('%s_%d' % (name, id(self)), self.root / 'frostline/runtime' / rel)


class Default265SameAsMain(unittest.TestCase):
    """The checkout's catalog (26.5 default, 27.2 partial): the accept/refuse table main's default_runtime() gave."""
    CASES = [  # (record, main's verdict)
        (record('26.5', '23F77'), True),
        (record('27.2', '24B8117'), False),                                    # relabelled 26.5 receipt
        (record('26.5', '24B8117'), False),
        (record('27.2', '23F77'), False),
        (record('26.5', '99Z99'), False),
        (record('27.2', '24B8117', dict(B8, source_full_receipt_sha256=None)), False),   # 27.2 partial: no receipt pin
        (record('26.5', '23F77', dict(B8, source_full_receipt_sha256='0' * 64)), False),
        ({'runtime_version': None, 'runtime_build': None}, False),
    ]

    def test_accept_table_is_mains(self):
        for name in ('resource_view', 'textinputui'):
            m = load(name + '_r1a', INPUTS / (name + '.py'))
            for r, want in self.CASES:
                got = accepts(m, r) if 'source_full_receipt_sha256' in r else bool(m._pinned_runtime(r))
                self.assertEqual(got, want, (name, r))
            self.assertEqual({k: m._pinned_runtime(record('26.5', '23F77'))[k] for k in B8}, B8, name)

    def test_probe_links_with_mains_versions(self):
        self.assertEqual(load('rp_r1a', INPUTS / 'runtime_pins.py').LINK_VERSIONS, ('15.1', '26.5'))
        text = PROBE.read_text()
        self.assertIn("link_min, link_sdk = pins.LINK_VERSIONS", text)
        self.assertIn("'-platform_version', 'ios-simulator', link_min, link_sdk,", text)
        self.assertIn("'arm64-apple-ios%s-simulator' % link_min", text)
        self.assertNotIn("'26.5'", text)
        self.assertNotIn("'15.1'", text)


class SecondRuntimeHasItsOwnRow(unittest.TestCase):
    def docs(self, fake_default=False):
        d265 = F.doc(F.DEFAULT_KEY)
        if fake_default:
            return {F.DEFAULT_KEY: F.not_default(d265), F.FAKE_KEY: F.fake(default=True)}
        return {F.DEFAULT_KEY: d265, F.FAKE_KEY: F.fake()}

    def test_each_build_checks_its_own_receipts(self):
        tree = Tree(self, self.docs())
        fake = F.fake()['pins']['additions']
        fake_pins = {k: fake[k] for k in B8}
        for name, rel in (('rv', 'ui-runtime-inputs/resource_view.py'), ('tiu', 'ui-runtime-inputs/textinputui.py')):
            m = tree.module(name, rel)
            self.assertTrue(accepts(m, record('26.5', '23F77')), name)
            self.assertTrue(accepts(m, record(F.FAKE_VERSION, F.FAKE_BUILD, fake_pins)), name)
            self.assertFalse(accepts(m, record(F.FAKE_VERSION, F.FAKE_BUILD)), name)        # 26.5 receipts relabelled 99Z99
            self.assertFalse(accepts(m, record('26.5', '23F77', fake_pins)), name)           # 99Z99 receipts relabelled 26.5
            self.assertIsNone(m._pinned_runtime(record('26.5', F.FAKE_BUILD)), name)         # version differs from the build's

    def test_partial_second_runtime_is_refused(self):
        tree = Tree(self, {F.DEFAULT_KEY: F.doc(F.DEFAULT_KEY), F.FAKE_KEY: F.fake(status='partial')})
        fake = F.fake()['pins']['additions']
        m = tree.module('rv_partial', 'ui-runtime-inputs/resource_view.py')
        m._PINS.ADDITIONS[F.FAKE_BUILD]['source_full_receipt_sha256'] = None   # a partial row: no Mac-captured receipt yet
        self.assertIsNone(m._pinned_runtime(record(F.FAKE_VERSION, F.FAKE_BUILD, {k: fake[k] for k in B8})))

    def test_probe_takes_the_descriptor_link_versions(self):
        rp = 'ui-runtime-inputs/runtime_pins.py'
        self.assertEqual(Tree(self, self.docs()).module('rp', rp).LINK_VERSIONS, ('15.1', '26.5'))
        self.assertEqual(Tree(self, self.docs(fake_default=True)).module('rp2', rp).LINK_VERSIONS, ('16.0', '99.0'))


if __name__ == '__main__':
    unittest.main()
