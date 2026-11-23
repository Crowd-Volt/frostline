import argparse
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import frostline_backend_origin as origin_policy
import frostline_dev as dev
from test_dev import Base
from test_flow_maestro import F


class NetProbe(unittest.TestCase):
    def test_read_only_request_and_redacted_stage_result(self) -> None:
        response = {
            "status": "done",
            "dns": {"state": "ok", "ms": 1},
            "tcp": {"state": "ok", "ms": 4},
            "tls": {"state": "ok", "ms": 9},
            "http_status": 200,
            "matched": True,
            "body_bytes": 16,
        }
        url = "https://api.example.test/health?token=fake"
        session = {
            "id": "device-run",
            "probe_project_backend": "https://api.example.test",
        }
        with patch.object(F, "text_cmd", return_value=response) as send:
            result = F._probe().request(session, url, "explicit", contains="healthy")
        s, verb, payload = send.call_args.args
        self.assertEqual((s, verb), (session, "net-probe-origin-v1"))
        self.assertEqual(
            json.loads(payload),
            {
                "url": url,
                "method": "GET",
                "contains": "healthy",
                "allow_restricted": False,
            },
        )
        self.assertTrue(send.call_args.kwargs["forget"])
        self.assertEqual(result["origin"], "https://api.example.test")
        self.assertNotIn("token", repr(result))
        self.assertTrue(result["ok"])
        self.assertEqual(result["trust"], "device-default")
        self.assertEqual(result["tls"]["ms"], 9)

    def test_tls_failure_keeps_evidence(self) -> None:
        native = {"status": "done", "tls": {"state": "failed"}, "error_code": -1203}
        with patch.object(F, "text_cmd", return_value=native):
            result = F._probe().request(
                {"probe_project_backend": "https://api.example.test"},
                "https://api.example.test",
                "explicit",
                method="HEAD",
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["tls"]["state"], "failed")
        self.assertEqual(result["error_code"], -1203)
        self.assertIsNone(result["http_status"])

    def test_rejects_unsafe_urls_and_head_body_checks(self) -> None:
        with patch.object(F, "text_cmd") as send:
            for url in (
                "file:///tmp/foo",
                "https://u:p@api.example.test",
                "http://api.example.test:65536",
                "http://[broken",
                "https://api.example.test\\@other.example.test",
            ):
                with self.subTest(url=url), self.assertRaises(F.Fail):
                    F._probe().request({}, url, "explicit")
            with self.assertRaises(F.Fail):
                F._probe().request(
                    {},
                    "https://api.example.test",
                    "explicit",
                    method="HEAD",
                    contains="body",
                )
        send.assert_not_called()

    def test_live_device_launch_origin_wins_over_caller_profile(self) -> None:
        launch = "project|https://api.example.test/v1"
        origin = argparse.Namespace(
            app_origin=True,
            url=None,
            project_origin="project|https://other.example.test",
            method="HEAD",
            contains=None,
        )
        with (
            patch.object(
                F, "live_session", return_value={"project_origin": launch}
            ) as live,
            patch.object(F.NP.Probe, "request", return_value={"ok": True}) as probe,
        ):
            F.net(origin)
        live.assert_called_once_with()
        probe.assert_called_once_with(
            {"project_origin": launch},
            "https://api.example.test/v1",
            "project",
            method="HEAD",
            contains=None,
        )

    def test_report_pending_and_unresolved_without_sending(self) -> None:
        with patch.object(F.NP.Probe, "request") as send:
            pending = F._probe().preflight(
                {"project_origin": "project|https://api.example.test"}, 2
            )
            unresolved = F._probe().preflight({"project_origin": ""}, 20)
        self.assertEqual(pending["state"], "pending")
        self.assertFalse(unresolved["ok"])
        send.assert_not_called()

    def test_configured_origin_prefers_launch_and_service_env_over_local_env(
        self,
    ) -> None:
        profile = {
            "backend_arg": "--api",
            "backend_env": "API_URL",
            "backend_origin": "https://profile.example.test",
            "metro_service": "metro",
        }
        services = {"metro": {"env_file_abs": "test-fake"}}
        with (
            patch.dict(os.environ, {"API_URL": "https://env.example.test"}),
            patch.object(
                dev.S,
                "read_env_file",
                return_value=({"API_URL": "https://metro.example.test"}, []),
            ),
        ):
            self.assertEqual(
                dev.probe_origin(
                    profile,
                    services,
                    backend="https://launch.example.test/base?secret=x",
                ),
                "launch-argument|https://launch.example.test/base",
            )
            self.assertEqual(
                dev.probe_origin(profile, services),
                "service-env-file|https://metro.example.test",
            )
            self.assertEqual(
                dev.probe_origin(profile, {}), "environment|https://env.example.test"
            )
        self.assertEqual(
            dev.launch_backend(
                "--api",
                ["--api", "https://old.example.test", "--api=https://new.example.test"],
            ),
            "https://new.example.test",
        )


