"""The signature of an app, read without any key: whether the sums in it are those of the files, who signed it, and what the profile beside it allows.

A signature lies at the end of a program. Its directory holds the sum of each page of the program, of Info.plist and of _CodeSignature/CodeResources, and that file holds
the sum of every other file. Whether Apple gave out the certificate and the profile is not looked at here: only Apple's own software settles that."""
import datetime
import hashlib
import re
import struct
from pathlib import Path

import programs

DIRECTORY, CLAIMS, CLAIMS_DER, OTHERS, CERTIFICATES = 0, 5, 7, 0x1000, 0x10000                         # places in a signature
INFO, RESOURCES = 1, 3
SUMS = {1: hashlib.sha1, 2: hashlib.sha256, 3: hashlib.sha256, 4: hashlib.sha384}                       # 3 is the second one cut to 20 bytes
FOR_NOBODY = 2                                                                                          # a flag: signed without a certificate
MOST = 5                                                                                                # files that are named one by one


def parts(signature):
    """{place: what lies there} of a SIGNATURE"""
    if len(signature) < 12 or struct.unpack_from('>I', signature)[0] != programs.WHOLE:
        return {}
    found = {}
    for one in range(min(struct.unpack_from('>I', signature, 8)[0], 64)):
        place, at = struct.unpack_from('>II', signature, 12 + 8 * one)
        found[place] = signature[at:at + struct.unpack_from('>I', signature, at + 4)[0]]
    return found


class Directory:
    def __init__(self, data):
        self.data = data
        self.version, self.flags, self.first, name, self.places, self.pages, self.limit = struct.unpack_from('>IIIIIII', data, 8)
        self.size, kind, _, page = struct.unpack_from('>BBBB', data, 36)
        self.page = 1 << page if page else None
        if kind not in SUMS:
            raise ValueError('sums of a kind that is not known here (%d)' % kind)
        self.sum = lambda what: SUMS[kind](what).digest()[:self.size]
        self.name = programs.text(data, name, len(data))
        team = struct.unpack_from('>I', data, 48)[0] if self.version >= 0x20200 else 0
        self.team = programs.text(data, team, len(data)) if team else None
        self.limit = (self.version >= 0x20400 and struct.unpack_from('>Q', data, 56)[0]) or self.limit

    def place(self, one):
        """The sum of the special place ONE, None when there is none"""
        at = self.first - one * self.size
        said = self.data[at:at + self.size]
        return None if one > self.places or not any(said) else said

    def fits(self, program):
        """Whether the sums of the pages are those of PROGRAM"""
        page, code = self.page or max(self.limit, 1), memoryview(program)[:self.limit]
        there = [self.sum(code[at:at + page]) for at in range(0, len(code), page)]
        return len(code) == self.limit and b''.join(there) == self.data[self.first:self.first + self.pages * self.size]


def directories(signature):
    return [Directory(one) for place, one in sorted(parts(signature).items()) if place == DIRECTORY or OTHERS <= place < OTHERS + 5]


def signed(image):
    """Whether IMAGE is signed with a certificate"""
    there = parts(image.signature)
    return len(there.get(CERTIFICATES, b'')) > 8 and not any(one.flags & FOR_NOBODY for one in directories(image.signature))


def sums(bundle, program, part, image):
    """What does not fit in the signature of the PROGRAM, whose bytes for an iPhone are PART. BUNDLE is None for a library outside a bundle."""
    said, there = [], parts(image.signature)
    for one in directories(image.signature):
        if not one.fits(part):
            said.append('it was changed after it was signed')
        if one.place(CLAIMS) != (one.sum(there[CLAIMS]) if CLAIMS in there else None) or one.place(CLAIMS_DER) != (one.sum(there[CLAIMS_DER]) if CLAIMS_DER in there else None):
            said.append('its entitlements were changed after it was signed')
        for place, name in ((INFO, 'Info.plist'), (RESOURCES, '_CodeSignature/CodeResources')):
            wanted, file = one.place(place), bundle and bundle / name
            if file and wanted != (one.sum(file.read_bytes()) if file.is_file() else None):
                said.append('%s is not the one that was signed' % name if wanted else 'its signature says nothing about %s' % name)
    return sorted(set(said))


