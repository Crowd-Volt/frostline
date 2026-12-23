"""fix(ax): how a look at the app's accessibility ends in time, and what it leaves out. Three things have to come out right together: a
part that is stuck (each answer waits for seconds, or every answer for a moment) must not make every look slow; a healthy app on a
machine that has no processor left must not lose its labels; and a screen that a look had no time for says so, stays the same from one
look to the next, and is read to its end by a reader that searches.

The observer's Objective-C cannot run on the host, but everything that decides is plain C between the markers `BEGIN ax_slow_pure`
and `END ax_slow_pure` in text_input.m. This file compiles exactly that region and plays looks at simulated apps with it: the clock, the
kernel's two texts, the lists and the answers are the simulation's. The thin Objective-C around it ran on a phone.
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_ax_slow"""

import ctypes
import re
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

SRC = (
    Path(__file__).resolve().parents[4] / "runtime/app-runner/text_input.m"
).read_text()
LIB: ctypes.CDLL
NOTHING, VIEW, ASK, FULL = range(4)

# what the simulation needs beside the region: one read at a time, and memory for parts
SHIM = """
static ax_ops_t ops;
static ax_read_t look;
static ax_tour_t tours[2];
void sim_new(void **calls) { memcpy(&ops, calls, sizeof(ops)); memset(tours, 0, sizeof(tours)); }
void sim_begin(int all, double budget, long reader) { ax_read_begin(&look, &ops, NULL, &tours[all], all, budget, reader); }
void *sim_part(void *walk, long shown) { ax_part_t *p = calloc(1, sizeof(*p)); p->walk = walk; p->shown = shown; return p; }
void sim_read(void *part) { ax_part_read(&look, part); }
void sim_end(void) { ax_read_end(&look); }
void sim_free(void *part) { free(part); }
void *sim_memory(void) { return calloc(1, sizeof(ax_memory_t)); }
double sim_wait(const void *memory) { return ((const ax_memory_t *)memory)->wait; }
int sim_stopped(void) { return look.stopped; }
int sim_rest(void) { return look.rest; }
long sim_left_out(void) { return look.left_out; }
double sim_retry(void) { return look.retry; }
double sim_held(void) { return look.held; }
"""


def setUpModule() -> None:
    global LIB
    compiler = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not compiler:
        raise unittest.SkipTest("no C compiler on this host")
    region = re.search(
        r"/\* BEGIN ax_slow_pure.*?\*/\n(.*?)/\* END ax_slow_pure \*/", SRC, re.S
    )
    assert region, "the ax_slow_pure region is missing from text_input.m"
    tmp = tempfile.TemporaryDirectory(prefix="fl-axslow-")
    unittest.addModuleCleanup(tmp.cleanup)
    source, library = Path(tmp.name) / "slow.c", Path(tmp.name) / "slow.so"
    includes = "".join(
        f"#include <{h}.h>\n" for h in ("limits", "stdio", "stdlib", "string")
    )
    exported = re.sub(
        r"^static (?=double|int|long|void|ax_part_t)", "", region.group(1), flags=re.M
    )
    source.write_text(includes + exported + SHIM)
    subprocess.run(
        [compiler, "-shared", "-fPIC", "-Wall", "-Wextra", "-Werror", "-o"]
        + [str(library), str(source)],
        check=True,
    )
    LIB = ctypes.CDLL(str(library))
    d, i, n, p, s = (
        ctypes.c_double,
        ctypes.c_int,
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.c_char_p,
    )
    for name, result, *arguments in (
        ("ax_word", n, s, s),
        ("ax_budget", d, d, d),
        ("ax_own_wait", d, s),
        ("ax_full_wait", d, s),
        ("ax_pressure_file", None, s, s, i),
        ("ax_held_in", d, d, d, d),
        ("sim_new", None, p),
        ("sim_begin", None, i, d, n),
        ("sim_part", p, p, n),
        ("sim_read", None, p),
        ("sim_rest", i),
        ("sim_end", None),
        ("sim_free", None, p),
        ("sim_memory", p),
        ("sim_wait", d, p),
        ("sim_stopped", i),
        ("sim_left_out", n),
        ("sim_retry", d),
        ("sim_held", d),
    ):
        function = getattr(LIB, name)
        function.restype, function.argtypes = result, arguments


@dataclass
class Element:
    """One accessibility element: seconds it computes, seconds it waits for something, seconds another process of the phone computes
    for it."""

    name: str
    cpu: float = 0.001
    waits: float = 0.0
    peer: float = 0.0
    part: "Part | None" = None
    view: "Part | None" = None


@dataclass
class Part:
    """A container. ELEMENTS may depend on the time; FRESH: the app makes a new object of it for each question; SHOWS: how much of the
    screen it can be seen in, 0: it is hidden."""

    name: str
    elements: "list[Element] | Callable[[float], list[Element]]"
    listing: Element = field(default_factory=lambda: Element("", 0.0))
    fresh: bool = False
    shows: int = 100


@dataclass
class Look:
    at: float
    took: float
    names: list[str]
    left_out: list[str]
    whole: bool  # the look did not say that there was no time for all of it
    retry: float
    rest: bool  # it said that it goes on where the reader's last one stopped

    def shows(self, *names: str) -> bool:
        return set(names) <= set(self.names)


@dataclass
class Machine:
    """What the phone gets: SHARE of a processor. CAPPED: how much of any time the whole phone stands still although some of its threads
    are ready (a quota that others use up). BLIND: the kernel's texts cannot be read during this time."""

    share: float = 1.0
    capped: float = 0.0
    blind: tuple[float, float] = (0.0, 0.0)
    scale: float = 1.0


