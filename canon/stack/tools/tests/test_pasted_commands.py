"""A command that a refusal or a next step names is pasted into a shell. A label, an app's name and a path in it are not our words: each is
one word there (frostline_errors.shell_word or shlex.quote)."""

from __future__ import annotations

import argparse
import ast
import contextlib
import functools
import io
import itertools
import json
import os
import re
import subprocess
import tempfile
import unittest
from collections.abc import Iterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

_KIT = tempfile.TemporaryDirectory()  # frostline_core looks for a kit when it is read
os.environ.setdefault("FROSTLINE_HOME", _KIT.name)
os.environ.setdefault("FROSTLINE_STATE", _KIT.name)

import frostline_core as CORE  # noqa: E402
import frostline_errors as ERR  # noqa: E402
import frostline_human as HUMAN  # noqa: E402
import frostline_setup as SETUP  # noqa: E402
import frostline_stats as STATS  # noqa: E402
import frostline_store as STORE  # noqa: E402

TOOLS = Path(ERR.__file__).parent
TEXTS = [
    "Save", "Sign in", "", "#12", "~", "*", "x;touch ran", "$(touch ran)", "`touch ran`", "Pay $5", "Don't Allow", "Don’t Allow", 'say "hi"',
    "back\\slash", "x' ; touch ran; '", "'", "Größe", "設定", "two\nlines", "tab\there", "\x1b[31mred", "it's\x1b\\", "\x9b1m", "!!", "{a,b}",
]  # fmt: skip
CALL = re.compile(
    r"(?:^|[^\w-])(?:frostline (?:-|[a-z])|flb [a-z]|(?:sudo|chmod|chown|rm|kill|ssh|cd) )(?:[^;,(\n `]| [^ (`])* ?$"
)

# a string that ends inside a call of ours: a list with a space between is its next words
JOINED = re.compile(r"(?:^|[^\w-])(?:frostline|flb) (?:[\w-]+ )*$")

# the last names of values that an app, a project or a person words: bare, a space already breaks the command
NOT_OUR_WORDS = re.compile(r"(?i)(?:label|text|app|app_name|target|source|src|path|dir|folder|file|cache|home)$|^out$")  # fmt: skip


def last_name(node: ast.AST) -> str:
    """the last name of an expression: app of a.app, target of str(target)"""
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.BoolOp):  # getattr(a, "target", None) or app
        return last_name(node.values[-1])
    if isinstance(node, ast.Call):
        return last_name(node.args[0]) if len(node.args) == 1 else ""
    return node.id if isinstance(node, ast.Name) else ""


def bash(command: str, shell: str = "bash") -> tuple[list[str], bool]:
    """the words SHELL reads after `frostline`, and whether it did more than read them"""
    with tempfile.TemporaryDirectory() as d:
        out = subprocess.run(
            [shell, "-c", "frostline() { printf '%s\\0' \"$@\"; }\n" + command],
            cwd=d, capture_output=True, check=True, env={"PATH": "/usr/bin:/bin", "HOME": "/a home", "LC_ALL": "C.UTF-8"},
        )  # fmt: skip
        return out.stdout.decode().split("\0")[:-1], (Path(d) / "ran").exists()


class ShellWord(unittest.TestCase):
    def test_every_text_is_one_word(self) -> None:
        words, ran = bash("frostline " + " ".join(map(ERR.shell_word, TEXTS)))
        self.assertEqual(words, TEXTS)
        self.assertFalse(ran)

    def test_a_plain_sh_reads_one_word_for_every_text_too(self) -> None:
        written = [ERR.shell_word(text) for text in TEXTS]
        words, ran = bash("frostline " + " ".join(written), "sh")
        self.assertFalse(ran)
        self.assertEqual(len(words), len(TEXTS), words)
        for text, form, word in zip(TEXTS, written, words, strict=True):
            # a sh that does not know $'...' reads its letters
            self.assertIn(
                word, (text, "$" + form[2:-1] if form.startswith("$'") else text)
            )

    def test_plain_words_stay_plain_and_no_control_character_is_left(self) -> None:
        self.assertEqual(ERR.shell_word("MyApp"), "MyApp")
        self.assertEqual(ERR.shell_word(Path("/tmp/a b")), "'/tmp/a b'")
        self.assertEqual(ERR.shell_word("a\x1bc"), "$'a\\033c'")
        self.assertEqual(ERR.shell_word("it's\n\\"), "$'it\\047s\\n\\134'")
        for text in TEXTS:
            self.assertNotRegex(ERR.shell_word(text), r"[\x00-\x1f\x7f-\x9f]")


