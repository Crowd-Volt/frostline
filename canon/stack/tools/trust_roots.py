"""lab 4 L4-0123: the simulated device's user trust store (the `xcrun simctl keychain <dev> add-root-cert` equivalent).

`frostline device trust CERT` keeps root certificates in the selected device's roots directory (owner-only). Its next launch seeds the
device's user trust store from them: <application home>/private/var/protected/trustd/private/TrustStore.sqlite3, the file the
runtime's trustd opens for the user domain (MEASURED lab 4 turn 29: trustd builds that path from "private/var/protected/",
"trustd/" and "private/%@" under the device home, where its pinningrules.sqlite3 and valid.sqlite3 already live). This is
user data in the device, like a Mac simulator's data/ directory: no runtime file is added or changed.

Table format, from the runtime's trustd (MEASURED: its SQL strings): tsettings(sha256, subj, tset, data, uuid), one row per
certificate and device user. Each MEASURED on lab 4 turn 29 against trustd's own path builder (`[policy] cert[0]:
MissingIntermediate` until both were right):
- subj: the normalized subject's content (the RDN SETs without the outer SEQUENCE header). The normalization is MEASURED
  (lab 5 r17) from the runtime's own Security framework (SecCertificateGetNormalizedSubjectContent, called in a device by
  tests/trust_subjects/NormProbe for the 15 roots of tests/trust_subjects/cases.json): only PrintableString values change
  (ASCII upper-cased, leading and trailing spaces dropped, runs of spaces made one; the tag stays PrintableString); UTF8String,
  IA5String, BMPString and every other type are kept byte for byte. Before r17 this file upper-cased every string type and
  re-encoded it as UTF8String, which matched only an upper-case UTF8String name (the lab CA): a mixed-case root, an mkcert
  root and a typical corporate root were accepted by add-root and never found by trustd (-1202 in the app).
- uuid: membership's compatibility UUID of the user, FFFFEEEE-DDDD-CCCC-BBBB-AAAA<uid>. trustd queries the user domain as the
  guest's user: 501 since D355 (darlingserver DTAPE_GUEST_UID; with only 0 and the Linux uid every lab CA was "certificate
  unknown", kit-cut 12-16 lab 5), and 0 on a device that keeps root (guestroot, guest-ids) and before D355. A row for each.
- tset: an empty trust-settings array (an unconstrained root); sha256: of the certificate; data: the certificate (DER).
"""
import base64, fcntl, hashlib, os, plistlib, re, sqlite3, tempfile, time
from pathlib import Path

STORE_REL = 'private/var/protected/trustd/private/TrustStore.sqlite3'   # under the device home (/Users/runner)
MAX_DEVICE_ROOTS = 32


def der_from(data):
    """the first CERTIFICATE of a PEM file, or DER as given"""
    m = re.search(rb'-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----', data, re.S)
    return base64.b64decode(b''.join(m.group(1).split())) if m else bytes(data)


def _tlv(b, i):
    tag = b[i]; n = b[i + 1]; h = 2
    if n & 0x80:
        k = n & 0x7f
        if not 1 <= k <= 4:
            raise ValueError('bad DER length')
        n = int.from_bytes(b[i + 2:i + 2 + k], 'big'); h = 2 + k
    if i + h + n > len(b):
        raise ValueError('truncated DER')
    return tag, i + h, i + h + n


def _kids(b, start, end):
    i = start
    while i < end:
        tag, s, e = _tlv(b, i)
        yield tag, i, s, e
        i = e


