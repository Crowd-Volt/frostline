"""Sign the copy of a finished app with a certificate of the caller's, for xcodebuild -exportArchive. It never runs during a build, and nothing of a project runs in it.

What is secret stays in memory:
  - The certificate comes from the .p12 file that the caller names, its password from a file or a variable that the caller names. Nothing is looked for elsewhere, and neither is ever a word of
    a command.
  - openssl unpacks the key into this process, and rcodesign reads it from a file that has no name and lies on no disk (memfd). When this process ends, however it ends, it is gone.
  - Both programs run in an empty folder of their own and with an empty environment. rcodesign would take settings from the folder it runs in and from HOME otherwise.
  - What the two say is never passed on, because nobody can promise what is in it.

The order is Apple's: code inside other code first, and the app last. Before the first signature is made everything is compared that can be: the profiles with the certificate, the method and each
bundle, and what each bundle claims with what its profile gives."""
import base64
import datetime
import hashlib
import importlib.machinery
import importlib.util
import os
import plistlib
import re
import resource
import ssl
import struct
import subprocess
import tempfile
from pathlib import Path

import programs
import seals

LOADER = importlib.machinery.SourceFileLoader('codesign_front', str(Path(__file__).resolve().parent / 'bin/codesign'))
FRONT = importlib.util.module_from_spec(importlib.util.spec_from_loader(LOADER.name, LOADER))             # it can take an old signature away
LOADER.exec_module(FRONT)
BLOCK = rb'-----BEGIN %s-----\n.+?\n-----END %s-----\n'
PROFILE_SAYS = 'application-identifier', 'com.apple.developer.team-identifier', 'get-task-allow', 'beta-reports-active'
PREFIXED = {'keychain-access-groups', 'com.apple.developer.ubiquity-kvstore-identifier', 'com.apple.developer.associated-appclip-app-identifiers',
            'com.apple.developer.parent-application-identifiers'}         # values that begin with the prefix of the team
CLOUD = 'com.apple.developer.icloud-container-environment'
NAMES = {'debugging': 'phones for development', 'release-testing': 'phones that it lists (ad hoc)', 'app-store-connect': 'the App Store', 'enterprise': 'all phones of a company'}


class NoSigning(Exception):
    """In one sentence, why nothing is signed"""


def memory(data):
    """A file without a name that holds DATA, for a program that reads it as /proc/self/fd/NUMBER"""
    file = os.memfd_create('flb', os.MFD_CLOEXEC)
    with open(os.dup(file), 'wb') as out:
        out.write(data)
    return file


def run(words, files=(), feed=None):
    """(status, what it wrote) of a program that sees nothing but WORDS, FEED and the open FILES"""
    with tempfile.TemporaryDirectory(prefix='flb-sign-') as empty:
        done = subprocess.run([str(one) for one in words], input=feed, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={}, cwd=empty, pass_fds=files)
    return done.returncode, done.stdout, done.stderr


def openssl(*words, **more):
    program = next((one for one in ('/usr/bin/openssl', '/usr/local/bin/openssl', '/bin/openssl') if os.access(one, os.X_OK)), None)
    if not program:
        raise NoSigning('the program openssl is needed to read a certificate: install it')
    return run([program, *words], **more)


def password(file=None, variable=None):
    """The password in FILE or in VARIABLE, which this process and all that it starts forget. What the caller named is not repeated: it may be the password itself, by mistake."""
    if file and variable:
        raise NoSigning('name -signingPasswordFile or -signingPasswordVariable, not both')
    if variable:
        said = os.environ.pop(variable, None)
        if said is None:
            raise NoSigning('the variable that -signingPasswordVariable names is not set. It takes the name of the variable, not the password')
        return said.encode()
    try:
        return Path(file).read_bytes().split(b'\n')[0].rstrip(b'\r') if file else b''
    except OSError:
        raise NoSigning('the file that -signingPasswordFile names cannot be read. It takes the path of a file, not the password')


