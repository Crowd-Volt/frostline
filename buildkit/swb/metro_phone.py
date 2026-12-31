"""Starts an app on a phone with the JavaScript from Metro (`flb run --metro`, `flb dev`)."""
import json
import re
from pathlib import Path

import flb
from listen import Fail


def show(app, name, device, port, root=Path(), anew=False):
    """Start APP on DEVICE under NAME with the JavaScript from Metro. A native build that the phone has already is left as it runs, unless ANEW: Metro brings the changes of the JavaScript.
    ROOT: the folder with its package.json."""
    record = flb.cache() / 'phones' / (re.sub(r'\W', '-', device) + '.json')
    mine, now, build = flb.read_json(record) or {}, flb.frostline(device, 'status'), flb.content(app)
    up = now.get('state') in ('ready', 'relaunching') and now.get('session')
    if up and now['session'] != mine.get('session'):
        raise Fail('the phone %s is running and flb did not start it. Take another name with --device, or end it: frostline --device %s down' % (device, device))
    kind = flb.phone_kind(mine if up else {})
    if up and not anew and mine.get('build') == build and mine.get('port') == port and kind == mine.get('kind', []):
        return 'running already'
    if up:
        flb.frostline(device, 'rn', 'down')
    flb.add(app, name, device)
    words = ['--up-option=%s=%s' % pair for pair in zip(kind[::2], kind[1::2])]
    answer = flb.frostline(device, 'rn', 'up', name, '--port', port, *words)
    if 'already up' in str(answer.get('message')):
        flb.frostline(device, 'down')                               # some seconds after `rn down` Frostline makes a phone ready for the next app, and `rn up` refuses beside one
        answer = flb.frostline(device, 'rn', 'up', name, '--port', port, *words)
    if not answer.get('ok'):
        raise Fail('`frostline rn up` failed: %s%s%s' % (answer.get('message') or answer.get('error'), '\n' + answer['next'] if isinstance(answer.get('next'), str) else '',
                                                          flb.ours('advice').for_metro(answer, 'expo' in flb.native_packages(root))))
    record.parent.mkdir(exist_ok=True)
    record.write_text(json.dumps({'session': flb.frostline(device, 'status').get('session'), 'build': build, 'port': port, 'kind': kind}))
    return 'started'
