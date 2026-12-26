"""check.py APP [--device NAME] [--only calendar,health,...]: ServiceProbe (build.sh) on a phone, each answer against iOS's own.

Starts the app three times. Without a question none of launch.py's APP_SERVICE_JOBS may run; then with the questions, and each line must be what
iOS answers on a phone where nobody is signed in. Without the services every line but appleid's is another one.
Last `steps`: Health's permission sheet is answered by taps and a count is saved.
The answers of the App Store (products) are judged only with --internet. Exit 0 when all are right, 1 when one is not, 2 when the app did not come up."""
import argparse
import json
import re
import subprocess
import sys
import time

AUTH = 'error com.apple.AuthenticationServices.AuthorizationError '
WANT = {
    'calendar': r'status \d, saved 1, read back 1, no error',
    'reminders': r'saved 1, read back 1, no error',
    'health': r'request status 1, no error',
    'workout': r'runs',
    'dial': r'going out: no error',
    'enclave': r'available 1, key made, signature right 1, the private key leaves the enclave 0',
    'accounts': r'account type 1',
    'appleid': r'state 2, ' + AUTH + '1000',
    'passkey': AUTH + '1004',
    'devicecheck': r'token 0, error com\.apple\.devicecheck\.error 1',
    'games': r'0 leaderboards, error GKErrorDomain 6',
    'screentime': r'0 addresses, no error',
    'tv': r'error NSCocoaErrorDomain 4097',
}
INTERNET = {'products': r'0 products, 1 unknown, may pay 1'}


def frostline(*args):
    return subprocess.run(['frostline', *args], capture_output=True, text=True, timeout=600)


def up(app, device, *more):
    done = frostline('up', app, '--device', device, '--json', '--clear-state', '--auto-allow-alerts', *more)
    try:
        if json.loads(done.stdout.strip().splitlines()[-1])['ok']:
            return
    except (IndexError, KeyError, ValueError):
        pass
    print('ServiceProbe did not come up: ' + (done.stdout + done.stderr)[-400:], file=sys.stderr)
    sys.exit(2)


def native(device, words):
    return frostline('logs', '--native', '--all', '--tail', '20000', '--grep', words, '--device', device).stdout


def steps(app, device):
    """A fitness app's way: Health's own sheet, answered as a person does, then a count saved and its sum read back."""
    up(app, device, '--app-arg=--ask', '--app-arg=steps')
    said = {}
    for label in ('Turn On All', 'Allow'):
        for _ in range(15):
            if frostline('tap', label, '--device', device, '--json').returncode == 0:
                break
            time.sleep(1)
    for _ in range(15):
        said = dict(re.findall(r'SVC (steps) ([^"\n]*) \(\d+ ms\)', native(device, '^SVC ')))
        if said:
            break
        time.sleep(1)
    right = said.get('steps') == 'saved 1 no error, sum read back 42 no error'
    print('%s  steps: %s' % ('ok   ' if right else 'WRONG', said.get('steps', 'no answer')))
    frostline('down', '--device', device, '--wait')
    return right


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('app')
    p.add_argument('--device', default='service-probe')
    p.add_argument('--only', help='these questions alone, comma-separated')
    p.add_argument('--internet', action='store_true', help='judge what the App Store answers too')
    a = p.parse_args()
    want = dict(WANT, **(INTERNET if a.internet else {}))
    if a.only:
        want = {k: want[k] for k in a.only.split(',') if k != 'steps'}
    wrong = 0
    up(a.app, a.device)
    time.sleep(5)
    # not of that list: tccd comes for the usage descriptions in the app's Info.plist, the icon service and LaunchServices for an app they see for the first time
    names = set(re.findall(r'linux-display job-demand name=([\w.]+)', native(a.device, 'job-demand name=')))
    started = sorted(n for n in names if not re.fullmatch(r'com\.apple\.(tccd|iconservices|lsd\..*)', n))
    print('%s  asks nothing: started %s' % ('ok   ' if not started else 'WRONG', ' '.join(started) or 'none of them'))
    wrong += bool(started)
    frostline('down', '--device', a.device, '--wait')
    up(a.app, a.device, '--app-arg=--ask', '--app-arg=' + ','.join(want))
    got = {}
    for _ in range(30):
        got = dict(re.findall(r'SVC (\w+) ([^"\n]*) \(\d+ ms\)', native(a.device, '^SVC ')))
        if set(want) <= set(got):
            break
        time.sleep(2)
    for name, answer in want.items():
        right = re.fullmatch(answer, got.get(name, '')) is not None
        wrong += not right
        print('%s  %s: %s' % ('ok   ' if right else 'WRONG', name, got.get(name, 'no answer')))
    frostline('down', '--device', a.device, '--wait')
    if not a.only or 'steps' in a.only.split(','):
        wrong += not steps(a.app, a.device)
    return 1 if wrong else 0


if __name__ == '__main__':
    sys.exit(main())
