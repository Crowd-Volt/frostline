"""What a kit build from the repository alone needs from seal.py and the kit builder: a tree's base and series without a
`base` tag, the runtime base layer from the inputs' `runtime`, no lab launch script, the infrastructure from the inputs'
optional `infra` (the same at seal and at build), the arm-inputs verifier only, and rnskia made from the pinned public
archive into the inputs' cache. The Apple-file exclusion is test_kit_no_apple_files.py."""

from __future__ import annotations

import ast
import contextlib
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


def seal():
    return load(STACK / 'seal.py', 'seal_under_test')


def builder_function(name, *helpers):
    # The kit builder stages a kit at import time, so only these functions (and the module values they read) are loaded.
    tree = ast.parse((STACK / 'kit/make_kit412.py').read_text())
    keep = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in (name,) + helpers]
    values = [n for n in tree.body if isinstance(n, ast.Assign) and [getattr(t, 'id', None) for t in n.targets] in (['V10_DIRS'], ['TREE_EDITS'])]
    tree.body = values + keep
    scope = {'json': json, '_seal': seal()}   # the builder's seal module: one kit_evidence rule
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


class RuntimeBase(unittest.TestCase):
    """The recipe's base layer is the runtime the inputs' `runtime` names: a RuntimeRoot whose folder holds setup's receipt."""

    FP = 'f' * 64

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.layer = Path(self.tmp.name) / 'ios-26.5-23F77-arm64'
        (self.layer / 'RuntimeRoot').mkdir(parents=True)
        self.receipt({})
        self.mod = seal()

    def receipt(self, extra):
        fields = {'complete': True, 'inventory_sha256': self.FP, 'entries': 3, 'files': 2, 'symlinks': 1, 'bytes': 9,
                  'source_full_manifest_sha256': 'm' * 64, 'stat_digest': 's' * 64}
        (self.layer / 'receipt.json').write_text(json.dumps(dict(fields, **extra)))

    def base(self):
        return self.mod._runtime_base(str(self.layer / 'RuntimeRoot'), self.FP)

    def receipt_sha(self):
        return hashlib.sha256((self.layer / 'receipt.json').read_bytes()).hexdigest()

    def test_a_sealed_runtime_is_the_base_layer(self):
        got = self.base()
        self.assertEqual(got['path'], str(self.layer))
        self.assertEqual(got['receipt_sha256'], self.receipt_sha())
        self.assertNotIn('setup', got)

    def test_the_setup_record_beside_it_is_recorded_and_must_name_its_receipt(self):
        setup = self.layer.with_name(self.layer.name + '.setup.json')
        setup.write_text(json.dumps({'receipt_sha256': self.receipt_sha(), 'source': 'download'}))
        self.assertEqual(self.base()['setup']['path'], str(setup))
        setup.write_text(json.dumps({'receipt_sha256': '0' * 64}))
        with self.assertRaisesRegex(SystemExit, 'names another receipt'):
            self.base()

    def test_an_incomplete_runtime_or_one_of_another_fingerprint_is_refused(self):
        self.receipt({'complete': False})
        with self.assertRaisesRegex(SystemExit, 'does not say complete'):
            self.base()
        self.receipt({'inventory_sha256': '0' * 64})
        with self.assertRaisesRegex(SystemExit, 'fingerprint'):
            self.base()

    def test_a_folder_that_is_no_runtimeroot_of_a_sealed_runtime_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "inputs' 'runtime'"):
            self.mod._runtime_base(str(self.layer), self.FP)
        (self.layer / 'receipt.json').unlink()
        with self.assertRaisesRegex(SystemExit, "inputs' 'runtime'"):
            self.base()

    def test_no_file_in_the_tree_names_the_runtime(self):
        # the inputs file is the one way to name it
        self.assertFalse((STACK / 'runtime-base.json').exists())
        self.assertNotIn("'runtime-base'", (STACK / 'seal.py').read_text())


def sealed_lab_files():
    """canon/stack/core.json's shared infrastructure (the lab's sealed recipe) as paths relative to the lab root, in order"""
    files = list(json.loads((STACK / 'core.json').read_text())['shared_infrastructure']['files'])
    root = next(Path(p).parents[4] for p in files if p.endswith('/app-runner/run.py'))
    return [os.path.relpath(p, root) for p in files]