class Phone:
    """An app on a machine, and the caller's side of the region."""

    def __init__(self, parts: list[Part], machine: Machine | None = None) -> None:
        self.parts, self.machine = parts, machine or Machine()
        self.t, self.own, self.full = 1000.0, 500.0, 300.0
        self.memories: dict[object, int] = {}
        self.walks: dict[int, tuple[Part, list[Element], int, int]] = {}
        self.clock_reads = 0
        p, n, i = ctypes.c_void_p, ctypes.c_long, ctypes.c_int
        kinds = (
            (self.now, ctypes.c_double, p),
            (self.text, i, p, i, p, i),
            (self.memory, p, p, p, i),
            (self.say_left_out, None, p, p),
            (self.elements, n, p),
            (self.kind, i, p, n),
            (self.view, None, p, n),
            (self.answer, i, p, n),
            (self.enter, None, p, n),
        )
        self.calls = [ctypes.CFUNCTYPE(*types)(call) for call, *types in kinds]
        table = (p * len(self.calls))(*[ctypes.cast(c, p).value for c in self.calls])
        LIB.sim_new(table)

    # ---- the machine
    def spend(self, e: Element) -> None:
        stretch = 1 / self.machine.share
        took = (e.cpu + e.peer) * stretch + e.waits
        self.own += e.cpu * (stretch - 1)
        self.full += max((e.cpu + e.peer) * (stretch - 1), took * self.machine.capped)
        self.t += took

    def now(self, _look: int) -> float:
        return self.t

    def text(self, _look: int, which: int, to: int, size: int) -> int:
        if self.machine.blind[0] <= self.t < self.machine.blind[1]:
            return 0
        if which == 0:
            text = f"{int(self.t * 3e8)} {int(self.own * 1e9)} 12345\n"
        else:
            some, full = int(self.full * 1.5e6), int(self.full * 1e6)
            text = f"some avg10=0.00 avg300=0.00 total={some}\nfull avg10=0.00 avg300=0.00 total={full}\n"
        ctypes.memmove(to, text.encode() + b"\0", min(size, len(text) + 1))
        return 1

    # ---- the walk
    def memory(self, _look: int, walk: int, make: int) -> int | None:
        part = self.walks[walk][0]
        key = (part.name, self.looks if part.fresh else 0)
        if make and key not in self.memories:
            self.memories[key] = LIB.sim_memory()
        return self.memories.get(key)

    def say_left_out(self, _look: int, walk: int) -> None:
        self.out.append(self.walks[walk][0].name)

    def elements(self, walk: int) -> int:
        part = self.walks[walk][0]
        self.spend(part.listing)
        elements = (
            part.elements(self.t - 1000) if callable(part.elements) else part.elements
        )
        self.walks[walk][1].extend(elements)
        return len(elements)

    def kind(self, walk: int, index: int) -> int:
        if len(self.names) >= self.room:
            return FULL
        e = self.walks[walk][1][index]
        return ASK if not e.view else NOTHING if e.view.name in self.viewed else VIEW

    def view(self, _walk: int, _index: int) -> None:
        self.walk_view(self.walks[_walk][1][_index].view)

    def walk_view(self, view: "Part | None") -> None:
        assert view and view.name not in self.viewed
        self.viewed.append(view.name)
        self.read(view, 100)

    def answer(self, walk: int, index: int) -> int:
        """as tree_ax_answer: one that was met where it cannot be seen is asked once more where more is shown"""
        part, elements, _, shown = self.walks[walk]
        e = elements[index]
        before = self.met.get(id(e))
        if before is not None and shown <= before:
            return 0
        self.met[id(e)] = 100 if shown or before is not None else 0
        self.spend(e)
        if shown:
            self.names.append(e.name)
        return 1

    def enter(self, walk: int, index: int) -> None:
        part = self.walks[walk][1][index].part
        if part:
            self.read(part, self.walks[walk][3])

    def read(self, part: Part, shown: int) -> None:
        walk, shown = len(self.walks) + 1, min(shown, part.shows)
        self.walks[walk] = (part, [], LIB.sim_part(walk, shown), shown)
        LIB.sim_read(self.walks[walk][2])
        # the views of a part that was not read are met by the walk over the views
        for e in self.walks[walk][1] if callable(part.elements) else part.elements:
            if e.view:
                if e.view.name not in self.viewed:
                    self.walk_view(e.view)

    looks = 0
    room = 10**9

    def look(
        self, wait: float = 10.0, all_nodes: bool = False, reader: int = 0
    ) -> Look:
        """READER: the number of one that searches, and goes on where its last look stopped"""
        self.looks += 1
        self.walks, self.names, self.out = {}, [], []
        self.met: dict[int, int] = {}
        self.viewed: list[str] = []
        start = self.t
        LIB.sim_begin(all_nodes, LIB.ax_budget(wait, 0), reader)
        for part in self.parts:
            self.read(part, 100)
        LIB.sim_end()
        for _, _, at, _ in self.walks.values():
            LIB.sim_free(at)
        assert LIB.sim_left_out() == len(self.out)
        return Look(
            start - 1000,
            self.t - start,
            self.names,
            self.out,
            not LIB.sim_stopped(),
            LIB.sim_retry(),
            bool(LIB.sim_rest()),
        )

    def play(
        self, seconds: float, every: float = 0.5, wait: float = 10.0, reader: int = 0
    ) -> list[Look]:
        """a look every EVERY seconds, or as soon as the last one is over"""
        looks: list[Look] = []
        while self.t - 1000 < seconds:
            looks.append(self.look(wait, reader=reader))
            self.t = max(self.t, 1000 + looks[-1].at + every)
        return looks

    def tours(
        self, seconds: float, every: float = 0.5, wait: float = 10.0
    ) -> list[list[str]]:
        """what a reader that searches has seen of the screen, each time that it came to its end"""
        looks = self.play(seconds, every, wait, reader=1000 + self.looks)
        seen: list[list[str]] = [[]]
        for k, x in enumerate(looks):
            assert x.rest == (k > 0 and not looks[k - 1].whole)
            seen[-1] += x.names
            if x.whole:
                seen.append([])
        return seen[:-1]

    def wait_of(self, name: str) -> float:
        at = self.memories.get((name, 0))
        return LIB.sim_wait(at) if at else 0.0


