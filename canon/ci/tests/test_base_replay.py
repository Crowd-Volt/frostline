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


class Clock:
    """base_replay's time: monotonic moves only by its pauses, so a test's deadline does not hang on how fast git runs. A
    run that pauses past 600 s is stuck asking: it fails"""

    def __init__(self) -> None:
        self.now, self.pauses = 0.0, []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.now += seconds
        if self.now > 600:
            raise AssertionError(f'still asking after {self.now:g} s of pauses')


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

    def fork_with_one_submodule(self, root: Path) -> Path:
        """an owner fork whose one submodule (xnu) the owner hosts: -> the lock naming it"""
        xnu = self.repo(root / 'owner/darling-xnu.git', 'owner xnu')
        sup = root / 'owner/darling'
        self.repo(sup, 'super')
        (sup / '.gitmodules').write_text('[submodule "src/external/xnu"]\n\tpath = src/external/xnu\n\turl = ../darling-xnu.git\n')
        self.run_git('update-index', '--add', '--cacheinfo', f'160000,{xnu},src/external/xnu', cwd=sup)
        self.run_git('add', '.gitmodules', cwd=sup)
        self.run_git('commit', '-qm', 'submodules', cwd=sup)
        lock = root / 'inputs.lock.json'
        lock.write_text(json.dumps({'darling': {'url': f'file://{sup}', 'commit': self.run_git('rev-parse', 'HEAD', cwd=sup)}}))
        return lock

    def flaky_git(self, root: Path, fails: int) -> dict[str, str]:
        """a git on PATH whose first FAILS ls-remote calls fail the way a GitHub blip does (the host does not resolve), then
        the real git: -> the PATH to run under. Each call is counted in root/ls-remote.n"""
        real = shutil.which('git')
        assert real is not None
        shim = root / 'bin'
        shim.mkdir()
        (shim / 'git').write_text(f"""#!/bin/bash
for a in "$@"; do
  if [ "$a" = ls-remote ]; then
    echo x >> {root}/ls-remote.n
    if [ "$(wc -l < {root}/ls-remote.n)" -le {fails} ]; then
      echo "fatal: unable to access 'https://github.com/darlinghq/darling-xnu.git/': Could not resolve host: github.com" >&2
      exit 128
    fi
  fi
done
exec {real} "$@"
""")
        (shim / 'git').chmod(0o755)
        return {'PATH': f'{shim}:{os.environ["PATH"]}'}

    def test_a_host_that_does_not_answer_for_a_while_is_asked_again(self) -> None:
        """the canary's build (12-19 02:51Z, lab 3) died on 'neither ... has darling-libauto.git' while both hosts were
        unreachable for a moment: a host that does not answer is not a host without the repository"""
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            lock = self.fork_with_one_submodule(root)
            fork = root / 'cache/darling'
            clock = Clock()
            with mock.patch.object(br, 'LOCK', lock), mock.patch.object(br, 'SUBMODULES', ('xnu',)), \
                    mock.patch.dict(os.environ, self.flaky_git(root, fails=3)), mock.patch.object(br, 'time', clock):
                got = br.fetch(fork, upstream=f'file://{root}/upstream', config=('protocol.file.allow=always',))
            self.assertEqual(got, [('src/external/xnu', f'file://{root}/owner')])   # from the owner, once it answered
            self.assertEqual(clock.pauses, [2.0, 4.0, 8.0])   # one pause before each ask again, doubling
            self.assertEqual((fork / 'src/external/xnu/f.txt').read_text(), 'owner xnu')

    def test_a_host_that_never_answers_is_a_network_failure_not_a_missing_repository(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            lock = self.fork_with_one_submodule(root)
            fork = root / 'cache/darling'
            clock = Clock()
            with mock.patch.object(br, 'LOCK', lock), mock.patch.object(br, 'SUBMODULES', ('xnu',)), \
                    mock.patch.object(br, 'NET_WAIT_S', 1.0), mock.patch.object(br, 'NET_PAUSE_S', 0.05), \
                    mock.patch.dict(os.environ, self.flaky_git(root, fails=10**6)), mock.patch.object(br, 'time', clock), \
                    self.assertRaises(br.Unreachable) as e:
                br.fetch(fork, upstream=f'file://{root}/upstream', config=('protocol.file.allow=always',))
            # backing off, until the next pause would pass NET_WAIT_S (0.75 + 0.8 > 1): a deadline, not a number of calls
            self.assertEqual(clock.pauses, [0.05, 0.1, 0.2, 0.4])
            self.assertIn('Could not resolve host', str(e.exception))
            self.assertEqual(br.EXIT_UNREACHABLE, 75)

    def test_a_repository_the_owner_lacks_is_taken_from_upstream_at_once(self) -> None:
        """a host's answer that it has no such repository is final: no retry, no wait"""
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            lock = self.fork_with_one_submodule(root)
            shutil.rmtree(root / 'owner/darling-xnu.git')
            self.repo(root / 'upstream/darling-xnu.git', 'upstream xnu')
            # the gitlink names the owner's commit, which upstream lacks: take the pin from upstream's commit instead
            sup = root / 'owner/darling'
            pin = self.run_git('rev-parse', 'HEAD', cwd=root / 'upstream/darling-xnu.git')
            self.run_git('update-index', '--cacheinfo', f'160000,{pin},src/external/xnu', cwd=sup)
            self.run_git('commit', '-qm', 'pin', cwd=sup)
            lock.write_text(json.dumps({'darling': {'url': f'file://{sup}', 'commit': self.run_git('rev-parse', 'HEAD', cwd=sup)}}))
            fork = root / 'cache/darling'
            clock = Clock()
            with mock.patch.object(br, 'LOCK', lock), mock.patch.object(br, 'SUBMODULES', ('xnu',)), \
                    mock.patch.object(br, 'time', clock):
                got = br.fetch(fork, upstream=f'file://{root}/upstream', config=('protocol.file.allow=always',))
            self.assertEqual(got, [('src/external/xnu', f'file://{root}/upstream')])
            self.assertEqual(clock.pauses, [])   # the owner's answer was final: no pause, no second ask

    def test_githubs_answer_for_a_repository_it_does_not_have_is_final(self) -> None:
        """SEC-3516 F1: over HTTPS with prompts off, GitHub says a repository does not exist (or is private) only as a failed
        username prompt. The lock's owner lacks most submodules, so that line must send the fetch to upstream at once, never wait"""
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            lock = self.fork_with_one_submodule(root)
            self.repo(root / 'upstream/darling-xnu.git', 'upstream xnu')
            sup = root / 'owner/darling'
            pin = self.run_git('rev-parse', 'HEAD', cwd=root / 'upstream/darling-xnu.git')
            self.run_git('update-index', '--cacheinfo', f'160000,{pin},src/external/xnu', cwd=sup)
            self.run_git('commit', '-qm', 'pin', cwd=sup)
            lock.write_text(json.dumps({'darling': {'url': f'file://{sup}', 'commit': self.run_git('rev-parse', 'HEAD', cwd=sup)}}))
            real = shutil.which('git')
            assert real is not None
            shim = root / 'bin'
            shim.mkdir()
            # the owner still has the repository on disk: only GitHub's words say it does not, so nothing else can pass this
            (shim / 'git').write_text(f"""#!/bin/bash
for a in "$@"; do
  case "$a" in
    *{root}/owner/darling-xnu.git*)
      echo "fatal: could not read Username for 'https://github.com': terminal prompts disabled" >&2
      exit 128 ;;
  esac
done
exec {real} "$@"
""")
            (shim / 'git').chmod(0o755)
            fork = root / 'cache/darling'
            clock = Clock()
            with mock.patch.object(br, 'LOCK', lock), mock.patch.object(br, 'SUBMODULES', ('xnu',)), \
                    mock.patch.dict(os.environ, {'PATH': f'{shim}:{os.environ["PATH"]}'}), mock.patch.object(br, 'time', clock):
                got = br.fetch(fork, upstream=f'file://{root}/upstream', config=('protocol.file.allow=always',))
            self.assertEqual(got, [('src/external/xnu', f'file://{root}/upstream')])
            self.assertEqual(clock.pauses, [])   # final: no pause, no second ask
            self.assertEqual((fork / 'src/external/xnu/f.txt').read_text(), 'upstream xnu')

    def logging_git(self, root: Path, fork: Path, fail_clone: bool = False) -> dict[str, str]:
        """a git on PATH that logs each call's arguments (and, for a clone, whether FORK exists then) to root/git.log, then
        runs the real git; with FAIL_CLONE every clone fails as an unreachable host: -> the PATH to run under"""
        real = shutil.which('git')
        assert real is not None
        shim = root / 'bin'
        shim.mkdir()
        (shim / 'git').write_text(f"""#!/bin/bash
printf '%s\\n' "$*" >> {root}/git.log
for a in "$@"; do
  if [ "$a" = clone ]; then
    if [ -e {fork} ]; then echo "FORK EXISTS DURING CLONE" >> {root}/git.log; fi
    if [ {int(fail_clone)} = 1 ]; then echo "fatal: unable to access 'https://github.com/x/': Could not resolve host: github.com" >&2; exit 128; fi
  fi
done
exec {real} "$@"
""")
        (shim / 'git').chmod(0o755)
        return {'PATH': f'{shim}:{os.environ["PATH"]}'}

    def test_every_remote_call_counts_a_stalled_transfer_as_no_answer(self) -> None:
        """SEC-3516 F3: one stalled transfer (the connection open, no bytes) hung until the stage timeout"""
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            lock = self.fork_with_one_submodule(root)
            fork = root / 'cache/darling'
            with mock.patch.object(br, 'LOCK', lock), mock.patch.object(br, 'SUBMODULES', ('xnu',)), \
                    mock.patch.dict(os.environ, self.logging_git(root, fork)), mock.patch.object(br, 'time', Clock()):
                br.fetch(fork, upstream=f'file://{root}/upstream', config=('protocol.file.allow=always',))
            calls = [c for c in (root / 'git.log').read_text().splitlines()
                     if any(v in c.split() for v in ('clone', 'ls-remote', 'submodule'))]
            self.assertEqual({v for c in calls for v in ('clone', 'ls-remote', 'submodule') if v in c.split()},
                             {'clone', 'ls-remote', 'submodule'})
            for c in calls:
                self.assertIn('-c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60', c)

    def test_the_fork_appears_only_once_its_clone_is_whole(self) -> None:
        """SEC-3516 F4: a clone killed partway left FORK/.git, and every later run skipped the clone and failed its checkout"""
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            lock = self.fork_with_one_submodule(root)
            fork = root / 'cache/darling'
            junk = root / 'cache/.darling.clone-killed/repo/.git'   # what a killed run left
            junk.mkdir(parents=True)
            with mock.patch.object(br, 'LOCK', lock), mock.patch.object(br, 'SUBMODULES', ('xnu',)), \
                    mock.patch.dict(os.environ, self.logging_git(root, fork)), mock.patch.object(br, 'time', Clock()):
                br.fetch(fork, upstream=f'file://{root}/upstream', config=('protocol.file.allow=always',))
            log = (root / 'git.log').read_text()
            self.assertNotIn('FORK EXISTS DURING CLONE', log)
            clone = next(c for c in log.splitlines() if ' clone ' in f' {c} ')
            self.assertNotEqual(clone.split()[-1], str(fork))
            self.assertEqual((fork / 'src/external/xnu/f.txt').read_text(), 'owner xnu')
            self.assertEqual(sorted(p.name for p in (root / 'cache').iterdir()), ['darling'])   # the killed run's folder too

    def test_a_clone_that_fails_leaves_nothing_a_later_run_would_take(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            lock = self.fork_with_one_submodule(root)
            fork = root / 'cache/darling'
            with mock.patch.object(br, 'LOCK', lock), mock.patch.object(br, 'SUBMODULES', ('xnu',)), \
                    mock.patch.object(br, 'NET_WAIT_S', 1.0), mock.patch.object(br, 'NET_PAUSE_S', 0.05), \
                    mock.patch.dict(os.environ, self.logging_git(root, fork, fail_clone=True)), \
                    mock.patch.object(br, 'time', Clock()), self.assertRaises(br.Unreachable):
                br.fetch(fork, upstream=f'file://{root}/upstream', config=('protocol.file.allow=always',))
            self.assertEqual(list((root / 'cache').iterdir()), [])

    def test_main_exits_75_for_a_network_failure_and_2_for_a_refusal(self) -> None:
        with mock.patch.object(br, 'fetch', side_effect=br.Unreachable('no answer')), mock.patch.object(br, 'fork_of'):
            self.assertEqual(br.main(['fetch', '--all']), 75)
        with mock.patch.object(br, 'fetch', side_effect=br.Refused('no')), mock.patch.object(br, 'fork_of'):
            self.assertEqual(br.main(['fetch', '--all']), 2)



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
