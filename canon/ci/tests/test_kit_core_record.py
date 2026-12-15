"""The kit's core record names no build lab folder, and every field a launch reads survives (make_kit412)."""
import ast
import json
import re
import unittest
from pathlib import Path

BUILDER = Path(__file__).resolve().parents[2] / 'stack/kit/make_kit412.py'
LAB = 'ios-linux-' + 'lab'   # joined at run time: this file is exported and must not carry the lab's folder name
HOME = '/home/builder/work/' + LAB
RUN = '/run/' + LAB + '-1000'


def builder_function(name):
    # The builder stages a kit at import time, so only its two record functions are loaded.
    tree = ast.parse(BUILDER.read_text())
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ('portable_core_record', 'core_template')]
    scope = {'re': re, 'json': json}
    exec(compile(tree, str(BUILDER), 'exec'), scope)
    return scope[name]


def portable():
    return builder_function('portable_core_record')


class PortableCoreRecord(unittest.TestCase):
    record = {
        'kind': 'fastloop-diagnostic-incremental-core', 'passed': True, 'capabilities': ['live-time-page'],
        'diagnostic_receipt': 'a' * 64,
        'inputs': {'patches': [{'path': HOME + '/arm-workqueue/0001.patch'}]},
        'build': {'artifacts': {'bin/mldr': {'path': RUN + '/core/mldr', 'sha256': 'b' * 64}}},
        'steps': [{'argv': [HOME + '/native-build/tools/clang', '-I' + HOME + '/include', RUN + '/darling/src'],
                   'stderr': '/Users/builder/darling: ' + HOME + '/x'}],
        RUN + '/key': {'/home/builder/other': None, 'ci': '/home/runner/work'},
    }

    def test_lab_folders_become_tokens_in_keys_and_values(self):
        out = portable()(self.record)
        self.assertEqual(out['steps'][0]['argv'],
                         ['<NATIVE_BUILD>/tools/clang', '-I<LAB_WORK>/include', '<BUILD_RUN>/darling/src'])
        self.assertEqual(out['steps'][0]['stderr'], '<BUILD_HOME>/darling: <LAB_WORK>/x')
        self.assertEqual(out['<BUILD_RUN>/key'], {'<BUILD_HOME>/other': None, 'ci': '/home/runner/work'})
        self.assertEqual(out['build']['artifacts']['bin/mldr']['path'], '<BUILD_RUN>/core/mldr')
        rest = {k: v for k, v in out.items() if k != 'inputs'}
        self.assertNotIn(LAB, json.dumps(rest))
        self.assertNotIn('/home/builder', json.dumps(rest))

    def test_what_a_launch_reads_is_unchanged(self):
        out = portable()(self.record)
        for key in ('kind', 'passed', 'capabilities', 'diagnostic_receipt', 'inputs'):
            self.assertEqual(out[key], self.record[key], key)
        self.assertEqual(list(out['build']['artifacts']), ['bin/mldr'])
        self.assertEqual(out['build']['artifacts']['bin/mldr']['sha256'], 'b' * 64)

    def test_two_keys_that_would_become_one_are_refused(self):
        with self.assertRaises(AssertionError):
            portable()({RUN + '/a': 1, '<BUILD_RUN>/a': 2})

    def test_both_templates_go_through_it(self):
        text = BUILDER.read_text()
        for name, call in (('core.template.json', "core_template(core, json.loads((V10 / 'arm-workqueue/inputs.json')"),
                           ('fastloop-build-receipt.template.json', 'portable_core_record(')):
            line = text[text.index("put('core/%s'" % name):]
            self.assertIn(call, line[:200], name)


class CoreTemplate(unittest.TestCase):
    """core.template.json carries the kit's own launch inputs, never another tree's copy (SCRUB-GATE group 6: the .39 template
    carried the lab's inputs.json, a lab record path under a home folder and the private app's name)"""
    # the export's inputs.json: a record path the export's scrub made neutral
    vendored = {'patches': [{'file': 'patches/0001.patch', 'sha256': 'c' * 64}],
                'native_epoll_observation': {'path': '<LAB_WORK>/arm-workqueue/r/x/result.json'}}

    def core(self, inputs):
        return dict(PortableCoreRecord.record, inputs=inputs, build={'route': 'public', 'artifacts': {
            'src/startup/mldr/mldr': {'path': 'artifacts/mldr', 'sha256': 'b' * 64}}})

    def test_the_template_is_the_portable_record_with_the_kits_own_inputs(self):
        out = builder_function('core_template')(self.core(dict(self.vendored)), self.vendored)
        self.assertEqual(out['inputs'], self.vendored)
        self.assertEqual(out, portable()(self.core(dict(self.vendored))))
        self.assertIsNone(re.search(r'/home/(?!runner/)', json.dumps(out)))

    def test_a_record_with_another_trees_inputs_is_refused(self):
        """a lab core's record (the lab tree's inputs.json, with its home path) never becomes the kit's template"""
        lab = dict(self.vendored, native_epoll_observation={'path': HOME + '/arm-workqueue/r/x/result.json'})
        with self.assertRaisesRegex(SystemExit, "inputs are not the arm-workqueue/inputs.json this kit vendors"):
            builder_function('core_template')(self.core(lab), self.vendored)

    def test_a_home_folder_the_portable_record_missed_is_refused(self):
        core = self.core(dict(self.vendored))
        core['note'] = 'built in /Users/someone/darling'
        template = builder_function('core_template')   # its own scope: the stand-in below is this test's only
        template.__globals__['portable_core_record'] = lambda record: record   # a scrub that misses it
        with self.assertRaisesRegex(SystemExit, 'still names a home folder'):
            template(core, self.vendored)



class SourceOfferFromTheCore(unittest.TestCase):
    """The kit's stack/SOURCE-OFFER.json names the tarball of its own core's build, so it is the core folder's copy, which the
    core's build writes. The committed stack/legal/SOURCE-OFFER.json names no build's tarball (12-14: a kit sealed from the
    export took it and named a 4.37.17 tarball missing from its SHA256SUMS)."""

    def test_the_kit_offer_comes_from_the_core_folder(self):
        sources = {}
        for node in ast.walk(ast.parse(BUILDER.read_text())):
            if isinstance(node, ast.Tuple) and len(node.elts) == 2 and isinstance(node.elts[0], ast.Constant):
                sources.setdefault(node.elts[0].value, []).append(ast.unparse(node.elts[1]))
        self.assertEqual(sources.get('stack/SOURCE-OFFER.json'), ["CORE / 'SOURCE-OFFER.json'"])


if __name__ == '__main__':
    unittest.main()
