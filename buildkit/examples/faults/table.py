#!/usr/bin/env python3
"""Which phone catches which fault? Every app of this project has one fault in the configuration Release and none in Mended.

  table.py build OUT [--app NAME]...                each app in both configurations, for a real iPhone (OUT/iphone) and for the simulator (OUT/simulator); needs flb
  table.py run OUT [--app NAME]... [--phone real|simulated]... [--runs 3] [--at-once 1] [--device faults]
                                                    starts each of them on the phone, presses "Try" and writes what came of it into OUT/runs.jsonl; needs frostline
  table.py show OUT                                 the table

A fault counts as caught on a phone when the mended app works there in every run and the faulty one in none. When the mended app does not work there either, the phone has no
answer: something else is missing. When the runs of one app differ, the table says so."""
import argparse
import collections
import concurrent.futures
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
KINDS = ('Release', 'Mended')
PHONES = {'real': ('iphone', '.ipa', ['--real']), 'simulated': ('simulator', '.app', [])}


def names(wanted):
    there = sorted(one.name for one in (HERE / 'Apps').iterdir())
    unknown = [one for one in wanted if one not in there]
    if unknown:
        sys.exit('no such app: %s. These are there: %s' % (', '.join(unknown), ', '.join(there)))
    return wanted or there


def fault(name):
    return (HERE / 'Config' / (name + '.xcconfig')).read_text().split('\n')[0].partition('The fault: ')[2]


def build(options):
    failed = 0
    for name in names(options.names):
        for kind in KINDS:
            words, out = ['--target', name, '--config', kind], [options.out / folder / kind for folder in ('iphone', 'simulator')]
            for each in out:
                each.mkdir(parents=True, exist_ok=True)
            done = subprocess.run(['flb', 'ipa', str(HERE), *words, '--out', str(out[0])], capture_output=True, text=True)
            print('%s %s, iPhone: %s' % (name, kind, 'built' if not done.returncode else done.stderr.strip()[-600:]), flush=True)
            for line in done.stderr.split('\n'):
                if 'warning: ' in line and name in line or 'Frameworks/' in line:
                    print('  ' + line)
            failed += done.returncode != 0
            done = subprocess.run(['flb', 'build', str(HERE), *words], capture_output=True, text=True)
            print('%s %s, simulator: %s' % (name, kind, 'built' if not done.returncode else done.stderr.strip()[-600:]), flush=True)
            failed += done.returncode != 0
            if not done.returncode:
                shutil.rmtree(out[1] / (name + '.app'), ignore_errors=True)
                shutil.copytree(done.stdout.strip().split('\n')[-1], out[1] / (name + '.app'), symlinks=True)
    return failed


class Phone:
    def __init__(self, name):
        self.name = name

    def __call__(self, *words, limit=120):
        """(exit status, all that it said)"""
        try:
            done = subprocess.run(['frostline', '--device', self.name, *words], capture_output=True, text=True, timeout=limit)
            return done.returncode, done.stdout + done.stderr
        except subprocess.TimeoutExpired as late:
            return None, 'no answer after %d s: %s' % (limit, (late.stdout or b'').decode(errors='replace')[-300:])


def message(said):
    """The sentence in an answer of frostline's, or the end of it"""
    found = re.search(r'"message": ?("(?:[^"\\]|\\.)*")', said)
    return json.loads(found.group(1)) if found else ' '.join(said.split())[-300:]


def result(phone, wait):
    """What the app says came of it: (its words, how often the button was pressed more). None when it says nothing within WAIT seconds. A press that did not reach the app is
    not the app's fault: while the text still says that nothing was tried, the button is pressed again, and the row says how often"""
    end, again = time.monotonic() + wait, 0
    while True:
        for words, form, place in ((('look', '--json', '--all-labels'), r'Result: ((?:[^"\\]|\\.)*)"', 'screen'), (('logs', '--native', '--tail', '400'), r'fault: ([^\n"]*)', 'log')):
            _, said = phone(*words)
            found = [one.strip() for one in re.findall(form, said) if one.strip() not in ('', 'not tried', 'trying')]
            if found:
                return json.loads('"%s"' % found[-1]) if place == 'screen' else found[-1], again
            if place == 'screen' and 'Result: not tried"' in said and time.monotonic() > end - wait + 6 * (again + 1):
                phone('tap', 'Try', '--json')
                again += 1
        if time.monotonic() > end:
            return None, again


