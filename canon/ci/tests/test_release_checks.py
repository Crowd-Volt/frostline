"""release_checks.py, the checks release_cut.py (the box) and release_publish.py (the release-sign workflow) share: the kit is
what it claims (its members, its content digest recomputed), the proof receipt, the tag read fail closed and followed
through annotated tags, an allowlisted child environment, and no read that a FIFO can hang."""
from __future__ import annotations

import json
import os
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_fixtures as F  # noqa: E402

C = F.load('release_checks', 'release_checks.py')
PROOF = F.load('release_proof', 'release_proof.py')


class Kit(unittest.TestCase):
    """unpack_kit and kit_content: one member per path, plain members under ./, and a content digest that is the files"""
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.tree = {'release_series': True}
        self.mark = {'build_commit': F.COMMIT, 'build_tree_clean': True}
        self.n = 0

    def unpack(self, members) -> Path:
        self.n += 1
        kit = self.tmp / ('kit%d.tar' % self.n)
        kit.write_bytes(F.tar_of(members))
        return C.unpack_kit(kit, self.tmp / ('out%d' % self.n))

    def refuses(self, members, why: str) -> None:
        with self.assertRaises(C.Refused) as e:
            C.kit_content(self.unpack(members))
        self.assertIn(why, str(e.exception))

    def members(self, **kw):
        return F.kit_members(self.tree, self.mark, **kw)

    def test_a_sealed_kit_passes_and_reads_from_the_unpacked_tree(self) -> None:
        tree = self.unpack(self.members())
        content = C.kit_content(tree)
        self.assertEqual(json.loads((tree / 'stack/KIT-FILES.json').read_text())['content_sha256'], content)
        self.assertEqual(C.kit_claim(tree), (self.tree, self.mark))

    def test_a_duplicate_member_is_refused(self) -> None:
        """tar keeps the last copy on disk while a reader by name may take another: two members of one path never pass"""
        members = self.members()
        forged = F.info('./stack/KIT-RELEASE.json', json.dumps(dict(self.mark, build_commit='d' * 40)).encode())
        self.refuses(members + [forged], 'twice')
        self.refuses(members + [F.info('./stack/KIT-release.json', b'{}')], 'twice')   # the same path once case is folded
        self.refuses(members + [F.info('./stack/', kind=tarfile.DIRTYPE)], 'twice')    # ./stack and ./stack/

    def test_a_name_not_plainly_under_dot_slash_is_refused(self) -> None:
        for name in ('stack/x', '/etc/x', './../x', './a/../b', './a//b', './a/./b', './/x', './caf\u0065\u0301'):
            with self.subTest(name=name):
                self.refuses(self.members() + [F.info(name, b'x')], 'kit member')

    def test_links_devices_and_fifos_are_refused(self) -> None:
        for kind, why in ((tarfile.SYMTYPE, 'symbolic link'), (tarfile.CHRTYPE, 'device'), (tarfile.BLKTYPE, 'device'),
                          (tarfile.FIFOTYPE, 'FIFO')):
            with self.subTest(kind=kind):
                self.refuses(self.members() + [F.info('./bin/odd', kind=kind, link='frostline')], why)

    def test_no_member_is_setuid_or_writable_for_others(self) -> None:
        for mode in (0o4755, 0o2755, 0o1755, 0o777, 0o664):
            with self.subTest(mode=oct(mode)):
                member, data = F.info('./bin/more', b'x')
                member.mode = mode
                self.refuses([*self.members(), (member, data)], 'has the mode %o' % mode)

    def test_a_hard_link_passes_only_to_a_file_listed_before_it(self) -> None:
        members = self.members()
        tree = self.unpack(members + [F.info('./bin/again', kind=tarfile.LNKTYPE, link='./bin/frostline')])
        self.assertEqual((tree / 'bin/again').read_bytes(), (tree / 'bin/frostline').read_bytes())
        for link in ('./bin/missing', './stack', '../outside', '/etc/passwd'):
            with self.subTest(link=link):
                self.refuses(members + [F.info('./bin/again', kind=tarfile.LNKTYPE, link=link)], 'kit member')

    def test_a_forged_content_digest_is_refused(self) -> None:
        members = self.members()
        # a file changed after the seal: KIT-FILES.json still lists the old digest
        changed = [(i, b'#!/bin/sh\nevil\n') if i.name == './bin/frostline' else (i, d) for i, d in members]
        for i, d in changed:
            i.size = len(d) if i.type == tarfile.REGTYPE else 0
        self.refuses(changed, 'not what KIT-FILES.json lists')
        # a file added after the seal
        self.refuses(self.members() + [F.info('./bin/extra', b'x')], 'not what KIT-FILES.json lists')
        # KIT-FILES.json's list is right but its digest, or core.json's, is another
        for rel, key in (('stack/KIT-FILES.json', 'content_sha256'), ('stack/KIT-VERSION.json', 'content_sha256')):
            with self.subTest(rel=rel):
                forged = []
                for i, d in self.members():
                    if i.name == './' + rel:
                        d = json.dumps(dict(json.loads(d), **{key: '0' * 64})).encode()
                        i.size = len(d)
                    forged.append((i, d))
                self.refuses(forged, 'but it claims')
        forged = []
        for i, d in self.members():
            if i.name == './stack/core.json':
                d = json.dumps({'darling_tree': self.tree, 'kit': {'recipe_content_sha256': '0' * 64}}).encode()
                i.size = len(d)
            forged.append((i, d))
        self.refuses(forged, 'but it claims')

    def test_unpack_refuses_into_an_existing_folder(self) -> None:
        kit = self.tmp / 'kit.tar'
        kit.write_bytes(F.tar_of(self.members()))
        (self.tmp / 'there').mkdir()
        with self.assertRaises(FileExistsError):
            C.unpack_kit(kit, self.tmp / 'there')


