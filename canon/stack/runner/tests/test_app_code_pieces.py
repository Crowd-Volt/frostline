"""What an app gets from us with the observer, and what it gets without: an app's code also runs where no observer is loaded.

A normal start loads LinuxUIObserver.dylib into the app. The app under a UI test and an app's extension do not get it (two observers would
answer the same questions about the screen); other libraries stand in for it there. A piece that was only added to the observer is
missing there, and nobody sees it: for months every `Task.sleep` returned at once under a UI test. So the link steps of
runtime/app-runner/run.py are read here and compared with the tables below. A new piece of the observer goes into a list in run.py
(APP_CODE_PIECES, APP_SCREEN_PIECES), or into the tables with the reason why the others do without it."""

import ast
import unittest
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
RUN = REPO / "runtime/app-runner/run.py"
OBSERVER = "LinuxUIObserver.dylib"
UI_TEST = (  # launcher.c gives these to the app under a UI test
    "FrostlineHostedTree.dylib",
    "FrostlineAppGroups.dylib",
    "FrostlineShareSheet.dylib",
    "FrostlineStatusBar.dylib",
)
EXTENSION = ("FrostlineXPCServiceRole.dylib", "FrostlineHostedTree.dylib")

OBJECTS = ("obj", "objs", "objects")  # how the runner names what it links

TOOL = "answers or records for our own commands, which ask the test runner's app here"
OPEN = "open: "  # the app may be worse off there: what the piece mends, by its own header; not measured without it
# a piece of the observer -> why the app under a UI test does without it
NOT_UNDER_A_UI_TEST = {
    "ui_observer.m": TOOL,
    "input_observer.m": TOOL,
    "hid_receipts.m": TOOL,
    "diag_hooks.m": TOOL,
    "glass_probe.m": TOOL,
    "frame_clock_probe.m": TOOL,
    "motion_sim.m": OPEN + "`frostline device motion` does not reach it",
    "gradient_space.m": OPEN + "a SwiftUI gradient is paler than on a Mac",
    "ci_context.m": OPEN + "a CIContext is nil when Core Image has no GPU",
    "rb_shadow_guard.m": OPEN + "a shadow that shrinks to nothing can take gigabytes",
    "gl_texture_limit.m": OPEN + "a texture above 4096 pixels is black without Metal",
    "gl_clip_edge.m": OPEN + "OpenGL ES drops a polygon at the edge of the screen",
    "sk_metal_switch.m": OPEN + "SceneKit has no SpriteKit overlay without Metal",
    "vmc_qos_guard.m": OPEN + "a video that falls behind stops for good",
    "iosurface_oneway.m": OPEN + "a video has fewer pictures a second",
    "skia_fallback.m": OPEN + "React Native Skia throws when there is no Metal",
    "skia_raster_bg.mm": OPEN + "React Native Skia throws when there is no Metal",
}
# and why an app's extension does without it, where the reason is another one
NOT_IN_AN_EXTENSION = NOT_UNDER_A_UI_TEST | {
    "share_sheet.m": OPEN + "not looked at: a share sheet from within an extension",
    "extension_registry.m": OPEN + "not looked at: an extension that looks for others",
    "status_bar.m": "the app around it has the status bar",
    "app_groups.m": OPEN + "not looked at: the folder that an app shares with it",
}