def one_run(job):
    out, name, kind, on, number, device = job
    folder, ending, more = PHONES[on]
    phone, app, began = Phone(device), out / folder / kind / (name + ending), time.monotonic()
    evidence = out / 'evidence' / on / ('%s-%s-%d' % (name, kind, number))
    evidence.mkdir(parents=True, exist_ok=True)
    again, starts, said = 0, 0, ''
    while not starts or starts < 3 and 'its Home Screen did not come' in said:             # then the phone itself did not start, which says nothing about the app
        code, said = phone('up', str(app), *more, '--clear-state', '--json', limit=400)
        starts += 1
    (evidence / 'up.txt').write_text(said)
    if code:
        came, words = 'no start', message(said)
    else:
        code, said = phone('tap', 'Try', '--wait', '10', '--json')
        (evidence / 'tap.txt').write_text(said)
        tapped = message(said) if code else ''
        words, again = result(phone, 40)
        if words:
            came = 'works' if words == 'works' else 'refused'
        else:
            _, still = phone('look', '--json', '--all-labels')
            came = 'silent' if 'Result: ' in still else 'ended'
            words = tapped or message(still)
    for file, words_ in (('look.txt', ('look', '--json', '--all-labels')), ('picture.txt', ('look', '--out', str(evidence / 'screen.png'))), ('log.txt', ('logs', '--native', '--tail', '60')), ('autopsy.txt', ('autopsy', '--json'))):
        (evidence / file).write_text(phone(*words_)[1])
    phone('down', '--wait', limit=250)
    return {'app': name, 'kind': kind, 'phone': on, 'run': number, 'came': came, 'words': words, 'pressed_again': again, 'started_again': starts - 1, 'seconds': round(time.monotonic() - began, 1), 'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}


def run(options):
    out = options.out.resolve()
    # both configurations of an app have one name, and Frostline keeps apps by their names, so the two never run side by side
    jobs = [(out, name, kind, on, number) for on in options.phone or list(PHONES) for number in range(1, options.runs + 1) for kind in KINDS for name in names(options.names)]
    seats = list(range(1, options.at_once + 1))

    def seated(job):
        seat = seats.pop()                              # no more jobs run at once than there are seats
        try:
            return one_run((*job, '%s-%d' % (options.device, seat)))
        finally:
            seats.append(seat)
    with concurrent.futures.ThreadPoolExecutor(options.at_once) as pool, open(out / 'runs.jsonl', 'a') as record:
        for done in concurrent.futures.as_completed([pool.submit(seated, job) for job in jobs]):
            row = done.result()
            record.write(json.dumps(row) + '\n')
            record.flush()
            print('%(app)s %(kind)s on the %(phone)s phone, run %(run)d: %(came)s (%(words)s)%(more)s, %(seconds).0f s' % {**row, 'more': ''.join(', %s %d times more' % (word, row[word + '_again']) for word in ('started', 'pressed') if row[word + '_again'])}, flush=True)
    return 0


def verdict(faulty, mended):
    if not faulty or not mended:
        return 'not run'
    if any(row['came'] != 'works' for row in mended):
        return 'no answer: ' + ('the mended app does not work there either' if all(row['came'] != 'works' for row in mended) else 'the mended app works in %d of %d runs' % (
            sum(row['came'] == 'works' for row in mended), len(mended)))
    bad = [row for row in faulty if row['came'] != 'works']
    if not bad:
        return 'no'
    return 'yes' if len(bad) == len(faulty) else 'in %d of %d runs' % (len(bad), len(faulty))


def show(options):
    rows, said = collections.defaultdict(dict), []
    for line in (options.out / 'runs.jsonl').read_text().splitlines():
        row = json.loads(line)
        rows[row['app'], row['phone'], row['kind']][row['run']] = row               # a run that was done again counts with its last answer
    phones = [one for one in PHONES if any(key[1] == one for key in rows)]
    print('| App | Its fault | %s |' % ' | '.join('Caught on the %s phone' % one for one in phones))
    print('|---|---|%s' % ('---|' * len(phones)))
    for name in names([]):
        cells = []
        for on in phones:
            faulty, mended = (list(rows[name, on, kind].values()) for kind in KINDS)
            cells.append(verdict(faulty, mended))
            for words in dict.fromkeys('%s: %s' % (row['came'], row['words']) for row in faulty):
                said.append('- %s, %s phone: %s' % (name, on, words))
            for words in dict.fromkeys('%s: %s' % (row['came'], row['words']) for row in mended if row['came'] != 'works'):
                said.append('- %s mended, %s phone: %s' % (name, on, words))
        print('| %s | %s | %s |' % (name, fault(name), ' | '.join(cells)))
    print('\nWhat was said:\n\n' + '\n'.join(said))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True, metavar='COMMAND')
    for call in (build, run, show):
        one = commands.add_parser(call.__name__)
        one.add_argument('out', type=Path)
        one.set_defaults(call=call)
        if call is not show:
            one.add_argument('--app', dest='names', action='append', default=[], metavar='NAME', help='this app alone')
        if call is run:
            one.add_argument('--phone', action='append', choices=list(PHONES))
            one.add_argument('--runs', type=int, default=3)
            one.add_argument('--at-once', type=int, default=1, help='so many phones side by side')
            one.add_argument('--device', default='faults', help='what the phones are called, with a number behind it')
    options = parser.parse_args()
    return options.call(options)


if __name__ == '__main__':
    sys.exit(main())