def row(name: str, count: int = 1, **cost: float) -> list[Element]:
    return [Element(f"{name} {k}" if count > 1 else name, **cost) for k in range(count)]


def quick(name: str, count: int = 1) -> Part:
    return Part(name, row(name, count))


def walked(parts: list[Part]) -> list[str]:
    """every name of a screen, in the order in which a walk meets them"""
    names: list[str] = []
    for part in parts:
        assert not callable(part.elements)
        for e in part.elements:
            names += walked([e.view]) if e.view else [e.name]
            names += walked([e.part]) if e.part else []
    return names


BUDGET = 2.0


def root(own: list[Element], *inside: Part) -> Part:
    """a view with elements of its own, and then one for each part inside it"""
    items = [Element(f"h{k}", part=p) for k, p in enumerate(inside)]
    return Part("Root", [*own, *items, Element("Save")])


class Heavy(unittest.TestCase):
    """A screen that needs more than one look is not a slow part."""

    def test_a_healthy_root_is_never_left_out(self) -> None:
        heavy = [Part(f"cell {k}", row(f"c{k}", 5, cpu=0.008)) for k in range(60)]
        small = [Part(f"cell {k}", row(f"c{k}", 5, cpu=0.002)) for k in range(200)]
        for name, whole in (
            ("0.4 s of its own and heavy cells", root(row("r", 80, cpu=0.005), *heavy)),
            ("300 small ones and small cells", root(row("r", 310, cpu=0.001), *small)),
            ("0.4 s of its own alone", root(row("r", 400, cpu=0.001))),
            ("answers of another process", root(row("r", 80, peer=0.004))),
        ):
            for share in (1.0, 0.5, 0.25, 0.2, 0.18, 0.15, 0.1):
                with self.subTest(name, share=share):
                    phone = Phone([quick("9:41"), whole], Machine(share))
                    looks = phone.play(120, every=2, wait=25)
                    self.assertEqual({p for x in looks for p in x.left_out}, set())
                    self.assertGreater(min(len(x.names) for x in looks), 40)

    def test_one_stuck_child_is_left_out_and_not_the_root(self) -> None:
        cells = [Part(f"cell {k}", row(f"c{k}", 5, cpu=0.002)) for k in range(5)]
        for waits in (0.06, 7.0):
            for share in (1.0, 0.5, 0.25):
                with self.subTest(waits=waits, share=share):
                    stuck = Part("Stuck", row("S", 300, waits=waits))
                    whole = root(row("r", 80, cpu=0.002), *cells, stuck)
                    phone = Phone([quick("9:41"), whole], Machine(share))
                    looks = phone.play(120, every=2, wait=25)
                    left_out = {p for x in looks for p in x.left_out}
                    self.assertEqual(left_out, {"Stuck"})
                    saved = [x.shows("Save", "r 0", "c4 4") for x in looks]
                    self.assertGreater(sum(saved), 0.8 * len(looks))