class NamedCalls(unittest.TestCase):
    """the names and files that an app or a project brings"""

    NAME = "My$(touch ran)App"

    def named(self, said: str | ERR.Step, start: str, want: list[str]) -> None:
        text = said.said()["next"] if isinstance(said, ERR.Step) else said
        call = text[text.index(start) :].split("   (")[0]
        self.assertEqual(bash(call), (want, False), call)

    def test_an_app_that_is_not_added(self) -> None:
        self.named(ERR.up_not_found_next(self.NAME, []), "frostline app add", ["app", "add", "--help"])  # fmt: skip
        self.named(ERR.up_not_found_next("My App", ["My App 2"]), "frostline up", ["up", "My App 2"])  # fmt: skip

    def test_an_app_built_with_flb(self) -> None:
        said = ERR.up_not_found_next(self.NAME, ["Hello"]).said()
        self.assertEqual(said["next"], "frostline app list")
        self.assertIn("flb run starts it", said["hint"])

    def test_a_kit_and_an_xcode_in_a_folder_with_a_space(self) -> None:
        with (
            mock.patch.dict("os.environ", {"FROSTLINE_HOME": "/opt/my kit"}),
            mock.patch("os.geteuid", return_value=1000),
            mock.patch.object(SETUP, "state_dir", return_value=STORE.STATE_TARGET),
        ):  # fmt: skip
            self.assertEqual(SETUP.installer_command(), "sudo bash '/opt/my kit/install/install.sh' --yes")  # fmt: skip

    def test_a_flow_file(self) -> None:
        said = ERR.flow_no_app_next("my flow`touch ran`.yaml", app=self.NAME)
        self.named(said, "frostline test flow", ["test", "flow", "my flow`touch ran`.yaml", "--app", self.NAME])  # fmt: skip

    def test_frame_statistics_of_the_running_app(self) -> None:
        win = {"fps": None, "metal_seen": True}
        how = STATS.app_fps(win, {}, False, 5, self.NAME)["how"]
        self.named(how.split("; ")[1], "frostline up", ["up", self.NAME])

    def test_the_first_screen_names_the_first_app(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "machine.json").write_text("{}")
            cfg = SimpleNamespace(stack=Path(d) / "stack", state=Path(d))
            with (
                mock.patch.object(HUMAN, "runtime_layer", return_value=Path(d)),
                mock.patch.object(HUMAN, "list_apps", return_value=[{"name": self.NAME}]),
            ):  # fmt: skip
                lines = HUMAN.overview(SimpleNamespace(c=lambda _style, text: text), cfg, dict)  # fmt: skip
        line = next(x for x in lines if "launch an app" in x)
        self.named(line.replace("launch an app", ""), "frostline up", ["up", self.NAME])