class NetProbePolicy(unittest.TestCase):
    backend = "https://api.example.test"
    session = {"probe_project_backend": backend}
    native = {"status": "done", "http_status": 200}

    def test_metadata_stays_blocked_even_with_admin_exception(self) -> None:
        urls = (
            "http://169.254.169.254/latest",
            "http://2852039166/",
            "http://0xa9fea9fe/",
            "http://169.254.43518/",
            "http://0251.0376.0251.0376/",
            "http://[fd00:ec2::254]/",
            "http://[::ffff:169.254.169.254]/",
            "http://[64:ff9b::a9fe:a9fe]/",
            "http://100.100.100.200/",
            "http://168.63.129.16/",
            "http://[ff02::1]/",
            "http://Metadata.Google.Internal./",
            "http://instance-data/",
            "http://metadata%2Egoogle.internal/",
            "http://[::10.0.0.1]/",
            "http://[::]/",
            "http://0.0.0.0/",
            "http://224.0.0.1/",
        )
        with patch.object(F, "text_cmd") as send:
            for url in urls:
                with self.subTest(url=url):
                    # Percent escapes are rejected before either origin authorization or DNS.
                    admin = {origin_policy.origin(url)} if "%" not in url else set()
                    with (
                        patch.object(
                            origin_policy, "admin_origins", return_value=admin
                        ),
                        self.assertRaises(F.Fail),
                    ):
                        F._probe().request(
                            {"probe_project_backend": url},
                            url,
                            "project",
                            contains="ok",
                        )
        send.assert_not_called()

    def test_private_ranges_need_an_exact_admin_exception_and_device_provenance(
        self,
    ) -> None:
        targets = (
            "http://10.1.2.3:8080/",
            "http://192.168.0.5/",
            "http://100.64.7.92/",
            "http://[fd12:3456::1]/",
            "http://127.0.0.1:18081/health",
            "http://[::1]:8080/",
            "http://localhost:3000/",
            "http://[::ffff:127.0.0.1]/",
            "http://169.254.1.2/",
            "http://[fe80::1]/",
        )
        for url in targets:
            with (
                self.subTest(url=url),
                patch.object(F, "text_cmd", return_value=self.native) as send,
            ):
                session = {"probe_project_backend": url}
                with (
                    patch.object(origin_policy, "admin_origins", return_value=set()),
                    self.assertRaisesRegex(F.Fail, "administrator"),
                ):
                    F._probe().request(session, url, "project")
                with patch.object(
                    origin_policy,
                    "admin_origins",
                    return_value={origin_policy.origin(url)},
                ):
                    with self.assertRaisesRegex(F.Fail, "observed on this device"):
                        F._probe().request(self.session, url, "explicit")
                    send.assert_not_called()
                    self.assertTrue(F._probe().request(session, url, "project")["ok"])
                    self.assertTrue(
                        json.loads(send.call_args.args[2])["allow_restricted"]
                    )

    def test_project_origin_matches_scheme_and_effective_port(self) -> None:
        with patch.object(F, "text_cmd", return_value=self.native) as send:
            for url in (
                "https://api.example.test:8443/",
                "http://api.example.test/",
                "https://other.example.test/",
            ):
                with self.assertRaisesRegex(F.Fail, "observed on this device"):
                    F._probe().request(self.session, url, "project")
            send.assert_not_called()
            result = F._probe().request(
                self.session, "HTTPS://API.EXAMPLE.TEST.:443/v2#fragment", "explicit"
            )
        self.assertEqual(result["origin"], self.backend)
        self.assertEqual(
            json.loads(send.call_args.args[2])["url"], self.backend + "/v2"
        )

    def test_observation_is_bound_to_the_current_device_and_requires_a_response_record(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as work,
            patch.object(F, "text_cmd", return_value=self.native) as send,
        ):
            valid = Path(work) / "own"
            invalid = Path(work) / "other"
            valid.mkdir()
            invalid.mkdir()
            filename = "frostline-js-console.log"
            (valid / f"{filename}.1").write_text(
                '{"kind":"http-origin","origin":"https://api.example.test"}\n'
            )
            (invalid / filename).write_text(
                '{"kind":"http-failure","url":"https://api.example.test"}\n'
            )
            (invalid / f"{filename}.1").symlink_to(valid / f"{filename}.1")
            for folder in (invalid, None):
                with self.assertRaisesRegex(F.Fail, "observed on this device"):
                    F._probe().request({"frames": folder}, self.backend, "explicit")
            send.assert_not_called()
            self.assertTrue(
                F._probe().request({"frames": valid}, self.backend, "explicit")["ok"]
            )

    def test_project_declaration_comes_from_file_not_launch_or_cli_hints(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            folder = root / ".frostline"
            folder.mkdir()
            (folder / "project.yaml").write_text(
                "backend_origin: https://API.EXAMPLE.TEST:443/v1\n"
            )
            declared = origin_policy.project_backend(os.getuid(), start=root)
            self.assertEqual(declared, self.backend + "/v1")
            with (
                patch.object(F, "text_cmd") as send,
                self.assertRaisesRegex(F.Fail, "observed on this device"),
            ):
                F._probe().request(
                    {"probe_project_backend": declared},
                    "https://launch.example.test",
                    "launch-argument",
                )
            send.assert_not_called()

    def test_admin_allowlist_refuses_writable_and_linked_files(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "probe-origins"
            for name, mode in (("wanted", 0o644), ("probe-origins", 0o666)):
                target = Path(work) / name
                target.write_text(self.backend + "\n")
                target.chmod(mode)
            self.assertEqual(origin_policy.admin_origins(path), set())
            path.unlink()
            path.symlink_to(Path(work) / "wanted")
            self.assertEqual(origin_policy.admin_origins(path), set())

    def test_native_answers_map_to_usage_not_unsupported(self) -> None:
        for status, kind, word in (
            ("refused", "usage", "refused"),
            ("invalid", "usage", "could not use"),
            ("busy", "busy", "already running"),
            ("unknown verb", "unsupported", "did not complete"),
        ):
            with (
                self.subTest(status=status),
                patch.object(F, "text_cmd", return_value={"status": status}),
            ):
                with self.assertRaises(F.Fail) as caught:
                    F._probe().request(self.session, self.backend, "explicit")
                self.assertEqual(caught.exception.kind, kind)
                self.assertIn(word, caught.exception.message)

    def test_advisory_preflight_reports_a_refused_origin_without_sending(self) -> None:
        with (
            patch.object(F, "text_cmd") as send,
            patch.object(origin_policy, "admin_origins", return_value=set()),
        ):
            for url in ("http://169.254.169.254/latest", "http://10.1.2.3/health"):
                out = F._probe().preflight({"probe_project_backend": url}, 20)
                self.assertFalse(out["ok"])
                self.assertEqual(out["error"], "usage")
        send.assert_not_called()

    def test_redirect_status_does_not_start_a_second_probe_or_expose_location(
        self,
    ) -> None:
        native = {
            "status": "done",
            "http_status": 302,
            "location": "http://169.254.169.254/",
        }
        with patch.object(F, "text_cmd", return_value=native) as send:
            result = F._probe().request(self.session, self.backend, "explicit")
        send.assert_called_once()
        self.assertEqual(result["http_status"], 302)
        self.assertNotIn("location", result)

    def test_cli_accepts_the_contract_both_backend_pull_requests_use(self) -> None:
        parser = F.parser()
        probe = parser.parse_args(["net", "probe", "https://api.example.test/health"])
        self.assertEqual(
            (probe.url, probe.app_origin, probe.method),
            ("https://api.example.test/health", False, "GET"),
        )
        probe = parser.parse_args(["net", "probe", "--app-origin", "--method", "HEAD"])
        self.assertTrue(probe.app_origin)
        self.assertEqual(probe.method, "HEAD")


class NativeProbePolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cc = shutil.which("cc")
        if not cc:
            raise unittest.SkipTest("C compiler unavailable")
        scratch = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.binary = scratch / "net-probe-policy"
        cls.runtime = (
            Path(__file__).resolve().parents[4] / "runtime" / "demoapp-launch"
        )
        fixture = Path(__file__).with_name("fixtures") / "net_probe_policy.c"
        built = subprocess.run(
            [
                cc,
                "-std=gnu11",
                "-Wall",
                "-Werror",
                "-I",
                str(cls.runtime),
                str(fixture),
                "-o",
                str(cls.binary),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if built.returncode:
            raise AssertionError(built.stderr)

    def check_policy(self, case: str) -> None:
        result = subprocess.run(
            [str(self.binary), case], capture_output=True, text=True, timeout=5
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_refuses_metadata_if_any_resolved_address_is_blocked(self) -> None:
        self.check_policy("blocked")

    def test_rebinding_cannot_change_the_address_selected_for_the_connection(
        self,
    ) -> None:
        self.check_policy("rebind")
        transport = (self.runtime / "net_probe_transport.h").read_text()
        self.assertIn(
            "nw_endpoint_create_address((const struct sockaddr *)address)", transport
        )
        self.assertNotIn("nw_endpoint_create_host", transport)

    def test_rejects_restricted_dns_answers_without_admin_approval(self) -> None:
        self.check_policy("restricted")

    def test_redirect_response_is_terminal(self) -> None:
        self.check_policy("redirect")
        transport = (self.runtime / "net_probe_transport.h").read_text()
        self.assertNotIn("Location", transport)
        self.assertIn(
            "!fl_probe_reads_body((int)self.statusCode, self.head)", transport
        )

    def test_device_and_controller_share_the_metadata_hostname_denials(self) -> None:
        policy = (self.runtime / "net_probe_policy.h").read_text()
        for name in origin_policy.METADATA_HOSTS:
            self.assertIn(f'"{name}"', policy)


class ProjectSchema(Base):
    def test_backend_origin_and_backend_preflight_are_one_origin_setting(self) -> None:
        canonical = "backend_origin: https://api.example.test/health"
        legacy = "backend_preflight: https://api.example.test/ready"
        for entries, path in (
            ([canonical], "health"),
            ([legacy], "ready"),
            ([canonical, legacy], "health"),
            ([legacy, canonical], "health"),
        ):
            with self.subTest(entries=entries):
                self.project("\n".join(entries) + "\n")
                settings, problems = dev.P.read_project_file(self.repo)
                url = "https://api.example.test/" + path
                self.assertEqual((settings, problems), ({"backend_origin": url}, []))
                self.assertEqual(dev.probe_origin(settings, {}), "project|" + url)

    def test_both_names_reject_the_same_unsafe_values(self) -> None:
        for key in ("backend_origin", "backend_preflight"):
            for value in (
                "file:///etc/passwd",
                "https://u:p@api.example.test",
                "https://api.example.test/?token=x",
                "https://api.example.test/#x",
                "api.example.test",
                "https://api.example.test/a b",
            ):
                with self.subTest(key=key, value=value):
                    self.project(f"{key}: {value}\n")
                    settings, problems = dev.P.read_project_file(self.repo)
                    self.assertEqual(settings, {})
                    self.assertTrue(problems and key in problems[0])


class DevProbe(Base):
    def test_cold_launch_reports_preflight_by_up(self) -> None:
        self.project("app: MyApp\nbackend_origin: https://api.example.test/health\n")
        self.box.apps["MyApp"] = "com.x.app"
        failure = {
            "ok": False,
            "tls": {"state": "failed"},
            "message": "Untrusted certificate",
        }
        self.box.up_result = (0, {"state": "ready", "backend_probe": failure})
        rc, result = dev.dev(dev.P.summary(self.repo), self.box)
        self.assertEqual(rc, 0)
        self.assertEqual(result["backend_probe"], failure)
        self.assertIn(
            "--project-origin=project|https://api.example.test/health",
            next(call for call in self.box.calls if call[0] == "up"),
        )
        self.assertNotIn("net", self.box.verbs())

    def test_running_device_gets_one_probe_without_launch(self) -> None:
        self.project("app: MyApp\nbackend_preflight: https://api.example.test/health\n")
        self.box.apps["MyApp"] = "com.x.app"
        self.box.session = {"app": {"bundle_id": "com.x.app"}}
        rc, result = dev.dev(dev.P.summary(self.repo), self.box)
        self.assertEqual(rc, 0)
        self.assertEqual(result["backend_probe"]["http_status"], 200)
        self.assertEqual(
            [call for call in self.box.calls if call[0] == "net"],
            [
                [
                    "net",
                    "probe",
                    "--app-origin",
                    "--project-origin=project|https://api.example.test/health",
                ]
            ],
        )
        self.assertEqual(
            [
                stage["stage"]
                for stage in result["stages"]
                if "backend" in stage["stage"]
            ],
            ["backend probe"],
        )
        self.assertNotIn("up", self.box.verbs())
