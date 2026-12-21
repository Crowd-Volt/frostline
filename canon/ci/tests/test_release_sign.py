"""release_sign.py: the vault's ES256 answer becomes the DER signature users verify with `openssl dgst -sha256 -verify`."""

import base64
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

CI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CI))
import release_sign  # noqa: E402


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def raw_of(der: bytes) -> bytes:
    """r||s (32 bytes each) of an ECDSA DER signature: what the vault answers for ES256"""
    assert der[0] == 0x30
    r_len = der[3]
    r = der[4:4 + r_len]
    s = der[4 + r_len + 2:]
    return r.lstrip(b'\0').rjust(32, b'\0') + s.lstrip(b'\0').rjust(32, b'\0')


class ReleaseSignTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.key = self.dir / 'key.pem'
        self.pub = self.dir / 'release-key.pub'
        subprocess.run(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', str(self.key)],
                       check=True, capture_output=True)
        subprocess.run(['openssl', 'pkey', '-in', str(self.key), '-pubout', '-out', str(self.pub)], check=True, capture_output=True)
        self.sums = self.dir / 'SHA256SUMS'
        self.sums.write_text('%s  install-1.2.3.sh\n' % ('a' * 64))
        env = patch.dict('os.environ', {release_sign.VAULT_ENV: 'example-vault-1'})
        env.start()
        self.addCleanup(env.stop)

    def verify(self, sig: bytes, data: Path) -> int:
        (self.dir / 'sig').write_bytes(sig)
        return subprocess.run(['openssl', 'dgst', '-sha256', '-verify', str(self.pub), '-signature', str(self.dir / 'sig'), str(data)],
                              capture_output=True).returncode

    def vault(self, calls: list):
        """a fake vault: it signs the digest it is sent with the test key and answers r||s, as Key Vault's ES256 does"""
        def answer(request):
            calls.append(request.full_url)
            if 'metadata/identity' in request.full_url:
                self.assertEqual(request.get_header('Metadata'), 'true')
                return {'access_token': 'token-for-the-test'}
            self.assertEqual(request.get_header('Authorization'), 'Bearer token-for-the-test')
            body = json.loads(request.data)
            self.assertEqual(body['alg'], 'ES256')
            digest = base64.urlsafe_b64decode(body['value'] + '==')
            self.assertEqual(digest, hashlib.sha256(self.sums.read_bytes()).digest())
            der = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', str(self.key), str(self.sums)], check=True,
                                 capture_output=True).stdout
            return {'kid': 'k', 'value': b64url(raw_of(der))}
        return answer

    def test_the_vault_signature_verifies_with_openssl(self) -> None:
        calls = []
        with patch.object(release_sign, '_json', self.vault(calls)):
            sig = release_sign.sign_sums(self.sums.read_bytes())
        self.assertEqual(self.verify(sig, self.sums), 0)
        self.assertTrue(calls[0].startswith(release_sign.IMDS))
        self.assertEqual(calls[1], 'https://example-vault-1.vault.azure.net/keys/frostline-release-sums/sign?api-version=7.4')
        other = self.dir / 'other'
        other.write_text('other\n')
        self.assertNotEqual(self.verify(sig, other), 0)

    def test_der_round_trips_every_length(self) -> None:
        for raw in (bytes(range(1, 65)), b'\x80' * 64, b'\0' * 31 + b'\x01' + b'\0\x7f' + b'\x10' * 30):
            der = release_sign.der_signature(raw)
            self.assertEqual(raw_of(der), raw)
            self.assertEqual(der[1], len(der) - 2)
        with self.assertRaises(release_sign.SignError):
            release_sign.der_signature(b'\1' * 63)

    def test_the_public_key_from_the_vault_is_the_pem(self) -> None:
        der = subprocess.run(['openssl', 'pkey', '-pubin', '-in', str(self.pub), '-outform', 'DER'], check=True,
                             capture_output=True).stdout
        point = der[-64:]
        jwk = {'kty': 'EC-HSM', 'crv': 'P-256', 'x': b64url(point[:32]), 'y': b64url(point[32:])}
        self.assertEqual(release_sign.public_pem(jwk), self.pub.read_text())
        with self.assertRaises(release_sign.SignError):
            release_sign.public_pem(dict(jwk, crv='P-384'))

    def test_a_refusing_vault_or_no_identity_is_a_sign_error(self) -> None:
        with patch.object(release_sign, '_json', lambda request: {}):
            with self.assertRaisesRegex(release_sign.SignError, 'no token'):
                release_sign.sign_sums(self.sums.read_bytes())

    def test_no_proxy_no_redirect_and_no_hand_signing(self) -> None:
        """SEC-oss-repo LOW-4: the token never goes through an environment proxy or follows a redirect; HIGH-1: no sign verb"""
        with patch.dict('os.environ', {'http_proxy': 'http://proxy.example:3128', 'https_proxy': 'http://proxy.example:3128'}):
            opener = release_sign._opener()
        self.assertFalse([h for h in opener.handlers if isinstance(h, release_sign.urllib.request.ProxyHandler) and h.proxies])
        self.assertTrue(any(isinstance(h, release_sign._NoRedirect) for h in opener.handlers))
        with self.assertRaises(SystemExit):
            release_sign.main(['sign', str(self.sums), '--out', str(self.dir / 'x.sig')])

    def test_the_vault_comes_from_the_signing_box_and_must_be_a_vault_name(self) -> None:
        for bad in ('', 'x', 'evil.example/keys', 'a' * 30, 'kv_name'):
            with self.subTest(bad=bad), patch.dict('os.environ', {release_sign.VAULT_ENV: bad}):
                with self.assertRaises(release_sign.SignError):
                    release_sign.vault()
        self.assertEqual(release_sign.vault(), 'example-vault-1')

    def test_the_committed_key_is_a_p256_public_key(self) -> None:
        text = subprocess.run(['openssl', 'pkey', '-pubin', '-in', str(release_sign.RELEASE_KEY), '-noout', '-text'], check=True,
                              capture_output=True, text=True).stdout
        self.assertIn('ASN1 OID: prime256v1', text)


if __name__ == '__main__':
    unittest.main()
