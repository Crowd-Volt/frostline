"""A laptop's `frostline mcp` runs Code Mode on the box: no value a script chooses opens a box file outside the caller's
own area (REVIEW-1685 finding 2). The broker's paths and a piped run's flow are Go now: codemode/runverbs ported_test.go,
codemode/run core_piped_linux_test.go and cli/coderun piped_flow_port_test.go."""

import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import frostline_overlay as overlay  # noqa: E402
import frostline_run_policy as policy  # noqa: E402


class FlowReferences(unittest.TestCase):
    def test_a_file_reference_is_refused_wherever_it_hides(self) -> None:
        head = "appId: a.b\n---\n"
        for flow in (
            head + "- runFlow: /home/alice/x.yaml\n",
            head + "- runFlow:\n    file: ../x.yaml\n",
            head + "- retry:\n    file: ${PATH}\n",
            head + "- addMedia: [/home/alice/x.png]\n",
            head + "- runFlow: {commands: [{addMedia: {files: [x.png]}}]}\n",
            head + "- runScript: /home/alice/x.js\n",
            head + "- assertScreenshot: /home/alice/x.png\n",
            head + "- runFlow: {commands: [{runFlow: x.yaml}]}\n",
            "appId: a.b\nonFlowStart:\n  - runFlow: x.yaml\n---\n- back\n",
            head + '- "run\\u0046low": x.yaml\n',
            head + "- runFlow: !!pairs [file: /home/alice/x.yaml]\n",
            head + "- runFlow: [[file, /home/alice/x.yaml]]\n",
            head + "- runFlow: {<<: {file: x.yaml}}\n",
            head + "- &a {runFlow: {commands: [*a]}}\n- runFlow: {file: x.yaml}\n",
            "- runFlow: [unclosed\n",
        ):
            with self.subTest(flow=flow):
                self.assertIsNotNone(policy.piped_flow_refusal(flow))

    def test_inline_commands_stay(self) -> None:
        flow = (
            "appId: a.b\n---\n- tapOn: file\n- runFlow:\n    when: {visible: x}\n    commands:\n      - back\n"
            "- retry: {maxRetries: 1, commands: [back]}\n- takeScreenshot: shot\n"
        )
        self.assertIsNone(policy.piped_flow_refusal(flow))
        self.assertIsNone(
            policy.piped_flow_refusal(
                "appId: a.b\n---\n- &a {runFlow: {commands: [*a]}}\n"
            )
        )

    def test_a_piped_session_never_gets_the_dev_overlay(self) -> None:
        self.assertIn(policy.PIPE_ENV, overlay.ROUTE_ENV)


if __name__ == "__main__":
    unittest.main()
