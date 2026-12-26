"""lab 3 v176 (review of #1095, design section 3): DisplayHost's quiet clock (runtime/arm-genuine-ca/genuine_ca_output.m, the
wake block and cv_gca_pacing_next_delay_q) extracted and compiled on the host with cc. Each scene chain has its own sleeping flag:
a second chain's delay (a background scene, or a chain that cannot be kicked) can no longer clear the foreground's arm, so a
commit after both have chosen a delay still kicks the foreground (the reviewer's 950 ms case). A wake before the arm keeps the
every-period clock; the clock never sleeps while the /frames watch is unarmed; a file wake clears the 100 ms probe caches. A
mutation that shares one flag between chains (the #1095 head's behaviour) fails the two-chain case.
v177 (whole-stack review): a native take's first frame stays pending through skipped renders: the gate keeps wanting a render
until a frame line is written, and the v176 rule (want only on the tick the take opened) fails that case. A lease or glass hint
change while the clock rests kicks the sleeping chain and leaves a rest break for the gate; the rest beat needs an armed glass
hint watch and no view-service hint file when glass is in.
11-22 (idle stack review): a glass break is kept as a pending redraw until a full render composes (the gate re-reads the hints,
asks for a full render, re-asks once a second after a failed one); both glass watches (app tmp and /private/tmp) must be armed;
without QuartzCore's animation clock the rest beat stays off. Mutants: the break spent on one wanted tick, and the old
animation rule (rest allowed when the clock is off), each fail their case. No Apple frameworks."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parents[3] / 'runtime/arm-genuine-ca/genuine_ca_output.m'

PRELUDE = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static uint64_t tickNS = 1050000000ull;
static uint64_t nowNS(void) { return tickNS; }
static uint64_t cvInputUntilNS; static volatile uint64_t cvBoostUntilNS;
static struct { int on; double next; double (*mediaTime)(void); } cvclk;
static _Atomic uint64_t cvbl_owed;   /* sw_backdrop_luma.h */
'''

DRIVER = r'''
static unsigned kicks;
static int refreshChanged(void) { return 1; }
static int refreshSame(void) { return 0; }
static void kick(void) { kicks++; }
static _Atomic int armedFlag = 1;
static void prepare(void) {
    cvPace.active = 1; cvPace.grid = 1; cvPace.gridNS = tickNS; cvPace.periodNS = 16667000;
    cvPace.lastDamageNS = 1; cvPace.lastRenderStartNS = 1000000000ull;
    cvQuietReady = 1; cvPace.calm = 1; cvPace.calmGen = atomic_load(&cvWakeGen);   /* the foreground tick found nothing to do */
    cv_gca_pacing_set_kick(kick); cv_gca_pacing_set_armed(&armedFlag);
}
int main(int argc, char **argv) {
    const char *c = argv[1]; prepare();
    _Atomic int fg = 0, bg = 0;
    if (!strcmp(c, "two-chains")) {
        double f = cv_gca_pacing_next_delay_q(&fg);   /* foreground sleeps ~950 ms */
        double b = cv_gca_pacing_next_delay_q(&bg);   /* a background scene chooses its delay just before a commit */
        double n = cv_gca_pacing_next_delay_q(NULL);  /* and a chain that cannot be kicked */
        cvQuietWake(0);                               /* the commit */
        printf("fg=%.3f bg=%.3f nk=%.4f kicks=%u fg_cleared=%d\n", f, b, n, kicks, cv_gca_pacing_quiet_clear(&fg));
        return !(f > 0.9 && kicks >= 1);
    }
    if (!strcmp(c, "fg-only-then-bg-awake")) {   /* the background is awake (its own delay is not quiet) */
        double f = cv_gca_pacing_next_delay_q(&fg);
        cvPace.calm = 1; double n = cv_gca_pacing_next_delay_q(NULL);
        cvQuietWake(0);
        int cleared = cv_gca_pacing_quiet_clear(&fg);
        printf("fg=%.3f nk=%.4f kicks=%u fg_cleared=%d chains=%d\n", f, n, kicks, cleared, atomic_load(&cvQuietChains));
        return !(f > 0.9 && kicks == 1 && cleared == 1 && atomic_load(&cvQuietChains) == 0);
    }
    if (!strcmp(c, "pre-arm")) {   /* a wake after the tick's seed read, before the arm */
        cvQuietWake(0);
        double d = cv_gca_pacing_next_delay_q(&fg);
        printf("d=%.4f kicks=%u chains=%d\n", d, kicks, atomic_load(&cvQuietChains));
        return !(d < 0.02 && kicks == 0 && atomic_load(&fg) == 0 && atomic_load(&cvQuietChains) == 0);
    }
    if (!strcmp(c, "owed-picture")) {   /* the page changed while nobody looked: the sleep ends when the app's picture is due */
        cvbl_owed = tickNS + 200000000ull;
        double d = cv_gca_pacing_next_delay_q(&fg);
        cvbl_owed = tickNS - 1; cvPace.calm = 1;
        double late = cv_gca_pacing_next_delay_q(&fg);
        printf("d=%.3f late=%.4f\n", d, late);
        return !(d > 0.19 && d < 0.21 && late < 0.02);
    }
    if (!strcmp(c, "unarmed")) {
        atomic_store(&armedFlag, 0);
        double d = cv_gca_pacing_next_delay_q(&fg);
        printf("d=%.4f\n", d);
        return !(d < 0.02 && atomic_load(&fg) == 0);
    }
    if (!strcmp(c, "file-wake")) {
        cvNativeCheckNS = tickNS; cvNRecCheckNS = tickNS;   /* cached negatives */
        double d = cv_gca_pacing_next_delay_q(&fg);
        cv_gca_pacing_wake();
        printf("d=%.3f kicks=%u native=%llu rec=%llu\n", d, kicks, (unsigned long long)cvNativeCheckNS, (unsigned long long)cvNRecCheckNS);
        return !(d > 0.9 && kicks == 1 && cvNativeCheckNS == 0 && cvNRecCheckNS == 0);
    }
    if (!strcmp(c, "rest-break")) {   /* v177: a lease move or glass hint change while the clock rests */
        double d = cv_gca_pacing_next_delay_q(&fg);
        cv_gca_pacing_rest_break(0);
        int broke = atomic_exchange(&cvRestBreak, 0);
        _Atomic int glassArmed = 0;
        int noGlass = cvRestInputsQuiet(0, 0), noWatch = cvRestInputsQuiet(1, 0);
        _Atomic int tmpArmed = 1;
        cv_gca_pacing_set_glass_armed(&glassArmed); cv_gca_pacing_set_glass_armed(&tmpArmed); int unarmed = cvRestInputsQuiet(1, 0);
        atomic_store(&glassArmed, 1); int armed = cvRestInputsQuiet(1, 0), services = cvRestInputsQuiet(1, 1);
        atomic_store(&tmpArmed, 0); int tmpOff = cvRestInputsQuiet(1, 0);
        if (tmpOff || !(broke & CV_REST_BREAK_LEASE)) return 3;
        printf("d=%.3f kicks=%u broke=%d nog=%d nowatch=%d unarmed=%d armed=%d services=%d\n", d, kicks, broke, noGlass, noWatch,
               unarmed, armed, services);
        return !(d > 0.9 && kicks == 1 && broke && noGlass && !noWatch && !unarmed && armed && !services);
    }
    if (!strcmp(c, "glass-redraw")) {   /* 11-22: a hint change with empty QuartzCore damage */
        cv_gca_pacing_rest_break(1);
        int breaks = atomic_exchange(&cvRestBreak, 0), settleFull = 0; uint64_t t = 5000000000ull;
        int w1 = cvGlassRedrawGate((breaks & CV_REST_BREAK_GLASS) != 0, refreshChanged, t, &settleFull);
        int asked = settleFull; settleFull = 0;   /* the render consumed it and failed before composing (no Done) */
        int w2 = cvGlassRedrawGate(0, refreshChanged, t + 100000000ull, &settleFull);   /* the next tick: not yet */
        int quiet2 = cvRestSignalsQuiet(1, 0, cvGlassRedraw.pending);
        int w3 = cvGlassRedrawGate(0, refreshChanged, t + 1100000000ull, &settleFull);   /* re-asked a second later */
        cvGlassRedrawDone(settleFull); settleFull = 0;   /* the full render composed */
        int w4 = cvGlassRedrawGate(0, refreshChanged, t + 1200000000ull, &settleFull), quiet4 = cvRestSignalsQuiet(1, 0, cvGlassRedraw.pending);
        int w5 = cvGlassRedrawGate(1, refreshSame, t + 1300000000ull, &settleFull);   /* a file event, hints unchanged */
        printf("w=%d%d%d%d%d asked=%d quiet2=%d quiet4=%d\n", w1, w2, w3, w4, w5, asked, quiet2, quiet4);
        return !(w1 && asked && !w2 && !quiet2 && w3 && !w4 && quiet4 && !w5);
    }
    if (!strcmp(c, "anim-clock")) {   /* 11-22: no animation clock = no rest beat */
        int off = cvRestSignalsQuiet(0, 0, 0), on = cvRestSignalsQuiet(1, 0, 0), due = cvRestSignalsQuiet(1, 1, 0);
        printf("off=%d on=%d due=%d\n", off, on, due);
        return !(!off && on && !due);
    }
    if (!strcmp(c, "record-first")) {   /* the take opens; the first render skips on a still screen; then a frame is written */
        int t1 = cvNRecGateWants(0, 1, 0, 0), t2 = cvNRecGateWants(1, 1, 0, 0), t3 = cvNRecGateWants(1, 1, 1, 0),
            t4 = cvNRecGateWants(1, 1, 0, 1), off = cvNRecGateWants(1, 0, 0, 0);
        printf("open=%d skipped=%d recorded=%d failed=%d off=%d\n", t1, t2, t3, t4, off);
        return !(t1 && t2 && !t3 && !t4 && !off);
    }
    return 2;
}
'''


def extract(src):
    pace = src[src.index('static struct { volatile int active, lastTickRendered, grid, calm;'):]
    pace = pace[:pace.index('\n') + 1]
    wake = src[src.index('enum { CV_QUIET_CALM_MS = 250 };'):src.index('/* L4-0094 tick grid.')]
    start = src.index('double cv_gca_pacing_next_delay_q(_Atomic int *quiet) {')
    delay = src[src.index('__attribute__((visibility("default"))) double cv_gca_pacing_next_delay_q'):start]
    body = src[start:]
    body = body[:body.index('\n}\n') + 3]
    return pace + wake + delay + body


@unittest.skipUnless(SRC.is_file() and shutil.which('cc'), 'needs the runtime tree and cc')
class PacingQuiet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='fl-pacing-quiet-')
        core = extract(SRC.read_text())
        cls.bins = {}
        for name, text in (('good', core), ('mutant', cls.mutate(core)), ('once', cls.mutate_record_once(core)),
                           ('spent', cls.mutate_glass_spent(core)), ('animoff', cls.mutate_anim_off(core))):
            c = Path(cls.tmp) / (name + '.c')
            c.write_text(PRELUDE + text + DRIVER)
            subprocess.run(['cc', '-O1', '-w', '-o', str(c.with_suffix('')), str(c)], check=True, capture_output=True, text=True)
            cls.bins[name] = c.with_suffix('')

    @staticmethod
    def mutate(core):
        # the #1095 head: one shared flag. Every chain's delay clears the one arm on entry.
        old = 'int cv_gca_pacing_quiet_clear(_Atomic int *quiet) {\n'
        assert core.count(old) == 1
        core = core.replace(old, 'static _Atomic int cvShared;\nint cv_gca_pacing_quiet_clear(_Atomic int *quiet) {\n    if(quiet)quiet=&cvShared;\n')
        old2 = '        atomic_store(quiet,1);atomic_fetch_add(&cvQuietChains,1);'
        assert core.count(old2) == 1
        core = core.replace(old2, '        quiet=&cvShared;atomic_store(quiet,1);atomic_fetch_add(&cvQuietChains,1);')
        old3 = 'double cv_gca_pacing_next_delay_q(_Atomic int *quiet) {\n    cv_gca_pacing_quiet_clear(quiet);'
        assert core.count(old3) == 1
        return core.replace(old3, 'double cv_gca_pacing_next_delay_q(_Atomic int *quiet) {\n    cv_gca_pacing_quiet_clear(&cvShared);')

    @staticmethod
    def mutate_record_once(core):
        # the v176 gate: want only on the tick the take opened
        old = 'static inline int cvNRecGateWants(int wasOn,int on,uint64_t frames,uint64_t failed) {return on && (!wasOn || cvNRecFirstPending(on,frames,failed));}'
        assert core.count(old) == 1
        return core.replace(old, 'static inline int cvNRecGateWants(int wasOn,int on,uint64_t frames,uint64_t failed) {return on && !wasOn;}')

    @staticmethod
    def mutate_glass_spent(core):
        # the #1104 head 957c63865: a glass break wants one tick and is spent
        old = 'static inline int cvGlassRedrawGate(int glassBroke,int (*refresh)(void),uint64_t now,int *settleFull) {\n'
        assert core.count(old) == 1
        return core.replace(old, old + '    (void)refresh;(void)now;(void)settleFull;return glassBroke;\n')

    @staticmethod
    def mutate_anim_off(core):
        # the #1104 head: !(cvclk.on && cvclk.next<1e300), so a refused or disabled clock allowed the 5 s beat
        old = 'static inline int cvRestSignalsQuiet(int animClock,int animDue,int glassPending) {return animClock && !animDue && !glassPending;}'
        assert core.count(old) == 1
        return core.replace(old, 'static inline int cvRestSignalsQuiet(int animClock,int animDue,int glassPending) {return !(animClock && animDue) && !glassPending;}')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def case(self, name, which='good'):
        p = subprocess.run([str(self.bins[which]), name], capture_output=True, text=True, timeout=30)
        return p.returncode, p.stdout.strip()

    def test_cases(self):
        for name in ('two-chains', 'fg-only-then-bg-awake', 'pre-arm', 'owed-picture', 'unarmed', 'file-wake', 'record-first', 'rest-break', 'glass-redraw', 'anim-clock'):
            rc, out = self.case(name)
            self.assertEqual(rc, 0, '%s: %s' % (name, out))

    def test_mutation_shared_flag_loses_the_foreground_wake(self):
        rc, out = self.case('fg-only-then-bg-awake', 'mutant')
        self.assertNotEqual(rc, 0, 'a shared flag still kicked the foreground: the case does not test per-chain state (%s)' % out)

    def test_mutation_record_want_once_loses_the_first_frame(self):
        rc, out = self.case('record-first', 'once')
        self.assertNotEqual(rc, 0, 'wanting only on the opening tick still passed: the case does not test the pending frame (%s)' % out)

    def test_mutation_glass_break_spent_on_one_tick_fails(self):
        rc, out = self.case('glass-redraw', 'spent')
        self.assertNotEqual(rc, 0, 'spending the glass break on one tick still passed (%s)' % out)

    def test_mutation_rest_without_the_animation_clock_fails(self):
        rc, out = self.case('anim-clock', 'animoff')
        self.assertNotEqual(rc, 0, 'resting with the animation clock off still passed (%s)' % out)

if __name__ == '__main__':
    unittest.main()
