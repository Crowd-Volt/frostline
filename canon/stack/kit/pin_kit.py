#!/usr/bin/env python3
"""Pin a release installer to its kit: write the kit archive's name and sha256 into install.sh's two empty pin lines.

  pin_kit.py INSTALLER KIT_ARCHIVE

The canary build runs it on install-<release>.sh before it writes SHA256SUMS, so the signed SHA256SUMS vouches for the
installer and the installer for the kit: install.sh then installs only that kit (pinned_kit) and never picks another one
beside it. It refuses an installer whose pin lines are not exactly the two empty ones (already pinned, or not install.sh).
`read_pin` is the one reader of a pinned installer (canon/ci/release.py checks it against the kit it publishes)."""
import hashlib
import re
import sys
from pathlib import Path

EMPTY = ('KIT_PIN_NAME=""\n', 'KIT_PIN_SHA256=""\n')
NAME = re.compile(r'frostline-kit-[A-Za-z0-9._-]+\.tar(?:\.zst)?')


def read_pin(text):
    """-> (name, sha256) of a pinned installer's text, or None when its pin lines are not one pinned pair"""
    name = re.findall(r'^KIT_PIN_NAME="(%s)"$' % NAME.pattern, text, re.M)
    sha = re.findall(r'^KIT_PIN_SHA256="([0-9a-f]{64})"$', text, re.M)
    return (name[0], sha[0]) if len(name) == len(sha) == 1 else None


def pinned(text, name, digest):
    """TEXT, an install.sh with its two empty pin lines, pinned to the kit archive NAME with the sha256 DIGEST"""
    if any(text.count(line) != 1 for line in EMPTY):
        raise ValueError('it has no empty kit pin lines (already pinned, or not install.sh)')
    if not NAME.fullmatch(name):
        raise ValueError(f'{name} is not a kit archive name')
    return text.replace(EMPTY[0], f'KIT_PIN_NAME="{name}"\n').replace(EMPTY[1], f'KIT_PIN_SHA256="{digest}"\n')


def pin(installer, kit):
    digest = hashlib.sha256(kit.read_bytes()).hexdigest()
    try:
        text = pinned(installer.read_text(), kit.name, digest)
    except ValueError as error:
        raise SystemExit(f'pin_kit: {installer}: {error}') from None
    assert read_pin(text) == (kit.name, digest)
    installer.write_text(text)
    print(f'pin_kit: {installer.name} installs {kit.name} ({digest[:12]})')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit(__doc__.split('\n\n')[1].strip())
    pin(Path(sys.argv[1]), Path(sys.argv[2]))
