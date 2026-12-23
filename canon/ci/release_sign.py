#!/usr/bin/env python3
"""release_sign.py: sign a release's SHA256SUMS with the release key, which never leaves Azure Key Vault.

  release_sign.py check    the vault's public key is canon/ci/release-key.pub, without signing anything

Only the release-sign workflow signs (release_publish.py calls sign_sums), as the last step, after every check passed,
and only the SHA256SUMS bytes it checked, whose sha256 the operator gave the workflow. There is no command that signs a
file by name.

The key is an ECDSA P-256 key in a Premium vault's HSM (EC-HSM, not exportable, operations sign and verify only): KEY
in the vault FROSTLINE_RELEASE_VAULT names (a secret of the release environment). Its vault uses
Azure RBAC. The one identity that may sign holds "Key Vault Crypto User" on this key alone, and only a GitHub Actions
run in the protected `release` environment of this repository can act as it (a federated credential, no client secret:
canon/ci/RELEASE.md). The token comes from the Azure CLI that azure/login signed in with OIDC.

Requests go straight to the vault: no proxy from the environment, no redirect followed (a redirect would carry the bearer
token to another host), and TLS trusts only the system CA bundle SYSTEM_CA (SSL_CERT_FILE and SSL_CERT_DIR are never
read). The vault signs the SHA-256 digest of the file (ES256) and answers r||s; this writes the DER form OpenSSL reads, so a
user verifies with `openssl dgst -sha256 -verify release-key.pub -signature SHA256SUMS.sig SHA256SUMS` (OpenSSL 1.1, 3 and
LibreSSL alike). The workflow's log is public: nothing here prints a token, the vault's name, or more of an answer than its
number and its error code."""
import argparse
import base64
import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# The vault's name is a secret of the release environment: FROSTLINE_RELEASE_VAULT (canon/ci/RELEASE.md)
VAULT_ENV = 'FROSTLINE_RELEASE_VAULT'
KEY = 'frostline-release-sums'
API = '7.4'
RESOURCE = 'https://vault.azure.net'
AZ = '/usr/bin/az'
RELEASE_KEY = Path(__file__).resolve().parent / 'release-key.pub'
SYSTEM_CA = '/etc/ssl/certs/ca-certificates.crt'   # the only trust anchors
# SubjectPublicKeyInfo of a P-256 key up to the uncompressed point (id-ecPublicKey, prime256v1, BIT STRING, 0x04)
P256_SPKI = bytes.fromhex('3059301306072a8648ce3d020106082a8648ce3d030107034200') + b'\x04'
TIMEOUT = 30


class SignError(Exception):
    pass


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def _unb64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, 'redirect refused', headers, fp)


def _tls() -> ssl.SSLContext:
    """TLS that verifies the vault against the system CA bundle alone: no environment variable adds a trust anchor"""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)   # hostname checked, certificate required
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_verify_locations(cafile=SYSTEM_CA)
    return ctx


# no proxy (the token would pass through it), no redirect (the Authorization header would follow it), pinned trust anchors
def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(), urllib.request.HTTPSHandler(context=_tls()))


def _json(request) -> dict:
    """the vault's answer. A failure says the HTTP number and the vault's error code: the rest of such an answer names the caller,
    its address and the vault, and the log is public."""
    try:
        with _opener().open(request, timeout=TIMEOUT) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            code = str(json.loads(e.read())['error']['code'])
        except (ValueError, KeyError, TypeError, OSError):
            code = ''
        raise SignError('the vault answered %d%s' % (e.code, ' ' + code if re.fullmatch('[A-Za-z]{1,40}', code) else '')) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        reason = getattr(e, 'reason', e)
        raise SignError('no answer from the vault (%s)' % type(reason if isinstance(reason, Exception) else e).__name__) from None


