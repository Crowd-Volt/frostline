#!/usr/bin/env python3
"""run.py APP DEVICE: starts the built pause app on a phone and prints its table; exit 0 when every pause took as long as it should.

A test for a phone, not for the check on GitHub, which has none: run it when swift_deadline.m, a timer of the workqueue or a runtime
version changes. Build the app from App.swift (one file, no project), then: python3 run.py Pauses.app pauses
Each row: what waits | seconds wanted | seconds taken | right or WRONG. A pause may not end early, and not more than 0.25 s late."""
import json
import subprocess
import sys

ROWS = 30   # 14 ways to wait, 1 s and 10 ms each, and two clocks


def frostline(*args: str) -> str:
    return subprocess.run(['frostline', *args], capture_output=True, text=True, timeout=600).stdout


def labels(node: object) -> list[str]:
    if isinstance(node, dict):
        return [text for value in node.values() for text in labels(value)]
    if isinstance(node, list):
        return [text for value in node for text in labels(value)]
    return [node] if isinstance(node, str) else []


def main(app: str, device: str) -> int:
    frostline('up', app, '--device', device, '--minutes', '10', '--timeout', '400')
    try:
        frostline('--device', device, 'wait', 'DONE', '--timeout', '60')
        texts = labels(json.loads(frostline('--json', '--device', device, 'look') or '{}'))
    finally:
        frostline('--device', device, 'down')
    rows = list(dict.fromkeys(text for text in texts if text.count(' | ') == 3))
    print('\n'.join(rows))
    wrong = [row for row in rows if not row.endswith('| right')]
    print(f'{len(rows)} of {ROWS} rows, {len(wrong)} wrong')
    return int(len(rows) != ROWS or bool(wrong))


if __name__ == '__main__':
    sys.exit(main(*sys.argv[1:]))
