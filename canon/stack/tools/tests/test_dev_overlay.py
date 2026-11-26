"""Offline contracts for the local overlay boundaries and worker lifecycle."""

import ast
import hashlib
import importlib.util
import json
import os
import pwd
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from argparse import Namespace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Literal, overload
from unittest.mock import Mock, patch

from test_cache_disable import LAUNCH, ROOT, RUNNER, block, execute

TOOLS = ROOT / "canon/stack/tools"
sys.path.insert(0, str(TOOLS))
import frostline_overlay as overlay  # noqa: E402

KIT = "2" * 64


def module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def image(role: str = "display_host", platform: int = 7) -> bytes:
    # Synthetic header and LC_BUILD_VERSION. No executable instructions or Apple bytes.
    filetype = (
        2
        if role in {"display_host", "ax_systemwide", "ls_register", "location_sim"}
        else 6
    )
    header = (0xFEEDFACF, 0x0100000C, 0, filetype, 1, 24, 0, 0)
    version = (0x32, 24, platform, 15 << 16, (26 << 16) | (5 << 8), 0)
    return struct.pack("<14I", *header, *version)


class Snapshot(unittest.TestCase):
    def setUp(self) -> None:
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        self.root = Path(
            self.enterContext(
                tempfile.TemporaryDirectory(prefix=".test-dev-overlay-", dir=home)
            )
        )
        self.enterContext(patch.object(overlay, "SOURCE_ROOT", self.root))
        self.enterContext(patch.object(overlay, "SOURCE_OWNER", os.getuid()))
        self.source = self.root / "source"
        self.private = self.root / "run"
        self.source.mkdir(mode=0o700)
        self.private.mkdir(mode=0o700)

    def prepare(
        self,
        role: str = "display_host",
        data: bytes | None = None,
        abi: str = overlay.ABI,
    ) -> None:
        data = image(role) if data is None else data
        self.artifact = self.source / overlay.ROLES[role]
        self.artifact.write_bytes(data)
        self.artifact.chmod(0o644)
        self.doc: overlay.Manifest = {
            "schema": "frostline-dev-overlay/1",
            "abi": abi,
            "kit_content_sha256": KIT,
            "artifacts": {role: sha(data)},
        }
        self.manifest = self.source / overlay.MANIFEST
        self.write_manifest()

    def write_manifest(self) -> None:
        self.manifest.write_text(json.dumps(self.doc))
        self.manifest.chmod(0o644)

    def stage(self, source: Path | None = None, kit: str = KIT) -> Path:
        return overlay.stage(source or self.source, self.private, kit)

    def refused(
        self, message: str, *, source: Path | None = None, kit: str = KIT
    ) -> None:
        with self.assertRaisesRegex(overlay.Refused, message):
            self.stage(source, kit)
        self.assertEqual(
            list(self.private.iterdir()),
            [],
            "failed staging left a published or partial snapshot",
        )

    def test_private_snapshot_and_actual_macho_abi(self) -> None:
        macho = module("overlay_test_macho", ROOT / "runtime/arm-bootstrap/macho.py")
        for role, name in overlay.ROLES.items():
            with self.subTest(role=role):
                self.prepare(role)
                snapshot = self.stage()
                observed = overlay.read_snapshot(snapshot, KIT)
                self.assertEqual(observed, self.doc)
                self.assertEqual(snapshot.stat().st_mode & 0o777, 0o700)
                self.assertEqual((snapshot / name).stat().st_mode & 0o777, 0o400)
                self.assertNotEqual(
                    (snapshot / name).stat().st_ino, self.artifact.stat().st_ino
                )
                self.artifact.write_bytes(b"next iteration")
                paths = overlay.validate_images(snapshot, observed, {role: True}, macho)
                self.assertEqual(paths[role].read_bytes(), image(role))
                with self.assertRaisesRegex(overlay.Refused, "disabled"):
                    overlay.validate_images(snapshot, observed, {role: False}, macho)
                for path in snapshot.iterdir():
                    path.unlink()
                snapshot.rmdir()
                self.artifact.unlink()

    def test_macho_target_cannot_be_lied_about_in_manifest(self) -> None:
        self.prepare(data=image(platform=2))
        snapshot = self.stage()
        macho = module("overlay_test_macho", ROOT / "runtime/arm-bootstrap/macho.py")
        with self.assertRaisesRegex(overlay.Refused, "Mach-O ABI"):
            overlay.validate_images(snapshot, self.doc, {"display_host": True}, macho)

    def test_helper_requires_its_own_macho_file_type(self) -> None:
        self.prepare("display_host", data=image("ui_observer"))
        snapshot = self.stage()
        macho = module("overlay_test_macho", ROOT / "runtime/arm-bootstrap/macho.py")
        with self.assertRaisesRegex(overlay.Refused, "Mach-O ABI or type"):
            overlay.validate_images(snapshot, self.doc, {"display_host": True}, macho)

    def test_kit_and_manifest_abi_mismatch(self) -> None:
        self.prepare()
        self.refused("another kit", kit="3" * 64)
        self.doc["abi"] = "arm64-ios"
        self.write_manifest()
        self.refused("must use")

    def test_roles_are_fixed_and_duplicates_refused(self) -> None:
        self.prepare()
        self.doc["artifacts"] = {"../DisplayHost": sha(image())}
        self.write_manifest()
        self.refused("allowlisted")
        self.manifest.write_text('{"schema":"first","schema":"second"}')
        self.refused("duplicate")

    def test_extra_files_and_digest_mismatch(self) -> None:
        self.prepare()
        extra = self.source / "other"
        extra.touch()
        self.refused("extra files")
        extra.unlink()
        self.artifact.write_bytes(b"other bytes")
        self.refused("digest mismatch")

    def test_symlink_and_hardlink_are_refused_at_input(self) -> None:
        self.prepare()
        other = self.root / "actual"
        for link in ("symlink", "hardlink"):
            with self.subTest(link=link):
                self.artifact.rename(other)
                if link == "symlink":
                    self.artifact.symlink_to(other)
                else:
                    os.link(other, self.artifact)
                self.refused("cannot stage|type, links")
                self.artifact.unlink()
                other.rename(self.artifact)
        self.manifest.rename(other)
        self.manifest.symlink_to(other)
        self.refused("cannot stage")

    def test_same_uid_guest_outputs_cannot_supply_overlay_sources(self) -> None:
        guest_root = self.root / "guest"
        guest_root.mkdir(mode=0o700)
        allowed = [guest_root / name for name in ("run", "tmp", "namespace")]
        for directory in allowed:
            directory.mkdir(mode=0o700)
        anchor = self.root / "trusted"
        anchor.mkdir(mode=0o700)
        self.source = anchor / "source"
        self.source.mkdir(mode=0o700)
        self.prepare()
        policy = ROOT / "runtime/arm-cpu-query/guest_policy.py"
        script = """
import ctypes, os, pathlib, runpy, sys
impl = runpy.run_path(sys.argv[1])
roots = sys.argv[2:-1]
libc = ctypes.CDLL(None, use_errno=True)
try:
    fd = impl['guest_ruleset'](roots)
except OSError as error:
    if error.errno in (22, 38, 95):
        raise SystemExit(77)
    raise
if libc.prctl(38, 1, 0, 0, 0) or libc.syscall(446, fd, 0):
    raise OSError(ctypes.get_errno(), 'landlock')
os.umask(0o077)
for root in roots:
    for name in ('DisplayHost', 'manifest.json'):
        (pathlib.Path(root) / name).write_bytes((pathlib.Path(sys.argv[-1]) / name).read_bytes())
"""
        child = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                script,
                str(policy),
                *map(str, allowed),
                str(self.source),
            ],
            timeout=20,
            check=False,
        )
        if child.returncode == 77:
            self.skipTest("Landlock ABI 3 unavailable")
        self.assertEqual(child.returncode, 0)
        with patch.object(overlay, "SOURCE_ROOT", anchor):
            for guest in allowed:
                with self.subTest(guest=guest.name):
                    self.refused("root-owned", source=guest)
            with patch.dict(os.environ, {"ARM_RUNTIME_OUTPUT_ROOT": str(anchor)}):
                self.refused("overlaps launch state")
            with patch.object(overlay, "_mount_id", side_effect=[1, 1, 1, 2]):
                self.refused("cross mounts")
            self.assertTrue((self.stage() / "DisplayHost").is_file())

    def test_path_escape_and_symlink_parent_are_refused(self) -> None:
        self.prepare()
        self.refused("parent traversal", source=self.source / ".." / self.source.name)
        linked = self.root / "linked"
        linked.symlink_to(self.root, target_is_directory=True)
        self.refused("cannot stage", source=linked / self.source.name)

    def test_untrusted_input_or_ancestor_permissions(self) -> None:
        self.prepare()
        for path in (self.artifact, self.manifest, self.source, self.root):
            with self.subTest(path=path.name):
                mode = path.stat().st_mode & 0o777
                for writable in (0o002, 0o020):
                    path.chmod(mode | writable)
                    self.refused("untrusted")
                path.chmod(mode)

    def test_source_mutations_are_detected_after_copy(self) -> None:
        self.prepare()
        copy = overlay._copy_artifact
        for mutation in ("rewrite", "replace", "rename-parent"):
            with self.subTest(mutation=mutation):

                def mutating_copy(
                    fd: int,
                    size: int,
                    name: str,
                    destination: Path,
                    expected: str,
                    *,
                    mutation: str = mutation,
                ) -> None:
                    copy(fd, size, name, destination, expected)
                    if mutation == "rewrite":
                        self.artifact.write_bytes(b"x" * len(image()))
                    elif mutation == "replace":
                        replacement = self.source / "replacement"
                        replacement.write_bytes(image())
                        replacement.chmod(0o644)
                        replacement.replace(self.artifact)
                    else:
                        self.source.rename(self.root / "moved")
                        self.source.mkdir(mode=0o700)

                with patch.object(overlay, "_copy_artifact", mutating_copy):
                    if mutation == "rewrite":
                        with patch.object(overlay, "_identity", return_value=()):
                            self.refused("source changed")
                    else:
                        self.refused("source changed|directory changed|path changed")
                if mutation == "rewrite":
                    self.artifact.write_bytes(image())
                if mutation == "rename-parent":
                    self.source.rmdir()
                    (self.root / "moved").rename(self.source)

    def test_worker_cleans_a_failed_launch_then_normal_launch_has_no_overlay(
        self,
    ) -> None:
        self.prepare()
        staged = self.run_worker("failed", source=self.source)
        self.assertEqual(staged["actual_native_exit"], 9)
        self.assertIn(
            "snapshot verified", (self.private / "failed/app.stdout").read_text()
        )
        self.assertEqual(list((self.private / "failed").glob(overlay.SNAPSHOT_DIR)), [])
        plain = self.run_worker("plain")
        self.assertEqual(plain["actual_native_exit"], 0)
        self.assertEqual(
            (self.private / "plain/app.stdout").read_text().strip(), "plain launch"
        )

    def test_worker_rechecks_team_host_before_spawning_runner(self) -> None:
        self.prepare()
        result = self.run_worker("team", source=self.source, team=True)
        self.assertEqual(result["actual_native_exit"], 2)
        self.assertIn(
            "including --solo", (self.private / "team/app.stderr").read_text()
        )
        self.assertEqual((self.private / "team/app.stdout").read_bytes(), b"")
        self.assertEqual(list((self.private / "team").glob(overlay.SNAPSHOT_DIR)), [])

    def test_missing_or_changed_overlay_handoff_never_spawns_stock(self) -> None:
        self.prepare()
        for name, source in [("missing", None), ("changed", self.source)]:
            result = self.run_worker(
                name, source=source, expected={"display_host": "b" * 64}
            )
            self.assertEqual(result["actual_native_exit"], 2)
            self.assertEqual((self.private / name / "app.stdout").read_bytes(), b"")
        self.assertEqual(self.run_worker("stock")["actual_native_exit"], 0)

    def test_second_copy_spawn_error_and_timeout_leave_no_snapshot(self) -> None:
        self.prepare()
        second = self.source / "LinuxUIObserver.dylib"
        second.write_bytes(image("ui_observer"))
        second.chmod(0o600)
        self.doc["artifacts"]["ui_observer"] = "f" * 64
        self.write_manifest()
        result = self.run_worker("partial", self.source)
        self.assertEqual(result["actual_native_exit"], 2)
        self.assertEqual((self.private / "partial/app.stdout").read_bytes(), b"")
        self.assertFalse((self.private / "partial" / overlay.SNAPSHOT_DIR).exists())
        second.unlink()
        self.doc["artifacts"].pop("ui_observer")
        self.write_manifest()
        result = self.run_worker("spawn-error", self.source, tool="/no/such/program")
        self.assertEqual(result["actual_native_exit"], 2)
        self.assertFalse((self.private / "spawn-error" / overlay.SNAPSHOT_DIR).exists())
        result = self.run_worker(
            "timeout",
            self.source,
            marker_script="import time; time.sleep(30)",
            timeout=0.1,
        )
        self.assertEqual(result["actual_native_exit"], -signal.SIGKILL)
        self.assertFalse((self.private / "timeout" / overlay.SNAPSHOT_DIR).exists())

    def test_go_enabled_worker_stages_overlay_and_refuses_malformed_manifest(
        self,
    ) -> None:
        self.prepare()
        binary = self.root / "resident"
        echo = shutil.which("echo")
        self.assertIsNotNone(echo)
        assert echo is not None
        shutil.copyfile(echo, binary)
        binary.chmod(0o700)
        binary.with_suffix(".sha256").write_text(sha(binary.read_bytes()))

        valid = self.run_worker("go-enabled-overlay", self.source, resident=binary)
        self.assertEqual(valid["actual_native_exit"], 9)
        self.assertIn(
            "snapshot verified",
            (self.private / "go-enabled-overlay/app.stdout").read_text(),
        )

        self.manifest.write_text("{")
        invalid = self.run_worker("malformed-overlay", self.source, resident=binary)
        self.assertEqual(invalid["actual_native_exit"], 2)
        self.assertIn(
            "invalid overlay manifest",
            (self.private / "malformed-overlay/app.stderr").read_text(),
        )
        self.assertEqual(
            (self.private / "malformed-overlay/app.stdout").read_bytes(), b""
        )
        self.assertNotIn("worker", invalid)

        self.assertEqual(self.run_worker("stock-go", resident=binary), {"worker": "go"})

    def test_lost_worker_cleanup_preserves_a_concurrent_snapshot(self) -> None:
        self.prepare()
        marker = """import os, pathlib, time
pathlib.Path('spawned').write_text(str(os.getpid()))
time.sleep(30)
"""
        workers = []
        try:
            for action in ("term", "kill", "concurrent"):
                process, ctl = self.run_worker(
                    "app-h85-I-" + action,
                    self.source,
                    marker_script=marker,
                    asynchronous=True,
                )
                workers.append((process, ctl))
                deadline = time.monotonic() + 8
                while (
                    not (ctl / "spawned").exists()
                    and process.poll() is None
                    and time.monotonic() < deadline
                ):
                    time.sleep(0.02)
                self.assertTrue((ctl / "spawned").exists())
            term, killed, live = workers
            term[0].terminate()
            self.assertEqual(term[0].wait(timeout=8), 0)
            self.assertEqual(
                json.loads((term[1] / "completion.json").read_text())[
                    "actual_native_exit"
                ],
                143,
            )
            self.assertFalse((term[1] / overlay.SNAPSHOT_DIR).exists())
            killed[0].kill()
            killed[0].wait(timeout=8)
            overlay.reap_stale_snapshots(self.private)
            self.assertFalse((killed[1] / overlay.SNAPSHOT_DIR).exists())
            self.assertTrue((live[1] / overlay.SNAPSHOT_DIR).exists())
        finally:
            for process, ctl in workers:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=8)
                if process.returncode == -signal.SIGKILL and (ctl / "spawned").exists():
                    # The test fixture has no systemd unit to reap its exact child.
                    pid = int((ctl / "spawned").read_text())
                    with __import__("contextlib").suppress(ProcessLookupError):
                        os.kill(pid, signal.SIGTERM)

    @overload
    def run_worker(
        self,
        name: str,
        source: Path | None = None,
        team: bool = False,
        *,
        expected: dict[str, str] | None = None,
        marker_script: str | None = None,
        asynchronous: Literal[False] = False,
        timeout: float = 10,
        tool: str | None = None,
        resident: Path | None = None,
    ) -> dict[str, Any]: ...

    @overload
    def run_worker(
        self,
        name: str,
        source: Path | None = None,
        team: bool = False,
        *,
        expected: dict[str, str] | None = None,
        marker_script: str | None = None,
        asynchronous: Literal[True],
        timeout: float = 10,
        tool: str | None = None,
        resident: Path | None = None,
    ) -> tuple[subprocess.Popen[bytes], Path]: ...

    def run_worker(
        self,
        name: str,
        source: Path | None = None,
        team: bool = False,
        *,
        expected: dict[str, str] | None = None,
        marker_script: str | None = None,
        asynchronous: bool = False,
        timeout: float = 10,
        tool: str | None = None,
        resident: Path | None = None,
    ) -> dict[str, Any] | tuple[subprocess.Popen[bytes], Path]:
        ctl = self.private / name
        ctl.mkdir(mode=0o700)
        kit = self.root / "kit"
        (kit / "stack").mkdir(parents=True, exist_ok=True)
        (kit / "stack/KIT-FILES.json").write_text(json.dumps({"content_sha256": KIT}))
        child = """
import sys
from collections.abc import Callable
from argparse import Namespace
from pathlib import Path
from typing import Any, Literal, overload
if len(sys.argv) == 1:
    print('plain launch')
else:
    assert len(sys.argv) == 3 and sys.argv[1] == '--dev-overlay-snapshot', sys.argv
    assert (Path(sys.argv[2]) / 'DisplayHost').is_file()
    print('snapshot verified')
    raise SystemExit(9)
"""
        plan: dict[str, Any] = {
            "kind": "test",
            "argv": [sys.executable, "-I", "-c", marker_script or child],
            "env": {},
            "output_root": str(ctl),
            "timeout": timeout,
        }
        if source:
            plan["dev_overlay_source"] = str(source)
            plan["dev_overlay_expected"] = self.doc["artifacts"]
        if expected is not None:
            plan["dev_overlay_expected"] = expected
        if tool:
            plan["argv"][0] = tool
        if resident is not None:
            plan["resident_worker"] = str(resident)
        (ctl / "launch.json").write_text(json.dumps(plan))
        worker = module("overlay_test_launch", LAUNCH).INSTALLED_WORKER
        shim = f"""
import sys
sys.path.insert(0, {str(TOOLS)!r})
import frostline_overlay
frostline_overlay._team_host = lambda: {team!r}
frostline_overlay.SOURCE_ROOT = __import__('pathlib').Path({str(self.root)!r})
frostline_overlay.SOURCE_OWNER = __import__('os').getuid()
if not {team!r}:
    frostline_overlay.require_local = lambda *args, **kw: None
exec(compile({worker!r}, '<installed worker>', 'exec'))
"""
        argv = [sys.executable, "-B", "-I", "-c", shim, str(kit)]
        if asynchronous:
            return subprocess.Popen(
                argv, cwd=ctl, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            ), ctl
        p = subprocess.run(argv, cwd=ctl, capture_output=True, text=True, timeout=20)
        self.assertEqual(p.returncode, 0, p.stderr)
        completion = ctl / "completion.json"
        if resident is not None and not completion.exists():
            # /bin/echo is the executable fixture for the pinned descriptor handoff.
            self.assertRegex(p.stdout, r"^launch-worker --sha256 [a-f0-9]{64}$")
            return {"worker": "go"}
        return json.loads(completion.read_text())


