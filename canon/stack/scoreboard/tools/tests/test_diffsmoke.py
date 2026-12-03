"""lab 4 L4-0153: diffsmoke's parsers, label recall, stamping and signatures (no device, no images)."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import diffsmoke as D  # noqa: E402

XC = """Attributes: Application, 0x1, pid: 1, label: 'Demo'
Element subtree:
 →Application, 0x11263c000, pid: 6956, label: 'Demo'
    Window (Main), 0x11263d540, {{0.0, 0.0}, {402.0, 874.0}}
      NavigationBar, 0x2, {{0.0, 62.0}, {402.0, 54.0}}, identifier: 'Library'
        StaticText, 0x3, {{170.0, 73.7}, {61.7, 20.7}}, label: 'Library'
        Button, 0x4, {{20.0, 66.0}, {36.0, 36.0}}, identifier: 'info', label: 'About'
      Cell, 0x5, {{16.0, 151.0}, {370.0, 90.0}}
        StaticText, 0x6, {{30.0, 160.0}, {200.0, 20.0}}, label: 'Don't Panic'
      Button, 0x7, {{-500.0, 300.0}, {50.0, 40.0}}, label: 'Offscreen'
      TabBar, 0x8, {{0.0, 791.0}, {402.0, 83.0}}
        Button, 0x9, {{201.0, 791.0}, {100.0, 50.0}}, identifier: 'b', label: 'Settings', Selected
        Button, 0xa, {{0.0, 791.0}, {100.0, 50.0}}, label: 'Home'
"""


def test_parse_and_labels():
    n = D.parse_xcui(XC)
    labs = list(D.labels(n))
    assert 'library' in labs and "don't panic" in labs and 'about' in labs
    assert 'offscreen' not in labs                     # centre off screen
    assert D.tab_items(n) == ['Home', 'Settings']        # left to right
    assert D.first_row(n) == "Don't Panic"


def test_recall_contains_and_order():
    mac = D.labels(D.parse_xcui(XC))
    lin = D.labels([{'label': 'Library', 'f': [170, 73, 60, 20]}, {'label': "Don’t Panic now", 'f': [30, 160, 200, 20]},
                    {'label': '9:41', 'f': [20, 10, 40, 20]}])
    rc, miss = D.recall(mac, lin)
    assert miss[0] == 'about' and 0 < rc < 1           # the highest missing label comes first; typographic quote folds


def test_stamp_from_mac_tree():
    with tempfile.TemporaryDirectory() as d:
        app = Path(d) / 'u1-runestone'
        (app / 'mac').mkdir(parents=True)
        (app / 'mac' / 'step00.txt').write_text(XC)
        (Path(d) / 'PLAN.md').write_text('### B. UIKit / Obj-C native (13)\n| U1 | Runestone Example | simonbs/Runestone | x | MIT | y | z |\n')
        f, how = D.stamp(app)
        steps = f['core']['steps']
        assert how['fill']['TAB2'] == 'Settings' and how['fill']['ROW1'] == "Don't Panic"
        assert {'tap': [201, 260], 'optional': True, 'note': 'fallback when the label step is skipped: the first row area'} not in steps
        assert not any('@' in json.dumps(s) for s in steps)
        g = Path(d) / 'g1-glide'
        (g / 'mac').mkdir(parents=True)
        (Path(d) / 'PLAN.md').write_text('### C. Games, 3D and engines (12)\n| G1 | Glide Demo | cocoatoucher/Glide | x | MIT | y | z |\n')
        f2, how2 = D.stamp(g)
        assert how2['canvas'] and any('record_start' in s for s in f2['core']['steps'])



def test_cached_stamp_is_restamped():
    """lab 4 L4-0249: an app-dir flow.json written by an earlier `diffsmoke.py stamp --out` is re-made under the current
    rules (it hid L4-0208's fill replay from a t84 sweep); a hand-written flow.json (any other source) is used as is."""
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / 'PLAN.md').write_text('### B. UIKit / Obj-C native (13)\n| U1 | Runestone Example | simonbs/Runestone | x | MIT | y | z |\n')
        app = Path(d) / 'u1-runestone'
        (app / 'mac').mkdir(parents=True)
        (app / 'mac' / 'step00.txt').write_text(XC)
        stale = {'source': 'diffsmoke.py stamp (L4-0153): an older harness', 'core': {'steps': [{'tap': [1, 1]}]}}
        (app / 'flow.json').write_text(json.dumps(stale))
        f, how = D.stamp(app)
        assert how.get('cached_stamp_ignored') == str(app / 'flow.json'), how
        assert {'tap': [1, 1]} not in f['core']['steps'] and how['fill']['TAB2'] == 'Settings'
        hand = {'source': 'lab 4 t70: mac flow.log replay + 32 s wait after Start', 'core': {'steps': [{'wait': 32}]}}
        (app / 'flow.json').write_text(json.dumps(hand))
        f2, how2 = D.stamp(app)
        assert f2 == hand and how2 == {'source': 'mac flow.json'}
        (app / 'flow.json').unlink()
        (app / 'mac' / 'flow.json').write_text(json.dumps(stale))   # the same rule for the mac/ copy
        assert 'cached_stamp_ignored' in D.stamp(app)[1]

