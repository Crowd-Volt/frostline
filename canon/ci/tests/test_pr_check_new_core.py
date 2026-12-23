"""The release check says when the core is not the last release's: every machine then builds a new shared cache."""

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "pr_check_new_core", Path(__file__).resolve().parents[1] / "pr_check.py"
)
assert spec is not None and spec.loader is not None
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)

RELEASE = {"FROSTLINE_KIT_RELEASE": "1"}


class NewCore(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        (self.repo / "canon/stack").mkdir(parents=True)
        self.git("init", "-q")
        patcher = patch.object(P, "REPO", self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)

    def git(self, *args: str) -> None:
        who = ["-c", "user.name=t", "-c", "user.email=t@localhost"]
        off = ["-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false"]
        subprocess.run(["git", "-C", str(self.repo), *who, *off, *args], check=True)

    def commit(self, core: str, tag: str = "") -> None:
        doc = {"core": {"sha256": core * 64}}
        (self.repo / "canon/stack/core.json").write_text(json.dumps(doc))
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        if tag:
            self.git("tag", tag)

    def said(self, env: dict[str, str]) -> list[str]:
        with patch.dict(os.environ, env):
            if not env:
                os.environ.pop("FROSTLINE_KIT_RELEASE", None)
            return P.new_core_warnings()

    def test_another_core_is_said_with_the_release_it_differs_from(self) -> None:
        self.commit("a", "v0.9.0")
        self.commit("b", "v0.10.0")  # newer than v0.9.0: versions, not words
        self.commit("c")
        (line,) = self.said(RELEASE)
        self.assertIn("differs from v0.10.0 (bbbbbbbbbb, now cccccccccc)", line)
        self.assertIn("builds a new shared cache", line)

    def test_the_same_core_says_nothing(self) -> None:
        self.commit("a", "v0.1.0")
        self.commit("a")
        self.assertEqual(self.said(RELEASE), [])

    def test_a_commit_that_is_tagged_already_is_compared_with_the_one_before(
        self,
    ) -> None:
        self.commit("a", "v0.1.0")
        self.commit("b", "v0.2.0")
        (line,) = self.said(RELEASE)
        self.assertIn("differs from v0.1.0", line)

    def test_no_release_check_says_nothing(self) -> None:
        self.commit("a", "v0.1.0")
        self.commit("b")
        self.assertEqual(self.said({}), [])

    def test_what_could_not_be_compared_is_said(self) -> None:
        self.commit("a")
        self.assertIn("no earlier release tag", self.said(RELEASE)[0])
        self.git("tag", "v0.1.0")
        self.commit("b")
        (self.repo / "canon/stack/core.json").write_text("{}")
        self.assertIn("was not compared", self.said(RELEASE)[0])


if __name__ == "__main__":
    unittest.main()
