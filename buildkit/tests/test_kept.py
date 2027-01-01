"""swb/kept.py: what stands in the logs of a build, and who can read them"""
import json
import os
import stat
import sys

from support import ROOT, Case, load, unittest

sys.path.insert(0, str(ROOT / 'swb'))
import kept                         # noqa: E402

VALUE = 'invented-7f3a91'


def shell(words):
    """WORDS as the engine writes them (UNIXShellCommandCodec, .singleQuotes)"""
    def one(word):
        parts = word.split("'")
        return "\\'".join("'%s'" % part if any(not (sign.isalnum() or sign in '/._-+@%,:') for sign in part) else part for part in parts)
    return ' '.join(map(one, words))


def failure(environment, folder='/', command=('/kit/none', '-version'), after=' failed to launch. /kit/none is not an executable file.'):
    return 'The command `(cd %s && %s)`%s' % (folder, shell(['env', '-i', *('%s=%s' % one for one in environment.items()), *command]), after)


ENVIRONMENTS = {
    'plain': {'A': '1', 'NAME': VALUE},
    'empty': {'A': '', 'NAME': VALUE, 'Z': ''},
    'spaces and equals signs': {'A': 'x = y', 'NAME': VALUE + ' = and more ' + VALUE},
    'quotes': {'A': "it's", 'NAME': "a 'quoted' " + VALUE + "' and \"more\""},
    'lines': {'A': 'one\ntwo', 'NAME': 'first\n%s\n\nlast' % VALUE},
    'a function of a shell': {'BASH_FUNC_x%%': "() {  echo '%s'\n}" % VALUE},
    'a name with a space': {'my name': VALUE},
    'another command inside': {'NAME': 'env -i X=%s true' % VALUE},
    'backslashes': {'NAME': 'C:\\x\\' + VALUE + '\\'}}


class Words(Case):
    def test_a_command_stands_without_its_environment(self):
        for name, environment in ENVIRONMENTS.items():
            with self.subTest(name):
                said = kept.without_environment(failure(environment))
                self.assertNotIn(VALUE, said)
                self.assertEqual(said, 'The command `(cd / && /kit/none -version)` failed to launch. /kit/none is not an executable file.')

    def test_in_an_event_of_the_engine(self):
        for name, environment in ENVIRONMENTS.items():
            with self.subTest(name):
                line = kept.clean(json.dumps({'kind': 'error', 'message': failure(environment), 'more': [{'x': failure(environment)}], 'number': 3}, separators=(',', ':')) + '\n')
                self.assertNotIn(VALUE, line)
                self.assertIn('/kit/none -version', json.loads(line)['message'])
                self.assertIn('"kind":"error"', line)
                self.assertTrue(line.endswith('\n'))

    def test_over_several_lines(self):
        for name, environment in ENVIRONMENTS.items():
            with self.subTest(name):
                said = ''.join(kept.lines(['before\n', *('error: %s\n' % failure(environment)).splitlines(True), "it doesn't matter\n", 'after\n']))
                self.assertNotIn(VALUE, said)
                self.assertEqual(said, "before\nerror: The command `(cd / && /kit/none -version)` failed to launch. /kit/none is not an executable file.\nit doesn't matter\nafter\n")

    def test_what_is_cut_off_goes_as_a_whole(self):
        for name, environment in ENVIRONMENTS.items():
            whole = failure(environment)
            for end in range(whole.index('env -i') + 6, len(whole)):
                self.assertNotIn(VALUE, kept.without_environment(whole[:end]), (name, whole[:end]))
                self.assertNotIn(VALUE, ''.join(kept.lines(whole[:end].splitlines(True))), (name, whole[:end]))
                event = json.dumps({'message': whole})
                self.assertNotIn(VALUE, kept.clean(event[:event.index('env -i') + 6 + end - whole.index('env -i')]), (name, 'an event', end))

    def test_everything_else_stays_as_it_is(self):
        for line in ('{"kind":"error",  "message":"x"}\n', "warning: it's a word\n", 'NAME=value stays\n', 'env -u X tool\n', 'export A=1\n'):
            self.assertEqual(kept.clean(line), line)
        self.assertEqual(list(kept.lines(["env -i isn't here\n", 'next\n'])), ["isn't here\n", 'next\n'])


class Files(Case):
    def test_a_log_belongs_to_who_builds(self):
        old = self.file('old.log', 'before')
        old.chmod(0o666)
        for path in (old, self.dir / 'new.log'):
            with kept.private(path) as file:
                file.write('now')
            self.assertEqual((path.read_text(), stat.S_IMODE(path.stat().st_mode)), ('now', 0o600))

    def test_a_build_that_fails_and_one_that_is_well(self):
        """All that flb writes and says about a program that ends badly, or well"""
        listen = load('swb/listen.py', 'listen')
        for status in (1, 0):
            with self.subTest(status):
                environment = {'INVENTED_NAME': VALUE, 'PATH': os.environ['PATH']}
                told = {'plain': 'error: %s' % failure({**environment, 'LINES': 'a\n%s' % VALUE}), 'event': json.dumps({'kind': 'error' if status else 'warning', 'message': failure(environment)})}
                program = self.file('program', '#!/usr/bin/env python3\nimport sys\nprint(%r)\nprint(%r)\nsys.exit(%d)\n' % (told['plain'], told['event'], status))
                program.chmod(0o755)
                done = self.run_tool(sys.executable, '-c', 'import sys; sys.path.insert(0, %r); import listen\ntry: listen.run([%r], %r)\nexcept listen.Fail as error: print(error, error.said)' % (
                    str(ROOT / 'swb'), str(program), str(self.dir / 'build.log')), env=environment)
                self.assertNotIn(VALUE, done.stdout + done.stderr)
                self.assertIn('/kit/none -version', done.stderr)
                self.assertNotIn(VALUE, (self.dir / 'build.log').read_text())
                self.assertEqual(stat.S_IMODE((self.dir / 'build.log').stat().st_mode), 0o600)
        self.assertTrue(listen.run)


if __name__ == '__main__':
    unittest.main()
