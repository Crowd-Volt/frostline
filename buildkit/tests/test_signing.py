"""flb xcodebuild -exportArchive with a certificate (swb/signing.py). The certificate and the profiles are made by the test and thrown away with it. openssl is the machine's own, and what signs is a
stand-in that writes signatures of the same form."""
import base64
import datetime
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest.mock
from pathlib import Path

from support import ROOT
from test_export import Archived

import signing  # noqa: E402
import xcodeline  # noqa: E402

SECRET = 'an invented password 4711'
SIGNS = '''
sys.path[:0] = [%r, %r]
sys.dont_write_bytecode = True
import base64, os, plistlib, re
from pathlib import Path
import programs
import test_storecheck as made
words = sys.argv[1:]
print(json.dumps([sorted(set(os.environ) - {'LC_CTYPE'}), os.listdir('.')]), file=open(sys.argv[0] + '.saw', 'a'))
%s
pem = Path(words[words.index('--pem-file') + 1]).read_bytes()
certificate = base64.b64decode(b''.join(re.search(b'-----BEGIN CERTIFICATE-----(.+?)-----END', pem, re.S)[1].split()))
assert b'PRIVATE KEY' in pem
claims = plistlib.loads(Path(words[words.index('--entitlements-xml-file') + 1]).read_bytes()) if '--entitlements-xml-file' in words else None
main = Path(words[-1]) / programs.info(words[-1])['CFBundleExecutable']
claims = claims or next((image.claims for _, _, image in programs.programs_of(main) if image.claims), None)            # as rcodesign does: it keeps those that are there
made.seal(Path(words[-1]), kind=6 if words[-1].endswith('.framework') else 2, claims=claims, team=words[words.index('--team-name') + 1], certificate=certificate)
'''


@unittest.skipUnless(shutil.which('openssl'), 'openssl is not on this machine')
class Signing(Archived):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.keys = Path(tempfile.mkdtemp(prefix='signing-keys-'))
        cls.addClassCleanup(shutil.rmtree, cls.keys)

        def openssl(*words):
            subprocess.run(['openssl', *map(str, words)], check=True, capture_output=True, cwd=cls.keys)
        for name, team in ('mine', 'TEAM'), ('other', 'OTHER'):
            openssl('req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes', '-keyout', name + '.key', '-out', name + '.pem', '-days', '2',
                    '-subj', '/CN=Test Distribution: %s/OU=%s' % (name.title(), team))
            openssl('pkcs12', '-export', '-inkey', name + '.key', '-in', name + '.pem', '-out', name + '.p12', '-passout', 'pass:' + SECRET)
        openssl('pkcs12', '-export', '-legacy', '-inkey', 'mine.key', '-in', 'mine.pem', '-certfile', 'other.pem', '-out', 'old.p12', '-passout', 'pass:' + SECRET)
        for one in cls.keys.iterdir():
            one.chmod(0o600)
        cls.certificate = base64.b64decode(b''.join((cls.keys / 'mine.pem').read_bytes().split(b'\n')[1:-2]))

    def setUp(self):
        super().setUp()
        self.signs()
        (self.dir / 'tmp').mkdir()

    def signs(self, first=''):
        self.signer = self.stand_in(self.at / 'rcodesign/rcodesign', SIGNS % (str(ROOT / 'tests'), str(ROOT / 'swb'), first))

    def profile(self, name='All', covers='dev.example.*', grants=None, **said):
        return self.file('profiles/%s.mobileprovision' % name, b'0\x82' + plistlib.dumps({
            'Name': name, 'UUID': 'uuid-' + name, 'TeamIdentifier': ['TEAM'], 'DeveloperCertificates': [self.certificate], 'ExpirationDate': datetime.datetime(2999, 1, 1),
            'Entitlements': {'application-identifier': 'TEAM.' + covers, 'com.apple.developer.team-identifier': 'TEAM', 'get-task-allow': False, **(grants or {})}, **said}))

    def sign(self, *more, code=0, password=('-signingPasswordVariable', 'THE_WORD'), p12='mine.p12', **said):
        return self.line('-signingCertificate', self.keys / p12, *password, '-provisioningProfile', self.dir / 'profiles', *more, code=code,
                         env={'THE_WORD': SECRET, 'TMPDIR': str(self.dir / 'tmp')}, **{'method': 'app-store', **said})

    def signed(self):
        """The names of what was signed, in order"""
        return [Path(words[-1]).name for words in self.said(self.signer)]


