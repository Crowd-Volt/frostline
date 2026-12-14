#!/usr/bin/env python3
"""Records the oracle for observe.Compose: Python's get_tree (canon/stack/tools/frostline_core.py) run over four screens, with the
reads it makes (the resident tree, each hosted process's tree, remotehosts, hitremote, the system-alert file) answered from the
inputs written here. Writes screens.json: per screen the inputs and what get_tree returned.

  TMPDIR=<empty dir> FROSTLINE_HOME=<repo>/canon/stack FROSTLINE_STATE=<the same dir> python3 record.py > screens.json

(the system alert file must sit under the state root, or the guest file reader refuses it)

The recorded replies have the shapes the in-app observer, FrostlineHostedTree.dylib and DisplayHost write (read from
frostline_core.py and runtime/demoapp-launch/text_input.m). A recording from a device screen can replace any input."""
import copy
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[5] / 'stack' / 'tools'))
import frostline_core as C  # noqa: E402


def node(i, p, d, cls, label='', f=None, vis=True, **extra):
    f = f or [0.0, 0.0, 0.0, 0.0]
    n = {'i': i, 'p': p, 'd': d, 'cls': cls, 'f': f, 'c': [f[0] + f[2] / 2, f[1] + f[3] / 2], 'vis': vis}
    if label:
        n['label'] = label
    n.update(extra)
    return n


def list_screen():
    rows = [node(0, -1, 0, 'UIWindow', f=[0, 0, 402, 874]),
            node(1, 0, 1, 'UINavigationBar', f=[0, 62, 402, 44]),
            node(2, 1, 2, 'UILabel', 'Settings', f=[150.5, 66, 101, 36]),
            node(3, 0, 1, 'UITableView', f=[0, 106, 402, 700])]
    names = ['Wi-Fi', 'Bluetooth', 'Cellular', 'Notifications', 'Sounds', 'Focus', 'Screen Time', 'General']
    for k, name in enumerate(names):
        y = 106 + 56 * k
        rows.append(node(4 + 2 * k, 3, 2, 'UITableViewCell', f=[0, y, 402, 56], button=True, id='row.%d' % k))
        rows.append(node(5 + 2 * k, 4 + 2 * k, 3, 'UILabel', name, f=[20, y + 12, 200.25, 32]))
    rows.append(node(20, 0, 1, 'UITabBar', f=[0, 791, 402, 83]))
    rows.append(node(21, 20, 2, 'UITabBarButton', 'Home', f=[16, 797, 80, 49], button=True, selected=True))
    rows.append(node(22, 0, 1, 'UIStatusBar', f=[0, 0, 402, 54], vis=False))
    return {'name': 'list', 'resident': {'status': 'ok', 'nodes': rows, 'windows': [{'f': [0, 0, 402, 874], 'ctx': 0}]},
            'hosted': [], 'remotehosts': None, 'hit_rule': None, 'alert': None}


def sheet_screen():
    app = [node(0, -1, 0, 'UIWindow', f=[0, 0, 402, 874]),
           node(1, 0, 1, 'UIView', 'Sign in', f=[20, 120, 362, 60]),
           node(2, 0, 1, '_UIRemoteView', f=[0, 600, 402, 274]),
           node(3, 0, 1, 'UIButton', 'Cancel', f=[20, 60, 90, 44], button=True)]
    safari = [node(0, -1, 0, 'UIWindow', f=[0, 0, 402, 874]),
              node(1, 0, 1, 'SFSafariViewControllerView', f=[0, 54, 402, 820]),
              node(2, 1, 2, 'UIButton', 'Done', f=[330, 62, 60, 34], button=True),
              node(3, 1, 2, 'UILabel', 'Authorize "Frostline"', f=[40, 240, 322, 40]),
              node(4, 1, 2, 'UIButton', 'Continue', f=[40, 700, 322, 50], button=True, id='continue'),
              node(5, 1, 2, 'UIButton', 'Hidden under the app', f=[10, 640.3, 100, 44], button=True)]
    for n in safari:
        n['wi'] = 0
    keyboard = [node(0, -1, 0, 'UIInputWindowController', f=[0, 0, 402, 260]),
                node(1, 0, 1, 'UIKeyboardLayoutStar', f=[3.5, 10.2, 395, 240]),
                node(2, 1, 2, 'UIKBKeyplaneView', 'return', f=[300.123, 190.456, 98.5, 42], button=True)]
    for n in keyboard:
        n['wi'] = 0
    return {'name': 'hosted-sheet', 'resident': {'status': 'ok', 'nodes': app, 'windows': [{'f': [0, 0, 402, 874], 'ctx': 0}]},
            'hosted': [{'pid': 0, 'process': '/System/Library/Frameworks/SafariServices.framework/SafariViewService',
                        'reply': {'status': 'ok', 'nodes': safari, 'windows': [{'f': [0, 0, 402, 874], 'ctx': 0}], 'run_ms': 41.5}},
                       {'pid': 0, 'process': '/usr/libexec/kbd',
                        'reply': {'status': 'ok', 'nodes': keyboard, 'windows': [{'f': [0, 0, 402, 260], 'ctx': 4242}], 'run_ms': 12}}],
            'remotehosts': {'status': 'ok', 'hosts': [{'ctx': 4242, 'f': [0.25, 613.337, 402, 260]}, {'ctx': 7, 'f': [0, 0, 402, 874]}]},
            'hit_rule': 'app-covers-below-y=650', 'alert': None}