def test_signatures_order():
    log = (b"*** Terminating app due to uncaught exception 'NSInvalidArgumentException', reason: 'x'\n"
           b"0   CoreFoundation   0x0000000180a 0x180 + 1\n1   libobjc.A.dylib   0x1 objc_exception_throw + 2\n"
           b"2   FirebaseCore   0x0000000102 +[FIRApp configure] + 3\n")
    p, s = D.signatures({'launch': 'no-ui', 'signature': 'uncaught NSInvalidArgumentException: x (SIGABRT)'}, [], log, None)
    assert p == 'crash:NSInvalidArgumentException@FirebaseCore', p
    p, s = D.signatures({'launch': 'ui', 'usable': True, 'alive_at_end': True},
                        [{'step': '00-first', 'verdict': 'match'}, {'step': '02-tab-2', 'verdict': 'tree', 'missing': ['settings']}], b'', None)
    assert (p, s) == ('tree:missing:settings', None)
    p, _ = D.signatures({'launch': 'ui', 'usable': False, 'usable_detail': {'pixels': {'blank': True}}}, [], b'', None)
    assert p == 'blank:00-first'
    p, _ = D.signatures({'launch': 'no-ui'}, [], b'dyld[1]: Library not loaded: @rpath/Foo.framework/Foo\n', None)
    assert p == 'dyld:lib:@rpath/Foo.framework/Foo'
    assert D.signatures({}, [], b'', 'build:pod-install')[0] == 'build:pod-install'


def test_norm():
    assert D.norm('error 0xdeadbeef at 12345 ABCDEF01-1234-5678-9ABC-DEF012345678 x') == 'error-at-N-x'


def test_row_content_is_not_chrome():
    snap = '@e1 [other] "Demo"\n@e2 [navigation-bar] "8 Players"\n@e4 [button] "Add"\n@e9 [cell] "Wilfried"\n@e10 [button] "Wilfried, 820 points"\n@e25 [toolbar] "Toolbar"\n'
    labs = D.labels(D.parse_agent(snap))
    assert labs['add'] == 'chrome' and labs['wilfried, 820 points'] == 'content' and labs['toolbar'] == 'chrome', labs
    xc = D.labels(D.parse_xcui(XC))
    assert xc["don't panic"] == 'content' and xc['about'] == 'chrome'


