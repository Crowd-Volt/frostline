"""What a kit build from the repository alone needs from seal.py and the kit builder: a tree's base and series without a
`base` tag, runtime-base.json made by a step, the launch script optional in a tree build only, the infrastructure root from
FROSTLINE_INFRA_ROOT (the same root at seal and at build), the arm-inputs verifier only, and stack/rnskia made from the
pinned public archive. The Apple-file exclusion is test_kit_no_apple_files.py."""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

STACK = Path(__file__).resolve().parents[2] / 'stack'
# a caller's GIT_DIR, GIT_WORK_TREE or GIT_INDEX_FILE would point git at another repository: none reaches these tests
NOGIT = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
GENV = dict(NOGIT, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid', GIT_COMMITTER_NAME='t',
            GIT_COMMITTER_EMAIL='t@example.invalid', GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1')


def load(path, name, env=None):
    old = {k: os.environ.get(k) for k in (env or {})}
    for k, v in (env or {}).items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def seal(env=None):
    return load(STACK / 'seal.py', 'seal_under_test', dict({'FROSTLINE_INFRA_ROOT': None}, **(env or {})))


def builder_function(name, *helpers):
    # The kit builder stages a kit at import time, so only these functions (and the module values they read) are loaded.
    tree = ast.parse((STACK / 'kit/make_kit412.py').read_text())
    keep = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in (name,) + helpers]
    values = [n for n in tree.body if isinstance(n, ast.Assign) and [getattr(t, 'id', None) for t in n.targets] == ['V10_DIRS']]
    tree.body = values + keep
    scope = {'json': json}
    exec(compile(tree, 'make_kit412.py', 'exec'), scope)
    return scope[name]


def no_caller_git(case):
    patcher = mock.patch.dict(os.environ, NOGIT, clear=True)
    patcher.start()
    case.addCleanup(patcher.stop)


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *args], env=GENV, capture_output=True, text=True, check=True).stdout.strip()


def commit(repo, name, text):
    (Path(repo) / name).write_text(text)
    git(repo, 'add', name)
    git(repo, 'commit', '-qm', name)
    return git(repo, 'rev-parse', 'HEAD')


class BaseCommit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / 'tree'
        self.repo.mkdir()
        git(self.repo, 'init', '-q', '-b', 'main')
        no_caller_git(self)
        self.mod = seal()

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_tag_wins_when_there_is_one(self):
        commit(self.repo, 'a', '1')
        second = commit(self.repo, 'b', '2')
        commit(self.repo, 'c', '3')
        git(self.repo, 'tag', 'base', second)
        self.assertEqual(self.mod.base_commit(self.repo), second)

    def test_without_a_tag_the_one_root_commit_is_the_base(self):
        root = commit(self.repo, 'a', '1')
        commit(self.repo, 'b', '2')
        self.assertEqual(self.mod.base_commit(self.repo), root)

    def test_two_root_commits_without_a_tag_are_refused(self):
        commit(self.repo, 'a', '1')
        git(self.repo, 'checkout', '-q', '--orphan', 'other')
        commit(self.repo, 'b', '2')
        git(self.repo, 'merge', '-q', '--allow-unrelated-histories', '-m', 'm', 'main')
        with self.assertRaises(SystemExit) as cm:
            self.mod.base_commit(self.repo)
        self.assertIn('2 root commits', str(cm.exception))

    def test_an_untagged_tree_records_its_series_after_the_root(self):
        root = commit(self.repo, 'a', '1')
        commit(self.repo, 'b', '2')
        head = commit(self.repo, 'c', '3')
        rec = self.mod.tree_record(self.repo)
        self.assertEqual((rec['base'], rec['head'], rec['series']), (root, head, ['b', 'c']))

    def test_a_tagged_tree_records_its_series_after_the_tag(self):
        commit(self.repo, 'a', '1')
        second = commit(self.repo, 'b', '2')
        commit(self.repo, 'c', '3')
        git(self.repo, 'tag', 'base', second)
        self.assertEqual(self.mod.tree_record(self.repo)['series'], ['c'])


class RuntimeBaseConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.rt = Path(self.tmp.name) / 'ios-26.5-23F77-arm64'
        self.rt.mkdir()
        (self.rt / 'receipt.json').write_text(json.dumps({'complete': True}))
        self.mod = seal()

    def tearDown(self):
        self.tmp.cleanup()

    def receipt_sha(self):
        return hashlib.sha256((self.rt / 'receipt.json').read_bytes()).hexdigest()

    def test_the_setup_record_next_to_the_runtime_is_used_and_must_name_its_receipt(self):
        setup = self.rt.with_name(self.rt.name + '.setup.json')
        setup.write_text(json.dumps({'receipt_sha256': self.receipt_sha()}))
        self.assertEqual(self.mod.runtime_base_config(self.rt), {'path': str(self.rt), 'setup': str(setup)})
        setup.write_text(json.dumps({'receipt_sha256': '0' * 64}))
        with self.assertRaises(SystemExit):
            self.mod.runtime_base_config(self.rt)

    def test_no_setup_record_writes_the_path_alone(self):
        self.assertEqual(self.mod.runtime_base_config(self.rt), {'path': str(self.rt)})

    def test_an_incomplete_runtime_is_refused(self):
        (self.rt / 'receipt.json').write_text(json.dumps({'complete': False}))
        with self.assertRaises(SystemExit):
            self.mod.runtime_base_config(self.rt)

    def test_the_committed_file_is_what_the_step_writes(self):
        # the step writes json.dumps(config) + newline; the committed lab file has those bytes for its own values, with
        # the same keys in the same order
        text = (STACK / 'runtime-base.json').read_text()
        committed = json.loads(text)
        self.assertEqual(text, json.dumps(committed) + '\n')
        setup = self.rt.with_name(self.rt.name + '.setup.json')
        setup.write_text(json.dumps({'receipt_sha256': self.receipt_sha()}))
        self.assertEqual(list(self.mod.runtime_base_config(self.rt)), list(committed))


class InfrastructureRoot(unittest.TestCase):
    def test_unset_is_the_sealed_lab_recipe_in_its_order(self):
        # canon/stack/core.json is the lab's sealed recipe: unset, seal.py pins exactly its files, in its order
        mod = seal()
        sealed = json.loads((STACK / 'core.json').read_text())['shared_infrastructure']['files']
        self.assertEqual(mod.INFRASTRUCTURE, list(sealed))

    def test_unset_is_the_lab_recipe_with_its_two_lab_only_files(self):
        mod = seal()
        self.assertEqual(mod.SHARED, mod.LAB_SHARED)
        self.assertEqual(len(mod.LAB_ONLY), 2)
        self.assertEqual([mod.INFRASTRUCTURE[0], mod.INFRASTRUCTURE[2]], mod.LAB_ONLY)

    def test_set_pins_the_other_files_under_that_root(self):
        lab = seal()
        with tempfile.TemporaryDirectory() as root:
            mod = seal({'FROSTLINE_INFRA_ROOT': root})
            self.assertEqual(mod.SHARED, Path(root))
            self.assertEqual(mod.LAB_ONLY, [])
            self.assertEqual([str(Path(p).relative_to(root)) for p in mod.INFRASTRUCTURE],
                             [str(Path(p).relative_to(lab.LAB_SHARED)) for p in lab.INFRASTRUCTURE if p not in lab.LAB_ONLY])

    def test_every_file_the_tree_mode_pins_is_in_the_tree(self):
        # the tree mode pins runtime/<file> of the provider tree; each must exist in this repository's runtime/ (and the
        # runner's under the name this tree uses)
        lab = seal()
        runtime = STACK.parents[1] / 'runtime'
        rels = [Path(p).relative_to(lab.LAB_SHARED) for p in lab.INFRASTRUCTURE if p not in lab.LAB_ONLY]
        self.assertEqual([str(r) for r in rels if not (runtime / r).is_file()], [])

    def test_the_kit_builder_reads_the_same_variable(self):
        text = (STACK / 'kit/make_kit412.py').read_text()
        self.assertIn("V10 = Path(os.environ.get('FROSTLINE_INFRA_ROOT') or ", text)
        self.assertIn('_problem = infra_root_problem(recipe_lab, V10)', text)

    def test_the_builder_refuses_a_recipe_sealed_for_another_root(self):
        problem = builder_function('infra_root_problem')
        lab = seal()
        recipe = {'shared_infrastructure': {'files': {p: '0' * 64 for p in lab.INFRASTRUCTURE}}}
        self.assertIsNone(problem(recipe, lab.LAB_SHARED))
        with tempfile.TemporaryDirectory() as root:
            self.assertIn('FROSTLINE_INFRA_ROOT', problem(recipe, Path(root)))


class LaunchScript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_the_lab_must_have_it(self):
        mod = seal()
        mod.LAUNCH = Path(self.tmp.name) / 'launch.sh'
        with mock.patch.dict(os.environ, {'FROSTLINE_INFRA_ROOT': ''}):
            with self.assertRaises(SystemExit):
                mod.launch_record()
            mod.LAUNCH.write_text('#!/bin/sh\n')
            self.assertEqual(mod.launch_record()['sha256'], hashlib.sha256(b'#!/bin/sh\n').hexdigest())

    def test_a_tree_build_seals_without_it(self):
        mod = seal()
        mod.LAUNCH = Path(self.tmp.name) / 'launch.sh'
        with mock.patch.dict(os.environ, {'FROSTLINE_INFRA_ROOT': self.tmp.name}):
            rec = mod.launch_record()
        self.assertEqual((rec['command'], rec['sha256'], list(rec)), (None, None, ['command', 'sha256', 'seal_sha256']))


