"""action.yml and ci/action.sh, the build on a runner of GitHub Actions: what it refuses, what it keeps between runs, and what it never says. Nothing is fetched or installed here."""
import json
import os
import re
import shutil
import unittest.mock

from support import ROOT, Case, unittest
from test_flb import flb

ACTION, STEPS = ROOT / 'action.yml', ROOT / 'ci/action.sh'
SECRET, HEAD = 'https://bucket.example/sdk.tar?signature=S3CRET', 'Authorization: Bearer T0KEN'
# sudo and unshare: what follows them runs, so that the build itself is seen
THROUGH = """
import os
rest = sys.argv[1:]
while rest and (rest[0].startswith('-') or rest[0] == 'unshare'): rest = rest[1:]
if rest[0] == 'true': sys.exit(0)
os.environ['CLOSED'] = 'yes'
os.execvp(rest[0], rest)"""


class Kept(unittest.TestCase):
    """The cache of a repository can be read by everybody who can open a pull request in it, so nothing of Apple's may be in it"""
    def setUp(self):
        self.text = ACTION.read_text()
        self.lists = [re.findall(r'~/\S+', one) for one in re.findall(r'path: \|\n((?: {10}\S+\n)+)', self.text)]

    def test_what_is_kept_is_named_part_by_part(self):
        restored, saved, packages = self.lists
        self.assertEqual(restored, saved)
        for one in restored + packages:
            self.assertNotRegex(one, r'(?i)[*?!]|/$|sdk|darwin|xcode|derived|flb|/bin$|buildkit-tc$')
        setup = (ROOT / 'toolchain/setup.sh').read_text()
        parts = {one.removeprefix('$PREFIX/') for one in re.findall(r'record_built "(\$PREFIX/[^"]+)"', setup)} | {'libexec'}
        self.assertEqual({one.removeprefix('~/buildkit-tc/').removesuffix('.built-from') for one in restored}, parts, 'setup.sh makes other parts than the action keeps')
        made_of_the_sdk = setup[setup.index('register_sdk() {'):setup.index('\nchecks() {')]
        for part in parts - {'libexec'}:
            self.assertNotIn('record_built "$PREFIX/%s"' % part, made_of_the_sdk, 'this one is made from the SDK')

    def test_the_actions_it_uses_are_pinned(self):
        used = re.findall(r'uses: (\S+)', self.text)
        self.assertEqual(len(used), 3)
        for one in used:
            self.assertRegex(one, r'^actions/cache(/restore|/save)?@[0-9a-f]{40}$')

    def test_a_plain_value_has_no_colon(self):
        """`a: b: c` is no YAML, and GitHub refuses the whole file. No reader of YAML is asked for here, so the rule is looked at line by line."""
        for line in self.text.splitlines():
            found = re.match(r'\s*(?:- )?[\w-]+: ([^\'"|\n].*)', line)
            if found:
                self.assertNotRegex(re.sub(r'\$\{\{.*?\}\}', '', found[1]), ': ', line)

    def test_no_input_is_a_piece_of_a_script(self):
        """${{ inputs.x }} inside of `run` would be carried out by the shell"""
        for one in re.findall(r'run: (.*)', self.text):
            self.assertRegex(one, r'^bash "\$GITHUB_ACTION_PATH/ci/action\.sh" (check|sdk|setup|fetch|build)$')


