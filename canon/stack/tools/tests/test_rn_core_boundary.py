"""Keep framework names out of the installed command and device runtime."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
FRAMEWORK = re.compile(
    rb"(?:react[-_ ]native|\b(?:expo|metro|rn)(?:\b|_)|RCTContent|EXDevMenu)",
    re.IGNORECASE,
)


def framework_references() -> dict[str, int]:
    targets = [ROOT / "canon/remote/frostline"]
    targets.extend(
        ROOT / "runtime/demoapp-launch" / name for name in ("run.py", "ui_observer.m")
    )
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
        count = len(FRAMEWORK.findall(path.read_bytes()))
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