class Stuck(unittest.TestCase):
    """A part that is stuck does not make every look slow, and does not hide what comes after it."""

    def test_the_cost_of_a_stuck_part(self) -> None:
        for name, elements, slow_looks, worst in (
            (
                "each element waits 60 ms, thousands of them",
                row("S", 3000, waits=0.06),
                8,
                0.15,
            ),
            ("4000 elements of 20 ms", row("S", 4000, waits=0.02), 7, 0.62),
            ("each element waits 3 s", row("S", 5, waits=3.0), 6, 3.1),
            ("one element waits 3 s", [*row("a", 5), *row("S", waits=3.0)], 6, 3.1),
            ("each element waits 7 s", row("S", 5, waits=7.0), 6, 7.1),
        ):
            with self.subTest(name):
                phone = Phone([quick("Home"), Part("Stuck", elements), quick("Save")])
                looks = phone.play(120)
                slow = [x.took for x in looks if x.took > 0.1]
                self.assertLessEqual(len(slow), slow_looks, slow)
                self.assertLessEqual(max(slow), worst)
                self.assertLess(sum(slow[2:]), 0.2 * 120)
                named = next(k for k, x in enumerate(looks) if "Stuck" in x.left_out)
                self.assertLessEqual(named, 1)
                self.assertTrue(
                    all("Stuck" in x.left_out for x in looks[named:] if x.took < 0.1)
                )
                self.assertTrue(
                    all(x.shows("Home", "Save") for x in looks[1:] if x.took < BUDGET)
                )

    def test_a_part_stuck_for_7_s_and_a_look_every_40_s(self) -> None:
        """every wait is over by the next look: still, every second look is quick and has the rest of the screen"""
        phone = Phone(
            [quick("Home"), Part("Stuck", row("S", 9, waits=7.0)), quick("Save")]
        )
        looks = phone.play(800, every=40)
        for a, b in pairwise(looks[1:]):
            self.assertNotEqual(a.took > 1, b.took > 1, (a.at, b.at))
        self.assertTrue(all(x.shows("Home", "Save") for x in looks if x.took < 1))
        self.assertTrue(all("Stuck" in x.left_out for x in looks[1:]))

    def test_a_clock_that_goes_back_leaves_nothing_out_for_long(self) -> None:
        """the phone was saved and goes on on a host that started later"""
        part = Part("Part", lambda _: row("P", 4, waits=0.06 if phone.t > 900 else 0.0))
        phone = Phone([part])
        self.assertEqual(phone.look().left_out, ["Part"])
        phone.t = 50.0
        self.assertTrue(phone.look().shows("P 3"))

    def test_many_stuck_parts_take_turns(self) -> None:
        for count in (2, 10):
            stuck = [
                Part(f"Stuck {k}", row(f"S{k}", 9, waits=7.0)) for k in range(count)
            ]
            looks = Phone([quick("Home"), *stuck, quick("Save")]).play(4000, every=40)
            settled = looks[3 * count :]
            self.assertTrue(all(x.shows("Home", "Save") for x in settled if x.took < 1))
            self.assertLessEqual(
                sum(x.took > 1 for x in settled), len(settled) // 2 + 1
            )
            asked = {
                n for x in settled for n in x.names if n.startswith("S") and n != "Save"
            }
            self.assertEqual(
                len({n.split()[0] for n in asked}), count
            )  # none is forgotten: it may be well again

    def test_a_stuck_part_that_is_a_new_object_each_time(self) -> None:
        """nothing can be remembered of it: the look after the one it used up passes over it"""
        for part, share in (
            (Part("Slow", row("S", 50, waits=0.045), fresh=True), 1.0),
            (Part("Long", row("S", 400), fresh=True), 1 / 20),
        ):
            screen = Part(
                "Screen", [Element("Top", part=part), Element("Below"), Element("Save")]
            )
            looks = Phone([screen], Machine(share)).play(200, every=1, reader=7)
            seen = [k for k, x in enumerate(looks) if x.shows("Below", "Save")]
            self.assertTrue(seen, part.name)
            self.assertLessEqual(max(b - a for a, b in pairwise([0, *seen])), 4)

    def test_a_long_child_is_read_to_its_end(self) -> None:
        """8 s of rows under one element, which is asked again in each look: no row is passed over"""
        long = Part("Long", row("L", 400))
        screen = Part("Screen", [Element("Top", part=long), *row("E", 60)])
        phone = Phone([screen, quick("Save")], Machine(1 / 20))
        tours = phone.tours(100)
        self.assertGreater(len(tours), 5)
        for seen in tours:
            self.assertEqual(set(seen), set(walked(phone.parts)))

    def test_a_slow_element_with_many_children_is_not_asked_in_every_look(self) -> None:
        child = Part("Child", row("c", 900))
        phone = Phone(
            [Part("Stuck", [Element("S", waits=4.0, part=child)]), quick("Save")],
            Machine(1 / 20),
        )
        looks = phone.play(120, reader=7)
        self.assertIn("Stuck", looks[1].left_out)
        self.assertLessEqual(sum(x.took > 4 for x in looks), 6)

    def test_a_part_that_is_well_again_comes_back(self) -> None:
        for name, until in (
            ("one look", 0.1),
            ("two seconds", 2.0),
            ("ten seconds", 10.0),
        ):
            with self.subTest(name):
                part = Part(
                    "Part",
                    lambda t, u=until: row("P", 12, waits=0.06 if t < u else 0.0),
                )
                phone = Phone([part, quick("Save")])
                looks = phone.play(60)
                back = min(x.at for x in looks if x.shows("P 0", "P 11"))
                self.assertLessEqual(back, 2 * until + 2)
                self.assertTrue(all(x.shows("P 11") for x in looks if x.at >= back))
                self.assertEqual(
                    phone.wait_of("Part"), 0
                )  # forgotten: the next slow moment costs one second again

    def test_a_part_that_comes_and_goes_is_asked_less_and_less(self) -> None:
        part = Part(
            "Part", lambda t: row("P", 4, waits=0.1 if int(t) % 3 == 0 else 0.0)
        )
        looks = Phone([part]).play(60, every=0.25)
        self.assertLess(sum(x.took for x in looks), 0.1 * 60)
        self.assertTrue(all(x.left_out == ["Part"] for x in looks if x.took > 0.15))

    def test_the_wait_doubles_and_follows_the_cost(self) -> None:
        for elements, waits in (
            (row("S", 9, waits=0.06), [1, 2, 4, 8, 16, 30, 30]),
            (
                row("S", 9, waits=0.6),
                # the first time may be a screen that was just built
                [1, 6, 12, 24, 30],
            ),
        ):
            phone, seen = Phone([Part("Stuck", elements)]), []
            while len(seen) < len(waits):
                if (x := phone.look()).names:
                    seen.append(round(x.retry, 1))
                    self.assertAlmostEqual(phone.wait_of("Stuck"), x.retry)
                phone.t += 0.1
            self.assertEqual(seen, waits)

    def test_no_second_long_answer_when_there_is_no_time_for_it(self) -> None:
        phone = Phone([Part("Long", row("L", 5, waits=1.2)), quick("Save")])
        self.assertAlmostEqual(phone.look().took, 1.2, delta=0.1)

    def test_time_to_build_the_list_counts(self) -> None:
        """also when the list is empty after all"""
        for elements in ([], row("L", 3)):
            part = Part("Stuck", elements, listing=Element("", waits=0.6))
            looks = Phone([part, quick("Save")]).play(60)
            self.assertLessEqual(sum(x.took > 0.5 for x in looks), 6)
            self.assertIn("Stuck", looks[1].left_out)


