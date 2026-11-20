"""canon/darling/normalize_headers.py: one project identity per patch, and the proof that no diff byte moved.

Synthetic patches only, plus a read-only dry run over the real series when it is in the tree (nothing is written there)."""
import hashlib
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
TOOL = REPO / 'canon/darling/normalize_headers.py'
spec = importlib.util.spec_from_file_location('normalize_headers', TOOL)
NH = importlib.util.module_from_spec(spec)
spec.loader.exec_module(NH)

ID = NH.IDENTITY_NAME + ' <' + NH.IDENTITY_ADDRESS + '>'
DIFF = (b'diff --git a/x.c b/x.c\nindex 1111111..2222222 100644\n--- a/x.c\n+++ b/x.c\n@@ -1,2 +1,2 @@\n a\n-b\n+c\n'
        b'From: kept@in.the.diff.test\nCo-Authored-By: Kept <kept@in.the.diff.test>\n')


def patch(commit=b'0123456789abcdef0123456789abcdef01234567', author=b'From: lane-name <lane@lab.invalid>', trailers=(b'Co-Authored-By: Agent <noreply@agent.test>',),
          body=b'What: a thing.\n\nWhy: because.\n', extra_headers=()):
    lines = [b'From ' + commit + b' Mon Sep 17 00:00:00 2001', author] + list(extra_headers) + [
        b'Date: Wed, 4 Nov 2026 21:21:53 +0000', b'Subject: [PATCH] D01: a thing', b'']
    lines += body.rstrip(b'\n').split(b'\n') + [b'']
    lines += list(trailers)
    lines += [b'---', b' x.c | 2 +-', b' 1 file changed, 1 insertion(+), 1 deletion(-)', b'']
    return b'\n'.join(lines) + b'\n' + DIFF


class Normalize(unittest.TestCase):
    def test_the_three_edits_and_nothing_else(self):
        old = patch()
        new, st = NH.normalize(old)
        old_l, new_l = old.split(b'\n'), new.split(b'\n')
        self.assertEqual(new_l[0], b'From ' + b'0' * 40 + b' Mon Sep 17 00:00:00 2001')
        self.assertEqual(new_l[1], b'From: ' + ID.encode())
        self.assertNotIn(b'Co-Authored-By: Agent', new[:new.index(b'diff --git')])
        removed = [l for l in old_l if l not in new_l]
        self.assertEqual(sorted(removed), sorted([old_l[0], old_l[1], b'Co-Authored-By: Agent <noreply@agent.test>']))
        self.assertEqual(NH.tail_sha256(old), NH.tail_sha256(new))
        self.assertEqual((st['commit_id_zeroed'], st['from_rewritten'], st['coauthor_trailers_removed']), (1, 1, 1))
        # Date, Subject, the message text, the separator and the diffstat are as they were
        for keep in (b'Date: Wed, 4 Nov 2026 21:21:53 +0000', b'Subject: [PATCH] D01: a thing', b'What: a thing.', b'Why: because.', b'---',
                     b' x.c | 2 +-', b' 1 file changed, 1 insertion(+), 1 deletion(-)'):
            self.assertIn(keep, new_l)

    def test_lines_that_look_like_headers_or_trailers_inside_the_diff_are_never_touched(self):
        new, _ = NH.normalize(patch())
        self.assertTrue(new.endswith(DIFF))

    def test_the_two_internal_host_style_headers_are_the_same_rewrite(self):
        folded = patch(author=b'From: =?UTF-8?q?Ubuntu?=\n <ubuntu' + b'@vm-1.abc.cx.internal.cloudapp.net>')   # joined: the host-shaped name is not in the tree
        new, st = NH.normalize(folded)
        self.assertNotIn(b'cloudapp', new[:new.index(b'diff --git')])
        self.assertEqual(st['from_continuation_dropped'], 1)
        self.assertEqual(NH.tail_sha256(folded), NH.tail_sha256(new))
        self.assertEqual(new.split(b'\n')[1], b'From: ' + ID.encode())
        self.assertEqual(new.split(b'\n')[2], b'Date: Wed, 4 Nov 2026 21:21:53 +0000')

    def test_the_agent_trailer_switch_keeps_them_and_a_zero_id_is_left_alone(self):
        old = patch(commit=b'0' * 40)
        new, st = NH.normalize(old, keep_coauthors=True)
        self.assertIn(b'Co-Authored-By: Agent <noreply@agent.test>', new[:new.index(b'diff --git')])
        self.assertNotIn('commit_id_zeroed', st)
        self.assertNotIn('coauthor_trailers_removed', st)
        self.assertEqual(NH.tail_sha256(old), NH.tail_sha256(new))
        self.assertEqual(NH.normalize(old, keep_coauthors=True)[0].split(b'\n')[0], old.split(b'\n')[0])

    def test_case_variants_of_the_trailer_and_a_changed_identity(self):
        new, st = NH.normalize(patch(trailers=(b'co-authored-by: A <a@x.test>', b'Co-authored-by: B <b@x.test>', b'Signed-off-by: C <c@x.test>')),
                               identity_name='Project', identity_address='p@example.invalid')
        head = new[:new.index(b'diff --git')]
        self.assertEqual(st['coauthor_trailers_removed'], 2)
        self.assertIn(b'Signed-off-by: C', head)          # only the agent trailer is the tool's business
        self.assertIn(b'From: Project <p@example.invalid>', head)

    def test_a_patch_with_no_from_header_gets_one_and_a_from_in_the_body_is_not_a_header(self):
        raw = (b'From ' + b'0' * 40 + b' Mon Sep 17 00:00:00 2001\nDate: Wed, 4 Nov 2026 21:21:53 +0000\nSubject: [PATCH] x\n\n'
               b'From: quoted@in.the.body.test\n\n---\n x.c | 1 +\n\n') + DIFF
        new, st = NH.normalize(raw)
        lines = new.split(b'\n')
        self.assertEqual(lines[1], b'From: ' + ID.encode())
        self.assertIn(b'From: quoted@in.the.body.test', lines)   # the body line stays
        self.assertEqual(st['from_added'], 1)
        self.assertEqual(NH.tail_sha256(raw), NH.tail_sha256(new))

    def test_a_pasted_log_before_the_mbox_line_is_kept_and_counted_unless_dropped(self):
        pre = b'e3b89e5 a subject of the private tree\n6988cc2 another subject\n'
        raw = pre + patch(commit=b'e3b89e50be8d362957156497c9eb0f6ddad9b070')
        kept, st = NH.normalize(raw)
        self.assertTrue(kept.startswith(pre + b'From ' + b'0' * 40))
        self.assertEqual(st['preamble_lines'], 2)
        self.assertIn(b'From: ' + ID.encode(), kept)
        dropped, st2 = NH.normalize(raw, drop_preamble=True)
        self.assertTrue(dropped.startswith(b'From ' + b'0' * 40))
        self.assertNotIn(b'e3b89e5 ', dropped)
        self.assertEqual(NH.tail_sha256(raw), NH.tail_sha256(kept))
        self.assertEqual(NH.tail_sha256(raw), NH.tail_sha256(dropped))

    def test_idempotent(self):
        once, _ = NH.normalize(patch())
        twice, st = NH.normalize(once)
        self.assertEqual(once, twice)
        self.assertEqual(st['from_rewritten'], 0)

    def test_what_is_not_a_patch_is_refused(self):
        for raw in (b'', b'no diff here\n', b'diff --git a/x b/x\n'):
            with self.assertRaises(NH.NotAPatch):
                NH.normalize(raw)