class Receipt(unittest.TestCase):
    SUMS = 'e' * 64

    def test_a_receipt_of_this_commit_and_sums_passes(self) -> None:
        self.assertIsNone(C.receipt_refusal(F.receipt_bytes(F.COMMIT, self.SUMS), F.COMMIT, self.SUMS))

    def test_a_receipt_of_another_commit_or_sums_or_a_failure_is_refused(self) -> None:
        good = json.loads(F.receipt_bytes(F.COMMIT, self.SUMS))
        cases = (({'commit': 'd' * 40}, 'is for dddd'), ({'sums_sha256': 'f' * 64}, 'SHA256SUMS ffff'),
                 ({'format': 'other/1'}, 'is not frostline-release-proof/2'), ({'about': 'Proven by a machine.'}, 'does not say who speaks'),
                 ({'signed_by': 'somebody'}, 'does not hold exactly'), ({'time': 'yesterday'}, 'no time'),
                 ({'checks': 'all'}, 'not a list'), ({'result': 'fail'}, 'result fail'))
        for change, why in cases:
            with self.subTest(change=change):
                self.assertIn(why, C.receipt_refusal(json.dumps(dict(good, **change)).encode(), F.COMMIT, self.SUMS))
        self.assertIn('not JSON', C.receipt_refusal(b'{', F.COMMIT, self.SUMS))
        without = json.dumps({k: v for k, v in good.items() if k != 'about'}).encode()
        self.assertIn('does not hold exactly', C.receipt_refusal(without, F.COMMIT, self.SUMS))

    def test_the_receipt_says_whose_word_it_is(self) -> None:
        about = json.loads(F.receipt_bytes(F.COMMIT, self.SUMS))['about']
        self.assertEqual(about, 'Written by the people who made this release. No tool ran these checks again, and the signature does '
                                'not cover this file.')

    def test_every_row_must_have_passed_on_these_files(self) -> None:
        """the writer and the reader share one rule: a row that is missing, twice, unknown, failed, without a log, or run on
        other files (an earlier build, a kit packed by hand) writes no receipt and proves nothing in one"""
        rows = F.rows(self.SUMS)
        cases = ((rows[1:], 'missing: first-install'), (rows + [rows[0]], 'twice: first-install'),
                 (rows + [dict(rows[0], name='other')], 'unknown or twice: other'),
                 ([dict(rows[0], rc=1)] + rows[1:], 'first-install did not pass'),
                 ([dict(rows[0], rc=False)] + rows[1:], 'first-install did not pass'),
                 ([dict(rows[0], ok='true')] + rows[1:], 'first-install did not pass'),
                 ([dict(rows[0], sums_sha256='f' * 64)] + rows[1:], 'first-install ran on other files'),
                 ([dict(rows[0], log_sha256='')] + rows[1:], 'first-install names no log'),
                 ([dict(rows[0], command=[])] + rows[1:], 'first-install names no command'),
                 ([dict(rows[0], machine='x')] + rows[1:], 'does not hold exactly'), ({}, 'not a list'))
        for changed, why in cases:
            with self.subTest(why=why):
                self.assertIn(why, PROOF.rows_refusal(changed, self.SUMS))
                body = dict(json.loads(F.receipt_bytes(F.COMMIT, self.SUMS)), checks=changed)
                self.assertIn(why, C.receipt_refusal(json.dumps(body).encode(), F.COMMIT, self.SUMS))

    def test_the_tool_writes_a_receipt_of_passed_rows_and_nothing_otherwise(self) -> None:
        with tempfile.TemporaryDirectory() as d, patch('sys.stdout'):
            assets, rows = Path(d) / 'assets', Path(d) / 'rows.json'
            assets.mkdir()
            argv = ['--commit', F.COMMIT, '--assets', str(assets), '--rows', str(rows)]
            rows.write_text('[]')
            self.assertEqual(PROOF.main(argv), 1, 'no SHA256SUMS')
            (assets / 'SHA256SUMS').write_bytes(b'x')
            sums = C.sha256(assets / 'SHA256SUMS')
            for text, commit in (('{', F.COMMIT), ('[]', F.COMMIT), (json.dumps(F.rows('f' * 64)), F.COMMIT), (json.dumps(F.rows(sums)), 'main')):
                rows.write_text(text)
                self.assertEqual(PROOF.main(['--commit', commit, *argv[2:]]), 1)
                self.assertEqual(os.listdir(assets), ['SHA256SUMS'], 'no receipt is written')
            rows.write_text(json.dumps(F.rows(sums)[::-1]))
            self.assertEqual(PROOF.main(argv), 0)
            self.assertIsNone(C.receipt_refusal((assets / C.RECEIPT).read_bytes(), F.COMMIT, sums))


