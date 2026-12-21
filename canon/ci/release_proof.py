#!/usr/bin/env python3
"""release_proof.py: the proof receipt of a release kit, PROOF-RECEIPT.json beside SHA256SUMS in the assets folder.

  release_proof.py --commit SHA --assets DIR

NOT YET A RUNNER: it refuses and writes nothing. A receipt is only worth what the checks behind it proved, and the steps
below have not been scripted and measured on the box yet, so no receipt can exist and no release can be uploaded or signed
(release_cut.py --go and the release-sign workflow both require one). canon/ci/RELEASE.md lists it as blocking.

What the runner will do, in the capped device slice, against the kit in DIR: install it (`install-X.Y.Z.sh --yes`), run
`frostline up settings`, a tap, and `frostline down`, each recorded as it ran. The receipt it writes (receipt() below
builds it; release_checks.receipt_refusal reads it):

  {"format": "frostline-release-proof/1",
   "commit": SHA, "sums_sha256": the sha256 of DIR/SHA256SUMS,
   "time": "YYYY-MM-DDTHH:MM:SSZ" (UTC, when the last check ended),
   "checks": [{"name": "install" | "up-settings" | "tap" | "down", "command": [argv...], "rc": int, "ok": bool}, ...]
             (one of each, in that order),
   "result": "pass" only when every check is rc 0 and ok}

The receipt is uploaded with the draft and published with the release. SHA256SUMS does not list it (it names
SHA256SUMS's digest), and the signature does not cover it."""
import argparse
import json
import sys
import time
from pathlib import Path

FORMAT = 'frostline-release-proof/1'
CHECKS = ('install', 'up-settings', 'tap', 'down')


def receipt(commit: str, sums_sha256: str, checks: list[dict], when: float | None = None) -> bytes:
    """the receipt of CHECKS (one per CHECKS name, in order: name, command, rc, ok) run against COMMIT's SHA256SUMS"""
    passed = [c.get('name') for c in checks] == list(CHECKS) and all(c.get('rc') == 0 and c.get('ok') is True for c in checks)
    body = {'format': FORMAT, 'commit': commit, 'sums_sha256': sums_sha256,
            'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(when)), 'checks': checks,
            'result': 'pass' if passed else 'fail'}
    return (json.dumps(body, indent=1, sort_keys=True) + '\n').encode()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('--commit', required=True)
    ap.add_argument('--assets', required=True, type=Path)
    ap.parse_args(argv)
    print('RELEASE-PROOF REFUSE: the proof runner is not written yet (install, up settings, tap, down in the device slice); '
          'no receipt is written, so no release can be uploaded or signed (canon/ci/RELEASE.md)')
    return 1


if __name__ == '__main__':
    sys.exit(main())