class Signed(Signing):
    def test_an_app_with_an_extension_and_a_framework(self):
        self.archive(main={'claims': {'application-identifier': 'FAKETEAMID.dev.example.App', 'aps-environment': 'development'}}, kit={'claims': {'application-identifier': 'FAKETEAMID.dev.example.Kit'}})
        self.profile(grants={'aps-environment': 'production', 'beta-reports-active': True})
        done = self.sign()
        self.assertIn('signs with Test Distribution: Mine, team TEAM, until ', done.stderr)
        self.assertNotIn('nobody', done.stderr)
        self.assertEqual(self.signed(), ['Kit.framework', 'More.appex', 'App.app'], 'what is inside comes first')
        look = self.see(self.dir / 'out/App.ipa')
        self.names(look)
        self.assertTrue(look.signed)
        self.assertEqual(self.left(), ['out'])
        self.assertEqual([json.loads(line) for line in Path(str(self.signer) + '.saw').read_text().splitlines()], [[[], []]] * 3, 'no environment, and an empty folder')

    def test_both_forms_of_a_p12_and_a_password_in_a_file(self):
        self.archive()
        self.profile()
        for name in 'mine.p12', 'old.p12':
            for ending in '', '\n', '\r\n':
                self.sign(password=('-signingPasswordFile', self.file('word', SECRET + ending)), p12=name)
                self.assertTrue(self.see(self.dir / 'out/App.ipa').signed)

    def test_the_password_and_the_key_stand_nowhere(self):
        self.archive()
        self.profile()
        key = b''.join((self.keys / 'mine.key').read_bytes().split(b'\n')[1:-2])[20:60]
        done = [self.sign(), self.sign(code=70, method='debugging'), self.sign(code=70, p12='none.p12')]
        self.signs('sys.exit(3)')
        done.append(self.sign(code=70))
        for one in self.dir.rglob('*'):
            data = one.read_bytes() if one.is_file() else b''
            self.assertFalse(SECRET.encode() in data or key in data or base64.b64decode(key) in data, one)
        self.assertNotIn(SECRET, ''.join(one.stdout + one.stderr for one in done))
        self.assertEqual(list((self.dir / 'tmp').iterdir()), [])

    def test_no_program_gets_the_password_as_a_word_or_in_its_environment(self):
        calls, real = [], subprocess.run

        def run(words, **more):
            calls.append((words, more['env']))
            return real(words, **more)
        with unittest.mock.patch.object(signing.subprocess, 'run', run), unittest.mock.patch.dict(os.environ, {'THE_WORD': SECRET}):
            signing.Certificate(self.keys / 'mine.p12', signing.password(variable='THE_WORD'))
            self.assertNotIn('THE_WORD', os.environ, 'nor what is started later')
        self.assertEqual({str(env) for _, env in calls}, {'{}'})
        self.assertGreater(len(calls), 2)
        self.assertNotIn(SECRET, str(calls))

    def test_nothing_is_left_after_ctrl_c_or_a_signer_that_fails(self):
        self.archive()
        self.profile()
        self.signs('import signal, time; os.kill(os.getppid(), signal.SIGINT); time.sleep(5)')
        self.assertNotEqual(self.sign(code=None).returncode, 0)
        self.assertEqual((self.left(), list((self.dir / 'tmp').iterdir())), ([], []))
        self.signs('print("%s", file=sys.stderr); sys.exit(1)' % SECRET)
        done = self.sign(code=70)
        self.assertIn('Kit.framework could not be signed (rcodesign ended with 1)', done.stderr)
        self.assertNotIn(SECRET, done.stderr, 'what the program says is not passed on')
        self.assertEqual((self.left(), list((self.dir / 'tmp').iterdir())), ([], []))

    def test_a_signature_that_came_out_wrong_is_not_exported(self):
        self.archive()
        self.profile()
        self.signs('sys.exit(0)')                                               # it says that all went well and does nothing
        self.assertRegex(self.sign(code=70).stderr, 'came out wrong, so nothing is exported: .*it is not signed with the certificate')
        self.assertEqual(self.left(), [])


