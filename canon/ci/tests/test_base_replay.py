"""canon/darling/base_replay.py: the 132-patch chain in builder order with every pin checked, a changed patch refused, git apply
taking the patch's paths from the replay folder even inside another work tree, and the gate's tree id unchanged by a
caller's GIT_ variables. The replay against the fork itself is a lab run (BOOTSTRAP-public.md section 2)."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('base_replay_under_test', REPO / 'canon/darling/base_replay.py')
br = importlib.util.module_from_spec(spec)
spec.loader.exec_module(br)

HOSTILE = {'GIT_DIR': '/nonexistent/.git', 'GIT_WORK_TREE': '/nonexistent', 'GIT_INDEX_FILE': '/nonexistent/index',
           'GIT_CEILING_DIRECTORIES': '', 'GIT_CONFIG_PARAMETERS': "'core.autocrlf'='true'"}


class Chain(unittest.TestCase):
    def test_builder_order_and_pins(self) -> None:
        c = [(repo, p.relative_to(REPO).as_posix()) for repo, p in br.chain()]
        self.assertEqual(len(c), 132)
        self.assertEqual([p.split('/')[1] for _, p in c[:2]], ['arm-bootstrap'] * 2)
        self.assertEqual({p.split('/')[1] for _, p in c[2:26]}, {'arm-hello'})
        self.assertEqual(c[26], ('src/external/xnu', 'runtime/arm-cpu-query/patches/0001-match-linux-syscall-fixed-argument-abi.patch'))
        tail = [p.rsplit('/', 1)[1][:4] for _, p in c[27:]]
        self.assertEqual(tail, [f'{n:04d}' for n in range(1, 104)] + ['0105', '0106'])

    def test_a_changed_patch_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            rt = Path(t) / 'runtime'
            for folder in ('arm-bootstrap', 'arm-hello', 'arm-cpu-query', 'arm-workqueue'):
                shutil.copytree(REPO / 'runtime' / folder / 'patches', rt / folder / 'patches')
            for folder, name in br.SOURCES:
                shutil.copy(REPO / 'runtime' / folder / name, rt / folder / name)
            self.assertEqual(len(br.chain(rt)), 132)
            victim = rt / 'arm-workqueue/patches' / sorted(os.listdir(rt / 'arm-workqueue/patches'))[0]
            victim.write_bytes(victim.read_bytes() + b'\n')
            with self.assertRaisesRegex(br.Refused, victim.name):
                br.chain(rt)


class Apply(unittest.TestCase):
    def test_paths_come_from_the_replay_folder_inside_another_work_tree(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            outer = Path(t)
            subprocess.run(['git', 'init', '-q', str(outer)], check=True, env=br.env())
            tree = outer / 'out/tree'
            (tree / 'src/a').mkdir(parents=True)
            (tree / 'src/a/f.txt').write_text('one\n')
            patch = outer / 'p.patch'
            patch.write_text('--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-one\n+two\n')
            with mock.patch.object(br, 'REPO', outer), mock.patch.dict(os.environ, HOSTILE):
                br.apply(tree, 'src/a', patch)
            self.assertEqual((tree / 'src/a/f.txt').read_text(), 'two\n')

    def test_a_patch_that_does_not_apply_is_named(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            tree = Path(t) / 'tree'
            (tree / 'r').mkdir(parents=True)
            (tree / 'r/f.txt').write_text('other\n')
            patch = Path(t) / 'p.patch'
            patch.write_text('--- a/f.txt\n+++ b/f.txt\n@@ -1 +1 @@\n-one\n+two\n')
            with mock.patch.object(br, 'REPO', Path(t)), self.assertRaisesRegex(br.Refused, 'p.patch does not apply in r'):
                br.apply(tree, 'r', patch)


class Gate(unittest.TestCase):
    def make(self, root: Path) -> Path:
        for sub in br.GATED:
            d = root / 'tree' / sub
            d.mkdir(parents=True)
            (d / 'crlf.txt').write_bytes(b'a\r\nb\r\n')
            (d / '.gitignore').write_text('*.o\n')
            (d / 'kept.o').write_text('tracked in canon\n')
        x = root / 'tree' / br.GATED[0] / 'run.sh'
        x.write_text('#!/bin/sh\n')
        x.chmod(0o755)
        return root

    def expected(self, root: Path) -> str:
        # an independent index: the same files hashed one by one
        e = dict(br.env(), GIT_INDEX_FILE=str(root / 'expect.index'))
        objs = root / 'objs'
        subprocess.run(['git', 'init', '-q', '--bare', str(objs)], check=True, env=br.env())
        e['GIT_DIR'] = str(objs)

        def add(path: Path, name: str, mode: str) -> None:
            sha = subprocess.run(['git', 'hash-object', '-w', '--no-filters', str(path)], check=True, env=e,
                                 capture_output=True, text=True).stdout.strip()
            subprocess.run(['git', 'update-index', '--add', '--cacheinfo', f'{mode},{sha},{name}'], check=True, env=e)
        attrs = root / 'attrs'
        attrs.write_bytes(b'* -text\n')
        add(attrs, '.gitattributes', '100644')
        for sub in br.GATED:
            for f in sorted((root / 'tree' / sub).iterdir()):
                add(f, f'{sub}/{f.name}', '100755' if os.access(f, os.X_OK) else '100644')
        return subprocess.run(['git', 'write-tree'], check=True, env=e, capture_output=True, text=True).stdout.strip()

    def test_tree_id_keeps_bytes_modes_and_ignored_files_under_a_hostile_env(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            root = self.make(Path(t))
            want = self.expected(root)
            with mock.patch.dict(os.environ, HOSTILE):
                got = br.gate(root)
            self.assertEqual(got, want)
            with self.assertRaisesRegex(br.Refused, 'exists'):
                br.gate(root)

    def test_gate_before_replay_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as t, self.assertRaisesRegex(br.Refused, 'run replay first'):
            br.gate(Path(t))


class Fetch(unittest.TestCase):
    def run_git(self, *args: str, cwd: Path) -> str:
        e = dict(br.env(), GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid', GIT_COMMITTER_NAME='t',
                 GIT_COMMITTER_EMAIL='t@example.invalid')
        return subprocess.run(['git', '-c', 'protocol.file.allow=always', *args], cwd=cwd, env=e, check=True,
                              capture_output=True, text=True).stdout.strip()

    def repo(self, path: Path, text: str) -> str:
        path.mkdir(parents=True)
        self.run_git('init', '-q', cwd=path)
        (path / 'f.txt').write_text(text)
        self.run_git('add', '-A', cwd=path)
        self.run_git('commit', '-qm', text, cwd=path)
        return self.run_git('rev-parse', 'HEAD', cwd=path)

    def test_a_submodule_the_owner_lacks_comes_from_upstream_at_its_gitlink(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            xnu = self.repo(root / 'owner/darling-xnu.git', 'owner xnu')
            self.repo(root / 'upstream/darling-xnu.git', 'upstream xnu')
            plat = self.repo(root / 'upstream/darling-libplatform.git', 'upstream libplatform')
            # a later commit the gitlink does not name: fetch must check out the pin, not the branch head
            (root / 'upstream/darling-libplatform.git/f.txt').write_text('later')
            self.run_git('commit', '-qam', 'later', cwd=root / 'upstream/darling-libplatform.git')
            sup = root / 'owner/darling'
            self.repo(sup, 'super')
            (sup / '.gitmodules').write_text(
                '[submodule "src/external/xnu"]\n\tpath = src/external/xnu\n\turl = ../darling-xnu.git\n'
                '[submodule "src/external/libplatform"]\n\tpath = src/external/libplatform\n\turl = ../darling-libplatform.git\n'
                '[submodule "src/external/other"]\n\tpath = src/external/other\n\turl = ../darling-other.git\n')
            for path, sha in (('src/external/xnu', xnu), ('src/external/libplatform', plat), ('src/external/other', xnu)):
                self.run_git('update-index', '--add', '--cacheinfo', f'160000,{sha},{path}', cwd=sup)
            self.run_git('add', '.gitmodules', cwd=sup)
            self.run_git('commit', '-qm', 'submodules', cwd=sup)
            lock = root / 'inputs.lock.json'
            lock.write_text(json.dumps({'darling': {'url': f'file://{sup}', 'commit': self.run_git('rev-parse', 'HEAD', cwd=sup)}}))
            fork = root / 'cache/darling'
            with mock.patch.object(br, 'LOCK', lock), mock.patch.object(br, 'SUBMODULES', ('xnu', 'libplatform')), \
                    mock.patch.dict(os.environ, HOSTILE):
                got = br.fetch(fork, upstream=f'file://{root}/upstream', config=('protocol.file.allow=always',))
            self.assertEqual(got, [('src/external/xnu', f'file://{root}/owner'),
                                   ('src/external/libplatform', f'file://{root}/upstream')])
            self.assertEqual((fork / 'src/external/xnu/f.txt').read_text(), 'owner xnu')
            self.assertEqual((fork / 'src/external/libplatform/f.txt').read_text(), 'upstream libplatform')
            self.assertFalse((fork / 'src/external/other/f.txt').exists())   # not one of the 5, and no --all



class ForkLocation(unittest.TestCase):
    """The lock pins what the fork is (URL, commit, tree), never where a clone of it lives: --fork or the work folder's fork/."""

    def test_the_lock_names_no_clone_location(self) -> None:
        darling = json.loads(br.LOCK.read_text())['darling']
        self.assertNotIn('cache', darling)
        self.assertTrue({'url', 'commit', 'tree'} <= set(darling))

    def test_no_fork_and_no_work_folder_is_refused(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(br.WORK_ENV, None)
            with self.assertRaisesRegex(br.Refused, r'--fork F, or set ARM_BOOTSTRAP_PRIVATE'):
                br.fork_of(None)
            self.assertEqual(br.main(['replay', '--out', '/nonexistent/out']), 2)

    def test_the_work_folder_names_its_fork_and_an_explicit_fork_wins(self) -> None:
        with tempfile.TemporaryDirectory() as t, mock.patch.dict(os.environ, {br.WORK_ENV: t}):
            self.assertEqual(br.fork_of(None), (Path(t) / 'fork').resolve())
            self.assertEqual(br.fork_of(Path(t) / 'mine'), (Path(t) / 'mine').resolve())

if __name__ == '__main__':
    unittest.main()
