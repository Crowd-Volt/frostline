#!/usr/bin/env python3
"""A made-up `frostline` and `x86sim` (by the name it is called under) for the runner bench's test: the few commands and MCP
tools the bench uses, over a counter per device in $FAKE_STATE. $FAKE_ROOM devices fit. $FAKE_DROP=N: every Nth tap on the
counter's button is answered as delivered and does nothing. $FAKE_STAGING=N: the first N starts answer `no room`.
$FAKE_MCP_MAX=N: with more than N devices every tap over Frostline's MCP is refused.
$FAKE_GONE=S: after its 5th tap a device answers nothing for S seconds. $FAKE_BUSY=N: on x86Sim the first N launches after an install answer Busy.
$FAKE_NO_BOOT=N: x86Sim's
device 2 does not boot in the first N tries. $FAKE_RELAUNCH=1: x86Sim's launch starts the app anew, on its first screen."""
import json
import os
import re
import sys
import time
from pathlib import Path

STATE = Path(os.environ['FAKE_STATE'])
ROOM, DROP = int(os.environ.get('FAKE_ROOM', '3')), int(os.environ.get('FAKE_DROP', '0'))


def shown(dev: str) -> str:
    gone = STATE / f'.{dev}.gone'
    if gone.exists() and time.time() < float(gone.read_text()):
        return 'Something Else'
    n = (STATE / dev).read_text()
    return f'hits=L{n}|T0|B0' if n else 'Landscape Hit'


def tap(dev: str, label: str) -> None:
    time.sleep(0.01)
    n = (STATE / dev).read_text()
    gone = STATE / f'.{dev}.gone'
    if gone.exists() and time.time() < float(gone.read_text()):
        return
    if label != 'Leading Edge':
        (STATE / dev).write_text('0')
        return
    drops = STATE / f'.{dev}.taps'
    k = int(drops.read_text()) + 1 if drops.exists() else 1
    drops.write_text(str(k))
    if k == 5 and float(os.environ.get('FAKE_GONE', '0')):
        gone.write_text(str(time.time() + float(os.environ['FAKE_GONE'])))
        return
    if not DROP or k % DROP:
        (STATE / dev).write_text(str(int(n) + 1))


def tool(name: str, a: dict) -> tuple[bool, str]:
    if name == 'execute':
        dev = sys.argv[sys.argv.index('--device') + 1]
        if len(list(STATE.glob('bench-*'))) > int(os.environ.get('FAKE_MCP_MAX', '99')):
            return False, 'run limit: 2 concurrent runs'
        label, want = re.search(r'd\.tap\("(.+?)", \{expect: \{visible: "(.+?)"', a['script']).groups()
        tap(dev, label)
        return shown(dev) == want, shown(dev)
    if name == 'batch':
        press, check = a['steps']
        tap(a['phone'], press['target'])
        ok = shown(a['phone']) == check['label']
        return ok, f"1. tap (10 ms): ok\n2. expect (1 ms): {'PASS' if ok else 'ERROR FAIL'} {shown(a['phone'])}"
    if name == 'tap':
        tap(a['phone'], a['target'])
    reset = '\n@e2 button "Reset" id=parity.nav.reset (3,4)' if shown(a['phone']).startswith('hits') else ''
    return True, f'@e1 text "{shown(a["phone"])}" id=parity.landscape.receipt (1,2){reset}'


def serve() -> None:
    for line in sys.stdin:
        m = json.loads(line)
        if 'id' not in m:
            continue
        r: dict = {}
        if m['method'] == 'tools/call':
            ok, text = tool(m['params']['name'], m['params']['arguments'])
            r = {'content': [{'type': 'text', 'text': text}], 'isError': not ok}
        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': r}), flush=True)


def up(dev: str) -> bool:
    if len([p for p in STATE.iterdir() if not p.name.startswith('.')]) >= ROOM:
        return False
    (STATE / dev).write_text('')
    return True


def frostline(a: list[str]) -> int:
    if a[0] == 'mcp':
        serve()
    elif a[0] == 'up' and len(list(STATE.glob('.staging.*'))) < int(os.environ.get('FAKE_STAGING', '0')):
        (STATE / f'.staging.{time.time_ns()}').write_text('')
        print('{"ok": false, "error": "full", "message": "no room to unpack the archive: 200000 files"}')
        return 1
    elif a[0] == 'up':
        if not up(a[a.index('--device') + 1]):
            print('{"ok": false, "error": "full", "message": "the box is full: memory"}')
            return 1
        print('{"ok": true}')
    elif a[0] == '--device' and a[2] in ('look', 'status'):
        print(json.dumps({'ok': True, 'labels': [shown(a[1]), *(['Reset'] if shown(a[1]).startswith('hits') else [])]}))
    elif a[0] == '--device':
        tap(a[1], a[3])
        ok = shown(a[1]) == a[a.index('--expect-visible') + 1]
        print(json.dumps({'ok': ok, 'message': shown(a[1])}))
        return 0 if ok else 16
    else:
        print('{"ok": true, "release": "fake"}')
    return 0


def x86sim(a: list[str]) -> int:
    if a[0] == 'mcp':
        serve()
    elif a[:2] == ['pool', 'up']:
        want = [f'bench-{i}' for i in range(1, int(a[2]) + 1)]
        tries = len(list(STATE.glob('.noboot.*')))
        failed = ['bench-2'] if len(want) > 1 and tries < int(os.environ.get('FAKE_NO_BOOT', '0')) else []
        if failed:
            (STATE / f'.noboot.{tries}').write_text('')
        ran = [d for d in want if d not in failed and ((STATE / d).exists() or up(d))]
        print(json.dumps({'running': ran, 'failed': failed}))
        if failed:
            print('pool: bench-2: not booted: no home screen after 900 s', file=sys.stderr)
            return 1
        if ran != want:
            print('pool: stopped: MemAvailable is under X86SIM_MIN_FREE_MEM', file=sys.stderr)
    elif a[:2] == ['pool', 'take']:
        pool = a[a.index('--pool') + 1]
        if pool == 'ci':
            up('ci-1')
        free = [p for p in sorted(STATE.glob(f'{pool}-*')) if not (STATE / f'.{p.name}.held').exists()]
        (STATE / f'.{free[0].name}.held').write_text('')
        print(free[0].name)
    elif a[0] == 'install':
        (STATE / f'.{a[1]}.busy').write_text(os.environ.get('FAKE_BUSY', '0'))
    elif a[0] == 'launch' and (left := int((STATE / f'.{a[1]}.busy').read_text())):
        (STATE / f'.{a[1]}.busy').write_text(str(left - 1))
        print('for reason: Busy ("Application is installing or uninstalling, and cannot be launched")', file=sys.stderr)
        return 1
    elif a[0] == 'launch' and os.environ.get('FAKE_RELAUNCH') == '1':
        (STATE / a[1]).write_text('')
    else:
        print('fake')
    return 0


sys.exit((frostline if Path(sys.argv[0]).name == 'frostline' else x86sim)(sys.argv[1:]))
