"""The gdmf TLS context (frostline_fetch.apple_ctx) trusts the pinned Apple root alone: a chain from any other CA is
refused even when that CA sits in the default store, and hostname checking stays on."""

import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import frostline_fetch as F

HOST = "gdmf.apple.com"


def _openssl(*args: str) -> None:
    subprocess.run(["openssl", *args], check=True, capture_output=True)


def _make_ca(d: Path, name: str) -> tuple[Path, Path]:
    key, cert = d / f"{name}.key", d / f"{name}.pem"
    _openssl(
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        str(key),
        "-out",
        str(cert),
        "-days",
        "2",
        "-subj",
        f"/CN={name}",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
    )
    return key, cert


def _make_leaf(d: Path, name: str, host: str, ca: tuple[Path, Path]) -> Path:
    key, csr, cert, ext = (
        d / f"{name}.key",
        d / f"{name}.csr",
        d / f"{name}.pem",
        d / f"{name}.ext",
    )
    ext.write_text(
        f"subjectAltName=DNS:{host}\nextendedKeyUsage=serverAuth\nbasicConstraints=CA:FALSE\n"
    )
    _openssl(
        "req",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        str(key),
        "-out",
        str(csr),
        "-subj",
        f"/CN={host}",
    )
    _openssl(
        "x509",
        "-req",
        "-in",
        str(csr),
        "-CA",
        str(ca[1]),
        "-CAkey",
        str(ca[0]),
        "-CAcreateserial",
        "-out",
        str(cert),
        "-days",
        "2",
        "-extfile",
        str(ext),
    )
    both = d / f"{name}.chain"
    both.write_bytes(cert.read_bytes() + key.read_bytes())
    return both


def _handshake(client: ssl.SSLContext, server_pem: Path, host: str = HOST) -> None:
    """One TLS handshake over a local socket pair; raises the client's ssl error."""
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    sctx.load_cert_chain(server_pem)
    a, b = socket.socketpair()

    def serve() -> None:
        try:
            with sctx.wrap_socket(b, server_side=True) as s:
                s.recv(1)
        except (ssl.SSLError, OSError):
            pass

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        with client.wrap_socket(a, server_hostname=host):
            pass
    finally:
        a.close()
        t.join(10)


@unittest.skipUnless(shutil.which("openssl"), "needs the openssl command")
class GdmfTrustsPinnedRootOnly(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        d = Path(cls._tmp.name)
        pinned = _make_ca(d, "pinned-root")
        other = _make_ca(d, "other-root")
        cls.pinned_der = d / "pinned-root.cer"
        _openssl(
            "x509",
            "-in",
            str(pinned[1]),
            "-outform",
            "DER",
            "-out",
            str(cls.pinned_der),
        )
        cls.other_ca = other[1]
        cls.leaf_pinned = _make_leaf(d, "leaf-pinned", HOST, pinned)
        cls.leaf_pinned_wrong_host = _make_leaf(
            d, "leaf-pinned-wrong", "elsewhere.example", pinned
        )
        cls.leaf_other = _make_leaf(d, "leaf-other", HOST, other)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def ctx_with_other_ca_in_default_store(self) -> ssl.SSLContext:
        with mock.patch.dict(
            os.environ,
            {
                "SSL_CERT_FILE": str(self.other_ca),
                "SSL_CERT_DIR": str(self.other_ca.parent),
            },
        ):
            return F.apple_ctx(self.pinned_der)

    def test_context_holds_the_pinned_root_alone(self) -> None:
        ctx = self.ctx_with_other_ca_in_default_store()
        cas = ctx.get_ca_certs()
        self.assertEqual(len(cas), 1)
        names = [v for rdn in cas[0]["subject"] for (k, v) in rdn if k == "commonName"]
        self.assertEqual(names, ["pinned-root"])
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(ctx.minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_chain_from_a_default_store_ca_is_refused(self) -> None:
        ctx = self.ctx_with_other_ca_in_default_store()
        with self.assertRaises(ssl.SSLCertVerificationError):
            _handshake(ctx, self.leaf_other)

    def test_chain_to_the_pinned_root_is_accepted(self) -> None:
        _handshake(self.ctx_with_other_ca_in_default_store(), self.leaf_pinned)

    def test_wrong_hostname_under_the_pinned_root_is_refused(self) -> None:
        with self.assertRaises(ssl.SSLCertVerificationError):
            _handshake(
                self.ctx_with_other_ca_in_default_store(), self.leaf_pinned_wrong_host
            )


class AnotherChainFailsAtOnce(unittest.TestCase):
    """A certificate that does not chain to the pinned root is the same on every try: resolve says so at once and names
    the route that needs no gdmf, instead of retrying and calling the host unreachable."""

    ROW = {"asset_audience": "a", "asset_type": "t", "build": "b", "arch": "arm64"}

    def test_a_verify_failure_is_not_retried(self) -> None:
        err = F.urllib.error.URLError(ssl.SSLCertVerificationError(1, "verify failed"))
        with (
            mock.patch.object(F.urllib.request, "urlopen", side_effect=err) as opened,
            mock.patch.object(F.time, "sleep") as slept,
            self.assertRaises(F.SetupError) as cm,
        ):
            F.resolve(self.ROW, ssl.create_default_context())
        self.assertEqual(opened.call_count, 1)
        slept.assert_not_called()
        self.assertIn("does not chain to the pinned Apple root", str(cm.exception))
        self.assertIn("frostline setup --import-from", str(cm.exception))

    def test_a_network_failure_is_still_retried(self) -> None:
        err = F.urllib.error.URLError(ConnectionRefusedError())
        with (
            mock.patch.object(F.urllib.request, "urlopen", side_effect=err) as opened,
            mock.patch.object(F.time, "sleep"),
            self.assertRaises(F.SetupError) as cm,
        ):
            F.resolve(self.ROW, ssl.create_default_context())
        self.assertEqual(opened.call_count, 5)
        self.assertIn("unreachable", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