class Inputs(unittest.TestCase):
    def test_the_input_pins_are_the_ones_a_core_records(self) -> None:
        core_public = F.load('core_public_pins', '../darling/core_public.py')
        self.assertEqual(C.INPUT_PINS, core_public.PINS)


class Gh(unittest.TestCase):
    def test_only_gh_s_exact_not_found_means_free(self) -> None:
        for answer in (F.done(1, err=b'gh: Not Found (HTTP 404)\n'), F.done(1, err=b'gh: Not Found (HTTP 404)')):
            with patch.object(C, 'run', lambda *a, **k: answer):
                C.tag_ref_free(F.REPO, F.TAG)
        for answer in (F.done(1, err=b'HTTP 404'), F.done(1, err=b'proxy: gh: Not Found (HTTP 404)\n'),
                       F.done(1, err=b'gh: Not Found (HTTP 404)\nretrying\n'), F.done(1, err=b'gh: Bad credentials (HTTP 401)\n')):
            with self.subTest(answer=answer.stderr), patch.object(C, 'run', lambda *a, **k: answer):
                with self.assertRaisesRegex(C.Refused, 'could not tell'):
                    C.tag_ref_free(F.REPO, F.TAG)

    def test_the_tag_commit_follows_annotated_tags(self) -> None:
        answers = {'repos/%s/git/ref/tags/%s' % (F.REPO, F.TAG): {'object': {'type': 'tag', 'sha': '1' * 40}},
                   'repos/%s/git/tags/%s' % (F.REPO, '1' * 40): {'object': {'type': 'tag', 'sha': '2' * 40}},
                   'repos/%s/git/tags/%s' % (F.REPO, '2' * 40): {'object': {'type': 'commit', 'sha': F.COMMIT}}}
        with patch.object(C, 'run', lambda *a, **k: F.done(out=json.dumps(answers[a[2]]).encode())):
            self.assertEqual(C.tag_commit(F.REPO, F.TAG), F.COMMIT)
        answers['repos/%s/git/tags/%s' % (F.REPO, '2' * 40)] = {'object': {'type': 'tree', 'sha': F.COMMIT}}
        with patch.object(C, 'run', lambda *a, **k: F.done(out=json.dumps(answers[a[2]]).encode())):
            self.assertIsNone(C.tag_commit(F.REPO, F.TAG))
        with patch.object(C, 'run', lambda *a, **k: F.done(1, err=F.NOT_FOUND)):
            self.assertIsNone(C.tag_commit(F.REPO, F.TAG))


