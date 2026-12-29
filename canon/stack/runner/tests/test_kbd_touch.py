"""A letter that a person types as a hardware key while the software keyboard is up gets its touch (runtime/app-runner/ax_lookup_cache.m,
in kbd); a program's does not, and no correction comes of it (runtime/arm-iohid-transport/person_keys.h, in the injector and in kbd).

Apple's typing engine weighs touches. Without one it threw whole words away: "we don't know what they will do" ended as "We don't know"
(MEASURED on 26.5, 22 of 25 sentences; Apple's simulator loses none). With one it corrects words, which a program's text must not
be: on Apple's simulator a UI test's "hello world" stays as it was sent.

The marked part of kbd's source, the injector's word on a plan and the header between them are compiled as they are, as C, against a small
Objective-C runtime, a notifyd of one name and a keyboard daemon that does what Apple's does with a key (READ in TextInputCore 26.5): the
wrapper asks isHardwareKeyboardAutocorrectionEnabled (hardware mode and corrections on), and an input with no touch then goes to
addSynthesizedTouchToInput:keyboardState:. Counted for each input, with and without the mend: its touches, and whether a correction that comes
of it is blocked (shouldBlockAutocorrection:, which Apple's autocorrectionCandidates asks about each).
No Apple frameworks or Darling: that the sentences are whole is a device check. Run:
python3 canon/ci/pr_check.py --local --suite canon/stack/runner --only test_kbd_touch"""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / "runtime/app-runner/ax_lookup_cache.m"
INJECTOR = ROOT / "runtime/arm-iohid-transport/iohid_touch_injector.m"
HEADER = ROOT / "runtime/arm-iohid-transport/person_keys.h"
GESTURE = ROOT / "canon/go/domain/gesture/gesture.go"
BEGIN, END = (
    "static id fl_kbd_get(id o, const char *name)",
    "// end of the touch for keys",
)

NOTIFY = r"""
#include <stdint.h>
#define NOTIFY_STATUS_OK 0
/* notifyd: a state per name, as long as somebody is registered for it; `up` 0 is a launch without services. The display host's own calls
 * fail until it has asked for them (launcher.c turns them off at its start); kbd's do not */
static int notifyd_up = 1, in_display_host, display_host_asked; static uint64_t notifyd_state;
static uint32_t notify_register_check(const char *name, int *token) { (void)name; if (!notifyd_up || (in_display_host && !display_host_asked)) return 9; *token = 3; return 0; }
static uint32_t notify_set_state(int token, uint64_t state) { if (token != 3) return 2; notifyd_state = state; return 0; }
void linux_display_notify_client(int on) { display_host_asked = on; }
static uint32_t notify_get_state(int token, uint64_t *state) { if (token != 3) return 2; *state = notifyd_state; return 0; }
"""

RUNTIME = r"""
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "person_keys.h"
typedef signed char BOOL;
#define YES 1
#define NO 0
typedef struct object *id; typedef const char *SEL; typedef struct class *Class; typedef struct method *Method;
typedef void (*IMP)(void);
struct method { SEL name; IMP imp; };
struct class { const char *name; struct method m[12]; int n; Class super; };
struct object { Class isa; id string, accepted, touch; BOOL backspace, hardware, corrections; int length, touches; id state; };
static struct class classes[6] = {{"TIKeyboardInputManager"}, {"TIKeyboardInput"}, {"TIKeyboardState"}, {"NSString"},
    {"TIKeyboardInputManagerMecabra", .super = &classes[0]}, {"TIKeyboardInputManager_zh", .super = &classes[4]}};
static SEL sel_registerName(const char *n) { return n; }
static Class objc_getClass(const char *n) { for (int i = 0; i < 6; i++) if (!strcmp(classes[i].name, n) && (classes[i].n || classes[i].super)) return &classes[i]; return NULL; }
static Method class_getInstanceMethod(Class c, SEL s) { for (; c; c = c->super) for (int i = 0; i < c->n; i++) if (!strcmp(c->m[i].name, s)) return &c->m[i]; return NULL; }
static Class object_getClass(id o) { return o->isa; }
static Class class_getSuperclass(Class c) { return c->super; }
static IMP method_setImplementation(Method m, IMP i) { IMP was = m->imp; m->imp = i; return was; }
static IMP lookup(id o, SEL s) { Method m = class_getInstanceMethod(o->isa, s); if (!m) { printf("unrecognized selector %s\n", s); exit(3); } return m->imp; }
/* a send is the implementation's own call; a message to nil answers nil and 0, as Objective-C's does */
static void *none(id o, SEL s, ...) { (void)o; (void)s; return NULL; }
static void *send(id o, SEL s, id a, id b) { return o ? ((void *(*)(id, SEL, id, id))lookup(o, s))(o, s, a, b) : none(o, s); }
#define objc_msgSend send
"""

