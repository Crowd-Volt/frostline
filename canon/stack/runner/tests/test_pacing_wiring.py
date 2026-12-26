"""lab 3 v178 (idle stack re-check, finding N1): the WIRING of the idle stack's wakes and gates, not only its helpers.

test_pacing_quiet.py drives the helper truth tables (cvNRecGateWants, cvRestInputsQuiet, the quiet clock). The re-check showed
that each wiring change could regress with a green suite: the record-start gate expression, the three recordFirstNativeFrame
call sites, `|| broke` in the render gate, the four frontboard_generation_moved() calls in display.c and the glass name match
in host_scene.m. This file compiles the REAL source text of each of those on the host with cc (extracted by anchor strings, no
Apple frameworks) or checks the call sites structurally, and every subject has a mutation that must fail:

  record gate    the real gate line, driven through a take that opens, skips on a still screen and then writes a frame
  render gate    the real restBeat..BOOL want block: a rest break wants a frame at once, ends the rest beat and is consumed
  display.c      the real frontboard_generation_moved helper, and which function calls it (every lease generation store and
                 every self-initialization refusal wakes the clock)
  glass match    the real CVGlassWatchMatch: hint-file names break the rest, nothing else does
  call sites     the three recordFirstNativeFrame calls sit on the three skip paths; its guard is the pending-first-frame rule
  refused        a method that the pacing reads is not at its place: the host's real question and its real period are those of a launch
                 without pacing, nobody in the host asks the environment past them, and the display keeps its mode (it draws on demand)

Run under pr_check (--suite canon/stack/runner --only test_pacing_wiring)."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
GCA = ROOT / 'runtime/arm-genuine-ca/genuine_ca_output.m'
DISPLAY = ROOT / 'runtime/arm-display/display.c'
SCENE = ROOT / 'runtime/arm-frontboard-provider/host_scene.m'

PRELUDE = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef int BOOL;
#define YES 1
#define NO 0
#define RTLD_MAIN_ONLY ((void *)-5)
static uint64_t tickNS = 1050000000ull;
static uint64_t nowNS(void) { return tickNS; }
static uint64_t cvInputUntilNS; static volatile uint64_t cvBoostUntilNS;
static struct { int on; double next; double (*mediaTime)(void); } cvclk;
static struct { int mode; double carry[4]; int glassAnim, settleMs, settleFull, clippedSinceFull; } cvdmg;
static int cvNativeWanted, _pcSettle; static uint64_t _pcLastRenderNS, _pcRestBeats; static BOOL _pcRestEqual;
static int cvNRecOn; static uint64_t cvNRecFrames, cvNRecFailed;
static int nativeOpening;                         /* the request file has appeared: the next cvNativeRecording() opens the take */
static int cvNativeRecording(void) { if (!cvNRecOn && nativeOpening) { cvNRecOn = 1; nativeOpening = 0; } return cvNRecOn; }
static int glassServicesPresent, glassServicesCount, glassRefreshCount;
static int glassServicesStub(void) { return glassServicesCount; }
static int glassRefreshStub(void) { glassRefreshCount++; return 1; }
static void *dlsym(void *h, const char *n) {
    (void)h;
    if (!strcmp(n, "cv_glass_hint_refresh")) return (void *)glassRefreshStub;
    return !strcmp(n, "cv_glass_hint_services") && glassServicesPresent ? (void *)glassServicesStub : NULL;
}
'''

# the render gate, the record-start gate and the three tick lines, each the real text between two anchors of the source
GATE_DRIVER = r'''
static int gate(int mode, int damage, uint64_t now, uint64_t *beat) {
    BOOL want = NO;
/*GATE*/
    *beat = cvPace.beatNS;
    return want;
}
static int recordGate(void) {
    BOOL want = NO;
/*RECGATE*/
    return want;
}
static _Atomic int glassArmed;
static void quiet(void) { cvPace.active = 1; }
int main(int argc, char **argv) {
    const char *c = argv[1]; uint64_t beat = 0; (void)quiet;
    cvclk.on = 1; cvclk.next = 1e300;   /* installed clock with no animation deadline */
    tickNS = 1200000000ull; _pcLastRenderNS = 1000000000ull;   /* a render 0.2 s ago */
    if (!strcmp(c, "rest-quiet")) {   /* still screen, glass out: the rest beat is on and nothing wants a frame */
        _pcRestEqual = YES;
        int w = gate(2, 0, tickNS, &beat);
        printf("want=%d beat=%llu\n", w, (unsigned long long)beat);
        return !(!w && beat == 5000000000ull);
    }
    if (!strcmp(c, "rest-break")) {   /* a lease change asks for a frame and ends the rest beat */
        _pcRestEqual = YES;
        cv_gca_pacing_rest_break(0);
        int w = gate(2, 0, tickNS, &beat);
        unsigned long long b1 = beat; int eq = _pcRestEqual;
        int w2 = gate(2, 0, tickNS, &beat);   /* the break was consumed: nothing else asks */
        printf("want=%d beat=%llu restEqual=%d again=%d\n", w, b1, eq, w2);
        return !(w && b1 == 1000000000ull && !eq && !w2);
    }
    if (!strcmp(c, "glass-redraw")) {   /* a hint-only change asks for a full render until one composes */
        _pcRestEqual = YES;
        cv_gca_pacing_rest_break(1);
        int first = gate(2, 0, tickNS, &beat), full = cvdmg.settleFull;
        cvdmg.settleFull = 0; _pcRestEqual = YES;   /* render failed before composing */
        int early = gate(2, 0, tickNS + 100000000, &beat);
        unsigned long long pendingBeat = beat;
        _pcLastRenderNS = tickNS + 900000000;   /* an intervening clipped render reset the heartbeat */
        int retry = gate(2, 0, tickNS + 1000000000, &beat), retriedFull = cvdmg.settleFull;
        cvdmg.settleFull = 0; cvGlassRedrawDone(1);
        int quietAgain = gate(2, 0, tickNS + 1000000000, &beat);
        printf("first=%d full=%d early=%d pendingBeat=%llu retry=%d retriedFull=%d refreshes=%d quiet=%d\n",
               first, full, early, pendingBeat, retry, retriedFull, glassRefreshCount, quietAgain);
        return !(first && full && !early && pendingBeat == 1000000000ull && retry && retriedFull &&
                 glassRefreshCount == 1 && !quietAgain && beat == 5000000000ull);
    }
    if (!strcmp(c, "rest-needs-glass-watch")) {   /* glass in and its watch unarmed (or a view service live): no rest beat */
        _pcRestEqual = YES; glassServicesPresent = 1;
        int unarmed = gate(2, 0, tickNS, &beat); unsigned long long b0 = beat;
        cv_gca_pacing_set_glass_armed(&glassArmed); atomic_store(&glassArmed, 1);
        gate(2, 0, tickNS, &beat); unsigned long long b1 = beat;
        glassServicesCount = 1; gate(2, 0, tickNS, &beat); unsigned long long b2 = beat;
        printf("unarmed=%llu armed=%llu services=%llu (%d)\n", b0, b1, b2, unarmed);
        return !(b0 == 1000000000ull && b1 == 5000000000ull && b2 == 1000000000ull);
    }
    if (!strcmp(c, "record-gate")) {   /* the take opens, the first render skips on a still screen, then a frame is written */
        nativeOpening = 1;
        int t1 = recordGate();              /* the tick the take opens */
        int t2 = recordGate(), t3 = recordGate();   /* still zero frames: keep asking */
        cvNRecFrames = 1; int t4 = recordGate();
        cvNRecFrames = 0; cvNRecFailed = 1; int t5 = recordGate();
        cvNRecOn = 0; cvNRecFrames = cvNRecFailed = 0; int t6 = recordGate();   /* no take */
        printf("open=%d skipped=%d,%d recorded=%d failed=%d off=%d\n", t1, t2, t3, t4, t5, t6);
        return !(t1 && t2 && t3 && !t4 && !t5 && !t6);
    }
    return 2;
}
'''


def extract_core(src):
    """The quiet clock's own block (as test_pacing_quiet.py extracts it), without the clock function bodies."""
    pace = src[src.index('static struct { volatile int active, lastTickRendered, grid, calm;'):]
    pace = pace[:pace.index('\n') + 1]
    wake = src[src.index('enum { CV_QUIET_CALM_MS = 250 };'):src.index('/* L4-0094 tick grid.')]
    return pace + wake