class Environment(unittest.TestCase):
    def test_a_child_gets_an_allowlisted_environment(self) -> None:
        planted = {'LD_PRELOAD': '/x.so', 'SSL_CERT_FILE': '/x', 'GIT_DIR': '/x', 'https_proxy': 'http://p', 'PYTHONPATH': '/x',
                   'GH_CONFIG_DIR': '/x', 'GH_TOKEN': 'kept', 'HOME': '/home/u', 'LANG': 'C.UTF-8', 'PATH': '/evil:/usr/bin'}
        with patch.dict(os.environ, planted, clear=True):
            env = C.child_env()
        self.assertEqual(env['PATH'], '/usr/bin:/bin')
        self.assertEqual(env['GH_TOKEN'], 'kept')
        self.assertEqual({k for k in env if not k.startswith('GIT_CONFIG')} - {'GIT_TERMINAL_PROMPT'},
                         {'PATH', 'HOME', 'LANG', 'GH_TOKEN'})
        self.assertEqual((env['GIT_CONFIG_KEY_0'], env['GIT_CONFIG_VALUE_0']), ('core.fsmonitor', 'false'))
        with patch.dict(os.environ, {'HOME': '/home/u'}, clear=True):
            self.assertNotIn('GH_TOKEN', C.child_env())

    def test_a_forbidden_variable_refuses(self) -> None:
        for name in ('LD_PRELOAD', 'LD_LIBRARY_PATH', 'PYTHONPATH', 'PYTHONHOME', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'OPENSSL_CONF',
                     'GH_CONFIG_DIR', 'GH_ENTERPRISE_TOKEN', 'GH_HOST', 'GH_REPO', 'REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE',
                     'XDG_CONFIG_HOME'):
            with self.subTest(name=name), patch.dict(os.environ, {name: 'x'}, clear=True):
                with self.assertRaisesRegex(C.Refused, name):
                    C.forbidden_env()
        with patch.dict(os.environ, {'HOME': '/h', 'GH_TOKEN': 't', 'LANG': 'C'}, clear=True):
            C.forbidden_env()