def lab_root(tmp):
    """a lab root holding the two files only a lab has"""
    mod = seal()
    root = Path(tmp) / 'lab'
    for rel in mod.LAB_ONLY:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text('')
    return root


class InfrastructureRoot(unittest.TestCase):
    """The inputs' optional `infra` is the one switch: absent, the tree's runtime/; present, a lab root with both lab files."""

    def test_a_lab_root_pins_the_sealed_lab_recipe_in_its_order(self):
        # canon/stack/core.json is the lab's sealed recipe: a lab root pins exactly its files, in its order, the two
        # lab-only ones included
        with tempfile.TemporaryDirectory() as tmp:
            root = lab_root(tmp)
            shared, lab_only, files = seal().infrastructure(str(root))
            self.assertEqual(shared, root / 'tool/fastloop-app5-taskBfix/runtime-verdict10')
            self.assertEqual([os.path.relpath(p, root) for p in files], sealed_lab_files())
            self.assertEqual([files[0], files[2]], lab_only)
            self.assertEqual(lab_only[0], str(root / 'fastloop-fix1-stage/launch-observed-app5-3.py'))

    def test_no_infra_is_the_provider_trees_runtime_folder(self):
        mod = seal()
        shared, lab_only, files = mod.infrastructure()
        # the checkout this stack/ sits in, at its root: the repository's runtime/ (a lab tree's frostline/ only with infra)
        self.assertEqual(shared, STACK.parents[1] / 'runtime')
        self.assertEqual((mod.provider(None), mod.provider('/lab')), (STACK.parents[1], mod.PROVIDER))
        self.assertEqual(lab_only, [])
        self.assertEqual(len(files), len(mod.SHARED_FILES))

    def test_a_root_without_either_lab_file_is_refused(self):
        mod = seal()
        for missing in mod.LAB_ONLY:
            with tempfile.TemporaryDirectory() as tmp:
                root = lab_root(tmp)
                (root / missing).unlink()
                with self.assertRaisesRegex(SystemExit, "'infra' folder .* is no lab root: it has no .*" + Path(missing).name):
                    mod.infrastructure(str(root))

    def test_no_environment_variable_or_file_switches_the_mode(self):
        text = (STACK / 'seal.py').read_text()
        self.assertNotIn('FROSTLINE_INFRA_ROOT', text)
        self.assertNotIn('os.environ', text.split('def infrastructure(')[1].split('\ndef ')[0])
        with mock.patch.dict(os.environ, {'FROSTLINE_INFRA_ROOT': '/nowhere'}):
            self.assertEqual(seal().infrastructure()[1], [])

    def test_every_file_the_tree_mode_pins_is_in_the_tree(self):
        # the tree mode pins runtime/<file> of the provider tree; each must exist in this repository's runtime/ (and the
        # runner's under the name this tree uses)
        mod = seal()
        runtime = STACK.parents[1] / 'runtime'
        self.assertEqual([f for f in mod.SHARED_FILES if not (runtime / f).is_file()], [])

    def test_the_kit_builder_takes_the_folder_and_the_mode_from_seal(self):
        text = (STACK / 'kit/make_kit412.py').read_text()
        self.assertIn("V10, _lab_only, _ = _seal.infrastructure(INPUTS.get('infra'))", text)
        self.assertIn('FROM_TREE = not _lab_only', text)
        self.assertIn('_problem = infra_root_problem(recipe_lab, V10)', text)
        self.assertNotIn('FROSTLINE_INFRA_ROOT', text)

    def test_the_builder_refuses_a_recipe_sealed_for_another_root(self):
        problem = builder_function('infra_root_problem')
        with tempfile.TemporaryDirectory() as tmp:
            shared, _, files = seal().infrastructure(str(lab_root(tmp)))
            recipe = {'shared_infrastructure': {'files': {p: '0' * 64 for p in files}}}
            self.assertIsNone(problem(recipe, shared))
            with tempfile.TemporaryDirectory() as root:
                self.assertIn("'infra'", problem(recipe, Path(root)))