def linked(text: str) -> dict[str, set[str]]:
    """library -> the sources of the objects in its link step, read from the runner's code"""
    nodes = sorted(
        (n for n in ast.walk(ast.parse(text)) if hasattr(n, "lineno")),
        key=lambda n: (n.lineno, n.col_offset),
    )
    named = defaultdict(
        list
    )  # name -> [(line, value)] of `a = x`, `a += x`, `a.append(x)`
    names_in = {}  # function -> the sources that its text names
    links, made, by_helper = [], defaultdict(list), set()

    def source(
        e: ast.AST, line: int
    ) -> str | None:  # SRC / 'folder/name.m', or a name for it
        if isinstance(e, ast.Name):
            before = [(at, v) for at, v in named[e.id] if at <= line]
            return source(before[-1][1], before[-1][0] - 1) if before else None
        if isinstance(e, ast.BinOp) and isinstance(e.right, ast.Constant):
            return Path(str(e.right.value)).name
        return None

    def sources(e: ast.AST) -> set[str]:
        return {
            Path(n.value).name
            for n in ast.walk(e)
            if isinstance(n, ast.Constant) and str(n.value).endswith((".m", ".mm"))
        }

    for n in nodes:
        if isinstance(n, ast.FunctionDef):
            names_in[n.name] = sources(n)
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                pair = isinstance(t, ast.Tuple) and isinstance(n.value, ast.Tuple)
                for a, v in zip(t.elts, n.value.elts) if pair else [(t, n.value)]:
                    if isinstance(a, ast.Name):
                        named[a.id].append((n.lineno, v))
        elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
            named[n.target.id].append((n.lineno, n.value))
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            if (
                n.func.id == "observer_o2"
            ):  # compiles its source and links it into the observer
                by_helper |= sources(n)
            elif n.func.id == "provider_dylib":
                links.append(
                    (ast.literal_eval(n.args[2]), n.lineno, [n.args[1], *n.args[5:]])
                )
        elif isinstance(n, ast.Call) and getattr(n.func, "attr", "") in (
            "append",
            "extend",
        ):
            if isinstance(n.func.value, ast.Name) and n.args:
                named[n.func.value.id].append((n.lineno, n.args[0]))
        elif isinstance(n, ast.List):
            words = [getattr(x, "value", None) for x in n.elts]
            if "-c" in words and "-o" in words and isinstance(n.elts[-1], ast.Name):
                made[n.elts[-1].id].append(
                    (n.lineno, source(n.elts[words.index("-c") + 1], n.lineno))
                )
            elif "-install_name" in words:
                path = words[words.index("-install_name") + 1]
                if isinstance(path, str):
                    links.append(
                        (Path(path).name, n.lineno, n.elts[words.index(path) + 1 :])
                    )

    def objects(e: ast.AST, line: int, seen: set[str]) -> set[str]:
        out = set()
        for n in ast.walk(e):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
                if n.func.id == "app_code_objects":
                    for x in ast.walk(n.args[3]):  # APP_CODE_PIECES | APP_SCREEN_PIECES
                        if isinstance(x, ast.Name):
                            out |= {k.value for k in named[x.id][0][1].keys}
                elif n.func.id == "compile_glass_observers":
                    out |= names_in[n.func.id]
            elif (
                isinstance(n, ast.Name) and n.id not in seen and n.id.endswith(OBJECTS)
            ):
                seen.add(n.id)
                got = [s for at, s in made[n.id] if at <= line and s]
                if (
                    got
                ):  # skia_obj has two sources, one for apps that bring Skia's headers
                    out |= set(got) if n.id == "skia_obj" else {got[-1]}
                else:
                    for at, v in named[n.id]:
                        if at <= line:
                            out |= objects(v, line, seen)
        return out

    found = defaultdict(set)
    for name, line, parts in links:
        for part in parts:
            found[name] |= {
                s for s in objects(part, line, set()) if s.endswith((".m", ".mm"))
            }
    found[OBSERVER] |= by_helper
    return found


class AppCodePieces(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.linked = linked(RUN.read_text())

    def test_every_difference_is_written_down(self) -> None:
        observer = self.linked[OBSERVER]
        for where, libraries, table in (
            ("under a UI test", UI_TEST, NOT_UNDER_A_UI_TEST),
            ("in an extension", EXTENSION, NOT_IN_AN_EXTENSION),
        ):
            there = set().union(*(self.linked[x] for x in libraries))
            with self.subTest(where):
                self.assertEqual(sorted(observer - there), sorted(table))

    def test_what_an_app_needs_everywhere_is_everywhere(self) -> None:
        for library in OBSERVER, *EXTENSION:
            with self.subTest(library):
                self.assertLessEqual(
                    {"log_objects.m", "swift_deadline.m"}, self.linked[library]
                )

    def test_they_stand_in_front_of_what_starts_threads_while_a_library_loads(
        self,
    ) -> None:
        run = RUN.read_text()
        self.assertIn("objs = [*more, obj]", run)
        self.assertIn("'/bin/' + name, *objs, '-o', lib", run)
        self.assertIn("['-lobjc', '-framework', 'Foundation'], xa_objs)", run)
        self.assertIn("ht_objs, ht_fw = app_code_objects('hosted',", run)
        self.assertIn("FrostlineHostedTree.dylib', *ht_objs, '-o', ht_lib", run)

    def test_a_piece_in_two_libraries_works_once(self) -> None:
        """an extension loads both libraries"""
        both = set.intersection(*(self.linked[x] for x in EXTENSION))
        self.assertTrue(both)
        for piece in both:
            text = (REPO / "runtime/linux-ui-observer" / piece).read_text()
            with self.subTest(piece):
                self.assertIn("FL_FIRST_COPY(", text)
                self.assertIn("!fl_first_copy()", text)


if __name__ == "__main__":
    unittest.main()