def line_from(src, anchor):
    """The whole source line that contains anchor (it must occur exactly once)."""
    assert src.count(anchor) == 1, (anchor, src.count(anchor))
    at = src.index(anchor)
    return src[src.rindex('\n', 0, at) + 1:src.index('\n', at)]


def gate_block(src):
    a = src.index('    static long restBeatMs=-1;')
    b = src.index('\n', src.index('    BOOL want=mode==1', a)) + 1
    return src[a:b]


def build_gate_program(src, tmp, name):
    text = PRELUDE + extract_core(src)
    drv = GATE_DRIVER.replace('/*GATE*/', 'BOOL rest;\n' + gate_block(src).replace('    BOOL want=mode==1', '    want=mode==1', 1)
                              .replace('    BOOL rest=', '    rest=', 1))
    # no such line (a mutant that deleted the record-start gate): an empty gate, which the case must catch
    drv = drv.replace('/*RECGATE*/', line_from(src, 'int wasRecording=') if 'int wasRecording=' in src else '')
    c = Path(tmp) / (name + '.c')
    c.write_text(text + drv)
    out = c.with_suffix('')
    r = subprocess.run(['cc', '-O1', '-w', '-o', str(out), str(c)], capture_output=True, text=True)
    if r.returncode:
        raise AssertionError('cc failed for %s:\n%s' % (name, r.stderr[-2000:]))
    return out


