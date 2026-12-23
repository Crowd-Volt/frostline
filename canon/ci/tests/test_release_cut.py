"""release_cut.py, the box side of a release: every refusal before anything is uploaded (the interpreter, the user and the
environment, the pinned repository, the checkout's config, cleanliness and index flags, the tag, SHA256SUMS against the folder
and --expect-sums, the kit, its claim and build record, the proof receipt), and that --go uploads an unsigned draft of the
staged copy and nothing else. gh and git are fakes (release_fixtures.World); openssl is the real one."""
from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_fixtures as F  # noqa: E402

R = F.load('release_cut', 'release_cut.py')
C = R.C
REAL_RUN = C.run


class Cut(unittest.TestCase):
    """release_cut.main end to end, gh and git faked"""
    @classmethod
    def setUpClass(cls) -> None:
        cls.keydir = tempfile.TemporaryDirectory()
        cls.key = F.Key(Path(cls.keydir.name))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.keydir.cleanup()

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.assets = F.Assets(self.tmp / 'ASSETS', C)
        self.dir = self.assets.dir
        self.notes = self.tmp / 'NOTES.md'
        self.notes.write_text('notes\n')
        self.words = self.tmp / 'WORDS.json'
        self.words.write_text('[]')
        self.world = F.World(C, self.key)
        self.scrubbed: list[list[Path]] = []
        for name, value in (('run', self.world), ('RELEASE_KEY', self.key.pub), ('LOCKED', None),
                            ('scrub', lambda paths, notes, title, words, work: self.scrubbed.append(paths))):
            p = patch.object(C, name, value)
            p.start()
            self.addCleanup(p.stop)
        env = patch.dict(os.environ, dict(F.scrubbed_env(), **{R.UNLOCK: '1'}), clear=True)
        env.start()
        self.addCleanup(env.stop)

    def cut(self, go: bool = True, expect: str | None = 'default') -> tuple[int, str]:
        argv = ['--repo', F.REPO, '--tag', F.TAG, '--commit', F.COMMIT, '--assets', str(self.dir), '--notes', str(self.notes),
                '--words', str(self.words)]
        if expect is not None:
            argv += ['--expect-sums', self.assets.sums if expect == 'default' else expect]
        if go:
            argv.append('--go')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = R.main(argv)
        return rc, out.getvalue().strip().splitlines()[-1]

    def refused(self, why: str, **kw) -> None:
        rc, line = self.cut(**kw)
        self.assertEqual(rc, 1, line)
        self.assertTrue(line.startswith('RELEASE-CUT REFUSE'), line)
        self.assertIn(why, line)
        self.assertEqual(self.world.releases, {}, 'nothing is uploaded after a refusal')

    # the whole cut

    def test_go_uploads_an_unsigned_draft_of_the_staged_files(self) -> None:
        rc, line = self.cut()
        self.assertEqual(rc, 0, line)
        self.assertTrue(line.startswith('RELEASE-CUT DRAFT v1.2.3'), line)
        self.assertIn(self.assets.sums, line)
        draft = self.world.releases[F.TAG]
        self.assertTrue(draft['isDraft'] and draft['isPrerelease'])
        self.assertEqual(draft['targetCommitish'], F.COMMIT)
        self.assertEqual(set(draft['files']), {p.name for p in self.dir.iterdir()})
        self.assertNotIn(C.SIGNATURE, draft['files'], 'the box never signs')
        self.assertIn(C.RECEIPT, draft['files'])
        self.assertFalse(any('sign' in ' '.join(c) for c in self.world.calls if c[0] != C.GIT))

    def test_a_dry_run_uploads_nothing_and_prints_the_sums_digest(self) -> None:
        rc, line = self.cut(go=False, expect=None)
        self.assertEqual(rc, 0, line)
        self.assertIn('DRY RUN', line)
        self.assertIn(self.assets.sums, line)
        self.assertEqual(self.world.releases, {})

    def test_a_dry_run_before_the_proof_says_the_receipt_is_missing(self) -> None:
        (self.dir / C.RECEIPT).unlink()
        rc, line = self.cut(go=False, expect=None)
        self.assertEqual(rc, 0, line)
        self.assertIn('but the proof receipt (none yet)', line)

    # F3: --go is locked twice, needs --expect-sums, and needs the receipt of these SHA256SUMS

    def test_go_is_locked_by_the_code_and_by_the_environment(self) -> None:
        with patch.object(C, 'LOCKED', 'not reviewed yet'):
            self.refused('not reviewed yet')
        self.assertEqual(self.world.calls, [], 'the lock refuses before anything runs')
        os.environ.pop(R.UNLOCK)
        self.refused('--go is locked')
        os.environ[R.UNLOCK] = 'yes'
        self.refused('--go is locked')

    def test_the_committed_lock_is_closed(self) -> None:
        self.assertTrue(F.load('release_checks_locked', 'release_checks.py').LOCKED)

    def test_go_needs_expect_sums_and_it_must_be_the_sums(self) -> None:
        self.refused('--go needs --expect-sums', expect=None)
        self.refused('--expect-sums is a sha256', expect='ABC')
        self.refused('not --expect-sums', expect='0' * 64)
        rc, line = self.cut(go=False, expect='0' * 64)
        self.assertEqual(rc, 1, line)

    def test_go_without_a_receipt_or_with_another_s_is_refused(self) -> None:
        (self.dir / C.RECEIPT).unlink()
        self.refused('there is no PROOF-RECEIPT.json')
        for change, why in (({'commit': 'd' * 40}, 'is for dddd'), ({'sums_sha256': 'f' * 64}, 'SHA256SUMS ffff'),
                            ({'result': 'fail'}, 'records a failure')):
            with self.subTest(change=change):
                (self.dir / C.RECEIPT).write_bytes(F.receipt_bytes(F.COMMIT, self.assets.sums, **change))
                self.refused(why)
        # a receipt of the old SHA256SUMS once the assets change
        (self.dir / C.RECEIPT).write_bytes(F.receipt_bytes(F.COMMIT, self.assets.sums))
        (self.dir / 'extra.txt').write_text('x')
        self.assets.write_sums(receipt=False)
        self.refused('is for SHA256SUMS')

    # F6 and F8: the interpreter, the user, the environment and the tools

    def test_root_is_refused(self) -> None:
        with patch.object(R.os, 'geteuid', lambda: 0):
            self.refused('not root')

    def test_a_forbidden_environment_variable_is_refused(self) -> None:
        for name in ('LD_PRELOAD', 'PYTHONPATH', 'SSL_CERT_FILE', 'OPENSSL_CONF', 'GH_CONFIG_DIR', 'GH_ENTERPRISE_TOKEN',
                     'REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE', 'XDG_CONFIG_HOME', 'GH_HOST', 'GH_REPO'):
            with self.subTest(name=name), patch.dict(os.environ, {name: 'x'}):
                self.refused(name)

    def test_a_missing_tool_is_refused(self) -> None:
        with patch.object(C, 'GH', str(self.tmp / 'no-gh')):
            self.refused('missing or not executable')

    def test_a_relative_tool_is_never_run(self) -> None:
        for tool in ('gh', 'openssl', 'git'):
            with self.subTest(tool=tool), self.assertRaises(C.Refused):
                REAL_RUN(tool, '--version')

    def test_only_the_pinned_public_repository(self) -> None:
        for change in ({'id': C.REPO_ID + 1}, {'fork': True}, {'visibility': 'private'}, {'fork': None}):
            with self.subTest(change=change):
                self.world.repo = dict(self.world.repo, **change)
                self.refused('not the pinned public repository')
                self.world.repo = dict(self.world.repo, id=C.REPO_ID, fork=False, visibility='public')

    # F7: the tag, fail closed

    def test_an_existing_tag_or_release_is_refused(self) -> None:
        self.world.tag_answer = [F.done(0, out=b'{}')]
        self.refused('the tag v1.2.3 exists')
        self.world.tag_answer = [F.done(1, err=F.NOT_FOUND)]
        self.world.release_absent = F.done(0, out=b'{"tagName":"v1.2.3"}')
        self.refused('a release v1.2.3 exists')

    def test_any_gh_error_but_not_found_refuses(self) -> None:
        for err in (b'gh: Bad credentials (HTTP 401)\n', b'error connecting to api.github.com\n', b'HTTP 404\n'):
            with self.subTest(err=err):
                self.world.tag_answer = [F.done(1, err=err)]
                self.refused('could not tell whether the tag')
        self.world.tag_answer = [F.done(1, err=F.NOT_FOUND)]
        self.world.release_absent = F.done(1, err=b'HTTP 502: Bad Gateway\n')
        self.refused('could not tell whether a release')

    def test_a_tag_made_before_the_draft_stops_the_upload(self) -> None:
        self.world.tag_answer = [F.done(1, err=F.NOT_FOUND), F.done(0, out=b'{}')]
        self.refused('the tag v1.2.3 exists')

    # F6: the checkout

    def test_a_dirty_ignored_or_other_checkout_is_refused(self) -> None:
        for status in (b'?? stray.py\n', b' M canon/ci/release_cut.py\n', b'!! canon/ci/__pycache__/x.pyc\n'):
            with self.subTest(status=status):
                self.world.status = status
                self.refused('not clean')
        self.world.status = b''
        self.world.head = 'd' * 40
        self.refused('not %s' % F.COMMIT[:12])

    def test_the_status_check_counts_untracked_and_ignored_files(self) -> None:
        self.cut(go=False, expect=None)
        status = [c for c in self.world.calls if c[0] == C.GIT and c[3] == 'status']
        self.assertEqual(status, [(C.GIT, '-C', str(C.ROOT), 'status', '--porcelain', '--untracked-files=all', '--ignored')])

    def test_a_skip_worktree_or_assume_unchanged_file_is_refused(self) -> None:
        for flag in (b'S', b's', b'h', b'M'):
            with self.subTest(flag=flag):
                self.world.flags = b'H canon/ci/release_sign.py\n' + flag + b' canon/ci/release_cut.py\n'
                self.refused('skip-worktree or assume-unchanged')

    def test_local_config_that_runs_code_or_redirects_git_is_refused(self) -> None:
        for name in (b'core.fsmonitor', b'core.hookspath', b'http.proxy', b'http.https://github.com/.extraheader', b'include.path',
                     b'includeif.gitdir:/x.path', b'alias.status', b'url.https://elsewhere/.insteadof'):
            for scope in (b'local', b'worktree'):
                with self.subTest(name=name, scope=scope):
                    self.world.config = b'local\tcore.bare\n' + scope + b'\t' + name + b'\n'
                    self.refused("git config sets")
        # the tool's own command-scope settings (core.fsmonitor=false, core.hooksPath=/dev/null) are not the checkout's
        self.world.config = b'command\tcore.fsmonitor\ncommand\tcore.hookspath\nlocal\tremote.origin.url\n'
        self.assertEqual(self.cut(go=False, expect=None)[0], 0)

    def test_the_config_is_read_before_git_fetches_or_reads_the_tree(self) -> None:
        self.cut(go=False, expect=None)
        verbs = [c[3] for c in self.world.calls if c[0] == C.GIT]
        self.assertEqual(verbs[0], 'config')

    def test_the_release_key_must_be_main_s(self) -> None:
        self.world.main_key = b'-----BEGIN PUBLIC KEY-----\nother\n-----END PUBLIC KEY-----\n'
        self.refused('is not the one main has')
        self.world.main_key = None
        self.refused('is not the one main has')

    # F5: the staged copy

    def test_staging_takes_regular_files_only_into_a_0700_folder(self) -> None:
        (self.dir / 'link').symlink_to(self.notes)
        self.refused('cannot be read as a file')
        (self.dir / 'link').unlink()
        (self.dir / 'sub').mkdir()
        self.refused('not a regular file')
        (self.dir / 'sub').rmdir()
        os.mkfifo(self.dir / 'pipe')
        self.refused('not a regular file')
        (self.dir / 'pipe').unlink()
        loose = self.tmp / 'loose'
        loose.mkdir(mode=0o755)
        os.chmod(loose, 0o755)
        with self.assertRaises(C.Refused):
            C.stage(self.dir, loose)

    def test_a_signature_in_the_assets_is_refused(self) -> None:
        (self.dir / C.SIGNATURE).write_bytes(b'sig')
        self.refused('never an input')

    def test_notes_that_are_a_fifo_are_refused(self) -> None:
        self.notes.unlink()
        os.mkfifo(self.notes)
        self.refused('not a regular file')

    def test_sums_must_be_the_folder(self) -> None:
        (self.dir / 'extra.txt').write_text('x')
        self.refused('SHA256SUMS and the folder differ')
        self.assets.write_sums()
        (self.dir / 'extra.txt').write_text('changed')
        self.refused('not the bytes SHA256SUMS lists')

    # F2: the kit is what it claims, bound to the commit

    def test_the_kit_must_be_built_from_the_commit_clean(self) -> None:
        a = self.assets
        for tree, mark, why in ((dict(a.tree, series_at='d' * 40), a.mark, 'series_at'),
                                (a.tree, dict(a.mark, build_commit='d' * 40), 'build_commit'),
                                (a.tree, {'release': 'canon4.5.6', 'build_tree_clean': True}, 'build_commit'),
                                (a.tree, dict(a.mark, build_tree_clean=False), 'build_tree_clean'),
                                (a.tree, dict(a.mark, build_tree_clean='true'), 'build_tree_clean'),
                                (a.tree, None, 'has no stack/KIT-RELEASE.json')):
            with self.subTest(why=why, mark=mark):
                a.write_kit(tree=tree, mark=mark)
                a.write_sums()
                self.refused(why)

    def test_a_kit_that_is_not_everywhere_this_release_is_refused(self) -> None:
        a = self.assets
        for tree, mark, why in ((a.tree, dict(a.mark, not_a_release='a trial'), 'not a release kit'),
                                (a.tree, dict(a.mark, release=None), 'does not claim canon4.5.6 in every identity file'),
                                (a.tree, dict(a.mark, release='canon1.2.3'), 'does not claim canon4.5.6'),
                                (dict(a.tree, not_a_release='a trial'), a.mark, 'makes no release claim of 4.5.6'),
                                (dict(a.tree, release='4.5.5'), a.mark, 'makes no release claim of 4.5.6'),
                                (dict(a.tree, series_release='4.5.5'), a.mark, 'the kit claims 4.5.5')):
            with self.subTest(why=why, mark=mark):
                a.write_kit(tree=tree, mark=mark)
                a.write_sums()
                self.refused(why)

    # the two numbers: a kit's number only ever goes up, whatever the tag says

    def test_a_kit_number_not_above_the_newest_released_one_is_refused(self) -> None:
        for released in ('4.5.6', '4.5.7', '4.5.10', '5.0', '10.0.0'):
            with self.subTest(released=released):
                self.world.listed[0]['assets'][0]['name'] = 'frostline-kit-canon%s.tar' % released
                self.refused('the kit number 4.5.6 is not above %s' % released)
        self.world.listed[0]['assets'][0]['name'] = 'install-canon4.5.7.sh'   # the installer alone is enough to know it
        self.refused('is not above 4.5.7')
        for released in ('4.5.5', '4.5', '4.4.99', '3.99.99'):
            with self.subTest(released=released):
                self.world.listed[0]['assets'][0]['name'] = 'frostline-kit-canon%s.tar' % released
                self.assertEqual(self.cut(go=False)[0], 0)

    def test_the_public_version_is_no_kit_number(self) -> None:
        """what this repository's first plan did: a kit labelled with the tag's 0.3.0 sorts below 4.38.48"""
        self.world.series['release'] = '0.3.0'
        self.world.listed[0]['assets'][0]['name'] = 'frostline-kit-canon4.38.48.tar'
        self.refused('the kit number 0.3.0 is not above 4.38.48')

    def test_the_releases_must_be_readable_and_a_draft_does_not_count(self) -> None:
        self.world.listed.append({'draft': True, 'assets': [{'name': 'frostline-kit-canon9.9.9.tar'}]})
        self.assertEqual(self.cut(go=False)[0], 0)
        self.world.listed = [{'draft': False, 'assets': [{'name': 'SHA256SUMS'}]}]
        self.refused('names a kit number')
        self.world.listed = [{'assets': []}]
        self.refused('no list of releases')
        self.world.series['release'] = '4.5.6-rc1'
        self.refused('claims no kit number X.Y.Z')

    # the kit's core and its source

    def test_a_core_of_other_patches_or_inputs_than_the_commit_s_is_refused(self) -> None:
        self.world.series_files['canon/darling/series/0001-D1-one.patch'] = b'changed after the core was built\n'
        self.refused('sealed from other core patches')
        self.world.series_files = dict(F.SERIES, **{'canon/darling/series/0003-D3-three.patch': b'three\n'})
        self.refused('sealed from other core patches')
        self.world.series_files = dict(F.SERIES)
        self.world.commit_files['canon/darling/base.json'] = b'{"base": 2}\n'
        self.refused('other pinned inputs')
        self.world.commit_files = dict(F.PINNED)
        for pins in (None, {}, {'canon/darling/base.json': '0' * 64}):
            with self.subTest(pins=pins):
                self.assets.write_kit(extra={'core/core.template.json': F.json.dumps({'darling_tree': {'input_pins': pins}}).encode()})
                self.assets.write_sums()
                self.refused('other pinned inputs')

    def test_a_kit_that_cannot_download_the_runtime_is_refused(self) -> None:
        """the builder makes an import-only kit when its inputs name no download folder; it has no manifest of Apple's files,
        so the check of the source archive would find none of their hashes"""
        layout, manifest = 'stack/setup/layouts/runtime.apfs-layout.xz', 'stack/setup/manifests/runtime.manifest.jsonl.xz'
        for extra, why in (({layout: None, manifest: None}, 'no stack/setup/layouts, manifests'), ({layout: None}, 'no stack/setup/layouts)'),
                           ({manifest: None}, 'no stack/setup/manifests)'), ({'derive/TOKENS.json': b'{}'}, 'marks an import-only kit')):
            with self.subTest(why=why):
                self.assets.write_kit(extra=extra)
                self.assets.write_sums()
                self.refused('the kit cannot download the iOS runtime')
                self.refused(why)

    def test_the_source_archive_must_be_the_one_the_kit_names(self) -> None:
        a, archive = self.assets, self.dir / F.SOURCE

        def ship(data: bytes, **offer) -> None:
            archive.write_bytes(data)
            a.write_kit(extra={'stack/SOURCE-OFFER.json': F.offer_bytes(data, **offer)})
            a.write_sums()
        for offer, why in (({'tarball': None}, 'names no source archive'), ({'tarball': '../x'}, 'names no source archive'),
                           ({'tarball': F.SOURCE.replace('abcdef', '000000')}, 'the kit names frostline-darling-source-000000'),
                           ({'sha256': '0' * 64}, 'is not the archive the kit names'), ({'bytes': 1}, 'is not the archive the kit names')):
            with self.subTest(offer=offer):
                ship(F.source_bytes(), **offer)
                self.refused(why)
        for data, why in ((F.source_bytes(commit='1' * 40), 'of another core'), (F.source_bytes(order=['0001-D1-one.patch']), 'of another core'),
                          (b'not an archive', 'no SOURCE.json that can be read'),
                          (F.source_bytes(extra=F.APPLE_FILE.encode()), '1 Apple file hashes that no core binary of the kit holds')):
            with self.subTest(why=why):
                ship(data)
                self.refused(why)
        archive.unlink()
        a.write_sums()
        self.refused('ships the source archives none')

    def test_a_kit_with_a_forged_digest_or_a_duplicate_member_is_refused(self) -> None:
        members = F.kit_members(self.assets.tree, self.assets.mark)
        forged = F.info('./stack/KIT-RELEASE.json', b'{"build_commit": "%s", "build_tree_clean": true}' % F.COMMIT.encode())
        self.assets.write_kit(data=F.tar_of(members + [forged]))
        self.assets.write_sums()
        self.refused('twice')
        self.assets.write_kit(data=F.tar_of(members + [F.info('./bin/late', b'x')]))   # a file added after the seal
        self.assets.write_sums()
        self.refused('not what KIT-FILES.json lists')

    def test_the_kit_label_is_the_kit_number_exactly_and_uncompressed(self) -> None:
        for name in ('frostline-kit-canon4.5.6-extra.tar', 'frostline-kit-4.5.6.tar', 'frostline-kit-canon4.5.6.tar.zst',
                     'frostline-kit-canon1.2.3.tar'):
            with self.subTest(name=name):
                os.rename(next(self.dir.glob('frostline-kit-*')), self.dir / name)
                self.assets.write_sums()
                with self.assertRaises(C.Refused):
                    C.kit_and_installer(self.dir, C.read_sums(self.dir)[0], '4.5.6')

    def test_an_installer_of_another_number_is_refused(self) -> None:
        """the installer reads its number from its own name: pinned to the right kit, it would still say it is an older one"""
        for name in ('install-1.2.3.sh', 'install-canon4.5.5.sh', 'install-4.5.6.sh'):
            with self.subTest(name=name):
                os.rename(next(self.dir.glob('install-*')), self.dir / name)
                self.assets.write_sums()
                self.refused('is not install-canon4.5.6.sh')

    def test_an_installer_not_pinned_to_the_kit_or_no_sample_is_refused(self) -> None:
        (self.dir / 'install-canon4.5.6.sh').write_text('#!/bin/bash\nKIT_PIN_NAME=""\nKIT_PIN_SHA256=""\n')
        self.assets.write_sums()
        self.refused('is not pinned to')
        self.assets.write_kit()
        (self.dir / 'frostline-sample-paritylab-canon4.5.6.tar.gz').unlink()
        self.assets.write_sums()
        self.refused('lists no frostline-sample-paritylab-canon4.5.6.tar.gz')

    def test_a_tag_is_vxyz(self) -> None:
        self.assertEqual(C.release_of('v1.2.3'), '1.2.3')
        for bad in ('1.2.3', 'v1.2', 'alpha-1.2.3', 'v1.2.3-rc1'):
            with self.subTest(bad=bad), self.assertRaises(C.Refused):
                C.release_of(bad)

    def test_the_scrub_gate_reads_the_staged_copy_and_the_receipt(self) -> None:
        self.cut(go=False, expect=None)
        self.assertEqual(len(self.scrubbed), 1)
        self.assertNotIn(self.dir, {p.parent for p in self.scrubbed[0]})
        self.assertIn(C.RECEIPT, {p.name for p in self.scrubbed[0]})


