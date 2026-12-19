"""Host unit tests (with ASan/UBSan + mutation checks) for keyboard_arbiter_frame.h.

1. 26.5 is unchanged: every message without a BoardServices key routes PLAIN and is forwarded as the same event with the
   same flags, whatever else it holds (10,000 generated messages), and a connection that started plain stays plain.
2. 27.2's measured sequence (activate, connect, wrapped calls) routes CONTROL, CONTROL, WRAPPED; WRAPPED forwards the inner
   message with the inner "f" as the flags. A root of exactly FL_KB_FRAME_ROOT_MAX bytes is accepted.
3. Fail closed: every malformed, out-of-order, mixed, nested or oversized frame routes REFUSE and forwards nothing.
4. Mutation check: weakening each guard in a copy of the header makes the test binary fail.
5. keyboard_arbiter.m forwards exactly what the route returns, through one call of the original decode.
6. Guest-chosen names reach the log escaped (fl_kb_escape), and the reader looks keys up by the pinned names only.
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
HEADER = HERE.parent / 'keyboard_arbiter_frame.h'
ARBITER = HERE.parent / 'keyboard_arbiter.m'

PROGRAM = r'''
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "keyboard_arbiter_frame.h"

static int bad;
static void check(const char *name, int ok) {
    printf("%s %s\n", name, ok ? "ok" : "MISMATCH");
    if (!ok) bad = 1;
}

static const int OUTER, INNER;   /* stand-ins for the xpc objects: only their addresses are compared */

static fl_kb_frame_in control(const char *value, size_t keys) {
    fl_kb_frame_in in; memset(&in, 0, sizeof in);
    in.bsxpc = FL_KB_T_STRING; in.control = value; in.outer_keys = keys;
    return in;
}
static fl_kb_frame_in wrapped(void) {   /* the shape MEASURED on 27.2 */
    fl_kb_frame_in in; memset(&in, 0, sizeof in);
    in.wrapped = FL_KB_T_DICT; in.cid = FL_KB_T_UINT64; in.cidr = FL_KB_T_BOOL; in.outer_keys = 3;
    in.inner_f = FL_KB_T_UINT64; in.inner_root = FL_KB_T_DATA; in.inner_keys = 6; in.root_len = 641; in.inner_flags = 33;
    return in;
}
static int route(const fl_kb_frame_in *in, int *state, uint64_t flags, const void **ev, uint64_t *f) {
    const char *why;
    return fl_kb_frame_route(in, state, &OUTER, &INNER, flags, ev, f, &why);
}
/* REFUSE, nothing forwarded, from a connection already in `state` */
static void refused(const char *name, fl_kb_frame_in in, int state) {
    const void *ev = &OUTER; uint64_t f = 7;
    int r = route(&in, &state, 99, &ev, &f);
    check(name, r == FL_KB_FRAME_REFUSE && ev == NULL && f == 0);
}

int main(void) {
    const void *ev; uint64_t f; int state, r;

    /* 1. 26.5: plain messages are forwarded unchanged; only the BoardServices keys are looked at */
    uint64_t seed = 0x2605;
    int plain_ok = 1;
    state = FL_KB_STATE_NEW;
    for (int i = 0; i < 10000; i++) {
        fl_kb_frame_in in;
        unsigned char *p = (unsigned char *)&in;
        for (size_t k = 0; k < sizeof in; k++) { seed = seed * 6364136223846793005ull + 1442695040888963407ull; p[k] = (unsigned char)(seed >> 56); }
        in.bsxpc = FL_KB_T_NONE; in.wrapped = FL_KB_T_NONE; in.control = NULL;
        uint64_t flags = seed >> 11;   /* the generator's low bits repeat */
        r = route(&in, &state, flags, &ev, &f);
        if (r != FL_KB_FRAME_PLAIN || ev != &OUTER || f != flags || state != FL_KB_STATE_PLAIN) plain_ok = 0;
    }
    check("plain-26.5-identity", plain_ok);
    refused("plain-then-activate", control("activate", 1), FL_KB_STATE_PLAIN);
    refused("plain-then-wrapped", wrapped(), FL_KB_STATE_PLAIN);

    /* 2. 27.2: activate, connect, then wrapped calls */
    state = FL_KB_STATE_NEW;
    fl_kb_frame_in a = control("activate", 1), c = control("connect", 4), w = wrapped();
    r = route(&a, &state, 0, &ev, &f); check("activate", r == FL_KB_FRAME_CONTROL && ev == NULL && state == FL_KB_STATE_ACTIVATED);
    r = route(&c, &state, 0, &ev, &f); check("connect", r == FL_KB_FRAME_CONTROL && ev == NULL && state == FL_KB_STATE_CONNECTED);
    r = route(&w, &state, 0, &ev, &f); check("wrapped", r == FL_KB_FRAME_WRAPPED && ev == &INNER && f == 33);
    w.internal = FL_KB_T_BOOL; w.outer_keys = 4; w.inner_flags = 3;   /* MEASURED: BSNSXPCReplyIsInternal on later calls */
    r = route(&w, &state, 0, &ev, &f); check("wrapped-reply-internal", r == FL_KB_FRAME_WRAPPED && ev == &INNER && f == 3);
    w = wrapped();
    w.inner_flags = 1; w.cid = FL_KB_T_NONE; w.cidr = FL_KB_T_NONE; w.outer_keys = 1;
    r = route(&w, &state, 5, &ev, &f); check("wrapped-no-cid", r == FL_KB_FRAME_WRAPPED && ev == &INNER && f == 1);
    w = wrapped(); w.root_len = FL_KB_FRAME_ROOT_MAX;
    r = route(&w, &state, 0, &ev, &f); check("wrapped-root-at-max", r == FL_KB_FRAME_WRAPPED);
    w = wrapped(); w.inner_keys = FL_KB_FRAME_INNER_KEYS_MAX;
    r = route(&w, &state, 0, &ev, &f); check("wrapped-keys-at-max", r == FL_KB_FRAME_WRAPPED);
    { fl_kb_frame_in p; memset(&p, 0, sizeof p); refused("framed-then-plain", p, FL_KB_STATE_CONNECTED); }

    /* 3. fail closed */
    refused("unknown-control", control("invalidate", 1), FL_KB_STATE_CONNECTED);
    refused("unknown-control-new", control("hello", 1), FL_KB_STATE_NEW);
    refused("activate-twice", control("activate", 1), FL_KB_STATE_ACTIVATED);
    refused("activate-after-connect", control("activate", 1), FL_KB_STATE_CONNECTED);
    refused("connect-first", control("connect", 4), FL_KB_STATE_NEW);
    refused("connect-twice", control("connect", 4), FL_KB_STATE_CONNECTED);
    refused("control-too-many-keys", control("activate", FL_KB_FRAME_CONTROL_KEYS_MAX + 1), FL_KB_STATE_NEW);
    { fl_kb_frame_in x = control("activate", 1); x.bsxpc = FL_KB_T_UINT64; refused("control-not-string", x, FL_KB_STATE_NEW); }
    { fl_kb_frame_in x = control("activate", 1); x.control = NULL; refused("control-null", x, FL_KB_STATE_NEW); }
    { fl_kb_frame_in x = wrapped(); x.bsxpc = FL_KB_T_STRING; x.control = "connect"; refused("control-and-wrapped", x, FL_KB_STATE_ACTIVATED); }
    refused("wrapped-before-activate", wrapped(), FL_KB_STATE_NEW);
    refused("wrapped-before-connect", wrapped(), FL_KB_STATE_ACTIVATED);
    { fl_kb_frame_in x = wrapped(); x.wrapped = FL_KB_T_DATA; refused("wrapped-not-dict", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.outer_keys = 4; refused("unknown-outer-key", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.internal = FL_KB_T_BOOL; x.outer_keys = 5; refused("unknown-outer-key-with-internal", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.internal = FL_KB_T_BOOL; refused("internal-uncounted", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.internal = FL_KB_T_UINT64; x.outer_keys = 4; refused("internal-not-bool", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.cid = FL_KB_T_NONE; refused("unknown-outer-key-swap", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.cid = FL_KB_T_STRING; refused("cid-not-uint64", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.cidr = FL_KB_T_UINT64; refused("cidr-not-bool", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.inner_framing = 1; refused("nested-framing", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.inner_keys = FL_KB_FRAME_INNER_KEYS_MAX + 1; refused("inner-too-many-keys", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.inner_f = FL_KB_T_NONE; refused("inner-f-missing", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.inner_f = FL_KB_T_STRING; refused("inner-f-not-uint64", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.inner_root = FL_KB_T_NONE; refused("inner-root-missing", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.inner_root = FL_KB_T_STRING; refused("inner-root-not-data", x, FL_KB_STATE_CONNECTED); }
    { fl_kb_frame_in x = wrapped(); x.root_len = FL_KB_FRAME_ROOT_MAX + 1; refused("inner-root-oversized", x, FL_KB_STATE_CONNECTED); }
    { const char *why; state = FL_KB_STATE_CONNECTED; fl_kb_frame_in x = wrapped();
      r = fl_kb_frame_route(&x, &state, &OUTER, NULL, 0, &ev, &f, &why); check("no-inner-object", r == FL_KB_FRAME_REFUSE && ev == NULL); }
    { const char *why; state = FL_KB_STATE_NEW;
      r = fl_kb_frame_route(NULL, &state, &OUTER, &INNER, 0, &ev, &f, &why); check("no-input", r == FL_KB_FRAME_REFUSE && ev == NULL); }
    /* BSNSXPCReplyIsInternal cannot stand in for the handshake */
    { fl_kb_frame_in x = wrapped(); x.internal = FL_KB_T_BOOL; x.outer_keys = 4; refused("wrapped-internal-before-activate", x, FL_KB_STATE_NEW); }
    { fl_kb_frame_in x = wrapped(); x.internal = FL_KB_T_BOOL; x.outer_keys = 4; refused("wrapped-internal-before-connect", x, FL_KB_STATE_ACTIVATED); }
    { fl_kb_frame_in x = wrapped(); x.internal = FL_KB_T_BOOL; x.outer_keys = 4; refused("wrapped-internal-on-plain", x, FL_KB_STATE_PLAIN); }
    /* a root length past 32 bits is refused (a 32-bit truncation of it would read as 1) */
    { fl_kb_frame_in x = wrapped(); x.root_len = (size_t)((1ull << 32) + 1); refused("inner-root-over-4gib", x, FL_KB_STATE_CONNECTED); }

    /* 4. log escaping: a guest-chosen name never starts or fakes a log line */
    { char b[256]; size_t n = fl_kb_escape(b, sizeof b, "\nlinux-display fatal x\n", 32);
      check("escape-newline", !strcmp(b, "\\x0alinux-display fatal x\\x0a") && n == strlen(b) && !strchr(b, '\n')); }
    { char b[64]; fl_kb_escape(b, sizeof b, "a\\b\rc\x7f\x80\xff\t", 32);
      check("escape-controls-backslash-high", !strcmp(b, "a\\x5cb\\x0dc\\x7f\\x80\\xff\\x09")); }
    { char b[64]; fl_kb_escape(b, sizeof b, "BSNSXPCMessage", 32); check("escape-plain-unchanged", !strcmp(b, "BSNSXPCMessage")); }
    { char b[64]; fl_kb_escape(b, sizeof b, "0123456789abcdef0123456789abcdefXYZ", 32);
      check("escape-max-bytes", !strcmp(b, "0123456789abcdef0123456789abcdef")); }
    { char b[6]; size_t n = fl_kb_escape(b, sizeof b, "ab\ncd", 32);
      check("escape-never-splits", !strcmp(b, "ab") && n == 2); }
    { char b[1]; b[0] = 'z'; check("escape-cap-1", fl_kb_escape(b, 1, "abc", 32) == 0 && b[0] == 0); }
    { char b[8]; check("escape-null-source", fl_kb_escape(b, sizeof b, NULL, 32) == 0 && b[0] == 0); }
    { char b[300]; char s[64]; for (int i = 0; i < 63; i++) s[i] = (char)(i + 1); s[63] = 0;
      fl_kb_escape(b, sizeof b, s, 64); int clean = 1; for (char *q = b; *q; q++) if ((unsigned char)*q < 0x20 || (unsigned char)*q >= 0x7f) clean = 0;
      check("escape-output-printable", clean); }

    /* 5. the key names fl_kb_frame_read looks up: exactly the measured 27.2 names */
    check("key-names", !strcmp(FL_KB_KEY_CONTROL, "bsxpc") && !strcmp(FL_KB_KEY_WRAPPED, "BSNSXPCMessage") &&
          !strcmp(FL_KB_KEY_CID, "bsxpc_CID") && !strcmp(FL_KB_KEY_CIDR, "bsxpc_CIDr") &&
          !strcmp(FL_KB_KEY_INTERNAL, "BSNSXPCReplyIsInternal") && !strcmp(FL_KB_KEY_INNER_F, "f") &&
          !strcmp(FL_KB_KEY_INNER_ROOT, "root"));
    return bad;
}
'''


def _build_and_run(include_dir: Path, work_dir: Path):
    src = work_dir / 'test_keyboard_arbiter_frame.c'
    exe = work_dir / 'test_keyboard_arbiter_frame'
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
        [str(exe)], capture_output=True, text=True, timeout=60,
        env={'ASAN_OPTIONS': 'detect_leaks=1', 'PATH': '/usr/bin:/bin'},
    )


class KeyboardArbiterFrameTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_routes(self):
        with tempfile.TemporaryDirectory(prefix='kb-frame-') as d:
            run = _build_and_run(HERE.parent, Path(d))
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            lines = dict(line.split(' ', 1) for line in run.stdout.splitlines())
            for name in ('plain-26.5-identity', 'activate', 'connect', 'wrapped', 'wrapped-root-at-max',
                         'inner-root-oversized', 'unknown-control', 'wrapped-before-connect', 'framed-then-plain'):
                self.assertIn(name, lines)
            self.assertTrue(all(v == 'ok' for v in lines.values()), run.stdout)

    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    def test_mutations_break_guards(self):
        """Weakening each guard must fail the test binary."""
        original = HEADER.read_text()
        mutations = [
            ('plain-forwards-other-flags', '*flags_out = flags;', '*flags_out = flags | 1;'),
            ('plain-forwards-inner', '*ev_out = outer;', '*ev_out = inner ? inner : outer;'),
            ('drop-plain-after-framed', 'if (*state != FL_KB_STATE_NEW && *state != FL_KB_STATE_PLAIN) {', 'if (0) {'),
            ('drop-mixed', 'if (in->bsxpc != FL_KB_T_NONE && in->wrapped != FL_KB_T_NONE) {', 'if (0) {'),
            ('drop-control-type', 'if (in->bsxpc != FL_KB_T_STRING || !in->control) {', 'if (!in->control) {'),
            ('drop-control-keys', 'if (in->outer_keys > FL_KB_FRAME_CONTROL_KEYS_MAX) {', 'if (0) {'),
            ('drop-activate-order', 'if (*state != FL_KB_STATE_NEW) { *why = "activate out of order";', 'if (0) { *why = "activate out of order";'),
            ('drop-connect-order', 'if (*state != FL_KB_STATE_ACTIVATED) {', 'if (0) {'),
            ('unknown-control-accepted', '*why = "unknown control";\n        return FL_KB_FRAME_REFUSE;',
             '*why = "unknown control";\n        return FL_KB_FRAME_CONTROL;'),
            ('drop-wrapped-type', 'if (in->wrapped != FL_KB_T_DICT) {', 'if (0) {'),
            ('drop-wrapped-order', 'if (*state != FL_KB_STATE_CONNECTED) {', 'if (0) {'),
            ('drop-cid-type', 'if (in->cid != FL_KB_T_NONE && in->cid != FL_KB_T_UINT64) {', 'if (0) {'),
            ('drop-cidr-type', 'if (in->cidr != FL_KB_T_NONE && in->cidr != FL_KB_T_BOOL) {', 'if (0) {'),
            ('drop-internal-type', 'if (in->internal != FL_KB_T_NONE && in->internal != FL_KB_T_BOOL) {', 'if (0) {'),
            ('drop-outer-keys', 'if (in->outer_keys != 1u + (in->cid != FL_KB_T_NONE) + (in->cidr != FL_KB_T_NONE) + (in->internal != FL_KB_T_NONE)) {', 'if (0) {'),
            ('drop-internal-count', '+ (in->internal != FL_KB_T_NONE)) {', ') {'),
            ('drop-nested', 'if (in->inner_framing) {', 'if (0) {'),
            ('drop-inner-keys', 'if (in->inner_keys > FL_KB_FRAME_INNER_KEYS_MAX) {', 'if (0) {'),
            ('drop-inner-f', 'if (in->inner_f != FL_KB_T_UINT64) {', 'if (0) {'),
            ('drop-inner-root', 'if (in->inner_root != FL_KB_T_DATA) {', 'if (0) {'),
            ('drop-root-size', 'if (in->root_len > FL_KB_FRAME_ROOT_MAX) {', 'if (0) {'),
            ('root-len-truncated-32', 'if (in->root_len > FL_KB_FRAME_ROOT_MAX) {', 'if ((uint32_t)in->root_len > FL_KB_FRAME_ROOT_MAX) {'),
            ('internal-skips-handshake', 'if (*state != FL_KB_STATE_CONNECTED) {', 'if (*state != FL_KB_STATE_CONNECTED && in->internal != FL_KB_T_BOOL) {'),
            ('escape-lets-newline-through', 'int plain = c >= 0x20 && c < 0x7f', 'int plain = (c >= 0x20 || c == 0x0a) && c < 0x7f'),
            ('escape-lets-high-bytes-through', 'int plain = c >= 0x20 && c < 0x7f', 'int plain = c >= 0x20 && c != 0x7f'),
            ('escape-keeps-backslash', " && c != '\\\\';", ';'),
            ('escape-ignores-max', 'i < max && s[i]', 'i < max + 4 && s[i]'),
            ('escape-splits', "if (o + (plain ? 1u : 4u) >= cap) break;", "if (o + 1u >= cap) break;"),
            ('root-limit-off-by-one', 'if (in->root_len > FL_KB_FRAME_ROOT_MAX) {', 'if (in->root_len > FL_KB_FRAME_ROOT_MAX + 1) {'),
            ('drop-no-inner', 'if (!inner) {', 'if (0) {'),
            ('wrapped-keeps-outer-flags', '*flags_out = in->inner_flags;', '*flags_out = flags;'),
        ]
        for label, old, new in mutations:
            with self.subTest(mutation=label):
                self.assertEqual(original.count(old), 1, f'target snippet missing or repeated for {label}')
                with tempfile.TemporaryDirectory(prefix=f'kb-frame-mut-{label}-') as d:
                    td = Path(d)
                    (td / 'keyboard_arbiter_frame.h').write_text(original.replace(old, new, 1))
                    run = _build_and_run(td, td)
                    self.assertNotEqual(run.returncode, 0, f'mutation {label} unexpectedly passed:\n{run.stdout}')

    def test_arbiter_forwards_the_route(self):
        """The decode override hands NSXPC exactly the route's event and flags, in one place; a refusal invalidates."""
        src = ARBITER.read_text()
        self.assertIn('#include "keyboard_arbiter_frame.h"', src)
        calls = re.findall(r'fl_kb_decode_orig\(self[^;]*;', src)
        self.assertEqual(calls, ['fl_kb_decode_orig(self, cmd, (__bridge xpc_object_t)out, reply, out_flags);'])
        self.assertIn('if (route == FL_KB_FRAME_PLAIN || route == FL_KB_FRAME_WRAPPED) {', src)
        self.assertIn('[(NSXPCConnection *)self invalidate];', src)
        self.assertIn('#define FL_KB_DECODE_TYPES "v40@0:8@16@24Q32"', src)

    def test_reader_uses_the_pinned_key_names(self):
        """fl_kb_frame_read looks up each key by its pinned name, counts the OUTER dictionary, and every guest
        string reaching the log goes through fl_kb_escape and is what gets printed."""
        src = ARBITER.read_text()
        body = src[src.index('static xpc_object_t fl_kb_frame_read('):src.index('/* A refusal names the keys it saw')]
        for key in ('CONTROL', 'WRAPPED', 'CID', 'CIDR', 'INTERNAL'):
            self.assertIn(f'xpc_dictionary_get_value(ev, FL_KB_KEY_{key})', body)
        self.assertIn('in->outer_keys = xpc_dictionary_get_count(ev);', body)
        self.assertIn('in->inner_keys = xpc_dictionary_get_count(wrapped);', body)
        self.assertIn('xpc_dictionary_get_value(wrapped, FL_KB_KEY_INNER_F)', body)
        self.assertIn('xpc_dictionary_get_value(wrapped, FL_KB_KEY_INNER_ROOT)', body)
        self.assertIn('in->inner_framing = xpc_dictionary_get_value(wrapped, FL_KB_KEY_CONTROL) != nil || '
                      'xpc_dictionary_get_value(wrapped, FL_KB_KEY_WRAPPED) != nil;', body)
        self.assertNotRegex(body, r'xpc_dictionary_get_value\([a-z]+, "', 'a key looked up by a string literal')
        keys = src[src.index('static void fl_kb_keys('):src.index('static void fl_kb_decode(')]
        self.assertIn('fl_kb_escape(name, sizeof name, key, 32);', keys)
        self.assertNotIn('%.32s', keys)
        self.assertIn('"%s%s", n ? "," : "", name);', keys)   # the escaped copy is what gets printed
        log = src[src.index('static void fl_log('):src.index('#define FLC(')]
        self.assertIn('fl_kb_escape(safe, sizeof safe, detail.UTF8String, 512);', log)
        self.assertNotIn('detail.UTF8String ?:', log)
        self.assertIn('sel=%s %s\\n", n, selector, safe);', log)   # the escaped copy is what gets printed
        self.assertEqual(log.count('detail.UTF8String'), 1, 'the raw detail is read only by fl_kb_escape')


if __name__ == '__main__':
    unittest.main()
