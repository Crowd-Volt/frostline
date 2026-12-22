#!/usr/bin/env python3
"""Does `record --layers` see a page slide? A device check: it needs a device that is up on a screen with a push in it.

    frostline up settings
    python3 canon/valtools/layer_export_check.py            # taps "General"; exit 0: the pages have places on the way, 1: they jump

UIKit slides the pages of a push with presentation modifiers and no animation key, so an export that asks for keys alone writes
each page at its end from the first tick. Counted are the places of every layer that covers at least half of the screen: one of
them must have more than two (a start and an end are a jump). `--tap LABEL` takes another row, `--device NAME` another device."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def places(export: Path) -> tuple[list[tuple[int, str]], int]:
    """[(different x places, name)] of the layers that cover half of the screen, most first, and the number of ticks"""
    names: dict[int, str] = {}
    seen: dict[int, set[float]] = {}
    half, ticks = 0.0, 0
    for line in export.read_text(errors='replace').splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        kind = row.get('k')
        if kind == 'meta':
            half = row['screen'][0] * row['screen'][1] / 2
        elif kind == 'L':
            names[row['id']] = ' '.join(filter(None, (row.get('v') or row['c'], row.get('ai') or row.get('ax'))))
        elif kind == 'F':
            ticks += 1
            for layer, x, _, width, height, *_ in row['ch']:
                if width * height >= half:
                    seen.setdefault(layer, set()).add(round(x, 1))
    return sorted(((len(xs), names.get(i, '?')) for i, xs in seen.items()), reverse=True), ticks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--tap', default='General')
    parser.add_argument('--device')
    args = parser.parse_args()
    more = ['--json', *(['--device', args.device] if args.device else [])]

    def frostline(*words: str) -> None:
        done = subprocess.run(['frostline', *words, *more], capture_output=True, text=True, check=False)
        if done.returncode:
            sys.exit(f'frostline {words[0]}: {(done.stdout or done.stderr)[-400:]}')

    with tempfile.TemporaryDirectory() as folder:
        take = str(Path(folder) / 'take')
        frostline('record', take, '--layers', '--background', '--seconds', '10')
        frostline('tap', args.tap)
        time.sleep(2)
        frostline('record', '--stop', take)
        found, ticks = places(Path(take) / 'motion/motion.jsonl')
    good = bool(found) and found[0][0] > 2
    print('slides' if good else 'JUMPS', f'({ticks} ticks)', *(f'\n{count:4} places  {name}' for count, name in found[:6]))
    return 0 if good else 1


if __name__ == '__main__':
    sys.exit(main())
