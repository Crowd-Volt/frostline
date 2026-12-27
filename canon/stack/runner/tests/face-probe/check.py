"""check.py FaceProbe.app [--device NAME]: Face ID on a phone, as an app meets it (build.sh): each answer the app gets against iOS's own, in the
order a person lives it. A new phone first, where the app asks nothing and iOS's sheet program does not run; then nobody enrolled, enrolled, the
right face, the wrong one, Cancel, another try, the home screen, the app that takes its question back, a relaunch, and nobody again.
The keychain is not judged: an iOS for the simulator gives an item with a biometry rule without a face. Exit 0 when all are right, 1 when one is
not, 2 when the app did not come up."""
import argparse
import json
import re
import subprocess
import sys
import time

LA = r'0 error com\.apple\.LocalAuthentication '
NOBODY, SOMEBODY = r'kind 2, face ' + LA + '-7, owner 1 no error', r'kind 2, face 1 no error, owner 1 no error'


def frostline(*args):
    done = subprocess.run(['frostline', *args, '--json'], capture_output=True, text=True, timeout=600)
    try:
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return {'ok': False, 'message': (done.stdout + done.stderr)[-300:]}


class Phone:
    def __init__(self, app, name):
        self.app, self.name, self.heard, self.wrong = app, name, 0, 0

    def do(self, *words):
        return frostline(*words, '--device', self.name)

    def up(self, *more):
        self.do('down', '--wait')
        done = self.do('up', self.app, *more)
        if not done['ok']:
            print('the app did not come up: %s' % done.get('message'), file=sys.stderr)
            sys.exit(2)
        self.heard = 0

    def said(self, question):
        """the app's next answer: its line on standard error"""
        for _ in range(40):
            lines = self.do('logs', '--native', '--all', '--tail', '40000', '--grep', '^FACE ').get('lines', [])
            if len(lines) > self.heard:
                line, self.heard = lines[self.heard], self.heard + 1
                return re.sub(r'^FACE %s | \(\d+ ms\)$' % question, '', line)
            time.sleep(0.25)
        return 'no answer'

    def judge(self, what, right, got):
        self.wrong += not right
        print('%s  %s: %s' % ('ok   ' if right else 'WRONG', what, got))

    def answer(self, what, question, want):
        got = self.said(question)
        self.judge(what, re.fullmatch(want, got), got)

    def face(self, word, want=True):
        done = self.do('device', 'face-id', word)
        self.judge('face-id ' + word, done['ok'] == want, done.get('message') or 'enrolled %(enrolled)s, asking %(asking)s' % done)

    def sheet(self, *labels):
        """iOS's sheet is up and shows these"""
        seen = {}
        for _ in range(40):
            seen = self.do('look')
            shown = ' '.join(row['label'] for row in seen.get('labels', []))
            if seen.get('system_sheet') and 'device face-id match' in seen.get('next', '') and all(x in shown for x in labels):
                break
            time.sleep(0.25)
        else:
            shown = 'not there'
        self.judge('the sheet with ' + ', '.join(labels), shown != 'not there', '%s; %s' % (seen.get('system_sheet'), seen.get('next')))

    def tap(self, label):
        self.do('tap', label)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('app')
    p.add_argument('--device', default='faceprobe')
    a = p.parse_args()
    phone = Phone(a.app, a.device)
    phone.up('--clear-state')
    time.sleep(5)
    ran = phone.do('logs', '--native', '--all', '--tail', '40000', '--grep', 'frostline-system-sheet|frostline-face').get('lines', [])
    phone.judge('an app that asks nothing', not ran, '%d lines of the sheet' % len(ran))
    phone.tap('Can it?')
    phone.answer('nobody enrolled', 'can', NOBODY)
    phone.tap('Unlock')
    phone.answer('asked with nobody enrolled', 'unlock', LA + '-7')
    phone.face('match', want=False)
    phone.face('enroll')
    phone.tap('Can it?')
    phone.answer('enrolled', 'can', SOMEBODY)
    phone.tap('Unlock')
    phone.sheet('Face ID')
    phone.face('match')
    phone.answer('the right face', 'unlock', '1 no error')
    phone.tap('Unlock')
    phone.face('no-match')
    phone.sheet('Face Not Recognized', 'Try Face ID Again', 'Cancel')
    phone.tap('Cancel')
    phone.answer('another face, then Cancel', 'unlock', LA + '-2')
    phone.tap('Unlock')
    phone.face('no-match')
    phone.sheet('Face Not Recognized')
    phone.tap('Try Face ID Again')
    phone.face('match')
    phone.answer('another face, then the right one', 'unlock', '1 no error')
    phone.tap('Unlock')
    phone.sheet('Face ID')
    phone.do('device', 'home')
    phone.answer('the app goes behind the home screen', 'unlock', LA + '-4')
    phone.face('match', want=False)
    phone.do('device', 'foreground')
    phone.up('--app-arg=--ask', '--app-arg=can,unlock@1,stop@4')
    phone.answer('still enrolled after a new start', 'can', SOMEBODY)
    phone.answer('the app took it back', 'unlock', LA + '-9')
    phone.face('unenroll')
    phone.tap('Can it?')
    phone.answer('nobody again', 'can', NOBODY)
    phone.do('down')
    return 1 if phone.wrong else 0


if __name__ == '__main__':
    sys.exit(main())