class Isolated(unittest.TestCase):
    """F6: a module planted beside the tool never runs, because the tool re-executes itself under python3 -I -B first"""
    def test_a_planted_stdlib_module_is_not_imported(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            F.copy_tools(d, 'release_cut.py', 'release_publish.py', 'release_checks.py', 'release_sign.py')
            marker = d / 'PLANTED-RAN'
            for name in ('json.py', 'argparse.py', 'hashlib.py', 'tempfile.py', 'shutil.py'):
                (d / name).write_text('open(%r, "a").write(%r)\nraise SystemExit(9)\n' % (str(marker), name))
            env = F.scrubbed_env()
            # the plant works: a plain script beside it imports it
            (d / 'plain.py').write_text('import json\n')
            subprocess.run(['/usr/bin/python3', str(d / 'plain.py')], env=env, capture_output=True, cwd=d)
            self.assertTrue(marker.exists(), 'the planted module did not run for a plain script')
            marker.unlink()
            for tool in ('release_cut.py', 'release_publish.py'):
                with self.subTest(tool=tool):
                    p = subprocess.run(['/usr/bin/python3', str(d / tool), '--help'], env=env, capture_output=True, text=True, cwd=d)
                    self.assertEqual(p.returncode, 0, p.stderr[-400:])
                    self.assertFalse(marker.exists(), 'a planted module ran: %s' % (marker.read_text() if marker.exists() else ''))


class MakeKitBuildRecord(unittest.TestCase):
    def test_only_a_release_kit_found_clean_twice_at_its_head_says_clean(self) -> None:
        import ast
        text = (C.ROOT / 'canon/stack/kit/make_kit412.py').read_text()
        node = next(n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef) and n.name == 'build_fields')
        ns: dict = {}
        exec(compile(ast.Module([node], []), 'make_kit412.py', 'exec'), ns)
        build_fields = ns['build_fields']
        release = {'release': '1.2.3'}
        c = F.COMMIT
        self.assertEqual(build_fields(release, c, c, ''), {'build_commit': c, 'build_tree_clean': True})
        self.assertEqual(build_fields(release, c, 'd' * 40, ''), {'build_commit': c, 'build_tree_clean': False})
        self.assertEqual(build_fields(release, c, None, ''), {'build_commit': c, 'build_tree_clean': False})
        # the environment says clean, but the tree make_kit sees is not: the environment alone never makes a kit clean
        self.assertEqual(build_fields(release, c, c, '?? planted.py\n'), {'build_commit': c, 'build_tree_clean': False})
        self.assertEqual(build_fields(release, c, c, None), {'build_commit': c, 'build_tree_clean': False})
        self.assertEqual(build_fields({'not_a_release': 'x'}, c, c, ''), {})
        self.assertEqual(build_fields(None, c, c, ''), {})
        mark = text.index("put('stack/KIT-RELEASE.json'")
        self.assertIn("tree_status(PROVIDER)", text[mark - 600:mark])
        self.assertIn("raise SystemExit", text[mark - 600:mark])

    def test_build_sh_release_refuses_a_dirty_tree_before_and_after_the_seal_and_the_build(self) -> None:
        text = (C.ROOT / 'canon/stack/kit/build.sh').read_text()
        branch = text[text.index('if [ -n "$RELEASE" ]; then\n'):text.index('claim=(--release "$RELEASE")')]
        self.assertIn('status --porcelain --untracked-files=all', branch)
        self.assertIn('exit 3', branch)
        self.assertIn('export FROSTLINE_KIT_TREE_CLEAN', branch)
        seal = text.index('seal.py" seal --inputs')
        self.assertIn('release_tree_same "the seal"', text[seal:seal + 200])
        built = text.index('build_once "$OUT/stage" "$KIT" "$CPUS_ALL"')
        self.assertIn('release_tree_same "the kit build"', text[built:built + 200])
        fn = text[text.index('release_tree_same() {'):]
        fn = fn[:fn.index('\n}\n')]
        self.assertIn('status --porcelain --untracked-files=all', fn)
        self.assertIn('"$FROSTLINE_KIT_TREE_CLEAN"', fn)


if __name__ == '__main__':
    unittest.main()