class Runs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='nh-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.series = self.root / 'series'
        self.series.mkdir()
        for i in range(3):
            (self.series / ('000%d-D0%d-x.patch' % (i, i))).write_bytes(patch(commit=bytes('%040x' % (i + 1), 'ascii')))
        self.before = {p.name: p.read_bytes() for p in self.series.glob('*.patch')}

    def go(self, *args):
        buf = io.StringIO()
        import contextlib
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = NH.main([str(self.series)] + list(args))
        return rc, buf.getvalue()

    def test_dry_run_is_the_default_and_writes_nothing_but_prints_the_table(self):
        rc, out = self.go()
        self.assertEqual(rc, 0)
        self.assertEqual({p.name: p.read_bytes() for p in self.series.glob('*.patch')}, self.before)
        self.assertIn('PROOF: 3 patches, diff part identical in 3, changed in 0', out)
        self.assertEqual(out.count(' yes'), 3)
        self.assertIn('FILES: 3 would change', out)
        for name, raw in self.before.items():
            self.assertIn(hashlib.sha256(raw[raw.index(b'diff --git'):]).hexdigest()[:12], out)

    def test_write_changes_files_in_place_and_the_proof_holds_after(self):
        rc, _ = self.go('--write')
        self.assertEqual(rc, 0)
        for p in self.series.glob('*.patch'):
            data = p.read_bytes()
            self.assertEqual(NH.tail_sha256(data), NH.tail_sha256(self.before[p.name]))
            self.assertIn(b'From: ' + ID.encode(), data)
            self.assertNotIn(b'Co-Authored-By: Agent', data[:data.index(b'diff --git')])
        rc, out = self.go()
        self.assertIn('FILES: 0 would change, 3 already normalised', out)

    def test_out_writes_copies_and_leaves_the_sources(self):
        out_dir = self.root / 'copies'
        rc, _ = self.go('--out', str(out_dir))
        self.assertEqual(rc, 0)
        self.assertEqual({p.name: p.read_bytes() for p in self.series.glob('*.patch')}, self.before)
        self.assertEqual(sorted(p.name for p in out_dir.glob('*.patch')), sorted(self.before))

    def test_a_failed_proof_writes_nothing_and_exits_1(self):
        real = NH.normalize

        def broken(data, *a, **k):
            new, st = real(data, *a, **k)
            return new[:-1] + b'X', st                      # a byte of the diff part moves
        NH.normalize = broken
        self.addCleanup(setattr, NH, 'normalize', real)
        rc, out = self.go('--write')
        self.assertEqual(rc, 1)
        self.assertIn('NOTHING WRITTEN', out)
        self.assertEqual({p.name: p.read_bytes() for p in self.series.glob('*.patch')}, self.before)

    def test_an_unreadable_patch_is_exit_1_and_nothing_written(self):
        (self.series / '9999-bad.patch').write_bytes(b'not a patch\n')
        rc, out = self.go('--write')
        self.assertEqual(rc, 1)
        self.assertEqual({p.name: p.read_bytes() for p in self.series.glob('0*.patch')}, self.before)

    def test_bad_arguments_exit_2(self):
        self.assertEqual(self.go('--identity-name', 'a <b>')[0], 2)
        empty = self.root / 'empty'
        empty.mkdir()
        import contextlib
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(NH.main([str(empty)]), 2)

    def test_words_report_counts_per_kind_and_never_text(self):
        words = self.root / 'w.json'
        words.write_text('{"kinds": {"thing": "a thing"}}')
        (self.series / '0000-D00-x.patch').write_bytes(patch(body=b'What: a thing about a thing.\n'))
        rc, out = self.go('--words', str(words))
        self.assertIn('REMAINING in the message parts after the rewrite, by scrub kind: thing', out)
        self.assertNotIn('about a thing', out)