def alert_screen():
    app = [node(0, -1, 0, 'UIWindow', f=[0, 0, 402, 874]),
           node(1, 0, 1, 'UILabel', 'Find a Show', f=[20, 120, 200, 40]),
           node(2, 0, 1, 'UIButton', 'Search', f=[20, 200, 100, 44], button=True)]
    alert = {'state': 'visible', 'title': '"Frostline" Would Like to Send You Notifications',
             'message': 'Notifications may include alerts, sounds, and icon badges.',
             'serial': 7, 'platter': [51, 300, 300, 180], 'message_frame': [60, 360, 280, 60],
             'buttons': [{'title': "Don't Allow", 'frame': [51, 440, 150, 44]}, {'title': 'Allow'}]}
    return {'name': 'system-alert', 'resident': {'status': 'ok', 'nodes': app, 'windows': [{'f': [0, 0, 402, 874], 'ctx': 0}]},
            'hosted': [], 'remotehosts': None, 'hit_rule': None, 'alert': alert}


def keyboard_not_shown_screen():
    """#3029: the app shows the system keyboard (no remote view) while a custom keyboard's window is still screen-sized at (0,0),
    so never placed: its nodes are not visible. The sheet another process presents stays as it is."""
    app = [node(0, -1, 0, 'UIWindow', f=[0, 0, 402, 874]),
           node(1, 0, 1, 'UITextField', 'kb-field', f=[20, 120, 362, 44], field=True),
           node(2, -1, 0, 'UIRemoteKeyboardWindow', f=[0, 0, 402, 874]),
           node(3, 2, 1, 'UIKBKeyView', 'q', f=[3, 600, 36, 46], button=True)]
    keyboard = [node(0, -1, 0, '_UIHostedWindow', f=[0, 0, 402, 874]),
                node(1, 0, 1, 'UIInputView', f=[0, 0, 402, 874]),
                node(2, 1, 2, 'UIButton', 'kb-h', f=[225.3, 58.7, 40.3, 46.3], button=True),
                node(3, 1, 2, 'UIButton', 'kb-space', f=[103, 163.7, 96, 46.3], button=True),
                node(4, -1, 0, '_UIHostedWindow', f=[0, 0, 402, 874]),
                node(5, 4, 1, 'UIInputView', f=[0, 0, 402, 874]),
                node(6, 5, 2, 'UIButton', 'kb-h', vis=False)]
    for n in keyboard:
        n['wi'] = 0 if n['i'] < 4 else 1
    sheet = [node(0, -1, 0, 'UIWindow', f=[0, 0, 402, 874]),
             node(1, 0, 1, 'UIButton', 'Done', f=[330, 62, 60, 34], button=True)]
    for n in sheet:
        n['wi'] = 0
    return {'name': 'keyboard-not-shown', 'resident': {'status': 'ok', 'nodes': app, 'windows': [{'f': [0, 0, 402, 874], 'ctx': 0}]},
            'hosted': [{'pid': 0, 'process': '/Applications/Host.app/PlugIns/Keyboard.appex/Keyboard',
                        'reply': {'status': 'ok', 'nodes': keyboard,
                                  'windows': [{'f': [0, 0, 402, 874], 'ctx': 5151}, {'f': [0, 0, 402, 874], 'ctx': 5152}], 'run_ms': 9}},
                       {'pid': 0, 'process': '/System/Library/Frameworks/SafariServices.framework/SafariViewService',
                        'reply': {'status': 'ok', 'nodes': sheet, 'windows': [{'f': [0, 0, 402, 874], 'ctx': 0}], 'run_ms': 7}}],
            'remotehosts': {'status': 'ok', 'hosts': []}, 'hit_rule': 'no-remote-view', 'alert': None}


def hit_answers(rule, pts):
    return [0 if rule == 'app-covers-below-y=650' and y > 650 else 1 for _, y in pts]


def record(screen):
    frames = Path(tempfile.mkdtemp(prefix='fulltree-'))
    for k, h in enumerate(screen['hosted']):
        h['pid'] = 4000 + k
    if screen['alert']:
        (frames / 'frostline-system-alert.json').write_text(json.dumps(screen['alert']))
    seen = {'hitremote': None}
    resident = copy.deepcopy(screen['resident'])

    def text_cmd(s, verb, argument='', timeout=None, forget=False, **kw):
        if verb == 'tree':   # the resident's own tree (the file route; the control socket's Python client is gone)
            return copy.deepcopy(resident)
        if verb == 'remotehosts':
            return copy.deepcopy(screen['remotehosts'])
        if verb == 'hitremote':
            pts = [tuple(float(v) for v in p.split(',')) for p in argument.split(';')]
            reply = {'status': 'ok', 'answers': hit_answers(screen['hit_rule'], pts), 'remote_views': 0 if screen['hit_rule'] == 'no-remote-view' else 1}
            seen['hitremote'] = {'argument': argument, 'reply': reply}
            return reply
        raise AssertionError('unexpected observer verb %r' % verb)

    def hosted_trees(s, all_nodes=False, extra='', only_pid=None, *, deadline=None):
        # the hosted processes' answers, as hosted_trees returns them (it takes the process name from the .ready file's path)
        return [{'pid': h['pid'], 'process': Path(h['process']).name, 'nodes': copy.deepcopy(h['reply']['nodes']),
                 'windows': copy.deepcopy(h['reply'].get('windows')), 'run_ms': h['reply'].get('run_ms')} for h in screen['hosted']]

    C.text_cmd = text_cmd
    C.hosted_trees = hosted_trees
    C.frames = lambda s: frames
    C.scene_orientation = lambda s: 1
    C.name_tabs = lambda nodes, s=None: nodes
    screen['expected'] = json.loads(json.dumps(C.get_tree({'id': 'rec', 'frames': str(frames)})))
    screen['hit'] = seen['hitremote']
    return screen


if __name__ == '__main__':
    json.dump([record(s()) for s in (list_screen, sheet_screen, alert_screen, keyboard_not_shown_screen)], sys.stdout, indent=1, sort_keys=True)
    print()