class Steps(Case):
    def setUp(self):
        super().setUp()
        for name in ('output', 'summary', 'path'):
            self.file(name)
        self.flb = self.stand_in(self.dir / 'account/buildkit-tc/bin/flb', "import os; print('flb: built in 1.0 s: /made/App.app' if 'xcodebuild' in sys.argv else '/made/Other.app'); print('CLOSED', os.environ.get('CLOSED'), file=sys.stderr)")
        self.file('bin/uname', '#!/bin/sh\n[ "$1" = -s ] && echo Linux; [ "$1" = -m ] && echo aarch64; [ "$1" = -s-m ]; true\n').chmod(0o755)
        self.sudo = self.stand_in(self.dir / 'bin/sudo', THROUGH)
        self.stand_in(self.dir / 'bin/ip'), self.stand_in(self.dir / 'bin/setpriv', "import os; at = sys.argv.index('env'); os.execvp('env', sys.argv[at:])")

    def step(self, name, code=0, **env):
        env = {'HOME': str(self.dir / 'account'), 'RUNNER_TEMP': str(self.dir / 'temp'), 'PATH': '%s:%s' % (self.dir / 'bin', os.environ['PATH']), 'FL_FOLDER': str(self.dir),
               **{'GITHUB_' + one.upper(): str(self.dir / file) for one, file in (('output', 'output'), ('step_summary', 'summary'), ('path', 'path'))}, **env}
        return self.run_tool('bash', STEPS, name, code=code, env=env, cwd=self.dir)

    def outputs(self):
        return dict(line.split('=', 1) for line in (self.dir / 'output').read_text().splitlines())

    def test_what_it_asks_before_it_begins(self):
        good = {'FL_ACCEPT': 'true', 'FL_SDK_URL': SECRET, 'FL_SDK_SHA256': 'a' * 64, 'FL_COMMAND': "xcodebuild -scheme 'My App'"}
        self.step('check', **good)
        self.assertRegex(self.outputs()['tools'], r'^[0-9a-f]{24}$')
        for change, says in (({'FL_ACCEPT': 'yes'}, 'on Apple computers only'), ({'FL_SDK_URL': ''}, 'your own copy'), ({'FL_SDK': '/sdk'}, 'not both'), ({'FL_SDK_URL': 'http://a'}, 'begin with https'),
                             ({'FL_SDK_SHA256': 'a'}, 'sha256sum FILE'), ({'FL_COMMAND': 'run App'}, "begins with 'run'"), ({'FL_COMMAND': 'rm -rf x; flb build'}, "begins with 'rm'")):
            with self.subTest(change):
                said = self.step('check', code=1, **{**good, **change}).stderr
                self.assertRegex(said, r'^::error::')
                self.assertIn(says, said)

    def packed(self):
        self.file('mine/iPhoneSimulator.sdk/SDKSettings.json', '{}')
        self.run_tool('tar', '-cf', self.dir / 'sdk.tar', '-C', self.dir / 'mine', 'iPhoneSimulator.sdk')
        return self.dir / 'sdk.tar', self.run_tool('sha256sum', self.dir / 'sdk.tar').stdout[:64]

    def test_the_sdk_from_a_private_place(self):
        """Neither its address nor the head of the request is a word of a command or is printed, also when it goes wrong"""
        packed, right = self.packed()
        self.stand_in(self.dir / 'bin/curl', "import shutil; asked = sys.stdin.read(); open(%r, 'w').write(asked); sys.stderr.write(asked); shutil.copy(%r, sys.argv[sys.argv.index('--output') + 1])" % (str(self.dir / 'asked'), str(packed)))
        for sum_, code in ((right, 0), ('b' * 64, 1)):
            done = self.step('sdk', code=code, FL_SDK_URL=SECRET, FL_SDK_SHA256=sum_, FL_SDK_HEADER=HEAD)
            self.assertEqual((self.dir / 'asked').read_text(), 'url = "%s"\nheader = "%s"\n' % (SECRET, HEAD))
            for text in (done.stdout, done.stderr, json.dumps(self.said(self.dir / 'bin/curl')), (self.dir / 'summary').read_text(), (self.dir / 'output').read_text()):
                self.assertNotRegex(text, 'S3CRET|T0KEN')
            self.assertIn('--proto', self.said(self.dir / 'bin/curl')[-1])
        self.assertIn('another sha256', done.stderr)
        self.assertTrue(self.outputs()['sdk'].endswith('/unpacked/iPhoneSimulator.sdk'))
        self.stand_in(self.dir / 'bin/curl', 'sys.exit(22)')
        self.assertIn("curl's status 22", self.step('sdk', code=1, FL_SDK_URL=SECRET, FL_SDK_SHA256=right).stderr)

    def test_the_sdk_on_the_runner(self):
        packed, _ = self.packed()
        for given, found in ((packed, 'unpacked/iPhoneSimulator.sdk'), (self.dir / 'mine/iPhoneSimulator.sdk', 'mine/iPhoneSimulator.sdk'), (self.dir / 'mine', 'mine/iPhoneSimulator.sdk')):
            self.step('sdk', FL_SDK=str(given))
            self.assertTrue(self.outputs()['sdk'].endswith(found))
        self.assertTrue(packed.is_file(), 'a file of the person stays')
        for given, says in (('/no/such', 'There is no /no/such'), (str(self.file('empty/a').parent), 'no iOS simulator SDK')):
            self.assertIn(says, self.step('sdk', code=1, FL_SDK=given).stderr)

    def test_the_packages_come_first_and_the_build_has_no_network(self):
        for command, fetches, builds, app in (("xcodebuild -scheme 'My App' A='$(b) c'", ['xcodebuild', '-scheme', 'My App', 'A=$(b) c', '-resolvePackageDependencies'], ['xcodebuild', '-scheme', 'My App', 'A=$(b) c'], '/made/App.app'),
                                              ('build Folder --config Release', ['fetch', 'Folder', '--config', 'Release'], ['build', 'Folder', '--config', 'Release'], '/made/Other.app')):
            with self.subTest(command):
                self.assertIn('CLOSED None', self.step('fetch', FL_COMMAND=command).stderr)
                self.assertIn('CLOSED yes', self.step('build', FL_COMMAND=command).stdout)
                self.assertEqual(self.said(self.flb)[-2:], [fetches, builds])
                self.assertEqual(self.outputs()['app'], app)
        self.assertIn('CLOSED None', self.step('build', FL_COMMAND='build .', FL_NETWORK='true').stdout)
        self.assertRegex((self.dir / 'summary').read_text(), r'\| The build \| \d+ s \|')

    def test_test_products(self):
        self.file('account/buildkit-tc/sdk/default/tests/a')
        self.stand_in(self.flb, "print('flb: built for testing in 1.0 s: A, B\\nflb: test products: /made/My Products/App_iphonesimulator27.3-arm64.xctestrun')")
        self.step('build', FL_COMMAND='xcodebuild build-for-testing')
        self.assertEqual(self.outputs(), {'xctest-products': '/made/My Products', 'xctest-platform': str(self.dir / 'account/buildkit-tc/sdk/default/tests')})

    def test_a_build_that_fails(self):
        self.stand_in(self.flb, "print('/a.swift:1:2: error: no'); sys.exit(65)")
        self.step('build', code=65, FL_COMMAND='xcodebuild')
        self.assertEqual(self.outputs(), {})
        self.stand_in(self.sudo, 'sys.exit(1)')
        self.assertIn('network: true', self.step('build', code=1, FL_COMMAND='xcodebuild').stdout)

    def test_the_tools_for_later_steps(self):
        shutil.copytree(ROOT / 'ci', self.dir / 'tools/ci')
        self.stand_in(self.dir / 'tools/toolchain/setup.sh')
        self.file('tools/toolchain/setup.sh', '#!/bin/sh\necho "$*" > setup.said\n')
        with unittest.mock.patch(__name__ + '.STEPS', self.dir / 'tools/ci/action.sh'):
            done = self.step('setup', FL_SDK='/my.sdk')
        self.assertRegex((self.dir / 'setup.said').read_text(), r'^--sdk /my\.sdk --prefix \S+/account/buildkit-tc --accept-sdk-notice --no-checks --jobs \d+\n$')
        self.assertIn('::add-matcher::', done.stdout)
        shims, tools = (self.dir / 'path').read_text().split()
        self.assertEqual(tools, str(self.dir / 'account/buildkit-tc/bin'))
        self.assertEqual(shims, str(self.dir / 'account/buildkit-tc/swb/on-path'))
        shutil.copytree(ROOT / 'swb/on-path', shims)                # as setup.sh does it
        self.run_tool(shims + '/xcodebuild', '-list', '-project', 'My App.xcodeproj')
        self.assertEqual(self.said(self.flb), [['xcodebuild', '-list', '-project', 'My App.xcodeproj']])

    def test_errors_are_shown_at_their_lines(self):
        pattern = json.loads((ROOT / 'ci/matcher.json').read_text())['problemMatcher'][0]['pattern'][0]
        found = re.match(pattern['regexp'], '/w/App/A.swift:3:15: error: cannot find \'x\' in scope')
        self.assertEqual([found[pattern[one]] for one in ('file', 'line', 'column', 'severity', 'message')], ['/w/App/A.swift', '3', '15', 'error', "cannot find 'x' in scope"])
        self.assertIsNone(re.match(pattern['regexp'], 'flb: warning: /home is closed'))


class Fetching(Case):
    def test_flb_fetch(self):
        """The words of build.py are those that stop after the packages; what is no Xcode project has nothing to fetch apart"""
        (self.dir / 'App.xcodeproj').mkdir()
        given = flb.the_words().parse_args(['fetch', str(self.dir)])
        with unittest.mock.patch.object(flb, 'build', return_value=(None, None, 1.0)) as build, unittest.mock.patch.object(flb.sys, 'stderr'):
            self.assertIsNone(given.call(given))
        self.assertEqual(build.call_args.args[0].words, ['--only', 'packages'])
        (self.dir / 'App.xcodeproj').rename(self.dir / 'other')
        self.file('A.swift')
        with self.assertRaisesRegex(flb.Fail, 'fetch is for Xcode projects'):
            given.call(given)


if __name__ == '__main__':
    unittest.main()