class Certificate:
    """The certificate and the key in the .p12 file PATH. .name, .team, .sha1 and .data say which one it is"""

    def __init__(self, path, secret):
        path = Path(path)
        if not path.is_file():
            raise NoSigning("the certificate '%s' does not exist" % path)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))                    # no picture of the memory on a disk when something crashes
        own, others = self.opened(path, secret, '-nodes', '-clcerts'), self.opened(path, secret, '-nokeys', '-cacerts')
        keys, mine = re.findall(BLOCK % (rb'[A-Z ]*PRIVATE KEY', rb'[A-Z ]*PRIVATE KEY'), own, re.S), self.certificates(own)
        if len(keys) != 1 or len(mine) != 1:
            raise NoSigning('%s holds %d keys and %d certificates of its own; it has to hold one of each' % (path.name, len(keys), len(mine)))
        self.pem, self.data = keys[0] + mine[0] + b''.join(self.certificates(others)), base64.b64decode(b''.join(mine[0].split(b'\n')[1:-2]))
        self.sha1 = hashlib.sha1(self.data).hexdigest().upper()
        code, said, _ = openssl('x509', '-noout', '-subject', '-enddate', '-nameopt', 'multiline,utf8,-esc_msb', feed=mine[0])
        about = dict(re.findall(r'^[ \t]*(\w+)[ \t]*=[ \t]*(.*?)[ \t]*$', said.decode(errors='replace'), re.M))
        self.name, self.team = about.get('commonName', '?'), about.get('organizationalUnitName', '')
        if code or not self.team:
            raise NoSigning('the certificate %s names no team (OU), so it is none of Apple\'s for signing apps' % self.name)
        self.end = datetime.datetime.fromtimestamp(ssl.cert_time_to_seconds(about['notAfter']), datetime.timezone.utc)
        if self.end < datetime.datetime.now(datetime.timezone.utc):
            raise NoSigning('the certificate %s ended on %s' % (self.name, self.end.date()))

    @staticmethod
    def certificates(pem):
        return re.findall(BLOCK % (rb'CERTIFICATE', rb'CERTIFICATE'), pem, re.S)

    @staticmethod
    def opened(path, secret, *what):
        for older in (), ('-legacy',):                                      # the Keychain of a Mac writes a form that openssl 3 calls old
            file = memory(secret + b'\n')
            try:
                code, said, _ = openssl('pkcs12', '-in', path.absolute(), '-passin', 'file:/proc/self/fd/%d' % file, *what, *older, files=[file])
            finally:
                os.close(file)
            if not code:
                return said
        raise NoSigning('%s cannot be opened: it is no .p12 file, or this is not its password (-signingPasswordFile, -signingPasswordVariable)' % path.name)

    def is_the_one(self, asked):
        """Whether ASKED, signingCertificate of an options file, means this one: by its sum, its name or the beginning of its name"""
        return asked.replace(' ', '').upper() == self.sha1 or self.name.startswith(asked)


class Profile:
    def __init__(self, path):
        self.path, self.data = Path(path), Path(path).read_bytes()
        self.said = seals.profile(path)
        if self.said is None or not isinstance(self.said.get('Entitlements'), dict):
            raise NoSigning('%s is no profile that can be read' % self.path.name)
        self.grants, self.name = self.said['Entitlements'], str(self.said.get('Name') or self.path.stem)
        self.prefix, _, self.covers = str(self.grants.get('application-identifier') or '').partition('.')

    @property
    def method(self):
        """The method of an export that this profile is for"""
        if self.grants.get('get-task-allow'):
            return 'debugging'
        return 'enterprise' if self.said.get('ProvisionsAllDevices') else 'release-testing' if self.said.get('ProvisionedDevices') else 'app-store-connect'

    def wrong(self, identifier, certificate, method):
        """Why this profile does not do for the bundle IDENTIFIER, or None"""
        end = self.said.get('ExpirationDate')
        if not seals.allows(self.covers, identifier):
            return 'it is for %s' % (self.covers or 'no app')
        if self.method != method:
            return 'it is for %s, and the method of this export is %s' % (NAMES[self.method], method)
        if certificate.data not in (self.said.get('DeveloperCertificates') or ()):
            return 'it does not name the certificate %s' % certificate.name
        if certificate.team not in (self.said.get('TeamIdentifier') or ()):
            return 'it is of another team than the certificate'
        if isinstance(end, datetime.datetime) and end < datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None):
            return 'it ended on %s' % end.date()
        return None