# ---- display.c: the helper and who calls it --------------------------------------------------------------------------------
HELPER_DRIVER = r'''
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#define RTLD_MAIN_ONLY ((void *)-5)
static int present, calls, lastWhy = -9;
static void breaker(int why) { calls++; lastWhy = why; }
static void *dlsym(void *h, const char *n) { (void)h; return present && !strcmp(n, "cv_gca_pacing_rest_break") ? (void *)breaker : NULL; }
/*HELPER*/
int main(int argc, char **argv) {
    (void)argc;
    if (!strcmp(argv[1], "missing")) {   /* no clock symbol (an image without the genuine CA clock): a no-op, looked up once */
        frontboard_generation_moved(); frontboard_generation_moved();
        printf("calls=%d\n", calls);
        return calls != 0;
    }
    present = 1; frontboard_generation_moved(); frontboard_generation_moved();
    printf("calls=%d why=%d\n", calls, lastWhy);
    return !(calls == 2 && lastWhy == 0);
}
'''

FUNC_RE = re.compile(r'^(?:static\s+)?[A-Za-z_][\w\s\*]*?\b(\w+)\([^;{}]*\)\s*\{\s*$', re.M)


def callers(text, callee):
    """{function: number of callee() calls} for the top-level functions of a C file."""
    heads = [(m.start(), m.group(1)) for m in FUNC_RE.finditer(text)]
    found = {}
    for m in re.finditer(r'\b%s\(\);' % re.escape(callee), text):
        owner = [n for s, n in heads if s <= m.start()][-1]
        found[owner] = found.get(owner, 0) + 1
    found.pop(callee, None)
    return found


def function_body(text, name):
    m = re.search(r'^(?:static\s+)?[A-Za-z_][\w\s\*]*?\b%s\([^;{}]*\)\s*\{\s*$' % re.escape(name), text, re.M)
    assert m, name
    return text[m.start():text.index('\n}\n', m.start()) + 3]


# the functions of display.c that move the lease generation or refuse self initialization, and what each must call
LEASE_WAKES = {
    'linux_display_child_exited': 2,   # both retirements (provider child death, app-only death)
    'linux_display_child_replaced': 1,   # the re-publish
    'linux_display_finish': 1,           # the final retirement
}
LEASE_STORES = (r'IOHID_LEASE_STORE\(frontboard_resource_generation,',)


# ---- host_scene.m: the glass hint name match --------------------------------------------------------------------------------
MATCH_DRIVER = r'''
#include <stdio.h>
#include <string.h>
static void (*cvGlassRestBreak)(int);
static int why[64], nwhy;
static void breaker(int w) { if (nwhy < 64) why[nwhy++] = w; }
/*MATCH*/
int main(void) {
    cvGlassRestBreak = breaker;
    static const char *hits[] = {"frostline-glass-hints.txt", "frostline-glass-hints-vs-123.txt", "frostline-glass-hints-vs-4294967295.txt"};
    static const char *misses[] = {".frostline-glass-hints-123-4567.tmp", ".frostline-glass-hints.tmp", "frostline-glass-dest-current",
                                   "frostline-glass-hint", "frostline-glass", "unrelated.txt", "x-frostline-glass-hints.txt", ""};
    int bad = 0;
    for (unsigned i = 0; i < sizeof(hits) / sizeof(*hits); i++) {
        nwhy = 0; CVGlassWatchMatch(hits[i], NULL);
        if (nwhy != 1 || why[0] != 1) { bad++; printf("hit %s -> %d breaks\n", hits[i], nwhy); }
    }
    for (unsigned i = 0; i < sizeof(misses) / sizeof(*misses); i++) {
        nwhy = 0; CVGlassWatchMatch(misses[i], NULL);
        if (nwhy) { bad++; printf("miss '%s' -> %d breaks\n", misses[i], nwhy); }
    }
    cvGlassRestBreak = NULL; nwhy = 0; CVGlassWatchMatch("frostline-glass-hints.txt", NULL);   /* no clock symbol: a no-op */
    printf("bad=%d\n", bad);
    return bad != 0 || nwhy != 0;
}
'''