def test_complete_checks_sums():
    import hashlib
    with tempfile.TemporaryDirectory() as d:
        app = Path(d) / 'X1-app'
        (app / 'mac').mkdir(parents=True)
        (app / 'mac' / '00-first.png').write_bytes(b'png')
        (app / 'mac-results.row').write_text('X1\tf\tok\n')
        h = hashlib.sha256(b'png').hexdigest()
        (app / 'SHA256SUMS').write_text('%s  mac/00-first.png\n%s  app.tar.gz\n' % (h, h))
        assert not D.complete(app)             # app.tar.gz still arriving
        (app / 'app.tar.gz').write_bytes(b'png')
        assert D.complete(app)


def test_darling_native_fault_names_the_module():
    log = (b'darling: native-fault-symbol tid=7 what=pc addr=0x51C08B2C0 image=libmonosgen-2.0.dylib offset=0x8B2C0 path=/x\n'
           b'darling: exit-trace status=139 tid=7 pc=0x1\n')
    assert D.crash_sig({'launch': 'no-ui', 'signature': 'SIGSEGV, no app message'}, log) == 'crash:SIGSEGV@libmonosgen-2.0.dylib'


def test_mac_back_replays_agent_device_tap():
    """L4-0154: agent-device's backInApp, resolved on the Mac's own screen before the back"""
    xc = D.parse_xcui("""    Window (Main), 0x1, {{0.0, 0.0}, {402.0, 874.0}}
      NavigationBar, 0x2, {{0.0, 62.0}, {402.0, 54.0}}, identifier: 'Example'
        Button, 0x3, {{334.3, 66.7}, {47.7, 34.7}}, label: 'More'
      Button, 0x4, {{20.0, 70.0}, {60.0, 30.0}}, label: 'Close'
""")
    stack = []
    for n in xc:   # what xcui_trees adds
        while stack and stack[-1]['depth'] >= n['depth']:
            stack.pop()
        n['in_nav'] = any(x['type'] == 'NavigationBar' for x in stack)
        stack.append(n)
    snap = D.parse_agent('@e1 [application] "Example"\n@e2 [navigation-bar] "Example"\n@e3 [text] "Example"\n@e4 [button] "More"\n@e5 [scroll-area]\n')
    st, how = D.mac_back_target(snap, [xc], set())
    # L4-0178: a nav-bar menu/settings toggle (not a back button) is tapped by label, not the Mac's fixed frame,
    # so it lands where Frostline draws it now (landscape and sheet layouts move nav-bar buttons)
    assert st['tap_label'] == 'More' and st.get('exact') and how['how'] == 'first nav-bar button (by label)'
    # a real back button (it names an earlier screen) with no Mac frame: frostline key back presses the same button
    snap2 = D.parse_agent('@e1 [application] "A"\n@e2 [navigation-bar] "Wilfried"\n@e3 [button] "8 Players"\n@e4 [text] "Wilfried"\n')
    assert D.mac_back_target(snap2, [xc], {'8 players'})[0] == {'back': True}
    # no navigation bar: a top-region close button, else agent-device's top-leading point
    snap3 = D.parse_agent('@e1 [application] "A"\n@e2 [button] "Close"\n@e3 [text] "Hello"\n')
    assert D.mac_back_target(snap3, [xc], set())[0]['tap'] == [50, 85]
    snap4 = D.parse_agent('@e1 [application] "A"\n@e2 [text] "Dismiss"\n')
    assert D.mac_back_target(snap4, [xc], set())[0]['tap'] == [32, 84]


def test_mac_back_with_no_control_sends_nothing():
    log = ('== x/agent-device snapshot\n@e1 [application] "A"\n/u/out/mac/03-row-1.png (1x)\n'
           '== x/agent-device back --settle\nError (COMMAND_FAILED): in-app back control is not available\nrc=1\n'
           '/u/out/mac/04-back.png (1x)\n')
    steps, _, caveats, backs = D.replay_mac_log(log, None, None)
    assert backs[0]['how'].startswith('mac: no back control') and not any(s.get('back') for s in steps)
    assert caveats == {}