def _enc(tag, content):
    n = len(content)
    if n < 0x80:
        ln = bytes([n])
    else:
        nb = n.to_bytes((n.bit_length() + 7) // 8, 'big'); ln = bytes([0x80 | len(nb)]) + nb
    return bytes([tag]) + ln + content


def names(der):
    """(issuer DER, subject DER) of an X.509 certificate"""
    tag, s, e = _tlv(der, 0)
    if tag != 0x30:
        raise ValueError('not a certificate')
    t, ts, te = _tlv(der, s)
    k = list(_kids(der, ts, te))
    if k and k[0][0] == 0xa0:   # [0] version
        k = k[1:]
    if len(k) < 5:
        raise ValueError('not a certificate (tbsCertificate)')
    (_, ii, _, ie), (_, si, _, se) = k[2], k[4]
    return der[ii:ie], der[si:se]


def _text(tag, v):
    if tag == 0x1e:
        return v.decode('utf-16-be')
    if tag == 0x1c:
        return v.decode('utf-32-be')
    return v.decode('utf-8' if tag == 0x0c else 'latin-1')


def normalized(name_der):
    """the normalized name sequence (see the module note)"""
    _, s, e = _tlv(name_der, 0)
    rdns = []
    for rtag, ri, rs, re_ in _kids(name_der, s, e):
        avas = []
        for atag, ai, as_, ae in _kids(name_der, rs, re_):
            parts = list(_kids(name_der, as_, ae))
            if len(parts) != 2:
                avas.append(name_der[ai:ae]); continue
            (otag, oi, _, oe), (vtag, vi, vs, ve) = parts
            if vtag == 0x13:   # PrintableString, and only it (see the module note, lab 5 r17)
                words = [w for w in name_der[vs:ve].split(b' ') if w]
                avas.append(_enc(0x30, name_der[oi:oe] + _enc(0x13, b' '.join(words).upper())))
            else:
                avas.append(name_der[ai:ae])
        rdns.append(_enc(rtag, b''.join(avas)))
    return _enc(0x30, b''.join(rdns))


def subject_content(der):
    """the subj column: the normalized subject's content (the RDN SET elements, without the outer SEQUENCE header), what
    trustd binds for both the insert and the parent lookup (MEASURED lab 4 turn 29: with the whole SEQUENCE trustd reported
    `MissingIntermediate` for a leaf of the stored root)"""
    n = normalized(names(der)[1])
    _, s, e = _tlv(n, 0)
    return n[s:e]


MEASURED_TAGS = {0x13, 0x0c, 0x16, 0x1e}   # Printable, UTF8, IA5, BMP: in tests/trust_subjects/cases.json (NormProbe, lab 5 r17)


def unmeasured_types(der):
    """the string types in the subject whose normalization was never compared with the runtime (T61String,
    UniversalString, ...): such a root is filed as it is written and may not be found by the device"""
    subject = names(der)[1]
    out = set()
    for _, _, s, e in _kids(subject, *_tlv(subject, 0)[1:]):
        for _, _, as_, ae in _kids(subject, s, e):
            p = list(_kids(subject, as_, ae))
            if len(p) == 2 and p[1][0] not in MEASURED_TAGS:
                out.add({0x14: 'T61String', 0x1c: 'UniversalString', 0x12: 'NumericString', 0x1a: 'VisibleString'}.get(p[1][0], 'type 0x%02x' % p[1][0]))
    return sorted(out)


def device_roots(state, device=None):
    """Choose the registered roots from the same device identity used by the CLI and the launcher."""
    state = Path(state).resolve()
    base = state
    if device:
        if device == 'auto' or not re.fullmatch(r'[0-9A-Za-z][0-9A-Za-z-]{0,15}', device):
            raise ValueError('trust requires a concrete device name')
        base = state / 'frostline-agent' / 'devices' / device
    roots = base / 'trust' / 'roots'
    if roots.resolve() != roots:
        raise ValueError('refusing a trust roots directory reached through a symlink')
    return roots


TRUST_STORE_MAX = 64 << 20   # the device's user trust store and its log, each (a few roots: kilobytes)
TRUST_QUERY_S = 2.0   # the longest the store's query may run (a few rows: milliseconds)


def device_store(home):
    home = Path(os.path.abspath(home))
    store = home / STORE_REL
    if store.resolve() != store:
        raise ValueError('refusing a trust store reached through a symlink')
    return store


def filed(home, der):
    """how a root is filed in a device's user trust store (HOME = the device home): 'yes' (under the subject the device
    looks up), 'stale' (the row is there under another subject: written by a kit before lab 5 r17), 'no' (no row for the guest
    user trustd asks as: the device started before the root was added, or before D355's uid 501), None when it cannot be read. This reads the file the device reads; it is
    not the device's own answer."""
    import frostline_runs as FR
    store = device_store(home)
    if not os.path.lexists(store):
        return 'no'
    # the device rewrites its store: the database and its log are read as guest files (no link, a FIFO never waits, bounded)
    # into a folder of ours, and sqlite opens that copy
    with tempfile.TemporaryDirectory(prefix='.frostline-trust-') as copy:
        for suffix in ('', '-wal'):
            data = FR.read_guest_file(str(store) + suffix, TRUST_STORE_MAX + 1)
            if len(data) > TRUST_STORE_MAX or not data and not suffix:
                return None
            Path(copy, store.name + suffix).write_bytes(data)
        try:   # read-only; only a plain tsettings table (no view or trigger the device defined runs); at most TRUST_QUERY_S
            db = sqlite3.connect(Path(copy, store.name).as_uri() + '?mode=ro', uri=True)
            try:
                deadline = time.monotonic() + TRUST_QUERY_S
                db.set_progress_handler(lambda: time.monotonic() > deadline, 1000)
                kinds = db.execute('SELECT type, name FROM sqlite_master').fetchall()
                if ('table', 'tsettings') not in kinds or any(kind in ('view', 'trigger') for kind, _ in kinds):
                    return None
                rows = db.execute('SELECT subj FROM tsettings WHERE sha256=? AND uuid=?', (hashlib.sha256(der).digest(), user_uuid(USER_UIDS[0]))).fetchall()
            finally:
                db.close()
        except sqlite3.Error:
            return None
    if not rows:
        return 'no'
    return 'yes' if all(isinstance(r[0], bytes) and r[0] == subject_content(der) for r in rows) else 'stale'   # a subj of another type: stale


def describe(der):
    issuer, subject = names(der)
    cn = None
    for _, _, s, e in _kids(subject, *_tlv(subject, 0)[1:]):
        for _, _, as_, ae in _kids(subject, s, e):
            p = list(_kids(subject, as_, ae))
            if len(p) == 2 and subject[p[0][2]:p[0][3]] == b'\x55\x04\x03':   # 2.5.4.3 commonName
                cn = _text(p[1][0], subject[p[1][2]:p[1][3]])
    return {'sha256': hashlib.sha256(der).hexdigest(), 'subject_cn': cn, 'self_issued': normalized(issuer) == normalized(subject),
            'bytes': len(der)}


def add(roots_dir, data):
    der = der_from(data)
    info = describe(der)   # raises on anything that is not a certificate
    d = Path(roots_dir)
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    p = d / (info['sha256'] + '.der')
    fd = os.open(d / '.roots.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not p.exists() and sum(1 for _ in d.glob('*.der')) >= MAX_DEVICE_ROOTS:
            raise ValueError(f'the device already has {MAX_DEVICE_ROOTS} development roots; remove one first')
        with tempfile.NamedTemporaryFile(dir=d, delete=False) as tmp:
            try:
                tmp.write(der)
                tmp.close()
                os.replace(tmp.name, p)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
    return dict(info, path=str(p))


def listing(roots_dir):
    out = []
    for p in sorted(Path(roots_dir).glob('*.der')) if Path(roots_dir).is_dir() else ():
        try:
            if p.is_symlink():
                raise ValueError('refusing a certificate reached through a symlink')
            out.append(dict(describe(p.read_bytes()), path=str(p)))
        except (OSError, ValueError) as error:
            out.append({'path': str(p), 'error': repr(error)[:200]})
    return out


def remove(roots_dir, sha_prefix):
    hits = [p for p in Path(roots_dir).glob('*.der') if p.name.startswith(sha_prefix.lower())] if len(sha_prefix) >= 8 else []
    if len(hits) != 1:
        raise ValueError('%d roots match %r (give at least 8 hex digits of one sha256)' % (len(hits), sha_prefix))
    hits[0].unlink()
    return hits[0].name[:-4]


USER_UIDS = (501, 0)   # see the module note: the guest's user (D355 DTAPE_GUEST_UID), and root for a guestroot device


def user_uuid(uid):
    """membership's compatibility UUID for a uid with no directory record: FFFFEEEE-DDDD-CCCC-BBBB-AAAA<uid as 8 hex>"""
    return bytes.fromhex('FFFFEEEEDDDDCCCCBBBBAAAA') + int(uid).to_bytes(4, 'big')


def seed_store(roots_dir):
    """(the bytes of the user trust store holding every root in roots_dir, the record), or None with no root. Built in a folder
    of ours: the runner writes the bytes into the device home (STORE_REL) by folder fd, as every write to the home goes."""
    roots = [r for r in listing(roots_dir) if 'error' not in r]
    if not roots:
        return None
    with tempfile.TemporaryDirectory(prefix='.frostline-trust-') as build:
        db = sqlite3.connect(os.path.join(build, 'TrustStore.sqlite3'))
        try:
            db.execute("CREATE TABLE tsettings(sha256 BLOB NOT NULL DEFAULT '',subj BLOB NOT NULL DEFAULT '',tset BLOB,data BLOB,"
                       "uuid BLOB NOT NULL DEFAULT '',UNIQUE(sha256,uuid))")
            db.execute('CREATE INDEX isubj ON tsettings(subj)')
            tset = plistlib.dumps([], fmt=plistlib.FMT_XML)
            for r in roots:
                der = Path(r['path']).read_bytes()
                for uid in USER_UIDS:
                    db.execute('INSERT INTO tsettings(sha256,subj,tset,data,uuid) VALUES(?,?,?,?,?)',
                               (hashlib.sha256(der).digest(), subject_content(der), tset, der, user_uuid(uid)))
            db.commit()
        finally:
            db.close()
        data = Path(build, 'TrustStore.sqlite3').read_bytes()
    return data, {'store': '/Users/runner/' + STORE_REL, 'roots': [{'sha256': r['sha256'][:16], 'subject_cn': r['subject_cn']} for r in roots]}