class Spread(unittest.TestCase):
    """Slow answers that no single part is to blame for: every label is still reached, and a look ends in time."""

    def test_thirty_cells_with_one_answer_of_60_ms_each(self) -> None:
        cells = [
            Part(f"Cell {k}", row(f"C{k}", waits=0.06) + row(f"c{k}", 3))
            for k in range(30)
        ]
        looks = Phone([*cells, quick("Save")]).play(60)
        self.assertTrue(
            all(
                x.whole and not x.left_out and x.shows("C0", "C29", "Save")
                for x in looks
            )
        )
        self.assertLess(max(x.took for x in looks), 2)

    def test_four_parts_of_almost_half_a_second(self) -> None:
        parts = [Part(f"P{k}", row(f"p{k}", 11, waits=0.04)) for k in range(4)]
        looks = Phone([*parts, quick("Save")]).play(60)
        self.assertTrue(
            all(
                x.whole and not x.left_out and x.shows("p0 0", "p3 10", "Save")
                for x in looks
            )
        )

    def test_more_than_a_look_has_time_for(self) -> None:
        """80 cells need 4.8 s: a look stops in time, blames nobody, and the next one says the same of the same screen"""
        cells = [Part(f"Cell {k}", row(f"C{k}", waits=0.06)) for k in range(80)]
        phone = Phone([*cells, quick("Save")])
        looks = phone.play(60, every=6)
        for x in looks:
            self.assertFalse(x.left_out or x.whole or x.rest)
            self.assertAlmostEqual(x.took, BUDGET, delta=0.07)
            self.assertEqual(x.names, [f"C{k}" for k in range(len(x.names))])
            self.assertEqual(x.names, looks[0].names)

    def test_a_reader_that_searches_goes_on(self) -> None:
        """each of its looks says only what comes after the last one, and that it is not a screen; then it begins again"""
        rows = [
            Element(f"R{k}", part=Part(f"Row {k}", row(f"r{k}", 40, waits=0.004)))
            for k in range(60)
        ]
        cells = [Part(f"Cell {k}", row(f"C{k}", waits=0.06)) for k in range(80)]
        for parts, again in (
            (cells, 0),
            # it stops inside a part and inside its children: the row that it stopped in is asked again
            ([Part("List", rows)], 6),
        ):
            phone = Phone([*parts, quick("Save")])
            everything, tours = walked(phone.parts), phone.tours(100)
            self.assertGreater(len(tours), 6)
            for seen in tours:
                self.assertLessEqual(len(seen), len(everything) + again)
                self.assertEqual(list(dict.fromkeys(seen)), everything)
            self.assertLess(max(x.took for x in phone.play(130, reader=7)), 2.1)

    def test_a_command_reads_on_right_after_another_one(self) -> None:
        """`wait Save` finds it in its third look and does not come back for the rest of the screen; then `tap Save` looks for it"""
        cells = [Part(f"Cell {k}", row(f"C{k}", waits=0.06)) for k in range(80)]
        more = [Part(f"More {k}", row(f"M{k}", waits=0.06)) for k in range(80)]
        phone = Phone([*cells, quick("Save"), *more])
        # the clock in the number comes round
        for began in (2**31 - 16, 2**31 - 1, 3, 8):
            looks = [phone.look(reader=began) for _ in range(3)]
            self.assertEqual([x.rest for x in looks], [False, True, True])
            self.assertEqual([x.shows("Save") for x in looks], [False, False, True])
            self.assertFalse(looks[-1].whole)
            phone.t += 0.5

    def test_two_readers_do_not_throw_each_other_out(self) -> None:
        cells = [Part(f"Cell {k}", row(f"C{k}", waits=0.06)) for k in range(80)]
        phone = Phone([*cells, quick("Save")])
        phone.look(reader=7)
        looks = [(phone.look(reader=8), phone.look(reader=7)) for _ in range(3)]
        self.assertEqual([x.rest for x, _ in looks], [False, True, True])
        self.assertEqual(sum((x.names for x, _ in looks), []), walked(phone.parts))
        self.assertFalse(any(x.rest for _, x in looks))
        # now the older one is alone
        self.assertEqual([phone.look(reader=7).rest for _ in range(2)], [True, True])

    def test_nobody_else_moves_a_reader_that_searches(self) -> None:
        cells = [Part(f"Cell {k}", row(f"C{k}", waits=0.06)) for k in range(80)]
        phone = Phone([*cells, quick("Save")])
        seen, others = list[str](), list[Look]()
        for _ in range(3):
            seen += phone.look(reader=7).names
            # one that does not search, one that does, and one that wants all nodes: they begin at the top
            others += [phone.look(), phone.look(reader=6), phone.look(reader=6)]
            self.assertFalse(phone.look(all_nodes=True, reader=7).rest)
        self.assertEqual(seen, walked(phone.parts))
        self.assertFalse(any(x.rest for x in others[:6]))
        self.assertEqual({tuple(x.names) for x in others[:7]}, {tuple(others[0].names)})
        self.assertTrue(others[8].rest)  # 7 was at the end of its screen

    def test_a_reader_that_does_not_come_back_holds_nobody_up(self) -> None:
        cells = [Part(f"Cell {k}", row(f"C{k}", waits=0.06)) for k in range(80)]
        phone = Phone([*cells, quick("Save")])
        phone.look(reader=7)
        phone.t += 5
        self.assertEqual([phone.look(reader=6).rest for _ in range(2)], [False, False])
        phone.t += 11
        self.assertEqual([phone.look(reader=6).rest for _ in range(2)], [False, True])
        phone.t = 50.0  # the phone goes on on a host that started later
        self.assertEqual([phone.look(reader=5).rest for _ in range(2)], [False, True])

    def test_views_without_elements_take_time_too(self) -> None:
        """1500 of them, of which each needs 0.5 ms on a twentieth of a processor: 15 s"""
        views = [Part(f"V{k}", [], Element("", cpu=0.0005)) for k in range(1500)]
        for parts in ([*views, quick("Save")], [quick("Save"), *views]):
            phone = Phone(parts, Machine(1 / 20))
            for x in phone.play(10):
                self.assertLess(x.took, BUDGET + 0.1)
                self.assertFalse(x.whole)
            phone.t += 20
            looks = phone.play(100, reader=7)
            self.assertLess(max(x.took for x in looks), BUDGET + 0.1)
            self.assertGreater(sum(x.whole for x in looks), 2)
            self.assertGreater(sum(x.shows("Save") for x in looks), 2)

    def test_an_element_that_a_hidden_container_has_too(self) -> None:
        """the hidden one is met first: the element and what is in it are listed all the same, once, wherever a look stops"""
        shared = [
            Element(
                f"E{k}", waits=0.03, part=Part(f"In {k}", row(f"e{k}", 5, waits=0.03))
            )
            for k in range(3)
        ]
        for before in range(0, 45, 4):
            phone = Phone(
                [
                    Part(
                        "Cells",
                        [
                            Element("", view=Part(f"X{k}", row(f"x{k}", waits=0.045)))
                            for k in range(before)
                        ],
                    ),
                    Part("Hidden", shared, shows=0),
                    Part("Shown", shared),
                    Part("Shown too", shared),
                ]
            )
            everything = [f"x{k}" for k in range(before)] + walked([Part("", shared)])
            for seen in phone.tours(60):
                self.assertEqual(set(seen), set(everything), before)
            look = phone.look()
            self.assertEqual(look.names, everything[: len(look.names)])

    def test_a_long_child_that_a_hidden_container_has_too(self) -> None:
        """2.2 s of rows: a look reads their end for the hidden container and stops in them for the visible one"""
        shared = [Element("Top", part=Part("Long", row("L", 110)))]
        parts = [Part("Hidden", shared, shows=0), Part("Shown", shared), quick("Save")]
        phone = Phone(parts, Machine(1 / 20))
        for seen in phone.tours(60):
            self.assertEqual(set(seen), {*walked(parts)})

    def test_a_view_in_a_parts_list_is_walked_once(self) -> None:
        inner = Part("Inner", row("i", 40, waits=0.045))
        outer = Part(
            "Outer",
            [
                *row("o", 30, waits=0.04),
                Element("", view=inner),
                *row("q", 30, waits=0.04),
            ],
        )
        phone = Phone(
            [
                Part("Top", [Element("", view=outer)]),
                *[Part(f"X{k}", row(f"x{k}", 11, waits=0.04)) for k in range(6)],
            ]
        )
        for _ in range(8):
            look = phone.look()
            self.assertEqual(len(phone.viewed), len(set(phone.viewed)))
            self.assertEqual(
                look.names, [n for n in walked(phone.parts) if n in look.names]
            )

    def test_a_look_that_ends_in_a_view_keeps_the_place_after_it(self) -> None:
        """the views of a list are walked in every look. This one was slow, is long now, and stands before what was read already"""
        view = Part(
            "View", lambda t: row("v", 3, waits=0.06) if t < 0.4 else row("v", 400)
        )
        part = Part(
            "Part",
            lambda t: [
                Element("", view=view),
                Element("S", waits=0.3),
                *row("p", 3 if t < 0.4 else 300),
            ],
        )
        phone = Phone([part], Machine(1 / 20))
        for x in phone.play(100, reader=7):
            self.assertNotIn("Part", x.left_out)

    def test_what_is_asked_again_does_not_count_twice(self) -> None:
        """a row that needs many looks: each of them builds the list again and asks the row again, which takes 60 ms"""
        rows = [Element("R", waits=0.06, part=Part("Row", row("r", 400))), Element("Q")]
        phone = Phone(
            [Part("List", rows, Element("", waits=0.1)), quick("Save")], Machine(1 / 20)
        )
        looks = phone.play(100, wait=4, reader=7)
        self.assertFalse(any(x.left_out for x in looks))
        self.assertTrue(any(x.shows("Save") for x in looks))

    def test_every_look_reads_something_new(self) -> None:
        """also when its time was over before it began: the reader's wait went by in the queue"""
        phone = Phone([quick("A", 3), quick("B", 2)])
        looks = [phone.look(wait=0, reader=7) for _ in range(8)]
        self.assertEqual(
            {n for x in looks for n in x.names}, {"A 0", "A 1", "A 2", "B 0", "B 1"}
        )

    def test_a_read_of_all_nodes_marks_nothing(self) -> None:
        phone = Phone(
            [
                Part(
                    "Rows", lambda t: row("R", 100, waits=0.06 if phone.slow else 0.0)
                ),
                quick("Save"),
            ]
        )
        phone.slow = True  # type: ignore[attr-defined]
        look = phone.look(all_nodes=True)
        self.assertEqual((look.left_out, look.retry), (["Rows"], 0))
        self.assertTrue(look.shows("Save"))
        phone.slow = False  # type: ignore[attr-defined]
        self.assertTrue(phone.look().shows("R 99", "Save"))

    def test_a_tree_that_holds_no_more_ends_the_parts(self) -> None:
        phone = Phone([quick("A", 30), quick("B", 30)])
        phone.room = 40
        look = phone.look()
        self.assertEqual((len(look.names), look.whole), (40, True))