@unittest.skipUnless((REPO / 'canon/darling/series').is_dir(), 'the series is not in this tree')
class RealSeries(unittest.TestCase):
    """Read-only: the tool is run on the real series in memory and on a copy; the series files are not touched."""
    def test_every_diff_part_is_identical_after_and_every_header_is_one_identity(self):
        files = sorted((REPO / 'canon/darling/series').glob('*.patch'))
        self.assertTrue(files)
        for p in files:
            old = p.read_bytes()
            new, _ = NH.normalize(old)
            self.assertEqual(NH.tail_sha256(old), NH.tail_sha256(new), p.name)
            head = new[:new.index(b'diff --git')]
            self.assertEqual(sum(1 for l in head.split(b'\n') if l.startswith(b'From: ')), 1, p.name)
            self.assertIn(b'From: ' + ID.encode(), head, p.name)
            self.assertIsNone(__import__('re').search(rb'(?im)^co-authored-by:', head), p.name)
            mbox = [l for l in head.split(b'\n') if NH.FROM_LINE.match(l)]
            self.assertEqual(len(mbox), 1, p.name)
            self.assertTrue(mbox[0].startswith(b'From ' + b'0' * 40), p.name)    # no commit id of the private tree
            self.assertNotIn(b'cloudapp', head)
        out = io.StringIO()
        ok, rep = NH.run(files, NH.IDENTITY_NAME, NH.IDENTITY_ADDRESS, False, quiet=True, stream=out)
        self.assertTrue(ok)
        self.assertEqual((rep['patches'], rep['proof_same']), (len(files), len(files)))


@unittest.skipUnless(subprocess.run(['git', '--version'], capture_output=True).returncode == 0, 'git is missing')
class ExportSplit(unittest.TestCase):
    def test_a_regeneration_comes_out_normalised(self):
        with tempfile.TemporaryDirectory(prefix='nh-split-') as d:
            t = Path(d) / 'tree'
            t.mkdir()
            env = dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_SYSTEM='/dev/null', GIT_AUTHOR_NAME='lane-name',
                       GIT_AUTHOR_EMAIL='lane@lab.invalid', GIT_COMMITTER_NAME='lane-name', GIT_COMMITTER_EMAIL='lane@lab.invalid')
            g = lambda *a: subprocess.run(['git', '-C', str(t)] + list(a), env=env, capture_output=True, check=True)
            g('init', '-q', '-b', 'main')
            (t / 'f.txt').write_text('1\n')
            g('add', '-A')
            g('commit', '-q', '-m', 'base')
            g('tag', 'base')
            (t / 'f.txt').write_text('2\n')
            g('add', '-A')
            g('commit', '-q', '-m', 'D01: change\n\nWhat: x.\n\nCo-Authored-By: Agent <noreply@agent.test>')
            out = Path(d) / 'out'
            out.mkdir()
            r = subprocess.run(['bash', str(REPO / 'canon/darling/export_split.sh'), str(t), str(out)], capture_output=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr.decode())
            files = list((out / 'raw').glob('*.patch'))
            self.assertEqual(len(files), 1)
            data = files[0].read_bytes()
            head = data[:data.index(b'diff --git')]
            self.assertIn(b'From: ' + ID.encode(), head)
            self.assertNotIn(b'lane-name', head)
            self.assertNotIn(b'Co-Authored-By', head)
            self.assertIn(b'+2', data[data.index(b'diff --git'):])


if __name__ == '__main__':
    unittest.main()