def profiles(paths):
    """The profiles in PATHS, files and folders of them"""
    found = []
    for path in map(Path, paths):
        if not path.exists():
            raise NoSigning("the profile '%s' does not exist" % path)
        found += [Profile(one) for one in (sorted(path.glob('*.mobileprovision')) if path.is_dir() else [path])]
    return found


def claimed(identifier, claims, profile, cloud=None):
    """(the entitlements to sign the bundle IDENTIFIER with, the names of those that its PROFILE does not give). CLAIMS are those that the build wrote into it. CLOUD: the environment of iCloud"""
    old = str(claims.get('application-identifier') or '').removesuffix(identifier)                        # with the prefix that stood for the team in the build
    made, lacking = {'application-identifier': '%s.%s' % (profile.prefix, identifier), 'get-task-allow': bool(profile.grants.get('get-task-allow'))}, []
    for name in PROFILE_SAYS[1], PROFILE_SAYS[3]:
        if name in profile.grants:
            made[name] = profile.grants[name]

    def named(value):
        if isinstance(value, list):
            return [named(one) for one in value]
        rest = value.removeprefix(old) if old.endswith('.') else value
        return rest if rest.startswith(profile.prefix + '.') else '%s.%s' % (profile.prefix, rest)

    for name, value in claims.items():
        if name in PROFILE_SAYS:
            continue
        if name == 'aps-environment' and name in profile.grants:            # as Xcode: a development app and one for the store differ in it, and the profile says which
            value = profile.grants[name]
        elif name == CLOUD and name in profile.grants:
            value = cloud or ('Development' if made['get-task-allow'] else 'Production')
        elif name in PREFIXED:
            value = named(value)
        if value is not False and not (name in profile.grants and seals.allows(profile.grants[name], value)):
            lacking.append(name)
        made[name] = value
    return made, lacking


