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
    # a real back button (it names an earlier screen) with no Mac frame: frostline back presses the same button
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