# ---- a pacing that is refused (genuine_ca_output.m) and the host's clock (host_scene.m) ----------------------------------------
REFUSED_DRIVER = r'''
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef signed char BOOL;
#define RTLD_MAIN_ONLY ((void *)-5)
#define ARM_GENUINE_CA_OWNED_PORTRAIT 1
/*REFUSED*/
/*MODE*/
static int linked;
static void *dlsym(void *h, const char *n) { return h == RTLD_MAIN_ONLY && linked && !strcmp(n, "cv_gca_pacing_refused") ? (void *)cv_gca_pacing_refused : NULL; }
/*HOST*/
int main(int argc, char **argv) {   /* asked before?  refused?  the genuine CA output is in this image? */
    (void)argc;
    if (argv[1][0] == '1') (void)cvPacingMode();
    if (argv[2][0] == '1') atomic_store(&cvPacingRefused, 1);
    linked = argv[3][0] == '1';
    printf("%d %d %.6f\n", cvPacingMode(), CVFramePacingOn(), CVLaterFramePeriodS());
    return 0;
}
'''


def compile_c(text, tmp, name):
    c = Path(tmp) / (name + '.c')
    c.write_text(text)
    out = c.with_suffix('')
    r = subprocess.run(['cc', '-O1', '-w', '-o', str(out), str(c)], capture_output=True, text=True)
    if r.returncode:
        raise AssertionError('cc failed for %s:\n%s' % (name, r.stderr[-2000:]))
    return out


def run(binary, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith('FROSTLINE_')}
    p = subprocess.run([str(binary)] + list(args), capture_output=True, text=True, timeout=30, env=env)
    return p.returncode, (p.stdout + p.stderr).strip()


def replaced(text, old, new, count=1):
    assert text.count(old) == count, (old, text.count(old))
    return text.replace(old, new)


