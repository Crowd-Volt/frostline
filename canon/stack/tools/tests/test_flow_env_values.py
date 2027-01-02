"""The values of a flow's `env:` are read by Maestro's rule: each ${...} by what stands outside of the map, and a name that is not set is undefined
where an expression asks for it (`USER: ${USER || "ada"}`)."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-flow-env-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402
import frostline_maestro as M  # noqa: E402

DEFAULT = '${USER || "ada"}'


def outside(**cli: str) -> M.Env:
    return M.Env(cli, process={})


class Expressions(unittest.TestCase):
    def test_a_name_that_is_not_set_is_undefined_where_it_is_asked_for(self) -> None:
        for text, value in (
            (DEFAULT, "ada"),
            ('${USER ? "one" : "none"}', "none"),
            ("${!USER}", True),
            ("${USER == null}", True),
            ('${USER !== "ada"}', True),
            ('${"ada" && USER == "ada"}', False),
        ):
            with self.subTest(text=text):
                self.assertEqual(M.substitute(text, outside()), value)

    def test_a_name_that_is_not_set_is_never_written_as_a_text(self) -> None:
        for text in ("${USER}", "to ${USER}", '${USER + "x"}', "${USER || OTHER}"):
            with (
                self.subTest(text=text),
                self.assertRaisesRegex(M.NotSet, "is not set"),
            ):
                M.substitute(text, outside())


class Values(unittest.TestCase):
    def values(self, env: dict, **cli: str) -> M.Env:
        out = outside(**cli)
        return out.child(out.values(env, {}))

    def test_a_default_and_what_the_call_gives(self) -> None:
        self.assertEqual(self.values({"USER": DEFAULT}).get("USER"), "ada")
        self.assertEqual(self.values({"USER": DEFAULT}, USER="bo").get("USER"), "bo")
        self.assertEqual(self.values({"N": 3, "ON": "yes"}).get("N"), 3)

    def test_the_values_of_one_map_do_not_see_each_other(self) -> None:
        env = self.values({"A": "inside", "B": "${A}"}, A="outside")
        self.assertEqual(env.get("B"), "outside")

    def test_a_value_that_misses_a_name_is_a_fault_of_the_step_that_reads_it(
        self,
    ) -> None:
        env = self.values({"URL": "https://${HOST}/", "USER": "ada"})
        self.assertEqual(env.get("USER"), "ada")
        self.assertEqual(env.visible(), {"USER": "ada"})
        with self.assertRaisesRegex(M.NotSet, "variable HOST is not set"):
            env.get("URL")

    def test_what_is_no_expression_names_its_variable(self) -> None:
        with self.assertRaisesRegex(M.ExprError, "env USER: "):
            self.values({"USER": "${ada ||}"})


class Flows(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(scratch_dir(prefix="fl-flow-env-flow-")).resolve()
        self.typed: list[str] = []

    def write(self, name: str, text: str) -> None:
        (self.dir / name).write_text(text)

    def play(self, *extra: str) -> dict:
        args = F.parser().parse_args(
            ["test", "flow", str(self.dir / "main.yaml"), *extra]
        )

        def step(_s: object, st: dict, *_a: object) -> dict:
            self.typed.append(st["arg"])
            return {}

        session = {"id": "s", "state": "ready", "run": str(self.dir), "app": {}}
        session["app"] = {"bundle_id": "dev.example.app"}
        with (
            mock.patch.object(F, "flow_step", step),
            mock.patch.object(F, "read_session", return_value=session),
            mock.patch.object(F, "live_session", return_value=session),
        ):
            return F.cmd_flow(args)

    def test_a_flow_and_the_flows_it_runs(self) -> None:
        self.write(
            "main.yaml",
            f"appId: dev.example.app\nenv:\n  USER: {DEFAULT}\n---\n- inputText: ${{USER}}\n"
            "- runFlow: {file: sub.yaml}\n- runFlow: {file: sub.yaml, env: {CITY: Rome, WHO: '${USER}'}}\n",
        )
        self.write(
            "sub.yaml",
            "appId: dev.example.app\nenv:\n  CITY: ${CITY || 'Oslo'}\n  WHO: ${WHO || 'nobody'}\n---\n"
            "- inputText: ${CITY} ${WHO} ${USER}\n",
        )
        self.assertTrue(self.play()["ok"])
        self.assertEqual(self.typed, ["ada", "Oslo nobody ada", "Rome ada ada"])
        self.typed.clear()
        self.assertTrue(self.play("-e", "USER=bo")["ok"])
        self.assertEqual(self.typed, ["bo", "Oslo nobody bo", "Rome bo bo"])

    def test_the_header_wins_over_the_call(self) -> None:
        """Maestro's own test "Case 162 - flow env overrides baseEnv"."""
        self.write(
            "main.yaml",
            "appId: dev.example.app\nenv:\n  RUN_LABEL: from-flow\n---\n- inputText: ${RUN_LABEL}\n",
        )
        said = self.play("-e", "RUN_LABEL=s3cret-label")
        self.assertEqual(self.typed, ["from-flow"])
        self.assertEqual(said["env_overruled"], ["RUN_LABEL"])
        self.assertIn("gives RUN_LABEL another value", said["warning"])
        self.assertNotIn("s3cret-label", str(said))

    def test_what_the_call_misses_overrules_nothing(self) -> None:
        self.write(
            "main.yaml",
            "appId: dev.example.app\n---\n- runFlow: {file: sub.yaml, env: {CITY: '${NOWHERE}'}}\n",
        )
        self.write(
            "sub.yaml",
            "appId: dev.example.app\nenv: {CITY: Bonn}\n---\n- inputText: ${CITY}\n",
        )
        self.assertNotIn("warning", self.play())
        self.assertEqual(self.typed, ["Bonn"])

    def test_one_login_for_two_users(self) -> None:
        self.write(
            "main.yaml",
            "appId: dev.example.app\n---\n"
            "- runFlow: {file: login.yaml, env: {USER: ada}}\n- runFlow: {file: login.yaml, env: {USER: bo}}\n- inputText: ${USER}\n",
        )
        self.write(
            "login.yaml",
            "appId: dev.example.app\nenv:\n  USER: ${USER || 'nobody'}\n---\n- inputText: ${USER}\n",
        )
        said = self.play("-e", "USER=cy")
        self.assertEqual(self.typed, ["ada", "bo", "cy"])
        self.assertNotIn("warning", said)

    def test_the_header_of_a_flow_that_another_runs_has_the_last_word(self) -> None:
        self.write(
            "main.yaml",
            "appId: dev.example.app\nenv: {CITY: Rome}\n---\n- runFlow: {file: sub.yaml, env: {CITY: Oslo}}\n",
        )
        self.write(
            "sub.yaml",
            "appId: dev.example.app\nenv: {CITY: Bonn}\n---\n- inputText: ${CITY}\n",
        )
        said = self.play("-e", "CITY=Lima")
        self.assertEqual(self.typed, ["Bonn"])
        self.assertEqual(said["env_overruled"], ["CITY"])

    def test_a_condition_on_a_name_that_is_not_set_is_no(self) -> None:
        self.write(
            "main.yaml",
            "appId: dev.example.app\n---\n- runFlow:\n    when: {true: '${SMOKE}'}\n    commands: [{inputText: smoke}]\n",
        )
        said = self.play()
        self.assertEqual((said["ok"], self.typed), (True, []))
        self.assertEqual(said["steps"][0]["status"], "skipped")
        self.play("-e", "SMOKE=true")
        self.assertEqual(self.typed, ["smoke"])


if __name__ == "__main__":
    unittest.main()