def token() -> str:
    """an access token for the vault from the Azure CLI session azure/login made with the workflow's OIDC token"""
    env = {'PATH': '/usr/bin:/bin', 'HOME': os.environ.get('HOME') or '/nonexistent'}
    if os.environ.get('AZURE_CONFIG_DIR'):
        env['AZURE_CONFIG_DIR'] = os.environ['AZURE_CONFIG_DIR']
    try:
        p = subprocess.run([AZ, 'account', 'get-access-token', '--resource', RESOURCE, '--query', 'accessToken', '-o', 'tsv'],
                           capture_output=True, text=True, timeout=120, check=False, env=env)
    except (OSError, subprocess.SubprocessError) as e:
        raise SignError('%s cannot run: %s' % (AZ, e)) from None
    if p.returncode or not p.stdout.strip():
        raise SignError('the Azure CLI gave no vault token (is azure/login done in the release environment?): exit %d %s'
                        % (p.returncode, ' '.join(sorted(set(re.findall(r'AADSTS[0-9]+', p.stderr))))))
    return p.stdout.strip()


def vault() -> str:
    name = os.environ.get(VAULT_ENV, '')
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9-]{1,22}[A-Za-z0-9]', name):   # Key Vault's own name rule: 3-24 letters, digits, -
        raise SignError('%s names no key vault: set it on the release environment (canon/ci/RELEASE.md)' % VAULT_ENV)
    return name


def _vault(path: str, body=None) -> dict:
    url = 'https://%s.vault.azure.net/keys/%s%s?api-version=%s' % (vault(), KEY, path, API)
    data = json.dumps(body).encode() if body is not None else None
    headers = {'Authorization': 'Bearer ' + token(), 'Content-Type': 'application/json'}
    return _json(urllib.request.Request(url, data=data, headers=headers, method='POST' if data else 'GET'))


def der_integer(value: bytes) -> bytes:
    value = value.lstrip(b'\0') or b'\0'
    if value[0] & 0x80:
        value = b'\0' + value
    return b'\x02' + bytes([len(value)]) + value


def der_signature(raw: bytes) -> bytes:
    """ECDSA r||s (P-256: 32 bytes each, as the vault answers ES256) as the DER SEQUENCE OpenSSL reads."""
    if len(raw) != 64:
        raise SignError('the vault answered a %d-byte signature, not ES256 r||s (64)' % len(raw))
    body = der_integer(raw[:32]) + der_integer(raw[32:])
    return b'\x30' + bytes([len(body)]) + body


def public_pem(jwk: dict) -> str:
    if jwk.get('kty') not in ('EC', 'EC-HSM') or jwk.get('crv') != 'P-256':
        raise SignError('the vault key is %s %s, not an EC P-256 key' % (jwk.get('kty'), jwk.get('crv')))
    try:
        der = P256_SPKI + _unb64url(jwk['x']).rjust(32, b'\0') + _unb64url(jwk['y']).rjust(32, b'\0')
    except (KeyError, ValueError, TypeError) as e:
        raise SignError('the vault key has no usable public point (%s)' % e) from None
    b64 = base64.b64encode(der).decode()
    return '-----BEGIN PUBLIC KEY-----\n%s\n-----END PUBLIC KEY-----\n' % '\n'.join(b64[i:i + 64] for i in range(0, len(b64), 64))


def sign_sums(sums: bytes, expect: str) -> bytes:
    """the DER signature of the SHA256SUMS bytes SUMS, whose sha256 must be EXPECT, by the vault's release key (ES256 over
    their SHA-256 digest)"""
    digest = hashlib.sha256(sums)
    if digest.hexdigest() != expect:
        raise SignError('the bytes to sign are %s, not the expected %s' % (digest.hexdigest()[:16], expect[:16]))
    answer = _vault('/sign', {'alg': 'ES256', 'value': _b64url(digest.digest())})
    try:
        return der_signature(_unb64url(answer.get('value', '')))
    except (ValueError, TypeError) as e:
        raise SignError('the vault answered no signature (%s)' % e) from None


def vault_public_key() -> str:
    return public_pem(_vault('').get('key', {}))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='verb', required=True)
    sub.add_parser('check')
    ap.parse_args(argv)
    try:
        same = vault_public_key().strip() == RELEASE_KEY.read_text().strip()
        print('RELEASE KEY %s: the vault key %s %s canon/ci/release-key.pub' % ('OK' if same else 'DIFFERS', KEY, 'is' if same else 'is NOT'))
        return 0 if same else 1
    except (SignError, OSError) as e:
        print('RELEASE SIGN REFUSE: %s' % e)
        return 1


if __name__ == '__main__':
    sys.exit(main())
