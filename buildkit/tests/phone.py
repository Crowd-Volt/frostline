"""A kit whose Frostline is a stand-in: it "runs" a program here, a piece of Python in place of one of ours for iOS."""
import json
import os
import sys

import support

FROSTLINE = r'''
words = sys.argv[1:]
with open(LOG, 'a') as log:
    log.write(json.dumps(words) + '\n')
if words[2:5] == ['device', 'spawn', '--check']:
    sys.exit(0 if os.path.exists(LOG + '.up') else 125)
if words[2] == 'up':
    if os.path.exists(LOG + '.broken'):
        print(json.dumps({'ok': False, 'message': 'no runtime is installed', 'next': 'frostline setup'})); sys.exit(3)
    open(LOG + '.up', 'w').close(); sys.exit(0)
work, back, run = words[words.index('--same-path') + 1], words[words.index('--evidence-dir') + 1], words[words.index('--') + 1:]
assert '--same-path-rw' in words and run[0].startswith(work)
done = subprocess.run([sys.executable, *run])
shutil.copytree(work + '/out', back + '/same-path/0/out')
sys.exit(done.returncode)
'''


class OnPhone(support.Case):
    """A kit with a stand-in phone. The tools run as the engine runs them."""
    PROGRAMS = {}

    def setUp(self):
        super().setUp()
        self.tools, self.log = self.kit(), self.dir / 'frostline.log'
        for name, text in self.PROGRAMS.items():
            self.file(self.tools / 'on-phone' / name, text)
        self.stand_in(self.dir / 'bin/frostline', 'import os, shutil, subprocess\nLOG = %r\n' % str(self.log) + FROSTLINE)
        self.env = {'FROSTLINE': str(self.dir / 'bin/frostline'), 'FL_ON_PHONE': str(self.dir / 'kept')}

    def tool(self, name, *words, code=0):
        done = support.subprocess.run([sys.executable, '-I', '-B', self.tools / 'swb/bin' / name, *words], env={**os.environ, **self.env}, capture_output=True, text=True)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done

    def asked(self):
        """What Frostline was asked to do, without the questions whether a phone is up"""
        lines = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return ['up' if 'up' in words[2:3] else 'run' for words in lines if '--check' not in words]