PLAN = r"""
enum { CV_STEP_DOWN = 1, CV_STEP_KEY_DOWN = 5, CV_STEP_KEY_UP = 6 };
struct cv_plan_step { uint32_t kind, arg, reserved; };
struct cv_plan { struct { uint32_t step_count; } header; struct cv_plan_step steps[4]; };
"""

DAEMON = r"""
static id get_string(id o, SEL s) { (void)s; return o->string; }
static id get_accepted(id o, SEL s) { (void)s; return o->accepted; }
static id get_state(id o, SEL s) { (void)s; return o->state; }
static long is_backspace(id o, SEL s) { (void)s; return o->backspace; }
static long is_hardware(id o, SEL s) { (void)s; return o->hardware; }
static long is_corrections(id o, SEL s) { (void)s; return o->corrections; }
static long get_length(id o, SEL s) { (void)s; return o->length; }
static long apple_asks(id o, SEL s) { (void)s; return o->state->hardware && o->state->corrections; }
static int undone;   /* the person has undone this correction before: Apple's own reason to block one */
static long apple_blocks(id o, SEL s, id correction) { (void)o; (void)s; (void)correction; return undone; }
static void apple_touch(id o, SEL s, id input, id state) { (void)o; (void)s; (void)state; input->touches++; }
static void add(int c, const char *name, void *imp) { classes[c].m[classes[c].n++] = (struct method){name, (IMP)imp}; }
/* -[TIKeyboardInputManagerWrapper handleKeyboardInput:...], the part before the key goes to the engine */
static int key(id manager, id input) {
    input->touches = 0;
    if (((BOOL (*)(id, SEL))objc_msgSend)(manager, "isHardwareKeyboardAutocorrectionEnabled") && !input->touch)
        ((void (*)(id, SEL, id, id))objc_msgSend)(manager, "addSynthesizedTouchToInput:keyboardState:", input, manager->state);
    return input->touches;
}
static int blocked(id manager, id correction) { return !class_getInstanceMethod(manager->isa, "shouldBlockAutocorrection:") ? undone : ((BOOL (*)(id, SEL, id))objc_msgSend)(manager, "shouldBlockAutocorrection:", correction); }
int main(int argc, char **argv) {
    const char *missing = argc > 2 ? argv[2] : "";
    notifyd_up = strcmp(missing, "notifyd") != 0;
    const struct { int c; const char *name; void *imp; } all[] = {
        {0, "isHardwareKeyboardAutocorrectionEnabled", apple_asks}, {0, "addSynthesizedTouchToInput:keyboardState:", apple_touch}, {0, "keyboardState", get_state},
        {0, "shouldBlockAutocorrection:", apple_blocks},
        {1, "string", get_string}, {1, "acceptedCandidate", get_accepted}, {1, "isBackspace", is_backspace},
        {2, "autocorrectionEnabled", is_corrections}, {2, "hardwareKeyboardMode", is_hardware}, {3, "length", get_length}};
    for (unsigned i = 0; i < sizeof all / sizeof *all; i++) if (strcmp(all[i].name, missing)) add(all[i].c, all[i].name, all[i].imp);
    if (!strcmp(argv[1], "mended")) fl_kbd_touch_for_keys();
    Class input = &classes[1], text = &classes[3];
    struct object letter = {.isa = text, .length = 1}, word = {.isa = text, .length = 5}, pair = {.isa = text, .length = 2}, finger = {.isa = text}, empty = {.isa = text};
    struct object state = {.isa = &classes[2]}, manager = {.isa = &classes[0], .state = &state};
    struct { const char *name; struct object in; } inputs[] = {{"letter", {.isa = input, .string = &letter}}, {"backspace", {.isa = input, .backspace = YES}},
        {"finger", {.isa = input, .string = &letter, .touch = &finger}}, {"suggestion", {.isa = input, .string = &letter, .accepted = &word}},
        {"emoji", {.isa = input, .string = &pair}}, {"word", {.isa = input, .string = &word}}, {"nothing", {.isa = input}}, {"empty", {.isa = input, .string = &empty}}};
    /* the plans in the order they come: nothing yet, a person's keys, the same person's finger, a program's keys, a person's again */
    const struct { const char *who; struct cv_plan plan; } plans[] = {{"nobody", {{0}}},
        {"person", {{3}, {{CV_STEP_KEY_DOWN, 7 | FL_PERSON_KEY, 4}, {CV_STEP_KEY_UP, 7 | FL_PERSON_KEY, 4}, {CV_STEP_KEY_DOWN, 7 | FL_PERSON_KEY, 5}}}},
        {"person-then-touch", {{1}, {{CV_STEP_DOWN, 0, 0}}}}, {"program", {{2}, {{CV_STEP_KEY_DOWN, 7, 4}, {CV_STEP_KEY_UP, 7, 4}}}},
        {"person-again", {{1}, {{CV_STEP_KEY_DOWN, 7 | FL_PERSON_KEY, 4}}}}};
    for (unsigned p = 0; p < sizeof plans / sizeof *plans; p++) {
        in_display_host = 1; plan_says_whose_keys(&plans[p].plan); in_display_host = 0;
        for (int hardware = 0; hardware < 2; hardware++) for (int corrections = 0; corrections < 2; corrections++) {
            state.hardware = hardware; state.corrections = corrections;
            for (unsigned i = 0; i < sizeof inputs / sizeof *inputs; i++) {
                int touches = key(&manager, &inputs[i].in);
                undone = 0; int now = blocked(&manager, &word); undone = 1; int then = blocked(&manager, &word);
                struct object converting = manager; converting.isa = &classes[5]; undone = 0;
                printf("%s %s %s %s %d %d %d %d\n", plans[p].who, hardware ? "hardware" : "software", corrections ? "on" : "off", inputs[i].name, touches, now, then,
                    blocked(&converting, &word));
            }
        }
    }
    return fl_key_page(7 | FL_PERSON_KEY) == 7 ? 0 : 4;
}
"""

