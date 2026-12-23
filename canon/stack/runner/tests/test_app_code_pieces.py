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

ITS_OWN = "xpc_service_role.m"  # starts an extension: an app has no use for it
GLASS = "compile_glass_observers"  # a function of the runner that gives back objects for the observer

TOOL = "answers or records for our own commands, which ask the test runner's app here"
OPEN = "open: "  # the app may be worse off there: what the piece mends, by its own header; not measured without it
# a piece of the observer -> why the app under a UI test does without it
NOT_UNDER_A_UI_TEST = {
    "ui_observer.m": TOOL,
    "input_observer.m": TOOL,
    "hid_receipts.m": TOOL,
    "diag_hooks.m": TOOL,
    "glass_probe.m": TOOL,
    "js_console.m": TOOL,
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


class Links:
    """what the runner's code links into each library: `found` has library -> sources, `lost` what no source could be found for"""

    def __init__(self, text: str) -> None:
        self.nodes = [n for n in ast.walk(ast.parse(text)) if hasattr(n, "lineno")]
        self.nodes.sort(key=lambda n: (n.lineno, n.col_offset))
        self.functions = [n for n in self.nodes if isinstance(n, ast.FunctionDef)]
        self.named = defaultdict(
            list
        )  # name -> [(line, value)]: `a = x`, `a += x`, `a.append(x)`
        self.made = defaultdict(list)  # name -> [(line, source)]: `-c source -o name`
        self.links = []  # (library, line, what stands in its link)
        self.found, self.lost = defaultdict(set), defaultdict(set)
        for n in self.nodes:
            self.note(n)
        for library, line, parts in self.links:
            for part in parts:
                self.trace(library, part, line, set())

    def note(self, n: ast.AST) -> None:
        if isinstance(n, ast.Assign):
            for t in n.targets:
                pair = isinstance(t, ast.Tuple) and isinstance(n.value, ast.Tuple)
                for a, v in zip(t.elts, n.value.elts) if pair else [(t, n.value)]:
                    a = a.value if isinstance(a, ast.Subscript) else a  # `a[:0] = x`
                    if isinstance(a, ast.Name):
                        self.named[a.id].append((n.lineno, v))
        elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
            self.named[n.target.id].append((n.lineno, n.value))
        elif (
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id == "provider_dylib"
        ):
            library = ast.literal_eval(
                n.args[2]
            )  # role, source, library, flags, libraries, more
            self.links.append((library, n.lineno, n.args[5:]))
            self.found[library].add(self.source(n.args[1], n.lineno))
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.args:
            if n.func.attr in ("append", "extend", "insert") and isinstance(
                n.func.value, ast.Name
            ):
                self.named[n.func.value.id].append((n.lineno, n.args[-1]))
        elif isinstance(n, ast.List):
            words = [getattr(x, "value", None) for x in n.elts]
            if "-c" in words and "-o" in words and isinstance(n.elts[-1], ast.Name):
                source = self.source(n.elts[words.index("-c") + 1], n.lineno)
                self.made[n.elts[-1].id].append((n.lineno, source))
            elif "-install_name" in words:
                at = words.index("-install_name") + 1
                if isinstance(words[at], str):
                    out = words.index("-o", at)
                    parts = n.elts[at + 1 : out] + n.elts[out + 2 :]
                    self.links.append((Path(words[at]).name, n.lineno, parts))

    def seen_from(self, entries: list, line: int) -> list:
        """those of ENTRIES that come before LINE, in the same function or in one around it"""
        return [
            (at, v)
            for at, v in entries
            if at <= line
            and all(
                f.lineno <= line <= f.end_lineno
                for f in self.functions
                if f.lineno <= at <= f.end_lineno
            )
        ]

    def source(self, e: ast.AST, line: int) -> str | None:
        """SRC / 'folder/name.m', or a name for it"""
        if isinstance(e, ast.Name) and (
            before := self.seen_from(self.named[e.id], line)
        ):
            return self.source(before[-1][1], before[-1][0] - 1)
        if isinstance(e, ast.BinOp) and isinstance(e.right, ast.Constant):
            return Path(str(e.right.value)).name
        return None

    def trace(self, library: str, e: ast.AST, line: int, seen: set[str]) -> None:
        """the sources behind E, an expression in LIBRARY's link step; a shape this does not know is `lost`"""
        found, lost = self.found[library], self.lost[library]
        inside = ()
        if isinstance(e, ast.Constant) and not str(e.value).endswith((".o", ".a")):
            return  # a flag
        if isinstance(e, ast.Starred):
            inside = (e.value,)
        elif isinstance(e, (ast.List, ast.Tuple)):
            inside = e.elts
        elif isinstance(e, ast.BinOp) and isinstance(e.op, ast.Add):
            inside = (e.left, e.right)
        elif isinstance(e, ast.IfExp):
            inside = (e.body, e.orelse)
        elif (
            isinstance(e, ast.Call)
            and isinstance(e.func, ast.Name)
            and e.func.id == "app_code_objects"
        ):
            for x in ast.walk(e.args[3]):  # APP_CODE_PIECES | APP_SCREEN_PIECES
                if isinstance(x, ast.Name):
                    found |= {k.value for k in self.named[x.id][0][1].keys}
        elif (
            isinstance(e, ast.Call)
            and isinstance(e.func, ast.Name)
            and e.func.id == GLASS
        ):
            found |= self.names_in(next(f for f in self.functions if f.name == GLASS))
        elif (
            isinstance(e, ast.Name) and e.id == "addition_objs"
        ):  # canon/extensions/*/observer/*.m
            found |= {
                x.name for x in (REPO / "canon/extensions").glob("*/observer/*.m")
            }
        elif isinstance(e, ast.Name) and e.id not in seen:
            seen.add(e.id)
            if made := self.seen_from(self.made[e.id], line):
                # skia_obj has two sources, one for apps that bring Skia's headers
                for _, source in made if e.id == "skia_obj" else made[-1:]:
                    (found if source else lost).add(source or e.id)
            elif values := self.seen_from(self.named[e.id], line):
                for at, v in values:
                    self.trace(library, v, at, seen)
                lost |= self.added_by_others(e.id, line)
            else:
                lost.add(e.id)
        elif not isinstance(e, ast.Name):
            lost.add(ast.unparse(e))
        for x in inside:
            self.trace(library, x, line, seen)

    def added_by_others(self, name: str, line: int) -> set[str]:
        """the functions beside the link step at LINE, within the same function, that add to its list NAME; by_helper reads observer_o2"""
        around = [f for f in self.functions if f.lineno <= line <= f.end_lineno]
        return {
            f"{name} in {f.name}()"
            for f in self.functions
            if f.name != "observer_o2" and f not in around
            if any(a.lineno < f.lineno <= a.end_lineno for a in around)
            if any(f.lineno <= at <= f.end_lineno for at, _ in self.named[name])
        }

    @staticmethod
    def names_in(e: ast.AST) -> set[str]:
        words = (str(n.value) for n in ast.walk(e) if isinstance(n, ast.Constant))
        return {Path(w).name for w in words if w.endswith((".m", ".mm", ".c"))}

    def by_helper(self) -> set[str]:
        """observer_o2(step, name, ...) compiles its source and appends the object to the observer's; a name that is made up is `lost`"""
        names = set()
        for n in self.nodes:
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "observer_o2":
                here = self.names_in(n.args[1])
                names |= here
                if not here:
                    self.lost[OBSERVER].add(ast.unparse(n))
        return names


class AppCodePieces(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        links = Links(RUN.read_text())
        cls.linked, cls.lost = links.found, links.lost
        cls.linked[OBSERVER] |= links.by_helper()

    def test_everything_that_is_linked_has_a_source(self) -> None:
        """else a piece could stand in a library and in no table"""
        for library in OBSERVER, *UI_TEST, *EXTENSION:
            with self.subTest(library):
                self.assertEqual(self.lost[library], set())

    def test_every_difference_is_written_down(self) -> None:
        observer = self.linked[OBSERVER]
        for where, libraries, table, more in (
            ("under a UI test", UI_TEST, NOT_UNDER_A_UI_TEST, []),
            ("in an extension", EXTENSION, NOT_IN_AN_EXTENSION, [ITS_OWN]),
        ):
            there = set().union(*(self.linked[x] for x in libraries))
            with self.subTest(where):
                self.assertEqual(sorted(observer - there), sorted(table))
                # and the other way round: what an app started by hand lacks
                self.assertEqual(sorted(there - observer), more)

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
        self.assertNotIn("ht_objs.insert(", run)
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