class Refused(Signing):
    def refused(self, why, **said):
        done = self.sign(code=70, **said)
        self.assertRegex(done.stderr, why)
        self.assertEqual((self.signed(), self.left()), ([], []), 'said before the first signature')

    def test_a_profile_that_does_not_fit(self):
        self.archive()
        (self.dir / 'profiles').mkdir()
        self.refused('no profile for dev.example.App. Name its file, .*no profile for dev.example.App.More')
        self.profile(covers='dev.example.App')
        self.refused('no profile for dev.example.App.More. All: it is for dev.example.App$')
        self.profile(ProvisionedDevices=['a'])
        self.refused('All: it is for phones that it lists .ad hoc., and the method of this export is app-store-connect')
        self.profile(grants={'get-task-allow': True}, ProvisionedDevices=['a'])
        self.refused('All: it is for phones for development, and the method')
        self.profile(ProvisionsAllDevices=True)
        self.refused('All: it is for all phones of a company')
        self.profile(ExpirationDate=datetime.datetime(2020, 1, 2))
        self.refused('All: it ended on 2020-01-02')
        self.profile(DeveloperCertificates=[b'x'])
        self.refused('All: it does not name the certificate Test Distribution: Mine')
        self.profile(TeamIdentifier=['OTHER'])
        self.refused('All: it is of another team')
        self.file('profiles/All.mobileprovision', b'x')
        self.refused('All.mobileprovision is no profile that can be read')

    def test_a_claim_that_no_profile_gives(self):
        self.archive(main={'claims': {'com.apple.developer.healthkit': True}}, more={'claims': {'com.apple.security.application-groups': ['group.a']}})
        self.profile(grants={'com.apple.security.application-groups': ['group.b']})
        self.refused('App.app claims com.apple.developer.healthkit, which the profile All does not give; More.appex claims com.apple.security.application-groups, which')

    def test_a_certificate_that_the_options_do_not_mean(self):
        self.archive()
        self.profile()
        self.refused('signingCertificate asks for Apple Development, and the file that is given holds Test Distribution: Mine', signingCertificate='Apple Development')
        self.refused('teamID is OTHER, and the certificate Test Distribution: Mine is of the team TEAM', teamID='OTHER')
        self.sign(signingCertificate='Test Distribution', teamID='TEAM')

    def test_a_password_that_is_wrong_or_missing(self):
        self.archive()
        self.profile()
        self.refused('mine.p12 cannot be opened: .*not its password', password=('-signingPasswordFile', self.file('word', 'wrong')))
        self.refused('mine.p12 cannot be opened: .*not its password', password=())
        self.refused('name -signingPasswordFile or -signingPasswordVariable, not both', password=('-signingPasswordFile', 'x', '-signingPasswordVariable', 'y'))
        for option in '-signingPasswordFile', '-signingPasswordVariable':       # the password itself in the place of its name
            done = self.sign(code=70, password=(option, SECRET))
            self.assertIn('not the password', done.stderr)
            self.assertNotIn(SECRET, done.stdout + done.stderr)

    def test_a_certificate_that_ended(self):
        with unittest.mock.patch.object(signing.ssl, 'cert_time_to_seconds', return_value=86400), self.assertRaisesRegex(signing.NoSigning, 'Mine ended on 1970-01-02'):
            signing.Certificate(self.keys / 'mine.p12', SECRET.encode())

    def test_a_program_that_is_broken(self):
        self.archive()
        self.profile()
        kit = self.dir / 'App.xcarchive/Products/Applications/App.app/Frameworks/Kit.framework/Kit'
        kit.write_bytes(kit.read_bytes()[:90])
        self.refused('error: exportArchive: the app holds a program that cannot be read: ')

    def test_the_app_of_a_watch(self):
        self.archive(files={'Watch/W.app/Info.plist': b''})
        self.profile()
        self.refused('the app in the folder Watch of App.app is not signed here')

    def test_a_build_never_gets_a_certificate(self):
        for words in (['-scheme', 'A', 'archive'], ['-scheme', 'A', '-sdk', 'iphonesimulator']):
            with self.assertRaisesRegex(xcodeline.Refused, 'nothing is signed with a certificate while a project is built'):
                xcodeline.Line([*words, '-signingCertificate', 'a.p12']).refuse('27.3', '27.3')
        with self.assertRaisesRegex(xcodeline.Refused, 'the line names none'):
            xcodeline.Line(['-exportArchive', '-archivePath', 'a', '-exportPath', 'b', '-exportOptionsPlist', 'c', '-signingPasswordFile', 'd']).export()

    def test_a_file_that_others_can_read_is_named(self):
        self.archive()
        self.profile()
        word = self.file('word', SECRET)
        word.chmod(0o644)
        self.assertIn('others on this machine can read %s: chmod 600' % word, self.sign(password=('-signingPasswordFile', word)).stderr)


