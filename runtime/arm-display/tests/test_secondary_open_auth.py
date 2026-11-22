"""Host unit tests (with ASan/UBSan + mutation checks) for secondary_open_auth.h.

Verifies that com.apple.frontboard.open on the view-service UIS domain:
1. Positive: admits an authenticated foreground XCTest target job (uitarget)
   with an exact kernel bootstrap audit match, and allows it to open hosted
   view services (vs_safariviewservice).
2. Negative: refuses view services (vs_*), extensions (vs_x_*), unauthenticated
   child subprocesses, non-foreground secondary UI apps, exited jobs, spoofed or
   zero-version audit tokens, the primary owned child shortcut, and non-XCTest
   runs with ENOTSUP; and refuses non-view-service target tags (e.g. uitarget)
   in view_services_only mode.
3. Review of #1137: the foreground LEASE (a registered target instance: pid, launcher instance, full audit token, committed only
   after the scene was configured) is the authority, checked at every request: an uncommitted or failed grant, a recycled pid or
   a new instance of the job, a replaced foreground target and a stale audit are all refused; and a restricted open resolves the
   job by its registered kind (not the label prefix alone).
4. Mutation check: mutating each security guard in a temporary copy of
   secondary_open_auth.h causes the test binary to fail, proving the negative
   tests catch authorization regressions.
"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
HEADER = HERE.parent / 'secondary_open_auth.h'

PROGRAM = r'''
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "secondary_open_auth.h"

static int check(const char *name, int got, int want) {
    int ok = (got == want);
    printf("%s got=%d want=%d %s\n", name, got, want, ok ? "ok" : "MISMATCH");
    return ok ? 0 : 1;
}

/* a committed lease for `tok`'s job at launcher instance `inst` */
static struct fl_open_lease granted(const uint32_t *tok, unsigned long long inst) {
    struct fl_open_lease l;
    fl_lease_begin(&l, (long)tok[5], inst, tok);
    fl_lease_commit(&l, inst);
    return l;
}

int main(void) {
    const uint32_t target_tok[8] = {501, 501, 20, 501, 20, 6573, 100001, 42};
    const uint32_t vs_tok[8]     = {501, 501, 20, 501, 20, 8906, 100001, 43};
    const uint32_t child_tok[8]  = {501, 501, 20, 501, 20, 6999, 100001, 44};
    const uint32_t bg_tok[8]     = {501, 501, 20, 501, 20, 7100, 100001, 45};
    const uint32_t runner_tok[8] = {501, 501, 20, 501, 20, 6121, 100001, 41};
    const uint32_t spoof_tok[8]  = {501, 501, 20, 501, 20, 6573, 100001, 99};
    const uint32_t zerov_tok[8]  = {501, 501, 20, 501, 20, 6573, 100001, 0};
    const unsigned long long INST = 7;   /* the launcher instance of the target now */

    int bad = 0;
    struct fl_open_lease lease = granted(target_tok, INST);

    /* Positive: the committed lease holder, still the running instance, with its granted audit token. */
    bad |= check("pos-xctest-target",
        fl_authorize_secondary_open(1, target_tok, 6121, &lease, INST, 1, 0, 1, target_tok), 0);
    bad |= check("pos-tag-safari-vs", fl_open_target_tag_allowed("vs_safariviewservice", 1), 1);
    bad |= check("pos-tag-daemon-uitarget", fl_open_target_tag_allowed("uitarget", 0), 1);

    /* Negative: view service (vs_safariviewservice) is STILL refused with ENOTSUP. */
    bad |= check("neg-view-service",
        fl_authorize_secondary_open(1, vs_tok, 6121, &lease, INST, 1, 1, 0, NULL), ENOTSUP);
    struct fl_open_lease vs_lease = granted(vs_tok, 9);
    bad |= check("neg-view-service-strict",
        fl_authorize_secondary_open(1, vs_tok, 6121, &vs_lease, 9, 1, 1, 1, vs_tok), ENOTSUP);

    /* Negative: unauthenticated child process (not a UI app job). */
    bad |= check("neg-unauth-child",
        fl_authorize_secondary_open(1, child_tok, 6121, &lease, INST, 0, 0, 0, NULL), ENOTSUP);
    /* Negative: exited/reaped target (is_ui_app == 0 even if the lease is stale). */
    bad |= check("neg-exited-target",
        fl_authorize_secondary_open(1, target_tok, 6121, &lease, INST, 0, 0, 1, target_tok), ENOTSUP);

    /* Negative: backgrounded / non-foreground secondary UI app (the lease names someone else). */
    bad |= check("neg-background-ui-app",
        fl_authorize_secondary_open(1, bg_tok, 6121, &lease, INST, 1, 0, 1, bg_tok), ENOTSUP);

    /* Negative: spoofed / mutated audit token (same pid, different audit word). */
    bad |= check("neg-spoofed-audit",
        fl_authorize_secondary_open(1, spoof_tok, 6121, &lease, INST, 1, 0, 1, target_tok), ENOTSUP);
    /* the lease matches the token but the kernel-captured bootstrap audit differs */
    bad |= check("neg-captured-audit-differs",
        fl_authorize_secondary_open(1, target_tok, 6121, &lease, INST, 1, 0, 1, spoof_tok), ENOTSUP);
    bad |= check("neg-spoofed-audit-vs-lease",
        fl_authorize_secondary_open(1, spoof_tok, 6121, &lease, INST, 1, 0, 1, spoof_tok), ENOTSUP);

    /* Negative: zero audit version word (val[7] == 0). */
    bad |= check("neg-zero-audit-version",
        fl_authorize_secondary_open(1, zerov_tok, 6121, &lease, INST, 1, 0, 1, zerov_tok), ENOTSUP);

    /* Negative: primary owned child (XCTest runner) reaching secondary domain. */
    struct fl_open_lease runner_lease = granted(runner_tok, 3);
    bad |= check("neg-primary-child",
        fl_authorize_secondary_open(1, runner_tok, 6121, &runner_lease, 3, 1, 0, 1, runner_tok), ENOTSUP);

    /* Negative: scene_experiment disabled (non-XCTest run). */
    bad |= check("neg-scene-experiment-off",
        fl_authorize_secondary_open(0, target_tok, 6121, &lease, INST, 1, 0, 1, target_tok), ENOTSUP);

    /* Negative: missing audit capture or NULL pointers. */
    bad |= check("neg-missing-capture",
        fl_authorize_secondary_open(1, target_tok, 6121, &lease, INST, 1, 0, 0, target_tok), ENOTSUP);
    bad |= check("neg-null-token",
        fl_authorize_secondary_open(1, NULL, 6121, &lease, INST, 1, 0, 1, target_tok), ENOTSUP);
    bad |= check("neg-null-lease",
        fl_authorize_secondary_open(1, target_tok, 6121, NULL, INST, 1, 0, 1, target_tok), ENOTSUP);

    /* Review of #1137 (blocker 2): the lease is the authority. */
    struct fl_open_lease pending;   /* the scene grant started, the scene is not configured yet (or failed) */
    fl_lease_begin(&pending, 6573, INST, target_tok);
    bad |= check("neg-uncommitted-lease",
        fl_authorize_secondary_open(1, target_tok, 6121, &pending, INST, 1, 0, 1, target_tok), ENOTSUP);
    struct fl_open_lease failed = pending;
    fl_lease_clear(&failed);   /* a failed scene clears it */
    bad |= check("neg-failed-scene-lease",
        fl_authorize_secondary_open(1, target_tok, 6121, &failed, INST, 1, 0, 1, target_tok), ENOTSUP);
    /* the target exited and its pid was recycled by another process: the same pid is not the same instance */
    bad |= check("neg-recycled-pid-new-instance",
        fl_authorize_secondary_open(1, target_tok, 6121, &lease, INST + 1, 1, 0, 1, target_tok), ENOTSUP);
    /* the target exited and nothing runs under that pid */
    bad |= check("neg-no-live-instance",
        fl_authorize_secondary_open(1, target_tok, 6121, &lease, 0, 1, 0, 1, target_tok), ENOTSUP);
    /* the foreground moved to another target: a new grant replaced the lease, the old target has no authority left */
    const uint32_t second_tok[8] = {501, 501, 20, 501, 20, 6800, 100001, 46};
    struct fl_open_lease replaced = granted(second_tok, 8);
    bad |= check("neg-replaced-old-target",
        fl_authorize_secondary_open(1, target_tok, 6121, &replaced, INST, 1, 0, 1, target_tok), ENOTSUP);
    bad |= check("pos-replaced-new-target",
        fl_authorize_secondary_open(1, second_tok, 6121, &replaced, 8, 1, 0, 1, second_tok), 0);
    /* lease transitions */
    struct fl_open_lease l;
    bad |= check("lease-begin-not-live", fl_lease_begin(&l, 6573, 0, target_tok), EACCES);
    bad |= check("lease-begin-zero-version", fl_lease_begin(&l, 6573, INST, zerov_tok), EACCES);
    fl_lease_begin(&l, 6573, INST, target_tok);
    bad |= check("lease-commit-instance-changed", fl_lease_commit(&l, INST + 1), EACCES);
    bad |= check("lease-cleared-after-failed-commit", l.pid == 0 && !l.committed, 1);
    fl_lease_begin(&l, 6573, INST, target_tok);
    bad |= check("lease-commit-ok", fl_lease_commit(&l, INST), 0);
    bad |= check("lease-double-commit", fl_lease_commit(&l, INST), EACCES);

    /* Negative: target-tag scoping for secondary open (view_services_only=1). */
    bad |= check("neg-tag-uitarget", fl_open_target_tag_allowed("uitarget", 1), 0);
    bad |= check("neg-tag-bare-vs", fl_open_target_tag_allowed("vs_", 1), 0);
    bad |= check("neg-tag-empty", fl_open_target_tag_allowed("", 1), 0);
    bad |= check("neg-tag-null", fl_open_target_tag_allowed(NULL, 1), 0);
    bad |= check("neg-tag-daemon", fl_open_target_tag_allowed("lsd", 1), 0);

    /* Review of #1137 (should-fix 3): the job kind decides, not the label prefix alone. */
    bad |= check("kind-view-service", fl_job_is_view_service_kind("vs_safariviewservice", 0, 0), 1);
    bad |= check("kind-extension-prefix", fl_job_is_view_service_kind("vs_x_documentpicker", 0, 0), 0);
    bad |= check("kind-extension-flag", fl_job_is_view_service_kind("vs_something", 1, 0), 0);
    bad |= check("kind-top-level-app-with-vs-label", fl_job_is_view_service_kind("vs_trap", 0, 1), 0);
    bad |= check("kind-uitarget", fl_job_is_view_service_kind("uitarget", 0, 1), 0);
    bad |= check("kind-bare-vs", fl_job_is_view_service_kind("vs_", 0, 0), 0);
    bad |= check("kind-null", fl_job_is_view_service_kind(NULL, 0, 0), 0);

    return bad;
}
'''


def _build_and_run(include_dir: Path, work_dir: Path):
    src = work_dir / 'test_secondary_open_auth.c'
    exe = work_dir / 'test_secondary_open_auth'
    src.write_text(PROGRAM)
    build = subprocess.run(
        ['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-g',
         '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
         '-I', str(include_dir), str(src), '-o', str(exe)],
        capture_output=True, text=True,
    )
    if build.returncode != 0:
        raise AssertionError(f'compile failed:\n{build.stderr}')
    return subprocess.run(
        [str(exe)], capture_output=True, text=True, timeout=30,
        env={'ASAN_OPTIONS': 'detect_leaks=1', 'PATH': '/usr/bin:/bin'},
    )


class SecondaryOpenAuthTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_positive_and_negative_authorization(self):
        with tempfile.TemporaryDirectory(prefix='sec-open-auth-') as d:
            run = _build_and_run(HERE.parent, Path(d))
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            lines = dict(line.split(' ', 1) for line in run.stdout.splitlines())
            self.assertIn('pos-xctest-target', lines)
            self.assertIn('neg-view-service', lines)
            self.assertIn('neg-unauth-child', lines)
            self.assertIn('neg-tag-uitarget', lines)
            self.assertIn('neg-recycled-pid-new-instance', lines)
            self.assertIn('neg-uncommitted-lease', lines)
            self.assertIn('kind-extension-prefix', lines)
            self.assertTrue(all(v.endswith(' ok') for v in lines.values()), run.stdout)

    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_mutations_break_negative_guards(self):
        """Mutating each authorization guard must fail the test binary."""
        original = HEADER.read_text()
        mutations = [
            ('drop-view-service-guard',
             'if (!is_ui_app || is_view_service) return ENOTSUP;',
             '(void)is_view_service; if (!is_ui_app) return ENOTSUP;'),
            ('drop-lease-committed-guard',
             'if (!lease || !lease->committed || lease->pid <= 0 || lease->pid != pid) return ENOTSUP;',
             'if (!lease || lease->pid <= 0 || lease->pid != pid) return ENOTSUP;'),
            ('drop-instance-guard',
             'if (!live_instance || live_instance != lease->instance) return ENOTSUP;',
             '(void)live_instance;'),
            ('drop-lease-audit-memcmp',
             'if (memcmp(lease->audit, token_words, 8 * sizeof(uint32_t)) != 0) return ENOTSUP;',
             'if (lease->audit[5] != token_words[5]) return ENOTSUP;'),
            ('drop-audit-memcmp',
             'if (memcmp(captured_audit_words, token_words, 8 * sizeof(uint32_t)) != 0) return ENOTSUP;',
             'if (captured_audit_words[5] != token_words[5]) return ENOTSUP;'),
            ('drop-primary-child-guard',
             'if (actual_child_pid > 0 && pid == actual_child_pid) return ENOTSUP;',
             '(void)actual_child_pid;'),
            ('drop-commit-instance-check',
             'if (l->pid <= 0 || !l->instance || l->committed || live_instance != l->instance) { fl_lease_clear(l); return EACCES; }',
             'if (l->pid <= 0 || !l->instance || l->committed || live_instance == 0xdeadULL) { fl_lease_clear(l); return EACCES; }'),
            ('drop-vs-prefix-scope',
             'if (view_services_only) return strncmp(tag, "vs_", 3) == 0 && tag[3] != \'\\0\';',
             'if (view_services_only) return 1;'),
            ('drop-extension-kind-guard',
             'return strncmp(tag, "vs_x_", 5) != 0;',
             'return 1;'),
            ('drop-top-level-kind-guard',
             'if (!tag || is_extension || is_top_level_app) return 0;',
             'if (!tag || is_extension || (is_top_level_app && 0)) return 0;'),
        ]
        for label, old, new in mutations:
            with self.subTest(mutation=label):
                self.assertIn(old, original, f'target snippet missing for {label}')
                with tempfile.TemporaryDirectory(prefix=f'sec-open-mut-{label}-') as d:
                    td = Path(d)
                    (td / 'secondary_open_auth.h').write_text(original.replace(old, new, 1))
                    run = _build_and_run(td, td)
                    self.assertNotEqual(
                        run.returncode, 0,
                        f'mutation {label} unexpectedly passed:\n{run.stdout}',
                    )


if __name__ == '__main__':
    unittest.main()
