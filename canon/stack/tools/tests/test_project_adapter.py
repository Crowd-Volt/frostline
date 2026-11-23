import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_dev as DEV
import frostline_project as PROJECT


class ProjectAdapter(unittest.TestCase):
    def test_cold_and_reload_require_immutable_source_trust(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project = root / ".frostline" / "project.yaml"
            project.parent.mkdir(mode=0o700)
            project.write_text("app: Fixture\nreload:\n  kind: local-test\n")
            project.chmod(0o600)
            subprocess.run(
                ["git", "init", "-q", str(root)],
                check=True,
                stdin=subprocess.DEVNULL,
            )
            summary = PROJECT.summary(root, home=root)
            forbidden_cli = mock.Mock(return_value=(0, {"ok": True}))
            for reload in (False, True):
                with self.subTest(reload=reload):
                    status, result = DEV.dev(
                        summary, forbidden_cli, reload=reload, no_recipe=True
                    )
                    self.assertEqual(status, 2)
                    self.assertEqual(result["error"], "untrusted-source")
            self.assertTrue(
                all(call.args == (["status"],) for call in forbidden_cli.call_args_list)
            )

    def test_a_trusted_adapter_launches_cold_and_reloads_with_its_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project = root / ".frostline" / "project.yaml"
            project.parent.mkdir(mode=0o700)
            project.write_text(
                "app: Fixture\nreload:\n  kind: fixture\n  config: {service: packager, ready: Home}\n"
            )
            project.chmod(0o600)
            summary = PROJECT.summary(root, home=root)
            config = {
                "kind": "fixture",
                "config": {"service": "packager", "ready": "Home"},
            }
            session = {}

            def cli(args: list[str], **_: object) -> tuple[int, dict]:
                if args[0] == "apps":
                    return 0, {
                        "ok": True,
                        "apps": [{"name": "Fixture", "bundle_id": "com.x"}],
                    }
                if args[0] == "status":
                    return (
                        (0, dict(session, state="ready"))
                        if session
                        else (3, {"ok": False})
                    )
                raise AssertionError(
                    f"core must not launch or reload an adapter project itself: {args}"
                )

            def adapter(cfg: dict, device: str | None, request: dict) -> dict:
                requests.append(request)
                if request["action"] == "up":
                    session.update(
                        app={"bundle_id": "com.x", "display": "Fixture"}, session="s1"
                    )
                    return {"ok": True, "state": "ready"}
                return {"ok": True, "bundle_ok_s": 1.0}

            requests = []
            with (
                mock.patch.object(
                    DEV.DS,
                    "resolve_trusted_exec_reload",
                    return_value=("a" * 40, config, None),
                ),
                mock.patch.object(DEV, "adapter_available", return_value=True),
                mock.patch.object(DEV, "run_adapter", side_effect=adapter),
                mock.patch.object(DEV, "live_jobs", return_value=[]),
            ):
                status, result = DEV.dev(
                    summary,
                    cli,
                    no_recipe=True,
                    launch=["--variant=x"],
                    trust_source="a" * 40,
                )
                self.assertEqual((status, result["ok"]), (0, True), result)
                status, result = DEV.dev(
                    summary, cli, reload=True, no_recipe=True, trust_source="a" * 40
                )
                self.assertEqual((status, result["ok"]), (0, True), result)
            self.assertEqual([r["action"] for r in requests], ["up", "reload"])
            self.assertEqual(
                (requests[0]["app"], requests[0]["launch"]),
                ("Fixture", ["--variant=x"]),
            )

    def test_adapter_resolution_only_considers_the_kit_entry(self) -> None:
        import frostline_ext as EXT

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            candidate = bin_dir / "frostline-reload-fixture"
            candidate.write_text("#!/bin/sh\nexit 37\n")
            candidate.chmod(0o755)
            with (
                mock.patch.dict("os.environ", {"PATH": str(bin_dir)}),
                mock.patch.object(
                    EXT, "_open_pinned_file", return_value=None
                ) as open_file,
            ):
                self.assertIsNone(EXT.resolve_shipped_adapter("fixture", root))
            open_file.assert_called_once_with(
                root / "libexec/frostline/frostline-reload-fixture", shipped=True
            )
