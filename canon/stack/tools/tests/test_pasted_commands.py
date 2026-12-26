"""A command that a refusal or a next step names is pasted into a shell. A label, an app's name and a path in it are not our words: each is
one word there (frostline_errors.shell_word or shlex.quote)."""

from __future__ import annotations

import ast
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import frostline_errors as ERR
import frostline_human as HUMAN
import frostline_setup as SETUP
import frostline_stats as STATS
import frostline_store as STORE

TOOLS = Path(ERR.__file__).parent
TEXTS = [
    "Save", "Sign in", "", "#12", "~", "*", "x;touch ran", "$(touch ran)", "`touch ran`", "Pay $5", "Don't Allow", "Don’t Allow", 'say "hi"',
    "back\\slash", "x' ; touch ran; '", "'", "Größe", "設定", "two\nlines", "tab\there", "\x1b[31mred", "it's\x1b\\", "\x9b1m", "!!", "{a,b}",
]  # fmt: skip
CALL = re.compile(
    r"(?:^|[^\w-])(?:frostline (?:-|[a-z])|flb [a-z]|(?:sudo|chmod|chown|rm|kill|ssh) )(?:[^;,(\n `]| [^ (`])* ?$"
)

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

    def named(self, text: str, start: str, want: list[str]) -> None:
        call = text[text.index(start) :].split("   (")[0]
        self.assertEqual(bash(call), (want, False), call)

    def test_an_app_that_is_not_added(self) -> None:
        self.named(ERR.up_not_found_next(self.NAME, []), "frostline app add", ["app", "add", self.NAME + ".app"])  # fmt: skip

    def test_an_app_built_with_flb(self) -> None:
        said = ERR.up_not_found_next(self.NAME, ["Hello"])
        self.assertIn(f"flb run '{self.NAME}' starts it", said)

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


def wrong(node: ast.AST) -> list[str]:
    """the values in a named command that are written for Python or JSON, or in quotes put on by hand"""
    out, before, found = parts(node), "", []
    for i, p in enumerate(out):
        if isinstance(p, str):
            before += p
            continue
        how, value = p
        if CALL.search(re.sub(r"\b(this|another) frostline ", "the program ", before)):
            after = out[i + 1] if i + 1 < len(out) else ""
            name = ast.unparse(value.func).split(".")[-1] if isinstance(value, ast.Call) else ""  # fmt: skip
            if how or name in ("dumps", "repr"):
                found.append(how or name)
            elif name == "join" and "shlex." not in ast.unparse(value) and re.search(r"frostline [\w ]*$", before):  # fmt: skip
                found.append("join")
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


if __name__ == "__main__":
    unittest.main()
