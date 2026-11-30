"""REVIEW-1799 probe. Goes in canon/stack/tools/tests/.
Run: cd canon/stack/tools && python3 -m unittest tests.test_review1799_service_principal -v

`exec --up APP` (frostline_exec.device_session) and a flow's launchApp/openLink relaunch (frostline_core.cmd_relaunch) now run the
installed front from inside the service-side CLI. The front runs as the service uid, so the core admits it as RoleService
(api/local/policy.go Admit), Account "", and the step gets no SUDO_USER (adapters/pyruntime Environ): CALLER is None in the step.
Stock ran the same `up` as a child that kept SUDO_USER (CALLER = the member). This shows what CALLER None changes for the
launch the member asked for: which app a name resolves to, and which saved-data store the session uses."""

import plistlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
sys.path.insert(0, str(TOOLS))
import frostline_human as H  # noqa: E402


def app(root: Path, rel: str, bundle: str, display: str) -> None:
    p = root / "apps" / (rel + ".app")
    p.mkdir(parents=True)
    with open(p / "Info.plist", "wb") as f:
        plistlib.dump(
            {
                "CFBundleIdentifier": bundle,
                "CFBundleDisplayName": display,
                "CFBundleExecutable": "x",
            },
            f,
        )


class ServicePrincipalLaunch(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="fl-r1799sp-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        app(self.root, "bob/Secret", "com.bob.secret", "Payroll")  # bob's private app
        app(self.root, "Shared", "com.box.shared", "Shared")
        self.cfg = SimpleNamespace(state=self.root)

    def resolve(self, caller: str | None, name: str) -> str | None:
        with (
            mock.patch.object(H, "CALLER", caller),
            mock.patch.object(H, "runtime_layer", return_value=None),
        ):
            return H.resolve_registry_app(self.cfg, name)

    def test_as_the_member_bobs_private_app_is_only_reachable_as_owner_slash_name(
        self,
    ) -> None:
        for name in ("Payroll", "payroll", "com.bob.secret", "secret", "Secret"):
            self.assertIsNone(self.resolve("alice", name), name)

    def test_as_the_service_principal_every_spelling_reaches_bobs_private_app(
        self,
    ) -> None:
        leaked = [
            n
            for n in ("Payroll", "payroll", "com.bob.secret", "secret")
            if self.resolve(None, n)
        ]
        self.assertEqual(
            leaked,
            [],
            f"BUG: alice's `exec --up NAME` (service principal, CALLER None) resolves {leaked} to bob/Secret",
        )


if __name__ == "__main__":
    unittest.main()
