"""The display's clock is a chain in which each tick hangs up the next one by one timer. A tick that got lost left the phone with its last picture for good: `look` timed out,
the app went on and `status` said ready. DisplayHost's /frames thread looks after the chain now (host_scene.m, clock-guard).
The region is pure C: it is compiled here and driven with a made-up time. What must not drift in the Objective-C around it is read from the source. Mutants of the region (no look
after the clock, no second look at a paused phone, no new link, an ask that counts for nothing, a sample without an end) each fail the case that stands for them.
No Apple frameworks."""
import contextlib
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / 'runtime/arm-frontboard-provider/host_scene.m'

# A word is one step: +MS lets time go by, hung:MS hangs the next tick up MS from now, runs, rests, ask, look (one look: what it found and the step it left), watch:MS looks as the
# thread does (every 5 s, and every 100 ms while it says "soon") until MS have gone by, and prints only what is done or said, with the time, wait:MS is how long the thread waits
# when it wants to look again after MS and the folder was looked at when "zero" was said.
DRIVER = r'''
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
REGION
static cg_chain c; static cg_watch w; static uint64_t now = 1000000000000ull;
static const char *found[] = {"fine", "soon", "timer", "link", "held", "back"}, *step[] = {"goes", "late", "timer-set", "link-hung", "stands"};
static int look(void) { int f = cg_look(&c, &w, now); return f; }
int main(int argc, char **argv) {
    uint64_t t0 = now;
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (*a == '+') now += strtoull(a + 1, 0, 10) * 1000000ull;
        else if (!strncmp(a, "hung:", 5)) cg_hung(&c, now + strtoull(a + 5, 0, 10) * 1000000ull);
        else if (!strcmp(a, "runs")) cg_runs(&c, now);
        else if (!strcmp(a, "rests")) cg_rests(&c);
        else if (!strcmp(a, "ask")) cg_ask(&w, now);
        else if (!strcmp(a, "zero")) t0 = now;
        else if (!strncmp(a, "wait:", 5)) printf("%d ", cg_wait(atoi(a + 5), 5000, t0, now));
        else if (!strcmp(a, "look")) { int f = look(); printf("%s/%s ", found[f], step[w.step]); if (f == CG_BACK) w.step = CG_GOES; }
        else if (!strncmp(a, "watch:", 6)) {
            uint64_t end = now + strtoull(a + 6, 0, 10) * 1000000ull, looks = 0;
            while (now < end) {
                int f = look(); looks++;
                if (f >= CG_TIMER) printf("%s@%llu ", found[f], (unsigned long long)((now - t0) / 1000000ull));
                if (f == CG_BACK) w.step = CG_GOES;
                now += (f == CG_SOON || f == CG_TIMER || f == CG_LINK ? CG_AGAIN_MS : 5000) * 1000000ull;
            }
            printf("looks=%llu ", (unsigned long long)looks); }
        else return 2;
    }
    puts(""); return 0; }
'''


def region():
    return SRC.read_text().split('/* clock-guard-begin', 1)[1].split('*/', 1)[1].split('/* clock-guard-end */', 1)[0]


def function(text, signature):
    """The body of the function or method whose definition line contains `signature`, by brace matching."""
    begin = text.index('{', text.index(signature))
    depth = 0
    for i in range(begin, len(text)):
        depth += (text[i] == '{') - (text[i] == '}')
        if depth == 0:
            return text[begin:i + 1]
    raise ValueError(signature)


@contextlib.contextmanager
def guard_of(text):
    """The guard built from `text`, as a function from words to what it printed."""
    with tempfile.TemporaryDirectory() as d:
        c, exe = Path(d) / 'guard.c', Path(d) / 'guard'
        c.write_text(DRIVER.replace('REGION', text))
        subprocess.run([os.environ.get('CC', 'cc'), '-std=gnu11', '-Wall', '-Wno-unused-function', '-Werror', '-o', exe, c], check=True)
        yield lambda words: subprocess.run([exe, *words.split()], check=True, capture_output=True, text=True).stdout.strip()