class Entitlements(Signing):
    def claimed(self, claims, grants, cloud=None):
        return signing.claimed('dev.example.App', claims, signing.Profile(self.profile(grants=grants)), cloud)

    def test_what_the_profile_decides(self):
        made, lacking = self.claimed({'application-identifier': 'FAKETEAMID.dev.example.App', 'get-task-allow': True, 'aps-environment': 'development'},
                                     {'aps-environment': 'production', 'beta-reports-active': True})
        self.assertEqual((made, lacking), ({'application-identifier': 'TEAM.dev.example.App', 'com.apple.developer.team-identifier': 'TEAM', 'get-task-allow': False, 'aps-environment': 'production',
                                            'beta-reports-active': True}, []))

    def test_the_prefix_of_the_team(self):
        name = 'keychain-access-groups'
        for old, value in (('FAKETEAMID.', 'dev.example.shared'), ('OLD.', 'OLD.dev.example.shared'), ('TEAM.', 'TEAM.dev.example.shared')):
            made, lacking = self.claimed({'application-identifier': old + 'dev.example.App', name: [value]}, {name: ['TEAM.*']})
            self.assertEqual((made[name], lacking), (['TEAM.dev.example.shared'], []), old)

    def test_the_environment_of_icloud(self):
        given = {signing.CLOUD: ['Development', 'Production']}
        self.assertEqual(self.claimed({signing.CLOUD: 'Development'}, given)[0][signing.CLOUD], 'Production')
        self.assertEqual(self.claimed({signing.CLOUD: 'Production'}, {**given, 'get-task-allow': True})[0][signing.CLOUD], 'Development')
        self.assertEqual(self.claimed({signing.CLOUD: 'Production'}, given, 'Development')[0][signing.CLOUD], 'Development')

    def test_a_claim_that_says_no_needs_no_grant(self):
        self.assertEqual(self.claimed({'com.apple.developer.x': False}, {})[1], [])
        self.assertEqual(self.claimed({'com.apple.developer.x': True}, {})[1], ['com.apple.developer.x'])

    def test_the_profile_that_says_most_is_taken_or_the_one_that_is_named(self):
        self.profile('Wide')
        self.profile('Narrow', covers='dev.example.App')
        certificate = signing.Certificate(self.keys / 'mine.p12', SECRET.encode())
        for said, wanted in ({}, 'Narrow'), ({'dev.example.App': 'Wide'}, 'Wide'), ({'dev.example.App': 'uuid-Wide'}, 'Wide'):
            options = unittest.mock.Mock(said={'provisioningProfiles': said}, method='app-store-connect')
            signer = signing.Signer('x', certificate, signing.profiles([self.dir / 'profiles']), options)
            self.assertEqual(signer.profile('dev.example.App').name, wanted)
        with self.assertRaisesRegex(signing.NoSigning, 'for which the options file names Gone. Name its file'):
            options.said = {'provisioningProfiles': {'dev.example.App': 'Gone'}}
            signer.profile('dev.example.App')


if __name__ == '__main__':
    unittest.main()