def test_landscape_labels_use_interface_viewport():
    nodes = [{'label':'Right button','type':'Button','f':[700,20,80,30]},
             {'label':'Below screen','type':'Button','f':[20,600,80,30]}]
    labs = D.labels(nodes, (874,402))
    assert 'right button' in labs
    assert 'below screen' not in labs


def test_location_prelude_replayed_without_hiding_later_changes():
    log = ('== /x/agent-device settings location set 52.5219 13.4132\nrc=0\n'
           '== /x/agent-device screenshot /x/mac/00-first.png\n'
           '== /x/agent-device settings location set 10 20\nrc=0\n')
    assert D.initial_location(log) == '52.5219_13.4132'
    _, unmapped, _, _ = D.replay_mac_log(log)
    assert len(unmapped) == 1 and '10 20' in unmapped[0]
    assert D.mac_location(['location','set','nan','0']) is None
    assert D.mac_location(['location','set','91','0']) is None


def test_day_first_dates_fold_to_month_first():
    # lab 2 t61 C166: a day-first Mac region and Frostline's en_US label the same calendar day differently (W1 Logseq)
    mac = D.labels([{'label': 'Sunday, 1 November', 'type': 'Button', 'f': [42, 358, 45, 45]},
                    {'label': 'Today, Friday, 13 November', 'type': 'Button', 'f': [267, 403, 45, 45]},
                    {'label': '13 Nov 2026', 'type': 'StaticText', 'f': [20, 200, 100, 20]}])
    lin = D.labels([{'label': 'Sunday, November 1', 'button': True, 'f': [42, 358, 45, 45]},
                    {'label': 'Today, Friday, November 13', 'button': True, 'f': [267, 403, 45, 45]},
                    {'label': 'Nov 13, 2026', 'f': [20, 200, 100, 20]}])
    assert set(mac) == set(lin), (mac, lin)
    assert D.date_order('2 maybe') == '2 maybe'


W7_LOG = """# device fl-w7-demo iPhone 17 Pro iOS 26.5 udid=X; points are iOS points (402x874), screenshots @3x
== 00-first: open dev.example.Demo --relaunch ; wait 8s
Opened: dev.example.Demo
shot 00-first 1206x2622 portrait
axdump rc=0 lines=91
== 01-close: press 357 144   # notes: label "Close" (button)
Tapped (357, 144)
rc=0
shot 01-close 1206x2622 portrait
== 02-scroll: swipe 201 750 201 200
rc=0
shot 02-scroll 1206x2622 portrait
!! 03-open label not found: 3:19 AM
== end: appstate
State: runningForeground
"""


def test_wave7_log_replays_like_wave6():
    """lab 4 L4-0203: wave 7 headers (`== NN-name: cmd  # notes`) and `shot NN-name` lines"""
    steps, unmapped, _, _ = D.replay_mac_log(W7_LOG)
    shots = [s['screenshot'] for s in steps if 'screenshot' in s]
    assert shots == ['00-first', '01-close', '02-scroll']
    assert {'tap': [357, 144], 'optional': True, 'note': 'mac: press 357 144 (rc ok)'} in steps
    assert any(s.get('multitouch') == [[[0, 201, 750], [100, 201, 200], [200, 201, 200]]] and s.get('frame_ms') == 8
               and s.get('semantics') == 'xctest' for s in steps)   # t93: XCTest semantics (#643)
    assert steps[-1] == {'alive': True}
    assert unmapped == []
    wave6 = '== /x/agent-device press 1 2\nrc=0\n/a/mac/00-first.png (1x1)\n'
    assert D.normalize_mac_log(wave6) == wave6


