"""A phone with two screens is folded while its app runs: what DisplayHost's scene host (host_scene.m) sends the app. host_scene.m is
Objective-C against Apple's frameworks, so this reads the source for what must not drift: the app gets everything of the other screen in ONE
update of its scene's settings, the hinge reaches only an app that listens to it, and a phone with one screen takes none of these ways."""

import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_scene_followers import function

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "runtime/app-runner"))
import device_profile  # noqa: E402

SOURCE = (ROOT / "runtime/arm-frontboard-provider/host_scene.m").read_text()
OUTPUT = (ROOT / "runtime/arm-genuine-ca/genuine_ca_output.m").read_text()


class TwoScreensScene(unittest.TestCase):
    def test_the_other_screen_comes_in_one_update(self) -> None:
        """opening after its rules (insets, bars, size classes), which SpringBoard sends on the old screen still; closing with them, or
        the app hears nothing of its new size classes before they are there"""
        go = function(SOURCE, "- (int)goToScreen:")
        self.assertEqual(go.count("sendSceneSettings:"), 2)
        rules = go.index("sendSceneSettings:")
        sent = go.index("sendSceneSettings:", rules + 1)
        self.assertLess(go.index("CVGrantScreen(next,s)"), rules)
        self.assertIn("if (other && resolved && !ruled && !(was && was->w>s->w)) {", go[:rules])
        self.assertIn("continue;", go[rules:sent])
        for part in (
            "setDisplayConfiguration:_sceneDisplay",
            "setFrame:CGRectMake(0,0,s->w,s->h)",
            "setInterfaceOrientation:want",
            "CVStandOnScreen(next,s,want,across,spec)",
            "CVSetHinge(next,CVHingeAt(at))",
        ):
            self.assertIn(part, go[rules:sent])

    def test_nobody_waits_for_the_picture_of_an_app_behind_the_home_screen(self) -> None:
        """it moves, and draws when it comes back: folding there took 2.6 s and was told as a failure"""
        take = function(SOURCE, "+ (void)takePosture:")
        self.assertIn("if (r==1) { sent++; front+=[scene inFront]; if (!stands) stands=[scene stands]; }", take)
        self.assertLess(take.index("int shown=sent && !front;"), take.index("i<500 && !shown"))
        self.assertIn("isForeground", function(SOURCE, "- (BOOL)inFront "))

    def test_the_keyboard_stays_when_its_place_goes_with_the_other_screens(self) -> None:
        """UIKit takes the one placeholder of the scene away with the other screen's keyboard window; the arbiter still names this one's"""
        capture = function(SOURCE, "- (int)captureOwnedSnapshot:")
        self.assertRegex(
            capture,
            r"kc && i && !placed && _ownedKeyboardOurs && i<CVGCAOwnedPortraitMaxLayers\)"
            r" \{ snap\.layers\[i\]=cvKeyboardLayer\(kc,1e7,i\); i\+\+; \}\n\s+snap\.count=",
        )
        self.assertIn("i++; placed=YES;", capture)
        # whose it is belongs to the epoch, as the context does: asked live, a keyboard that went stopped the display for good
        self.assertIn("_ownedKeyboardContext=kc; _ownedKeyboardOurs=cvKeyboardOfFoldingApp((pid_t)_child.val[5]); [self ownedBeginUpdate];", capture)
        self.assertEqual(SOURCE.count("cvKeyboardOfFoldingApp("), 2)
        ours = function(SOURCE, "static BOOL cvKeyboardOfFoldingApp(")
        self.assertIn("if (fl_screens(NULL)) of=", ours)  # a phone with one screen: as before
        self.assertIn("return of && atomic_load(of)==pid;", ours)
        arbiter = (ROOT / "runtime/arm-display/keyboard_arbiter.m").read_text()
        said = function(arbiter[arbiter.index("@implementation FLKeyboardArbiter") :], "- (void)setWindowContextID:")
        self.assertLess(said.index("if (value) atomic_store(&frostline_keyboard_context_pid"), said.index("atomic_exchange(&frostline_keyboard_context_id"))

    def test_the_hinge_reaches_only_an_app_that_listens(self) -> None:
        """each time the app's client settings change it is asked again; a phone with one screen leaves at the first line"""
        changes = re.findall(
            r"(?<![\w.])_clientSettings=(?:updated|\[\[parameters clientSettings\] copy\]);.*",
            SOURCE,
        )
        self.assertEqual(len(changes), 3)
        for line in changes:
            self.assertIn("[self screenAsked];", line)
        screen = function(SOURCE, "- (void)screenAsked {")
        self.assertEqual(
            [line.strip() for line in screen[1:].strip().split("\n")][:2],
            ["if (!fl_screens(NULL)) return;", "[self hingeAsked]; [self clockAsked];"],
        )
        asked = function(SOURCE, "- (void)hingeAsked {")
        self.assertIn("if (wants==_hingeWanted) return;", asked)
        self.assertIn("if (hinge) CVSetHinge(", function(SOURCE, "- (int)goToScreen:"))
        # taken back when the last listener has gone, as Apple's host does
        self.assertIn(
            "state=wants ? CVHingeAt(at) : nil;",
            function(SOURCE, "- (BOOL)sayHinge:(const fl_posture *)at completion:"),
        )

    def test_the_hinge_moves_only_for_an_app_that_listens(self) -> None:
        fold = function(
            SOURCE, "+ (void)takePosture:(const fl_posture *)asked good:(int)good {"
        )
        self.assertIn(
            "steps=listen.count ? (int)lround(fabs(way)/M_PI*CV_FOLD_STEPS) : 0;", fold
        )
        self.assertEqual(
            fold.count("go(&at);") + fold.count("go(asked);"), 2
        )  # one of the two, never both
        self.assertIn("if (!there) go(asked);", fold)

    @unittest.skipUnless(shutil.which("cc"), "no host cc")
    def test_the_hinge_says_partly_open_where_apples_does(self) -> None:
        """MEASURED on Apple's simulator, a fold of 0.6 s: opening from 18 degrees on, shut again at 64, flat from 175"""
        found = re.search(r"^static int CVHingeStatusAt\(.*$", SOURCE, re.M)
        assert found
        with tempfile.TemporaryDirectory() as tmp:
            text = Path(tmp) / "h.c"
            text.write_text(
                "#include <math.h>\n#include <stdio.h>\ntypedef int BOOL;\n"
                + found.group(0)
                + "\nint main(void){for(int way=1;way>=0;way--)for(int d=0;d<=180;d++)"
                'printf("%d",CVHingeStatusAt((d+.5)*M_PI/180,way));return 0;}\n'
            )
            subprocess.run(
                ["cc", str(text), "-o", str(text.with_suffix("")), "-lm"], check=True
            )
            said = subprocess.run(
                [str(text.with_suffix(""))], capture_output=True, text=True, check=True
            ).stdout
        self.assertEqual(said[:181], "1" * 18 + "2" * 157 + "3" * 6)
        self.assertEqual(said[181:], "1" * 64 + "2" * 111 + "3" * 6)

    @unittest.skipUnless(shutil.which("cc"), "no host cc")
    def test_quartzcore_draws_into_a_picture_of_the_lit_screens_size(self) -> None:
        """a blur reads past the edge it lies on: with rows of the framebuffer there that no layer draws, the smaller screen of a phone
        that folds had a black wedge beside its keyboard (MEASURED). The output's own method, with plain C for Apple's parts."""
        take = "- (BOOL)takeBuffer:(NSError **)error {"
        body = (
            function(OUTPUT, take).replace("![self packed:error]", "0").replace('@"', '"')
        )
        text = f"""#include <stdio.h>
#include <stdlib.h>
#include <errno.h>
#include "screen_geometry.h"
static uint32_t _lentWidth=669,_lentHeight=951,_width,_height,made,gone;static void *_buffer;
static void *make(uint32_t w,uint32_t h){{made++;printf("%ux%u ",w,h);return &made;}}
static int type(void){{return 7;}}
static struct{{void *(*createBuffer)(uint32_t,uint32_t);int (*bufferType)(void);}} _api={{make,type}};
#define CFRelease(b) (gone++)
#define CFGetTypeID(b) 7
#define YES 1
#define fail(e,n,t) 0
{chr(10).join(re.findall(r"^static uint32_t cvLit[WH].*$", OUTPUT, re.M))}
static int take(void *error){body}
int main(void){{int ok=take(0);fl_screen_light(669,951);ok+=take(0);fl_screen_light(466,678);ok+=take(0);
printf("%d %u %u %ux%u",ok,made,gone,_width,_height);return 0;}}
"""
        folds = device_profile.env(
            device_profile.load(ROOT / "canon/stack/devices/iphone-duo-closed.json")
        )
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "b.c"
            source.write_text(text)
            program = str(source.with_suffix(""))
            subprocess.run(
                ["cc", "-I", str(ROOT / "runtime/arm-display"), str(source)]
                + ["-o", program, "-lm"],
                check=True,
            )

            def says(env: dict) -> str:
                return subprocess.run(
                    [program], env=env, capture_output=True, text=True, check=True
                ).stdout

            self.assertEqual(
                says({k: str(v) for k, v in folds.items()}),
                "466x678 669x951 466x678 3 3 2 466x678",
            )
            self.assertEqual(says({}), "669x951 " * 3 + "3 3 2 669x951")
        lit = OUTPUT.index("fl_screen_light(lit->w,lit->h);")
        self.assertIn("[self takeBuffer:error]", OUTPUT[lit : lit + 300])

    def test_what_an_app_supports_is_known_without_its_word(self) -> None:
        """an app that was started on the inner screen never says which ways it stands (MEASURED 24B91016s: 0); folded, the phone goes by what
        its Info.plist lists"""
        known = function(SOURCE, "- (unsigned long)orientationsOf:(id)client {")
        self.assertLess(
            known.index("if (mask || !fl_screens(NULL)) return mask;"),
            known.index('getenv("FROSTLINE_SCENE_ORIENTATIONS")'),
        )
        for asks in (
            "- (int)goToScreen:",
            "- (void)applyDeviceOrientation:(long)device {",
        ):
            self.assertIn("[self orientationsOf:client]", function(SOURCE, asks))
        run = (ROOT / "runtime/app-runner/run.py").read_text()
        self.assertEqual(run.count("listed_orientations(record["), 1)
        self.assertEqual(
            run.count("listed_orientations(orient))"), 1
        )  # and the app a warm phone gets
        text = run[run.index("def listed_orientations(launch):") :]
        scope: dict = {}
        exec(text[: text.index("\n\n\n")], scope)  # noqa: S102  the runner's own four lines
        listed = scope["listed_orientations"]
        self.assertEqual(
            [
                listed(x)
                for x in ({}, {"supported": [1]}, {"supported": [4, 3, 1, 2, 1]})
            ],
            ["0x1a", "0x2", "0x1e"],
        )

    def test_the_hinge_says_what_the_posture_says(self) -> None:
        now = function(SOURCE, "static id CVHingeAt(const fl_posture *at)")
        self.assertIn("now.angle*180/M_PI", now)
        self.assertIn("values[3]={now.status,0,0};", now)
        self.assertIn("if (!now.screen ||", now)