def parts(node: ast.AST) -> list[str | tuple[str, ast.AST]]:
    """a built string in order: our own words as str, a value as (how it is written, the value)"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        out: list[str | tuple[str, ast.AST]] = []
        for v in node.values:
            if isinstance(v, ast.FormattedValue):
                out.append(("!r" if v.conversion == ord("r") else "", v.value))
            else:
                out += parts(v)
        return out
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return parts(node.left) + parts(node.right)
    pattern, values = None, []
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        words, pattern = parts(node.left), r"%[-+ #0-9.]*([a-zA-Z%])"
        values = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":  # fmt: skip
        words, pattern, values = parts(node.func.value), r"\{\w*(!r)?[^}]*\}", node.args
    if pattern is None or not all(isinstance(w, str) for w in words):
        return [("", node)]
    text, left, out, end = "".join(map(str, words)), list(values), [], 0
    for m in re.finditer(pattern, text):
        out.append(text[end : m.start()])
        end = m.end()
        if m[0] == "%%":
            out.append("%")
        else:
            out.append(("!r" if m[1] in ("r", "!r") else "", left.pop(0) if left else node))  # fmt: skip
    return [*out, text[end:]]


def words_joined(node: ast.AST) -> bool:
    """`" ".join(...)`: a list whose words stand one after the other"""
    return isinstance(node, ast.Call) and ast.unparse(node.func) == "' '.join"


def wrong(node: ast.AST) -> list[str]:
    """the values in a named command that are written for Python or JSON, or in quotes put on by hand"""
    out, before, found = parts(node), "", []
    for i, p in enumerate(out):
        if isinstance(p, str):
            before += p
            continue
        how, value = p
        named = re.sub(r"\b(this|another) frostline ", "the program ", before)
        if words_joined(value):
            found += ["join"] if JOINED.search(named) else []
        elif CALL.search(named):
            after = out[i + 1] if i + 1 < len(out) else ""
            name = ast.unparse(value.func).split(".")[-1] if isinstance(value, ast.Call) else ""  # fmt: skip
            if how or name in ("dumps", "repr"):
                found.append(how or name)
            elif before[-1:] in ("'", '"') and isinstance(after, str) and after[:1] == before[-1]:  # fmt: skip
                found.append(f"{before[-1]} by hand")
            elif name not in ("shell_word", "quote") and NOT_OUR_WORDS.search(last_name(value)):  # fmt: skip
                found.append(f"nothing around {last_name(value)}")
        before += "x"
    return found


class NoOtherQuoting(unittest.TestCase):
    def test_no_named_call_quotes_a_word_for_python(self) -> None:
        said, read = [], 0
        for path in sorted([*TOOLS.glob("*.py"), *(TOOLS / "frostline_commands").glob("*.py")]):  # fmt: skip
            read += 1
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, (ast.BinOp, ast.JoinedStr, ast.Call)):
                    said += [f"{path.name}:{node.lineno}: {how}" for how in wrong(node)]
        self.assertGreater(read, 80)
        self.assertEqual(said, [], "frostline_errors.shell_word writes a word for a shell")  # fmt: skip

    def test_the_rule_sees_each_way(self) -> None:
        for source, want in (
            ("'frostline wait %s --gone' % json.dumps(label)", 1),
            ("'frostline wait %r' % label", 1),
            ("f'frostline tap {label!r}'", 1),
            ("'frostline tap \"{}\" --index 0'.format(label)", 1),
            ("'chmod 600 ' + repr(path)", 1),
            ("'cd ' + folder", 1),
            ("'flb ' + ' '.join(words)", 1),
            ("'frostline ' + ' '.join(words)", 1),
            ("f\"frostline --device {device} {' '.join(words)}\"", 1),
            ("'frostline tap ' + ERR.shell_word(label)", 0),
            ("'frostline look   (%r is not there)' % label", 0),
            ("'no label %r' % label", 0),
            ("f'frostline up --dev --app {a.app}'", 1),
            ("'chmod -R a+rX %s   (then again)' % src", 1),
            ("'frostline up {}'.format(getattr(a, 'target', None) or app)", 1),
            ("'frostline --device %s down' % device", 0),
            ("'frostline update %s' % ' '.join(argv)", 1),
            ("'frostline update %s' % shlex.join(argv)", 0),
            ("f'sudo bash {home}/install/install.sh --yes'", 1),
            ("'flb run %s starts it' % target", 1),
        ):
            with self.subTest(source):
                self.assertEqual(len(wrong(ast.parse(source, mode="eval").body)), want)


# A next step is one command that runs as it stands, or it is absent; words for a person stand in its hint (frostline_errors.Step). The tests
# below hold that without a phone: each step they can reach is split by a shell and given to Frostline's own parser, and none is written as text.
# canon/go/archtest/pasted_commands_test.go does the same for the Go code.

GO = TOOLS.parents[1] / "go/domain/nextstep"
HELP_TEXTS = {
    "specs.py",
    "interactive_specs.py",
    "launch_specs.py",
}  # `command   (what it does)` is the form of an example
NEXT_NAME = re.compile(r"^(?:next|nxt)(?:_|$)|_next$|_NEXT$|^NEXT_")
A_FORM = re.compile(
    r"^(?:<.*>|\.\.\.|[A-Z][A-Z_]{2,}(?:,[A-Z]+)*|N|S)$"
)  # a word the reader has to fill in
IN_WORDS = re.compile(r"(?:^|[^\w-])frostline (?:-|[a-z])")


@functools.cache
def the_parser() -> argparse.ArgumentParser:
    return CORE.parser()


@functools.cache
def own_parsers() -> set[str]:
    """the verbs whose words another parser reads: the Go front's, setup and its like, the extensions' and rn"""
    operations = json.loads((TOOLS / "verbs.json").read_text(encoding="utf-8"))
    front = {n for n, o in operations["operations"].items() if not o.get("parser")}
    shipped = {p.name.split(".")[0] for p in TOOLS.glob("*.ext.json")}
    return front | shipped | {*CORE.CU.EXTRA_VERBS, "rn"}


def refused(words: list[str]) -> str | None:
    """why WORDS are no call of Frostline, None when they are; a call of another program is not looked into"""
    if words[:1] == ["sudo"] and "frostline" in words:
        words = words[words.index("frostline") :]
    if words[:1] != ["frostline"]:
        return None
    call = words[1:]
    while call[:1] in (["--device"], ["--context"]):
        call = call[2:]
    if form := next(filter(A_FORM.match, call), None):
        return f"{words} has a place to fill in: {form}"
    if not call or call[0] in own_parsers() or " ".join(call[:2]) in own_parsers():
        return None
    said = io.StringIO()
    try:
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            the_parser().parse_args(call)
    except SystemExit as e:
        return None if e.code == 0 else f"{words} is refused: {said.getvalue()[:300]}"
    return None


def one_command(line: str) -> str | None:
    """why LINE is no command that runs as it stands, None when it is one"""
    if not re.match(r"(?:sudo )?frostline ", line):
        return (
            None if re.match(r"(?:sudo |chmod |stack/)", line) else f"{line!r} is words"
        )
    try:
        words = bash(line.removeprefix("sudo "))[0]
    except subprocess.CalledProcessError as e:
        return f"{line!r} is no command: {e.stderr[:200]!r}"
    if " ".join(map(ERR.shell_word, ["frostline", *words])) != line.removeprefix(
        "sudo "
    ):
        return f"{line!r} is not one command: a shell reads {words}"
    return refused(["frostline", *words])


class StepsOfAnError(unittest.TestCase):
    """the table of the standing next steps"""

    def test_each_runs_and_names_the_phone(self) -> None:
        for kind in [*CORE.NEXT_BY_KIND, "usage"]:
            step = CORE.default_next(kind, "device pause")
            assert step is not None, kind
            for device in (None, "d1"):
                said = step.said(device)
                self.assertTrue(said.get("next") or said.get("hint"), kind)
                self.assertNotRegex(said.get("hint", ""), IN_WORDS, "nothing puts the phone in it")  # fmt: skip
                for line in [said.get("next"), *said.get("or", [])]:
                    if line is None:
                        continue
                    self.assertNotIn("down", line.split(), "a table cannot know who started the device")  # fmt: skip
                    self.assertIsNone(one_command(line), kind)
                    if device and not ERR.about_no_phone(line.split()[1:]):
                        self.assertTrue(line.startswith("frostline --device d1 "), line)  # fmt: skip

    def test_go_has_the_same_table_and_the_same_commands_without_a_phone(self) -> None:
        if not GO.is_dir():
            self.skipTest("an installed kit has no Go source")
        table = json.loads(
            (GO.parents[1] / "archtest/testdata/next_by_kind.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual({k: step.said("d1") for k, step in CORE.NEXT_BY_KIND.items()}, table)  # fmt: skip
        names = (GO / "phone.go").read_text(encoding="utf-8")
        names = names[names.index("var aboutNoPhone") : names.index("\n}\n")]
        self.assertEqual(ERR.ABOUT_NO_PHONE, set(re.findall(r'"([a-z ]+)": true', names)))  # fmt: skip


class Steps(unittest.TestCase):
    """frostline_errors.Step"""

    def test_it_is_written_for_the_call_it_answers(self) -> None:
        label = "Don't `id`"
        for step, device, want in (
            (ERR.Step("look"), None, {"next": "frostline look"}),
            (ERR.Step("look"), "solo", {"next": "frostline look"}),
            (ERR.Step("tap", label, "--index", 0), "d1", {"next": "frostline --device d1 tap 'Don'\"'\"'t `id`' --index 0"}),
            (ERR.Step("--device", "d2", "down"), "d1", {"next": "frostline --device d2 down"}),
            (ERR.Step("tap", "--", "--device"), "d1", {"next": "frostline --device d1 tap -- --device"}),
            (ERR.Step("app", "list"), "d1", {"next": "frostline app list"}),
            (ERR.Step("up", "App"), "auto", {"next": "frostline --device auto up App"}),
            (ERR.Step("look"), "auto", {"next": "frostline look"}),
            (ERR.Step("600", "/a b", program="chmod"), "d1", {"next": "chmod 600 '/a b'"}),
            (ERR.Step(hint="ask"), "d1", {"hint": "ask"}),
            (ERR.Step("look", hint="one", ways=[ERR.Step("status", hint="two"), ERR.Step("look")]), "d1",
             {"next": "frostline --device d1 look", "hint": "one; two", "or": ["frostline --device d1 status"]}),
        ):  # fmt: skip
            with self.subTest(want):
                self.assertEqual(step.said(device), want)

    def test_an_answer_and_a_refusal_are_settled(self) -> None:
        answer = {"next": ERR.Step("look"), "hint": "old", "rows": [{"next": ERR.Step("down")}, {"next": "as it was"}, 1]}  # fmt: skip
        self.assertEqual(ERR.settled(answer, "d1"), {"next": "frostline --device d1 look", "rows": [{"next": "frostline --device d1 down"}, {"next": "as it was"}, 1]})  # fmt: skip
        with mock.patch.object(CORE, "DEVICE", "d1"):
            self.assertEqual(CORE.Fail("gone", "it ended", next=ERR.Step("autopsy", hint="why")).extra, {"next": "frostline --device d1 autopsy", "hint": "why"})  # fmt: skip
            self.assertEqual(CORE.Fail("busy", "x").extra, CORE.NEXT_BY_KIND["busy"].said("d1"))  # fmt: skip

    def test_a_step_is_no_json_by_itself(self) -> None:
        with self.assertRaises(TypeError):
            json.dumps({"next": ERR.Step("look")})

    def test_a_person_reads_each_part_on_its_own_line(self) -> None:
        plain: Any = SimpleNamespace(mark=lambda _: "x", c=lambda _style, text: text)
        said = ERR.Step("look", hint="why", ways=[ERR.Step("status")]).said("d1")
        lines = HUMAN.failure(plain, "tap", "not-found", "no label", {**said, "why": None})  # fmt: skip
        self.assertEqual([" ".join(line.split()) for line in lines[-3:]], ["Next: frostline --device d1 look", "Or: frostline --device d1 status", "Hint: why"])  # fmt: skip
        self.assertNotIn("Next:", "".join(HUMAN.failure(plain, "tap", "ambiguous", "two", {"hint": "a longer label"})))  # fmt: skip


def tools() -> list[Path]:
    return sorted([*TOOLS.glob("*.py"), *(TOOLS / "frostline_commands").glob("*.py")])


# the functions whose steps may end a phone: the call itself had to do with ending or starting that one
MAY_END = {
    "frostline_core.py:_next_down": "for a session whose launch is dead: nobody works on it",
    "frostline_errors.py:home_not_ready": "this up started the phone, and its home screen never came",
    "frostline_errors.py:loader_says": "this up started the phone, and no start of this app or this iOS draws a picture",
    "frostline_errors.py:own_check_ended": "this up started the phone",
    "up_effects.py:finish_launch": "this up started the phone",
    "host_reads.py:_gc": "gc's own answer: the list that it just showed",
}


def functions(tree: ast.AST) -> Iterator[tuple[str, ast.AST]]:
    """each node of a file with the name of the function that it stands in"""

    def walk(node: ast.AST, name: str) -> Iterator[tuple[str, ast.AST]]:
        for child in ast.iter_child_nodes(node):
            here = (
                child.name
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                else name
            )
            yield here, child
            yield from walk(child, here)

    return walk(tree, "")


class StepsInTheCode(unittest.TestCase):
    def test_every_step_is_a_call_the_parser_takes(self) -> None:
        steps = 0
        ended = set()
        for path in tools():
            for inside, node in functions(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call) or ast.unparse(node.func) not in ("ERR.Step", "host.ERR.Step", "Step"):  # fmt: skip
                    continue
                steps += 1
                where = f"{path.name}:{node.lineno}"
                extra = {k.arg: k.value for k in node.keywords}
                for part in ast.walk(extra["hint"]) if "hint" in extra else ():
                    if isinstance(part, ast.Constant) and isinstance(part.value, str):
                        self.assertNotRegex(part.value, IN_WORDS, f"{where}: nothing puts the phone in it")  # fmt: skip
                named = [a.value for a in node.args if isinstance(a, ast.Constant)]
                if "program" not in extra and ERR.harms(named):
                    ended.add(f"{path.name}:{inside}")
                    self.assertIn(f"{path.name}:{inside}", MAY_END, f"{where}: {named}: ERR.start_again says it without the command")  # fmt: skip
                if "program" in extra or any(isinstance(a, ast.Starred) for a in node.args) or not node.args:  # fmt: skip
                    continue
                words = [a.value if isinstance(a, ast.Constant) else None for a in node.args]  # fmt: skip
                verb = 2 if words[0] == "--device" else 0
                if words[verb] is None:  # the verb itself is a value
                    continue
                values = itertools.product(("Don't Größe", "7", "d2", "up"), repeat=words.count(None))  # fmt: skip
                said = [refused(["frostline", *(str(next(v) if w is None else w) for w in words)]) for v in map(iter, values)]  # fmt: skip
                self.assertIn(None, said, where)
        self.assertGreater(steps, 30)
        self.assertEqual(ended, set(MAY_END), "a function that ends nothing any more stands on the list")  # fmt: skip

    def test_a_step_that_harms_is_seen(self) -> None:
        for line, want in {
            "down": True, "down --all --wait": True, "--device d1 down --wait": True, "gc --yes": True, "gc --yes --free-to 9": True, "state clear App": True,
            "state rm x": True, "app remove App": True, "team remove ana --force": True,
            "gc --free-to 9": False, "down --help": False, "relaunch": False, "device list": False, "app list": False, "tap down": False,
        }.items():  # fmt: skip
            with self.subTest(line):
                self.assertEqual(ERR.harms(line.split()), want)


def leaves(node: ast.AST) -> Iterator[ast.expr]:
    """the values that one can be: both sides of a condition, each value of a table"""
    if isinstance(node, ast.IfExp):
        yield from itertools.chain(leaves(node.body), leaves(node.orelse))
    elif isinstance(node, ast.BoolOp):
        yield from itertools.chain.from_iterable(map(leaves, node.values))
    elif isinstance(node, ast.Dict):
        yield from itertools.chain.from_iterable(map(leaves, node.values))
    elif isinstance(node, (ast.List, ast.Set)):
        yield from itertools.chain.from_iterable(map(leaves, node.elts))
    elif isinstance(
        node, ast.Tuple
    ):  # (what is asked for, its next step), or a list of such
        pairs = node.elts if node.elts and all(isinstance(e, ast.Tuple) for e in node.elts) else node.elts[-1:]  # fmt: skip
        yield from itertools.chain.from_iterable(map(leaves, pairs))
    elif isinstance(node, ast.expr):
        yield node


def is_text(node: ast.expr) -> bool:
    return any(isinstance(p, str) and p.strip() for p in parts(node)) or (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "join"
        and isinstance(node.func.value, ast.Constant)
    )


def is_next(node: ast.AST | None) -> bool:
    if isinstance(node, ast.Subscript):
        return is_next(node.slice)
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and bool(re.search(r"^(?:next|or|next_options)$|_next$", node.value))  # fmt: skip
    return bool(NEXT_NAME.search(called(node))) or called(node) == "HINTS"


def called(node: ast.AST | None) -> str:
    """the last name of a function or a variable"""
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""  # fmt: skip


Value = tuple[
    ast.AST, int | None
]  # an expression, and which one of the values that it gives back


def assigned(target: ast.AST, value: ast.expr) -> Iterator[tuple[ast.AST, Value]]:
    """each target of an assignment with its value"""
    if not isinstance(target, ast.Tuple):
        yield target, (value, None)
        return
    for i, one in enumerate(target.elts):
        same = isinstance(value, ast.Tuple) and len(value.elts) == len(target.elts)
        yield one, (value.elts[i], None) if same else (value, i)  # type: ignore[attr-defined]


def assignments(tree: ast.AST) -> Iterator[tuple[ast.AST, Value]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                yield from assigned(target, node.value)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and node.value:
            yield node.target, (node.value, None)


class Scope:
    """a function, or a file: what it gives its variables"""

    def __init__(self, node: ast.AST, around: Scope | None = None) -> None:
        self.node, self.around = node, around
        self.arguments = [a.arg for a in node.args.args] if isinstance(node, ast.FunctionDef) else []  # fmt: skip
        self.given: dict[str, list[Value]] = {}
        for target, value in assignments(node) if around else ((t, v) for n in getattr(node, "body", []) if isinstance(n, (ast.Assign, ast.AnnAssign)) for t, v in assignments(n)):  # fmt: skip
            if isinstance(target, ast.Name):
                self.given.setdefault(target.id, []).append(value)

    def values(self, name: str) -> list[Value]:
        return self.given.get(name) or (self.around.values(name) if self.around and name not in self.arguments else [])  # fmt: skip


class Tools:
    """the functions of all files by name, where only one has it, and which parameters they hand on to a next step"""

    def __init__(self, trees: Sequence[ast.AST]) -> None:
        self.scopes: dict[str, Scope | None] = {}
        self.taken: dict[str, set[str]] = {}
        for tree in trees:
            module = Scope(tree)
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef):
                    self.scopes[node.name] = None if node.name in self.scopes else Scope(node, module)  # fmt: skip
                    self.taken.setdefault(node.name, set()).update(a.arg for a in node.args.args if NEXT_NAME.search(a.arg))  # fmt: skip
        known = -1
        while known != (known := sum(map(len, self.taken.values()))):
            for tree in trees:
                next_texts(tree, self)

    def function(self, node: ast.AST) -> Scope | None:
        return self.scopes.get(called(node))


def next_texts(tree: ast.AST, world: Tools) -> list[ast.expr]:
    """the places that write a next step as text: a key, a keyword, a variable, a parameter or a function's result with that name, and what comes
    to one of those through a variable, a parameter or a function"""
    found: dict[tuple[int, int], ast.expr] = {}
    seen: set[tuple[int, int | None]] = set()
    module = Scope(tree)

    def add(value: Value, scope: Scope) -> None:
        node, at = value
        if (id(node), at) in seen:
            return
        seen.add((id(node), at))
        if at is not None and isinstance(node, ast.Tuple):
            node = node.elts[at] if at < len(node.elts) else ast.Constant(None)
            at = None
        for leaf in leaves(node):
            if isinstance(leaf, ast.Name):
                for other in scope.values(leaf.id):
                    add(other, scope)
                if leaf.id in scope.arguments and isinstance(scope.node, ast.FunctionDef):  # fmt: skip
                    world.taken.setdefault(scope.node.name, set()).add(leaf.id)
            elif is_text(leaf):
                found[leaf.lineno, leaf.col_offset] = leaf
            elif isinstance(leaf, ast.Call) and (there := world.function(leaf.func)):
                for inner in ast.walk(
                    there.node
                ):  # (an answer that it gives back is looked at by its own keys)
                    if isinstance(inner, ast.Return) and inner.value and not isinstance(inner.value, ast.Dict):  # fmt: skip
                        add((inner.value, at), there)

    def look(node: ast.AST, scope: Scope) -> None:
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if is_next(key):
                    add((value, None), scope)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for one, value in assigned(target, node.value) if node.value else ():
                    if is_next(one):
                        add(value, scope)
        elif isinstance(node, ast.Call):
            for word in node.keywords:
                if word.arg and NEXT_NAME.search(word.arg):
                    add((word.value, None), scope)
            name, there = called(node.func), world.function(node.func)
            if name == "AddError" and len(node.args) > 2:
                add((node.args[2], None), scope)
            for argument, given in zip(there.arguments if there else [], node.args, strict=False):  # fmt: skip
                if argument in world.taken[name]:
                    add((given, None), scope)
        elif isinstance(node, ast.FunctionDef) and NEXT_NAME.search(node.name):
            for inner in ast.walk(node):
                if isinstance(inner, ast.Return) and inner.value is not None:
                    add((inner.value, None), scope)

    def walk(node: ast.AST, scope: Scope) -> None:
        for child in ast.iter_child_nodes(node):
            here = Scope(child, module) if isinstance(child, ast.FunctionDef) else scope
            look(child, here)
            walk(child, here)

    walk(tree, module)
    return list(found.values())


class NoNextStepAsText(unittest.TestCase):
    def test_no_tool_writes_one(self) -> None:
        trees = {p.name: ast.parse(p.read_text(encoding="utf-8")) for p in tools() if p.name not in HELP_TEXTS}  # fmt: skip
        world = Tools(list(trees.values()))
        found = [
            f"{name}:{node.lineno}: {ast.unparse(node)[:120]}"
            for name, tree in trees.items()
            for node in next_texts(tree, world)
        ]
        self.assertEqual(found, [], "a next step is an ERR.Step: its words are the command and hint= is for a person")  # fmt: skip

    def test_the_rule_sees_each_way(self) -> None:
        for source, want in (
            ("raise Fail('usage', 'no', next='frostline look   (the labels)')", 1),
            ("out['next'] = 'frostline down; frostline up %s' % name", 1),
            ("return msg, {'why': 'x', 'next': f'frostline up {name}'}", 1),
            ("x = {'next_options': ['frostline down', 'frostline status']}", 2),
            ("nxt = 'frostline a' if a else 'frostline b'", 2),
            ("LOADER_NEXT = (('no such file', 'add the app again'), ('image not found', 'the same'))", 2),
            ("raise H.AddError('what', 'why', 'frostline app list')", 1),
            ("def flow_next(file):\n    return 'frostline test flow ' + file", 1),
            ("def r(why, nxt): pass\nr('it ended', 'frostline autopsy')", 1),
            ("def way_out(n):\n    return 'full', 'frostline gc --yes'\nwhy, way = GC.way_out(1)\nraise Fail('full', why, next=way)", 1),
            ("text = 'frostline look, then tap'\nout['next'] = text", 1),
            ("def f(late):\n    way = 'frostline look'\n    way += ', then tap'\n    return {'next': way}", 2),
            ("x = {'tree_next': 'frostline look', 'or': ['frostline a', 'frostline b']}", 3),
            ("out['next'] = ', or '.join(ways)", 1),
            ("def say(kind, way):\n    raise Fail(kind, next=way)\nsay('usage', 'frostline look')", 1),
            ("why = 'stopped by frostline down'\nraise Fail('usage', why, next=step)", 0),
            ("raise Fail('usage', 'stopped by frostline down', next=ERR.Step('look', hint='the labels'))", 0),
            ("out['next'] = step; nxt = extra.get('next'); f(next=None)", 0),
        ):  # fmt: skip
            with self.subTest(source):
                tree = ast.parse(source)
                self.assertEqual(len(next_texts(tree, Tools([tree]))), want)

    def test_a_step_that_does_not_run_is_seen(self) -> None:
        for line, want in (
            ("frostline look", True),
            ("frostline --device d1 wait 'Sign in' --contains --timeout 10", True),
            ("sudo frostline team add ana", True),
            ("frostline rn up", True),
            ("frostline look   (the visible labels)", False),
            ("frostline look, or wait", False),
            ("frostline down; frostline up", False),
            ("frostline up NAME", False),
            ("frostline look --no-such-option", False),
            ("frostline wait 'Sign in", False),
            ("open the screenshot named in this error", False),
        ):
            with self.subTest(line):
                self.assertEqual(one_command(line) is None, want, one_command(line))


if __name__ == "__main__":
    unittest.main()