def test_wave7_fill_replays_as_focus_and_type():
    """lab 4 L4-0208: `fill @e8 Lab` types into the field the Mac's snapshot names (OutRun's name field)"""
    log = ('== 04-continue: press 201 482\nTapped (201, 482)\nrc=0\nshot 04-continue 1206x2622 portrait\n'
           '== 05-name: fill @e8 Lab\nFilled 3 chars\nrc=0\nshot 05-name 1206x2622 portrait\n'
           '== 06-x: type "two words"\nrc=0\nshot 06-x 1206x2622 portrait\n')
    with tempfile.TemporaryDirectory() as t:
        Path(t, 'snap-04-continue.txt').write_text('@e7 [text] "About you"\n@e8 [text-field] "Your name" [editable]\n')
        steps, unmapped, _, _ = D.replay_mac_log(log, mac_dir=t)
    assert {'type': 'Lab', 'wait': 1, 'focus': 'Your name', 'optional': True, 'note': 'mac: fill @e8 Lab (rc ok)'} in steps, steps
    assert any(s.get('type') == 'two words' and 'focus' not in s for s in steps)
    assert unmapped == []
    steps6, unmapped6, _, _ = D.replay_mac_log('== /x/agent-device fill @e8 Lab\nrc=0\n/a/mac/00-first.png (1x1)\n')
    assert not any('type' in s for s in steps6) and unmapped6   # wave 6 replays still skip typing


def test_units_fold():
    """lab 4 L4-0208: Overland on a metric Mac (KM/H, km, 1km) vs Frostline en_US (MPH, miles, 1mi)"""
    mac = D.labels([{'label': 'KM/H'}, {'label': 'km'}, {'label': '1km', 'button': True}, {'label': '21 °C'}])
    lin = D.labels([{'label': 'MPH'}, {'label': 'miles'}, {'label': '1mi', 'button': True}, {'label': '21 °F'}])
    assert set(mac) == set(lin), (mac, lin)
    for keep in ('miami', 'mile end road', 'skim', 'km2go'):
        assert D.unit_fold(keep) == keep


def test_agent_snapshot_json_loads_labels_and_frames():
    """lab 4 L4-0203: the Mac's wave 7 snap-NN-*.json (agent-device snapshot --json)"""
    d = {'success': True, 'data': {'nodes': [
        {'index': 0, 'type': 'Other', 'subrole': 'UIApplication', 'label': 'Hush', 'rect': {'x': 0, 'y': 0, 'width': 402, 'height': 874}},
        {'index': 1, 'type': 'StaticText', 'label': 'Hush is not enabled', 'rect': {'x': 20, 'y': 300, 'width': 200, 'height': 20}}]}}
    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / 'snap-00-first.json'
        p.write_text(json.dumps(d))
        nodes = D.load_tree(str(p))
    assert nodes[0]['type'] == 'Application'
    assert nodes[1] == {'type': 'StaticText', 'label': 'Hush is not enabled', 'depth': 0, 'f': [20, 300, 200, 20]}


def test_swipe_replays_agent_device_path_t92():
    """lab 4 t92 (lab 2 t117): agent-device swipe = 100 ms move + hold (5th argument, default 100 ms) + lift; scroll unchanged"""
    log = ('== 00-first: snapshot\nrc=0\nshot 00-first 1206x2622 portrait\n== 01-a: swipe 201 700 201 250\nrc=0\n'
           'shot 01-a 1206x2622 portrait\n== 02-b: swipe 10 20 30 40 250\nrc=0\nshot 02-b 1206x2622 portrait\n'
           '== 03-c: scroll 1 2 3 4\nrc=0\nshot 03-c 1206x2622 portrait\n')
    steps, _, _, _ = D.replay_mac_log(log)
    mts = [s['multitouch'] for s in steps if 'multitouch' in s]
    assert mts == [[[[0, 201, 700], [100, 201, 250], [200, 201, 250]]], [[[0, 10, 20], [100, 30, 40], [350, 30, 40]]]]
    assert any(s.get('swipe') == [1, 2, 3, 4, 300] for s in steps)
