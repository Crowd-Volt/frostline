#!/usr/bin/env python3
"""release_proof.py: the proof receipt of a release, PROOF-RECEIPT.json beside SHA256SUMS in the assets folder.

  release_proof.py --commit SHA --assets DIR --rows ROWS.json

It runs no check. The checks of a release run on several machines (an empty one, one with little room, one in use), each by
its own script. This tool puts their results into one receipt, and refuses unless every check of the table below ran, passed,
and ran on exactly these files. ROWS.json is a list with one object for each check:

  {"name": a name of CHECKS, "command": [argv...], "rc": 0, "ok": true,
   "sums_sha256": the sha256 of the SHA256SUMS of the files the check ran on,
   "log_sha256": the sha256 of its log, which stays with the people who ran it}

A row that ran on other files (an earlier build, a kit packed by hand) has another sums_sha256 and is refused.

CHECKS, the table (canon/ci/RELEASE.md, "What a release has to pass"):
  first-install         the install line on an empty machine
  update-little-room    an update from the last release on a machine with too little room: it says so and changes nothing
  update-much-room      an update from the last release on a machine with room
  update-while-in-use   the same while somebody starts a device
  rollback              back to the last release after the update
  settings              `frostline up settings`, a tap, `frostline down`
  react-native          a React Native app starts and answers taps
  https-page            a web page over HTTPS, in many starts
  xctest                a logic, a hosted and a UI test through `frostline test xctest`; each basic call of XCUITest
  prebuilt-fit          every prebuilt part of the kit fits the sources beside it

The receipt (release_checks.receipt_refusal reads it):
  {"format": "frostline-release-proof/2", "about": who speaks here, the sentence ABOUT, "commit": SHA,
   "sums_sha256": the sha256 of DIR/SHA256SUMS, "time": "YYYY-MM-DDTHH:MM:SSZ" (UTC, when it was written),
   "checks": the rows in the table's order, "result": "pass"}

It is uploaded with the draft and published with the release, so a command in it names no machine, person or home folder.
SHA256SUMS does not list it (it names SHA256SUMS's digest), and the signature does not cover it."""
import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

FORMAT = 'frostline-release-proof/2'
HOLDS = ('format', 'about', 'commit', 'sums_sha256', 'time', 'checks', 'result')
ABOUT = ('Written by the people who made this release. No tool ran these checks again, and the signature does not cover this '
         'file.')
CHECKS = ('first-install', 'update-little-room', 'update-much-room', 'update-while-in-use', 'rollback', 'settings',
          'react-native', 'https-page', 'xctest', 'prebuilt-fit')
FIELDS = ('name', 'command', 'rc', 'ok', 'sums_sha256', 'log_sha256')
RECEIPT = 'PROOF-RECEIPT.json'


def rows_refusal(rows: object, sums_sha256: str) -> str | None:
    """why ROWS are not every check, passed, on the files whose SHA256SUMS has the digest SUMS_SHA256; None when they are"""
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        return 'the rows are not a list of objects'
    names = [r.get('name') for r in rows]
    missing, more = [n for n in CHECKS if n not in names], sorted({str(n) for n in names if n not in CHECKS or names.count(n) > 1})
    if missing or more:
        return 'the rows are not one for each check (missing: %s; unknown or twice: %s)' % (', '.join(missing) or '-', ', '.join(more) or '-')
    for r in rows:
        if set(r) != set(FIELDS):
            return '%s does not hold exactly %s' % (r['name'], ', '.join(FIELDS))
        if not isinstance(r['command'], list) or not r['command'] or not all(isinstance(a, str) for a in r['command']):
            return '%s names no command' % r['name']
        if r['sums_sha256'] != sums_sha256:
            return '%s ran on other files (SHA256SUMS %s, not %s)' % (r['name'], str(r['sums_sha256'])[:16], sums_sha256[:16])
        if not isinstance(r['log_sha256'], str) or not re.fullmatch('[0-9a-f]{64}', r['log_sha256']):
            return '%s names no log (log_sha256)' % r['name']
        if type(r['rc']) is not int or r['rc'] != 0 or r['ok'] is not True:
            return '%s did not pass (rc %s, ok %s)' % (r['name'], r['rc'], r['ok'])
    return None


def receipt(commit: str, sums_sha256: str, rows: list[dict], when: float | None = None) -> bytes:
    """the receipt of ROWS, which rows_refusal passed, for COMMIT's SHA256SUMS"""
    body = {'format': FORMAT, 'about': ABOUT, 'commit': commit, 'sums_sha256': sums_sha256,
            'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(when)),
            'checks': sorted(rows, key=lambda r: CHECKS.index(r['name'])), 'result': 'pass'}
    return (json.dumps(body, indent=1, sort_keys=True) + '\n').encode()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('--commit', required=True)
    ap.add_argument('--assets', required=True, type=Path)
    ap.add_argument('--rows', required=True, type=Path)
    a = ap.parse_args(argv)
    try:
        sums = hashlib.sha256((a.assets / 'SHA256SUMS').read_bytes()).hexdigest()
        rows = json.loads(a.rows.read_text())
    except (OSError, ValueError) as e:
        print('RELEASE-PROOF REFUSE: %s' % e)
        return 1
    why = rows_refusal(rows, sums) or (None if re.fullmatch('[0-9a-f]{40}', a.commit) else 'give the full commit id: %s' % a.commit)
    if why:
        print('RELEASE-PROOF REFUSE: %s; no receipt is written' % why)
        return 1
    (a.assets / RECEIPT).write_bytes(receipt(a.commit, sums, rows))
    print('RELEASE-PROOF WROTE %s: %d checks passed on SHA256SUMS %s' % (a.assets / RECEIPT, len(rows), sums))
    return 0


if __name__ == '__main__':
    sys.exit(main())