class Files(unittest.TestCase):
    def test_a_fifo_is_refused_without_hanging(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            fifo = Path(d) / 'SHA256SUMS'
            os.mkfifo(fifo)
            result: list = []

            def read() -> None:
                try:
                    C.read_regular(fifo)
                except C.Refused as e:
                    result.append(str(e))
            t = threading.Thread(target=read, daemon=True)
            t.start()
            t.join(5)
            self.assertFalse(t.is_alive(), 'the read of a FIFO hung')
            self.assertIn('not a regular file', result[0])
            link = Path(d) / 'link'
            link.symlink_to(fifo)
            with self.assertRaisesRegex(C.Refused, 'cannot be read as a file'):
                C.read_regular(link)

    def test_staging_refuses_a_signature_and_takes_the_receipt_only_when_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src, into = Path(d) / 'src', Path(d) / 'into'
            src.mkdir()
            into.mkdir(mode=0o700)
            (src / C.RECEIPT).write_text('{}')
            with self.assertRaisesRegex(C.Refused, 'never an input'):
                C.stage(src, into)
            self.assertEqual(sorted(os.listdir(C.stage(src, Path(tempfile.mkdtemp(dir=d)), allow=(C.RECEIPT,)))), [C.RECEIPT])
            (src / C.SIGNATURE).write_bytes(b'sig')
            with self.assertRaisesRegex(C.Refused, 'never an input'):
                C.stage(src, Path(tempfile.mkdtemp(dir=d)), allow=(C.RECEIPT,))


class Scrub(unittest.TestCase):
    """the real scrub gate, with a word list made up here: a file carrying a word is refused, and the refusal never shows
    the word (the workflow's log is public)"""
    def test_the_notes_may_name_the_repository_under_the_name_the_list_gives_them(self) -> None:
        """the private list allows OWNER/NAME file by file: every release's notes name it, in the action's line and in links"""
        with tempfile.TemporaryDirectory() as d:
            words = Path(d) / 'words.json'
            words.write_text(json.dumps({'kinds': {'test': 'zorblaxquent'}, 'scope': [''], 'allow': [
                {'literal': 'zorblaxquent/fruit', 'paths': ['RELEASE-NOTES.md']}]}))
            for notes, title, ok in ((b'uses: zorblaxquent/fruit@v1.2.3\n', 'Fruit 1.2.3', True), (b'by zorblaxquent\n', 'Fruit 1.2.3', False),
                                     (b'notes\n', 'zorblaxquent/fruit 1.2.3', False)):
                work = Path(tempfile.mkdtemp(dir=d))
                with self.subTest(notes=notes, title=title), patch('sys.stdout'):
                    if ok:
                        C.scrub([], notes, title, words, work, 'Owner/other')
                    else:
                        with self.assertRaisesRegex(C.Refused, 'the scrub gate refused release-text.tar'):
                            C.scrub([], notes, title, words, work, 'Owner/other')

    def test_the_gate_refuses_a_word_without_naming_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            words = d / 'words.json'
            words.write_text(json.dumps({'kinds': {'test': 'zorblaxquent'}, 'scope': ['']}))
            clean, dirty, sums = d / 'install-1.2.3.sh', d / 'frostline-sample-paritylab-1.2.3.tar.gz', d / 'SHA256SUMS'
            clean.write_text('#!/bin/sh\necho hello\n')
            sums.write_text('%s  install-1.2.3.sh\n' % ('0' * 64))
            dirty.write_bytes(F.tar_of([F.info('./', kind=tarfile.DIRTYPE), F.info('./README', b'made by zorblaxquent\n')]))
            work = d / 'work'
            work.mkdir()
            with patch('sys.stdout'):
                C.scrub([clean, sums], b'notes\n', 'Frostline 1.2.3 (alpha)', words, work, 'Owner/other')
            (work / 'release-text.tar').unlink()
            with self.assertRaises(C.Refused) as e, patch('sys.stdout'):
                C.scrub([clean, dirty], b'notes\n', 'Frostline 1.2.3 (alpha)', words, work, 'Owner/other')
            self.assertIn(dirty.name, str(e.exception))
            self.assertNotIn('zorblaxquent', str(e.exception))
            (work / 'release-text.tar').unlink()
            with self.assertRaises(C.Refused) as e, patch('sys.stdout'):
                C.scrub([clean], b'zorblaxquent notes\n', 'Frostline 1.2.3 (alpha)', words, work, 'Owner/other')
            self.assertNotIn('zorblaxquent', str(e.exception))


class Signature(unittest.TestCase):
    def test_only_a_signature_of_these_bytes_under_the_key_passes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            key = F.Key(Path(d))
            sums = b'%s  a\n' % (b'0' * 64)
            sig = key.sign(sums)
            work = Path(d) / 'work'
            work.mkdir()
            C.check_signature(sums, sig, work, key.pub)
            with self.assertRaises(C.Refused):
                C.check_signature(sums + b'x', sig, work, key.pub)


if __name__ == '__main__':
    unittest.main()
