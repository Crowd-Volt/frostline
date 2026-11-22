"""lab 4 L4-0127: a lab-only CA and a localhost server certificate for a fixture (as fixtures/gotosocial does).

make(work): WORK/ca.pem (CN "FROSTLINE LAB CA", 2 days), WORK/server.pem + server.key (localhost, 127.0.0.1).
The CA's private key is deleted right after signing, so nothing else can ever be issued under a root the device trusts.
"""
import os
import secrets
import subprocess
from pathlib import Path


def _openssl(*args, cwd):
    subprocess.run(['openssl'] + list(args), cwd=cwd, check=True, capture_output=True, timeout=60)


def make(work, ips=('127.0.0.1',), dns_names=()):
    """L4-0152: ips = the IP SANs (Lemmy's front is 127.0.0.2)"""
    work = Path(work)
    _openssl('req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes', '-keyout', 'ca.key',
             '-out', 'ca.pem', '-days', '2', '-subj', '/CN=FROSTLINE LAB CA', '-utf8',
             '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign', cwd=work)
    _openssl('req', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes', '-keyout', 'server.key',
             '-out', 'server.csr', '-subj', '/CN=localhost', cwd=work)
    sans = ['DNS:' + name for name in ('localhost', *dns_names)] + ['IP:' + address for address in ips]
    (work / 'server.ext').write_text(f'subjectAltName={",".join(sans)}\nbasicConstraints=CA:FALSE\n' +
                                     'keyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n')
    _openssl('x509', '-req', '-in', 'server.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key', '-set_serial',
             '0x' + secrets.token_hex(8), '-out', 'server.pem', '-days', '2', '-extfile', 'server.ext', cwd=work)
    (work / 'ca.key').unlink()
    for n in ('server.csr', 'server.ext'):
        (work / n).unlink()
    os.chmod(work / 'server.key', 0o600)