# The scene host's own lines as plain C: what is Apple's or another file's stands in for itself, and a fold comes where the test says.
COMING_UP = r"""
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include "screen_geometry.h"
#undef FL_POSTURE_FILE
#define FL_POSTURE_FILE "posture"
#define YES 1
#define NO 0
#define nil 0
#define st_mtimespec st_mtim
typedef int BOOL;
static const fl_screen_row *rows, *cvLit, *_sceneScreen;
static long _launchOrientationOverride;
static BOOL _screenPending = YES;
static const char *_regionsPending = "division:334.5,0,0,951";   // as the scene was made
static fl_posture now;
static fl_posture *CVPostureNow(void) { return &now; }
static const fl_screen_row *CVScreenGranted(void) { return cvLit; }
static long CVLaunchInterfaceOrientation(void) { return 1; }
static void fold(int seq, int k, const char *regions) { now.seq = seq; now.screen = cvLit = &rows[k]; strcpy(now.regions, regions); }
static int folds;   // that come while the scene is sent to its screen
static void go(const fl_screen_row *s, const char *regions) {
    printf("%dx%d %s;", s->w, s->h, regions);
    if (folds-- > 0) fold(100 + folds, 0, "");
}
static void follow(void) {}
static void applySceneRegions(const char *spec) { printf("regions %s;", spec); }
static void CVWriteFramesStatus(const char *a, const char *b, const char *line, int l, size_t n) { (void)a, (void)b, (void)l, (void)n; printf("told %s", line); }
static void take(const fl_posture *asked, int good) { printf("taken %llu %d\n", asked->seq, good); }
static void put(int seq) {
    FILE *f = fopen("posture.new", "w");
    fprintf(f, "seq=%d posture=half screen=3 hinge=2,1.5708 regions=division:334.5,0,0,951\n", seq); fclose(f); rename("posture.new", "posture");
}
static void comes_up(void) COMES_UP
static long stands(void) STANDS
SEEN
static void look(void) LOOK
int main(int argc, char **argv) {
    fl_screens(&rows);
    if (!strcmp(argv[1], "up")) {
        fold(1, 1, "division:334.5,0,0,951"); folds = !strcmp(argv[2], "meanwhile");
        if (!strcmp(argv[2], "before")) fold(2, 0, "");
        comes_up(); return 0; }
    if (!strcmp(argv[1], "stands")) { cvLit = _sceneScreen = &rows[1]; long before = stands(); cvLit = &rows[0]; return printf("%ld %ld", before, stands()) < 0; }
    put(1); fl_posture_read(open(FL_POSTURE_FILE, FL_POSTURE_OPEN), &now);   // the first scene is made
    if (argc > 2) put(2);                                                       // folded before that scene is up
    begin(); look(); look(); put(3); look();
    return 0;
}
"""


