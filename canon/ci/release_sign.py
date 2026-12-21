#!/usr/bin/env python3
"""release_sign.py: sign a release's SHA256SUMS with the release key, which never leaves Azure Key Vault.

  release_sign.py check    the vault's public key is canon/ci/release-key.pub, without signing anything

Only release.py promote signs (sign_sums), after every check passed, and only the SHA256SUMS bytes whose digest the green
canary and --expect-sums anchor: there is no command that signs a file by hand (SEC-oss-repo HIGH-1).

The key is an ECDSA P-256 key in a Premium vault's HSM (EC-HSM, not exportable, operations sign and verify only):
the vault FROSTLINE_RELEASE_VAULT names, KEY below. Its vault uses Azure RBAC with purge protection; the one identity that may sign is the release
controller VM's managed identity ("Key Vault Crypto User" on this key alone). The token comes from that VM's instance
metadata service, so no credential is stored anywhere: on another machine, or for another identity, the vault refuses.
Requests go straight to the metadata service and the vault: no proxy from the environment, and no redirect is followed
(a redirect would carry the bearer token to another host).

The vault signs the SHA-256 digest of the file (ES256) and answers r||s; this writes the DER form OpenSSL reads, so a user
verifies with `openssl dgst -sha256 -verify release-key.pub -signature SHA256SUMS.sig SHA256SUMS` (OpenSSL 1.1, 3 and
LibreSSL alike). canon/ci/RELEASE.md has the whole flow. Nothing here prints a token."""
import argparse
import base64
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# The vault's name is the signing box's setting, not the repository's: FROSTLINE_RELEASE_VAULT (canon/ci/RELEASE.md).
VAULT_ENV = 'FROSTLINE_RELEASE_VAULT'
KEY = 'frostline-release-sums'
API = '7.4'
IMDS = 'http://169.254.169.254/metadata/identity/oauth2/token'
RESOURCE = 'https://vault.azure.net'
RELEASE_KEY = Path(__file__).resolve().parent / 'release-key.pub'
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
        raise urllib.error.HTTPError(req.full_url, code, 'redirect refused (to %s)' % urllib.parse.urlsplit(newurl).netloc,
                                     headers, fp)


# no proxy (the token would pass through it) and no redirect (the Authorization header would follow it)
def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _json(request) -> dict:
    try:
        with _opener().open(request, timeout=TIMEOUT) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            error = json.loads(e.read()).get('error', {})
            why = '%s: %s' % (error.get('code'), str(error.get('message', ''))[:160])
        except (ValueError, AttributeError, OSError):
            why = str(e.reason)[:160]
        raise SignError('%s answered %d: %s' % (urllib.parse.urlsplit(request.full_url).netloc, e.code, why)) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise SignError('%s: %s' % (urllib.parse.urlsplit(request.full_url).netloc, e)) from None


def token() -> str:
    """An access token for the vault from this VM's managed identity (FROSTLINE_SIGNER_CLIENT_ID picks one of several)."""
    query = {'api-version': '2018-02-01', 'resource': RESOURCE}
    if os.environ.get('FROSTLINE_SIGNER_CLIENT_ID'):
        query['client_id'] = os.environ['FROSTLINE_SIGNER_CLIENT_ID']
    answer = _json(urllib.request.Request(IMDS + '?' + urllib.parse.urlencode(query), headers={'Metadata': 'true'}))
    if not answer.get('access_token'):
        raise SignError('the instance metadata service gave no token: this is not the release controller VM')
    return answer['access_token']


def vault() -> str:
    name = os.environ.get(VAULT_ENV, '')
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9-]{1,22}[A-Za-z0-9]', name):   # Key Vault's own name rule: 3-24 letters, digits, -
        raise SignError('%s names no key vault: set it on the signing box (canon/ci/RELEASE.md)' % VAULT_ENV)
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


def sign_sums(sums: bytes) -> bytes:
    """The DER signature of the SHA256SUMS bytes SUMS by the vault's release key (ES256 over their SHA-256 digest)."""
    digest = hashlib.sha256(sums).digest()
    answer = _vault('/sign', {'alg': 'ES256', 'value': _b64url(digest)})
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
