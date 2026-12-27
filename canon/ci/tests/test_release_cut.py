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
        self.scrubbed: list[tuple[list[Path], str]] = []
        for name, value in (('run', self.world), ('RELEASE_KEY', self.key.pub), ('LOCKED', None),
                            ('scrub', lambda paths, notes, title, words, work, repo: self.scrubbed.append((paths, repo)))):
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
        self.assertTrue(draft['isDraft'])
        self.assertFalse(draft['isPrerelease'], 'GitHub never shows a pre-release as the latest')
        self.assertEqual(self.world.latest(), F.OLDER, 'nor a draft')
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

    def test_the_committed_lock_is_open(self) -> None:
        """a release is cut from a checkout of its own commit, so a commit with a closed lock can never be one"""
        self.assertIsNone(F.load('release_checks_locked', 'release_checks.py').LOCKED)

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
        self.assets.write_kit(extra={'prebuilt/index.json': b'{"more": 1}'})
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

    def newest(self, kit: str) -> None:
        """the newest published release is KIT, and this kit's core was compared with it"""
        self.world.listed[0]['assets'][0]['name'] = 'frostline-kit-canon%s.tar' % kit
        self.world.listed[1]['assets'] = []
        self.assets.write_kit(tree=dict(self.assets.tree, core_check=dict(F.CORE_CHECK, last=dict(F.LAST, release=kit))))
        self.assets.write_sums()

    def test_only_the_next_kit_number_passes(self) -> None:
        self.assertEqual(C.next_kits('4.38.48'), ('4.38.49', '4.39.0', '5.0.0'))
        self.assertEqual(self.cut(go=False)[0], 0, '4.5.6 after 4.5.5')
        for released in ('4.5.6', '4.5.7', '4.5.10', '10.0.0', '4.5.4', '4.4.9', '3.9.9'):
            with self.subTest(released=released):
                self.newest(released)
                self.refused('the kit number 4.5.6 does not follow %s' % released)

    def test_a_slip_in_the_kit_number_is_refused(self) -> None:
        for kit in ('45.5.6', '4.50.6', '4.5.7', '4.6.1', '4.6.6', '5.0.1', '0.3.0'):
            with self.subTest(kit=kit):
                self.world.series['release'] = kit
                self.refused('it can only be 4.5.6, 4.6.0 or 5.0.0')
        for kit in ('4.5.6-rc1', '4.5.06', '04.5.6', '4.5.6\n', '4.5', '\u0664.5.6', 456, None):
            with self.subTest(kit=kit):
                self.world.series['release'] = kit
                self.refused('claims no kit number X.Y.Z')

    def test_the_newest_release_must_have_a_kit_with_a_digest(self) -> None:
        asset = self.world.listed[0]['assets'][0]
        for change in ({'digest': None}, {'digest': 'sha256:short'}, {'name': 'install-canon4.5.5.sh'}, {'name': 'frostline-kit-canon4.5.tar'}):
            with self.subTest(change=change):
                self.world.listed[0]['assets'][0] = dict(asset, **change)
                self.world.listed[1]['assets'] = []
                self.refused('names no sha256 of its kit')

    def test_the_releases_must_be_readable_and_a_draft_does_not_count(self) -> None:
        self.world.listed.append({'draft': True, 'assets': [{'name': 'frostline-kit-canon9.9.9.tar'}]})
        self.assertEqual(self.cut(go=False)[0], 0)
        self.world.listed = [{'draft': False, 'assets': [{'name': 'SHA256SUMS'}]}]
        self.refused('names a kit number')
        self.world.listed = [{'assets': []}]
        self.refused('no list of releases')

    # the kit's core and its source

    def test_a_core_of_other_patches_or_inputs_than_the_commit_s_is_refused(self) -> None:
        self.world.series_files['canon/darling/series/0001-D1-one.patch'] = b'changed after the core was built\n'
        self.refused('sealed from other core patches')
        self.world.series_files = dict(F.SERIES, **{'canon/darling/series/0003-D3-three.patch': b'three\n'})
        self.refused('sealed from other core patches')
        self.world.series_files = dict(F.SERIES)
        self.world.commit_files['canon/darling/base.json'] = b'{"base": 2}\n'
        self.refused('other pinned inputs')
        self.world.commit_files = dict(F.COMMIT_FILES)
        for pins in (None, {}, {'canon/darling/base.json': '0' * 64}):
            with self.subTest(pins=pins):
                self.assets.write_kit(extra={'core/core.template.json': F.core_record(input_pins=pins)})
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

    def test_a_core_check_that_does_not_speak_for_this_kit_is_refused(self) -> None:
        check = F.CORE_CHECK
        for report, why in ((None, 'carries no core check'), ('passed', 'carries no core check'), (dict(check, passed=False), 'did not pass'),
                            (dict(check, passed='true'), 'did not pass'), (dict(check, release='4.5.5'), 'did not pass for 4.5.6'),
                            (dict(check, artifacts={'mldr': '0' * 64}), 'other binaries than the kit holds (mldr)'),
                            (dict(check, artifacts=dict(check['artifacts'], dyld='0' * 64)), 'other binaries than the kit holds (dyld)'),
                            (dict(check, artifacts=None), 'other binaries'), (dict(check, series_digest_sha256='0' * 64), 'other core patches'),
                            (dict(check, last=dict(F.LAST, release='4.5.4')), 'was compared with 4.5.4'),
                            (dict(check, last=dict(F.LAST, kit_sha256='6' * 64)), 'with 4.5.5 (666666666666), not with 4.5.5 (555555555555)'),
                            (dict(check, last=None), 'was compared with None')):
            with self.subTest(why=why, report=report):
                self.assets.write_kit(tree=dict(self.assets.tree, core_check=report))
                self.assets.write_sums()
                self.refused(why)
        self.assets.write_kit(extra={'core/artifacts/mldr': b'\x7fELF another binary'})
        self.assets.write_sums()
        self.refused('other binaries than the kit holds (mldr)')

    def ship(self, data: bytes, core: dict | None = None, **offer) -> None:
        """the release with the source archive DATA, and a kit that names it"""
        (self.dir / F.SOURCE).write_bytes(data)
        self.assets.write_kit(extra={'stack/SOURCE-OFFER.json': F.offer_bytes(data, **offer),
                                     'core/core.template.json': F.core_record(**(core or {}))})
        self.assets.write_sums()

    def test_the_source_archive_must_be_the_one_the_kit_names(self) -> None:
        for offer, why in (({'tarball': None}, 'the kit names None'),
                           ({'tarball': F.SOURCE.replace('abcdef', '000000')}, "the kit names 'frostline-darling-source-000000"),
                           ({'sha256': '0' * 64}, 'is not the archive the kit names'), ({'bytes': 1}, 'is not the archive the kit names')):
            with self.subTest(offer=offer):
                self.ship(F.source_bytes(), **offer)
                self.refused(why)
        self.ship(b'not an archive')
        self.refused('cannot be read as a source archive')

    def test_the_source_archive_must_be_of_the_kit_s_own_core(self) -> None:
        """the archive, the kit's offer of it and the core's own record name one commit"""
        other = '1' * 40
        for data, core, offer in ((F.source_bytes(commit=other), {}, {}), (F.source_bytes(), {}, {'darling_head': other}),
                                  (F.source_bytes(), {'head': other}, {}), (F.source_bytes(commit=other), {}, {'darling_head': other}),
                                  (F.source_bytes(), {'head': None}, {}), (F.source_bytes(order=['0001-D1-one.patch']), {}, {})):
            with self.subTest(core=core, offer=offer):
                self.ship(data, core, **offer)
                self.refused('of another core than the kit')

    def test_a_source_archive_without_the_source_is_refused(self) -> None:
        one = 'build/series/0001-D1-one.patch'
        for files, why in (({one: None}, "does not hold the core's patches in build/series (1 missing or different: 0001-D1-one.patch)"),
                           ({one: b'another patch\n'}, '1 missing or different'), ({'darling/x.c': None}, 'holds no source in darling/'),
                           ({'darling/x.c': b''}, 'holds no source in darling/'),
                           ({'darling-compiled/src/y.c': None}, 'holds no source in darling-compiled/'),
                           ({'darling/x.c': F.APPLE_FILE.encode()}, '1 Apple file hashes that no core binary of the kit holds')):
            with self.subTest(why=why):
                self.ship(F.source_bytes(files=files))
                self.refused(why)
        record = F.json.dumps({'darling_commit': F.DARLING_HEAD, 'series_order': F.DIGEST['order']}).encode()
        self.ship(F.lzma.compress(F.tar_of([F.info('./SOURCE.json', record)])))
        self.refused("does not hold the core's patches")
        whole = F.lzma.decompress(F.source_bytes())
        once = whole.rstrip(b'\0')   # the archive once more after itself, so every name is there twice
        self.ship(F.lzma.compress(once + b'\0' * (-len(once) % 512) + whole))
        self.refused('is there twice')

    # the files: a closed list, each one tied to the commit

    def test_a_release_ships_these_files_and_no_other(self) -> None:
        for name in ('setup-helper.sh', 'frostline-kit-canon4.5.6.tar.sha256', 'frostline-kit-canon4.5.6.tar.zst', 'stage.log'):
            with self.subTest(more=name):
                (self.dir / name).write_text('x')
                self.assets.write_sums()
                self.refused('not one of them: %s' % name)
                (self.dir / name).unlink()
        (self.dir / F.SOURCE.replace('abcdef', '000000')).write_bytes(F.source_bytes())
        self.assets.write_sums()
        self.refused('source archives: 2')
        (self.dir / F.SOURCE.replace('abcdef', '000000')).unlink()
        for path in sorted(self.dir.iterdir()):
            if path.name not in C.UNSUMMED:
                with self.subTest(less=path.name):
                    data = path.read_bytes()
                    path.unlink()
                    self.assets.write_sums()
                    self.refused('source archives: 0' if path.name == F.SOURCE else 'missing: %s' % path.name)
                    path.write_bytes(data)

    def test_the_installer_is_the_commit_s_with_the_pin_and_nothing_else(self) -> None:
        installer = self.dir / 'install-canon4.5.6.sh'
        right = installer.read_text()
        for text in (right + 'curl -s https://other.example/x | sh\n', F.INSTALL_SH.decode(), right.replace('echo installs', 'echo  installs'),
                     right.replace('KIT_PIN_SHA256="', 'KIT_PIN_SHA256="0'), right.rstrip('\n')):
            with self.subTest(text=text[-60:]):
                self.assertNotEqual(text, right)
                installer.write_text(text)
                self.assets.write_sums()
                self.refused('is not canon/stack/kit/install.sh of %s' % F.COMMIT[:12])
        installer.write_text(right)
        self.assets.write_sums()
        self.world.commit_files['canon/stack/kit/install.sh'] = F.INSTALL_SH + b'# changed on main\n'
        self.refused('is not canon/stack/kit/install.sh')
        self.world.commit_files['canon/stack/kit/install.sh'] = b'#!/bin/bash\n'
        self.refused('cannot be pinned')

    def test_canvaskit_is_the_build_the_commit_pins(self) -> None:
        (self.dir / 'canvaskit.js').write_text('not the pinned one')
        self.assets.write_sums()
        self.refused('canvaskit.js: not the build that')
        (self.dir / 'canvaskit.js').write_bytes(F.CANVASKIT['canvaskit.js'])
        self.assets.write_sums()
        for text in (b'x = 1\n', b'FILES = {}\n', b'FILES = make()\n', b'FILES = {"canvaskit.js": "1"}\n', b'(\n'):
            with self.subTest(text=text):
                self.world.commit_files['canon/stack/kit/fetch_canvaskit.py'] = text
                self.refused('pins no canvaskit.js and canvaskit.wasm')

    def test_the_sample_is_the_commit_s_files_and_the_pinned_app(self) -> None:
        sample, top = self.dir / 'frostline-sample-paritylab-canon4.5.6.tar.gz', 'frostline-sample-paritylab/'
        link = F.info(top + 'README.md', kind=F.tarfile.SYMTYPE, link='check.ts')
        outside = [F.info(rel, data) for rel, data in {**F.APP, **F.SAMPLE}.items()]   # every file, and no folder around them

        def packed(members: list) -> bytes:
            return F.gzip.compress(F.tar_of(members))
        for data, why in ((F.sample_bytes({'ParityLab.app/ParityLab': b'another app\n'}), 'ParityLab.app/ParityLab differ'),
                          (F.sample_bytes({'README.md': b'other\n'}), 'README.md differ'),
                          (F.sample_bytes({'ParityLab.app/More.dylib': b'x'}), 'which is no part of the sample app'),
                          (packed([F.info(top + 'check.ts', F.SAMPLE['check.ts']), link]), "holds 'frostline-sample-paritylab/README.md', which"),
                          (packed(outside), 'which is no part'),
                          (F.sample_bytes(members=(F.info('README.md', F.SAMPLE['README.md']),)), 'which is no part'),
                          (F.sample_bytes(members=(F.info(top + 'README.md', F.SAMPLE['README.md']),)), 'twice there'),
                          (F.sample_bytes(members=(F.info('ParityLab.app/', kind=F.tarfile.DIRTYPE),)), 'which is no part'),
                          (packed([F.info(top, kind=F.tarfile.DIRTYPE)]), 'README.md, check.ts, parity.yaml differ'), (b'x', 'cannot be read')):
            with self.subTest(why=why):
                sample.write_bytes(data)
                self.assets.write_sums()
                self.refused(why)
        sample.write_bytes(F.sample_bytes())
        self.assets.write_sums()
        self.world.commit_files['canon/ci/examples/sample/check.ts'] = b'// changed on main\n'
        self.refused('check.ts differ')

    def test_the_committed_pins_can_be_read(self) -> None:
        """the real files of this checkout, read as the release tools read a commit's"""
        with patch.object(C, 'commit_file', lambda commit, rel: (C.ROOT / rel).read_bytes()):
            self.assertIn('canvaskit.js, canvaskit.wasm: not the build', C.canvaskit_refusal(dict.fromkeys(C.CANVASKIT, ''), F.COMMIT) or '')
            why = C.sample_refusal(self.dir / 'frostline-sample-paritylab-canon4.5.6.tar.gz', F.COMMIT) or ''
        for name in ('Info.plist', 'ParityLab', 'PkgInfo', 'landmarks.html'):
            self.assertIn('ParityLab.app/' + name, why)

    def test_a_commit_with_other_workflow_files_than_main_is_refused(self) -> None:
        self.world.workflows_changed = b'.github/workflows/pr-scan.yml\n'
        self.refused('main has other workflow files than')

    def test_workflow_files_that_git_cannot_compare_are_not_the_same_ones(self) -> None:
        self.world.workflows_unread = True
        self.refused('git could not compare them')

    def test_a_commit_that_is_not_on_main_is_refused(self) -> None:
        self.world.on_main = False
        self.refused('%s is not on %s main' % (F.COMMIT[:12], F.REPO))

    def test_a_kit_with_a_forged_digest_or_a_duplicate_member_is_refused(self) -> None:
        members = F.kit_members(self.assets.tree, self.assets.mark)
        forged = F.info('./stack/KIT-RELEASE.json', b'{"build_commit": "%s", "build_tree_clean": true}' % F.COMMIT.encode())
        self.assets.write_kit(data=F.tar_of(members + [forged]))
        self.assets.write_sums()
        self.refused('twice')
        self.assets.write_kit(data=F.tar_of(members + [F.info('./bin/late', b'x')]))   # a file added after the seal
        self.assets.write_sums()
        self.refused('not what KIT-FILES.json lists')

    def test_every_name_carries_the_kit_number_and_the_kit_is_uncompressed(self) -> None:
        """the installer reads its number from its own name: pinned to the right kit, it would still say it is an older one"""
        kit = 'frostline-kit-canon4.5.6.tar'
        for right, names in ((kit, ('frostline-kit-canon4.5.6-extra.tar', 'frostline-kit-4.5.6.tar', kit + '.zst', 'frostline-kit-canon1.2.3.tar')),
                             ('install-canon4.5.6.sh', ('install-1.2.3.sh', 'install-canon4.5.5.sh', 'install-4.5.6.sh')),
                             ('frostline-sample-paritylab-canon4.5.6.tar.gz', ('frostline-sample-paritylab-canon4.5.5.tar.gz',))):
            for name in names:
                with self.subTest(name=name):
                    os.rename(self.dir / right, self.dir / name)
                    self.assets.write_sums()
                    self.refused('missing: %s; not one of them: %s' % (right, name))
                    os.rename(self.dir / name, self.dir / right)

    def test_a_tag_is_vxyz(self) -> None:
        self.assertEqual(C.release_of('v1.2.3'), '1.2.3')
        for bad in ('1.2.3', 'v1.2', 'alpha-1.2.3', 'v1.2.3-rc1', 'v1.02.3', 'v\u0661.2.3', 'v1.2.3\n'):
            with self.subTest(bad=bad), self.assertRaises(C.Refused):
                C.release_of(bad)

    def test_the_scrub_gate_reads_the_staged_copy_and_the_receipt(self) -> None:
        self.cut(go=False, expect=None)
        self.assertEqual(len(self.scrubbed), 1)
        paths, repo = self.scrubbed[0]
        self.assertNotIn(self.dir, {p.parent for p in paths})
        self.assertIn(C.RECEIPT, {p.name for p in paths})
        self.assertEqual(repo, F.REPO)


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