class Starved(unittest.TestCase):
    """A machine without a processor to spare is not a slow app."""

    def test_a_healthy_app_keeps_its_labels(self) -> None:
        for share in (1 / 4, 1 / 20, 1 / 38):
            elements = [Element(f"E{k}", cpu=0.002, peer=0.0005) for k in range(12)]
            root = Part("Root", elements, listing=Element("", cpu=0.02))
            phone = Phone([root, quick("Bar", 3)], Machine(share))
            looks = phone.play(60)
            self.assertTrue(all(x.whole and not x.left_out for x in looks), share)

    def test_a_healthy_app_that_needs_more_than_a_look_blames_nobody(self) -> None:
        """300 elements of 1.5 ms on a twentieth of a processor: 9 s"""
        phone = Phone(
            [Part("Root", row("E", 300, cpu=0.0015)), quick("Bar")], Machine(1 / 20)
        )
        for reader in (0, 7):
            looks = phone.play(phone.t - 1000 + 100, reader=reader)
            self.assertFalse(any(x.left_out for x in looks))
            self.assertLess(max(x.took for x in looks), BUDGET + 0.1)
        phone.t += 11
        tours = phone.tours(phone.t - 1000 + 100)
        self.assertGreater(len(tours), 7)
        self.assertTrue(all(len(set(seen)) == 301 for seen in tours))

    def test_the_first_question_builds_the_screen(self) -> None:
        """L4-0133: one slow answer, once. It never leaves a part out, whatever the machine makes of it"""
        for first, share in (
            (0.06, 1.0),
            (0.6, 1.0),
            (1.4, 1.0),
            (0.6, 0.2),
            (0.9, 0.1),
            (4.0, 1.0),
        ):
            asked = [0]

            def elements(
                _t: float, first: float = first, asked: list[int] = asked
            ) -> list[Element]:
                asked[0] += 1
                return [
                    Element("E0", cpu=first if asked[0] == 1 else 0.001),
                    *row("e", 12),
                ]

            looks = Phone([Part("Root", elements), quick("Bar")], Machine(share)).play(
                10
            )
            self.assertFalse(any(x.left_out for x in looks), (first, share))
            self.assertTrue(
                all(x.shows("E0", "e 11", "Bar") and x.whole for x in looks[1:]),
                (first, share),
            )

    def test_one_short_wait_at_every_look_is_no_reason(self) -> None:
        looks = Phone([Part("Root", [Element("E", waits=0.06), *row("e", 12)])]).play(
            30
        )
        self.assertTrue(all(x.whole and not x.left_out for x in looks))

    def test_a_stuck_part_in_a_busy_app(self) -> None:
        """the app's other threads use up a quota, so the whole phone stands still nearly all the time, and a stuck part looks as a healthy
        one does on a full machine. A look has a limit and says that it was cut; a reader that searches gets past the part, which is named
        then"""
        for wait, budget in ((10, 2.0), (4, 4 / 3)):
            stuck = Part("Stuck", row("S", 3000, waits=0.06))
            screen = [quick("Home"), stuck, quick("Save")]
            for x in Phone(screen, Machine(1.0, capped=0.95)).play(60, wait=wait):
                self.assertLess(x.took, budget + 0.1)
                self.assertTrue(x.shows("Home") and not x.whole)
            phone = Phone(screen, Machine(1.0, capped=0.95))
            looks = [phone.look(wait, reader=7) for _ in range(3)]
            self.assertTrue(any(x.shows("Save") for x in looks))
            self.assertEqual(looks[-1].left_out, ["Stuck"])
            self.assertTrue(phone.look(wait).shows("Home", "Save"))

    def test_a_search_keeps_the_account_of_a_part(self) -> None:
        """each of its looks at a stuck part goes on where the last one stopped, and has too little against it alone"""
        phone = Phone(
            [quick("Home"), Part("Stuck", row("S", 3000, waits=0.06)), quick("Save")],
            Machine(1.0, capped=0.95),
        )
        looks = phone.play(20, wait=4, reader=7)
        self.assertEqual([x.left_out for x in looks[:2]], [[], ["Stuck"]])
        self.assertTrue(looks[1].rest)

    def test_a_short_wait_is_no_evidence(self) -> None:
        """a healthy part that a look has no time for, over and over: nobody is blamed"""
        phone = Phone([Part("Root", row("E", 300)), quick("Bar")])
        for wait in (0.0, 0.1, 0.4):
            for reader in (0, 7):
                looks = phone.play(phone.t - 1000 + 10, wait=wait, reader=reader)
                self.assertFalse(any(x.left_out for x in looks), wait)

    def test_the_wait_is_real_time(self) -> None:
        """what is left out follows what the part costs the caller, not what is left of it after the judgement"""
        phone = Phone(
            [Part("Stuck", row("S", 3000, waits=0.06))], Machine(1.0, capped=0.5)
        )
        costs = [x for x in phone.play(120) if x.took > 0.5]
        self.assertGreater(len(costs), 3)
        for a, b in pairwise(costs[1:]):
            self.assertGreaterEqual(b.at - a.at - a.took, min(30, 10 * a.took) - 0.6)

    def test_a_count_that_cannot_be_read_excuses_nothing(self) -> None:
        """neither in the interval without it nor in the one after"""
        phone = Phone(
            [Part("Root", row("E", 3, waits=0.06))],
            Machine(1.0, capped=0.0, blind=(1000.05, 1000.07)),
        )
        self.assertEqual(phone.look().left_out, ["Root"])
        self.assertEqual(LIB.sim_held(), 0)

    def test_what_was_held_back_before_the_look_does_not_count(self) -> None:
        phone = Phone([Part("Root", row("E", 9, waits=0.06))])
        for _ in range(3):
            phone.own += 100
            phone.full += 100
            phone.t += 40
            self.assertEqual(phone.look().left_out, ["Root"])
            self.assertEqual(LIB.sim_held(), 0)

    def test_held_back_between_the_clock_and_the_counts(self) -> None:
        """the thread loses the processor just after it read the counts: they are read again, so the time is not taken for the app's"""
        phone = Phone([Part("Root", row("E", 200, cpu=0.0015))])
        read, count = phone.text, [0]

        def text(look: int, which: int, to: int, size: int) -> int:
            done = read(look, which, to, size)
            count[0] += which
            if which and count[0] % 5 == 0:
                phone.t, phone.own, phone.full = (
                    phone.t + 0.08,
                    phone.own + 0.08,
                    phone.full + 0.08,
                )
            return done

        types = ctypes.CFUNCTYPE(
            ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int
        )
        phone.calls[1] = types(text)
        p = ctypes.c_void_p
        LIB.sim_new(
            (p * len(phone.calls))(*[ctypes.cast(c, p).value for c in phone.calls])
        )
        self.assertFalse(any(x.left_out for x in phone.play(20)))