class VendoredInfra(unittest.TestCase):
    def test_a_kit_from_the_tree_vendors_only_the_verifier_of_arm_inputs(self):
        files = builder_function('vendored_infra_files')
        with tempfile.TemporaryDirectory() as d:
            v10 = Path(d)
            for rel in ('arm-inputs/verify_extract.py', 'arm-inputs/acquire.py', 'arm-inputs/README.md',
                        'arm-inputs/tests/test_roundtrip.py', 'arm-dnssd/serve.py', 'arm-dnssd/run.log'):
                (v10 / rel).parent.mkdir(parents=True, exist_ok=True)
                (v10 / rel).write_text('x')
            self.assertEqual(files(v10, True), ['arm-dnssd/serve.py', 'arm-inputs/verify_extract.py'])
            self.assertEqual(files(v10, False), ['arm-dnssd/serve.py', 'arm-inputs/README.md', 'arm-inputs/acquire.py',
                                                 'arm-inputs/tests/test_roundtrip.py', 'arm-inputs/verify_extract.py'])


class TreeKitInputs(unittest.TestCase):
    def test_the_tree_kit_inputs_py_names_only_files_the_kit_vendors(self):
        # tool() hashes these on every run's runtime-after verify: a name the kit leaves out fails every run at its end
        convert = builder_function('tree_kit_inputs', 'sub')
        files = builder_function('vendored_infra_files')
        runtime = STACK.parents[1] / 'runtime'
        text = (runtime / 'ui-runtime-inputs/inputs.py').read_text()
        self.assertEqual(convert(text, False), text)
        tree = convert(text, True)
        names = sorted(set(re.findall(r"HERE\.parent / '([^']+)'", tree.split('def tool():')[1].split('def ')[0])))
        self.assertIn('arm-inputs/verify_extract.py', names)
        self.assertEqual([n for n in names if n not in files(runtime, True)], [])


class Rnskia(unittest.TestCase):
    def setUp(self):
        self.mod = load(STACK / 'kit/fetch_rnskia.py', 'fetch_rnskia_under_test')
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def archive(self, members):
        path = self.dir / 'pkg.tgz'
        with tarfile.open(path, 'w:gz') as tf:
            for name, data in members:
                info = tarfile.TarInfo(name)
                if data is None:
                    info.type, info.linkname = tarfile.SYMTYPE, 'elsewhere'
                    tf.addfile(info)
                else:
                    info.size = len(data)
                    tf.addfile(info, io.BytesIO(data))
        return path

    def test_keeps_include_and_skcms_only_and_checks_the_tree(self):
        path = self.archive([('package/cpp/skia/include/core/A.h', b'a'), ('package/cpp/skia/modules/skcms/B.h', b'b'),
                             ('package/cpp/skia/modules/svg/C.h', b'c'), ('package/README.md', b'r')])
        stack = self.dir / 'stack'
        stack.mkdir()
        made = self.dir / 'probe'
        self.mod.extract(path, made)
        digest, count = self.mod.tree_digest(made)
        self.assertEqual(count, 2)
        out = self.mod.build(stack, path, self.mod.sha(path), digest, 2)
        self.assertEqual(sorted(str(p.relative_to(out)) for p in out.rglob('*') if p.is_file()),
                         ['cpp/skia/include/core/A.h', 'cpp/skia/modules/skcms/B.h'])
        self.assertEqual(seal().tree_digest(out), digest)

    def test_a_wrong_archive_or_tree_writes_nothing(self):
        path = self.archive([('package/cpp/skia/include/A.h', b'a')])
        stack = self.dir / 'stack'
        stack.mkdir()
        with self.assertRaises(SystemExit):
            self.mod.build(stack, path, '0' * 64, '0' * 64, 1)
        with self.assertRaises(SystemExit):
            self.mod.build(stack, path, self.mod.sha(path), '0' * 64, 1)
        self.assertFalse((stack / 'rnskia').exists())

    def test_a_link_in_the_kept_part_is_refused(self):
        path = self.archive([('package/cpp/skia/include/L.h', None)])
        with self.assertRaises(SystemExit):
            self.mod.extract(path, self.dir / 'out')


if __name__ == '__main__':
    unittest.main()
