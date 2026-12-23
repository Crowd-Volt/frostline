"""release_publish.py, the release-sign workflow's script: it checks the box's unsigned draft again from scratch (the pinned
repository, the tag, a draft prerelease on a commit of main, GitHub's digests against the downloaded bytes, every
release_checks check and the receipt), signs SHA256SUMS last, and withdraws the signature on any later failure. gh, git and
the vault are fakes; openssl is the real one."""
from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_fixtures as F  # noqa: E402

P = F.load('release_publish', 'release_publish.py')
C = P.C
TITLE = 'Frostline 1.2.3 (alpha)'


class Publish(unittest.TestCase):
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
        self.words = self.tmp / 'WORDS.json'
        self.words.write_text('[]')
        self.world = F.World(C, self.key)
        self.world.releases[F.TAG] = {'tag': F.TAG, 'isDraft': True, 'isPrerelease': True, 'targetCommitish': F.COMMIT,
                                      'name': TITLE, 'body': 'notes\n',
                                      'files': {p.name: p.read_bytes() for p in self.assets.dir.iterdir()}}
        self.signed: list[bytes] = []
        self.sign_with = self.key.sign
        self.scrubbed: list = []

        def sign(sums: bytes, expect: str) -> bytes:
            self.world.calls.append(('SIGN',))
            self.signed.append(sums)
            return self.sign_with(sums)
        self.clock = F.Clock()
        for target, name, value in ((C, 'run', self.world), (C, 'time', self.clock), (C, 'RELEASE_KEY', self.key.pub), (C, 'LOCKED', None),
                                    (C, 'scrub', lambda paths, notes, title, words, work: self.scrubbed.append((paths, notes, title))),
                                    (P, 'sign', sign)):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        env = patch.dict(os.environ, F.scrubbed_env(), clear=True)
        env.start()
        self.addCleanup(env.stop)

    @property
    def draft(self) -> dict:
        return self.world.releases[F.TAG]

    def publish(self, expect: str | None = None) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = P.main(['--repo', F.REPO, '--tag', F.TAG, '--expect-sums', expect or self.assets.sums, '--words', str(self.words)])
        return rc, out.getvalue().strip().splitlines()[-1]

    def refused(self, why: str, **kw) -> None:
        rc, line = self.publish(**kw)
        self.assertEqual(rc, 1, line)
        self.assertTrue(line.startswith('RELEASE-PUBLISH REFUSE'), line)
        self.assertIn(why, line)
        self.assertEqual(self.signed, [], 'nothing is signed after a refusal')
        self.assertNotIn(C.SIGNATURE, self.draft['files'])
        self.assertTrue(self.draft['isDraft'])

    def test_a_checked_draft_is_signed_last_published_and_read_back(self) -> None:
        rc, line = self.publish()
        self.assertEqual(rc, 0, line)
        self.assertTrue(line.startswith('RELEASE-PUBLISH PUBLISHED v1.2.3'), line)
        self.assertEqual(self.signed, [(self.assets.dir / 'SHA256SUMS').read_bytes()])
        self.assertFalse(self.draft['isDraft'])
        self.assertIn(C.SIGNATURE, self.draft['files'])
        self.assertEqual(self.scrubbed[0][1:], (b'notes\n', TITLE))

    def test_signing_is_after_every_check_and_before_the_upload(self) -> None:
        self.publish()
        calls = self.world.calls
        sign = calls.index(('SIGN',))
        tag_checks = [i for i, c in enumerate(calls) if c[0] == C.GH and c[1] == 'api' and '/git/ref/tags/' in c[2]]
        before = [c for c in calls[:sign] if c[0] == C.GH and c[1] == 'release']
        self.assertLess(tag_checks[-2], sign, 'the tag is checked free right before signing')
        self.assertEqual([c[2] for c in before], ['view', 'download'], 'nothing is uploaded or edited before the signature')
        after = [c[2] for c in calls[sign:] if c[0] == C.GH and c[1] == 'release']
        self.assertEqual(after[:3], ['upload', 'view', 'edit'])
        self.assertTrue(any(c[0] == C.GIT and c[3] == 'show' and c[4].endswith('series-at.json') for c in calls[:sign]))
        self.assertTrue(self.scrubbed, 'the scrub ran before signing')

    def test_a_tag_made_before_signing_stops_it_unsigned(self) -> None:
        self.world.tag_answer = [F.done(1, err=F.NOT_FOUND), F.done(0, out=b'{}')]
        self.refused('the tag v1.2.3 exists')

    def test_the_lock_refuses_before_anything_runs(self) -> None:
        with patch.object(C, 'LOCKED', 'not reviewed yet'):
            self.refused('signing is locked')
        self.assertEqual(self.world.calls, [])

    def test_only_a_draft_prerelease_on_a_commit_of_main(self) -> None:
        for change, why in (({'isDraft': False}, 'not a draft prerelease'), ({'isPrerelease': False}, 'not a draft prerelease'),
                            ({'targetCommitish': 'main'}, 'not a full commit'), ({'name': 'Frostline 9 (alpha)'}, 'is titled')):
            with self.subTest(change=change):
                saved = dict(self.draft)
                self.draft.update(change)
                try:
                    rc, line = self.publish()
                    self.assertEqual((rc, line.startswith('RELEASE-PUBLISH REFUSE')), (1, True), line)
                    self.assertIn(why, line)
                    self.assertEqual(self.signed, [])
                finally:
                    self.world.releases[F.TAG] = saved
        del self.world.releases[F.TAG]
        rc, line = self.publish()
        self.assertEqual(rc, 1, line)
        self.assertIn('there is no draft release', line)

    def test_a_draft_already_signed_is_refused(self) -> None:
        self.draft['files'][C.SIGNATURE] = b'sig'
        rc, line = self.publish()
        self.assertEqual(rc, 1, line)
        self.assertIn('already has a SHA256SUMS.sig', line)
        self.assertEqual(self.signed, [])

    def test_every_box_check_runs_again_on_the_downloaded_draft(self) -> None:
        self.refused('not --expect-sums', expect='0' * 64)
        receipt = self.draft['files'].pop(C.RECEIPT)
        self.refused('there is no PROOF-RECEIPT.json')
        self.draft['files'][C.RECEIPT] = F.receipt_bytes('d' * 40, self.assets.sums)
        self.refused('is for dddd')
        self.draft['files'][C.RECEIPT] = receipt
        self.world.series = {'release': '4.5.6', 'private_commit': 'b' * 40}
        self.refused("not the series-at.json")
        self.world.listed[0]['assets'][0]['name'] = 'frostline-kit-canon4.5.6.tar'
        self.refused('is not above 4.5.6')

    def test_a_forged_kit_in_the_draft_is_refused(self) -> None:
        members = F.kit_members(self.assets.tree, self.assets.mark)
        self.assets.write_kit(data=F.tar_of(members + [F.info('./bin/late', b'x')]))
        self.assets.write_sums()
        self.world.releases[F.TAG]['files'] = {p.name: p.read_bytes() for p in self.assets.dir.iterdir()}
        self.refused('not what KIT-FILES.json lists')

    def test_downloaded_bytes_must_be_github_s_digests(self) -> None:
        real = self.world.gh

        def gh(a):
            p = real(a)
            if a[:2] == ('release', 'download'):
                kit = Path(a[a.index('-D') + 1]) / 'frostline-sample-paritylab-canon4.5.6.tar.gz'
                kit.write_bytes(b'swapped in transit')
            return p
        self.world.gh = gh
        self.refused('not the draft GitHub lists')

    def test_a_signature_that_does_not_check_is_a_signing_failure_and_never_uploaded(self) -> None:
        self.sign_with = lambda data: self.key.sign(data + b'other')
        rc, line = self.publish()
        self.assertEqual(rc, 2, line)
        self.assertIn('signing failed', line)
        self.assertNotIn(C.SIGNATURE, self.draft['files'])
        self.assertTrue(self.draft['isDraft'])

    def test_a_vault_refusal_is_a_signing_failure(self) -> None:
        def refuse(data):
            raise P.SignFailed('the vault answered 403')
        self.sign_with = refuse
        rc, line = self.publish()
        self.assertEqual(rc, 2, line)
        self.assertIn('signing failed (the vault answered 403)', line)
        self.assertNotIn(C.SIGNATURE, self.draft['files'])

    def test_a_failed_publish_withdraws_the_signature(self) -> None:
        self.world.fail.add('publish')
        rc, line = self.publish()
        self.assertEqual(rc, 1, line)
        self.assertIn('the signature was deleted', line)
        self.assertNotIn(C.SIGNATURE, self.draft['files'])
        self.assertTrue(self.draft['isDraft'])

    def test_a_wrong_read_back_after_publishing_withdraws_it(self) -> None:
        self.world.tamper_after_publish = True
        rc, line = self.publish()
        self.assertEqual(rc, 1, line)
        self.assertIn('a draft again', line)
        self.assertTrue(self.draft['isDraft'])
        self.assertNotIn(C.SIGNATURE, self.draft['files'])

    def test_what_github_is_only_late_with_is_asked_for_again(self) -> None:
        """a good release is not withdrawn because GitHub needs some seconds: a missing asset, digest, state or tag"""
        def no_sig(answer: dict) -> None:
            answer['assets'] = [x for x in answer['assets'] if x['name'] != C.SIGNATURE]

        def no_digest(answer: dict) -> None:
            answer['assets'][0]['digest'] = None

        def still_draft(answer: dict) -> None:
            answer['isDraft'] = True
        self.world.late = [no_sig, no_digest, still_draft]
        rc, line = self.publish()
        self.assertEqual(rc, 0, line)
        self.assertTrue(line.startswith('RELEASE-PUBLISH PUBLISHED'), line)
        self.assertEqual(len(self.clock.slept), 3)

    def test_a_tag_that_comes_late_is_waited_for_and_one_that_never_comes_is_not_for_ever(self) -> None:
        real, asked = self.world.gh, []

        def gh(a: tuple) -> object:
            if a[0] == 'api' and '/git/ref/tags/' in a[1] and not self.draft['isDraft']:
                asked.append(a)
                if len(asked) <= late:
                    return F.done(1, err=F.NOT_FOUND)
            return real(a)
        self.world.gh, late = gh, 2
        rc, line = self.publish()
        self.assertEqual((rc, len(self.clock.slept)), (0, 2), line)
        # never: about a minute, then it is withdrawn
        self.draft['isDraft'], self.clock.slept, late = True, [], 10 ** 6
        del self.draft['files'][C.SIGNATURE]
        self.world.tag_answer = [F.done(1, err=F.NOT_FOUND)]
        asked.clear()
        rc, line = self.publish()
        self.assertEqual(rc, 1, line)
        self.assertIn('its tag cannot be read', line)
        self.assertEqual(sum(self.clock.slept), C.LATE_S)
        self.assertTrue(self.draft['isDraft'])

    def test_a_wrong_answer_fails_at_once_and_is_never_asked_again(self) -> None:
        def digest(answer: dict) -> None:
            answer['assets'][0]['digest'] = 'sha256:' + '0' * 64

        def extra(answer: dict) -> None:
            answer['assets'].append({'name': 'extra', 'digest': 'sha256:' + '0' * 64})

        def notes(answer: dict) -> None:
            answer['body'] = 'other notes'

        def title(answer: dict) -> None:
            answer['name'] = 'Another title'
        def digest_and_late(answer: dict) -> None:
            digest(answer)
            answer['assets'].pop()
            answer['isDraft'] = True
        for change, why in ((digest, 'assets differ'), (digest_and_late, 'assets differ'), (extra, 'assets differ: extra'), (notes, 'title or notes'), (title, 'title or notes')):
            with self.subTest(change=change.__name__):
                self.world.tag_answer, self.world.late = [F.done(1, err=F.NOT_FOUND)], [change]
                rc, line = self.publish()
                self.assertEqual((rc, self.clock.slept), (1, []), line)
                self.assertIn(why, line)
                self.assertTrue(self.draft['isDraft'])
        real = self.world.gh
        self.world.tag_answer = [F.done(1, err=F.NOT_FOUND)]
        self.world.gh = lambda a: (F.done(out=b'{"object": {"type": "commit", "sha": "%s"}}' % (b'd' * 40))
                                   if a[0] == 'api' and '/git/ref/tags/' in a[1] and not self.draft['isDraft'] else real(a))
        rc, line = self.publish()
        self.assertEqual((rc, self.clock.slept), (1, []), line)
        self.assertIn('the tag is at dddd', line)

    def test_notes_changed_after_the_check_are_never_published(self) -> None:
        """the notes were checked for private words when the draft was read: a change before the publication stops it, and
        nothing becomes public"""
        def sign_then_edit(data: bytes) -> bytes:
            self.draft['body'] = 'changed while the run signed'
            return self.key.sign(data)
        self.sign_with = sign_then_edit
        rc, line = self.publish()
        self.assertEqual(rc, 1, line)
        self.assertIn('its title or notes are not the ones that were checked', line)
        self.assertFalse(any('--draft=false' in c for c in self.world.calls))
        self.assertNotIn('And the tag', line, 'nothing was published, so there is no tag to speak of')

    def test_a_tag_that_stays_after_a_withdrawal_is_said_with_what_to_do(self) -> None:
        self.world.tamper_after_publish = True
        rc, line = self.publish()
        self.assertEqual(rc, 1, line)
        self.assertIn('is a draft again. And the tag v1.2.3 exists', line)
        self.assertIn('"After a failed publication"', line)
        self.assertIn('### After a failed publication', (F.CI / 'RELEASE.md').read_text())
        self.assertFalse(any('DELETE' in c or 'delete-tag' in ' '.join(map(str, c)) or '--cleanup-tag' in c for c in self.world.calls))
        self.world.tamper_after_publish, self.signed[:] = False, []
        self.refused('the tag v1.2.3 exists')

    def test_a_failed_withdrawal_is_loud(self) -> None:
        self.world.tamper_after_publish = True
        self.world.fail.update({'unpublish', 'delete-asset'})
        rc, line = self.publish()
        self.assertEqual(rc, 2, line)
        self.assertIn('take it down by hand. And the tag v1.2.3 exists', line)

    def test_a_withdrawal_that_cannot_be_seen_is_loud_too(self) -> None:
        """the withdrawal failed, and GitHub answers with less than the whole draft: that is not proof of a withdrawal"""
        view = C.view
        self.world.tamper_after_publish = True
        self.world.fail.update({'unpublish', 'delete-asset'})

        def blind(repo: str, tag: str) -> dict | None:
            return None if any('--draft=true' in c for c in self.world.calls) else view(repo, tag)
        with patch.object(C, 'view', blind):
            rc, line = self.publish()
        self.assertEqual(rc, 2, line)
        self.assertIn('take it down by hand', line)

    def test_a_failed_upload_leaves_an_unsigned_draft(self) -> None:
        self.world.fail.add('upload')
        rc, line = self.publish()
        self.assertEqual(rc, 1, line)
        self.assertIn('could not upload', line)
        self.assertTrue(self.draft['isDraft'])
        self.assertNotIn(C.SIGNATURE, self.draft['files'])


class Workflow(unittest.TestCase):
    """the workflow runs this script, from main, in the release environment, with no secret in a command line"""
    def test_the_workflow_runs_the_script_isolated_from_main_in_the_release_environment(self) -> None:
        text = (C.ROOT / '.github/workflows/release-sign.yml').read_text()
        self.assertIn('/usr/bin/python3 -I -B canon/ci/release_publish.py', text)
        self.assertIn("github.ref == 'refs/heads/main'", text)
        self.assertIn('    environment: release\n', text)
        self.assertIn('persist-credentials: false', text)
        self.assertNotIn('client-secret', text)
        self.assertNotIn('${{ inputs.', text.split('run: |', 1)[1], 'inputs reach the script through env, never the shell text')
        for line in text.splitlines():
            if line.strip().startswith('- uses:'):
                self.assertRegex(line, r'@[0-9a-f]{40} # v', 'actions are pinned by commit')


if __name__ == '__main__':
    unittest.main()
