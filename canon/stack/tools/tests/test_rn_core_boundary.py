"""Keep framework names out of the installed command and device runtime."""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
FRAMEWORK = re.compile(
    rb"(?:react[-_ ]native|\b(?:expo|metro|rn)(?:\b|_)|RCTContent|EXDevMenu)",
    re.IGNORECASE,
)

# What a script reads about d.up({project}) and about the js_error of a log: the entries of two verbs in the catalogue, and the
# declarations made from it. Names in a description, no code; everywhere else and in every other entry there is none.
DESCRIBED = {"up", "logs"}


def without_descriptions(path: Path) -> bytes:
    if path.name == "verbs.json":
        catalog = json.loads(path.read_bytes())
        for verb in DESCRIBED:
            for key in ("doc", "keywords"):
                del catalog["operations"][verb]["agent"][key]
        return json.dumps(catalog).encode()
    if path.name == "fl.d.ts":
        lines = path.read_bytes().splitlines()
        return b"\n".join(x for x in lines if not x.lstrip().startswith(b"/** "))
    return path.read_bytes()


def framework_references() -> dict[str, int]:
    targets = [
        ROOT / "runtime/app-runner" / name for name in ("run.py", "ui_observer.m")
    ]
    for section in ("tools", "runner"):
        targets.extend(
            path
            for path in (ROOT / "canon/stack" / section).rglob("*")
            if path.is_file()
            and "tests" not in path.relative_to(ROOT).parts
            and path.suffix in ("", ".py", ".sh", ".json", ".ts", ".m")
        )
    findings = {}
    for path in targets:
        count = len(FRAMEWORK.findall(without_descriptions(path)))
        if count:
            findings[str(path.relative_to(ROOT))] = count
    return findings


class CoreBoundary(unittest.TestCase):
    def test_core_has_no_framework_names(self) -> None:
        findings = framework_references()
        self.assertEqual(
            sum(findings.values()),
            0,
            "Framework references in core source: " + ", ".join(sorted(findings)),
        )