class Admission(unittest.TestCase):
    def test_root_config_requires_the_explicit_nonroot_uid(self) -> None:
        with (
            patch.object(overlay, "_team_host", return_value=False),
            patch.object(overlay.os, "getuid", return_value=1001),
            patch.object(overlay.os, "geteuid", return_value=1001),
            patch.object(overlay, "_directory_chain", return_value=(9, [])),
            patch.object(overlay, "_open", return_value=10),
            patch.object(
                overlay.os,
                "fstat",
                return_value=SimpleNamespace(
                    st_mode=0o100644, st_uid=0, st_nlink=1, st_size=5
                ),
            ),
            patch.object(overlay.os, "read", return_value=b"1001\n") as read,
        ):
            overlay.require_local(True, env={})
            read.return_value = b"1002\n"
            with self.assertRaisesRegex(overlay.Refused, "root to configure"):
                overlay.require_local(True, env={})
            read.return_value = b"1001\n"
            for env in (
                {"SUDO_USER": "admin"},
                {"FROSTLINE_JOURNAL_VIA": "mcp"},
                {"FROSTLINE_REMOTE_REQUEST": "1"},
                {"FROSTLINE_SERVE_CHILD": "1"},
                {"SSH_CONNECTION": "ssh"},
                {"FROSTLINE_JOB_TOKEN": "job"},
                {"FROSTLINE_DEVICE": "bgcache"},
                {"FROSTLINE_DEVICE": "bgls"},
                {"FROSTLINE_BACKGROUND_BUILD": "1"},
            ):
                with (
                    self.subTest(env=env),
                    self.assertRaisesRegex(overlay.Refused, "local foreground"),
                ):
                    overlay.require_local(True, env=env)
            with self.assertRaisesRegex(overlay.Refused, "local foreground"):
                overlay.require_local(True, env={}, background=True)
            with self.assertRaisesRegex(overlay.Refused, "installed kit"):
                overlay.require_local(False, env={})

    def test_root_and_changed_effective_uid_are_refused(self) -> None:
        for real, effective in ((0, 0), (1001, 0), (1001, 1002)):
            with (
                self.subTest(real=real, effective=effective),
                patch.object(overlay, "_team_host", return_value=False),
                patch.object(overlay.os, "getuid", return_value=real),
                patch.object(overlay.os, "geteuid", return_value=effective),
                self.assertRaisesRegex(overlay.Refused, "developer UID"),
            ):
                overlay.require_local(True, env={})

    def test_real_cli_refuses_team_admin_solo_and_member(self) -> None:
        cli = TOOLS / "frostline_core.py"
        shim = f"""
import runpy, sys
sys.path.insert(0, {str(TOOLS)!r})
import frostline_overlay as overlay
import frostline_users as users
overlay._team_host = users.multi_user = lambda: True
users.is_admin = lambda caller: caller == 'fladmin'
sys.argv = [{str(cli)!r}, *sys.argv[1:]]
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        for caller in ("fladmin", "flmember", None):
            with self.subTest(caller=caller), tempfile.TemporaryDirectory() as tmp:
                env = {
                    "FROSTLINE_HOME": tmp,
                    "FROSTLINE_STATE": tmp,
                    "FROSTLINE_OUTPUT": "json",
                }
                if caller is not None:
                    env["SUDO_USER"] = caller
                args = [
                    sys.executable,
                    "-B",
                    "-c",
                    shim,
                    "--dev-overlay",
                    "/unused",
                    "up",
                    "--json",
                ]
                if caller == "fladmin":
                    args.append("--solo")
                p = subprocess.run(
                    args, env=env, capture_output=True, text=True, timeout=10
                )
                self.assertIn(
                    "disabled on team hosts, including --solo", p.stdout + p.stderr
                )
                self.assertNotEqual(p.returncode, 0)
                self.assertFalse((Path(tmp) / "frostline-agent").exists())

    def test_dispatcher_refuses_before_reading_recipe(self) -> None:
        shim = f"""