def resources(bundle, program):
    """What does not fit between BUNDLE and its list of files, _CodeSignature/CodeResources"""
    listed = bundle / '_CodeSignature/CodeResources'
    if not listed.is_file():
        return ['it has no _CodeSignature/CodeResources, the list of its files']
    about = programs.plist(listed.read_bytes())
    if about is None or not all(isinstance(about.get(key) or {}, dict) for key in ('files2', 'rules2')):
        return ['_CodeSignature/CodeResources, the list of its files, cannot be read']
    files, changed = about.get('files2') or {}, []
    for name, value in files.items():
        value, one = value if isinstance(value, dict) else {'hash2': value}, bundle / name
        if 'symlink' in value:
            right = one.is_symlink() and str(one.readlink()) == value['symlink']
        elif 'cdhash' in value:                                                                         # code that is signed itself
            right = value['cdhash'] in nested(one)
        else:
            right = one.is_file() and any(key in value and make(one.read_bytes()).digest() == value[key] for key, make in (('hash2', hashlib.sha256), ('hash', hashlib.sha1)))
        if not right and not value.get('optional'):
            changed.append(name)
    inside = [name + '/' for name, value in files.items() if isinstance(value, dict) and 'cdhash' in value]
    rules = [(re.compile(rule), value if isinstance(value, dict) else {}) for rule, value in (about.get('rules2') or {}).items()]
    new = []
    for one in sorted(bundle.rglob('*')):
        name = one.relative_to(bundle).as_posix()
        if (one.is_dir() and not one.is_symlink()) or name in files or one == program or name.startswith(('_CodeSignature/', *inside)):
            continue
        rule = max((value for mark, value in rules if mark.search(name)), key=lambda value: value.get('weight', 1), default={'omit': True} if rules else {})
        if not rule.get('omit') and name not in ('Info.plist', 'PkgInfo'):
            new.append(name)
    return ['%s %s not as it was signed' % (named(changed), 'is' if len(changed) == 1 else 'are')] * bool(changed) + ['%s came after it was signed' % named(new)] * bool(new)


def named(files):
    return ', '.join(files[:MOST]) + (' and %d more' % (len(files) - MOST) if len(files) > MOST else '')


def nested(path):
    """The names by which the signature of the code at PATH is known, one for each of its directories"""
    program = path / str(programs.info(path).get('CFBundleExecutable') or path.stem) if path.is_dir() else path
    found = [one for _, _, image in programs.programs_of(program) for one in directories(image.signature)] if program.is_file() else []
    return {one.sum(one.data)[:20] for one in found}


# -------------------------------------------------- the profile
def profile(path):
    """What the profile at PATH says, None when it cannot be read. Its own signature is not looked at."""
    data = Path(path).read_bytes()
    start, end = data.find(b'<?xml'), data.find(b'</plist>')
    return programs.plist(data[start:end + 8]) if 0 <= start < end else None


def allows(grant, claim):
    """Whether what a profile gives, GRANT, holds what a program claims"""
    if isinstance(claim, list):
        return all(allows(grant, one) for one in claim)
    if isinstance(grant, list):
        return any(allows(one, claim) for one in grant)
    if isinstance(grant, str) and isinstance(claim, str):
        return grant == claim or grant.endswith('*') and claim.startswith(grant[:-1])
    if isinstance(claim, bool) and not claim:
        return True
    return grant == claim or grant == '*'


def lacking(grants, claims):
    """The names of CLAIMS that the GRANTS of a profile do not hold"""
    return sorted(name for name, claim in claims.items() if not (claim is False or name in grants and allows(grants[name], claim)))


def against(profile, identifier, image, now=None):
    """What does not fit between a PROFILE and the program of the bundle IDENTIFIER that is signed with it"""
    grants, said = profile.get('Entitlements') or {}, []
    covers = str(grants.get('application-identifier') or '').partition('.')[2]
    if not allows(covers, identifier):
        said.append('the profile is for %s and not for %s' % (covers or 'no app', identifier))
    end = profile.get('ExpirationDate')
    if isinstance(end, datetime.datetime) and end < (now or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)):
        said.append('the profile ended on %s' % end.date())
    certificates, teams = parts(image.signature).get(CERTIFICATES, b''), {one.team for one in directories(image.signature)}
    if not any(isinstance(one, bytes) and one in certificates for one in profile.get('DeveloperCertificates') or ()):
        said.append('it is signed with a certificate that the profile does not name')
    if teams != {next(iter(profile.get('TeamIdentifier') or ()), None)}:
        said.append('it is signed for the team %s, and the profile is of the team %s' % (', '.join(sorted(map(str, teams))), ', '.join(profile.get('TeamIdentifier') or ['?'])))
    missing = lacking(grants, image.claims or {})
    if missing:
        said.append('it claims %s, which the profile does not give' % ', '.join(missing))
    return said