# name -> (the words, what is found). `runs hung:N` is one tick that hangs up the next.
CASES = {
    'a clock that goes is left alone': ('hung:16 +16 runs hung:16 look +16 runs hung:16 look', 'fine/goes fine/goes'),
    'a clock that sleeps to its beat is left alone': ('runs hung:5000 +4999 look +100 look +10 runs hung:5000 look', 'fine/goes fine/goes fine/goes'),
    'before the first tick nothing is waited for': ('look +60000 look', 'fine/goes fine/goes'),
    'a clock that ended is not waited for': ('runs hung:16 rests +60000 look', 'fine/goes'),
    'an ended clock counts for nothing though somebody asks': ('runs hung:16 rests ask +300 look', 'fine/goes'),
    'a lost tick: looked at twice, a new timer, a new link': ('runs hung:16 +300 look +100 look +100 look', 'soon/late timer/timer-set link/link-hung'),
    'the new timer helped': ('runs hung:16 +300 look +100 look +1 runs hung:16 +99 look look', 'soon/late timer/timer-set back/timer-set fine/goes'),
    'the new link helped': ('runs hung:16 +300 look +100 look +100 look +1 runs hung:16 +99 look look', 'soon/late timer/timer-set link/link-hung back/link-hung fine/goes'),
    'nothing helps: held is said once, two seconds after the new link, and a new link is still hung up at each look': (
        'runs hung:16 +300 look +100 look +100 look +400 look +100 look +1400 look +100 look +5000 look +100 look +5000 look',
        'soon/late timer/timer-set link/link-hung soon/link-hung link/link-hung link/link-hung held/stands link/stands fine/stands link/stands'),
    'a held clock that goes again says so': ('runs hung:16 +300 look +100 look +100 look +2000 look +9000 look +1 runs hung:16 +16 look +16 look',
                                             'soon/late timer/timer-set link/link-hung held/stands link/stands back/stands fine/goes'),
    'a phone that was paused gets its late tick by itself, and nothing is done': ('runs hung:16 +90000 look runs hung:16 +100 look look', 'soon/late back/late fine/goes'),
    'a tick may take long': ('hung:16 +16 runs +9000 look', 'fine/goes'),
    'a tick without an end is held, and no second one is started beside it': ('hung:16 +16 runs +10000 look +100 look +100 look', 'soon/late held/stands fine/stands'),
    'somebody asks a sleeping clock and it answers at once': ('runs hung:5000 +700 ask runs hung:16 look', 'fine/goes'),
    'somebody asks a sleeping clock and nothing comes, long before its beat': ('runs hung:5000 +700 ask look +100 look +150 look +100 look +100 look',
                                                                             'soon/goes soon/goes soon/late timer/timer-set link/link-hung'),
    'an ask while time itself stands is let go': ('runs hung:5000 +700 ask ' + 'look ' * 42, 'soon/goes ' * 40 + 'fine/goes fine/goes'),
    'however often somebody asks, the thread looks at the folder itself every five seconds': (
        'zero wait:5000 wait:100 +3000 wait:5000 wait:100 +1950 wait:100 +50 wait:100 +9000 wait:5000', '5000 100 2000 100 50 0 0'),
    # as the thread lives: the times of what is done, counted from the lost tick
    'the whole way, nobody asks': ('runs hung:16 zero watch:9000', 'timer@5100 link@5200 link@5700 link@6200 link@6700 held@7200 looks=24'),
    'the whole way, somebody asks at once': ('runs hung:16 +60 zero ask watch:9000', 'timer@400 link@500 link@1000 link@1500 link@2000 held@2500 link@7500 looks=28'),
    'at rest the thread looks once in five seconds': ('runs hung:5200 watch:5000 runs hung:5200 watch:5000 runs hung:5200 watch:5000', 'looks=1 looks=1 looks=1'),
}

# name of a case -> (text of the region, what stands there in the mutant): each is a way the guard could be broken without a word
MUTANTS = {
    'a lost tick: looked at twice, a new timer, a new link': ('int overdue=due && now>due', 'int overdue=0 && now>due'),
    'a phone that was paused gets its late tick by itself, and nothing is done': ('w->step=CG_LATE; return CG_SOON; }', 'w->step=CG_TIMER_SET; return CG_TIMER; }'),
    'the new link helped': ('return ++w->step==CG_TIMER_SET ? CG_TIMER : CG_LINK;', 'return ++w->step==CG_TIMER_SET ? CG_TIMER : CG_SOON;'),
    'nothing helps: held is said once, two seconds after the new link, and a new link is still hung up at each look': ('w->link=now; return CG_LINK;', 'return CG_FINE;'),
    'somebody asks a sleeping clock and nothing comes, long before its beat': ('unanswered=due && w->asked', 'unanswered=0 && w->asked'),
    'somebody asks a sleeping clock and it answers at once': ('ran>=w->asked', 'ran>w->asked+5000000000ull'),
    'an ask while time itself stands is let go': ('++w->looks>CG_ASK_LOOKS', '0'),
    'a tick without an end is held, and no second one is started beside it': ('if (endless) {', 'if (0) {'),
    'a clock that ended is not waited for': ('static inline void cg_rests(cg_chain *c) { atomic_store(&c->due,0);', 'static inline void cg_rests(cg_chain *c) {'),
    'however often somebody asks, the thread looks at the folder itself every five seconds': ('return next<left ? next : left;', 'return next<left ? next : recheck;'),
    'a held clock that goes again says so': ('if (w->step!=CG_GOES && (ran!=w->seen', 'if (w->step!=CG_GOES && w->step!=CG_STANDS && (ran!=w->seen'),
}


