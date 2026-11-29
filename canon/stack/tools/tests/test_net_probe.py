import ipaddress
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import frostline_net_probe as origin_policy
from test_flow_maestro import F

REAL_OWN_ADDRESSES = origin_policy.own_tailnet_addresses


class NetProbe(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(  # this machine's own addresses are not the test's business
            patch.object(origin_policy, "own_tailnet_addresses", return_value=())
        )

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
            "frames": "device-observation",
        }
        with (
            patch.object(F, "text_cmd", return_value=response) as send,
            patch.object(origin_policy, "observed_origin", return_value=True),
        ):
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
                "deny": [],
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
        with (
            patch.object(F, "text_cmd", return_value=native),
            patch.object(origin_policy, "observed_origin", return_value=True),
        ):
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


class NetProbePolicy(unittest.TestCase):
    backend = "https://api.example.test"
    session = {"frames": backend}

    def setUp(self) -> None:
        self.enterContext(
            patch.object(origin_policy, "own_tailnet_addresses", return_value=())
        )
        observed = origin_policy.observed_origin
        self.enterContext(
            patch.object(
                origin_policy,
                "observed_origin",
                side_effect=lambda frames, target: (
                    origin_policy.origin(frames) == target
                    if isinstance(frames, str)
                    and frames.startswith(("https://", "http://"))
                    else observed(frames, target)
                ),
            )
        )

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
            "http://100.100.100.100/",  # Tailscale's service range, whatever the box lists
            "http://100.100.100.0/",
            "http://100.100.100.255:8080/",
            "http://1684300900/",
            "http://0x64646464/",
            "http://0144.0144.0144.0144/",
            "http://[fd7a:115c:a1e0::53]/",
            "http://[::ffff:100.100.100.100]/",
            "http://[64:ff9b::6464:6464]/",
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
                session = {"frames": url}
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

    def test_observed_origin_matches_scheme_and_effective_port(self) -> None:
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

    def test_a_tailnet_host_needs_the_boxs_line_for_that_exact_origin(self) -> None:
        # REVIEW-1796 B1: an origin the app itself wrote as "reached" opened every tailnet host. It opens none.
        tailnet = (
            "http://100.101.102.103:8443",  # another tailnet machine
            "http://100.90.1.2:22",  # any port
            "http://100.64.0.1",
            "http://100.127.255.254",
            "http://[2001:db8::a:1]:5252",
            "http://[2001:db8::a:1]",
            "http://[::ffff:100.90.1.2]:22",
            "http://[64:ff9b::645a:102]:22",
            f"http://{int(ipaddress.ip_address('100.90.1.2'))}/",  # as one number
        )
        with patch.object(F, "text_cmd", return_value=self.native) as send:
            for url in tailnet:
                with self.subTest(url=url):
                    session = {"frames": url}
                    with (
                        patch.object(
                            origin_policy, "admin_origins", return_value=set()
                        ),
                        self.assertRaises(F.Fail) as caught,
                    ):
                        F._probe().request(session, url, "explicit")
                    self.assertIn("administrator", caught.exception.message)
                    self.assertIn(
                        f"add the line {origin_policy.origin(url)} to /etc/frostline/probe-origins",
                        caught.exception.extra["next"],
                    )
            send.assert_not_called()
            # one line for one origin opens that origin alone
            allowed = "http://100.101.102.103:8443"
            line = {origin_policy.origin(allowed)}
            for url in tailnet + (allowed, allowed + "/health?x=1"):
                with (
                    self.subTest(line=url),
                    patch.object(origin_policy, "admin_origins", return_value=line),
                ):
                    session = {"frames": url}
                    if origin_policy.origin(url) in line:
                        send.reset_mock()
                        self.assertTrue(
                            F._probe().request(session, url, "explicit")["ok"]
                        )
                        self.assertTrue(
                            json.loads(send.call_args.args[2])["allow_restricted"]
                        )
                    else:
                        with self.assertRaisesRegex(F.Fail, "administrator"):
                            F._probe().request(session, url, "explicit")
            self.assertEqual(send.call_count, 1)

    def test_the_services_and_the_boxs_own_tailnet_addresses_are_never_a_backend(
        self,
    ) -> None:
        own = ("100.101.102.103", "2001:db8::a:1")
        urls = (
            "http://100.101.102.103:8447/",
            "https://[2001:db8::a:1]/",
            "http://[::ffff:100.101.102.103]/",
            "http://[64:ff9b::6465:6667]/",
            f"http://{int(ipaddress.ip_address('100.101.102.103'))}/",
            "http://100.100.100.100/",
            "http://[fd7a:115c:a1e0::53]/",
        )
        with (
            patch.object(origin_policy, "own_tailnet_addresses", return_value=own),
            patch.object(F, "text_cmd", return_value=self.native) as send,
        ):
            for url in urls:
                with self.subTest(url=url):
                    for line in (set(), {origin_policy.origin(url)}):
                        with (
                            patch.object(
                                origin_policy, "admin_origins", return_value=line
                            ),
                            self.assertRaises(F.Fail),
                        ):
                            F._probe().request({"frames": url}, url, "explicit")
            send.assert_not_called()
            # a name is resolved on the device, which is told this box's addresses to refuse
            host = "https://box-backend.example.test:8447"
            with patch.object(origin_policy, "admin_origins", return_value={host}):
                self.assertTrue(
                    F._probe().request({"frames": host}, host, "explicit")["ok"]
                )
            self.assertEqual(json.loads(send.call_args.args[2])["deny"], list(own))

    def test_a_name_that_resolves_into_the_tailnet_is_decided_on_the_device(
        self,
    ) -> None:
        # DNS rebinding after the observation: the controller opens nothing for a name, so the device refuses its answers
        name = "https://api.example.test"
        with patch.object(origin_policy, "admin_origins", return_value=set()):
            with patch.object(F, "text_cmd", return_value=self.native) as send:
                F._probe().request({"frames": name}, name, "explicit")
            payload = json.loads(send.call_args.args[2])
            self.assertIs(payload["allow_restricted"], False)
            self.assertNotIn("allow_shared", payload)
            with patch.object(F, "text_cmd", return_value={"status": "refused"}):
                with self.assertRaises(F.Fail) as caught:
                    F._probe().request({"frames": name}, name, "explicit")
            self.assertIn("refused", caught.exception.message)
            self.assertIn(
                "add the line https://api.example.test to /etc/frostline/probe-origins",
                caught.exception.extra["next"],
            )
            self.assertIn("100.100.100.0/24", caught.exception.extra["next"])

    def test_loopback_private_and_metadata_stay_refused_in_every_encoding(self) -> None:
        urls = (
            "http://2130706433/",
            "http://0x7f.1/",
            "http://0177.0.0.1/",
            "http://127.1/",
            "http://[::ffff:7f00:1]/",
            "http://[::ffff:127.0.0.1]/",
            "http://[::1]/",
            "http://0xa000001/",
            "http://10.1/",
            "http://3232235777/",
            "http://[fd12:3456::1]/",
            "http://[::ffff:10.0.0.1]/",
            "http://[64:ff9b::a00:1]/",
            "http://localhost/",
            "http://2852039166/",
            "http://0xa9fea9fe/",
            "http://[::ffff:a9fe:a9fe]/",
        )
        with patch.object(F, "text_cmd", return_value=self.native) as send:
            for url in urls:
                with (
                    self.subTest(url=url),
                    patch.object(origin_policy, "admin_origins", return_value=set()),
                    self.assertRaises(F.Fail),
                ):
                    F._probe().request({"frames": url}, url, "explicit")
            send.assert_not_called()

    def test_own_tailnet_addresses_come_from_the_interfaces_and_only_the_tailnet(
        self,
    ) -> None:
        trie = """Local:
  +-- 0.0.0.0/0 3 0 5
     |-- 0.0.0.0
        /0 universe UNICAST
     +-- 10.0.0.0/8 2 0 2
        |-- 192.0.2.4
           /32 host LOCAL
     +-- 100.64.0.0/10 2 0 2
        |-- 100.101.102.103
           /32 host LOCAL
        |-- 100.101.102.200
           /32 link UNICAST
     +-- 127.0.0.0/8 2 0 2
        |-- 127.0.0.1
           /32 host LOCAL
"""
        v6 = (
            "fd7a115ca1e0ab12000000000000abcd 04 80 00 80 tailscale0\n"
            "fe800000000000000000000000000001 02 40 20 80 eth0\n"
            "00000000000000000000000000000001 01 80 10 80 lo\n"
        )
        with tempfile.TemporaryDirectory() as work:
            fib, inet6 = Path(work, "fib_trie"), Path(work, "if_inet6")
            fib.write_text(trie)
            inet6.write_text(v6)
            self.assertEqual(
                REAL_OWN_ADDRESSES(str(fib), str(inet6)),
                ("100.101.102.103", "2001:db8::a:1"),
            )
            self.assertEqual(
                REAL_OWN_ADDRESSES(str(Path(work, "none")), str(Path(work, "none"))),
                (),
            )

    def test_a_match_the_device_writes_as_one_is_a_match(self) -> None:
        # the observer's JSON carries its BOOL as 1 or 0: --contains reported failure for every match on a real device
        for matched, ok in (
            (1, True),
            (True, True),
            (0, False),
            (False, False),
            (None, False),
            ("1", False),
        ):
            with (
                self.subTest(matched=matched),
                patch.object(
                    F,
                    "text_cmd",
                    return_value={
                        "status": "done",
                        "http_status": 200,
                        "matched": matched,
                    },
                ),
                patch.object(origin_policy, "observed_origin", return_value=True),
            ):
                result = F._probe().request(
                    self.session, self.backend, "explicit", contains="healthy"
                )
            self.assertEqual(result["ok"], ok)
            self.assertIs(result["response_check"]["contains_matched"], ok)

    def test_the_probe_help_says_how_the_administrator_allows_an_origin(self) -> None:
        help_text = origin_policy.PROBE_HELP
        for word in (
            "/etc/frostline/probe-origins",
            "100.64.0.0/10",
            "100.100.100.0/24",
            "own tailnet",
            "frostline forward",
        ):
            self.assertIn(word, help_text)
        self.assertIn("/etc/frostline/probe-origins", origin_policy.ADMIN_NEXT)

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

    def test_cli_requires_an_explicit_url(self) -> None:
        parser = F.parser()
        probe = parser.parse_args(
            ["net", "probe", "https://api.example.test/health", "--method", "HEAD"]
        )
        self.assertEqual(
            (probe.url, probe.method), ("https://api.example.test/health", "HEAD")
        )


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

    def test_tailnet_answers_need_the_boxs_line_and_never_reach_the_services(
        self,
    ) -> None:
        self.check_policy("tailnet")

    def test_the_boxs_own_tailnet_addresses_are_refused_even_with_its_line(
        self,
    ) -> None:
        self.check_policy("deny")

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