class Signer:
    """Signs with CERTIFICATE and the PROFILES as OPTIONS, those of an export, say. PROGRAM is rcodesign"""

    def __init__(self, program, certificate, profiles, options):
        self.program, self.certificate, self.profiles, self.options = program, certificate, profiles, options
        said = options.said
        if said.get('teamID', certificate.team) != certificate.team:
            raise NoSigning('teamID is %s, and the certificate %s is of the team %s' % (said['teamID'], certificate.name, certificate.team))
        if 'signingCertificate' in said and not certificate.is_the_one(said['signingCertificate']):
            raise NoSigning('signingCertificate asks for %s, and the file that is given holds %s' % (said['signingCertificate'], certificate.name))

    def profile(self, identifier):
        asked, rejected = (self.options.said.get('provisioningProfiles') or {}).get(identifier), []
        fits = []
        for one in self.profiles:
            if asked and asked not in (one.name, one.said.get('UUID')):
                continue
            why = one.wrong(identifier, self.certificate, self.options.method)
            fits += [one] if not why else []
            rejected += ['%s: %s' % (one.name, why)] if why else []
        if not fits:
            raise NoSigning('there is no profile for %s%s. %s' % (identifier, ', for which the options file names %s' % asked if asked else '', '; '.join(rejected)
                                                                or 'Name its file, or the folder that it is in, with -provisioningProfile'))
        return max(fits, key=lambda one: (one.covers == identifier, len(one.covers)))                     # the one that says most about it

    def plan(self, app):
        """[(what to sign, its entitlements or None, its profile or None)], what is inside something else first. Raises for all that does not fit, at once"""
        for folder in 'Watch', 'AppClips':
            if (app / folder).is_dir():
                raise NoSigning('the app in the folder %s of %s is not signed here' % (folder, app.name))
        entitled, wrong = {}, []
        for bundle in programs.bundles(app):
            about = programs.info(bundle)
            identifier = str(about.get('CFBundleIdentifier'))
            program = bundle / str(about.get('CFBundleExecutable') or bundle.stem)
            try:
                profile = self.profile(identifier)
                claims = next((image.claims for _, _, image in programs.programs_of(program) if image.claims), {})
                made, lacking = claimed(identifier, claims, profile, self.options.said.get('iCloudContainerEnvironment'))
            except (NoSigning, OSError, ValueError) as error:
                wrong.append(str(error))
                continue
            if lacking:
                wrong.append('%s claims %s, which the profile %s does not give' % (bundle.name, ', '.join(sorted(lacking)), profile.name))
            entitled[bundle] = made, profile
        if wrong:
            raise NoSigning('; '.join(wrong))
        inside = [*app.rglob('*.framework'), *(app / name for name in programs.programs(app) if not any(part.endswith('.framework') for part in Path(name).parts))]
        mains = {bundle / str(programs.info(bundle).get('CFBundleExecutable') or bundle.stem) for bundle in entitled}
        inside = [one for one in inside if one not in mains and not one.is_symlink()]
        deep = sorted([*inside, *entitled], key=lambda one: (-len(one.parts), str(one)))
        return [(one, *entitled.get(one, (None, None))) for one in deep]

    def sign(self, app):
        """Sign all code in APP, and read every signature again"""
        try:
            self.signed(app, self.plan(app))
        except (ValueError, struct.error, IndexError) as error:
            raise NoSigning('the app holds a program that cannot be read: %s' % str(error).replace(str(app.parent) + '/', ''))

    def signed(self, app, plan):
        key = memory(self.certificate.pem)
        try:
            for path, claims, profile in plan:
                more, files = [], [key]
                if profile:
                    (path / 'embedded.mobileprovision').write_bytes(profile.data)
                    files.append(memory(plistlib.dumps(claims)))
                    more = ['--entitlements-xml-file', '/proc/self/fd/%d' % files[-1]]
                else:                                                       # a library has no entitlements, and rcodesign would keep those that the build wrote into it
                    bare = FRONT.without_entitlements(str(path))
                    if bare:
                        Path(bare[0]).write_bytes(bare[1])
                try:
                    code, _, _ = run([self.program, 'sign', '--pem-file', '/proc/self/fd/%d' % key, '--team-name', self.certificate.team, '--timestamp-url', 'none', '--shallow', *more, path], files)
                finally:
                    for one in files[1:]:
                        os.close(one)
                if code:
                    raise NoSigning('%s could not be signed (rcodesign ended with %d)' % (path.relative_to(app.parent), code))
        finally:
            os.close(key)
        wrong = self.wrong(app, plan)
        if wrong:
            raise NoSigning('the signature came out wrong, so nothing is exported: ' + '; '.join(wrong))

    def wrong(self, app, plan):
        """What does not fit in the signatures that were made"""
        said = []
        for path, claims, profile in plan:
            bundle = path if path.is_dir() else None
            about = programs.info(path) if bundle else {}
            program = path / str(about.get('CFBundleExecutable') or path.stem) if bundle else path
            found = seals.resources(bundle, program) if bundle else []
            for _, _, part in programs.slices(program.read_bytes()):
                image = programs.Image(part)
                found += seals.sums(bundle, program, part, image)
                if not seals.signed(image) or self.certificate.data not in seals.parts(image.signature)[seals.CERTIFICATES]:
                    found.append('it is not signed with the certificate')
                if (image.claims or {}) != (claims or {}):
                    found.append('it has other entitlements than it was given')
                if profile:
                    found += seals.against(profile.said, str(about.get('CFBundleIdentifier')), image)
            said += ['%s: %s' % (path.relative_to(app.parent), one) for one in found]
        return said


def careless(paths):
    """Those of PATHS, files with a secret in them, that others on this machine can read"""
    return [str(one) for one in paths if one and Path(one).stat().st_mode & 0o044]
