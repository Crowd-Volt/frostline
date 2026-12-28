"""check.py TOLD_APP: what an app is told while a question of the system stands in front of it, on a phone (build.sh makes the app).

Each start is a new one, its data cleared. Wanted, as on Apple's simulator (iOS 26.5): the app is told that it is active; then the question stands and it is told that
it stops being so; after the answer it has the answer first and is active again about 0.42 s later. With a question already up, an app that starts is not told that it is
active before the question is gone; a UI test that ends the app and launches it again shows that (`frostline relaunch` starts the display anew, and the
question goes with it).

Run it on a machine at rest: the answer comes through Apple's own service, and beside another phone's start it reached the app up to 0.4 s late."""
import argparse
import json
import re
import subprocess
import time

ACTIVE, RESIGN = 'UIApplicationDidBecomeActiveNotification', 'UIApplicationWillResignActiveNotification'
CASES = {'will': ('swiftui', 'will', 'notif'), 'did': ('swiftui', 'did', 'notif'), 'load': ('swiftui', 'load', 'notif'), 'appear': ('swiftui', 'appear', 'notif'),
         'active': ('swiftui', 'active', 'notif'), 'late': ('swiftui', 'late', 'notif'), 'location': ('swiftui', 'did', 'loc'), 'scene': ('scene', 'did', 'notif')}
AGAIN_MS = (300, 900)


def frostline(*args):
    return subprocess.run(['frostline', *args], stdin=subprocess.DEVNULL, capture_output=True, text=True)


def words(device):
    out = frostline('logs', '--native', '--all', '--tail', '4000', '--grep', 'TOLD ', '--device', device, '--json').stdout
    lines = json.loads(out)['lines'] if out.strip() else []
    return [json.loads(m[1]) for m in (re.search(r'TOLD (\{.*"who":"[^"]*"\})', x) for x in lines) if m]


def when(said, what, who=None):
    return [round(w['ms']) for w in said if w['what'] == what and who in (None, w['who'])]


def wrong_in(said):
    """What is not as Apple has it in the words SAID of one start; [] if nothing."""
    asked = [w['ms'] for w in said if w['who'] == 'ask' and w['what'] != 'returned']
    active, resign, answer = when(said, ACTIVE), when(said, RESIGN), [round(w['ms']) for w in said if w['who'] == 'answer' and w.get('status') != 0]
    if not (asked and active and answer):
        return ['asked %s, active %s, answered %s' % (asked, active, answer)]
    wrong = [] if len(resign) == 1 and active[0] < resign[0] < answer[0] else ['active %s, stops being so %s, answered %s' % (active, resign, answer)]
    if len(active) != 2 or not AGAIN_MS[0] <= active[1] - answer[0] <= AGAIN_MS[1]:
        wrong.append('answered %d, active again %s' % (answer[0], active[1:]))
    return wrong


def start(app, device, case):
    style, ask, kind = CASES[case]
    args = [x for a in ('-style', style, '-ask', ask, '-kind', kind) for x in ('--app-arg=' + a,)]
    r = frostline('up', '--app', app, '--clear-state', '--device', device, '--minutes', '5', *args, '--json')
    if r.returncode:
        return ['up ended with %d' % r.returncode]
    for _ in range(20):   # as a person does: when the question is there
        if any(frostline('tap', label, '--device', device, '--json').returncode == 0 for label in ('Allow', 'Allow While Using App')):
            break
        time.sleep(0.5)
    time.sleep(2)
    return wrong_in(words(device))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('app')
    p.add_argument('--device', default='told-probe')
    p.add_argument('--starts', type=int, default=1)
    p.add_argument('--only', help='these cases alone, comma-separated: ' + ', '.join(CASES))
    a = p.parse_args()
    bad = 0
    for case in a.only.split(',') if a.only else CASES:
        for i in range(a.starts):
            wrong = start(a.app, a.device, case)
            bad += bool(wrong)
            print('%s  %s %d%s' % ('WRONG' if wrong else 'ok   ', case, i + 1, ': ' + '; '.join(wrong) if wrong else ''), flush=True)
            frostline('down', '--device', a.device, '--wait')
    raise SystemExit(1 if bad else 0)


if __name__ == '__main__':
    main()
