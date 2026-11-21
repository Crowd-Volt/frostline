"""lab 5 r17: self-signed test roots whose subjects cover what `frostline trust add-root` meets: string types, case,
spaces, non-ASCII, multi-valued RDNs, an mkcert-style root, corporate roots. Writes cases.json (name, DER as base64);
the expected normalized subject of each is recorded from the simulator runtime's own Security framework (NormProbe)."""
import base64, datetime, json, sys
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID as O
from cryptography.x509.name import _ASN1Type as T

A = x509.NameAttribute
CASES = {
    'utf8-mixed-case': [[A(O.ORGANIZATION_NAME, 'Lab5 r17 test', T.UTF8String)], [A(O.COMMON_NAME, 'Lab5 r17 Test Root', T.UTF8String)]],
    'utf8-upper-case': [[A(O.ORGANIZATION_NAME, 'LAB5 R17 TEST', T.UTF8String)], [A(O.COMMON_NAME, 'LAB5 R17 TEST ROOT', T.UTF8String)]],
    'printable-mixed-case': [[A(O.ORGANIZATION_NAME, 'Lab5 r17 test', T.PrintableString)], [A(O.COMMON_NAME, 'Lab5 r17 Test Root', T.PrintableString)]],
    'printable-many-spaces': [[A(O.COMMON_NAME, 'Corp   Root  CA', T.PrintableString)]],
    'utf8-many-spaces': [[A(O.COMMON_NAME, 'Corp   Root  CA', T.UTF8String)]],
    'printable-leading-trailing-space': [[A(O.COMMON_NAME, '  Padded Root  ', T.PrintableString)]],
    'utf8-leading-trailing-space': [[A(O.COMMON_NAME, '  Padded Root  ', T.UTF8String)]],
    'utf8-non-ascii': [[A(O.ORGANIZATION_NAME, 'Büro Über GmbH', T.UTF8String)], [A(O.COMMON_NAME, 'Büro Wurzel CA ñ 日本', T.UTF8String)]],
    'multi-valued-rdn': [[A(O.ORGANIZATION_NAME, 'Acme Corp', T.PrintableString), A(O.ORGANIZATIONAL_UNIT_NAME, 'Security Team', T.UTF8String)],
                         [A(O.COMMON_NAME, 'Acme Root', T.PrintableString)]],
    'mkcert-root': [[A(O.ORGANIZATION_NAME, 'mkcert development CA', T.PrintableString)],
                    [A(O.ORGANIZATIONAL_UNIT_NAME, 'dev@laptop (Dev User)', T.UTF8String)],
                    [A(O.COMMON_NAME, 'mkcert dev@laptop (Dev User)', T.UTF8String)]],
    'corporate-root': [[A(O.COUNTRY_NAME, 'US', T.PrintableString)], [A(O.ORGANIZATION_NAME, 'Example Corp', T.PrintableString)],
                       [A(O.ORGANIZATIONAL_UNIT_NAME, 'IT Security', T.PrintableString)],
                       [A(O.COMMON_NAME, 'Example Corp Root CA 2', T.PrintableString)]],
    'ad-cs-root': [[A(O.DOMAIN_COMPONENT, 'local', T.IA5String)], [A(O.DOMAIN_COMPONENT, 'Corp', T.IA5String)],
                   [A(O.COMMON_NAME, 'Corp-DC01-CA', T.PrintableString)]],
    'bmp-string': [[A(O.COMMON_NAME, 'Old Bmp Root', T.BMPString)]],
    'email-ia5': [[A(O.COMMON_NAME, 'Mail Root', T.PrintableString)], [A(O.EMAIL_ADDRESS, 'Admin@Example.Test', T.IA5String)]],
    'printable-lower-with-punct': [[A(O.COMMON_NAME, "o'neil root (test) a+b=c, d/e: f?", T.PrintableString)]],
}


def main(out):
    key = ec.generate_private_key(ec.SECP256R1())
    rows = []
    for name, rdns in CASES.items():
        subj = x509.Name([x509.RelativeDistinguishedName(r) for r in rdns])
        now = datetime.datetime(2026, 11, 1)
        cert = (x509.CertificateBuilder().subject_name(subj).issuer_name(subj).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now).not_valid_after(now + datetime.timedelta(days=3650))
                .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(key, hashes.SHA256()))
        from cryptography.hazmat.primitives.serialization import Encoding
        rows.append({'name': name, 'der': base64.b64encode(cert.public_bytes(Encoding.DER)).decode()})
    json.dump(rows, open(out, 'w'), indent=1)


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else 'cases.json')