Case = tuple[str, str, bool, bool]
KEYS = ("letter", "backspace")


def apple(case: Case) -> tuple[int, int]:
    """Apple's own daemon: a touch with a hardware keyboard and corrections on, for all that has none; no correction blocked."""
    _, name, hardware, corrections = case
    return int(hardware and corrections and name != "finger"), 0


@unittest.skipUnless(SOURCE.is_file(), "runtime sources are outside this copy")
class KbdTouch(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        compiler = shutil.which("clang") or shutil.which("cc")
        if not compiler:
            raise unittest.SkipTest("no C compiler")
        cls.source, injector = SOURCE.read_text(), INJECTOR.read_text()
        begin = injector.index("static void plan_says_whose_keys(")
        said = injector[begin : injector.index("\n}\n", begin) + 3]
        part = cls.source[cls.source.index(BEGIN) : cls.source.index(END)]
        cls.dir = tempfile.TemporaryDirectory()
        folder = Path(cls.dir.name)
        (folder / "notify.h").write_text(NOTIFY)
        (folder / "t.c").write_text(RUNTIME + PLAN + said + part + DAEMON)
        cls.program = folder / "t"
        flags = ["-std=gnu11", "-g", "-fsanitize=address"]
        subprocess.run(
            [
                compiler,
                *flags,
                f"-I{folder}",
                f"-I{HEADER.parent}",
                "-o",
                str(cls.program),
                str(folder / "t.c"),
            ],
            check=True,
            capture_output=True,
            text=True,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.dir.cleanup()

    def rows(self, *words: str) -> tuple[dict[Case, tuple[int, int]], str]:
        done = subprocess.run(
            [str(self.program), *words],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        rows = {}
        for line in done.stdout.splitlines():
            who, mode, corrections, name, *counts = line.split()
            touches, blocked, undone, conversion = counts
            case = who, name, mode == "hardware", corrections == "on"
            rows[case] = int(touches), int(blocked)
            self.assertEqual(undone, "1", "what the person has undone stays blocked")
            self.assertEqual(conversion, "0", "Chinese letters become no words")
        self.assertEqual(len(rows), 160)
        return rows, done.stderr

    def test_apple_makes_none_for_a_key_while_the_software_keyboard_is_up(self) -> None:
        rows, _ = self.rows("apple")
        self.assertEqual(rows, {case: apple(case) for case in rows})
        self.assertEqual(rows["person", "letter", False, True], (0, 0))

    def test_a_persons_key_gets_one_touch_and_a_programs_is_not_corrected(self) -> None:
        rows, said = self.rows("mended")
        for case, got in rows.items():
            who, name, hardware, corrections = case
            want = apple(case)
            if not hardware and corrections and name in KEYS:
                want = (1, 0) if who.startswith("person") else (0, 1)
            self.assertEqual(got, want, case)
        self.assertIn("frostline-kbd-touch on", said)

    def test_without_notifyd_every_key_is_a_programs(self) -> None:
        rows, said = self.rows("mended", "notifyd")
        self.assertEqual(said.count("frostline-keys no word to the keyboard"), 1)
        for case, got in rows.items():
            _, name, hardware, corrections = case
            program = not hardware and corrections and name in KEYS
            self.assertEqual(got, (0, 1) if program else apple(case), case)

    def test_another_textinputcore_is_left_alone(self) -> None:
        for name in (
            "keyboardState",
            "shouldBlockAutocorrection:",
            "autocorrectionEnabled",
            "hardwareKeyboardMode",
            "acceptedCandidate",
            "isBackspace",
            "string",
        ):
            with self.subTest(missing=name):
                rows, said = self.rows("mended", name)
                self.assertIn("frostline-kbd-touch off", said)
                self.assertEqual(rows["person", "letter", False, True], (0, 0))

    def test_the_keyboard_daemon_alone_puts_it_in_before_the_first_key(self) -> None:
        start = self.source.index("static void fl_kbd_warm_init(void) {")
        body = self.source[start : self.source.index("\n}\n", start)]
        self.assertLess(
            body.index('strcmp(prog, "kbd")) return;'),
            body.index("fl_kbd_touch_for_keys();"),
        )
        self.assertLess(
            body.index("fl_kbd_touch_for_keys();"),
            body.index('getenv("LINUX_DISPLAY_KBD_WARM")'),
        )

    def test_the_injector_says_it_before_the_first_key_and_sends_the_bare_page(
        self,
    ) -> None:
        text = INJECTOR.read_text()
        run = text[text.index("static int run_plan(") :]
        self.assertLess(
            run.index("plan_says_whose_keys(plan);"), run.index("make_key(context")
        )
        self.assertEqual(
            re.findall(r"make_key\(context, (\w+\(?[^,]*),", text),
            ["fl_key_page(s->arg)"],
        )

    def test_a_ui_tests_keys_are_a_programs_whoever_typed_before(self) -> None:
        text = INJECTOR.read_text()
        for event, sent in (
            ("else if(type==3){", "event=make_key("),
            ("else if(type==30){", "event=keyboard_attributes("),
        ):
            with self.subTest(event=event):
                branch = text[text.index(event) :]
                branch = branch[: branch.index(sent)]
                self.assertEqual(branch.count("fl_person_keys_say(0);"), 1)

    def test_the_command_line_marks_a_persons_key_with_the_same_number(self) -> None:
        number = re.search(r"#define FL_PERSON_KEY (0x[0-9a-f]+)u", HEADER.read_text())
        go = re.search(r"personKey = (0x[0-9a-f]+)", GESTURE.read_text())
        self.assertIsNotNone(number)
        self.assertIsNotNone(go)
        self.assertEqual(int(number[1], 16), int(go[1], 16))


if __name__ == "__main__":
    unittest.main()