class Region(unittest.TestCase):
    def test_every_case(self):
        with guard_of(region()) as guard:
            for name, (words, want) in CASES.items():
                with self.subTest(name):
                    self.assertEqual(guard(words), want.strip())

    def test_each_mutant_fails_its_case(self):
        for name, (old, new) in MUTANTS.items():
            with self.subTest(name):
                text = region()
                self.assertEqual(text.count(old), 1, old)
                with guard_of(text.replace(old, new)) as guard:
                    self.assertNotEqual(guard(CASES[name][0]), CASES[name][1].strip())


class Wiring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = SRC.read_text()
        cls.chain = function(cls.text, '- (void)chainLaterSample:(NSUInteger)i epoch:(NSUInteger)epoch queue:(id)queue atOnce:(BOOL)atOnce {')
        cls.look = function(cls.text, '- (BOOL)clockLook:(uint64_t)now asked:(uint64_t)asked stands:(BOOL *)stands {')

    def test_the_chain_tells_when_a_tick_is_due_and_when_it_runs(self):
        link = self.chain[self.chain.index('void (^link)(void)=^{'):]
        self.assertLess(link.index('if (gen!=strong->_chainGen) return;'), link.index('cg_runs(&strong->_clock,hostNowNS());'), 'a tick that was replaced counts as one that ran')
        self.assertLess(link.index('cg_runs(&strong->_clock,hostNowNS());'), link.index('[strong laterSample:i epoch:epoch];'), 'the tick is told only after its work: one that does not end is not seen')
        self.assertRegex(link, r'cg_hung\(&_clock,hostNowNS\(\)\+\(uint64_t\)\(\(due>0 \? due : 0\)\*1e9\)\);\n    if \(CVClockThrowsAway\(&_pacingQuiet\)\) return;\n    \[queue performAfter:\(due>0 \? due : 0\) withBlock:link\];\n\}$')

    def test_a_parked_or_ended_chain_is_not_waited_for(self):
        self.assertRegex(self.chain, r'cg_rests\(&_clock\);\n    if \(stepPark && stepDone && stepPark\(')
        self.assertIn('cg_rests(&_clock);', function(self.text, '- (void)pacingQuietRetire {'))
        # a link that ends its chain without the next one says so, or its tick would count as one that does not end and the phone as one that stands
        self.assertRegex(self.chain, r'if \(strong->_closed \|\| strong->_laterEnded \|\| epoch!=strong->_laterEpoch\) \{ \[strong pacingQuietRetire\]; return; \}')
        self.assertRegex(self.chain, r'CV_LATER_SAMPLES_EXHAUSTED\(i\)\) \{\s+\[self setSamplingThrottled:NO\];\s+\[self pacingQuietRetire\];\s+return;')

    def test_a_scene_is_looked_after_from_its_first_tick_until_it_is_closed(self):
        self.assertIn('[CVHostKickScenes addObject:self];', self.chain)
        # a scene that is closed while its tick is lost would be held for as long as anybody keeps it, beside the one that took its place
        self.assertRegex(self.text, r'_closed=YES; _phase=@"invalidated";\n        \[self setSamplingThrottled:NO\];\n        \[self pacingQuietRetire\];')

    def test_the_thread_that_looks_hangs_on_no_dispatch_timer(self):
        run = function(self.text, 'static void *CVFramesWatchRun(')
        self.assertRegex(run, r'int woken=fl_dir_watch_wait\(&cvFramesWatch,CV_FRAMES_WATCH_FAST_MS,cg_wait\(next,CV_FRAMES_WATCH_RECHECK_MS,checked,hostNowNS\(\)\),CVFramesWatchMatch,NULL\);\n'
                         r'        if \(woken!=FL_DW_MATCH\) checked=hostNowNS\(\);\n        next=CVClockLook\(\);')
        self.assertIn('pthread_create(', function(self.text, 'static void CVFramesWatchStart(void) {'))
        look = function(self.text, 'static int CVClockLook(')
        self.assertNotIn('dispatch_', look)
        self.assertIn('int next=CV_FRAMES_WATCH_RECHECK_MS;', look)   # at rest it wakes no more often than the watch does anyway

    def test_an_ask_is_noted_before_the_wake(self):
        match = function(self.text, 'static int CVFramesWatchMatch(')
        self.assertRegex(match, r'"display\.demand"\)\) && cvFramesFileWake\) \{\s+cvClockAskedNS=hostNowNS\(\); cvFramesFileWake\(\); return 1; \}')
        scene = match[match.index('"scene.demand")'):match.index('"device-orientation")')]
        self.assertRegex(scene, r'cvFramesFileWake\) \{ cvClockAskedNS=hostNowNS\(\); cvFramesFileWake\(\); \}\s+return 1; \}', 'a reader of the scene asks as well')

    def test_one_look_takes_the_ask_and_tells_what_it_found(self):
        self.assertLess(self.look.index('if (asked) cg_ask(w,asked);'), self.look.index('int found=cg_look(&_clock,w,now);'), 'an ask counts from the look that heard of it')
        back = self.look[self.look.index('else if (found==CG_BACK) {'):]
        self.assertRegex(back, r'"being held"\);\n        w->step=CG_GOES;\n    \}\n    \*stands=w->step==CG_STANDS;\n', 'a clock that goes again is no longer one that stands')
        self.assertTrue(self.look.endswith('return found==CG_SOON || found==CG_TIMER || found==CG_LINK;\n}'), 'the thread looks again soon only when it is told to')
        self.assertIn('stands:&stands]) next=CG_AGAIN_MS;', function(self.text, 'static int CVClockLook('))

    def test_what_is_done_about_a_lost_tick(self):
        self.assertRegex(self.look, r'found==CG_TIMER\) dispatch_after\(', 'only a new timer makes libdispatch look at its timers again')
        self.assertIn('found==CG_LINK) [self chainAgainSoon];', self.look)
        again = function(self.text, '- (void)chainAgainSoon {')
        self.assertIn('[queue performAfter:0 withBlock:', again)
        after = function(self.text, '- (void)chainAgainAfter:(uint64_t)ran {')
        # no second chain beside one that runs, no new one for a scene that is closed or over, and none when the old tick came meanwhile
        self.assertIn('if (!_chainLinked || _closed || _laterEnded || _chainEpoch!=_laterEpoch || atomic_load(&_clock.ran)!=ran) return;', after)
        self.assertRegex(self.chain, r'gen=\+\+_chainGen; _chainNext=i; _chainEpoch=epoch; _chainLinked=YES; \}\n    __weak', 'a link that is not noted is never hung up anew')
        self.assertIn('_chainGen++;', after)
        self.assertIn('atOnce:YES];', after)
        self.assertIn('if (atOnce) due=0;', self.chain)

    def test_the_host_says_when_its_display_is_held_and_takes_it_back(self):
        look = function(self.text, 'static int CVClockLook(')
        self.assertRegex(look, r'if \(held\) CVWriteFramesStatus\([^;]*CV_CLOCK_FILE[^;]*\); else unlink\(CV_CLOCK_FILE\);')
        # written once and taken away once: with the word lost the page would stay, and a phone that draws again would be called stalled for good
        self.assertRegex(look, r'        if \(held!=said\) \{\n            said=held; char line')
        self.assertRegex(look, r'\n        \}\n        cvClockAskedNS=0;\n        if \(held!=said\)', 'an ask is handed to each scene once: noted anew at each look, it would never be let go')
        self.assertIn('unlink(CV_CLOCK_FILE);', function(self.text, 'static void CVFramesWatchStart(void) {'))
        self.assertEqual(re.findall(r'#define CV_CLOCK_FILE "([^"]+)"', self.text), ['/frames/display-held'])
        self.assertIn('frostline-clock stood n=%u for_ms=%llu went on after=%s', self.look)
        self.assertIn('frostline-clock held for_ms=%llu by=%s', self.look)

    def test_a_render_lane_that_ended_is_said_too(self):
        """an error of the renderer ends its lane for good: the clock ticks on and nothing is drawn, which is the same phone to whoever looks at it"""
        self.assertIn('held|=stands || [scene drawsNoMore];', function(self.text, 'static int CVClockLook('))
        ended = function(self.text, '- (BOOL)drawsNoMore {')
        self.assertIn('!_closed && (_followRenderEnded || _laterEnded)', ended)
        self.assertIn('!kill((pid_t)_child.val[5],0)', ended)   # an app that has ended is said to have ended

    def test_the_way_back_and_the_switch_of_the_test(self):
        self.assertIn('getenv("FROSTLINE_CLOCK_GUARD"); off=e && !strcmp(e,"0");', function(self.text, 'static int CVClockLook('))
        self.assertIn('getenv("FROSTLINE_CLOCK_TEST"); on=e && !strcmp(e,"1");', self.text)
        self.assertIn('if (!want', function(self.text, 'static BOOL CVClockThrowsAway('))
        self.assertRegex(function(self.text, 'static int CVFramesWatchMatch('), r'"clock-test"\) && CVClockTestOn\(\)\) CVClockTestRead\(\);')
        runner = (ROOT / 'runtime/app-runner/run.py').read_text()
        self.assertIn("('FROSTLINE_CLOCK_GUARD', '0', ('DisplayHost',))", runner)
        self.assertIn("('FROSTLINE_CLOCK_TEST', '1', ('DisplayHost',))", runner)


if __name__ == '__main__':
    unittest.main()