class XctAdditions(unittest.TestCase):
    """`frostline test` on the lab route runs with the recipe's additions_xct: the tree the inputs' optional additions_xct
    names (frostline setup made it from the user's Xcode), pinned by its receipt and checked again by verify."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.xct = self.root / 'additions-xct'
        (self.xct / 'resources/Developer/Library/Xcode/Agents').mkdir(parents=True)
        (self.xct / 'resources/Developer/Library/Xcode/Agents/xctest').write_bytes(b'agent')
        (self.xct / 'receipt.json').write_text(json.dumps({'kind': 'additions', 'resources': [{'path': 'x'}]}))
        (self.root / 'core').mkdir()
        kernel = 'src/external/xnu/darling/src/libsystem_kernel/libsystem_kernel.dylib'
        server = 'src/external/darlingserver/darlingserver'
        (self.root / 'core/core.json').write_text(json.dumps({'build': {'artifacts': {kernel: {'sha256': 'k'},
                                                                                      server: {'sha256': 's'}}}}))
        (self.root / 'core/fastloop-build-receipt.json').write_text('{}')
        self.mod = seal()
        self.entries: list = []
        self.entry: dict = {'series_digest': {}}

    def build(self, **inputs: str) -> dict:
        mod = self.mod
        stubs = dict(git=lambda *a: '', tree_record=lambda r: {}, _runner=lambda n, r: {}, tree=lambda *a, **k: {},
                     tree_digest=lambda r: '', rnskia_tree=lambda c: self.root, derived_tree=lambda d, f: self.root,
                     _runtime_base=lambda r, f: {}, descriptor_fingerprint=lambda: '', _xct=lambda d, r: {},
                     infrastructure=lambda i=None: (self.root, [], []), core_darling=lambda c: {},
                     core_problems=lambda c, i: [],
                     core_entry=lambda c, r, n, series_tree=None: self.entries.append(series_tree) or dict(self.entry))
        real_record = mod.additions_record
        stubs['additions_record'] = lambda d, use: real_record(d, use) if Path(d) == self.xct else {}
        base = {'core': str(self.root / 'core'), 'derived': str(self.root), 'cache': str(self.root),
                'runtime': str(self.root), 'xct': 'build'}
        with mock.patch.multiple(mod, **stubs), mock.patch.object(mod, 'sha', side_effect=lambda p: (
                hashlib.sha256(Path(p).read_bytes()).hexdigest() if Path(p).is_file() else '0' * 64)):
            return mod.build(dict(base, **inputs))

    def test_the_lab_recipe_pins_the_tree_the_inputs_name(self) -> None:
        recipe = self.build(additions_xct=str(self.xct))
        pick = recipe['additions_xct']
        self.assertEqual(pick['path'], str(self.xct))
        self.assertEqual(pick['receipt_sha256'], hashlib.sha256((self.xct / 'receipt.json').read_bytes()).hexdigest())
        # what the lab route's frostline test then looks for (launch.py's receipt check, the xctest agent under resources/)
        self.assertTrue((Path(pick['path']) / 'resources/Developer/Library/Xcode/Agents/xctest').is_file())
        self.assertNotIn('additions_xct', self.build())

    def test_a_tree_seal_reads_the_core_s_series_from_its_provider_checkout(self) -> None:
        """G7: a tree seal checks the core against its own provider checkout's series (a lab seal's darling_tools rule is
        test_core_record's), and the recipe's darling_tree carries the digest core_entry recorded"""
        recipe = self.build()
        self.assertEqual(self.entries, [self.mod.provider(None)])
        self.assertEqual(recipe['darling_tree']['series_digest'], {})

    def test_the_recipe_s_darling_tree_holds_the_route_drift_report_the_core_entry_pins(self) -> None:
        """beside the series digest: the bytes core_entry checked and pinned, read again by their pin; a report changed since
        is refused, and a core entry with no pin (a contributor seal's) gives a darling_tree without one"""
        drift = self.root / 'core/route_drift.json'
        drift.write_text(json.dumps({'equal': True, 'run': 'lab3-x'}))
        self.entry['route_drift'] = {'path': str(drift), 'sha256': hashlib.sha256(drift.read_bytes()).hexdigest()}
        self.assertEqual(self.build()['darling_tree']['route_drift'], {'equal': True, 'run': 'lab3-x'})
        drift.write_text(json.dumps({'equal': True, 'run': 'lab3-y'}))
        with self.assertRaisesRegex(SystemExit, 'core is refused: differs: .*route_drift.json'):
            self.build()
        del self.entry['route_drift']
        self.assertNotIn('route_drift', self.build()['darling_tree'])

    def test_a_folder_that_is_no_xct_additions_tree_is_refused_by_its_key(self) -> None:
        (self.xct / 'receipt.json').unlink()
        with self.assertRaises(SystemExit) as caught:
            self.build(additions_xct=str(self.xct))
        self.assertIn("'additions_xct'", str(caught.exception))

    def test_verify_checks_its_receipt_again(self) -> None:
        text = (STACK / 'seal.py').read_text().split('def verify(')[1].split('\ndef ')[0]
        self.assertIn("('additions', 'additions_glass', 'additions_car', 'additions_xct')", text)


class TreeSeal(unittest.TestCase):
    """A tree seal (no `infra`): the provider is this checkout, the Darling source is the core's own record, the harness is
    pinned file by file, and the recipe goes into the inputs' work folder, never over the lab's stack/core.json."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mod = seal()

    def test_the_darling_source_is_the_core_builds_record(self) -> None:
        core = self.root / 'core'
        core.mkdir()
        with self.assertRaisesRegex(SystemExit, "'core' folder .* has no core-public.json of a core build"):
            self.mod.core_darling(str(core))
        (core / 'core-public.json').write_text(json.dumps({'kind': 'frostline-other', 'series_head_tree': 'a'}))
        with self.assertRaisesRegex(SystemExit, 'core-public.json of a core build'):
            self.mod.core_darling(str(core))
        (core / 'core-public.json').write_text(json.dumps({'kind': 'frostline-core-public', 'series_head_tree': 'a' * 40,
                                                           'series_at': 'c' * 40, 'artifacts': {}}))
        got = self.mod.core_darling(str(core))
        self.assertEqual((got['tree'], got['series_at'], got['path']), ('a' * 40, 'c' * 40, str(core / 'core-public.json')))
        self.assertNotIn('artifacts', got)

    def test_a_derived_folder_without_a_derive_is_refused_by_name(self) -> None:
        with self.assertRaisesRegex(SystemExit, "'derived' folder .* has no additions/derive.json: derive_inputs.py derive"):
            self.mod.derived_tree(str(self.root), 'additions')

    def harness(self, folder: Path) -> None:
        for rel in self.mod.HARNESS_FILES:
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            (folder / rel).write_text(rel)

    def test_the_harness_is_pinned_from_the_root_of_its_mode(self) -> None:
        self.harness(self.root / 'runtime')
        self.harness(self.root / 'frozen')
        tree = self.mod.harness_record({}, self.root)
        self.assertEqual(tree['path'], str(self.root / 'runtime'))
        self.assertEqual(set(tree['files']), set(self.mod.HARNESS_FILES))
        lab = self.mod.harness_record({'infra': '/lab', 'harness': str(self.root / 'frozen')}, self.root)
        self.assertEqual(lab['path'], str(self.root / 'frozen'))
        (self.root / 'frozen/arm-hello/hello.py').unlink()
        with self.assertRaisesRegex(SystemExit, "harness folder .*frozen .* has no arm-hello/hello.py"):
            self.mod.harness_record({'infra': '/lab', 'harness': str(self.root / 'frozen')}, self.root)
        # the kit builder ships these files only when each is the one sealed
        text = (STACK / 'kit/make_kit412.py').read_text()
        self.assertIn("if recipe_lab['harness'] != {'path': str(HELLO), 'files': {rel: sha(HELLO / rel) for rel in "
                      '_seal.HARNESS_FILES}}:', text)

    def test_a_tree_seal_writes_its_recipe_into_the_work_folder(self) -> None:
        inputs = {'format': 'frostline-kit-inputs-1', 'xct': 'omit'}
        for key in ('runtime', 'derived', 'core', 'cache', 'work'):
            (self.root / key).mkdir()
            inputs[key] = str(self.root / key)
        (self.root / 'inputs.json').write_text(json.dumps(inputs))
        lab = self.root / 'lab-core.json'
        with mock.patch.object(self.mod, 'build', return_value={'kind': 'frostline-canon3-recipe'}), \
                mock.patch.object(self.mod, 'RECIPE', lab), mock.patch.object(self.mod, 'RECEIPT', self.root / 'lab-receipt.json'), \
                mock.patch('sys.argv', 'seal.py seal --inputs'.split() + [str(self.root / 'inputs.json')]), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.mod.main(), 0)
        self.assertEqual(json.loads((self.root / 'work/recipe/core.json').read_text()), {'kind': 'frostline-canon3-recipe'})
        self.assertFalse(lab.exists())
        self.assertEqual(self.mod.tree_recipe(inputs), self.root / 'work/recipe/core.json')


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
            # the lab's kit vendors the whole folder but its tests (seal.kit_evidence, scrub gate 12-14)
            self.assertEqual(files(v10, False), ['arm-dnssd/serve.py', 'arm-inputs/README.md', 'arm-inputs/acquire.py',
                                                 'arm-inputs/verify_extract.py'])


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


class TreeReceiptTemplate(unittest.TestCase):
    def setUp(self):
        self.convert = builder_function('tree_receipt_template')
        self.vendored = builder_function('vendored_infra_files')(STACK.parents[1] / 'runtime', True)
        self.text = (STACK / 'derive-spec/runtime/receipt.template.json').read_text()

    def test_the_tree_kit_receipt_template_names_only_files_the_kit_vendors(self):
        # frostline_derive.runtime_receipt hashes every tool file the template names from the kit's infra/runtime-verdict10:
        # a name the kit leaves out fails the install's derive (int r6 12-15: arm-inputs/acquire.py, FileNotFoundError)
        self.assertEqual(self.convert(self.text, None), self.text)   # a lab kit vendors every helper
        tool = json.loads(self.convert(self.text, self.vendored))['tool']['files_sha256']
        self.assertIn('runtime/arm-inputs/verify_extract.py', tool)
        self.assertNotIn('runtime/arm-inputs/acquire.py', tool)
        rest = json.loads(self.text)
        rest['tool']['files_sha256'] = tool
        self.assertEqual(json.loads(self.convert(self.text, self.vendored)), rest)   # nothing else changes

    def test_a_template_naming_a_helper_the_tree_kit_does_not_vendor_is_refused(self):
        r = json.loads(self.text)
        r['tool']['files_sha256']['runtime/arm-inputs/README.md'] = '0' * 64
        with self.assertRaisesRegex(SystemExit, 'names runtime/arm-inputs/README.md, which a kit from the tree does not vendor'):
            self.convert(json.dumps(r), self.vendored)
        r = json.loads(self.text)
        del r['tool']['files_sha256']['runtime/arm-inputs/acquire.py']   # a template that no longer names it is fine
        self.assertNotIn('runtime/arm-inputs/acquire.py', json.loads(self.convert(json.dumps(r), self.vendored))['tool']['files_sha256'])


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
        cache = self.dir / 'cache'
        cache.mkdir()
        made = self.dir / 'probe'
        self.mod.extract(path, made)
        digest, count = self.mod.tree_digest(made)
        self.assertEqual(count, 2)
        out = self.mod.build(cache, path, self.mod.sha(path), digest, 2)
        self.assertEqual(out, cache / 'rnskia')
        self.assertEqual(sorted(str(p.relative_to(out)) for p in out.rglob('*') if p.is_file()),
                         ['cpp/skia/include/core/A.h', 'cpp/skia/modules/skcms/B.h'])
        self.assertEqual(seal().tree_digest(out), digest)

    def test_a_wrong_archive_or_tree_writes_nothing(self):
        path = self.archive([('package/cpp/skia/include/A.h', b'a')])
        cache = self.dir / 'cache'
        cache.mkdir()
        with self.assertRaises(SystemExit):
            self.mod.build(cache, path, '0' * 64, '0' * 64, 1)
        with self.assertRaises(SystemExit):
            self.mod.build(cache, path, self.mod.sha(path), '0' * 64, 1)
        self.assertFalse((cache / 'rnskia').exists())

    def test_the_seal_takes_rnskia_from_the_cache_only_at_the_pinned_digest(self):
        cache = self.dir / 'cache'
        with self.assertRaisesRegex(SystemExit, "inputs' 'cache' has no rnskia/ of digest " + self.mod.TREE_SHA256[:12]):
            seal().rnskia_tree(cache)
        (cache / 'rnskia/cpp/skia/include').mkdir(parents=True)
        (cache / 'rnskia/cpp/skia/include/A.h').write_text('a')
        with self.assertRaisesRegex(SystemExit, 'run kit/fetch_rnskia.py'):
            seal().rnskia_tree(cache)

    def test_a_link_in_the_kept_part_is_refused(self):
        path = self.archive([('package/cpp/skia/include/L.h', None)])
        with self.assertRaises(SystemExit):
            self.mod.extract(path, self.dir / 'out')


if __name__ == '__main__':
    unittest.main()
