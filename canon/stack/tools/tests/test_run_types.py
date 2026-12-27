import os
import sys
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))

import frostline_code_mode as code  # noqa: E402

DECLARATIONS = (TOOLS / "fl.d.ts").read_text(encoding="utf-8")


class RunTypes(unittest.TestCase):
    def test_diagnostic_declarations_have_typed_arguments_and_replies(self) -> None:
        declaration = DECLARATIONS
        for call in (
            "openUrl(options: { url: string; wait?: number; noUniversal?: boolean }): FrostlineOpenUrl",
            'probe(options: { url: string; timeout?: number; method?: "GET" | "HEAD"; contains?: string }): FrostlineProbe',
            'logs(options?: { source?: "js" | "native" | "app-stdout"; tail?: number; grep?: string; sinceLast?: boolean }): FrostlineLogs',
            "autopsy(): FrostlineAutopsy",
            "assert_clean(options?: { check_logs?: boolean; timeout?: number })",
        ):
            with self.subTest(call=call):
                self.assertIn(call, declaration)

    def test_checked_in_declaration_matches_broker_and_manifest(self):
        # the worker's operations are go/codemode/run TestArgvIsTheContainedChain's exact list
        for unwanted in (
            "FrostlineVerbs",
            "pos: [arg1",
            "tap-label",
            "ui-tree",
            "d." + "verb",
            "_supervise",
        ):
            self.assertNotIn(unwanted, DECLARATIONS)

    def test_the_net_namespace_is_probe_status_and_forward_whatever_the_kit_declares(
        self,
    ) -> None:
        net = DECLARATIONS.split("interface FrostlineNetNamespace {", 1)[1].split(
            "\n}", 1
        )[0]
        self.assertNotIn(
            "record(", net
        )  # d.record is the device's take; net.record (the network tape) is gone
        # the network tape (net.record, net.replay) is gone: no method of the catalog waits on a kit capability
        for capabilities in ((), ("network-tape",)):
            with mock.patch.object(
                code, "kit_capabilities", return_value=capabilities, create=True
            ):
                self.assertEqual(
                    [
                        x["path"]
                        for x in code.entries()
                        if x["path"].startswith("d.net.")
                    ],
                    [
                        "d.net.calls",
                        "d.net.fake",
                        "d.net.clear",
                        "d.net.probe",
                        "d.net.status",
                        "d.net.forward",
                    ],
                )

    def test_advanced_methods_remain_in_their_namespaces(self) -> None:
        docs = DECLARATIONS
        self.assertIn("// Advanced\n  /**\n   * Check whether the frame", docs)
        self.assertIn("// Advanced\n  /**\n   * Remove a named app-data snapshot", docs)