@unittest.skipUnless(GCA.is_file() and DISPLAY.is_file() and SCENE.is_file() and shutil.which('cc'), 'needs the runtime tree and cc')
class PacingWiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='fl-pacing-wiring-')
        cls.gca = GCA.read_text()
        cls.display = DISPLAY.read_text()
        cls.scene = SCENE.read_text()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # -- helpers -------------------------------------------------------------------------------------------------------
    def gate(self, name, case, src=None):
        return run(build_gate_program(src if src is not None else self.gca, self.tmp, name), case)

    def helper(self, name, text):
        body = text[text.index('static void frontboard_generation_moved(void){'):]
        body = body[:body.index('\n}\n') + 3]
        binary = compile_c(HELPER_DRIVER.replace('/*HELPER*/', body), self.tmp, name)
        rc, out = run(binary, 'present')
        rc2, out2 = run(binary, 'missing')
        return rc or rc2, out + ' / ' + out2

    def match(self, name, text):
        a = text.index('static int CVGlassWatchMatch(')
        body = text[a:text.index('\n}\n', a) + 3]
        return run(compile_c(MATCH_DRIVER.replace('/*MATCH*/', body), self.tmp, name))

    # -- a refused pacing --------------------------------------------------------------------------------------------------
    def refused(self, name, gca, scene):
        """(the display's mode, the host has the paced clock, its period) for each launch: asked before, refused, linked, FROSTLINE_FRAME_PACING"""
        def piece(text, begin, end):
            a = text.index(begin)
            return text[a:text.index(end, a) + len(end)]
        body = REFUSED_DRIVER.replace('/*REFUSED*/', piece(gca, 'static _Atomic int cvPacingRefused;', 'int cv_gca_pacing_refused(void) {return atomic_load(&cvPacingRefused);}\n'))
        body = body.replace('/*MODE*/', piece(gca, 'static int cvPacingMode(void) {', '\n}\n'))
        body = body.replace('/*HOST*/', piece(scene, 'static BOOL CVFramePacingOn(void) {', '\n}\n') + piece(scene, 'static double CVLaterFramePeriodS(void) {', '\n}\n'))
        exe = compile_c(body, self.tmp, name)
        clean = {k: v for k, v in os.environ.items() if not k.startswith('FROSTLINE_')} | {'FROSTLINE_HOSTED_FRAME_PERIOD_MS': '50'}
        said = {}
        for before, no, linked, pacing in ((0, 0, 1, 'damage'), (0, 1, 1, 'damage'), (1, 1, 1, 'damage'), (0, 1, 1, 'diag'), (0, 0, 1, 'diag'), (0, 0, 1, None), (0, 0, 0, 'damage')):
            env = clean | ({'FROSTLINE_FRAME_PACING': pacing, 'FROSTLINE_HOSTED_FRAME_PERIOD_US': '16667'} if pacing else {})
            out = subprocess.run([str(exe), str(before), str(no), str(linked)], capture_output=True, text=True, timeout=30, env=env, check=True).stdout.split()
            said[before, no, linked, pacing] = (int(out[0]), int(out[1]), float(out[2]))
        return said

    def test_a_refused_pacing_has_the_clock_of_a_launch_without_it(self):
        self.assertEqual(self.refused('refused', self.gca, self.scene), {
            (0, 0, 1, 'damage'): (2, 1, 0.016667),   # as asked for: the paced clock
            (0, 1, 1, 'damage'): (2, 0, 0.05), (1, 1, 1, 'damage'): (2, 0, 0.05),   # refused: the slower clock, and still drawn on demand
            (0, 1, 1, 'diag'): (1, 0, 0.05), (0, 0, 1, 'diag'): (1, 0, 0.05),   # the paced clock belongs to damage alone
            (0, 0, 1, None): (0, 0, 0.05),
            (0, 0, 0, 'damage'): (2, 1, 0.016667)})   # a host without the genuine CA output has nobody to refuse

    def test_the_host_does_not_ask_the_environment_past_the_refusal(self):
        self.assertEqual(self.scene.count('getenv("FROSTLINE_FRAME_PACING")'), 1)
        at = self.scene.index('static BOOL CVFramePacingOn(void) {')
        self.assertIn('getenv("FROSTLINE_FRAME_PACING")', self.scene[at:self.scene.index('\n}\n', at)])
        self.assertEqual(self.scene.count('CVFramePacingOn()'), 2)   # the period, and who picks the delay

    def test_a_refused_phone_still_draws_on_demand(self):
        """MEASURED 12-24: with the mode off as well, a refused phone at rest drew twenty whole pictures a second for nobody"""
        clock = self.gca[self.gca.index('static int cvclk_install('):]
        self.assertNotIn('cvPacingRefused', clock[:clock.index('\n}\n')])
        self.assertIn('if(cvclk.on)cvDemandInstall(_base);', self.gca)

    def test_the_refusal_is_known_before_anybody_asks(self):
        start = self.gca[self.gca.index('- (BOOL)initializeImage:'):]
        refused = start.index('if(!_pcReady){atomic_store(&cvPacingRefused,1);')
        self.assertLess(refused, start.index('_api.start()'))   # no picture, and so no question of the sample chain, before it
        self.assertEqual(self.gca.count('&cvPacingRefused,'), 1)   # nobody takes it back

    # -- the render gate and the rest break ------------------------------------------------------------------------------
    def test_render_gate_cases(self):
        for case in ('rest-quiet', 'rest-break', 'glass-redraw', 'rest-needs-glass-watch', 'record-gate'):
            rc, out = self.gate('good-' + case, case)
            self.assertEqual(rc, 0, '%s: %s' % (case, out))

    def test_mutation_gate_ignores_rest_break(self):
        mutant = replaced(self.gca, 'damage || broke || glassRedraw || _pcSettle>0', 'damage || glassRedraw || _pcSettle>0')
        rc, out = self.gate('m-broke', 'rest-break', mutant)
        self.assertNotEqual(rc, 0, 'dropping `|| broke` still passed: the case does not test the gate (%s)' % out)

    def test_mutation_break_keeps_the_rest_beat(self):
        mutant = replaced(self.gca, '    if(broke)_pcRestEqual=NO;\n', '')
        rc, out = self.gate('m-restequal', 'rest-break', mutant)
        self.assertNotEqual(rc, 0, 'a break that leaves _pcRestEqual set still passed (%s)' % out)

    def test_mutation_break_is_not_consumed(self):
        mutant = replaced(self.gca, 'int breaks=atomic_exchange(&cvRestBreak,0);', 'int breaks=atomic_load(&cvRestBreak);')
        rc, out = self.gate('m-consume', 'rest-break', mutant)
        self.assertNotEqual(rc, 0, 'a break that is never cleared still passed (%s)' % out)

    def test_mutation_gate_ignores_glass_redraw(self):
        mutant = replaced(self.gca, '|| broke || glassRedraw ||', '|| broke ||')
        rc, out = self.gate('m-glassredraw', 'glass-redraw', mutant)
        self.assertNotEqual(rc, 0, 'removing the glass redraw from the render gate still passed (%s)' % out)

    def test_mutation_rest_ignores_the_glass_watch(self):
        mutant = replaced(self.gca, 'cvRestInputsQuiet(glassServices!=NULL,glassServices?glassServices():0)', '1')
        rc, out = self.gate('m-glassquiet', 'rest-needs-glass-watch', mutant)
        self.assertNotEqual(rc, 0, 'a rest beat that ignores the glass watch still passed (%s)' % out)

    # -- the record-start gate -------------------------------------------------------------------------------------------
    def test_mutation_record_gate_once_at_the_real_line(self):
        line = line_from(self.gca, 'int wasRecording=')
        once = line.replace('cvNRecGateWants(wasRecording,cvNativeRecording(),cvNRecFrames,cvNRecFailed)',
                            '(!wasRecording && cvNativeRecording())')
        self.assertNotEqual(once, line)
        rc, out = self.gate('m-once', 'record-gate', replaced(self.gca, line, once))
        self.assertNotEqual(rc, 0, 'the once-per-take rule at the real gate line still passed (%s)' % out)

    def test_mutation_record_gate_removed(self):
        line = line_from(self.gca, 'int wasRecording=')
        rc, out = self.gate('m-gone', 'record-gate', replaced(self.gca, line, '    /* gone */'))
        self.assertNotEqual(rc, 0, 'a gate with no record-start line still passed (%s)' % out)

    # -- the three recordFirstNativeFrame call sites and its guard -------------------------------------------------------------
    SITES = (
        (r'_currentReadbackPending=_currentCalling && _currentMode;\n\s+\[self recordFirstNativeFrame:root\];fail\(error,EAGAIN,@"Damage empty; framebuffer untouched\."\);return nil;', 'empty damage'),
        (r'_currentReadbackPending=_currentCalling && _currentMode;\n\s+\[self recordFirstNativeFrame:root\];fail\(error,EAGAIN,@"Damage is the no-op box; held\."\);return nil;', 'no-op box'),
        (r'if\(nonzero && _previous\)\[self recordFirstNativeFrame:root\];[^\n]*\n\s+fail\(error,nonzero\?EAGAIN:ENODATA,@"No changed actual nonblank readback; framebuffer untouched\."\);return nil;', 'unchanged readback'),
    )

    @staticmethod
    def site_problems(text):
        problems = []
        n = len(re.findall(r'\[self recordFirstNativeFrame:root\]', text))
        if n != 3:
            problems.append('%d recordFirstNativeFrame calls, expected 3' % n)
        for pattern, name in PacingWiring.SITES:
            if len(re.findall(pattern, text)) != 1:
                problems.append('the %s skip path does not record the first frame of a take' % name)
        body = function_objc(text, 'recordFirstNativeFrame:')
        if 'if(!_previous || !cvNRecFirstPending(cvNativeRecording(),cvNRecFrames,cvNRecFailed))return;' not in body:
            problems.append('recordFirstNativeFrame lost its guard (a presented screen and a pending first frame)')
        if 'recordNative:root' not in body:
            problems.append('recordFirstNativeFrame no longer records a frame')
        return problems

    def test_record_call_sites(self):
        self.assertEqual(self.site_problems(self.gca), [])

    def test_mutation_call_sites(self):
        for pattern, name in self.SITES:
            m = re.search(pattern, self.gca)
            self.assertTrue(m, name)
            site = m.group(0)
            cut = re.sub(r'(?:if\(nonzero && _previous\))?\[self recordFirstNativeFrame:root\];[^\n]*?(?=\n|fail\()', '', site, count=1)
            self.assertNotEqual(cut, site, name)
            problems = self.site_problems(replaced(self.gca, site, cut))
            self.assertTrue(problems, 'removing the %s call still passed' % name)

    def test_mutation_call_site_guard(self):
        mutant = replaced(self.gca, 'if(!_previous || !cvNRecFirstPending(cvNativeRecording(),cvNRecFrames,cvNRecFailed))return;',
                          'if(!cvNRecFirstPending(cvNativeRecording(),cvNRecFrames,cvNRecFailed))return;')
        self.assertTrue(self.site_problems(mutant), 'dropping the presented-screen guard still passed')

    # -- display.c: every lease generation store and every refusal wakes the clock --------------------------------------------
    def test_display_helper(self):
        rc, out = self.helper('helper-good', self.display)
        self.assertEqual(rc, 0, out)

    def test_mutation_display_helper_never_breaks(self):
        mutant = replaced(self.display, 'void (*b)(int)=atomic_load(&brk);if(b)b(0);', 'void (*b)(int)=atomic_load(&brk);(void)b;')
        rc, out = self.helper('helper-nobreak', mutant)
        self.assertNotEqual(rc, 0, 'a helper that never calls the rest break still passed (%s)' % out)

    def test_mutation_display_helper_wrong_reason(self):
        mutant = replaced(self.display, 'void (*b)(int)=atomic_load(&brk);if(b)b(0);', 'void (*b)(int)=atomic_load(&brk);if(b)b(1);')
        rc, out = self.helper('helper-why', mutant)
        self.assertNotEqual(rc, 0, 'the glass reason code still passed as the lease reason (%s)' % out)

    def test_display_lease_wake_sites(self):
        found = callers(self.display, 'frontboard_generation_moved')
        for func, count in LEASE_WAKES.items():
            self.assertEqual(found.get(func), count, '%s should call frontboard_generation_moved %d times: %s' % (func, count, found))
        # every function that moves the generation (other than start-up) is on the list
        heads = [(m.start(), m.group(1)) for m in FUNC_RE.finditer(self.display)]
        movers = set()
        for m in re.finditer(LEASE_STORES[0], self.display):
            movers.add([n for s, n in heads if s <= m.start()][-1])
        movers.discard('linux_display_start')   # the initial publication: the clock is not running yet
        self.assertEqual(movers - set(found), set(), 'a function moves the lease generation without waking the clock')

    def test_mutation_display_call_removed(self):
        for func in LEASE_WAKES:
            body = function_body(self.display, func)
            cut = body.replace('frontboard_generation_moved();', '', 1)
            self.assertNotEqual(cut, body)
            mutant = self.display.replace(body, cut)
            found = callers(mutant, 'frontboard_generation_moved')
            self.assertNotEqual(found.get(func), LEASE_WAKES[func], 'removing a call from %s still passed' % func)

    # -- host_scene.m: the glass hint name match -------------------------------------------------------------------------------
    def test_glass_name_match(self):
        rc, out = self.match('match-good', self.scene)
        self.assertEqual(rc, 0, out)

    def test_mutation_glass_match_everything(self):
        mutant = replaced(self.scene, 'if (!strncmp(name,"frostline-glass-hints",21) && cvGlassRestBreak) cvGlassRestBreak(1);',
                          'if (cvGlassRestBreak) cvGlassRestBreak(1);')
        rc, out = self.match('match-all', mutant)
        self.assertNotEqual(rc, 0, 'a match that breaks the rest for every name still passed (%s)' % out)

    def test_mutation_glass_match_wrong_name(self):
        mutant = replaced(self.scene, '"frostline-glass-hints",21', '"frostline-glass-hintz",21')
        rc, out = self.match('match-name', mutant)
        self.assertNotEqual(rc, 0, 'a match on the wrong prefix still passed (%s)' % out)

    def test_mutation_glass_match_wrong_reason(self):
        mutant = replaced(self.scene, 'cvGlassRestBreak(1);\n    return 0;', 'cvGlassRestBreak(0);\n    return 0;')
        rc, out = self.match('match-why', mutant)
        self.assertNotEqual(rc, 0, 'the lease reason code from the glass watch still passed (%s)' % out)


def function_objc(text, selector):
    a = text.index('- (void)' + selector)
    return text[a:text.index('\n}\n', a) + 3]


if __name__ == '__main__':
    unittest.main()