class Reader(unittest.TestCase):
    """The reader of a look says how long it waits, and the look ends well before that."""

    def test_a_look_ends_before_its_reader_gives_up(self) -> None:
        for wait in (4.0, 10.0):
            for waits in (0.02, 0.06, 0.4, 1.0, wait / 3 - 0.01):
                for count in (1, 30):
                    parts = [
                        Part(f"P{k}", row(f"p{k}", 30 // count + 1, waits=waits))
                        for k in range(count)
                    ]
                    looks = Phone([*parts, quick("Save")]).play(60, wait=wait)
                    self.assertLess(
                        max(x.took for x in looks), wait * 0.7, (wait, waits, count)
                    )

    def test_the_word_in_the_command(self) -> None:
        for argument, number in (
            (b"wait=4000", 4000),
            (b"all hit wait=2500", 2500),
            (b"noax noweb hash=await=99 wait=7000", 7000),
            (b"hash=wait=9", 0),
            (b"all", 0),
            (b"", 0),
            (b"wait=0", 0),
            (b"wait=-5", 0),
            (b"wait=x", 0),
            (b"on=3 wait=12", 12),
        ):
            self.assertEqual(LIB.ax_word(argument, b"wait="), number, argument)
        self.assertEqual(LIB.ax_word(b"hit on=2147483647 wait=12", b"on="), 2147483647)
        self.assertEqual(LIB.ax_word(b"hash=on=4 wait=12", b"on="), 0)

    def test_what_is_left_of_the_wait(self) -> None:
        self.assertAlmostEqual(LIB.ax_budget(10, 0), BUDGET)
        self.assertAlmostEqual(LIB.ax_budget(10, 7), 1)
        self.assertAlmostEqual(LIB.ax_budget(2, 0), 2 / 3)
        self.assertEqual(LIB.ax_budget(4, 5), 0)
        # the core waits 25 s: a look is no longer for that, and has its time after a long queue too
        for queued in (0, 9, 18):
            self.assertAlmostEqual(LIB.ax_budget(25, queued), BUDGET)

    def test_the_kernels_texts(self) -> None:
        self.assertEqual(LIB.ax_own_wait(b"111 2500000000 7\n"), 2.5)
        self.assertEqual(LIB.ax_own_wait(b""), -1)
        self.assertEqual(LIB.ax_own_wait(b"111\n"), -1)
        pressure = b"some avg10=0.10 avg60=0.0 avg300=0.0 total=9000000\nfull avg10=0.0 avg60=0.0 avg300=0.0 total=1500000\n"
        self.assertEqual(LIB.ax_full_wait(pressure), 1.5)
        self.assertEqual(LIB.ax_full_wait(b"some avg10=0.10 total=9\n"), -1)
        to = ctypes.create_string_buffer(640)
        LIB.ax_pressure_file(b"0::/user.slice/a.service\n", to, 640)
        self.assertEqual(to.value, b"/sys/fs/cgroup/user.slice/a.service/cpu.pressure")
        LIB.ax_pressure_file(b"4:cpu:/x\n", to, 640)
        self.assertEqual(to.value, b"")

    def test_how_much_is_the_machines(self) -> None:
        for real, own, full, held in (
            (0.1, 0.0, 0.0, 0.0),
            (0.1, 0.09, 0.0, 0.09),  # exact: counted whole
            (0.1, 0.2, 0.0, 0.1),
            (0.1, 0.0, 0.05, 0.05),
            # never more than four fifths of what the thread's own count leaves
            (0.1, 0.0, 0.1, 0.08),
            (0.1, 0.05, 0.1, 0.09),
            (0.1, 0.05, 0.02, 0.05),
            (0.1, -1.0, -1.0, 0.0),
        ):
            self.assertAlmostEqual(
                LIB.ax_held_in(real, own, full), held, msg=str((real, own, full))
            )


class Wiring(unittest.TestCase):
    def test_the_calls_stand_in_the_order_of_the_table(self) -> None:
        table = re.search(r"typedef struct \{([^}]*)\} ax_ops_t;", SRC)
        glue = re.search(r"static const ax_ops_t tree_ax_ops = \{([^}]*)\};", SRC)
        assert table and glue
        self.assertEqual(
            [f"tree_ax_{name}" for name in re.findall(r"\(\*(\w+)\)", table.group(1))],
            [name.strip() for name in glue.group(1).split(",")],
        )


if __name__ == "__main__":
    unittest.main()