@unittest.skipUnless(shutil.which("cc"), "no host cc")
class ComingUp(unittest.TestCase):
    """a fold while an app starts"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        plain = [
            (r"@synchronized\((?:self|\[CVFrontBoardHostScene class\])\)", ""),
            (r"\[self followPosture\]", "follow()"),
            (r"\[self applySceneRegions:pending\]", "applySceneRegions(pending)"),
            (
                r"\[self goToScreen:(.+?) regions:(.+?) hinge:NULL completion:nil\]",
                r"go(\1,\2)",
            ),
            (
                r"\[CVFrontBoardHostScene takePosture:&asked good:good\]",
                "take(&asked,good)",
            ),
            (r"@(?=[(\"])", ""),
            (r"NSString \*", "const char *"),
            (r"__block ", ""),
        ]

        def as_c(text: str) -> str:
            for old, new in plain:
                text = re.sub(old, new, text)
            return text

        follow = function(SOURCE, "- (void)followPosture {")
        handler = 'CVSceneFileFollow(q,&cvSceneKickPosture,"posture",^{'
        before = follow[follow.index("__block struct timespec") : follow.index(handler)]
        names, _, looked = before.partition("\n")
        text = COMING_UP
        for name, body in {
            "COMES_UP": function(SOURCE, "- (void)applyPendingSceneRegions {"),
            "STANDS": function(SOURCE, "- (long)launchOrientation {"),
            "SEEN": f"static {names.replace('; ', '; static ')}\nstatic void begin(void) {{ {looked} }}",
            "LOOK": function(follow, handler),
        }.items():
            text = re.sub(rf"\b{name}\b", lambda _, body=body: as_c(body), text)
        source = Path(cls.tmp.name) / "up.c"
        source.write_text(text)
        cls.program = source.with_suffix("")
        subprocess.run(
            ["cc", "-D_GNU_SOURCE", "-I", str(ROOT / "runtime/arm-display"), source]
            + ["-o", cls.program, "-lm"],
            check=True,
        )
        cls.duo = device_profile.env(
            device_profile.load(ROOT / "canon/stack/devices/iphone-duo.json")
        )

    def says(self, *words: str) -> str:
        return subprocess.run(
            [self.program, *words],
            env={k: str(v) for k, v in self.duo.items()},
            cwd=self.tmp.name,
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def test_an_app_gets_the_regions_of_the_screen_it_comes_up_on(self) -> None:
        """also when the phone was folded after its scene was made"""
        self.assertEqual(self.says("up", "unfolded"), "669x951 division:334.5,0,0,951;")
        self.assertEqual(self.says("up", "before"), "466x678 ;")

    def test_a_fold_while_the_app_is_sent_to_its_screen_has_the_last_word(self) -> None:
        self.assertEqual(
            self.says("up", "meanwhile"),
            "669x951 division:334.5,0,0,951;466x678 ;",
        )
        up = function(SOURCE, "- (void)applyPendingSceneRegions {")
        self.assertLess(up.index("[self followPosture]"), up.index("goToScreen:"))

    def test_a_posture_written_while_the_first_app_starts_is_taken(self) -> None:
        """the one of the start is only answered, and each is looked at once"""
        told = "told seq=1 scenes=0 sent=0 applied=0 failed=0 shown=0 ms=0 stands=0\n"
        self.assertEqual(self.says("look"), told + "taken 3 1\n")
        self.assertEqual(self.says("look", "folded"), "taken 2 1\ntaken 3 1\n")

    def test_a_scene_is_made_for_one_screen_though_the_phone_folds_meanwhile(
        self,
    ) -> None:
        self.assertEqual(self.says("stands"), "4 4")
        self.assertEqual(
            len(re.findall(r"(?<!id )\b_sceneDisplay=", SOURCE)),
            len(re.findall(r"\b_sceneScreen=", SOURCE)),
        )


if __name__ == "__main__":
    unittest.main()
