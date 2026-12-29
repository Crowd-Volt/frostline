"""check.py APP [--device NAME] [--only calendar,health,...]: ServiceProbe (build.sh) on a phone, each answer against iOS's own.

Without a question no service of iOS that an app's question starts may run but the calendar's and Health's, which start early because the app declares them; then with the questions, and each line must be what iOS answers on a phone where
nobody is signed in. Without the services every line but appleid's is another one. The same questions once more AGAIN_S later: by then the
services have ended, as the log says, and each has to come back for the next message with what was saved before. In two starts, because some of
them ask each other for as long as others are there.
Then `steps`: Health's permission sheet is answered by taps and a count is saved. What the app saved must be there after a down and a new up.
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
AGAIN_S = 130   # a service ends 30 s after its last transaction; one that another one asks meanwhile later
FIRST = ('calendar', 'reminders', 'health', 'enclave', 'accounts', 'products', 'games')
# Who has to have ended before the second question. Not there: healthd, which stays for five minutes in an app that declares Health, and longer in
# one with a workout.
ENDED = {'calendar': 'calaccessd', 'reminders': 'remindd', 'accounts': 'accountsd', 'products': 'storekitd', 'games': 'gamed', 'enclave': 'ctkd',
         'dial': 'callservicesd', 'appleid': 'akd', 'passkey': 'authenticationservicesagent', 'devicecheck': 'devicecheckd', 'screentime': 'screentimeagent', 'tv': 'videosubscriptionsd'}
# What the calendar's service asks at its own start: Spotlight (and with it the photo library) and the widgets. It starts early for this app, which
# declares the calendar (runtime/linux-ui-observer/early_calendar.h).
CALENDAR = {'com.apple.' + n for n in ('calaccessd', 'spotlight.IndexAgent', 'corespotlight.receiver.photos', 'chronoservices', 'sessionservices',
                                       'nano.nanoregistry.paireddeviceregistry', 'extensionkitservice')}
# And Health's, which starts with the first picture (early_services.h): whether somebody is signed in, the hours of sleep, and the Bluetooth of a
# heart rate strap.
HEALTH = {'com.apple.' + n for n in ('healthd.server', 'accountsd.accountmanager', 'sleepd.sleepserver', 'server.bluetooth.le.att.xpc')}


def frostline(*args):
    return subprocess.run(['frostline', *args], capture_output=True, text=True, timeout=600)


def up(app, device, *more, clear=True):
    done = frostline('up', app, '--device', device, '--json', *(['--clear-state'] if clear else []), '--auto-allow-alerts', *more)
    try:
        if json.loads(done.stdout.strip().splitlines()[-1])['ok']:
            return
    except (IndexError, KeyError, ValueError):
        pass
    print('ServiceProbe did not come up: ' + (done.stdout + done.stderr)[-400:], file=sys.stderr)
    sys.exit(2)


def native(device, words):
    return frostline('logs', '--native', '--all', '--tail', '20000', '--grep', words, '--device', device).stdout


def answers(device, names, seconds):
    got = {}
    for _ in range(seconds // 2):
        got = dict(re.findall(r'SVC ([\w@]+) ([^"\n]*) \(\d+ ms\)', native(device, '^SVC ')))
        if set(names) <= set(got):
            break
        time.sleep(2)
    return got


def still(app, device, want):
    """What the app saved is there in a new start of the phone."""
    up(app, device, '--app-arg=--ask', '--app-arg=' + ','.join(want), clear=False)
    got, wrong = answers(device, want, 60), 0
    for name, answer in want.items():
        wrong += got.get(name) != answer
        print('%s  after a down and a new up, %s: %s' % ('ok   ' if got.get(name) == answer else 'WRONG', name, got.get(name, 'no answer')))
    frostline('down', '--device', device, '--wait')
    return wrong


def twice(app, device, want):
    """These questions, and all of them again AGAIN_S later. -> how many answers are wrong, or came from a service that had not ended"""
    late, wrong = '@%d' % AGAIN_S, 0
    saved = ['left@%d' % (AGAIN_S + 15)] if {'calendar', 'reminders'} <= set(want) else []
    rounds = {**{name: name for name in want}, **{name + late: name for name in want}}
    up(app, device, '--app-arg=--ask', '--app-arg=' + ','.join([*rounds, *saved]))
    got = answers(device, [*rounds, *saved], AGAIN_S + 90)
    ended = set(re.findall(r'job-idle tag=(\w+)', native(device, 'SVC-ASK|job-idle tag=').split(late)[0]))
    for asked, name in rounds.items():
        who = ENDED.get(name) if asked != name else None
        right = re.fullmatch(want[name], got.get(asked, '')) is not None and (not who or who in ended)
        wrong += not right
        print('%s  %s: %s%s' % ('ok   ' if right else 'WRONG', asked, got.get(asked, 'no answer'), ', %s had %sended' % (who, '' if who in ended else 'not ') if who else ''))
    for asked in saved:
        wrong += got.get(asked) != 'events 2, reminders 2'
        print('%s  what both rounds saved: %s' % ('ok   ' if got.get(asked) == 'events 2, reminders 2' else 'WRONG', got.get(asked, 'no answer')))
    frostline('down', '--device', device, '--wait')
    return wrong + (still(app, device, {'left': 'events 2, reminders 2'}) if saved else 0)


def steps(app, device):
    """A fitness app's way: Health's own sheet, answered as a person does, then a count saved and its sum read back."""
    up(app, device, '--app-arg=--ask', '--app-arg=steps,walked@%d' % AGAIN_S)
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
    late = 'walked@%d' % AGAIN_S
    again = answers(device, [late], AGAIN_S + 60).get(late, 'no answer')
    print('%s  %d s later, %s' % ('ok   ' if again == 'sum 42, no error' else 'WRONG', AGAIN_S, again))
    frostline('down', '--device', device, '--wait')
    return (not right) + (again != 'sum 42, no error') + still(app, device, {'walked': 'sum 42, no error'})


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
    # not of that list: tccd comes for the usage descriptions in the app's Info.plist, the icon service and LaunchServices for an app they see for the first time,
    # and the network's state (configd_sim), which every phone starts with its first picture: a message can be there a moment before
    names = set(re.findall(r'linux-display job-demand(?:-message)? name=([\w.]+)', native(a.device, 'job-demand')))
    started = sorted(n for n in names if not re.fullmatch(r'com\.apple\.(tccd|iconservices|lsd\..*|SystemConfiguration\..*_sim)', n))
    right = 'com.apple.calaccessd' in started and set(started) <= CALENDAR | HEALTH
    print('%s  asks nothing, declares the calendar and Health: started %s' % ('ok   ' if right else 'WRONG', ' '.join(started) or 'none of them'))
    wrong += not right
    frostline('down', '--device', a.device, '--wait')
    for part in ([n for n in want if n in FIRST], [n for n in want if n not in FIRST]):
        wrong += twice(a.app, a.device, {n: want[n] for n in part}) if part else 0
    if not a.only or 'steps' in a.only.split(','):
        wrong += steps(a.app, a.device)
    return 1 if wrong else 0


if __name__ == '__main__':
    sys.exit(main())
