"""Host unit tests (ASan/UBSan + mutation checks) for springboard_services_wire.h.

DisplayHost answers com.apple.springboard.backgroundappservices so Settings > Apps lists this device's apps
(SBSCopyDisplayIdentifiers). These pin the measured wire shape and the refusal rules:
1. only a kernel-stamped caller running as this device's user is answered;
2. malformed requests are dropped (no reply data);
3. other ids answer MIG_BAD_ID and nothing else;
4. the list is bounded, and over the bound the answer is an error, never a truncated list.
5. visibility: what SpringBoard shows (no system app without an icon, no wallpaper container), as the Mac twin lists it.
6. the LaunchServices change names are retried at each list request until registered, and never registered twice (#2981).
Each security guard is mutated in a temporary copy of the header; the mutant must compile and the test program must then
fail on a behavioural check (a mutant that does not compile is a harness error, not a kill).
"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
HEADER = HERE.parent / 'springboard_services_wire.h'

PROGRAM = r'''
#include <stdio.h>
#include <string.h>
#include "springboard_services_wire.h"

static int bad;
static void check(const char *name, long got, long want) {
    printf("%s got=%ld want=%ld %s\n", name, got, want, got == want ? "ok" : "MISMATCH");
    if (got != want) bad = 1;
}

/* notifyd not reachable yet for name 0 on its first try (status 9), then reachable; name 1 always reachable */
static unsigned reg_calls[2];
static uint32_t fake_reg(unsigned i, void *ctx) {
    (void)ctx;
    reg_calls[i]++;
    return i == 0 && reg_calls[0] == 1 ? 9u : 0u;
}

int main(void) {
    const uint32_t NEED = 52, ME = 501;
    const uint32_t tok[8]      = {501, 501, 20, 501, 20, 6573, 100001, 42};
    const uint32_t other[8]    = {502, 502, 20, 502, 20, 6573, 100001, 42};
    const uint32_t root_tok[8] = {0, 0, 0, 0, 0, 6573, 100001, 42};
    const uint32_t nopid[8]    = {501, 501, 20, 501, 20, 0, 100001, 42};
    const uint32_t negpid[8]   = {501, 501, 20, 501, 20, 0xffffffffu, 100001, 42};
    const uint32_t zerov[8]    = {501, 501, 20, 501, 20, 6573, 100001, 0};

    check("caller-ok", sbs_caller_ok(tok, NEED, NEED, ME), 1);
    check("neg-caller-other-user", sbs_caller_ok(other, NEED, NEED, ME), 0);
    check("neg-caller-root", sbs_caller_ok(root_tok, NEED, NEED, ME), 0);
    check("neg-caller-no-pid", sbs_caller_ok(nopid, NEED, NEED, ME), 0);
    check("neg-caller-negative-pid", sbs_caller_ok(negpid, NEED, NEED, ME), 0);
    check("neg-caller-zero-version", sbs_caller_ok(zerov, NEED, NEED, ME), 0);
    check("neg-caller-short-trailer", sbs_caller_ok(tok, NEED - 1, NEED, ME), 0);
    check("neg-caller-no-trailer", sbs_caller_ok(NULL, NEED, NEED, ME), 0);
    check("neg-caller-zero-need", sbs_caller_ok(tok, NEED, 0, ME), 0);

    /* the request as received: the client's 0x1513 arrives as PORT_SEND_ONCE (18) remote, local 0 */
    struct sbs_header req = {SBS_PORT_SEND_ONCE, 24, 0x1234, 0, 0, SBS_GET_DISPLAY_IDENTIFIERS};
    check("ids", sbs_classify(&req, 24, 1), SBS_ANSWER_IDS);
    check("neg-ids-caller-refused", sbs_classify(&req, 24, 0), SBS_DROP);
    struct sbs_header r = req; r.size = 28;
    check("neg-ids-with-body", sbs_classify(&r, 28, 1), SBS_DROP);
    r = req; r.size = 20;
    check("neg-short", sbs_classify(&r, 20, 1), SBS_DROP);
    r = req; r.id = 200007; r.size = 20;   /* the short guard alone: any other rule would answer MIG_BAD_ID */
    check("neg-short-other-id", sbs_classify(&r, 20, 1), SBS_DROP);
    check("neg-null", sbs_classify(NULL, 24, 1), SBS_DROP);
    r = req; r.bits |= SBS_BITS_COMPLEX;
    check("neg-complex", sbs_classify(&r, 24, 1), SBS_DROP);
    r = req; r.bits = 17;   /* PORT_SEND: no send-once reply right */
    check("neg-not-send-once", sbs_classify(&r, 24, 1), SBS_DROP);
    r = req; r.remote = 0;
    check("neg-no-reply-port", sbs_classify(&r, 24, 1), SBS_DROP);
    r = req; r.id = 200007;
    check("bad-id", sbs_classify(&r, 24, 1), SBS_ANSWER_BAD_ID);
    check("neg-bad-id-caller-refused", sbs_classify(&r, 24, 0), SBS_DROP);
    r = req; r.id = 200007; r.size = 40;
    check("bad-id-with-body", sbs_classify(&r, 40, 1), SBS_ANSWER_BAD_ID);

    check("payload-ok", sbs_payload_error(300, 9000), 0);
    check("payload-at-bounds", sbs_payload_error(SBS_MAX_IDS, SBS_MAX_PLIST), 0);
    check("neg-payload-too-many", sbs_payload_error(SBS_MAX_IDS + 1, 100), SBS_KERN_RESOURCE_SHORTAGE);
    check("neg-payload-too-big", sbs_payload_error(10, SBS_MAX_PLIST + 1), SBS_KERN_RESOURCE_SHORTAGE);
    check("neg-payload-empty", sbs_payload_error(0, 0), SBS_KERN_FAILURE);

    /* the reply the measured client accepts */
    struct sbs_ids_reply ir; sbs_ids_reply_build(&ir, &req, 0x10000, 777);
    const unsigned char *b = (const unsigned char *)&ir;
    check("reply-id", ir.head.id, 200106);
    check("reply-size", ir.head.size, 56);
    check("reply-complex", (ir.head.bits & SBS_BITS_COMPLEX) != 0, 1);
    check("reply-remote-send-once", ir.head.bits & 0x1f, SBS_PORT_SEND_ONCE);
    check("reply-remote-port", ir.head.remote, 0x1234);
    check("reply-local", ir.head.local, 0);
    check("reply-descriptors", ir.descriptors, 1);
    check("reply-type-byte", b[39], 1);
    check("reply-size-at-40", ir.size, 777);
    check("reply-count-equals-size", ir.count, ir.size);
    check("reply-deallocate", ir.deallocate, 1);
    struct sbs_error_reply er; sbs_error_reply_build(&er, &r, SBS_MIG_BAD_ID);
    check("error-id", er.head.id, 200107);
    check("error-size", er.head.size, 36);
    check("error-not-complex", (er.head.bits & SBS_BITS_COMPLEX) != 0, 0);
    check("error-retcode", er.retcode, -303);
    r = req; r.id = 0x7fffffff;   /* any guest id: the reply id wraps without signed overflow (UBSan aborts on one) */
    sbs_error_reply_build(&er, &r, SBS_MIG_BAD_ID);
    check("error-id-wraps", er.head.id, (int32_t)(0x7fffffffu + 100u));

    struct sbs_seen seen = {{0}, 0};
    check("seen-first", sbs_first_seen(&seen, 5), 1);
    check("seen-again", sbs_first_seen(&seen, 5), 0);
    for (int i = 0; i < 100; i++) sbs_first_seen(&seen, 1000 + i);
    check("seen-bounded", seen.n, SBS_SEEN_MAX);
    check("seen-full-no-overflow", sbs_first_seen(&seen, 99999), 0);

    /* visibility: the shapes measured on the Mac twin and in the runtime (12-14) */
    struct sbs_app_facts fitness = {.system = 1, .primary_icon = 1, .extensions = 3};
    struct sbs_app_facts contacts = {.system = 1, .primary_icon = 1};
    struct sbs_app_facts emoji = {.system = 1, .extensions = 1, .poster_extensions = 1};            /* no icon, one provider */
    struct sbs_app_facts weather = {.system = 1, .primary_icon = 1, .extensions = 1, .poster_extensions = 1};
    struct sbs_app_facts webapp = {.system = 1};
    struct sbs_app_facts fixture = {.user = 1};                                                     /* an app under test without an icon */
    struct sbs_app_facts mixed = {.system = 1, .primary_icon = 1, .extensions = 3, .poster_extensions = 1};
    check("vis-shown-with-extensions", sbs_visibility(&fitness), SBS_SHOWN);
    check("vis-shown-no-extensions", sbs_visibility(&contacts), SBS_SHOWN);
    check("vis-poster-no-icon", sbs_visibility(&emoji), SBS_SYSTEM_NO_ICON);
    check("vis-poster-with-icon", sbs_visibility(&weather), SBS_WALLPAPER_ONLY);
    check("vis-system-no-icon", sbs_visibility(&webapp), SBS_SYSTEM_NO_ICON);
    check("vis-user-no-icon-shown", sbs_visibility(&fixture), SBS_SHOWN);
    check("vis-one-provider-among-others-shown", sbs_visibility(&mixed), SBS_SHOWN);
    struct sbs_app_facts f = fitness; f.system = 0;
    check("vis-other-type", sbs_visibility(&f), SBS_NOT_APP);
    check("vis-null", sbs_visibility(NULL), SBS_NOT_APP);
    f = fitness; f.hidden_tag = 1;
    check("vis-tag-hidden", sbs_visibility(&f), SBS_TAG_HIDDEN);
    f = fitness; f.launch_prohibited = 1;
    check("vis-prohibited", sbs_visibility(&f), SBS_PROHIBITED);
    f = fitness; f.default_invisible = 1;
    check("vis-default-invisible", sbs_visibility(&f), SBS_DEFAULT_INVISIBLE);

    /* #2981: the change names are registered at the list request; a failed name is tried at the next one, a registered one never again */
    unsigned done = sbs_register_pending(0, fake_reg, NULL);
    check("notify-first-request", done, 2);
    check("notify-first-calls", reg_calls[0] * 10 + reg_calls[1], 11);
    done = sbs_register_pending(done, fake_reg, NULL);
    check("notify-retry-registers", done, 3);
    check("notify-retry-calls", reg_calls[0] * 10 + reg_calls[1], 21);
    done = sbs_register_pending(done, fake_reg, NULL);
    check("notify-registered-not-again", reg_calls[0] * 10 + reg_calls[1], 21);
    check("notify-no-registrar", sbs_register_pending(1, NULL, NULL), 1);
    return bad;
}
'''


def _build_and_run(include_dir: Path, work_dir: Path):
    src = work_dir / 'sbs_wire.c'
    exe = work_dir / 'sbs_wire'
    src.write_text(PROGRAM)
    build = subprocess.run(
        ['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-g',
         '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
         '-I', str(include_dir), str(src), '-o', str(exe)],
        capture_output=True, text=True,
    )
    if build.returncode != 0:
        raise AssertionError(f'compile failed:\n{build.stderr}')
    return subprocess.run([str(exe)], capture_output=True, text=True, timeout=30,
                          env={'ASAN_OPTIONS': 'detect_leaks=1', 'PATH': '/usr/bin:/bin'})


@unittest.skipUnless(shutil.which('cc'), 'no host cc')
class SpringBoardServicesWire(unittest.TestCase):
    def test_wire_and_refusals(self):
        with tempfile.TemporaryDirectory(prefix='sbs-wire-') as d:
            run = _build_and_run(HERE.parent, Path(d))
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertNotIn('MISMATCH', run.stdout)
            self.assertIn('neg-caller-other-user', run.stdout)

    def test_mutations_break_guards(self):
        text = HEADER.read_text()
        mutations = [
            ('trailer size', 'trailer_size < need', '(0 && trailer_size < need)'),
            ('pid', 'if ((int32_t)audit[5] <= 0) return 0;', ''),
            ('audit version', 'if (!audit[7]) return 0;', ''),
            ('euid', 'if (audit[1] != self_euid) return 0;', 'if (audit[1] != self_euid && 0) return 0;'),
            ('short', 'if (!h || received < sizeof *h) return SBS_DROP;', 'if (!h) return SBS_DROP;'),
            ('complex', 'if (h->bits & SBS_BITS_COMPLEX) return SBS_DROP;', ''),
            ('send-once', '(h->bits & 0x1fu) != SBS_PORT_SEND_ONCE ||', ''),
            ('caller', 'if (!caller_ok) return SBS_DROP;', 'if (!caller_ok && 0) return SBS_DROP;'),
            ('body', 'received == sizeof *h ? SBS_ANSWER_IDS : SBS_DROP', 'SBS_ANSWER_IDS'),
            ('count bound', 'count > SBS_MAX_IDS ||', '(count > SBS_MAX_IDS && 0) ||'),
            ('byte bound', '|| bytes > SBS_MAX_PLIST', ''),
            ('seen bound', 'if (s->n >= SBS_SEEN_MAX) return 0;', ''),
            ('icon rule system only', 'if (a->system && !a->primary_icon)', 'if (!a->primary_icon)'),
            ('icon rule', 'if (a->system && !a->primary_icon) return SBS_SYSTEM_NO_ICON;', ''),
            ('wallpaper all', 'a->poster_extensions == a->extensions', 'a->poster_extensions'),
            ('wallpaper needs one', 'if (a->extensions && a->poster_extensions', 'if (a->poster_extensions'),
            ('notify once', '!(done & (1u << i)) && ', ''),
            ('notify success only', 'reg(i, ctx) == 0', 'reg(i, ctx) <= 9'),
        ]
        for label, old, new in mutations:
            with self.subTest(mutation=label):
                self.assertIn(old, text)
                with tempfile.TemporaryDirectory(prefix='sbs-mut-') as d:
                    (Path(d) / HEADER.name).write_text(text.replace(old, new, 1))
                    run = _build_and_run(Path(d), Path(d))   # raises (fails the test) when the mutant does not compile
                    self.assertNotEqual(run.returncode, 0, f'mutation {label} unexpectedly passed:\n{run.stdout}')


if __name__ == '__main__':
    unittest.main()
