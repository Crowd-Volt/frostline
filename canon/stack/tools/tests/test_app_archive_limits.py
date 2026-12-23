import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / 'tests'))
from _scratch import scratch_dir  # noqa: E402

os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))  # the core asks for a kit when it is loaded, and for a state
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-limits-'))
import frostline_human as H  # noqa: E402
import frostline_core as F  # noqa: E402  (before the client, which puts an installed kit's folder first)
import frostline_client as C  # noqa: E402


class Archives(unittest.TestCase):

    def test_snapshot_budget_includes_serialized_headers(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory) / 'App.app'
            app.mkdir()
            (app / 'Info.plist').write_bytes(b'fixture')
            with patch.object(H, 'APP_ARCHIVE_BYTES', 512):
                with self.assertRaisesRegex(OSError, 'serialized app input'):
                    C.snapshot_archive(app)


class PlistIngestionLimits(unittest.TestCase):
    def test_app_metadata_rejects_large_and_untyped_plists(self) -> None:
        import plistlib

        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "Input.app"
            bundle.mkdir()
            plist = bundle / "Info.plist"
            for value in (["array"], {"CFBundleExecutable": 42}, {"CFBundleSupportedPlatforms": [False]}):
                plist.write_bytes(plistlib.dumps(value))
                self.assertIsNone(H.app_info(bundle))
            plist.write_bytes(plistlib.dumps({"CFBundleName": "a" * H.APP_PLIST_BYTES}))
            self.assertGreater(plist.stat().st_size, H.APP_PLIST_BYTES)
            with patch.object(plistlib, "loads", side_effect=AssertionError("parser reached for oversize plist")):
                self.assertIsNone(H.app_info(bundle))


class RegistryNames(unittest.TestCase):
    def test_an_exact_name_is_answered_without_reading_the_other_apps(self) -> None:
        import plistlib
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as tmp:
            apps = Path(tmp) / "apps"
            for at in ("Demo.app", "Other.app", "bob/Demo.app"):
                (apps / at).mkdir(parents=True)
                (apps / at / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "t." + at}))
            (apps / "Broken.app").mkdir()
            cfg = SimpleNamespace(state=Path(tmp))
            with patch.object(H, "list_apps", side_effect=AssertionError("every app was read")):
                self.assertEqual(H.resolve_registry_app(cfg, "Demo"), str(apps / "Demo.app"))
                self.assertEqual(H.resolve_registry_app(cfg, "Demo.app"), str(apps / "Demo.app"))
                for name in ("demo", "bob/Demo", "../apps/Demo", "Broken", ""):
                    with self.subTest(name=name), self.assertRaises(AssertionError):
                        H.resolve_registry_app(cfg, name)

    def test_settings_is_the_app_of_the_runtime_asked_for(self) -> None:
        import json
        import plistlib
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp)
            record = {}
            for key in ("default", "later", "bare"):
                app = top / key / "RuntimeRoot" / H.SETTINGS_APP
                app.mkdir(parents=True)
                if key != "bare":
                    (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": key}))
                record[key] = {"runtime_base": {"path": str(top / key)}}
            (top / "machine.json").write_text(
                json.dumps(record["default"] | {"runtimes": {k: record[k] for k in ("later", "bare")}})
            )
            cfg = SimpleNamespace(state=top, cache=top)
            for runtime, want in ((None, "default"), ("later", "later")):
                for resolve in (H.resolve_registry_app, lambda c, n, r: H.resolve_app(c, n, runtime=r)):
                    self.assertEqual(resolve(cfg, "settings", runtime), str(top / want / "RuntimeRoot" / H.SETTINGS_APP))
            fallback = top / "runtimes" / H._runtimes().default_setup_key() / "RuntimeRoot" / H.SETTINGS_APP
            fallback.mkdir(parents=True)
            (fallback / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "default"}))
            for runtime in ("bare", "never set up"):  # never another runtime's app in its place
                self.assertIsNone(H.resolve_registry_app(cfg, "settings", runtime))


class TheRuntimeOfTheCall(unittest.TestCase):
    def test_the_asked_runtime_or_the_devices_own_is_handed_to_the_lookup(self) -> None:
        from types import SimpleNamespace

        key = "ios-99.0-99Z99-arm64"
        up, default = SimpleNamespace(runtime=key), SimpleNamespace(runtime=None)
        relaunch = SimpleNamespace(app="settings")  # its verb takes no --runtime
        on = {"state": "ready", "variant": "lean+runtime." + key}
        for args, session, alive, want in (
            (up, {}, False, key),
            (default, on, True, None),  # a plain up is for the default runtime, whatever the device runs
            (relaunch, on, True, key),
            (relaunch, {"state": "ready", "variant": "lean"}, True, None),
            (relaunch, {"state": "ready"}, True, None),
            (relaunch, on | {"state": "ended"}, True, None),
            (relaunch, on, False, None),
            (relaunch, None, False, None),
        ):
            with (
                self.subTest(args=args, session=session, alive=alive),
                patch.object(F, "read_session", return_value=session),
                patch.object(F, "supervisor_alive", return_value=alive),
                patch.object(F.H, "resolve_app", return_value="x") as resolve,
            ):
                F._resolve_caller_app(args, "settings")
                self.assertEqual(resolve.call_args.kwargs, {"runtime": want})
        for route in ("up", "relaunch"):
            up._core_registry_app = route
            with patch.object(F.H, "resolve_registry_app", return_value="x") as resolve:
                F._resolve_caller_app(up, "settings")
                self.assertEqual(resolve.call_args.args[1:], ("settings", key))
