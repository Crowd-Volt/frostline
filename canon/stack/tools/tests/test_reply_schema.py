"""A CLI --json answer names its contract first: "schema": "frostline.<verb>/1" (canon/go/service/replyschema.go for Go verbs)."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]


def emitted(test: unittest.TestCase, record: str) -> dict:
    """the line frostline_core.emit prints for record (a Python literal) in --json mode, parsed"""
    state = Path(scratch_dir(test.addCleanup, prefix="fl-schema-"))
    env = dict(
        os.environ,
        FROSTLINE_HOME=str(HERE.parent),
        FROSTLINE_STATE=str(state),
        FROSTLINE_OUTPUT="json",
    )
    env.pop("FROSTLINE_JOURNAL", None)
    code = f"import sys; sys.path.insert(0, {str(HERE)!r})\nimport frostline_core as F\nF.emit({record})\n"
    done = subprocess.run(
        [sys.executable, "-B", "-c", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    test.assertEqual(done.returncode, 0, done.stderr[-400:])
    return json.loads(done.stdout)


class ReplySchema(unittest.TestCase):
    def test_a_json_answer_names_its_verbs_schema_first(self) -> None:
        answer = emitted(self, "{'ok': True, 'cmd': 'app list', 'apps': []}")
        self.assertEqual(list(answer)[:2], ["schema", "ok"])
        self.assertEqual(answer["schema"], "frostline.app list/1")

    def test_an_answer_with_its_own_schema_or_no_verb_is_left_alone(self) -> None:
        self.assertEqual(
            emitted(self, "{'ok': True, 'cmd': 'x', 'schema': 'other/2'}")["schema"],
            "other/2",
        )
        self.assertNotIn("schema", emitted(self, "{'ok': True}"))


if __name__ == "__main__":
    unittest.main()