import runpy, sys
sys.path.insert(0, {str(TOOLS)!r})
import frostline_overlay
frostline_overlay._team_host = lambda: True
sys.argv = [{str(LAUNCH)!r}, *sys.argv[1:]]
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        p = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                shim,
                "--build-record",
                "unused",
                "--build-sha256",
                "unused",
                "--recipe",
                "unused",
                "--recipe-sha256",
                "unused",
                "--dev-overlay-source",
                "/unused",
            ],
            env={overlay.EXPECTED_ENV: "{}"},
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(p.returncode, 2)
        self.assertIn("disabled on team hosts, including --solo", p.stderr)

    def test_code_mode_broker_refuses_overlay_inputs_before_dispatch(self) -> None:
        # MCP execute's own argument check (an unexpected dev_overlay key) is the Go front's (canon/go/api/mcp).
        import frostline_run as RUN

        engine = Mock()
        requests = [
            ({"op": "up", "args": {"app": "--dev-overlay"}}, "added app alias"),
            ({"op": "up", "args": {"app": "--dev-overlay=/unused"}}, "added app alias"),
            (
                {"op": "up", "args": {"app": "Example", "dev_overlay": "/unused"}},
                "d.up does not take dev_overlay",
            ),
            ({"op": "_supervise", "args": {}}, "not allowed"),
        ]
        for request, error in requests:
            with self.subTest(request=request):
                broker = RUN.Broker(engine, run_id="overlay-fixture", journal=False)
                reply = broker.handle(request)
                self.assertIs(reply.get("ok"), False, reply)
                self.assertIn(error, json.dumps(reply, ensure_ascii=False))
                engine.assert_not_called()

    def test_remote_refuses_both_local_flag_spellings(self) -> None:
        remote = ROOT / "canon/remote/frostline"
        if not remote.is_file():
            self.skipTest("laptop client is outside this checkout")
        for flag in (["--dev-overlay", "/unused"], ["--dev-overlay=/unused"]):
            p = subprocess.run(
                [sys.executable, "-B", str(remote), "--device", "d1", *flag, "up"],
                env={"FROSTLINE_HOST": "unsupported://must-not-connect.invalid"},
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(p.returncode, 2)
            self.assertIn("requires a direct local frostline up", p.stdout + p.stderr)


class CacheAndProvenance(unittest.TestCase):
    def test_overlay_mount_reuses_view_without_refreshing_or_publishing(self) -> None:
        view = module(
            "overlay_test_view_cache", ROOT / "runtime/ui-runtime-inputs/view_cache.py"
        )
        resource_view = Mock()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            prefix = root / "dn-12345678/p"
            prefix.mkdir(parents=True)
            with self.assertRaisesRegex(FileNotFoundError, "no existing generation"):
                view.install(
                    resource_view, {}, prefix, root, "key", {}, Mock(), read_only=True
                )
            self.assertFalse((root / "views").exists())
            home = root / "views/key"
            home.mkdir(parents=True)
            (home / "record.json").write_text(
                json.dumps(
                    {
                        "build_prefix": str(root / "dn-00000000/p"),
                        "record": {},
                        "identity": "same",
                        "entries": 0,
                    }
                )
            )
            with (
                patch.object(view, "_mount", return_value={"read_only": True}),
                patch.object(view, "_background_check") as check,
            ):
                _, info = view.install(
                    resource_view, {}, prefix, root, "key", {}, Mock(), read_only=True
                )
            self.assertEqual((info["key"], info["state"]), ("key", "reused"))
            self.assertTrue(check.call_args.kwargs["read_only"])
            self.assertFalse((home / ".used").exists())
            resource_view.install.assert_not_called()

    def test_cache_admission_read_only_makes_no_kit_record_and_never_heals(
        self,
    ) -> None:
        dyld = module(
            "overlay_test_dyld_cache", ROOT / "runtime/ui-runtime-inputs/dyld_cache.py"
        )
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(dyld, "_admit", return_value={"key": "same"}) as admit,
            patch.object(dyld, "note_kit") as note,
        ):
            self.assertEqual(
                dyld.admit(directory, {}, sha, None, [], "/view", read_only=True),
                {"key": "same"},
            )
            self.assertTrue(admit.call_args.kwargs["read_only"])
            note.assert_not_called()
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.dict(os.environ, {dyld.HEAL_ENV: "1"}),
        ):
            path = Path(temp) / "cache"
            path.write_bytes(b"cache")
            self.assertFalse(dyld._read_only_or_healed(path, [], read_only=True))
            self.assertTrue(path.stat().st_mode & 0o200)

    def test_installed_runner_resolves_the_helper_beside_the_kit(self) -> None:
        stage = block(
            RUNNER,
            lambda n: (
                isinstance(n, ast.If)
                and ast.unparse(n.test) == "args.dev_overlay_snapshot is not None"
            ),
        )
        kit = Path("/opt/frostline")
        load = Mock(side_effect=StopIteration)
        ctx = {
            "Path": Path,
            "args": SimpleNamespace(dev_overlay_snapshot=Path("/private/snapshot")),
            "os": SimpleNamespace(environ={"FROSTLINE_HOME": str(kit)}),
            "load": load,
            "CLI_FILE": str(kit / "frostline/runtime/demoapp-launch/run.py"),
        }
        with self.assertRaises(StopIteration):
            execute([stage], ctx)
        load.assert_called_once_with(
            "frostline_dev_overlay", kit / "stack/tools/frostline_overlay.py"
        )

        ctx["os"].environ.clear()
        load.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "installed kit"):
            execute([stage], ctx)
        load.assert_not_called()

    def test_runner_requires_the_current_host_controller_snapshot(self) -> None:
        state = Path("/state")
        valid = state / "controller-runs/app-h85-I-valid"
        snapshot = valid / overlay.SNAPSHOT_DIR / "snapshot"
        overlay.require_controller_snapshot(valid, snapshot, state)
        for controller, candidate in (
            (
                valid,
                valid.parent / "app-h85-I-other" / overlay.SNAPSHOT_DIR / "snapshot",
            ),
            (state / "demoapp-launch/.local/controller-runs/app-h85-I-old", snapshot),
            (valid / "nested", snapshot),
        ):
            with self.subTest(controller=controller):
                with self.assertRaisesRegex(
                    overlay.Refused, "outside the verified launch controller"
                ):
                    overlay.require_controller_snapshot(controller, candidate, state)

    def test_launch_private_helper_replaces_its_build_only_for_the_overlay_launch(
        self,
    ) -> None:
        build = block(
            RUNNER,
            lambda node: (
                isinstance(node, ast.If)
                and ast.unparse(node.test) == "'location_sim' not in overlay_paths"
            ),
        )
        install_step = block(
            RUNNER,
            lambda node: (
                isinstance(node, ast.FunctionDef) and node.name == "install_provider"
            ),
        )
        role = "location_sim"
        source = Path("/run/frostline-locationsim")
        destination = Path("/prefix/bin/frostline-locationsim")
        staged = Path("/private/snapshot/frostline-locationsim")
        for replacement in ({role: staged}, {}):
            command, copy, install = Mock(), Mock(), Mock(return_value="digest")
            context: dict[str, Any] = {
                "overlay_paths": replacement,
                "overlay_doc": {"artifacts": {role: "digest"}},
                "overlay": SimpleNamespace(copy_to_prefix=install),
                "shutil": SimpleNamespace(copyfile=copy),
                "command": command,
                "applied_overlays": {},
                "lane_root": Path("/tools"),
                "lane": {"clang": "clang", "ld": "ld"},
                "sdk": Path("/sdk"),
                "lsim_source": Path("/src/location.m"),
                "lsim_obj": Path("/run/location.o"),
                "lsim_exe": source,
                "SRC": Path("/src"),
                "FL_DIR_WATCH_H": Path("/src/fl_dir_watch.h"),
            }
            execute([build, install_step], context)
            context["install_provider"](role, source, destination)
            if replacement:
                command.assert_not_called()
                copy.assert_not_called()
                install.assert_called_once_with(staged, destination, "digest")
                self.assertEqual(context["applied_overlays"], {role: "digest"})
            else:
                self.assertEqual(
                    [call.args[0] for call in command.call_args_list],
                    ["location-sim-compile", "location-sim-link"],
                )
                copy.assert_called_once_with(source, destination)
                install.assert_not_called()

    def test_build_replays_only_target_dependencies_with_recorded_flags(self) -> None:
        build = module("overlay_dev_build", ROOT / "canon/stack/kit/dev_build.py")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = root / "result.json"
            result.write_text(
                json.dumps({"steps": [{"prebuilt": str(i) * 64} for i in range(3)]})
            )
            for i, (name, inputs, output, argv) in enumerate(
                [
                    (
                        "compile",
                        ["<SRC>/subdir/../test.c"],
                        "<RUN>/test.o",
                        ["clang", "-O2", "<SRC>/test.c"],
                    ),
                    ("other", [], "<RUN>/Other", ["ld", "-S"]),
                    (
                        "link",
                        ["<RUN>/test.o"],
                        "<RUN>/DisplayHost",
                        ["ld", "-S", "<RUN>/test.o"],
                    ),
                ]
            ):
                meta = root / (str(i) * 64) / "meta.json"
                meta.parent.mkdir()
                meta.write_text(
                    json.dumps(
                        {
                            "name": name,
                            "files": inputs,
                            "outputs": [{"path": output}],
                            "argv": argv + ["-o", output],
                        }
                    )
                )

            source = root / "sources"
            source.mkdir()
            (source / "test.c").write_text("")
            (source / "subdir").mkdir()
            recipes = SimpleNamespace(
                tools={"clang", "ld"},
                native_build=None,
                verified_json=lambda rel: json.loads(
                    (root / rel.removeprefix("prebuilt/")).read_text()
                ),
            )

            def fake_run(
                argv: list[str],
                *,
                check: bool,
                cwd: str,
                env: dict[str, str],
                timeout: int,
            ) -> None:
                Path(argv[-1]).write_bytes(b"new binary")
                self.assertTrue(check)
                self.assertEqual(Path(argv[-1]).parent, Path(cwd))

            output = root / "DisplayHost"
            with (
                patch.object(build.subprocess, "run", side_effect=fake_run) as run,
                patch("builtins.print"),
            ):
                build.build("display_host", result, recipes, source, output)
            self.assertEqual(output.read_bytes(), b"new binary")
            self.assertEqual(output.stat().st_mode & 0o777, 0o755)
            self.assertEqual(
                [c.args[0][:2] for c in run.call_args_list],
                [["clang", "-O2"], ["ld", "-S"]],
            )
            self.assertEqual(
                run.call_args_list[0].args[0][2], str(root / "sources/test.c")
            )

    # B10 (4.37.18) recipes name the compiler lane <NATIVE_BUILD>/...; the kit's verified compiler-lock root replaces it
    # (webgl lane repro: dev_build refused every B10 recipe with "prebuilt tool differs from the installed kit compiler lane").
    # These tests run the real InstalledRecipes over a temporary kit and a temporary compiler lane whose tools are scripts.
    COMPILE = (
        "#!/usr/bin/python3 -I\n"
        "import hashlib, sys\n"
        "a = sys.argv[1:]; sdk = a[a.index('-isysroot') + 1]; out = a[a.index('-o') + 1]; src = a[a.index('-c') + 1]\n"
        "h = hashlib.sha256(open(sdk + '/lib.txt', 'rb').read() + open(src, 'rb').read()).hexdigest()\n"
        "open(out, 'w').write('obj ' + h + '\\n')\n"
    )
    LINK = (
        "#!/usr/bin/python3 -I\n"
        "import sys\n"
        "a = sys.argv[1:]; sdk = a[a.index('-syslibroot') + 1]; out = a[a.index('-o') + 1]\n"
        "objs = [x for x in a if x.endswith('.o')]\n"
        "open(out, 'wb').write(b'dylib\\n' + open(sdk + '/lib.txt', 'rb').read() + b''.join(open(o, 'rb').read() for o in objs))\n"
    )
    STEPS = (
        (
            "webkit-bridge-compile",
            ["<SRC>/linux-webkit-bridge/webkit_bridge.m"],
            "<RUN>/webkit_bridge.o",
            [
                "<NATIVE_BUILD>/tools/clang",
                "-isysroot",
                "<NATIVE_BUILD>/sdk",
                "-c",
                "<SRC>/linux-webkit-bridge/webkit_bridge.m",
            ],
        ),
        (
            "webkit-bridge-link",
            ["<RUN>/webkit_bridge.o"],
            "<RUN>/FrostlineWebKitBridge.dylib",
            [
                "<NATIVE_BUILD>/tools/ld",
                "-syslibroot",
                "<NATIVE_BUILD>/sdk",
                "<RUN>/webkit_bridge.o",
            ],
        ),
    )

    def native_kit(
        self, root: Path, compiler: dict | None = None
    ) -> tuple[ModuleType, Path, Path, Path]:
        """A temporary installed kit (inventory, recipe, compiler lock, two prebuilt steps) and compiler lane. Returns the
        dev_build module wired to it, the launch result, the source checkout and the lane."""
        builder = module("overlay_dev_build", ROOT / "canon/stack/kit/dev_build.py")
        lane = root / "native-build"
        (lane / "tools").mkdir(parents=True)
        (lane / "sdk").mkdir()
        (lane / "sdk/lib.txt").write_text("sdk 26.5\n")
        (lane / "tools/clang-19").write_text(self.COMPILE)
        (lane / "tools/clang").symlink_to("clang-19")  # a link inside the lane is fine
        (lane / "tools/ld").write_text(self.LINK)
        for tool in ("clang-19", "ld"):
            (lane / "tools" / tool).chmod(0o755)
        source = root / "runtime"
        (source / "linux-webkit-bridge").mkdir(parents=True)
        (source / "linux-webkit-bridge/webkit_bridge.m").write_text("int bridge;\n")
        home = root / "kit"
        files: dict[str, str] = {}

        def put(relative: str, data: bytes) -> None:
            (home / relative).parent.mkdir(parents=True, exist_ok=True)
            (home / relative).write_bytes(data)
            files[relative] = hashlib.sha256(data).hexdigest()

        lock = (
            {"root": str(lane), "clang": "tools/clang", "ld": "tools/ld", "sdk": "sdk"}
            if compiler is None
            else compiler
        )
        put(builder.COMPILER_LOCK, json.dumps({"compiler": lock}).encode())
        keys = []
        for i, (name, inputs, output, argv) in enumerate(self.STEPS):
            keys.append(f"{i + 1:x}" * 64)
            meta = {
                "name": name,
                "files": inputs,
                "outputs": [{"path": output}],
                "argv": argv + ["-o", output],
            }
            put(f"prebuilt/{keys[-1]}/meta.json", json.dumps(meta).encode())
        content = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        (home / "stack").mkdir()
        (home / "stack/KIT-FILES.json").write_text(
            json.dumps({"files": files, "content_sha256": content})
        )
        (home / "stack/core.json").write_text(
            json.dumps({"kit": {"recipe_content_sha256": content}})
        )
        config = root / "home"
        config.write_text(str(home) + "\n")
        # the real root_bytes also requires root-owned files
        vars(builder).update(
            HOME_CONFIG=config, root_bytes=lambda path: path.read_bytes()
        )
        result = root / "result.json"
        result.write_text(json.dumps({"steps": [{"prebuilt": key} for key in keys]}))
        return builder, result, source, lane

    def seal(self, root: Path, lane: Path, source: Path) -> bytes:
        """What sealing the kit recorded for the bridge: the same two steps run by hand with the placeholders expanded."""
        run = root / "seal"
        run.mkdir()
        for _, _, _, argv in self.STEPS:
            argv = [
                a.replace("<NATIVE_BUILD>", str(lane)).replace("<SRC>", str(source))
                for a in argv
            ]
            output = (
                "webkit_bridge.o"
                if argv[0].endswith("clang")
                else "FrostlineWebKitBridge.dylib"
            )
            argv = [a.replace("<RUN>", str(run)) for a in argv] + [
                "-o",
                str(run / output),
            ]
            subprocess.run(argv, check=True, cwd=run, env={"PATH": "/usr/bin:/bin"})
        return (run / "FrostlineWebKitBridge.dylib").read_bytes()

    def test_build_maps_native_build_to_the_kit_compiler_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            builder, result, source, lane = self.native_kit(root)
            recorded = self.seal(root, lane, source)
            recipes = builder.InstalledRecipes()
            self.assertEqual(recipes.native_build, lane)
            self.assertEqual(
                recipes.tools, {str(lane / "tools/clang"), str(lane / "tools/ld")}
            )
            output = root / "FrostlineWebKitBridge.dylib"
            with patch("builtins.print"):
                builder.build("webkit_bridge", result, recipes, source, output)
            # byte for byte what the seal recorded; the bytes depend on the SDK and the source, so a wrong mapping shows
            self.assertEqual(output.read_bytes(), recorded)
            self.assertIn(b"sdk 26.5", recorded)
            (source / "linux-webkit-bridge/webkit_bridge.m").write_text(
                "int changed;\n"
            )
            with patch("builtins.print"):
                builder.build("webkit_bridge", result, recipes, source, output)
            self.assertNotEqual(output.read_bytes(), recorded)

    def test_installed_recipes_refuses_a_bad_compiler_lock(self) -> None:
        for name, compiler, error in (
            (
                "missing root",
                {"clang": "tools/clang", "ld": "tools/ld"},
                "no compiler root",
            ),
            (
                "null root",
                {"root": None, "clang": "tools/clang", "ld": "tools/ld"},
                "no compiler root",
            ),
            (
                "empty root",
                {"root": "", "clang": "tools/clang", "ld": "tools/ld"},
                "no compiler root",
            ),
            (
                "relative root",
                {"root": "native-build", "clang": "tools/clang", "ld": "tools/ld"},
                "absolute directory",
            ),
            (
                "slash root",
                {"root": "/", "clang": "tools/clang", "ld": "tools/ld"},
                "absolute directory",
            ),
            (
                "dotdot root",
                {
                    "root": "LANE/../native-build",
                    "clang": "tools/clang",
                    "ld": "tools/ld",
                },
                "absolute directory",
            ),
            (
                "absent root",
                {"root": "LANE-absent", "clang": "tools/clang", "ld": "tools/ld"},
                "does not exist",
            ),
            (
                "linked root",
                {"root": "LINK", "clang": "tools/clang", "ld": "tools/ld"},
                "link-free",
            ),
            (
                "absolute tool",
                {"root": "LANE", "clang": "/usr/bin/clang", "ld": "tools/ld"},
                "compiler clang must be a relative",
            ),
            (
                "dotdot tool",
                {"root": "LANE", "clang": "tools/clang", "ld": "../outside/ld"},
                "compiler ld must be a relative",
            ),
            (
                "empty tool",
                {"root": "LANE", "clang": "", "ld": "tools/ld"},
                "compiler clang must be a relative",
            ),
            (
                "missing tool",
                {"root": "LANE", "clang": "tools/clang"},
                "compiler ld must be a relative",
            ),
            (
                "escaping tool",
                {"root": "LANE", "clang": "tools/clang", "ld": "tools/foreign-ld"},
                "leaves the compiler root",
            ),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                lane = root / "native-build"
                compiler = {
                    k: v.replace("LANE", str(lane)).replace("LINK", str(root / "link"))
                    if isinstance(v, str) and k == "root"
                    else v
                    for k, v in compiler.items()
                }
                builder, *_ = self.native_kit(root, compiler)
                (root / "link").symlink_to(lane)
                (root / "outside").mkdir()
                (root / "outside/ld").write_text(self.LINK)
                (lane / "tools/foreign-ld").symlink_to(root / "outside/ld")
                with self.assertRaisesRegex(ValueError, error):
                    builder.InstalledRecipes()

    def test_build_refuses_native_build_paths_outside_the_compiler_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            builder, result, source, lane = self.native_kit(root)
            recipes = builder.InstalledRecipes()
            result.write_text(
                json.dumps({"steps": [{"prebuilt": "c" * 64}]})
            )  # one step: the recipe under test
            (root / "host-sdk").mkdir()
            (root / "host-sdk/lib.txt").write_text("foreign\n")
            (lane / "sdk-link").symlink_to(root / "host-sdk")
            for argument, error in (
                (
                    "<NATIVE_BUILD>/../host-sdk",
                    "relative path inside the compiler root",
                ),
                (
                    "<NATIVE_BUILD>/sdk/../../host-sdk",
                    "relative path inside the compiler root",
                ),
                ("<NATIVE_BUILD>//host-sdk", "relative path inside the compiler root"),
                ("<NATIVE_BUILD>", "relative path inside the compiler root"),
                ("<NATIVE_BUILD>/", "relative path inside the compiler root"),
                ("<NATIVE_BUILD>/sdk-link", "leaves the compiler root"),
                ("<NATIVE_BUILD>/absent", "does not exist"),
            ):
                meta = {
                    "name": "webkit-bridge-link",
                    "files": [],
                    "outputs": [{"path": "<RUN>/FrostlineWebKitBridge.dylib"}],
                    "argv": [
                        "<NATIVE_BUILD>/tools/ld",
                        "-syslibroot",
                        argument,
                        "-o",
                        "<RUN>/FrostlineWebKitBridge.dylib",
                    ],
                }
                with (
                    self.subTest(argument),
                    patch.object(recipes, "verified_json", lambda _, meta=meta: meta),
                    patch.object(builder.subprocess, "run") as spawn,
                ):
                    with self.assertRaisesRegex(ValueError, error):
                        builder.build(
                            "webkit_bridge", result, recipes, source, root / "artifact"
                        )
                    spawn.assert_not_called()
            # a foreign tool under the placeholder is still not the kit's compiler, and a recipe needs a recorded root
            for tool, native_build, error in (
                ("<NATIVE_BUILD>/tools/clang-19", lane, "compiler lane"),
                ("<NATIVE_BUILD>x/tools/clang", lane, "compiler lane"),
                ("<NATIVE_BUILD>/tools/ld", None, "no compiler root"),
            ):
                meta = {
                    "name": "x",
                    "files": [],
                    "outputs": [{"path": "<RUN>/FrostlineWebKitBridge.dylib"}],
                    "argv": [tool, "-o", "<RUN>/FrostlineWebKitBridge.dylib"],
                }
                with (
                    self.subTest(tool=tool, native_build=native_build),
                    patch.object(recipes, "verified_json", lambda _, meta=meta: meta),
                    patch.object(recipes, "native_build", native_build),
                    patch.object(builder.subprocess, "run") as spawn,
                ):
                    with self.assertRaisesRegex(ValueError, error):
                        builder.build(
                            "webkit_bridge", result, recipes, source, root / "artifact"
                        )
                    spawn.assert_not_called()

    def test_display_records_native_digest_and_fresh_generation(self) -> None:
        start = block(
            RUNNER,
            lambda n: (
                isinstance(n, ast.If)
                and ast.unparse(n.test) == "display_overlay is not None"
            ),
        )
        generation = block(
            RUNNER,
            lambda n: (
                isinstance(n, ast.If)
                and n.body
                and isinstance(n.body[0], ast.Assign)
                and ast.unparse(n.body[0].targets[0])
                == "record['dev_overlay']['display_host_generation']"
            ),
        )
        generations = []
        for run_id, digest in (("first-run", "sha-a"), ("second-run", "sha-b")):
            copy = Mock(return_value=digest)
            doc = {"artifacts": {"display_host": digest}}
            ctx = {
                "run": Path(run_id),
                "display_overlay": True,
                "overlay": SimpleNamespace(copy_to_prefix=copy),
                "overlay_doc": doc,
                "record": {"display_provider": {}, "dev_overlay": doc},
                "files": {},
                "applied_overlays": {},
                "executable": Path("/private/snapshot/DisplayHost"),
                "destination": Path("/prefix/bin/DisplayHost"),
            }
            execute([start, generation], ctx)
            copy.assert_called_once_with(ctx["executable"], ctx["destination"], digest)
            self.assertEqual(doc["display_host_sha256"], digest)
            self.assertEqual(doc["artifacts"]["display_host"], digest)
            self.assertEqual(
                ctx["record"]["display_provider"]["artifact_origin"], "dev-overlay"
            )
            generations.append(doc["display_host_generation"])
        self.assertEqual(generations, ["first-run", "second-run"])

    def test_overlay_then_stock_share_no_saved_state_or_cache_writes(self) -> None:
        verdicts = module(
            "overlay_verdicts", ROOT / "runtime/ui-runtime-inputs/verdicts.py"
        )
        policy = block(
            RUNNER,
            lambda n: (
                isinstance(n, ast.If)
                and ast.unparse(n.test) == "overlay_mode"
                and n.body
                and isinstance(n.body[0], ast.Assign)
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            protected = root / "protected"
            protected.mkdir(mode=0o700)
            fields = (
                "app_data_store",
                "geo_cache_dir",
                "lsd_system_store",
                "device_identifiers",
                "compile_cache",
            )
            stock = {field: protected / field for field in fields}
            for path in (
                *stock.values(),
                protected / "learned-services",
                protected / "stable-mount",
            ):
                path.write_bytes(b"stock")
            before = {
                p.name: (p.stat().st_mtime_ns, p.read_bytes())
                for p in protected.iterdir()
            }
            with self.assertRaisesRegex(overlay.Refused, "clear-state"):
                overlay.session_options(SimpleNamespace(clear_state=True))
            args = SimpleNamespace(**stock, stable_simulator_root=True)
            execute([policy], {"args": args, "overlay_mode": True})
            for name in stock:
                if location := getattr(args, name):
                    location.write_bytes(b"overlay")
                else:
                    (root / name).write_bytes(b"overlay")
            self.assertFalse(args.stable_simulator_root)
            with patch.object(verdicts, "protected", return_value=None):
                store = verdicts.Store(protected, [], read_only=True)
            store._trees["test"] = (1, 2, b"overlay", 4)
            store._trees_dirty = True
            store.flush()
            ctx: dict[str, Any] = {
                "s": {"dev_overlay": {"requested": {"display_host": KIT}}},
                "alive": False,
            }
            learn = block(
                TOOLS / "frostline_core.py",
                lambda n: (
                    isinstance(n, ast.FunctionDef)
                    and n.name == "_learn_services_at_down"
                ),
            )
            execute([learn], ctx)
            self.assertIsNone(ctx["_learn_services_at_down"](ctx["s"], False))
            plain = SimpleNamespace(**stock, stable_simulator_root=True)
            execute([policy], {"args": plain, "overlay_mode": False})
            self.assertTrue(plain.stable_simulator_root)
            self.assertEqual(
                {
                    p.name: (p.stat().st_mtime_ns, p.read_bytes())
                    for p in protected.iterdir()
                },
                before,
            )
            self.assertEqual(plain.app_data_store.read_bytes(), b"stock")

    def test_foreground_only_policy_refuses_warm_and_relaunch_before_control(
        self,
    ) -> None:
        for name in ("warm", "standby", "dev", "no_wait"):
            with (
                self.subTest(name=name),
                self.assertRaisesRegex(overlay.Refused, name.replace("_", "-")),
            ):
                overlay.session_options(SimpleNamespace(**{name: True}))
        from frostline_commands.host import Host
        from frostline_commands.lifecycle import relaunch

        control = Mock()

        class Fail(Exception):
            pass

        ctx: dict[str, Any] = {
            "live_session": lambda **_: {
                "dev_overlay": {"applied": {"display_host": KIT}}
            },
            "Fail": Fail,
            "_relaunch_metro_checked": control,
        }
        with self.assertRaisesRegex(Fail, "fresh local up"):
            relaunch(Namespace(), Host(ctx))
        control.assert_not_called()

    def test_launchservices_registration_binary_is_not_admitted(self) -> None:
        doc = {
            "schema": "frostline-dev-overlay/1",
            "abi": overlay.ABI,
            "kit_content_sha256": KIT,
            "artifacts": {"ls_register": "a" * 64},
        }
        with self.assertRaisesRegex(overlay.Refused, "allowlisted"):
            overlay._manifest(json.dumps(doc).encode(), KIT)

    def test_claim_refuses_a_marked_overlay_even_if_standby_is_ready(self) -> None:
        condition = block(
            TOOLS / "frostline_warm_pool.py",
            lambda node: (
                isinstance(node, ast.If)
                and isinstance(node.body[0], ast.Raise)
                and "this device has no free standby" in ast.unparse(node.body[0])
            ),
        )
        session = {
            "dev_overlay": {"requested": {"display_host": KIT}},
            "standby": {"cpus": 2},
            "state": "standby",
        }
        alive = Mock(return_value=True)
        ctx = dict(
            s=session,
            fl=SimpleNamespace(Fail=RuntimeError, supervisor_alive=alive),
            dv="",
            a=SimpleNamespace(),
            app="Example",
        )
        # The ready stock fixture reaches the ordinary claim path.
        execute(
            [condition],
            dict(
                ctx,
                s={
                    key: value for key, value in session.items() if key != "dev_overlay"
                },
            ),
        )
        alive.assert_called_once()
        alive.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "no free standby"):
            execute(
                [condition],
                dict(
                    ctx,
                    fl=SimpleNamespace(
                        Fail=Mock(side_effect=RuntimeError("no free standby")),
                        supervisor_alive=alive,
                    ),
                ),
            )
        alive.assert_not_called()

    def test_worker_override_and_complete_applied_receipt(self) -> None:
        desired = {"display_host": "a" * 64, "ui_observer": "b" * 64}
        env = overlay.worker_environment(desired)
        self.assertEqual(json.loads(env[overlay.EXPECTED_ENV]), desired)
        for receipt in (
            None,
            {"artifacts": desired},
            {"applied": {"display_host": "a" * 64}},
        ):
            with (
                self.subTest(receipt=receipt),
                self.assertRaisesRegex(overlay.Refused, "not all applied"),
            ):
                overlay.verify_applied(desired, receipt)
        self.assertEqual(overlay.verify_applied(desired, {"applied": desired}), desired)

    def test_b8_installed_worker_selection_stays_python_for_overlay(self) -> None:
        launch = module("overlay_b8_launch", LAUNCH)
        with tempfile.TemporaryDirectory() as tmp:
            kit = Path(tmp)
            binary = kit / "stack/tools/frostline-resident"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"placeholder for the installed Go binary")
            self.assertEqual(launch.resident_worker_path({}, kit), str(binary))
            self.assertIsNone(
                launch.resident_worker_path(
                    {"dev_overlay_source": "/private/source"}, kit
                )
            )
            self.assertIsNone(
                launch.resident_worker_path(
                    {"dev_overlay_expected": {"display_host": KIT}}, kit
                )
            )

    def test_b8_resident_supervisor_resume_adopts_existing_wrapper_without_overlay_source(
        self,
    ) -> None:
        resume = block(
            TOOLS / "frostline_core.py",
            lambda n: isinstance(n, ast.FunctionDef) and n.name == "_supervise_resume",
        )
        existing = Mock()
        adopt = Mock(return_value=existing)
        fake = SimpleNamespace(
            AdoptedChild=adopt,
            read_sealed=lambda *a: {"event": "stay", "why": "fixture", "framelogs": {}},
        )
        tail = Mock(return_value=0)
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.dict(sys.modules, {"frostline_resident": fake}),
        ):
            state = Path(temp)
            session = {
                "id": "owned",
                "run": temp,
                "runsh_pid": 455,
                "dev_overlay": {
                    "requested": {"display_host": KIT},
                    "applied": {"display_host": KIT},
                },
            }
            env: dict[str, Any] = {
                "Path": Path,
                "STATE": state,
                "read_session": lambda: session,
                "supervise_tail": tail,
                "_framelogs_restore": lambda _: None,
                "print": lambda *a, **kw: None,
            }
            execute([resume], env)
            self.assertEqual(env["_supervise_resume"]("owned", 3, "digest"), 0)
            adopt.assert_called_once_with(455)
            self.assertIs(tail.call_args.args[1], existing)
            self.assertFalse(tail.call_args.kwargs["park"])

    def test_applied_receipt_must_come_from_the_host_control_folder(self) -> None:
        desired = {"display_host": KIT}
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            guest = directory / "guest"
            control = directory / "control"
            guest.mkdir(mode=0o700)
            control.mkdir(mode=0o700)
            (guest / overlay.RECEIPT).write_text(json.dumps({"applied": desired}))
            fd = os.open(control, os.O_DIRECTORY | os.O_RDONLY)
            try:
                with self.assertRaises(FileNotFoundError):
                    overlay.read_applied(fd, desired)
                overlay.write_applied(
                    control, {"artifacts": desired, "applied": desired}
                )
                self.assertEqual(overlay.read_applied(fd, desired), desired)
            finally:
                os.close(fd)

    def test_generic_app_readiness_requires_native_overlay_receipt(self) -> None:
        supervisor = block(
            TOOLS / "frostline_core.py",
            lambda n: isinstance(n, ast.FunctionDef) and n.name == "cmd_supervise",
        )
        gate = next(
            i
            for i, n in enumerate(supervisor.body)
            if isinstance(n, ast.If)
            and any(
                isinstance(call, ast.Call)
                and ast.unparse(call.func) == "overlay.read_applied"
                for call in ast.walk(n)
            )
        )
        generic = next(
            i
            for i, n in enumerate(supervisor.body)
            if isinstance(n, ast.If)
            and ast.unparse(n.test).startswith("first_ui is None and app")
        )
        self.assertLess(gate, generic)
        wrapper = ast.parse("def check(): pass").body[0]
        assert isinstance(wrapper, ast.FunctionDef)
        wrapper.body = [supervisor.body[gate]]
        desired = {"display_host": KIT}
        session = {"dev_overlay": {"requested": desired}}
        with tempfile.TemporaryDirectory() as tmp:
            control = Path(tmp)
            update, stop = Mock(), Mock()
            env: dict[str, Any] = dict(
                os=os,
                time=time,
                overlay=overlay,
                overlay_source="/developer/overlay",
                s=session,
                Fail=RuntimeError,
                own_app_run=lambda _: Path("/run/native"),
                proc=object(),
                control_dir=lambda _: (os.open(control, os.O_DIRECTORY), control),
                update=update,
                stop_run=stop,
            )
            execute([wrapper], env)
            self.assertEqual(env["check"](), 8)
            stop.assert_called_once()
            self.assertEqual(update.call_args.kwargs["state"], "failed")
            overlay.write_applied(control, {"artifacts": desired, "applied": desired})
            update.reset_mock()
            stop.reset_mock()
            self.assertIsNone(env["check"]())
            update.assert_called_once_with(
                dev_overlay={"requested": desired, "applied": desired}
            )
            stop.assert_not_called()

    def test_build_maps_extension_sources_to_the_checkouts_extensions(self) -> None:
        # B10: the ui_observer link records <EXT>/rn/observer/js_console.m; dev_build refused it as an unsupported argument
        builder = module("overlay_dev_build", ROOT / "canon/stack/kit/dev_build.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "runtime"
            source.mkdir()
            observer = root / "canon/extensions/rn/observer"
            observer.mkdir(parents=True)
            (observer / "js_console.m").write_text("int console;\n")
            (root / "secret.m").write_text("int outside;\n")

            def step(argument: str) -> dict:
                return dict(
                    name="test",
                    argv=["clang", "-c", argument, "-o", "<RUN>/js_console.o"],
                    files=[argument],
                    outputs=[{"path": "<RUN>/js_console.o"}],
                )

            argv = builder.checked_step(
                step("<EXT>/rn/observer/js_console.m"), {"clang"}, source
            )
            self.assertEqual(argv[2], str(observer / "js_console.m"))
            with self.assertRaisesRegex(ValueError, "escapes the checkout"):
                builder.checked_step(step("<EXT>/../../secret.m"), {"clang"}, source)
            (observer / "linked.m").symlink_to(root / "secret.m")
            with self.assertRaisesRegex(ValueError, "link-free"):
                builder.checked_step(
                    step("<EXT>/rn/observer/linked.m"), {"clang"}, source
                )

    def test_build_maps_react_native_skia_folders_to_the_installed_kit(self) -> None:
        # B10: the skia-raster compile of the ui_observer link takes <RNSKIA> and <RNSKIAROOT> as include folders
        builder = module("overlay_dev_build", ROOT / "canon/stack/kit/dev_build.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "runtime"
            source.mkdir()
            kit = root / "kit"
            (kit / "stack/rnskia/cpp/skia").mkdir(parents=True)
            meta = dict(
                name="test",
                argv=[
                    "clang",
                    "-I",
                    "<RNSKIAROOT>",
                    "-I",
                    "<RNSKIA>",
                    "-o",
                    "<RUN>/s.o",
                ],
                files=[],
                outputs=[{"path": "<RUN>/s.o"}],
            )
            argv = builder.checked_step(meta, {"clang"}, source, None, kit)
            self.assertEqual(argv[2], str(kit / "stack/rnskia"))
            self.assertEqual(argv[4], str(kit / "stack/rnskia/cpp/skia"))
            with self.assertRaisesRegex(ValueError, "installed kit is not known"):
                builder.checked_step(meta, {"clang"}, source)
            outside = root / "outside"
            outside.mkdir()
            (kit / "stack/rnskia/cpp/skia").rmdir()
            (kit / "stack/rnskia/cpp/skia").symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "leaves the compiler root"):
                builder.checked_step(meta, {"clang"}, source, None, kit)

    def test_build_rejects_unsafe_recipes_before_spawning(self) -> None:
        builder = module("overlay_dev_build", ROOT / "canon/stack/kit/dev_build.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            outside = root / "sentinel"
            outside.write_text("int untouched;")
            (source / "example.c").symlink_to(outside)
            result = root / "result.json"
            result.write_text(json.dumps({"steps": [{"prebuilt": "a" * 64}]}))
            for tool, output, inputs, arguments, error in (
                ("/foreign/clang", "<RUN>/DisplayHost", [], [], "compiler lane"),
                ("ld", str(outside), [], [], "stay in build directory"),
                ("ld", "<RUN>/DisplayHost", [], ["@sentinel"], "indirect"),
                ("ld", "<RUN>/DisplayHost", ["<RUN>/DisplayHost"], [], "cycle"),
                ("clang", "<RUN>/DisplayHost", [], ["<SRC>/example.c"], "link-free"),
                (
                    "clang",
                    "<RUN>/DisplayHost",
                    [],
                    ["-I<NATIVE_BUILD>/inc"],
                    "unsupported prebuilt argument",
                ),
            ):
                meta = dict(
                    name="test",
                    argv=[tool, *arguments, "-o", output],
                    files=inputs,
                    outputs=[{"path": output}],
                )
                recipes = SimpleNamespace(
                    tools={"clang", "ld"},
                    native_build=None,
                    verified_json=lambda _, meta=meta: meta,
                )
                with (
                    self.subTest(error=error),
                    patch.object(builder.subprocess, "run") as spawn,
                ):
                    with self.assertRaisesRegex(ValueError, error):
                        builder.build(
                            "display_host", result, recipes, source, root / "artifact"
                        )
                    spawn.assert_not_called()
                    self.assertEqual(outside.read_text(), "int untouched;")
