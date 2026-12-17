#!/usr/bin/env python3
"""Frostline alpha scoreboard runner (lab 4 turn 22). Runs every registered app x its flow across N devices and scores
the founder's alpha bar: "usable screen" and "core flow". Generic: no app knowledge in this file. Apps come from
apps.json, per-app checks and steps from flows/<name>.json, and every step is one `frostline --device dK ...` call.

  run.py [--apps apps.json] [--flows flows/] [--devices 4] [--out results/] [--only a,b] [--label TAG] [--retries R]
  run.py --cli /path/to/frostline [--variant V] ...   single-device mode (lab 4 turn 23, L4-0103): drive any frostline
         binary with no --device/--cpus/--slots (e.g. an installed canon kit side by side). The session and the app run
         are found through that binary's own state root (`status` -> config.state). An apps.json entry whose "app" is
         null (the lab's React Native product) uses its "installed" block ({"app": PATH, "args": [...]}) on an installed kit,
         which has no lab product fixture. In installed mode the variant defaults to the kit's own default ('').

  run.py [--cli frostline] --flow flows/<name>.json [--app NAME|PATH.app | --live] [--secrets FILE|-] [--no-fixtures]
         [--device dK] [--check]   one flow on one device (lab 4 L4-0151; `frostline test flow FILE.json` execs this): the flow's
         fixtures up, the app up (or the live session), usable checks, core steps, down, fixtures down (always), scrub,
         OUT/<ts>-flow-<name>/report.json. Exit 0 pass, 11 not passed, 2 usage, 12 not a runnable flow.

apps.json: {"variant": "...", "apps": [{"name", "app" (path or null = the lab's React Native product), "bundle_id", "category"
  ("app" counts toward the alpha bar, "probe" is reported only), "framework", "needs", "source": {...}}]}

flows/<name>.json:
  {"launch": {"timeout_s": 240, "minutes": 10, "variant": optional, "retries": optional},
   "fixtures": [{"dir": "fixtures/feeds", "port": 18990},           # static file servers on 127.0.0.1 for the whole run
                {"exec": "fixtures/tapledger/backend.py", "name": "tapledger"}],   # a local backend (L4-0107): `EXEC up` before
                                          # the run (one JSON line: ok, secrets = a 0600 JSON file of values for steps),
                                          # `EXEC down` after it (stops it and deletes its data)
   "usable": {"wait_s": 30,                                          # poll until the checks pass or wait_s runs out
              "any_label": ["Log In", ...],                          # one visible label contains one of these (casefold)
              "min_interactive": 1, "min_labels": 2,                 # counts from the compact look --raw (clock excluded)
              "min_colors": 40,                                      # quantised colours below the status bar (tree-less apps)
              "splash_labels": ["Loading"]},                         # any of these visible = still a splash
   "core": {"gate": null | "login" | "backend" | "hardware", "why": "...",
            "steps": [step, ...]}}                                    # 2-5 real steps (waits/screenshots are free)
  With a gate, the steps still run (the pre-login part) and are reported as a preview, not counted as a pass.
Steps: {"wait": S} {"screenshot": TAG} {"ui_tree": TAG} {"tap": [X, Y]} {"tap_label": L, "contains", "wait", "index"}
  {"tap_text": TEXT, "wait": S}  (L4-0124: OCR tap for text with no look --raw node)
  tap_label + "scroll": true  (L4-0151: first swipe the node under the fold / behind the bottom bar toward mid-screen)
  tap/tap_label + "until": L (re-sent until L shows) or "until_gone": L (canon4.21: re-sent while L stays), "tries", "until_wait"
  {"expect": L, "wait": S, "contains": bool, "count": N}  (L4-0149: "count" = at least N visible matches) {"expect_any": [L, ...], "wait": S} {"expect_gone": L, "wait": S}
  {"swipe": [X1, Y1, X2, Y2, MS]} {"type": TEXT, "via": "hid"|"text"} {"key": NAME, "count": N} {"wait_stable": MS} {"back": true}
  {"swipe_label": L, "by": [DX, DY], "from": [FX, FY], "x": X, "ms": MS, "contains", "index", "wait"}  (L4-0146: a swipe that starts
  at a fraction of L's frame (default [0.8, 0.5]; "x" = an absolute start x, y from L) and moves by DX, DY points (default [-240, 0],
  a row's trailing swipe actions; the end is kept on the screen);
  "until"/"tries"/"until_wait" as for "swipe")
  {"tap_any": [L, ...], "repeat": N, "gap": S, "wait": S, "settle": S}  (L4-0128: after a tap, a miss polls up to "settle" s, default 4)
  {"type": {"secret": "FIXTURE.KEY"}}  (L4-0107: a value from that fixture's secrets file, typed with `frostline type
  --secret` from stdin: never in argv, results or the CLI transcript; reported as "<FIXTURE.KEY>")
  {"fixture_cmd": "FIXTURE", "args": [...], "wait": S}  (L4-0107: `EXEC ARGS...` must exit 0, e.g. a server-side check; L4-0149:
  "wait" re-runs a check once a second until it passes or S seconds pass; never on an action)
  {"changed": TAG, "min_pct": 2.0, "region": [X, Y, W, H], "rgb": false}  (the screen, or that region, differs from screenshot TAG;
  L4-0152 "rgb": true compares colour, not luminance)
  {"swipe": [...], "ease": "ease-in-out", "ms": MS}  (L4-0152: an eased swipe; linear = constant speed stays the default)
  {"multitouch": [[[T_MS, X, Y], ...], ...], "frame_ms": 16, "semantics": "xctest"}  (L4-0152: up to 5 fingers, e.g. a joystick walk +
  a look drag; t93 "semantics": "xctest" (PR #643) plays the samples as XCTest pointer-path events, as on Apple's simulator)
  {"record_start": NAME, "seconds": S, "region": [X, Y, W, H], "video": true} ... {"record_stop": NAME, "min_fps": F, "min_new_frames": N,
  "min_new_per_s": X, "min_kept_pct": P}  (L4-0152: `frostline record` in the background; every presented frame with its
  present time; the floors fail the step. "video": true (L4-0181) also encodes a VFR MP4 with the device audio track muxed in,
  and the summary exposes the DisplayHost composed fps and the audio track)
  {"audio": {"min_rms": 0.001, "seconds": 5}}  (L4-0152: a non-silent device audio track; skipped, with the reason, until the kit
  has an audio sink file)
  {"color_frac": [X, Y, W, H], "rgb": [R, G, B], "min": 0.5}  (a known fixture colour covers that region) {"alive": true} {"min_interactive": N}
  {"tap_color": [X, Y, W, H], "rgb": [R, G, B], "tol": 30, "min_px": 12, "repeat": N, "gap": S, "wait": S}  (tree-less UI: tap the centre of
  the largest blob of that colour in the region, up to N times, until none is left; fails only if none was ever found)
  {"not_blank": [X, Y, W, H], "max_dominant": 0.985, "wait": S}  (that screen region is not one flat colour: content the
  look --raw cannot see, e.g. a web view; polled until "wait")
  "usable": {"before": [step, ...]} runs those steps (all optional: a first-run prompt) before the usable polls (L4-0103).
  Any step may carry "optional": true (reported, never fails the flow) and "note".

Disk-aware scheduling (lab 4 L4-0128, tools/diskaware.py): --cold-max K lets at most K cold launches (add/up) run at once;
  --io-some-max P admits one only when /proc/pressure/io some avg10 <= P (bounded by --cold-wait-max-s, then flagged); a slot
  is freed when up returns or after --cold-hold-max-s; --order flow (the default with the gate) queues long flows first,
  timed from --order-from RUN.json. Every run writes OUT/<ts>/io.jsonl (1 Hz disk samples); tools/iophase.py splits them by phase.

Per app: up (fair CPU block, --slots N) -> app_run -> usable check -> core steps -> native faults -> last screenshot and
tree -> down. Launch failures and launch timeouts are retried (harness noise); app exits are not. Failure reasons are
classified from the app's own stderr (uncaught exception, assertion, Swift fatal error, dyld, exit signal).
Writes OUT/<ts>.json, OUT/<ts>.md, OUT/<ts>/<app>/*.png|tree.json and OUT/<ts>/gallery.html."""
import argparse, html, json, os, queue, re, shutil, signal, subprocess, sys, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / 'tools'))
import label_coverage   # lab 4 L4-0105
import diskaware   # lab 4 L4-0128: cold-launch gate, flow-first order, IO sampler
import drawn   # lab 4 L4-0138 (TRIAGE #35): a pass needs drawn content
import buildvariant   # lab 4 L4-0139: xcode vs linux-built bundles of one app
from secret_sweep import read_regular, replace_regular   # SEC-H2: run-folder files by descriptor, never through a link

R = Path('/run/ios-linux-lab-1000')
ENV = dict(os.environ, OS_ACTIVITY_MODE='disable')
ENV.pop('FROSTLINE_DEVICE', None)
CLI = {'path': 'frostline', 'single': False, 'state': None, 'mode': None}   # single-device mode (L4-0103)
# canon4.15: canon's launcher answers which variant tokens it accepts (launch.py --check-variant)
LAUNCHER = Path(os.environ.get('FROSTLINE_LAUNCHER') or (Path(os.environ.get('FROSTLINE_HOME') or '/run/ios-linux-lab-1000/frostline-canon3') / 'stack/runner/launch.py'))
_VCHECK = {}


AUTO_ALLOW_ALERTS = False   # canon4.24: run.py --auto-allow-alerts

# tenancy P1 (#1879): on a one-person box the core runs in the account's launcher namespace and answers its paths as that
# namespace names them. Outside it, where the board runs, the same folder is the account's own state folder.
NS_STATE = '/var/lib/frostline'
CORE_UNIT = Path('/etc/systemd/user/frostline-core.service')


def in_namespace():
    """True when the installed core runs under the kit's launcher (the test cli/local/namespace.go makes)"""
    try:
        return 'frostline_launch.py core' in CORE_UNIT.read_text(errors='replace')
    except OSError:
        return False


def host_path(path):
    """PATH as the core answered it -> the same file as this process sees it. Unmapped, the canary board of 12-02 read the
    team state a migrated box still holds at /var/lib/frostline: no app run was found, so no native fault was counted and
    every hosted tap failed with 'no app run to read the hit test from'."""
    s = str(path or '')
    if (s != NS_STATE and not s.startswith(NS_STATE + '/')) or not in_namespace():
        return path
    return (ENV.get('FROSTLINE_STATE') or os.path.expanduser('~/.local/state/frostline')) + s[len(NS_STATE):]


def canon_variant(v):
    """canon4.15: the tokens of V this canon accepts. A lab-only token (another lab's bisect core, a feature canon does not
    have) is dropped and reported instead of failing every launch."""
    if not v:
        return {'accepted': '', 'dropped': []}
    if v not in _VCHECK:
        try:
            p = subprocess.run([sys.executable, '-B', str(LAUNCHER), '--check-variant', v], capture_output=True, text=True, timeout=30, env=ENV)
            _VCHECK[v] = json.loads(p.stdout.strip().splitlines()[-1])
        except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
            # canon4.17 (lab 4 turn 29 note): a normal error, so the worker writes a runner-error row for this app (SystemExit
            # passed its `except Exception` and the app vanished from the results without a row)
            raise RuntimeError("scoreboard: canon's variant check failed (%s --check-variant); set FROSTLINE_LAUNCHER to a canon "
                               "stack/runner/launch.py" % LAUNCHER)
    return _VCHECK[v]


def load_registry(path):
    """The app registry with its roots filled in: a string that starts `$NAME/` takes the directory `"roots"` gives NAME,
    so the registry names each lab folder once. A name `"roots"` does not have is refused."""
    doc = json.loads(Path(path).read_text())
    roots = doc.get('roots') or {}

    def fill(value):
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        if isinstance(value, list):
            return [fill(v) for v in value]
        if isinstance(value, str) and (m := re.match(r'\$([A-Z][A-Z0-9_]*)/', value)):
            if m[1] not in roots:
                raise ValueError('%s: %r names $%s, which "roots" does not define' % (path, value, m[1]))
            return roots[m[1]].rstrip('/') + value[m.end() - 1:]
        return value
    return dict(doc, apps=fill(doc['apps']))


def reroot(app, root):
    """canon4.15 --app-root: the board's own copy of a bundle, ROOT/<name>/**/<bundle dir name>, comes before the registry's
    path: the registry names the lab's working folders, which other rounds write into (the 12-02 board launched lab4/apps-in's
    Bitwarden, rewritten by an old secret scrub, once the board's account could read it; the board member never could). Without
    such a copy the registry's path stands."""
    def copy_of(path):
        hits = sorted(Path(root, app['name']).rglob(Path(path).name)) if Path(root, app['name']).is_dir() else []
        return next((str(h) for h in hits if (h / 'Info.plist').is_file()), None)
    inst = app.get('installed') or {}
    if inst.get('app') and root:   # canon4.16: the installed block too
        ih = copy_of(inst['app'])
        if ih:
            app = dict(app, installed=dict(inst, app=ih, app_registry=inst['app']))
    p = app.get('app')
    if not p or not root:
        return app
    own = copy_of(p)
    if own:
        return dict(app, app=own, app_registry=p)
    if os.path.exists(p):   # os.path: an unreadable path counts as missing
        return app
    hits = []
    if Path(root, app['name']).is_dir():
        # lab 4 L4-0147: a fresh wave is registered before its bundles land, so the registry's bundle name is the expected one.
        # When ROOT/<name> holds exactly ONE top-level .app (not one nested in another bundle), that is the build: use it, flagged.
        tops = [h for h in sorted(Path(root, app['name']).rglob('*.app')) if (h / 'Info.plist').is_file()
                and not any(q.suffix == '.app' for q in h.relative_to(Path(root, app['name'])).parents if str(q) != '.')]
        if len(tops) == 1:
            return dict(app, app=str(tops[0]), app_registry=p, app_by_dir=True)
    return dict(app, app_missing=p)


CLOCK = re.compile(r'^\d{1,2}:\d{2}$')
SIGNALS = {129: 'SIGHUP', 131: 'SIGQUIT', 132: 'SIGILL', 133: 'SIGTRAP', 134: 'SIGABRT', 135: 'SIGEMT', 136: 'SIGFPE',
           137: 'SIGKILL', 138: 'SIGBUS', 139: 'SIGSEGV', 140: 'SIGSYS', 141: 'SIGPIPE'}
STATUS_BAR_PX = 54   # points; screenshots are 402x874


ADDED = {}   # canon4.16: installed-block apps added this run (name -> add result); L4-0136: every app, before the run


def board_devices(count):
    return ['d%d' % (i + 1) for i in range(count)]


def add_all(registry, how):
    """lab 4 L4-0136: `frostline app add PATH --name NAME --no-warm` for every app with a build, one at a time before any launch, so
    each attempt launches the added copy by name (`up NAME`) and replays its first-touch order record. Before, the scoreboard
    launched every app but the lab's React Native app by its source path (`up --app PATH`), whose order key never has a record (MEASURED lab 4
    turn 36). `add` keeps a build that is already added unchanged (no copy: the record's file identities stay), so this costs a
    stat walk per app after the first run. A missing record is queued by the launch and recorded by the background pass after
    the run (L4-0133/L4-0136). An app whose add fails launches by path, flagged."""
    if how != 'name':
        return {'mode': 'path'}
    t0, rows = time.time(), {}
    dev = TRUST_DEVICES[0] if TRUST_DEVICES else 'd1'
    for app in registry:
        inst = app.get('installed') if not app.get('app') else None
        src = app.get('app') or (inst or {}).get('app')
        if not src or app.get('app_missing') or app['name'] in ADDED:
            continue
        r = fl(dev, ['app', 'add', src, '--name', app['name'], '--no-warm', *keep_copies()], 900)   # #1334: launch options go to up (or rn up), never add
        ADDED[app['name']] = r
        rows[app['name']] = ('kept' if r.get('unchanged') else 'copied') if r.get('ok') else 'failed: %s' % (r.get('message') or r.get('error') or '')[:120]
    return {'mode': 'name', 'add_s': round(time.time() - t0, 1), 'added': rows,
            'copied': sorted(k for k, v in rows.items() if v == 'copied'), 'failed': sorted(k for k, v in rows.items() if v.startswith('failed'))}
GATE = diskaware.ColdGate()   # L4-0128: off unless --cold-max


_CLI_HELP = {}


def cli_has(option, verb='up'):
    """canon4.25: whether this CLI's VERB takes OPTION (an older installed kit has no --clear-state, no `app add --keep`)."""
    if verb not in _CLI_HELP:
        try:
            _CLI_HELP[verb] = subprocess.run([CLI['path'], *verb.split(), '--help-all'], capture_output=True, text=True, timeout=60, env=ENV).stdout
        except (OSError, subprocess.TimeoutExpired):
            _CLI_HELP[verb] = ''
    return option in _CLI_HELP[verb]


def keep_copies():
    """#2320: an add removes older copies of the same bundle id beyond two; the board's named apps (dime and dime-adhoc) all stay."""
    return ['--keep', 'all'] if cli_has('--keep', 'app add') else []


INPUTS = ('tap', 'type', 'swipe', 'key', 'gesture')


def fl(dev, args, timeout, stdin=None):
    """one CLI call, its JSON reply. An input settles in the call (--settle, on a kit that has it): the board reads what it did
    and times it as the Mac's XCTest step, which settles before it returns"""
    t = time.time()
    if args and args[0] in INPUTS and cli_has('  --settle ', 'tap'):
        args = [args[0], '--settle', *args[1:]]
    try:
        pre = [CLI['path']] if CLI['single'] else [CLI['path'], '--device', dev]
        p = subprocess.run(pre + [str(a) for a in args], capture_output=True, text=True, input=stdin,
                           timeout=max(5, timeout), env=ENV)
        try:
            out = json.loads(p.stdout)
        except ValueError:
            out = {'ok': False, 'error': 'no-json', 'raw': p.stdout[-300:], 'stderr': p.stderr[-300:]}
        out['_rc'] = p.returncode
    except subprocess.TimeoutExpired:
        out = {'ok': False, 'error': 'call-timeout'}
    out['_s'] = round(time.time() - t, 2)
    return out



RN_FRONTS = {}   # device -> the attached `frostline rn up` front (#1334): it lives as long as the device session


def rn_up_argv(dev, name, port, launch, up_args):
    """`frostline rn up NAME --port P --minutes M` with the board's other `up` options as --up-option=--flag[=value]"""
    out, words, i = [], list(map(str, up_args[1:])), 0
    while i < len(words):
        flag = words[i]
        if flag == '--minutes':
            i += 2
            continue
        if flag.startswith('--app-arg='):
            out.append(flag)
            i += 1
            continue
        if i + 1 < len(words) and not words[i + 1].startswith('--'):
            out.append('--up-option=%s=%s' % (flag, words[i + 1]))
            i += 2
        else:
            out.append('--up-option=' + flag)
            i += 1
    device = [] if CLI['single'] else ['--device', dev]
    return [CLI['path'], *device, 'rn', 'up', name, '--attach', '--port', str(port), '--minutes', str(int(launch['minutes']))] + out


def rn_front_env():
    """the environment of the `rn up` front: the board's, and on a one-person box the account's own laptop login to its serve
    (FROSTLINE_BOARD_RN_CONFIG, canary/rn-login.sh), given to this front alone: the board's other calls stay the box's"""
    env = dict(ENV, FROSTLINE_BIN=CLI['path'])
    if ENV.get('FROSTLINE_BOARD_RN_CONFIG'):
        env.update(FROSTLINE_CONFIG=ENV['FROSTLINE_BOARD_RN_CONFIG'], FROSTLINE_CONTEXT='canary-rn')
    return env


def rn_up(dev, name, port, launch, up_args, timeout, stderr_path):
    """start the attached front and answer like fl(): its first stdout line is the launch reply"""
    t = time.time()
    rn_reap(dev)
    try:
        with stderr_path.open('w') as errors:
            p = subprocess.Popen(rn_up_argv(dev, name, port, launch, up_args), stdout=subprocess.PIPE, stderr=errors,
                                 stdin=subprocess.DEVNULL, text=True, env=rn_front_env())
    except OSError as e:
        return {'ok': False, 'error': 'rn-front', 'message': str(e), '_s': 0.0}
    RN_FRONTS[dev] = p
    line = []
    reader = threading.Thread(target=lambda: line.append(p.stdout.readline()), daemon=True)
    reader.start()
    reader.join(max(5, timeout))
    try:
        out = json.loads(line[0]) if line and line[0].strip() else {'ok': False, 'error': 'rn-front', 'message': 'no launch reply'}
    except ValueError:
        out = {'ok': False, 'error': 'no-json', 'raw': line[0][-300:]}
    out['_s'] = round(time.time() - t, 2)
    return out


def rn_reap(dev):
    p = RN_FRONTS.pop(dev, None)
    if p is None:
        return
    try:
        p.wait(timeout=30)   # `down` ends the session, and the front with it
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
    finally:
        p.stdout.close()


def session(dev):
    """the device's session record, as `frostline status` reports it (the session store is the core's)"""
    out = fl(dev, ['status'], 20)
    return out if out.get('ok') is not False else {}


def own_app_run(run):
    """This session's native app run: RUN/run/launch.stdout names the controller, whose app.stdout names the run (the
    same rule as frostline's own_app_run, L4-0097)."""
    try:
        m = re.search(r'"controller": "([^"]+)"', (Path(host_path(run)) / 'run' / 'launch.stdout').read_text(errors='replace'))
        p = Path(host_path((Path(host_path(m.group(1))) / 'app.stdout').read_text(errors='replace').splitlines()[0].strip()))
        return str(p) if p.is_dir() else None
    except (OSError, AttributeError, IndexError, KeyError, ValueError, TypeError):
        return None


def newest_app_run(t0):
    """Single-device mode only (one session at a time): the newest app run under the CLI's own state root since t0."""
    try:
        root = Path(host_path(CLI['state']) or R) / 'launch/r'
        c = [p for p in root.iterdir() if p.is_dir() and p.stat().st_mtime >= t0 - 2 and (p / 'stderr.log').exists()]
        return str(max(c, key=lambda p: p.stat().st_mtime)) if c else None
    except OSError:
        return None


def read_log(path, cap=64 << 20):
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2)
            n = f.tell()
            f.seek(max(0, n - cap))
            return f.read()
    except OSError:
        return b''


def app_logs(app_run):
    if not app_run:
        return b''
    return read_log(Path(app_run, 'stderr.log')) + b'\n' + read_log(Path(app_run, 'stdout.log'), 8 << 20)


def faults(log):
    return log.count(b'darling: native-fault tid=') if log else None


SIGS = [(re.compile(rb"Terminating app due to uncaught exception '([^']+)', reason: '([^\n]{0,160})"),
         lambda m: 'uncaught %s: %s' % (m.group(1).decode(errors='replace'), m.group(2).decode(errors='replace').rstrip("'"))),
        (re.compile(rb'Assertion failure in ([^\n]{0,200})'),
         lambda m: 'assertion: ' + re.sub(r'<CFString 0x[0-9a-f]+ \[0x[0-9a-f]+\]>\{contents = "([^"]*)"\}', r'\1',
                                          m.group(1).decode(errors='replace'))[:160]),
        (re.compile(rb'Fatal error: ([^\n]{0,160})'), lambda m: 'Swift fatal error: ' + m.group(1).decode(errors='replace')),
        (re.compile(rb'Library not loaded: (\S+)'), lambda m: 'dyld: library not loaded ' + m.group(1).decode(errors='replace')),
        (re.compile(rb"Could not cast value of type '([^']+)' \([^)]*\) to '([^']+)'"),
         lambda m: 'Swift cast failed: %s to %s' % (m.group(1).decode(errors='replace'), m.group(2).decode(errors='replace'))),
        (re.compile(rb'frostline-oslog type=\w+ n=\d+ image=(\S+) msg=([^\n]{0,120}exiting)'),
         lambda m: 'system-framework exit: %s: %s' % (m.group(1).decode(errors='replace'), m.group(2).decode(errors='replace')))]


def classify(log):
    """The first app-side failure signature in the app's own logs, then the exit signal."""
    if not log:
        return None
    hits = []
    for rx, fmt in SIGS:
        m = rx.search(log)
        if m:
            hits.append((m.start(), re.sub(r'\s*mono_us=\d+', '', fmt(m))))
    st = re.search(rb'darling: exit-trace status=(\d+)', log)
    sig = None
    if st:
        code = int(st.group(1))
        sig = SIGNALS.get(code, 'exit status %d' % code)
    if not sig:
        rc = re.search(rb'linux-display real-child pid=\d+ waited=\d+ status=([0-9a-f]+)', log)   # wait status in hex (linux_child.c %x)
        if rc:
            status = int(rc.group(1), 16)
            sig = 'exit(%d)' % (status >> 8) if status & 0x7f == 0 else 'signal %d' % (status & 0x7f)
    if hits:
        return min(hits)[1] + (' (%s)' % sig if sig else '')
    if sig:
        return '%s, no app message' % sig
    return None


# ---- pixels ---------------------------------------------------------------------------------------------------
def point_size(size):
    return (874.0, 402.0) if size[0] > size[1] else (402.0, 874.0)


def pixstats(png, region=None):
    try:
        from PIL import Image
        im = Image.open(png).convert('RGB')
    except Exception as e:   # noqa: BLE001
        return {'error': str(e)[:120]}
    w, h = im.size
    top = 0 if w > h else int(h * STATUS_BAR_PX / 874)
    if region:   # points (= pixels at 1x on 402x874)
        x, y, rw, rh = region
        pw, ph = point_size((w, h))
        sx, sy = w / pw, h / ph
        im = im.crop((int(x * sx), int(y * sy), int((x + rw) * sx), int((y + rh) * sy))).resize((60, 120))
    else:
        im = im.crop((0, top, w, h)).resize((60, 120))
    q = [(r >> 4, g >> 4, b >> 4) for r, g, b in im.getdata()]
    counts = {}
    for c in q:
        counts[c] = counts.get(c, 0) + 1
    dom = max(counts.values()) / len(q)
    return {'colors': len(counts), 'dominant': round(dom, 3), 'blank': dom >= 0.985}


def diff_pct(a, b, region=None, rgb=False):
    """L4-0152: rgb=True compares colour (the largest channel difference): a greyscale-to-colour fade keeps the luminance
    (Bananas' start: 3% changed in luminance, MEASURED t53)"""
    try:
        from PIL import Image, ImageChops
        ia, ib = Image.open(a).convert('RGB' if rgb else 'L'), Image.open(b).convert('RGB' if rgb else 'L')
        landscape = ia.size[0] > ia.size[1]
        if region:   # points in the screenshot's interface orientation
            pw, ph = point_size(ia.size)
            sx, sy = ia.size[0] / pw, ia.size[1] / ph
            box = (int(region[0] * sx), int(region[1] * sy), int((region[0] + region[2]) * sx), int((region[1] + region[3]) * sy))
            ia, ib = ia.crop(box).resize((60, 60)), ib.crop(box).resize((60, 60))
        else:
            ia, ib = ia.resize((100, 218)), ib.resize((100, 218))
    except Exception:   # noqa: BLE001
        return None
    d = ImageChops.difference(ia, ib)
    if rgb:
        r_, g_, b_ = d.split()
        d = ImageChops.lighter(ImageChops.lighter(r_, g_), b_)
    d = d.getdata()
    top = 0 if region or landscape else int(218 * STATUS_BAR_PX / 874) * 100   # skip the status bar (clock)
    vals = list(d)[top:]
    return round(100.0 * sum(1 for v in vals if v > 24) / len(vals), 2)


# ---- tree -----------------------------------------------------------------------------------------------------
def compact_rows(nodes):
    """the visible named rows of a `look --raw` node list: label (or text, or id), centre, frame, button, and the hit fields of a
    covered node (what the removed `look --raw --compact` listed, now read from the raw nodes)"""
    out = []
    for n in nodes or []:
        name = n.get('label') or n.get('text') or n.get('id')
        if not n.get('vis') or not name:
            continue
        row = {'i': n.get('i'), 'label': name, 'c': n.get('c'), 'f': n.get('f'), 'button': n.get('button', False)}
        if n.get('hit') is False:
            row.update({k: n[k] for k in ('hit', 'hit_by', 'hit_by_cls') if k in n})
        for k in ('synthetic', 'process'):
            if n.get(k):
                row[k] = n[k]
        out.append(row)
    return out


def tree(dev, adir=None, tag=None, timeout=60, raw=False, all_nodes=False, hit=False):
    # lab 4 L4-0145: a diagnostic {"ui_tree": TAG, "raw": true[, "all": true]} keeps the observer's own node records (class,
    # frame, traits, ax) instead of the compact rows; `look --raw` is the one read, the compact rows are made from it here
    r = fl(dev, ['look', '--raw'], timeout)
    if r.get('ok') and not (raw or all_nodes):
        r = dict(r, nodes=compact_rows(r.get('nodes')))
    if r.get('ok') and adir and tag:
        (adir / ('%s.tree.json' % tag)).write_text(json.dumps(r.get('nodes'), indent=1))
    return r


def find(dev, label, contains=False, wait=0, timeout=60, count=1, drawn_in=None):
    """The visible nodes labelled LABEL, polled for up to WAIT seconds: {'ok': True, 'matches': [rows]} or the not-found failure
    with the labels on screen ('visible'). It holds what the removed `find` and `tap-label --drawn` did and `wait` and `tap` do
    not (#1952): a node's label, text or identifier equal to LABEL, else containing it (3 or more characters); the text just
    typed counts; with `drawn_in` (a folder for the screenshot) a match must also be drawn, by ink in its frame or by OCR (L4-0138)."""
    end = time.time() + float(wait or 0)
    want = fold_label(label)
    while True:
        t = tree(dev, None, None, min(60, max(5, timeout)), raw=True)
        nodes = [n for n in t.get('nodes') or [] if n.get('vis') and n.get('c')]
        rows = compact_rows(nodes)

        def named(match):
            return compact_rows([n for n in nodes if any(match(fold_label(n[k])) for k in ('label', 'text', 'id') if n.get(k))])

        hits = named((lambda name: want in name) if contains else (lambda name: name == want))
        if not hits and not contains and len(want) >= 3:
            hits = named(lambda name: want in name)
        error = 'no visible node labelled %r' % label
        if hits and drawn_in is not None:
            inked = [n for n, ink in zip(hits, shot_drawn(dev, drawn_in, hits)) if ink is not False]
            if not inked and not ocr_has(dev, label):
                error = '%r is in the look --raw but not drawn' % label
                hits = []
            else:
                hits = inked or hits
        if len(hits) >= count:
            return {'ok': True, 'matches': hits}
        if not t.get('ok') or time.time() >= end:
            if hits:
                error = '%d visible match(es) for %r, want %d' % (len(hits), label, count)
            return {'ok': False, 'error': t.get('error') or 'not-found', 'message': t.get('message') or error,
                    'matches': hits, 'visible': [n['label'] for n in rows][:60]}
        time.sleep(0.4)


def tree_stats(nodes):
    labels = [n['label'] for n in nodes if n.get('label') and not CLOCK.match(n['label'].strip())]
    inter = {(n['label'], tuple(n.get('c') or ())) for n in nodes if n.get('button')}
    return {'labels': len(set(labels)), 'interactive': len(inter), 'sample': sorted(set(labels))[:12]}


def has_label(nodes, want, contains=True):
    return bool(find_label(nodes, want, contains))


# lab 4 L4-0135: as the CLI's fold_label (typographic quotes and no-break spaces compare as plain ones)
LABEL_FOLD = str.maketrans({'\u2018': "'", '\u2019': "'", '\u201a': "'", '\u201b': "'", '\u2032': "'", '\u02bc': "'",
                            '\u201c': '"', '\u201d': '"', '\u201e': '"', '\u201f': '"', '\u2033': '"',
                            '\u00a0': ' ', '\u2007': ' ', '\u2009': ' ', '\u202f': ' '})


def fold_label(x):
    return str(x).translate(LABEL_FOLD).casefold().strip()


def find_label(nodes, want, contains=True):
    w = fold_label(want)
    for n in nodes:
        v = fold_label(n.get('label') or '')
        if (v == w or (contains and w in v)) and n.get('c'):
            return n
    return None


def pick_label(nodes, want, contains=False):
    """lab 4 L4-0148: the node a tap on WANT should hit, chosen as the CLI's tap chooses (canon cmd_tap_label): exact
    (casefold) matches first, button nodes preferred, then the topmost = the LAST in window-level / subview order. find_label
    returns the FIRST match, i.e. the bottom-most: with a sheet or an action sheet up, that is the control UNDER it, and the tap
    lands on the dimming view (MEASURED t49-w5f-a: Kodi's exact "Play" hit the nav bar's Play under the action sheet, the sheet
    was cancelled and Player.Open never sent; Vocable's exact "Back" hit the phrase pager's Back, not the category chevron;
    ScriptWidget's "Run Preview" hit the toolbar host whose frame spans Run Preview AND Create Widget, and created the widget)"""
    w = fold_label(want)
    hits = [n for n in nodes if n.get('c') and fold_label(n.get('label') or '') == w]
    if not hits and contains:
        hits = [n for n in nodes if n.get('c') and w in fold_label(n.get('label') or '')]
    if not hits:
        return None
    hits = [n for n in hits if n.get('hit') is not False] or hits   # lab 2 t115: as tap, a covered match last
    buttons = [n for n in hits if n.get('button')]
    return (buttons or hits)[-1]


# ---- usable ---------------------------------------------------------------------------------------------------
def usable_check(dev, u, adir, deadline):
    """Poll: screenshot + tree until every configured check passes or the wait runs out. Returns (ok, detail)."""
    t0 = time.time()
    end = min(deadline, t0 + float(u.get('wait_s', 30)))
    detail = {}
    history = []   # fix-ax-usable: each poll's reason, so a re-poll is attributed (only the last poll's detail was kept)
    k = 0
    while True:
        k += 1
        shot = adir / 'usable.png'
        s = fl(dev, ['look', '--out', shot], 60)
        t = tree(dev, adir, 'usable')
        if not t.get('ok') and t.get('error') == 'gone':
            return False, dict(detail, why='crashed after first UI', polls=k)
        px = pixstats(shot) if s.get('ok') else {'error': s.get('message') or s.get('error')}
        nodes = t.get('nodes') or []
        ts = tree_stats(nodes)
        why = []
        if px.get('blank'):
            why.append('blank screen (%.1f%% one colour)' % (100 * px['dominant']))
        if not t.get('ok'):
            why.append('look --raw failed: %s' % (t.get('error') or '?'))
        spl = [x for x in u.get('splash_labels', []) if has_label(nodes, x)]
        if spl:
            why.append('splash/loading still shown: %s' % ', '.join(spl))
        if u.get('any_label') and not any(has_label(nodes, x) for x in u['any_label']):
            why.append('none of the expected labels %s' % u['any_label'][:4])
        if ts['interactive'] < int(u.get('min_interactive', 0)):
            why.append('%d interactive elements < %d' % (ts['interactive'], u['min_interactive']))
        if ts['labels'] < int(u.get('min_labels', 0)):
            why.append('%d labels < %d' % (ts['labels'], u['min_labels']))
        if u.get('min_colors') and px.get('colors', 0) < int(u['min_colors']):
            why.append('%s colours < %d (splash-like)' % (px.get('colors'), u['min_colors']))
        if why and t.get('ax_skipped'):   # lab 4 L4-0133: the tree read skipped slow AX containers (TRIAGE #25 was this)
            why.append('look --raw skipped %d slow AX container(s): %s' % (t['ax_skipped'], ', '.join((t.get('ax_slow') or [])[:3])[:120]))
        detail = {'pixels': px, 'tree': ts, 'polls': k, 'why': '; '.join(why) or None, 'history': history}
        if not why:
            # L4-0126: the verdict is the tree's, but the kept frame should not be mid-transition (a fade-in or a splash
            # cross-fade caught 1 poll in: Bluesky, Bitwarden). Wait up to 4 s for 1.2 s without a frame change, then
            # re-take usable.png. An animated screen (a game) just times out and keeps the later frame.
            ws = fl(dev, ['wait', '--still', '--ms', 1200, '--timeout', 4], 15)
            poll = adir / 'usable.poll.png'
            try:
                shot.replace(poll)
            except OSError:
                poll = None
            s2 = fl(dev, ['look', '--out', shot], 60)
            detail['frame'] = ('settled' if ws.get('ok') else 'unsettled') if s2.get('ok') else 'poll'
            # L4-0138 (TRIAGE #35): the tree is the app's accessibility model, which exists whether or not anything was drawn.
            # Habo and Open Food Facts passed on their onboarding labels while the poll caught the launch image; the settled
            # frame was white (MEASURED, canon4.20 c420-1/2). The settled frame must have content below the status bar, and
            # when the tree has labels on screen, at least one of them must have ink in its frame.
            # fix-ax-usable: the tree's frames are those of the poll's moment; on an animated screen (a game) the settled frame is
            # up to 4 s later and moving labels are elsewhere, so a label with ink in the poll frame counts as drawn too
            dw = drawn_verdict(shot if s2.get('ok') else None, nodes, poll if s.get('ok') else None)
            if poll is not None:
                try:
                    poll.unlink()
                except OSError:
                    pass
            detail['drawn'] = dw
            if dw.get('why') is None:
                return True, detail
            detail['why'] = dw['why']
        history.append({'t': round(time.time() - t0, 2), 'labels': ts['labels'], 'sample': ts['sample'][:3], 'why': detail['why'], 'frame': detail.get('frame')})
        if time.time() + 3 >= end:
            return False, detail
        time.sleep(3)


PIXEL_INSTALL = 'sudo apt install python3-pil python3-numpy'


def missing_pixel_modules():
    """lab 4 t90: Pillow (every drawn/colour/diff check) and numpy (frame motion and geometry checks) are host packages the
    installer adds; a clean box without them must fail the flow up front with the fix, not pass checks it could not run"""
    import importlib.util
    return [n for m, n in (('PIL', 'Pillow (python3-pil)'), ('numpy', 'numpy (python3-numpy)')) if importlib.util.find_spec(m) is None]


def drawn_verdict(png, nodes, poll=None):
    """L4-0138: {'blank', 'dominant', 'labels', 'drawn', 'why'}: why is None when the frame shows drawn content. Frames are the
    picture's interface orientation (fix-ax-usable: a landscape app's were mapped on portrait, so its labels never had ink).
    poll: the frame taken with the tree, whose label ink counts too (the settled frame of an animated screen is seconds later)."""
    if png is None or not Path(png).exists():
        return {'why': 'no settled frame to check for drawn content'}
    try:
        blank, dom = drawn.frame_blank(png, upright=True)
        sm = drawn.summary(png, nodes, CLOCK, upright=True)
        if sm['labels'] and not sm['drawn'] and poll is not None and Path(poll).exists():
            sp = drawn.summary(poll, nodes, CLOCK, upright=True)
            if sp['drawn']:
                sm = dict(sm, drawn=sp['drawn'], drawn_in='poll frame')
    except ImportError as e:
        return {'why': 'drawn check failed: %s (%s)' % (str(e)[:60], PIXEL_INSTALL)}
    except Exception as e:   # noqa: BLE001
        return {'why': 'drawn check failed: %s' % str(e)[:80]}
    out = {'blank': blank, 'dominant': dom, 'labels': sm['labels'], 'drawn': sm['drawn'], 'why': None}
    if sm.get('drawn_in'):
        out['drawn_in'] = sm['drawn_in']
    if blank:
        out['why'] = 'not drawn: the settled frame is %.1f%% one colour' % (100 * dom)
    elif sm['labels'] and not sm['drawn']:
        out['why'] = 'not drawn: none of the %d labels on screen has ink in its frame (%s)' % (sm['labels'], ', '.join(sm['undrawn_sample'][:3])[:80])
    return out


def shot_drawn(dev, adir, nodes):
    """L4-0138: [True | False | None] per node: ink in its frame on a fresh screenshot (None: no frame on screen)"""
    cur = adir / ('_dw-%d.png' % int(time.time() * 1000))
    try:
        if not fl(dev, ['look', '--out', cur], 60).get('ok'):
            return [None] * len(nodes)
        im = drawn._image(cur)
        return [drawn.drawn(None, n, im, upright=True) for n in nodes]
    except Exception:   # noqa: BLE001
        return [None] * len(nodes)
    finally:
        try:
            cur.unlink()
        except OSError:
            pass


def shot_ink(dev, adir, node):
    """lab 2 C101: {drawn, ink, px, dominant, frame} of one node's box on a fresh screenshot (None: no screenshot)"""
    cur = adir / ('_dk-%d.png' % int(time.time() * 1000))
    try:
        if not fl(dev, ['look', '--out', cur], 60).get('ok'):
            return None
        im = drawn._image(cur)
        r = drawn.ink(None, node.get('f'), im, upright=True)
        b = drawn._box(im, node.get('f'), upright=True)
        dom = None
        if b:
            counts = {}
            for p in im.crop(b).getdata():
                q = (p[0] >> 4, p[1] >> 4, p[2] >> 4)
                counts[q] = counts.get(q, 0) + 1
            q = max(counts, key=counts.get)
            dom = ['#%02x%02x%02x' % tuple((c << 4) + 8 for c in q), round(counts[q] / float(sum(counts.values())), 3)]
        return {'drawn': bool(r) and r[0] >= drawn.INK_MIN and r[1] >= drawn.INK_PX, 'ink': r[0] if r else None,
                'px': r[1] if r else None, 'dominant': dom, 'frame': node.get('f')}
    except Exception:   # noqa: BLE001
        return None
    finally:
        try:
            cur.unlink()
        except OSError:
            pass


def ocr_has(dev, label):
    return bool(fl(dev, ['_ocr', '--text', label, '--contains'], 60).get('ok'))


# ---- steps ----------------------------------------------------------------------------------------------------
SCREEN_H, FOLD_MARGIN = 874, 100   # points (screenshots are 402x874); a tab bar / home indicator covers the bottom ~90


def scroll_into_view(dev, label, contains, t_end, tries=4):
    """lab 4 L4-0151: {"tap_label": L, "scroll": true}: when the node the tap would hit (pick_label) is under the fold or behind
    the bottom bar (or above the nav bar), swipe it toward mid-screen first, slowly (no fling), up to TRIES times. A list
    whose order depends on server state needs it: Streamyfin's "Frostline Test Pattern" tile was at y 860 of 874 after
    Swiftfin had played a clip on the shared Jellyfin user (MEASURED t52-lb, both builds). Returns the swipes made."""
    for i in range(tries):
        t = tree(dev, None, None, min(60, max(5, t_end - time.time())))
        n = pick_label(t.get('nodes') or [], label, contains) if t.get('ok') else None
        if n is None or not n.get('f'):
            return i
        top, bot = n['f'][1], n['f'][1] + n['f'][3]
        if top >= STATUS_BAR_PX + 44 and bot <= SCREEN_H - FOLD_MARGIN:
            return i
        dy = max(-450, min(450, (top + min(bot, top + 200)) / 2 - SCREEN_H / 2))
        y1 = 650 if dy > 0 else 250
        fl(dev, ['swipe', 201, y1, 201, round(y1 - dy), 700], min(30, max(5, t_end - time.time())))
        time.sleep(1.2)
    return tries


def _hold_s(st):
    """L4-0155: the longest time a key step keeps keys down, in s (for its CLI timeout)."""
    import re as _re
    vals = [str(st.get('hold') or 0)] + _re.findall(r'-([0-9.]+(?:ms|s)?)', str(st.get('key_timeline') or ''))
    out = 0.0
    for x in vals:
        m = _re.fullmatch(r'([0-9.]+)(ms|s)?', x.strip())
        if m:
            out = max(out, float(m.group(1)) * (1 if m.group(2) == 's' else 0.001))
    return out * max(1, int(st.get('count') or 1))


def _app_ms(value):
    """A hold as the whole ms of app time `--hold-ms` takes (600, "800ms", "20s", "app:20s"), or 0 for a form it cannot read:
    never turn such a form into a hold of nothing."""
    return int(round(_hold_s({'hold': str(value).strip().removeprefix('app:')}) * 1000))


def run_step(dev, st, adir, remaining):
    """One step, with two generic retries for input sent while the screen is still settling:
    a tap/tap_label with "until": LABEL is re-sent (up to "tries", default 3) until LABEL is visible within "until_wait"
    (default 6 s); a type with "focus": LABEL taps that field first and retries when nothing has focus."""
    k = next(iter(st))
    t_end = time.time() + remaining
    if k == 'tap_label' and st.get('scroll'):   # L4-0151
        st = dict(st, scrolled=scroll_into_view(dev, st['tap_label'], st.get('contains', False), t_end))
    if k in ('tap', 'tap_label') and st.get('until'):
        tries = int(st.get('tries', 3))
        for i in range(tries):
            r = _run_step(dev, st, adir, t_end - time.time())
            if not r['ok'] and k == 'tap_label' and i:   # the label left the screen: the earlier tap may have worked
                r = dict(r, ok=True, error=None)
            c = find(dev, st['until'], False, st.get('until_wait', 6), min(30, max(5, t_end - time.time())))
            if c.get('ok'):
                return dict(r, ok=r['ok'], tries=i + 1)
            if t_end - time.time() < 10:
                break
        return dict(r, ok=False, tries=i + 1, error='%r not shown after %d tries' % (st['until'], i + 1))
    if k in ('swipe', 'swipe_label') and st.get('until'):
        # lab 4 L4-0142: a swipe re-sent (up to "tries", default 4) until LABEL is visible within "until_wait" (default 3 s).
        # Flick momentum varies with load: Wikipedia's two fixed swipes back to the article's top left it at "History", the
        # lead's link off the screen (MEASURED t43-b first try)
        tries = int(st.get('tries', 4))
        for i in range(tries):
            c = find(dev, st['until'], False, 0, 30)
            if c.get('ok'):
                return {'step': k, 'arg': st[k], 'ok': True, 'tries': i, 'error': None}
            r = _run_step(dev, st, adir, t_end - time.time())
            c = find(dev, st['until'], False, st.get('until_wait', 3), min(30, max(5, t_end - time.time())))
            if c.get('ok'):
                return dict(r, ok=True, tries=i + 1)
            if t_end - time.time() < 10:
                break
        return dict(r, ok=False, tries=i + 1, error='%r not shown after %d swipes' % (st['until'], i + 1))
    if k in ('tap', 'tap_label') and st.get('until_gone'):
        # canon4.21: the mirror of "until": re-sent (up to "tries", default 3) while LABEL is still visible after
        # "until_wait" (default 6 s). A coach mark or tooltip over the screen takes the first tap to dismiss itself, as on a
        # device (Bluesky's composer "Psst!" hint over Publish: MEASURED canon4.20 r5/r7, the tap returned ok, the composer
        # stayed with the hint on screen)
        tries, gone = int(st.get('tries', 3)), st['until_gone']
        for i in range(tries):
            r = _run_step(dev, st, adir, t_end - time.time())
            if not r['ok'] and k == 'tap_label' and i:   # the label left the screen: the earlier tap worked
                r = dict(r, ok=True, error=None)
            end = time.time() + float(st.get('until_wait', 6))
            while True:
                t = tree(dev, None, None, min(60, max(5, t_end - time.time())))
                if t.get('ok') and not has_label(t.get('nodes') or [], gone):
                    return dict(r, tries=i + 1)
                if time.time() >= end or not t.get('ok'):
                    break
                time.sleep(1)
            if t_end - time.time() < 10:
                break
        return dict(r, ok=False, tries=i + 1, error='%r still shown after %d tries' % (gone, i + 1))
    if k == 'type' and st.get('focus'):
        for i in range(int(st.get('tries', 3))):
            f = fl(dev, ['tap', st['focus'], '--wait', 5], min(30, max(5, t_end - time.time())))
            time.sleep(1.0)
            r = _run_step(dev, st, adir, t_end - time.time())
            if r['ok'] or 'confirmed_chars' in r or t_end - time.time() < 10:
                return dict(r, tries=i + 1, focus_tap=bool(f.get('ok')))
            time.sleep(1.5)
        return dict(r, tries=i + 1)
    return _run_step(dev, st, adir, remaining)


FOCUS_RE = re.compile(rb'frostline-webkit-focus pid=(\d+) focused=(\d)(?: type=([a-z]+)\(-?\d+\) secure=(\d))?')


def service_logs(run, proc):
    """lab 2 C89: the hosted view service's own stderr, the path DisplayHost names for job vs_<process> in the app run's
    stderr ("linux-display daemon-reaper tag=vs_<process> ... err=<path>"; the device prefix's frames/ directory)."""
    m = re.findall(rb'daemon-reaper tag=vs_%s pthread_create=\d+ out=\S+ err=(\S+)' % re.escape(proc.encode()),
                   read_log(Path(run) / 'stderr.log'))
    return [Path(m[-1].decode(errors='replace'))] if m else []


def core_logs(dev, source, pattern=None):
    args = ['logs', *source, '--tail', '2000']
    if pattern:
        args += ['--grep', pattern]
    reply = fl(dev, args, 20)
    return '\n'.join(reply.get('lines') or []).encode() if reply.get('ok') else b''


def focus_events(log, pid):
    """Return field-focus events without reading or exposing field values."""
    return [
        (m.group(2) == b'1', (m.group(3) or b'').decode(), m.group(4) == b'1')
        for m in FOCUS_RE.finditer(log) if m.group(1).decode() == str(pid)
    ]


def wait_focus(read_service, pid, n0, want, timeout):
    """lab 2 C89: a new focus event of pid after the first n0, naming a field of type `want` (any field when want is empty or
    'any'; 'secure' = a password field). Returns (event, count) or (None, count)."""
    end, ev = time.time() + timeout, []
    while time.time() < end:
        ev = focus_events(read_service(), pid)
        for focused, typ, secure in ev[n0:]:
            if focused and (want in ('', 'any') or typ == want or (want == 'secure' and secure)):
                return {'type': typ, 'secure': secure}, len(ev)
        time.sleep(0.2)
    return None, len(ev)


def hosted_tap(dev, st, remaining):
    """lab 4 L4-0137 (canon4.20 note a): a tap into a hosted view-service scene (SafariViewService's OAuth sheet), whose web
    form is in the service's process and not in the app's tree. The tap counts only when DisplayHost's hit test for that very
    point named the service's pid (`linux-display iohid-hit x= y= ... pid=` against `daemon-spawn tag=vs_<process> pid=`, both
    in the app run's stderr; lab 2's focus.sh). With "type_secret": REF the fixture value is typed only after that check."""
    if st['tap_hosted'] == 'tab':   # lab 2 C89: "tap_hosted": "tab" = move focus with the Tab key (see below)
        st = dict(st, via='tab')
        x, y = -1.0, -1.0
    else:
        x, y = [float(c) for c in st['tap_hosted']]
    proc = st.get('process', 'safariviewservice')
    run = own_app_run(session(dev).get('run')) if not CLI['single'] else newest_app_run(time.time() - 3600)
    if not run:
        return {'ok': False, 'error': 'no app run to read the hit test from'}
    log = Path(run) / 'stderr.log'

    def read_native():
        return read_log(log)

    def read_service():
        if in_namespace():   # the service's log is in the device's own mounts: only the core sees it
            return core_logs(dev, ['--service', 'vs_' + proc], r'frostline-wkbridge|frostline-webkit-focus')
        return b'\n'.join(read_log(p) for p in service_logs(run, proc))

    spawn = re.compile(rb'daemon-spawn tag=vs_%s pid=(\d+)' % re.escape(proc.encode()))
    hit = re.compile(rb'iohid-hit x=%.1f y=%.1f rc=-?\d+ context=\d+ pid=(-?\d+)' % (x, y))
    t_end = time.time() + min(remaining, float(st.get('wait', 20)))
    pids = []
    while not pids and time.time() < t_end:   # the sheet's service may still be starting
        pids = spawn.findall(read_native())
        if not pids:
            time.sleep(0.5)
    if not pids:
        return {'ok': False, 'error': 'no %s process (no hosted sheet)' % proc}
    if st.get('ready_text'):   # the service runs before its page draws: wait until the screen shows this text (OCR)
        seen = False
        while time.time() < t_end + 10:
            if fl(dev, ['_ocr', '--text', st['ready_text'], '--contains'], 30).get('ok'):
                seen = True
                break
            time.sleep(1)
        if not seen:
            return {'ok': False, 'error': '%r not on the screen (the sheet did not draw)' % st['ready_text']}
    # lab 2 C89 (TRIAGE #34): with the WebKit bridge's focus events in the service's log, the tap counts only once WebKit
    # focused a field (of type "focus" when the step names one: email, password, text ..., or "secure"); a tap that lands
    # but focuses nothing is retapped. "via": "tab" moves from the focused field with the Tab key instead of a tap (no
    # coordinates: the software keyboard and the page's own scrolling move fields under fixed points). Steps that type
    # (type_secret) check focus by default; "focus": false, a plain tap, or a service without focus events (an older kit)
    # keeps the hit-test check alone.
    want = st.get('focus', 'any' if st.get('type_secret') else False)   # a plain tap (a button: Allow) needs no field focus
    # the bridge's own pid for the service (its Darling getpid(); the newest service instance in that log)
    ons = re.findall(rb'frostline-wkbridge pid=(\d+) ui focus events on', read_service())
    fpid = ons[-1].decode() if ons else None
    use_focus = want is not False and fpid is not None
    if want is False:
        want = ''
    got, tries, focus, t = None, 0, None, {}
    while tries < int(st.get('tries', 3)) and time.time() < t_end + 10:
        tries += 1
        n0 = len(hit.findall(read_native()))
        f0 = len(focus_events(read_service(), fpid)) if use_focus else 0
        if st.get('via') == 'tab':
            if tries > 1:
                break   # Tab is not retried: a second Tab would move past the field
            t = fl(dev, ['key', 'tab'], min(30, remaining))
            got = pids[-1].decode()
        else:
            t = fl(dev, ['tap', '%g' % x, '%g' % y], min(30, remaining))
            got = None
            for _ in range(20):
                time.sleep(0.25)
                h = hit.findall(read_native())
                if len(h) > n0:
                    got = h[-1].decode()
                    break
        if got == pids[-1].decode():
            if not use_focus:
                break
            focus, _ = wait_focus(read_service, fpid, f0, want, float(st.get('focus_wait', 3)))
            if focus:
                break
            continue   # landed in the service but no field took focus: tap again
        time.sleep(2)   # the scene is not up yet (no hit, or the app's own window took it): try again
    out = {'ok': bool(t.get('ok')) and got == pids[-1].decode() and (focus is not None or not use_focus),
           'hit_pid_is_service': got == pids[-1].decode(), 'tap_tries': tries}
    if use_focus:
        out['focus'] = focus or 'none'
    if not out['ok']:
        out['error'] = ('the tap at %g,%g did not land in %s (hit %s)' % (x, y, proc, 'none' if got is None else 'another process')
                        if got != pids[-1].decode() else 'no %s field took focus in %s after %d tries' % (want or 'web', proc, tries))
        return out
    if st.get('type_secret'):
        value = fixture_value(st['type_secret'])
        if value is None:
            return dict(out, ok=False, error='no fixture value %r' % st['type_secret'])
        time.sleep(float(st.get('settle', 1.0)))
        r = fl(dev, ['type', '--secret', '--no-verify'], min(90, remaining), stdin=value + '\n')
        out.update(ok=bool(r.get('ok')), typed='<%s>' % st['type_secret'], check=r.get('check'))
        for x in ('settle_s', 'settle_trace', 'confirmed_chars', 'pacing', 'echo_lengths', 'compare'):   # lab 2 C99: how long the field took to hold what was typed (lengths only); #275 pacing; L4-0175 compare
            if r.get(x) is not None:
                out[x] = r[x]
        if not r.get('ok'):
            out['error'] = r.get('message') or r.get('error')
    elif st.get('until_gone_text'):
        # lab 4 L4-0142: a tap that dismisses the hosted sheet (Swiftfin's "Save Password?" Not Now) returns while the sheet is
        # still sliding away; the next tap on the app (Play) then went to the closing sheet (MEASURED t42-b first try). Wait until
        # the text is off the screen (OCR) and the frame has settled; re-tap once if the sheet is still up after "until_wait"
        t0, gone, again = time.time(), False, 0
        while True:
            end = time.time() + float(st.get('until_wait', 8))
            while time.time() < end:
                if not fl(dev, ['_ocr', '--text', st['until_gone_text'], '--contains'], 30).get('ok'):
                    gone = True
                    break
                time.sleep(0.5)
            if gone or again >= 1:
                break
            again += 1
            fl(dev, ['tap', '%g' % x, '%g' % y], min(30, remaining))
        ws = fl(dev, ['wait', '--still', '--ms', 800, '--timeout', 5], 15) if gone else {}
        out.update(gone=gone, gone_s=round(time.time() - t0, 2), retapped=again, settled=bool(ws.get('ok')))
        if not gone:
            out.update(ok=False, error='%r still on the screen after the tap' % st['until_gone_text'])
    return out


def capture_final_frame(dev, adir, row):
    """L4-0162: a failure after secret input gets a placeholder without taking a screenshot."""
    typed_secret = any((x.get('ok') and str(x.get('arg', '')).startswith('<') and x.get('step') == 'type')
                       or x.get('typed') for x in row.get('steps') or [])
    if row.get('core') != 'pass' and typed_secret:
        redact_png(adir / 'last.png')
        row['last_png_redacted'] = True
        return {'ok': True, 'redacted': True}
    return fl(dev, ['look', '--out', adir / 'last.png'], 30)


def redact_png(path):
    """Overwrite PATH with a flat placeholder of the same size (L4-0128)."""
    from PIL import Image, ImageDraw
    try:
        w, h = Image.open(path).size
    except Exception:   # noqa: BLE001
        w, h = 402, 874
    im = Image.new('RGB', (w, h), (128, 128, 128))
    ImageDraw.Draw(im).text((10, h // 2), 'redacted: the flow failed after typing a fixture value', fill=(255, 255, 255))
    im.save(path)


def color_blob(png, region, rgb, tol=30, min_px=12):
    """The centre (points) of the largest 4-connected blob of colour rgb (+-tol) inside region, on a 1/4-scale grid."""
    from PIL import Image
    im = Image.open(png).convert('RGB')
    pw, ph = point_size(im.size)
    sx, sy = im.size[0] / pw, im.size[1] / ph
    x0, y0, w, h = region
    g = im.crop((int(x0 * sx), int(y0 * sy), int((x0 + w) * sx), int((y0 + h) * sy))).resize((max(1, w // 4), max(1, h // 4)), Image.NEAREST)
    gw, gh = g.size
    px = g.load()
    hit = [[all(abs(px[i, j][c] - rgb[c]) <= tol for c in range(3)) for i in range(gw)] for j in range(gh)]
    seen, best = set(), []
    for j in range(gh):
        for i in range(gw):
            if hit[j][i] and (i, j) not in seen:
                comp, stack = [], [(i, j)]
                seen.add((i, j))
                while stack:
                    a, b = stack.pop()
                    comp.append((a, b))
                    for na, nb in ((a + 1, b), (a - 1, b), (a, b + 1), (a, b - 1)):
                        if 0 <= na < gw and 0 <= nb < gh and hit[nb][na] and (na, nb) not in seen:
                            seen.add((na, nb))
                            stack.append((na, nb))
                if len(comp) > len(best):
                    best = comp
    if len(best) < min_px:
        return None
    cx = sum(a for a, _ in best) / len(best)
    cy = sum(b for _, b in best) / len(best)
    return [round(x0 + (cx + 0.5) * w / gw, 1), round(y0 + (cy + 0.5) * h / gh, 1), len(best)]


def _run_step(dev, st, adir, remaining):
    k = next(iter(st))
    v = st[k]
    row = {'step': k, 'arg': v if not isinstance(v, (dict,)) else None}
    if st.get('scrolled'):   # L4-0151
        row['scrolled'] = st['scrolled']
    if st.get('note'):
        row['note'] = st['note']
    if k == 'wait':
        time.sleep(min(float(v), max(0, remaining)))
        return dict(row, ok=True)
    if k == 'screenshot':
        # lab 3 v126: FROSTLINE_SCOREBOARD_SHOT_NATIVE=1 = step screenshots at the scale the app sees (1206x2622 at 3x), for
        # parity_board.py score --scale 3 against Apple's @3x captures; the 1x frame stays the default
        native = ['--scale', 'native'] if os.environ.get('FROSTLINE_SCOREBOARD_SHOT_NATIVE') == '1' else []
        r = fl(dev, ['look', '--out', adir / ('%s.png' % v)] + native, min(60, remaining))
        return dict(row, ok=bool(r.get('ok')), error=None if r.get('ok') else (r.get('message') or r.get('error')))
    if k == 'ui_tree':
        r = tree(dev, adir, v, min(60, remaining), raw=bool(st.get('raw')), all_nodes=bool(st.get('all')))
        return dict(row, ok=bool(r.get('ok')), count=r.get('count'), error=None if r.get('ok') else r.get('error'))
    if k == 'changed':
        # lab 4 t96: "wait": S = keep comparing up to S s until the screen has changed (a condition, in place of a fixed
        # {"wait": N} before a one-shot compare)
        end = time.time() + min(float(st.get('wait') or 0), max(0, remaining))
        need = float(st.get('min_pct', 2.0))
        while True:
            cur = adir / ('_chk-%d.png' % int(time.time() * 1000))
            r = fl(dev, ['look', '--out', cur], min(60, remaining))
            pct = diff_pct(adir / ('%s.png' % v), cur, st.get('region'), bool(st.get('rgb'))) if r.get('ok') else None
            try:
                cur.unlink()
            except OSError:
                pass
            ok = pct is not None and pct >= need
            if ok or time.time() >= end:
                break
            time.sleep(0.25)
        return dict(row, ok=ok, diff_pct=pct, error=None if ok else 'screen unchanged vs %s (%s%% < %s%%)' % (v, pct, need))
    if k == 'tap_any':   # lab 4 L4-0105: {"tap_any": [LABEL, ...], "repeat": N, "gap": S, "wait": S}: tap the first visible
        # label of the list (list order = preference), repeated while any is shown; for randomized multi-page first-run flows
        # L4-0128: after a tap, a miss keeps polling up to "settle" s (default 4) before it ends the loop: at N = 4 (2 CPUs a
        # device) DuckDuckGo's next onboarding page came later than the gap, the loop stopped after 2 of 4 pages and the
        # address bar was never reached (lab 4 turn 32 runs t32-n4a/b; N = 1 found all 4)
        end = time.time() + min(float(st.get('wait') or 0), max(0, remaining))
        settle = float(st.get('settle', 4))
        taps, miss_end = [], None
        while len(taps) < int(st.get('repeat', 1)):
            nodes = tree(dev).get('nodes') or []
            hit = None
            for want in v:
                # compact: visible only. L4-0148: casefold, and the node tap would pick (buttons, topmost), not the first
                # in tree order: an SF Symbol's label is lower case ('drag', 'favorite': the runtime's symbol label table) where
                # SwiftUI capitalises it ('Drag'), and the first match is the control under a sheet (see pick_label)
                hit = pick_label(nodes, want)
                if hit:
                    break
            if hit and st.get('drawn', True) and shot_drawn(dev, adir, [hit])[0] is False and not ocr_has(dev, hit['label']):
                row.setdefault('undrawn', []).append(hit['label'])   # L4-0138: a label the app has not drawn is not tapped
                hit = None
                # lab 4 L4-0142: the next page is in the tree and still drawing: that is not a miss, so the settle window starts
                # again (DuckDuckGo's onboarding page 2's "Skip" undrawn once, then the loop stopped 4 s later on "2 / 4"
                # with Skip drawn: MEASURED t43-b first try)
                if taps and time.time() < end:   # bounded by the step's own "wait"
                    miss_end = time.time() + settle
                    time.sleep(1.0)
                    continue
            if not hit:
                if taps and miss_end is None:
                    miss_end = time.time() + settle
                if time.time() >= end or (miss_end is not None and time.time() >= miss_end):
                    break
                time.sleep(1.0 if taps else 1.5)
                continue
            miss_end = None
            fl(dev, ['tap', hit['c'][0], hit['c'][1]], 30)
            taps.append(hit.get('label'))
            time.sleep(float(st.get('gap', 2.5)))
        return dict(row, ok=bool(taps), taps=taps, error=None if taps else 'none of %s shown' % (v[:4],))
    if k == 'tap_color':
        end = time.time() + min(float(st.get('wait') or 0), max(0, remaining))
        taps = []
        while len(taps) < int(st.get('repeat', 1)):
            cur = adir / ('_tc-%d.png' % int(time.time() * 1000))
            r = fl(dev, ['look', '--out', cur], min(60, remaining))
            try:
                blob = color_blob(cur, v, st['rgb'], int(st.get('tol', 30)), int(st.get('min_px', 12))) if r.get('ok') else None
            except Exception:   # noqa: BLE001
                blob = None
            try:
                cur.unlink()
            except OSError:
                pass
            if not blob:
                if taps or time.time() >= end:
                    break
                time.sleep(1.5)
                continue
            fl(dev, ['tap', blob[0], blob[1]], 30)
            taps.append(blob)
            time.sleep(float(st.get('gap', 2.5)))
        return dict(row, ok=bool(taps), taps=taps, error=None if taps else 'colour %s never seen in %s' % (st['rgb'], v))
    if k == 'color_frac':   # {"color_frac": [X, Y, W, H], "rgb": [R, G, B], "tol": 24, "min": 0.5, "wait": S}
        end = time.time() + min(float(st.get('wait') or 0), max(0, remaining))
        while True:
            cur = adir / ('_cf-%d.png' % int(time.time() * 1000))
            r = fl(dev, ['look', '--out', cur], min(60, remaining))
            frac = None
            try:
                from PIL import Image
                im = Image.open(cur).convert('RGB')
                pw, ph = point_size(im.size)
                sx, sy = im.size[0] / pw, im.size[1] / ph
                im = im.crop((int(v[0] * sx), int(v[1] * sy), int((v[0] + v[2]) * sx), int((v[1] + v[3]) * sy))).resize((60, 60))
                want, tol = st['rgb'], int(st.get('tol', 24))
                px = list(im.getdata())
                frac = round(sum(1 for c in px if all(abs(c[i] - want[i]) <= tol for i in range(3))) / len(px), 3)
            except Exception:   # noqa: BLE001
                pass
            try:
                cur.unlink()
            except OSError:
                pass
            ok = frac is not None and frac >= float(st.get('min', 0.5))
            if ok or time.time() >= end:
                return dict(row, ok=ok, frac=frac, error=None if ok else 'colour %s covers %s of %s' % (st['rgb'], frac, v))
            time.sleep(1.5)
    if k == 'not_blank':
        end = time.time() + min(float(st.get('wait') or 0), max(0, remaining))
        while True:
            cur = adir / ('_nb-%d.png' % int(time.time() * 1000))
            r = fl(dev, ['look', '--out', cur], min(60, remaining))
            px = pixstats(cur, v) if r.get('ok') else {'error': r.get('message') or r.get('error')}
            try:
                cur.unlink()
            except OSError:
                pass
            ok = 'dominant' in px and px['dominant'] < float(st.get('max_dominant', 0.985))
            if ok or time.time() >= end:
                return dict(row, ok=ok, pixels=px, error=None if ok else 'region %s is blank (%s)' % (v, px))
            time.sleep(1.5)
    if k == 'alive' and st.get('for'):
        # lab 4 t96: "for": S = the app stays up S s (checked each second; a death ends the step at once), in place of a fixed
        # {"wait": S} before a one-shot alive check
        end = time.time() + min(float(st['for']), max(0, remaining))
        while True:
            t = tree(dev, None, None, min(60, remaining))
            if not t.get('ok'):
                return dict(row, ok=False, error='app is not running' if t.get('error') == 'gone' else 'look --raw: %s' % t.get('error'))
            if time.time() >= end:
                return dict(row, ok=True, error=None)
            time.sleep(1)
    if k in ('expect_any', 'expect_gone', 'min_interactive', 'alive'):
        end = time.time() + min(float(st.get('wait') or 0), max(0, remaining))
        while True:
            t = tree(dev, None, None, min(60, remaining))
            nodes = t.get('nodes') or []
            if not t.get('ok'):
                ok, err = False, 'app is not running' if t.get('error') == 'gone' else 'look --raw: %s' % t.get('error')
            elif k == 'expect_any':
                hits = [n for n in (find_label(nodes, x, bool(st.get('contains'))) for x in v) if n]
                ok, err = bool(hits), 'none of %s visible' % v
                if ok and st.get('drawn', True):   # L4-0138: one of the matches must be drawn
                    dws = shot_drawn(dev, adir, hits)
                    row['drawn'] = dws
                    if not any(dws):
                        last_try = time.time() >= end
                        ok = last_try and any(ocr_has(dev, n['label']) for n in hits[:3])
                        if ok:
                            row['drawn'] = 'ocr'
                        err = '%s in the look --raw but not drawn (no ink in the frame, not shown by OCR)' % [n['label'] for n in hits][:3]
            elif k == 'expect_gone':
                ok, err = not has_label(nodes, v), '%r still visible' % v
            elif k == 'min_interactive':
                n = tree_stats(nodes)['interactive']
                ok, err = n >= int(v), '%d interactive < %s' % (n, v)
            else:
                ok, err = True, None
            if ok or time.time() >= end or t.get('error') == 'gone':
                return dict(row, ok=ok, error=None if ok else err)
            time.sleep(1)
    if k == 'tap_label' and st.get('exact'):   # exact label only (tap falls back to substring matches)
        end = time.time() + min(float(st.get('wait') or 0), max(0, remaining))
        drawn = None
        while True:
            t = tree(dev, None, None, min(60, remaining), hit=True)
            n = pick_label(t.get('nodes') or [], v, contains=False)   # L4-0148: as tap picks (was the first match)
            # canon4.27 r1: the drawn check is polled with the node, up to "wait" (it was judged once, on the first frame that had
            # the node). MEASURED main lab, Ice Cubes step 19: the composer's Send is in the tree right after typing while the
            # sheet's first full render is still on its way (no button drawn, the placeholder half drawn); 3 s later it is drawn.
            # 3 of 4 canon4.26 r4/r5 scoreboards failed there first try.
            drawn = (shot_drawn(dev, adir, [n])[0] is not False) if (n and st.get('drawn', True)) else None
            if (n and drawn is not False) or time.time() >= end or not t.get('ok'):
                break
            time.sleep(1)
        if not n:
            return dict(row, ok=False, error='no visible node labelled exactly %r' % v)
        if drawn is False:   # L4-0138; canon4.27: after the wait-bounded poll above, lab 2 C101's re-sample with the box recorded
            # lab 2 C101: an exact tap's drawn check samples the frame again for up to drawn_wait s (default 3, as the CLI's
            # find waits) before it gives up, and the verdict records what the box held (ink share and pixels, its dominant
            # colour: a box that is all one colour = nothing composited there). Ice Cubes' Send (canon4.26 r4/r5, 3 of 4
            # scoreboards) was a single-sample verdict; on lab 2 the same box held 0.23 ink in every sample (M, 5 runs).
            end_d = time.time() + min(float(st.get('drawn_wait', 3)), max(0, remaining - 5))
            info = None
            while True:
                info = shot_ink(dev, adir, n)
                if (info or {}).get('drawn') or time.time() >= end_d:
                    break
                time.sleep(0.4)
            row['drawn_check'] = info
            if not (info or {}).get('drawn') and not ocr_has(dev, v):
                return dict(row, ok=False, error='%r is in the look --raw but not drawn (box %s)' % (v, info))
        r = fl(dev, ['tap', n['c'][0], n['c'][1]], min(30, remaining))
    elif k == 'tap_label' and st.get('at'):   # canon4.21: tap at a fraction [fx, fy] of the element's frame (an element whose
        # frame spans more than its control: Kickstarter's onboarding close button is the right end of a combined progress-bar row
        # whose centre is the bar, MEASURED canon4.21 lab route: tap at the centre left the modal up 3/3)
        r = find(dev, v, bool(st.get('contains')), st.get('wait'), min(60 + float(st.get('wait') or 0), remaining))
        m = (r.get('matches') or [None])[int(st.get('index', 0))] if r.get('ok') and len(r.get('matches') or []) > int(st.get('index', 0)) else None
        if m and m.get('f'):
            fx, fy = st['at']
            x, y, w, h = m['f']
            r = fl(dev, ['tap', round(x + fx * w, 1), round(y + fy * h, 1)], min(30, remaining))
        elif r.get('ok'):
            r = {'ok': False, 'error': 'no frame for %r' % v}
        elif r.get('visible'):
            row['visible'] = r['visible'][:20]
    elif k == 'tap':
        r = fl(dev, ['tap', v[0], v[1]], min(30, remaining))
    elif k == 'tap_text':   # lab 4 L4-0124: text the look --raw has no node for (OCR, `frostline tap --text`), polled up to "wait"
        end = time.time() + min(float(st.get('wait') or 0), max(0, remaining))
        while True:
            r = fl(dev, ['tap', '--text', v], min(60, remaining))
            if r.get('ok') or time.time() >= end:
                break
            time.sleep(1)
    elif k in ('tap_label', 'expect'):
        # the match, waited for as `tap-label` and `find` waited (find() above): `expect` is that wait; `tap_label` then taps it.
        # "count": N = at least N visible matches (a typed value AND the row it produced, lab 4 L4-0149)
        waited = time.time()
        need = int(st['count']) if k == 'expect' and st.get('count') else int(st.get('index', 0)) + 1
        r = find(dev, v, bool(st.get('contains')), st.get('wait'), min(60 + float(st.get('wait') or 0), remaining), count=need,
                 drawn_in=adir if st.get('drawn', True) else None)
        if r.get('ok') and k == 'tap_label':
            args = ['tap', v] + (['--contains'] if st.get('contains') else []) + (['--index', st['index']] if 'index' in st else [])
            r = fl(dev, args, min(60, max(5, remaining - (time.time() - waited))))
        if not r.get('ok') and r.get('visible'):
            row['visible'] = r['visible'][:20]
    elif k == 'swipe':   # L4-0152: "ms" (or the list's 5th value)
        r = fl(dev, ['swipe'] + list(v) + ([str(int(st['ms']))] if st.get('ms') and len(v) == 4 else []), min(30, remaining))
    elif k == 'multitouch':   # L4-0152: {"multitouch": [[[t_ms, x, y], ...], ...], "frame_ms": 16}: up to 5 fingers (walk + look)
        mt = adir / ('multitouch-%d.json' % int(time.time() * 1000))
        spec = {'fingers': v, 'frame_ms': int(st.get('frame_ms', 16))}
        if st.get('semantics'):   # lab 4 t93 (lab 2 #643): "semantics": "xctest" plays the path as XCTest does on Apple's simulator
            spec['semantics'] = st['semantics']
        mt.write_text(json.dumps(spec))
        dur = max(f[-1][0] for f in v) - min(f[0][0] for f in v)
        r = fl(dev, ['gesture', 'multitouch', mt], min(30 + dur / 1000.0, remaining))
        if st.get('semantics') and isinstance(r, dict) and r.get('ok') and r.get('semantics') != st['semantics']:
            r['semantics_not_honoured'] = '%s asked, the kit played %s' % (st['semantics'], r.get('semantics') or 'frames (no #643)')
    elif k == 'record_start':   # L4-0152: {"record_start": NAME, "seconds": S, "region": [x, y, w, h], "video": true}: a background recording
        d = adir / ('rec-%s' % v)
        r = fl(dev, ['record', d, '--background', '--seconds', min(float(st.get('seconds', 60)), 300)] +
               (['--region', ','.join(str(int(x)) for x in st['region'])] if st.get('region') else []) +
               (['--video'] if st.get('video') else []), min(30, remaining))   # L4-0181: video.mp4 with the device audio muxed
        if r.get('ok'):
            RECORDING.setdefault(str(adir), {})[v] = (dev, d)
            if st.get('region'):
                RECORD_REGION[(str(adir), v)] = list(st['region'])
    elif k == 'record_stop':   # L4-0152: {"record_stop": NAME, "min_fps": F, "min_new_frames": N, "min_new_per_s": X,
        # "min_kept_pct": P} (new = a picture none of the last 4 frames showed, in the region): stops it and checks the floors (every presented frame counted, L4-0152's present record)
        d = adir / ('rec-%s' % v)
        RECORDING.get(str(adir), {}).pop(v, None)
        r = fl(dev, ['record', d, '--stop'], min(90, remaining))
        keep = ('clock', 'kept', 'presented', 'missed', 'kept_pct', 'fps', 'fps_basis', 'capture_fps', 'capture_fps_wall',
                'kept_in_window', 'composed', 'fps_per_second', 'span_s', 'content', 'interval_ms', 'grid_jitter_ms',
                'orientation', 'display_size', 'time_base', 'time_scale', 'video', 'audio')   # L4-0174 orientation, L4-0181 composed fps + mux evidence
        row['record'] = {x: r.get(x) for x in keep if x in r}
        bad = []
        if r.get('ok'):
            reg = r.get('content') or {}
            for key, have, fmt in (('min_fps', r.get('fps'), 'fps %s < %s'),
                                   ('min_new_frames', reg.get('new_frames'), 'new content in %s frames < %s'),
                                   ('min_new_per_s', reg.get('new_per_s'), 'new content %s frames/s < %s'),
                                   ('min_kept_pct', r.get('kept_pct'), 'kept %s%% of presented < %s')):
                if key == 'min_kept_pct' and key in st and have is None and r.get('clock') == 'observed':
                    # L4-0153: a kit without DisplayHost's present record (canon4.28 stock) counts no presented frames, so
                    # "kept of presented" is unknown, not low: skipped with that reason (the other floors still hold)
                    row['skipped'] = 'kept-of-presented: no present record on this kit (clock observed)'
                    continue
                if key in st and (have is None or have < float(st[key])):
                    bad.append(fmt % (have, st[key]))
            pz = st.get('pan')
            if pz:   # L4-0155: {"pan": {"axis": "y", "min_px": 60, "sign": 1, "from_s": 1, "to_s": 4.5, "region": [..]}}: the
                # camera's lateral motion in the take (framecheck.pan); sign +1/-1 = the direction the content must move
                import framecheck
                reg = pz.get('region') or RECORD_REGION.get((str(adir), v))   # L4-0174: None = the whole frame, either orientation
                pr = framecheck.pan(d, reg, pz.get('axis', 'y'), float(pz.get('from_s', 0)), float(pz.get('to_s', 1e9)))
                row['pan'] = pr
                want = float(pz.get('min_px', 40)) if 'min_px' in pz else None
                got, sign = pr.get('pan_px'), int(pz.get('sign', 1))
                if got is not None:
                    RECORD_PAN[(str(adir), v)] = got
                if got is None:
                    bad.append('pan: %s' % pr.get('error'))
                elif want is not None and got * sign < want:
                    bad.append('pan %s px along %s, want %s%s' % (got, pr['axis'], '+' if sign > 0 else '-', want))
                if got is not None and pz.get('vs'):   # a differential: this take moved the other way from take "vs" by
                    # min_diff (an in-race second take starts from whatever heading the first left, MEASURED t56)
                    other = RECORD_PAN.get((str(adir), pz['vs']))
                    row['pan']['vs'] = {'take': pz['vs'], 'pan_px': other}
                    if other is None:
                        bad.append('pan vs %s: that take has no pan' % pz['vs'])
                    elif (got - other) * sign < float(pz.get('min_diff', 60)):
                        bad.append('pan %s vs %s %s: differ by %s along %s, want %s%s' % (got, pz['vs'], other, round(got - other, 1),
                                                                               pr['axis'], '+' if sign > 0 else '-', pz.get('min_diff', 60)))
            if bad:
                r = dict(r, ok=False, message='; '.join(bad))
    elif k == 'geometry':   # L4-0155: {"geometry": [X, Y, W, H], "min_edge_frac": E, "max_dominant": D, "min_colours16": C,
        # "wait": S, "keep": true}: map
        # geometry is drawn in the region (edges, colours), not a flat land/sea fill under labels (framecheck.geometry)
        import framecheck
        end = time.time() + min(float(st.get('wait') or 0), max(0, remaining))
        while True:
            cur = adir / ('geometry-%d.png' % int(time.time() * 1000))
            r = fl(dev, ['look', '--out', cur], min(60, remaining))
            g = framecheck.geometry(cur, v) if r.get('ok') else {'error': r.get('message') or r.get('error')}
            if not st.get('keep'):
                try:
                    cur.unlink()
                except OSError:
                    pass
            bad = [] if 'error' not in g else ['geometry: %s' % g['error']]
            for key, have in (('min_edge_frac', g.get('edge_frac')), ('min_colours16', g.get('colours16')),
                              ('min_luma_std', g.get('luma_std'))):
                if key in st and (have is None or have < float(st[key])):
                    bad.append('%s %s < %s' % (key[4:], have, st[key]))
            if 'max_dominant' in st and (g.get('dominant') is None or g['dominant'] > float(st['max_dominant'])):
                bad.append('one colour covers %s > %s' % (g.get('dominant'), st['max_dominant']))
            row['geometry'] = g
            if not bad or time.time() >= end:
                r = dict(r, ok=not bad, **({'message': 'no map geometry drawn in %s: %s' % (v, '; '.join(bad))} if bad else {}))
                break
            time.sleep(1.5)
    elif k == 'audio':   # L4-0152: {"audio": {"min_rms": 0.001}}: a non-silent track in the device's audio sink file. Until the
        # sink exists (lab 2, turn 50: FRAMES/audio.wav) the step is skipped with that reason, not failed
        r = audio_check(dev, v if isinstance(v, dict) else {})
        row['audio'] = {x: r.get(x) for x in ('rms', 'peak', 'file') if r.get(x) is not None}   # L4-0155: the level, kept
        if r.get('skipped'):
            row['skipped'] = r['skipped']
    elif k == 'swipe_label':   # L4-0146: a swipe anchored on an element's frame (a list row's swipe actions), not on fixed points.
        # NetNewsWire's feed Inspector is reached only by a row's trailing swipe "More" -> "Get Info" or its long-press menu
        # (V: iOS/MainFeed/MainFeedCollectionViewController.swift @ f73735e7, trailingSwipeActionsConfigurationProvider), and the
        # row's y depends on the sidebar's content
        r = find(dev, v, bool(st.get('contains')), st.get('wait'), min(60 + float(st.get('wait') or 0), remaining))
        i = int(st.get('index', 0))
        m = (r.get('matches') or [None] * (i + 1))[i] if r.get('ok') and len(r.get('matches') or []) > i else None
        if m and m.get('f'):
            fx, fy = st.get('from') or (0.8, 0.5)
            dx, dy = st.get('by') or (-240, 0)
            x, y, w, h = m['f']
            # "x": an absolute start x (the row's trailing side) with y from the element: the match can be the row's text
            # label rather than its full-width cell (MEASURED t47-nnw-a: NetNewsWire's Xcode build matched the cell, x 294;
            # the Linux build's first match was the label, x 195, and the swipe ended off-screen at -44.8)
            x1, y1 = round(float(st['x']) if 'x' in st else x + fx * w, 1), round(y + fy * h, 1)
            x2, y2 = round(max(4.0, x1 + dx), 1), round(max(4.0, y1 + dy), 1)   # end on the screen
            row['arg'] = [v, x1, y1, x2, y2]
            r = fl(dev, ['swipe', x1, y1, x2, y2, int(st.get('ms', 300))], min(30, remaining))
        elif r.get('ok'):
            r = {'ok': False, 'error': 'no frame for %r' % v}
        elif r.get('visible'):
            row['visible'] = r['visible'][:20]
    elif k == 'tap_hosted':   # L4-0137
        r = hosted_tap(dev, st, remaining)
        row.update({x: r[x] for x in ('hit_pid_is_service', 'tap_tries', 'focus', 'typed', 'check', 'gone', 'gone_s', 'retapped', 'settled', 'settle_s', 'settle_trace', 'compare') if x in r})
        if r.get('typed'):
            row['arg'] = [v, r['typed']]
    elif k == 'type' and isinstance(v, dict):   # L4-0107: a fixture's value, from stdin, never echoed
        ref = v.get('secret', '')
        row['arg'] = '<%s>' % ref
        value = fixture_value(ref)
        if value is None:
            return dict(row, ok=False, error='no fixture value %r (fixture not up?)' % ref)
        r = fl(dev, ['type', '--secret'] + (['--no-verify'] if st.get('no_verify') else []), min(90, remaining), stdin=value + '\n')
        r.pop('text', None)
        if r.get('check'):   # L4-0137: the CLI's field check (ok, retyped, mismatch or unverified; never a value)
            row['check'] = r['check']
        for x in ('settle_s', 'settle_trace', 'confirmed_chars', 'pacing', 'echo_lengths', 'compare'):   # canon4.31: lengths and timings only, never a value; #275; L4-0175 compare
            if x in r:
                row[x] = r[x]
    elif k == 'fixture_cmd':
        fx = FIXTURES.get(v)
        if not fx:
            return dict(row, ok=False, error='fixture %r not running' % v)
        # lab 4 L4-0149: "wait": S polls a server-side CHECK until it passes (a request the app sends after the tap returns:
        # Kodi's Player.Open came after the check on a busy device, MEASURED t49 first tries 4/4: 11 calls at the check, 28-31 on
        # the passing retries). Opt-in: some fixture_cmd steps are actions (T3's `pair` mints a code) and must run once.
        end = time.time() + min(float(st.get('wait') or 0), max(0, remaining - 5))
        polls = 0
        while True:
            polls += 1
            r = run_fixture(fx, [str(x) for x in st.get('args', [])], min(60, remaining))
            if r.get('ok') or time.time() >= end:
                break
            time.sleep(1)
        row['result'] = {x: r.get(x) for x in r if x not in ('secrets',)}
        if st.get('wait'):
            row['polls'] = polls
    elif k == 'type':
        r = fl(dev, ['type', v] + (['--via', st['via']] if st.get('via') else []) + (['--no-verify'] if st.get('no_verify') else []),
               min(60, remaining))
        for x in ('check', 'compare'):   # L4-0175: the field check and how the field was compared (content/hash/length)
            if r.get(x):
                row[x] = r[x]
    elif k == 'key':   # L4-0128: "count": N repeats it (clear a prefilled field with backspace)
        # L4-0155: "hold": "800ms" keeps the key (or chord "ctrl+left") down; "down"/"up": true press or release and leave it.
        # The CLI waits for the whole hold, so the step's budget grows with it.
        if st.get('gap') is not None:
            return {'ok': False, 'error': 'key "gap" has no command: write the presses and the pauses as a key_timeline step'}
        ka = ['key', v] + (['--count', int(st['count'])] if st.get('count') else [])
        ka += ['--' + f for f in ('down', 'up') if st.get(f)]
        if st.get('hold') is not None:
            held = _app_ms(st['hold'])
            if held <= 0:
                return {'ok': False, 'error': 'key "hold" %r is app time, as 600, "800ms" or "20s"' % st['hold']}
            ka += ['--hold-ms', str(held)]
        r = fl(dev, ka, min(30 + _hold_s(st), remaining))
    elif k == 'hold':   # L4-0155: {"hold": [X, Y], "ms": "20s", "to": [X2, Y2], "move_ms": "500ms", "after_ms": "10s"}: one finger
        # held (a joystick or pedal), optionally dragged and held again; any length fits one plan
        held = _app_ms(st.get('ms', 1000))
        if held <= 0:
            return {'ok': False, 'error': 'hold "ms" %r is app time, as 600, "800ms" or "20s"' % st.get('ms')}
        if st.get('to'):
            ha = ['swipe', v[0], v[1], st['to'][0], st['to'][1], str(st.get('move_ms', 300)), '--hold-ms', str(held),
                  '--after', str(st.get('after_ms', 0))]
        else:
            ha = ['tap', v[0], v[1], '--hold-ms', str(held)]
        r = fl(dev, ha, min(30 + _hold_s({'hold': st.get('ms', 1000)}) + _hold_s({'hold': st.get('after_ms', 0)}) +
                            _hold_s({'hold': st.get('move_ms', 0)}), remaining))
    elif k == 'key_timeline':   # L4-0155: "up@0-3000,left@1000-1800" = overlapping holds on one schedule (drive a game)
        r = fl(dev, ['key', '--timeline', v], min(30 + _hold_s(st), remaining))
    elif k == 'wait_stable':
        r = fl(dev, ['wait', '--still', '--ms', v, '--timeout', '15'], min(30, remaining))
    elif k == 'back':
        r = fl(dev, ['key', 'back'], min(30, remaining))
    else:
        return dict(row, ok=False, error='unknown step')
    ok = bool(r.get('ok'))
    # L4-0151: a CLI answer with ok false and no message (Ente Auth's `type` under 4 devices, t52-lb) is named by its fields
    # (names and booleans only, never a value: a typed value can be a secret)
    why = r.get('message') or r.get('error') or r.get('warning') or \
        'ok=false, no message (%s)' % ', '.join('%s=%s' % (k, r[k]) if isinstance(r[k], (bool, int, float)) else k
                                               for k in sorted(r) if k != 'ok')[:200]
    out = dict(row, ok=ok, s=r.get('_s'), error=None if ok else why)
    if k == 'type':
        out.update({name: r[name] for name in ('confirmed_chars', 'pacing', 'echo_lengths') if name in r})
    if k == 'back' and r.get('how'):   # L4-0153: a back item was tapped, or (none on screen) an edge swipe was sent
        out['how'] = r['how']
    return out


COUNTED = ('wait', 'screenshot', 'ui_tree')
RECORDING = {}   # L4-0152: str(adir) -> {name: (device, dir)} background recordings not stopped yet
RECORD_PAN = {}   # L4-0155: (str(adir), name) -> the take's pan_px, for a later take's "vs"
RECORD_REGION = {}   # L4-0155: (str(adir), name) -> the record_start region, for record_stop's pan check


def stop_recordings(adir):
    """L4-0152: a flow that ended between record_start and record_stop stops its recordings (they are bounded anyway)"""
    for name, (dev, d) in list(RECORDING.pop(str(adir), {}).items()):
        fl(dev, ['record', d, '--stop'], 90)


def audio_check(dev, spec):
    """L4-0152: RMS of the device's audio sink file (a WAV under the session's frames directory). No file: skipped."""
    import wave
    import array
    fr = Path((session(dev) or {}).get('frames') or '/nonexistent')
    # canon4.29: lab 2 C109's capture is FRAMES/audio/device.wav (16-bit stereo 48 kHz, on the device clock); checked first
    cands = [fr / 'audio' / 'device.wav'] + [fr / n for n in ('audio.wav', 'audio-out.wav')] + sorted(fr.glob('audio*.wav')) if fr.is_dir() else []
    f = next((c for c in cands if c.is_file() and c.stat().st_size > 44), None)
    if f is None:
        return {'ok': True, 'skipped': 'no audio capture (no FRAMES/audio/device.wav: nothing played yet, or FROSTLINE_AUDIO_CAPTURE=0)'}
    try:
        with wave.open(str(f), 'rb') as w:
            if w.getsampwidth() != 2:
                return {'ok': True, 'skipped': '%s: %d-byte samples, only 16-bit PCM is checked' % (f.name, w.getsampwidth())}
            n = w.getnframes()
            secs = float(spec.get('seconds', 5))
            w.setpos(max(0, n - int(secs * w.getframerate())))
            a = array.array('h', w.readframes(n))
        rms = (sum(x * x for x in a) / max(1, len(a))) ** 0.5 / 32768.0
        floor = float(spec.get('min_rms', 0.001))
        # L4-0172: {"min_peak": P} also passes a window whose average is below the RMS floor but whose loudest sample reaches
        # P: quiet, sparse sounds (ClassiCube's footsteps: RMS 0.00065-0.00096, peak 0.036-0.038, MEASURED t60) are not
        # silence. A silent capture has RMS 0 and peak 0.
        peak = max((abs(x) for x in a), default=0) / 32768.0
        pfloor = spec.get('min_peak')
        ok = rms >= floor or (pfloor is not None and peak >= float(pfloor))
        return {'ok': ok, 'rms': round(rms, 5), 'peak': round(peak, 5), 'file': f.name,
                'message': None if ok else 'audio RMS %.5f < %s%s (silent)' % (
                    rms, floor, '' if pfloor is None else ' and peak %.4f < %s' % (peak, pfloor))}
    except (OSError, EOFError, wave.Error) as e:
        return {'ok': False, 'message': 'audio file unreadable: %r' % e}


def run_core(dev, steps, adir, deadline):
    out = []
    for st in steps:
        remaining = deadline - time.time()
        if remaining <= 0:
            out.append({'step': next(iter(st)), 'ok': False, 'error': 'app time budget spent'})
            break
        r = run_step(dev, st, adir, remaining)
        r['optional'] = bool(st.get('optional'))
        out.append(r)
        if not r['ok'] and not r['optional']:
            break   # later steps depend on this one
    stop_recordings(adir)
    failed = [s for s in out if not s['ok'] and not s.get('optional')]
    return out, failed


# ---- one app --------------------------------------------------------------------------------------------------
def attempt(dev, app, flow, out_dir, n_devices, variant, cpus, k, label):
    """L4-0128: the cold part (`add`, `up`) runs under the cold-launch gate; the slot is released as soon as `up` returns
    (or at the gate's hold cap), so the flow steps overlap other devices' cold launches. Gate time is not launch time."""
    ticket, cold = GATE.admit(dev, app['name'])
    try:
        return _attempt(dev, app, flow, out_dir, n_devices, variant, cpus, k, label, ticket, cold)
    finally:
        rn_reap(dev)
        ticket.release('attempt ended')


def _attempt(dev, app, flow, out_dir, n_devices, variant, cpus, k, label, ticket, cold):
    launch = dict({'timeout_s': 240, 'minutes': 10}, **flow.get('launch', {}))
    t0 = time.time()
    deadline = t0 + launch['timeout_s'] + float(flow.get('budget_s', 240))
    adir = out_dir / app['name']
    adir.mkdir(parents=True, exist_ok=True)
    row = {'app': app['name'], 'device': dev, 'attempt': k, 't0': round(t0, 1)}
    if cold:
        row['cold_gate'] = cold
    restarts = ensure_fixtures(flow)   # lab 4 L4-0154: a fixture that stopped serving is restarted before the app meets it
    if restarts:
        row['fixture_restarts'] = restarts
    if app.get('app_missing') and not app.get('twin_of') and not (app.get('installed') or {}).get('app'):
        # lab 4 L4-0147: a registered build that has not landed (wave 5 before the Mac/Blacksmith builds): not run, not a launch failure
        row.update(launch='not-landed', launch_error='bundle not landed: %s' % app['app_missing'], usable=False, core='not-run',
                   usable_detail={'why': 'bundle not landed: %s' % app['app_missing']})
        return row
    if app.get('twin_of'):   # L4-0139: a Linux-built twin; never launched without its own bundle
        row.update(build='linux', twin_of=app['twin_of'])
        if not app.get('app') and not (app.get('installed') or {}).get('app'):   # L4-0142: or the installed block's (the lab's React Native app)
            row.update(launch='launch-failed', launch_error='linux bundle: %s' % app.get('app_missing'), usable=False, core='not-run',
                       usable_detail={'why': 'linux bundle: %s' % app.get('app_missing')})
            return row
    args = ['up', '--name', 'sb-%s-%s-%s-%d' % (label, re.sub(r'[^0-9A-Za-z.-]', '', app['name'])[:20], dev, t0 * 1000 % 1e9),
            '--minutes', launch['minutes'], '--timeout', int(launch['timeout_s']), '--ui-timeout', int(launch['timeout_s'])]
    if not CLI['single']:
        args += ['--cpus', cpus, '--slots', n_devices]
    if cli_has('--clear-state'):   # canon4.25 goal 1: app data persists across sessions now; every flow starts on a fresh device
        args += ['--clear-state']
    # canon4.20: a run's --variant adds to the flow's own tokens (it was dropped whenever the flow named one: --variant indiummetal
    # ran the Flutter flows with axlazy only, MEASURED c420r5-im: 3/3 screenshots one colour)
    own = launch.get('variant', app.get('variant'))
    v = canon_variant('+'.join(x for x in (own, variant) if x) if own else variant)['accepted']   # canon4.15
    # canon4.24 (root's rule, wave 4): system alerts (permission prompts) behave as on the Mac by default: they appear and wait
    # for a tap, so a flow written from Mac screenshots answers them itself (MEASURED wave 4: Organic Maps' location alert and
    # Streamyfin's notifications alert were auto-answered, so their first step had nothing to tap). Auto-answer is opt-in: a flow's
    # "alerts": "allow" | "deny" (the 27-app regression flows say "allow", as canon4.20-4.23 did by default) or the run's
    # --auto-allow-alerts. Was (canon4.20): allow unless the flow said "interactive".
    pol = 'allow' if AUTO_ALLOW_ALERTS else flow.get('alerts', 'interactive')
    if pol in ('allow', 'deny') and 'alert' not in (v or ''):
        v = '+'.join(x for x in (v, 'alert' + pol) if x)
    if v:
        args += ['--variant', v]
    inst = app.get('installed') if CLI['mode'] == 'installed' and not app.get('app') else None
    rn_port = inst.get('rn_port') if inst else None
    if app['name'] in ADDED and ADDED[app['name']].get('ok') and app.get('app'):   # L4-0136: the added copy, by name
        args += [app['name']]
        row['launch_by'] = 'name'
    elif inst:   # an installed kit has no lab product fixture: the product's own .app and launch flags (L4-0103)
        # Register the caller's build once, then pass the fixture's launch options to each launch.
        if app['name'] not in ADDED:
            ADDED[app['name']] = fl(dev, ['app', 'add', inst['app'], '--name', app['name'], '--no-warm', *keep_copies()], 900)
        if not ADDED[app['name']].get('ok'):
            row.update(launch='launch-failed', launch_error='add failed: %s' % (ADDED[app['name']].get('message') or '')[:200],
                       usable=False, core='not-run', usable_detail={'why': 'add failed'})
            return row
        if not rn_port:
            args += [app['name'], *inst.get('args', [])]
    elif app.get('app'):
        args += ['--app', app['app']]
        row['launch_by'] = 'path' + (' (add failed)' if app['name'] in ADDED else '')
    if launch.get('push_files'):   # canon4.26 goal 2: files seeded into the app's home (Documents / On My iPhone) before the launch
        target = app['name'] if row.get('launch_by') == 'name' or inst else app.get('app')
        pushed = []
        if '--clear-state' in args:   # the clear first (it would erase the pushed files), then the files, then up without it
            args.remove('--clear-state')
            fl(dev, ['state', 'clear', target], 60)
        for pf in launch['push_files']:
            src = str(pf['src'])
            if src.startswith('fixture:'):   # fixture:NAME/REL = REL in that fixture's WORK (where its secrets file is)
                name, _, rel = src[8:].partition('/')
                fx = FIXTURES.get(name) or {}
                src = str(Path(fx['secrets']).parent / rel) if fx.get('secrets') else ''
            r = fl(dev, ['state', 'push', target, src] + ([pf['dest']] if pf.get('dest') else []) + ['--to', pf.get('to', 'documents')], 120)
            pushed.append({'src': pf['src'], 'ok': bool(r.get('ok')), 'error': r.get('error')})
        row['push_files'] = pushed
        if not all(x['ok'] for x in pushed):
            row.update(launch='launch-failed', launch_error='state push failed: %s' % pushed, usable=False, core='not-run',
                       usable_detail={'why': 'state push failed'})
            return row
    refs = {}   # canon4.26 goal 2: {"secret": "FIXTURE.KEY"} app args and launch.secret_env go over stdin (`up --secrets -`)
    for x in launch.get('app_args', []):
        if isinstance(x, dict) and x.get('secret'):
            refs[x['secret']] = fixture_value(x['secret'])
            args += ['--secret-arg', x['secret']]
        else:
            args += ['--app-arg=%s' % x]
    for var, ref in sorted((launch.get('secret_env') or {}).items()):
        refs[ref] = fixture_value(ref)
        args += ['--secret-env', '%s=%s' % (var, ref)]
    if refs and any(v is None for v in refs.values()):
        row.update(launch='launch-failed', launch_error='no fixture value for %s' % sorted(k for k, v in refs.items() if v is None),
                   usable=False, core='not-run', usable_detail={'why': 'fixture secret missing'})
        return row
    if rn_port and refs:
        raise ValueError('RN board flows do not support secret launch arguments')
    if rn_port:   # #1334: a React Native dev client launches through the rn extension against the packager
        up = rn_up(dev, app['name'], rn_port, launch, args, launch['timeout_s'] + 60, adir / 'rn-front.stderr.log')
        row['launch_by'] = 'rn up --port %d' % rn_port
    else:
        up = fl(dev, args + (['--secrets', '-'] if refs else []), launch['timeout_s'] + 60, **({'stdin': json.dumps(refs)} if refs else {}))
    if GATE.on:
        row['cold_released_by'] = ticket.released_by or 'up returned'
    ticket.release()
    sess = session(dev)
    row.update(up_s=up.get('_s'), first_ui_s=(up.get('boot') or {}).get('first_ui'), cpus=(up.get('cpu_budget') or {}).get('cpus'),
               run=host_path(up.get('run')), app_run=own_app_run(up.get('run')) or (newest_app_run(t0) if CLI['single'] else None),
               recipe=(sess.get('recipe_sha256') or '')[:16] or None, variant=sess.get('variant'))
    core = flow.get('core') or {}
    row['gate'] = core.get('gate')
    if not up.get('ok'):
        err = up.get('error')
        row['launch'] = 'no-ui' if err == 'launch-failed' and up.get('ui') is False else \
            'timeout' if err in ('timeout', 'call-timeout') else 'launch-failed'
        row['launch_error'] = (up.get('message') or err or '')[:300]
        s = fl(dev, ['look', '--out', adir / 'last.png'], 30)   # the kept session's last frame
        row['last_png'] = 'last.png' if s.get('ok') else None
        row['usable'] = False
        alive = bool(fl(dev, ['status'], 20).get('app_alive'))
        row['usable_detail'] = {'why': {'no-ui': 'exited before first UI',
                                        'timeout': 'no first UI within %ds%s' % (launch['timeout_s'], ' (app alive, no frame)' if alive else '')}
                                .get(row['launch'], 'launch failed: ' + row['launch_error'][:120])}
        row['core'] = 'not-run'
    else:
        row['launch'] = 'ui'
        flow_body(dev, flow, adir, row, deadline)
    flow_end(row, t0)
    row['order_record'] = order_record(up, row.get('run'))   # L4-0136: did this launch have a first-touch order record to replay
    if GATE.on and GATE.gate_down:   # L4-0128: teardown deletes the session's prefix view (ext4 online discard): IO-heavy too
        dticket, dcold = GATE.admit(dev, app['name'] + ':down')
        row['down_gate'] = dcold
    else:
        dticket = None
    d = fl(dev, ['down', '--timeout', 120], 180)
    rn_reap(dev)
    if dticket:
        dticket.release()
    row['down_ok'] = bool(d.get('ok'))
    row['down_s'] = d.get('_s')
    row['seconds'] = round(time.time() - t0, 1)
    return row


def flow_body(dev, flow, adir, row, deadline):
    """lab 4 L4-0151: the part of an attempt after the app is up (first-run steps, usable checks, core steps, last frame and
    tree): shared by the scoreboard's attempts and `--flow --live` (a session someone else launched)"""
    core = flow.get('core') or {}
    if (flow.get('usable') or {}).get('before'):   # first-run prompts (each optional), then the usable polls
        row['before'], _ = run_core(dev, [dict(x, optional=True) for x in flow['usable']['before']], adir, deadline)
    ok, det = usable_check(dev, flow.get('usable', {}), adir, deadline)
    row['usable'], row['usable_detail'] = ok, det
    full = fl(dev, ['look', '--raw'], 60)   # lab 4 L4-0105: the full first-screen tree, for tappable-label coverage
    if full.get('ok'):
        (adir / 'usable.full.json').write_text(json.dumps(full.get('nodes'), indent=0))
        row['label_coverage'] = label_coverage.coverage(full.get('nodes') or [])
    if ok and core.get('steps'):
        steps, failed = run_core(dev, core['steps'], adir, deadline)
        row['steps'] = steps
        row['steps_ok'] = sum(1 for s in steps if s['ok'])
        row['steps_total'] = len(core['steps'])
        passed = not failed and len(steps) == len(core['steps'])
        if core.get('gate'):
            row['core'] = 'gated'
            row['preview'] = 'pass' if passed else 'fail'
        else:
            row['core'] = 'pass' if passed else 'fail'
        if failed:
            f = failed[0]
            row['core_why'] = 'step %d %s %s: %s' % (steps.index(f) + 1, f['step'], json.dumps(f.get('arg'))[:60], (f.get('error') or '')[:160])
            # lab 4 L4-0147: is each local backend of this flow still serving? (HA's one-off "Could not connect to the server."
            # in t47-w4p3a, both tries, with no record of the server's state: MEASURED, unattributable). `EXEC status` per fixture
            # right after the failing step; a down fixture is named in core_why, so the miss is not filed against the app.
            health = fixture_health(flow)
            if health:
                row['fixture_health'] = health
                down = [n for n, h in health.items() if not h.get('ok')]
                if down:
                    row['core_why'] += ' [fixture down: %s]' % ', '.join(down)
    else:
        row['core'] = 'gated' if core.get('gate') else ('not-run' if not ok else 'no-flow')
    s = capture_final_frame(dev, adir, row)
    row['last_png'] = 'last.png' if s.get('ok') else ('usable.png' if (adir / 'usable.png').exists() else None)
    # L4-0138 (TRIAGE #35): a core pass ends on a drawn frame: the flow's own last screenshot step when it has one (the
    # frame its last check saw; CompatProbe keeps running probes afterwards and one shows a black full-screen view, MEASURED
    # t39-a), else the last frame (taken before any redaction below)
    shots = [x['arg'] for x in row.get('steps') or [] if x.get('step') == 'screenshot' and x.get('ok')]
    evidence = adir / ('%s.png' % shots[-1]) if shots and (adir / ('%s.png' % shots[-1])).exists() else (adir / 'last.png' if s.get('ok') else None)
    if evidence is not None and not s.get('redacted') and (row.get('core') == 'pass' or row.get('preview') == 'pass'):
        try:
            blank, dom = drawn.frame_blank(evidence, upright=True)
        except Exception:   # noqa: BLE001
            blank, dom = False, None
        row['last_drawn'] = {'frame': evidence.name, 'blank': blank, 'dominant': dom}
        if blank:
            row['core_why'] = 'not drawn: the flow\'s last frame (%s) is %.1f%% one colour' % (evidence.name, 100 * dom)
            if row.get('core') == 'pass':
                row['core'] = 'fail'
            else:
                row['preview'] = 'fail'
    lt = tree(dev, adir, 'last', 30)
    row['alive_at_end'] = bool(lt.get('ok'))


def flow_end(row, t0):
    """lab 4 L4-0151: the native faults and end-of-flow verdicts (shared by attempts and `--flow --live`)"""
    row['app_run'] = row.get('app_run') or own_app_run(row.get('run')) or (newest_app_run(t0) if CLI['single'] else None)
    log = app_logs(row.get('app_run'))
    row['faults'] = faults(log)
    if row['faults']:   # a fault in an app that then exited is the app's own crash; anything else is flagged for review
        row['faults_attribution'] = 'app-crash' if row['launch'] != 'ui' or not row.get('alive_at_end') else 'unexplained'
    sig = classify(log)
    if sig and (not row['usable'] or row.get('core') == 'fail' or not row.get('alive_at_end', True)):
        row['signature'] = sig
    if row.get('core') == 'pass' and row['faults']:
        row['core'] = 'fail'
        row['core_why'] = '%d native faults' % row['faults']
    if row.get('core') == 'pass' and not row.get('alive_at_end'):
        row['core'] = 'fail'
        row['core_why'] = 'app not alive at the end'
    return row


def order_record(up, run):
    """lab 4 L4-0134/L4-0136: the launch's order-record check (up's in-line result, or RUN/order-check.json when it ran detached):
    state current / stale / missing, and whether it was queued for the background pass. None when the kit has no such check or the
    run directory is not readable by the caller."""
    oc = (up or {}).get('order_record') or {}
    if oc.get('state') == 'checking' and run:
        try:
            oc = json.loads((Path(run) / 'order-check.json').read_text().strip().splitlines()[-1])
        except (OSError, ValueError, IndexError):
            return {'state': 'checking'}
    if not oc:
        return None
    v = oc.get('variant') or {}
    return {k: x for k, x in (('state', oc.get('state')), ('why', oc.get('why')), ('queued', oc.get('queued')),
                              ('variant', v.get('decided') if v else None)) if x is not None}


def reason(r):
    if not r['usable']:
        base = (r.get('usable_detail') or {}).get('why') or '?'
        return base + (' - ' + r['signature'] if r.get('signature') else '')
    if r['core'] == 'fail':
        return (r.get('core_why') or '?') + (' - ' + r['signature'] if r.get('signature') and not r.get('alive_at_end') else '')
    if r['core'] == 'gated':
        return '%s-gated (pre-login preview %s)' % (r.get('gate'), r.get('preview', 'not run'))
    return ''


# ---- flake budget (lab 4 L4-0137) ------------------------------------------------------------------------------
def needs_retry(r):
    """a first try that failed: no usable screen, or a core flow that ran and failed (gated and not-run flows are not retried)"""
    if r.get('launch') == 'not-landed':   # L4-0147: nothing to retry
        return False
    return not r.get('usable') or r.get('core') == 'fail'


def apply_flake(r, retries):
    """Outcome per axis on the first-try row: pass (first try), flaky-pass (failed first, passed on a retry), fail (failed every
    try), or the core state itself when the core flow is gated or did not run. `flake` keeps the retries' results and reasons."""
    def axis(first_ok, retry_oks):
        return 'pass' if first_ok else 'flaky-pass' if any(retry_oks) else 'fail'
    out = {'usable': axis(bool(r.get('usable')), [bool(x.get('usable')) for x in retries])}
    if r.get('core') in ('pass', 'fail') or not r.get('usable'):
        out['core'] = axis(r.get('core') == 'pass', [x.get('core') == 'pass' for x in retries])
    else:
        out['core'] = r.get('core')
    r['outcome'] = out
    if retries:
        r['flake'] = {'retries': len(retries), 'results': [{'usable': bool(x.get('usable')), 'core': x.get('core'), 'device': x.get('device'),
                                                           'run': x.get('run'), 'why': reason(x)[:200]} for x in retries]}
    return r


def flake_counts(rows):
    rows = list(rows)
    oc = [r.get('outcome') or {} for r in rows]
    return {'retried': sorted(r['app'] for r in rows if r.get('flake')),
            'usable_flaky': sorted(r['app'] for r, o in zip(rows, oc) if o.get('usable') == 'flaky-pass'),
            'core_flaky': sorted(r['app'] for r, o in zip(rows, oc) if o.get('core') == 'flaky-pass'),
            'usable_fail': sorted(r['app'] for r, o in zip(rows, oc) if o.get('usable') == 'fail'),
            'core_fail': sorted(r['app'] for r, o in zip(rows, oc) if o.get('core') == 'fail')}


# ---- reports --------------------------------------------------------------------------------------------------
def pct(a, b):
    return round(100.0 * a / b, 1) if b else None


def summarise(rows_final, registry):
    apps = [a for a in registry if a.get('category', 'app') == 'app']
    fin = {r['app']: r for r in rows_final}
    got = [fin[a['name']] for a in apps if a['name'] in fin]
    n = len(got)
    usable = sum(1 for r in got if r['usable'])
    core = sum(1 for r in got if r['core'] == 'pass')
    login = [r for r in got if r.get('gate') in ('login', 'backend')]
    gated = [r for r in got if r.get('gate')]
    reasons = {}
    for r in got:
        k = reason(r)
        if not k:
            continue
        if r['core'] == 'gated' and r['usable']:
            key = '%s-gated core flow' % r.get('gate')
        else:
            key = re.sub(r'\s+', ' ', re.sub(r'\(.*?\)|\d+(\.\d+)?%?', '', k.split(' - ')[0])).strip()[:70]
            if r.get('signature'):
                key += ' (%s)' % re.sub(r'\s*\(SIG\w+\)$', '', r['signature']).split(':')[0]
        reasons.setdefault(key, []).append(r['app'])
    # lab 4 L4-0136: the founder's bar counts valid simulator builds. apps.json `mac_valid: false` marks a build that does not
    # launch on the real Mac iOS 26.5 simulator while its twin does (dime, loop, elementx-adhoc); both counts are reported and
    # Mac-valid is the headline. A registry without the field counts every app (mac_valid = all builds).
    valid = [fin[a['name']] for a in apps if a['name'] in fin and a.get('mac_valid', True) is not False]
    mu, mc = sum(1 for r in valid if r['usable']), sum(1 for r in valid if r['core'] == 'pass')
    mac_valid = {'apps': len(valid), 'usable': mu, 'usable_pct': pct(mu, len(valid)), 'core_pass': mc, 'core_pct': pct(mc, len(valid)),
                 'excluded': sorted(a['name'] for a in apps if a['name'] in fin and a.get('mac_valid', True) is False)}
    # L4-0137: flaky passes next to the first-try headline (never added to it)
    fk, fv = flake_counts(got), flake_counts(valid)
    mac_valid.update(usable_flaky=len(fv['usable_flaky']), core_flaky=len(fv['core_flaky']))
    # canon4.23 (root's rule): a core flow counts in the headline only if it passes on the Mac simulator. apps.json
    # `core_mac_limited: {why, evidence}` marks a Mac-valid build whose core flow fails on the Mac too (elementx: the unsigned
    # build's logout fatalError, MEASURED on the Mac). Its usable still counts; its core leaves the headline denominator.
    # Both numbers are reported: core over every Mac-valid app (above) and core over the Mac-achievable flows (headline).
    lim = {a['name'] for a in apps if a['name'] in fin and a.get('mac_valid', True) is not False and a.get('core_mac_limited')}
    ach = [r for r in valid if r['app'] not in lim]
    ac = sum(1 for r in ach if r['core'] == 'pass')
    mac_valid.update(core_mac_limited=sorted(lim), core_achievable={'apps': len(ach), 'core_pass': ac, 'core_pct': pct(ac, len(ach))})
    flake = dict(fk, mac_valid={k: fv[k] for k in fv},
                 counted=any(r.get('outcome') for r in got))
    fu = sorted(r['first_ui_s'] for r in got if isinstance(r.get('first_ui_s'), (int, float)))
    orec = {}
    for r in got:
        st = (r.get('order_record') or {}).get('state')
        if st:
            orec[st] = orec.get(st, 0) + 1
    return {'headline': 'mac_valid', 'mac_valid': mac_valid,
            'first_ui_median_s': (fu[len(fu) // 2] if len(fu) % 2 else round((fu[len(fu) // 2 - 1] + fu[len(fu) // 2]) / 2, 2)) if fu else None,
            'order_records': orec or None, 'flake': flake,
            'apps': n, 'usable': usable, 'usable_pct': pct(usable, n), 'core_pass': core,
            'core_pct_all': pct(core, n),
            'core_pct_excl_login_gated': pct(core, n - len(login)), 'login_gated': sorted(r['app'] for r in login),
            'core_pct_excl_all_gated': pct(core, n - len(gated)), 'gated': {r['app']: r['gate'] for r in gated},
            'bar': {'usable_target': 90, 'core_target': 80},
            'label_coverage': {'apps': sum(1 for r in got if r.get('label_coverage')),
                               'interactive': sum(r['label_coverage']['interactive'] for r in got if r.get('label_coverage')),
                               'labelled': sum(r['label_coverage']['labelled'] for r in got if r.get('label_coverage'))},
            'unexplained_faults': sorted(r['app'] for r in got if r.get('faults_attribution') == 'unexplained'),
            'builds': buildvariant.compare(fin, registry),   # L4-0139: None unless a run had --build-variant ...linux
            'top_reasons': sorted(([k, v] for k, v in reasons.items()), key=lambda x: -len(x[1]))}


def mac_valid_line(summary):
    """lab 4 L4-0136: the headline sentence (Mac-valid builds), or '' for a summary without it"""
    m = summary.get('mac_valid')
    if not m:
        return ''
    ca = m.get('core_achievable')
    head = ('core flow %s/%s = %s%% over the Mac-achievable flows (%s mac-limited: %s; %s/%s = %s%% over all Mac-valid apps)' % (
        ca['core_pass'], ca['apps'], ca['core_pct'], len(m['core_mac_limited']), ', '.join(m['core_mac_limited']), m['core_pass'], m['apps'],
        m['core_pct']) if ca and m.get('core_mac_limited') else 'core flow %s/%s = %s%%' % (m['core_pass'], m['apps'], m['core_pct']))
    return ('**Mac-valid builds (headline, first tries): usable %s/%s = %s%%, %s** (bar 90 / 80). Not counted: %s '
            '(they do not launch on the Mac iOS 26.5 simulator; their twins do).' % (
                m['usable'], m['apps'], m['usable_pct'], head, ', '.join(m['excluded']) or 'none'))


def flake_line(summary):
    """lab 4 L4-0137: the flake budget sentence, or '' when the run had no flake pass"""
    f = summary.get('flake') or {}
    if not f.get('counted'):
        return ''
    mv = f.get('mac_valid') or {}
    return ('**Flake budget:** %d app(s) failed a first try and ran once more at the end (%s). Flaky passes (not in the headline): '
            'usable %d (%s), core %d (%s); Mac-valid: usable +%d, core +%d. Failed again: usable %s; core %s.' % (
                len(f['retried']), ', '.join(f['retried']) or 'none', len(f['usable_flaky']), ', '.join(f['usable_flaky']) or 'none',
                len(f['core_flaky']), ', '.join(f['core_flaky']) or 'none', len(mv.get('usable_flaky', [])), len(mv.get('core_flaky', [])),
                ', '.join(f['usable_fail']) or 'none', ', '.join(f['core_fail']) or 'none'))


def write_reports(out_dir, ts, meta, rows, final, registry, summary):
    base = out_dir.parent
    names = [n for a in registry for n in (a['name'], a['name'] + buildvariant.SUFFIX)]   # L4-0139: each twin after its app
    doc = dict(meta, summary=summary, final=[final[n] for n in names if n in final], attempts=rows)
    builds = summary.get('builds')
    (base / ('%s.json' % ts)).write_text(json.dumps(doc, indent=1))
    reg = {a['name']: a for a in registry}
    md = ['# Scoreboard %s' % ts, '',
          '%s; %d devices; wall %.0f s; recipe %s; variant `%s`; CLI `%s` (%s).' % (meta['host'], meta['devices'], meta['wall_s'], meta.get('recipe'), meta.get('variant'),
                                                                     meta.get('cli', 'frostline'), meta.get('cli_mode', 'lab')),
          '', mac_valid_line(summary), '', flake_line(summary), '',
          # founder 12-16: public numbers count only what Apple's simulator runs; this all-builds line stays internal.
          'Internal only, never a public number: all builds, the '
          'builds Apple\'s simulator cannot run included: usable %s/%s = %s%% (bar 90%%). Core flow: %s/%s = %s%% all apps; %s%% '
          'without login-gated (%s); %s%% without any gated (%s) (bar 80%%).'
          % (summary['usable'], summary['apps'], summary['usable_pct'], summary['core_pass'], summary['apps'], summary['core_pct_all'],
             summary['core_pct_excl_login_gated'], ', '.join(summary['login_gated']) or 'none', summary['core_pct_excl_all_gated'],
             ', '.join('%s: %s' % kv for kv in summary['gated'].items()) or 'none'), '',
          'Tappable-label coverage (first screens, %s apps): **%s/%s** visible interactive elements have a name.' % (
              summary.get('label_coverage', {}).get('apps'), summary.get('label_coverage', {}).get('labelled'),
              summary.get('label_coverage', {}).get('interactive')), '']
    if meta.get('fixtures'):   # L4-0107
        md += ['Local backends: %s.' % '; '.join('%s %s %s (%.1f s)' % (f['name'], f['stage'], 'ok' if f.get('ok') else 'FAILED: %s' % f.get('error'),
                                                                      f.get('seconds') or 0) for f in meta['fixtures']) +
               (' Fixture values found and redacted: %s.' % meta['secret_scrub'] if meta.get('secret_scrub') else ''), '']
    if meta.get('io'):   # L4-0128: the disk this run saw, and how cold launches were scheduled
        io, sc = meta['io'], meta.get('scheduler') or {}
        md += ['Disk (%s, 1 Hz): mean %s IOPS, p95 %s; IO pressure some avg10 mean %s%%, full avg60 max %s%%, %s s saturated (full avg10 >= 50%%). '
               'Scheduler: order %s, cold launches at most %s%s.' % (
                   io.get('disk'), io.get('iops_mean'), io.get('iops_p95'), io.get('psi_some10_mean'), io.get('psi_full60_max'), io.get('saturated_s'),
                   sc.get('order'), sc.get('cold_max') or 'unlimited',
                   ' when IO some avg10 <= %s%%' % sc['io_some_max'] if sc.get('io_some_max') is not None else ''), '']
    md += ['| App | Class | Mac-valid | Framework | First UI (s) | Usable | Core | Outcome (usable / core) | Steps | Faults | Reason | Last screenshot |'
           + (' Linux-built (usable · core · first UI) |' if builds else ''),
           '|---|---|---|---|---|---|---|---|---|---|---|---|' + ('---|' if builds else '')]
    for a in registry:
        r = final.get(a['name'])
        if not r:
            continue
        oc = r.get('outcome') or {}
        md.append('| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | [png](%s/%s/%s) |' % (
            a['name'], a.get('category', 'app'), '-' if a.get('category', 'app') != 'app' else 'no' if a.get('mac_valid') is False else 'yes',
            a.get('framework'), r.get('first_ui_s'), 'yes' if r['usable'] else 'no',
            r['core'] + ('/' + r['preview'] if r.get('preview') else ''),
            ('%s / %s' % (oc.get('usable'), oc.get('core'))) if oc else '-',
            '%s/%s' % (r.get('steps_ok'), r.get('steps_total')) if r.get('steps_total') else '-', r.get('faults'),
            reason(r).replace('|', '/')[:220], ts, a['name'], r.get('last_png') or 'last.png')
            + (' %s |' % buildvariant.short((builds['per_app'].get(a['name']) or {}).get('linux')) if builds else ''))
    if builds:   # L4-0139
        md += [''] + buildvariant.md_section(builds)
    md += ['', '## Top failure reasons', '']
    for k, v in summary['top_reasons']:
        md.append('- %s: %s' % (k, ', '.join(v)))
    md += ['', 'Launch retries: %s. Attempts: %d. Native faults (all attempts): %d, of which in apps that kept running (unexplained): %d.' % (
        ', '.join(sorted({r['app'] for r in rows if 0 < r['attempt'] < 100})) or 'none', len(rows), sum(r.get('faults') or 0 for r in rows),
        sum(r.get('faults') or 0 for r in rows if r.get('faults_attribution') == 'unexplained'))]
    (base / ('%s.md' % ts)).write_text('\n'.join(md) + '\n')
    gallery(out_dir / 'gallery.html', ts, meta, summary, registry, final, prefix='')
    g = Path(CLI.get('gallery') or base.parent / 'gallery.html')
    gallery(g, ts, meta, summary, registry, final, prefix=os.path.relpath(out_dir.resolve(), g.resolve().parent) + '/')


def gallery(path, ts, meta, summary, registry, final, prefix):
    cards = []
    for a in registry:
        r = final.get(a['name'])
        if not r:
            continue
        u = 'pass' if r['usable'] else 'fail'
        c = r['core'] if r['core'] in ('pass', 'fail') else 'gated' if r['core'] == 'gated' else 'none'
        oc = r.get('outcome') or {}
        fl_note = ' · flaky pass on retry: %s' % ', '.join(k for k in ('usable', 'core') if oc.get(k) == 'flaky-pass') \
            if 'flaky-pass' in oc.values() else ''
        img = '%s%s/%s' % (prefix, a['name'], r.get('last_png') or 'last.png') if r.get('last_png') else ''
        mv = '' if a.get('category', 'app') != 'app' or a.get('mac_valid') is not False else ' · not Mac-valid (not counted in the headline)'
        bv = (summary.get('builds') or {}).get('per_app')
        if bv is not None and a.get('category', 'app') == 'app':   # L4-0139: the Linux-built bundle's result, or a dash
            mv += ' · Linux-built: %s' % buildvariant.short((bv.get(a['name']) or {}).get('linux'))
        cards.append('<article class="card"><div class="shot">%s</div><div class="meta"><h2>%s</h2><p class="sub">%s · %s%s%s</p>'
                     '<p><span class="pill %s">Usable %s</span> <span class="pill %s">Core %s</span></p><p class="why">%s</p></div></article>' % (
                         '<img loading="lazy" src="%s" alt="%s last screen">' % (html.escape(img), html.escape(a['name'])) if img else '<div class="noimg">no frame</div>',
                         html.escape(a['name']), html.escape(a.get('framework') or ''), html.escape(a.get('category', 'app')),
                         ' · first UI %ss' % r['first_ui_s'] if r.get('first_ui_s') else '', html.escape(mv + fl_note), u, u, c, html.escape(r['core'] + (' (preview %s)' % r['preview'] if r.get('preview') else '')),
                         html.escape(reason(r))))
    s = summary
    mv_s = s.get('mac_valid') or {'apps': s['apps'], 'usable': s['usable'], 'usable_pct': s['usable_pct'], 'core_pass': s['core_pass'],
                                  'core_pct': s['core_pct_all'], 'excluded': []}
    doc = '''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Frostline Scoreboard</title><style>
:root{--bg:#f6f7f9;--card:#fff;--ink:#1d2330;--mute:#5b6475;--ok:#1f7a4d;--okbg:#e3f4ea;--bad:#a2302a;--badbg:#fbe6e4;--gate:#8a5a00;--gatebg:#fbf0d9}
@media (prefers-color-scheme:dark){:root{--bg:#12151b;--card:#1b2029;--ink:#e8ebf1;--mute:#9aa3b2;--ok:#7fd6a5;--okbg:#173326;--bad:#f2a39b;--badbg:#3a1d1b;--gate:#f0c36a;--gatebg:#3a2e14}}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,-apple-system,Segoe UI,sans-serif}
main{max-width:1200px;margin:0 auto;padding:24px 16px}h1{font-size:24px;margin:0 0 6px}.lead{color:var(--mute);margin:0 0 18px}
.stats{display:flex;flex-wrap:wrap;gap:12px;margin-bottom:22px}.stat{background:var(--card);border-radius:12px;padding:12px 16px;min-width:150px}
.stat b{display:block;font-size:26px}.stat span{color:var(--mute);font-size:13px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:16px}
.card{background:var(--card);border-radius:14px;overflow:hidden;display:flex;flex-direction:column}
.shot{background:#000;aspect-ratio:402/874;display:flex;align-items:center;justify-content:center}.shot img{width:100%%;height:100%%;object-fit:contain}
.noimg{color:#999}.meta{padding:12px 14px}.meta h2{font-size:17px;margin:0}.sub{color:var(--mute);margin:2px 0 8px;font-size:13px}
.pill{display:inline-block;border-radius:999px;padding:2px 10px;font-size:12px;font-weight:600;margin-right:4px}
.pill.pass{background:var(--okbg);color:var(--ok)}.pill.fail{background:var(--badbg);color:var(--bad)}.pill.gated,.pill.none{background:var(--gatebg);color:var(--gate)}
.why{color:var(--mute);font-size:13px;margin:8px 0 0;word-break:break-word}</style></head><body><main>
<h1>Frostline alpha scoreboard</h1><p class="lead">Run %s on %s, %d devices, recipe %s, CLI %s. Bar: 90%% usable screen, 80%% core flows.</p>
<div class="stats"><div class="stat"><b>%s%%</b><span>usable, Mac-valid builds (%s/%s)</span></div><div class="stat"><b>%s%%</b><span>core flow, Mac-valid builds (%s/%s)</span></div>
<div class="stat"><b>%s%%</b><span>internal: usable, all builds (%d/%d)</span></div><div class="stat"><b>%s%%</b><span>internal: core flow, all builds (%s/%s)</span></div>
<div class="stat"><b>%s%%</b><span>core flow without any gated</span></div></div><p class="lead">%s</p>
<div class="grid">%s</div></main></body></html>''' % (
        html.escape(ts), html.escape(meta['host']), meta['devices'], html.escape(str(meta.get('recipe'))), html.escape(str(meta.get('cli_mode', 'lab'))),
        mv_s['usable_pct'], mv_s['usable'], mv_s['apps'], mv_s['core_pct'], mv_s['core_pass'], mv_s['apps'],
        s['usable_pct'], s['usable'], s['apps'], s['core_pct_all'], s['core_pass'], s['apps'], s['core_pct_excl_all_gated'],
        html.escape('Headline: Mac-valid builds. Not counted there: %s (they do not launch on the Mac iOS 26.5 simulator; their twins do).'
                    % (', '.join(mv_s.get('excluded') or []) or 'none')), '\n'.join(cards))
    path.write_text(doc)


# ---- fixtures -------------------------------------------------------------------------------------------------
FIXTURES = {}   # name -> {"exec": path, "secrets": path, ...}: exec fixtures that are up (L4-0107)


def run_fixture(fx, args, timeout):
    t = time.time()
    try:
        p = subprocess.run([sys.executable, '-I', fx['exec']] + args, capture_output=True, text=True, timeout=timeout,
                           cwd=str(Path(fx['exec']).parent))
        lines = p.stdout.strip().splitlines()
        out = json.loads(lines[-1]) if lines else {'ok': False, 'error': 'no output', 'stderr': p.stderr[-300:]}
        out['ok'] = bool(out.get('ok')) and p.returncode == 0
    except (subprocess.TimeoutExpired, ValueError, OSError) as e:
        out = {'ok': False, 'error': repr(e)[:200]}
    out['_s'] = round(time.time() - t, 1)
    return out


def fixture_health(flow):
    """lab 4 L4-0147: {name: {ok, error}} from `EXEC status` of each exec fixture this flow declares (bounded: 30 s each)"""
    out = {}
    for fx in flow.get('fixtures', []):
        name = fx.get('name') or (Path(fx['exec']).stem if fx.get('exec') else None)
        if not fx.get('exec'):
            continue
        if name not in FIXTURES:   # L4-0151: declared but never up (t52-lball: lemmy "127.0.0.1:443 is busy", GoToSocial held it)
            out[name] = {'ok': False, 'error': 'not up this run (see the run\'s fixtures log)', 's': 0}
            continue
        r = run_fixture(FIXTURES[name], ['status'], 30)
        out[name] = {'ok': bool(r.get('ok')), 'error': r.get('error'), 's': r.get('_s')}
    return out


FIXTURE_LOCK = threading.Lock()
FIXTURE_RESTARTS = {}   # name -> restarts this run (L4-0154)
FIXTURE_RESTART_MAX = int(os.environ.get('FROSTLINE_FIXTURE_RESTART_MAX', '3'))
FIXTURE_LOG = []        # the run's fixture log (start_fixtures' list), so restarts land in it too
PAST_SECRETS = set()


def ensure_fixtures(flow):
    """lab 4 L4-0154 (t54: the Home Assistant fixture was down at wave 4's failing step, both tries): before each attempt,
    `EXEC status` every exec fixture the flow declares; one that is up for this run but not serving is restarted (`down`, then
    `up`: fresh data and credentials, which the flow reads at type time). Bounded per fixture per run. Returns the restarts."""
    done = []
    with FIXTURE_LOCK:   # one check per fixture at a time (attempts run on several devices)
        for fx in flow.get('fixtures', []):
            name = fx.get('name') or (Path(fx['exec']).stem if fx.get('exec') else None)
            if not fx.get('exec') or name not in FIXTURES:
                continue
            h = run_fixture(FIXTURES[name], ['status'], 30)
            if h.get('ok'):
                continue
            entry = {'name': name, 'stage': 'restart', 'status': {k: h.get(k) for k in ('alive', 'serving', 'error')},
                     'n': FIXTURE_RESTARTS.get(name, 0) + 1}
            if FIXTURE_RESTARTS.get(name, 0) >= FIXTURE_RESTART_MAX:
                entry.update(ok=False, error='restart cap (%d) reached' % FIXTURE_RESTART_MAX)
            else:
                FIXTURE_RESTARTS[name] = entry['n']
                spec = {'exec': FIXTURES[name]['exec']}
                try:   # keep the old credentials for the scrub: earlier attempts may have typed them
                    PAST_SECRETS.update(str(v) for v in json.loads(Path(FIXTURES[name]['secrets']).read_text()).values() if str(v))
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    pass
                d = run_fixture(FIXTURES[name], ['down'], 120)
                r = run_fixture(spec, ['up'], float(fx.get('timeout_s', 600)))
                entry.update(ok=bool(r.get('ok')), down_ok=bool(d.get('ok')), seconds=r.get('_s'), error=r.get('error'))
                if r.get('ok'):
                    FIXTURES[name] = dict(FIXTURES[name], secrets=r.get('secrets'))
                    if r.get('trust_roots'):   # a restarted fixture may mint a new lab CA (L4-0124): trust it like at start
                        added = [trust_cli(['add-root', path]) for path in r['trust_roots']]
                        FIXTURES[name]['trusted'] = list(FIXTURES[name].get('trusted') or []) + \
                            [x['added']['sha256'][:16] for x in added if x.get('ok')]
                        entry['trusted_roots'] = sum(1 for x in added if x.get('ok'))
            FIXTURE_LOG.append(entry)
            print(json.dumps({'fixture': entry}), flush=True)
            done.append({k: entry.get(k) for k in ('name', 'n', 'ok', 'seconds', 'error')})
    return done


USER_SECRETS = {}   # lab 4 L4-0151: `--secrets FILE` values ("FIXTURE.KEY" or "KEY" -> value); never printed or written


def load_user_secrets(path):
    """lab 4 L4-0151: {"FIXTURE.KEY": "v"} or {"FIXTURE": {"KEY": "v"}} (or "-" = stdin). The values win over a fixture's own"""
    doc = json.loads(sys.stdin.read() if path == '-' else Path(path).read_text())
    if not isinstance(doc, dict):
        raise ValueError('a secrets file is a JSON object')
    for k, v in doc.items():
        if isinstance(v, dict):
            USER_SECRETS.update({'%s.%s' % (k, kk): str(vv) for kk, vv in v.items()})
        else:
            USER_SECRETS[str(k)] = str(v)
    return len(USER_SECRETS)


def fixture_value(ref):
    if ref in USER_SECRETS:   # L4-0151
        return USER_SECRETS[ref]
    name, _, key = ref.partition('.')
    fx = FIXTURES.get(name)
    try:
        return str(json.loads(Path(fx['secrets']).read_text())[key]) if fx and fx.get('secrets') else None
    except (OSError, ValueError, KeyError):
        return None


def fixture_secrets():
    vals = {v for v in USER_SECRETS.values() if v}   # L4-0151: --secrets values are scrubbed like a fixture's
    vals |= PAST_SECRETS   # L4-0154: a restarted fixture's earlier credentials (typed by earlier attempts) are scrubbed too
    for fx in FIXTURES.values():
        try:
            vals |= {str(v) for v in json.loads(Path(fx['secrets']).read_text()).values() if str(v)}
        except (OSError, ValueError, KeyError, TypeError):
            pass
    # L4-0126: an app may show a handle or email without its domain (Bluesky's "fl-xxxx" for "fl-xxxx.test", turn 30
    # run e2e3), which an exact match misses. Also redact the local part when it is long enough to be specific.
    # L4-0127: only handle- or email-shaped values (no scheme, port or path: T3's pairing URL made "http://127" a "local
    # part" and every loopback URL in the app logs was redacted, turn 31), and a local part with a letter in it.
    shaped = re.compile(r'^[A-Za-z0-9_%+-][A-Za-z0-9._%+-]*[.@][A-Za-z0-9.-]+$')
    vals |= {l for l in (re.split(r'[.@]', v, 1)[0] for v in list(vals) if shaped.match(v))
             if len(l) >= 8 and re.search(r'[A-Za-z]', l)}
    return vals


# L4-0139: every fixture password is 'Fl-' + token_urlsafe (fixtures/*/backend.py), so the shape also catches a value from an
# earlier run, whose secrets file is gone (MEASURED turn 40 sweep: 175 such values in 14 lab 4 files from turn 38's direct runs).
SECRET_SHAPE = re.compile(r'Fl-[A-Za-z0-9_-]{12,}')
# lab 4 L4-0149: fixture user names are 'frosty'/'labadmin' + 6 hex digits (fixtures/_lib/fx.py new_user), with their .test /
# e-mail forms; an earlier run's name is no longer in any secrets file (MEASURED t50 sweep: 192 in 45 lab 4 report files, turns 38-39)
USER_SHAPE = re.compile(r'(?:frosty|labadmin)[0-9a-f]{6}(?:\.test|@frostline\.test|@lab\.invalid)?')


def redact_rows(objs, secrets):
    """L4-0138: replace every fixture value inside these (nested lists and dicts of strings) in place; returns the count"""
    order = sorted(secrets, key=len, reverse=True)
    hits = [0]

    def fix(x):
        if isinstance(x, str):
            y = x
            for v in order:
                if v in y:
                    y = y.replace(v, '<redacted>')
            y = USER_SHAPE.sub('<redacted>', SECRET_SHAPE.sub('<redacted>', y))
            hits[0] += y != x
            return y
        if isinstance(x, list):
            for i, v in enumerate(x):
                x[i] = fix(v)
        elif isinstance(x, dict):
            for k in list(x):
                x[k] = fix(x[k])
        return x
    for o in objs:
        fix(o)
    return hits[0]


SCRUB_SKIP = {'.png', '.jpg', '.jpeg', '.mp4', '.mov', '.raw', '.rgba', '.gz', '.zst', '.tar'}   # L4-0149: frames, no text


SCRUB = {'no_access': [], 'no_write': [], 'by_service_user': 0, 'service_user_checked': 0}   # lab 4 L4-0151: what this run could not scrub


def _scrub_files(root, stats):
    """lab 4 L4-0151: the files under ROOT, never raising: a dir or file the caller cannot reach is recorded in
    stats['no_access'] (an installed kit's run dirs are its service user's, mode 0700: Path.exists()/rglob raised
    PermissionError and the build stream's final scrub crashed, MEASURED canon4.25 installed mode)"""
    root = Path(root)
    try:
        os.stat(root)
    except FileNotFoundError:
        return []
    except OSError:
        stats['no_access'].append(str(root))
        return []
    if not os.path.isdir(root):
        return [root]
    out = []

    def err(e):
        stats['no_access'].append(str(getattr(e, 'filename', None) or root))
    for d, _, names in os.walk(root, onerror=err):
        for n in names:
            q = Path(d) / n
            if q.suffix.lower() not in SCRUB_SKIP and not q.is_symlink():
                out.append(q)
    return out


def scrub_secrets(paths, secrets, stats=None):
    """L4-0107 guard: no fixture value may stay in the run's outputs or the apps' own logs. Counts and redacts in place;
    the value itself is never printed. lab 4 L4-0151: never raises. What the caller cannot read or rewrite goes to
    SCRUB (no_access / no_write); service_scrub() then hands those dirs to the CLI's service user, and secret_audit counts
    what is still left as "not scrubbed"."""
    stats = SCRUB if stats is None else stats
    hits = 0
    for root in paths:
        # L4-0149: every row's session dir is scrubbed since canon4.26, so its frames and images (no text) are not read
        anchor = Path(root) if os.path.isdir(root) else Path(root).parent
        for p in _scrub_files(root, stats):
            try:
                # L4-0149: a log is where the observer wrote field text: logs are checked up to 1 GiB (other files 64 MiB)
                limit = (1 << 30) if p.suffix == '.log' else (64 << 20)
                if p.lstat().st_size > limit:
                    continue
                b, st = read_regular(anchor, p, limit + 1)   # SEC-H2: the app could have put a link or FIFO at any name
                if len(b) > limit:
                    continue
            except FileNotFoundError:
                continue
            except OSError:
                stats['no_access'].append(str(p))
                continue
            new = b
            for v in sorted(secrets, key=len, reverse=True):   # whole values before their local parts
                new = new.replace(v.encode(), b'<redacted>')
            new = re.sub(SECRET_SHAPE.pattern.encode(), b'<redacted>', new)   # L4-0139
            new = re.sub(USER_SHAPE.pattern.encode(), b'<redacted>', new)   # L4-0149
            if new != b:
                hits += 1
                try:
                    if os.geteuid() != 0 and (st.st_uid != os.geteuid() or not st.st_mode & 0o200):
                        raise PermissionError(p)   # a read-only log stays as it is: the replace would not need its write bit
                    replace_regular(anchor, p, new, st)
                except OSError:   # L4-0151: readable, not ours to rewrite (a root- or service-owned log)
                    stats['no_write'].append(str(p))
    return hits


def service_scrub(secrets, stats=None):
    """lab 4 L4-0151: the dirs the caller could not scrub (an installed kit's run dirs) are scrubbed by the CLI itself, as its
    service user: `frostline _scrub` (canon4.27+), the values and paths on stdin, never in argv. A kit without it leaves them
    counted as not scrubbed. Returns the number of files it redacted."""
    stats = SCRUB if stats is None else stats
    blocked = sorted(set(stats['no_access']) | set(stats['no_write']))
    if not blocked:
        return 0
    try:
        p = subprocess.run([CLI['path'], '_scrub'], input=json.dumps({'paths': blocked, 'values': sorted(secrets or ())}),
                           capture_output=True, text=True, timeout=600, env=ENV)
        r = json.loads(p.stdout.strip().splitlines()[-1])
    except (subprocess.TimeoutExpired, ValueError, IndexError, OSError) as e:
        r = {'ok': False, 'error': repr(e)[:120]}
    if not r.get('ok'):
        stats['service_user_error'] = (r.get('error') or 'failed') if r.get('error') != 'usage' else 'this kit has no frostline _scrub'
        return 0
    done = set(r.get('scrubbed') or [])
    stats['by_service_user'] += int(r.get('files_redacted') or 0)
    stats['service_user_checked'] += int(r.get('files_checked') or 0)
    stats['no_access'] = [x for x in stats['no_access'] if x not in done]
    stats['no_write'] = [x for x in stats['no_write'] if x not in done]
    return int(r.get('files_redacted') or 0)


def secret_audit(out_dir, ts, secrets, log_dirs=()):
    """L4-0139: after the reports are written, count fixture values (and the password shape) left in OUT/<ts>/, OUT/<ts>.json/.md
    and the latest-run gallery; redact any (the count says the scrub missed something). OUT/<ts>/secret-audit.json; counts only."""
    base = out_dir.parent
    paths = [out_dir] + [base / ('%s.%s' % (ts, x)) for x in ('json', 'md')] + [Path(CLI.get('gallery') or base.parent / 'gallery.html')]
    left = scrub_secrets(paths, secrets or set())   # L4-0151: missing and unreadable paths are handled inside
    left_logs = scrub_secrets([Path(p) for p in log_dirs], secrets or set())   # canon4.26: session/app logs too
    # inside OUT/<ts>/: nightly.py's --order-from takes the newest OUT/*.json as the previous run (MEASURED t40-b picked this file)
    # L4-0149: how many stderr.log the audit saw (a 0 above means something only when this is not 0)
    left_logs += service_scrub(secrets)   # L4-0151: what the caller could not reach, by the CLI's service user
    n_stderr = sum(1 for d in log_dirs for f in _scrub_files(d, {'no_access': []}) if f.name == 'stderr.log')
    not_scrubbed = sorted(set(SCRUB['no_access']) | set(SCRUB['no_write']))
    (out_dir / 'secret-audit.json').write_text(json.dumps({'files_with_values_after_reports': left,
                                                          'log_files_with_values_after_scrub': left_logs,
                                                          'stderr_logs_checked': n_stderr,
                                                          # L4-0151: counted, never silent (an installed kit's run dirs)
                                                          'not_scrubbed_no_access': len(not_scrubbed),
                                                          'not_scrubbed_paths': not_scrubbed[:50],
                                                          'scrubbed_by_service_user': SCRUB['by_service_user'],
                                                          'service_user_checked': SCRUB['service_user_checked'],
                                                          'service_user_error': SCRUB.get('service_user_error')}))
    left += left_logs
    if left:
        print(json.dumps({'secret_audit': 'values found after the reports and redacted', 'files': left}), flush=True)
    if not_scrubbed:
        print(json.dumps({'secret_audit': 'not scrubbed: no access', 'paths': len(not_scrubbed),
                          'why': SCRUB.get('service_user_error') or 'the caller cannot read or rewrite them'}), flush=True)
    return left


TRUST_DEVICES = [None]   # devices whose trust roots a fixture's CA goes into (#800: roots belong to one device); None = the CLI's own default


def trust_cli(args):
    """lab 4 L4-0124: `frostline device trust ...` on every device the run drives (#800 files a root under one device; with no --device
    the root would belong to the CLI's default device and no worker's app would trust the fixture's CA: icecubes and mastodon
    core failed on 4.37.10 B2 that way). One answer comes back: the first failure, else the first device's."""
    res = None
    try:
        for dv in (TRUST_DEVICES if args and args[0] in ('add-root', 'remove-root') else [None]):
            pre = [CLI['path']] + (['--device', dv] if dv and not CLI['single'] else [])
            words = {'add-root': ['device', 'trust'], 'remove-root': ['device', 'untrust'], 'list': ['status']}.get(args[0] if args else '', ['device', 'trust'])
            p = subprocess.run(pre + words + [str(a) for a in args[1:]] + ['--json'], capture_output=True, text=True, timeout=60, env=ENV)
            r = json.loads(p.stdout.strip().splitlines()[-1])
            if res is None or (res.get('ok') and not r.get('ok')):
                res = r
        return res
    except (subprocess.TimeoutExpired, ValueError, IndexError, OSError) as e:
        return {'ok': False, 'error': repr(e)[:200]}


def stop_fixtures(log):
    for name, fx in list(FIXTURES.items()):
        untrusted = [trust_cli(['remove-root', sha]).get('ok') for sha in fx.get('trusted', [])]   # L4-0124
        r = run_fixture(fx, ['down'], 120)
        log.append({'name': name, 'stage': 'down', 'ok': r.get('ok'), 'pgdata_deleted': r.get('pgdata_deleted'),
                    'data_deleted': r.get('data_deleted'), 'roots_removed': sum(map(bool, untrusted)),
                    'blocked_outbound': r.get('blocked_outbound'), 'seconds': r['_s']})
        FIXTURES.pop(name, None)


def start_fixtures(flows, root, log=None, out_dir=None):
    """L4-0173: with out_dir, each static file server's request log (client, time, request line, status) goes to
    out_dir/static-PORT.log, and teardown adds its per-path request counts to the fixture log: an app that never fetched
    its fixture is told apart from one whose fetch was served"""
    global FIXTURE_LOG
    if log is not None:
        FIXTURE_LOG = log   # L4-0154: ensure_fixtures' restarts are logged with the run's fixtures
    procs, seen = [], set()
    for f in flows.values():
        for fx in f.get('fixtures', []):
            if fx.get('exec'):   # L4-0107: a local backend started for this run and stopped after it
                name = fx.get('name') or Path(fx['exec']).stem
                if name in FIXTURES or name in seen:
                    continue
                seen.add(name)
                spec = {'exec': str((root / fx['exec']).resolve())}
                r = run_fixture(spec, ['up'], float(fx.get('timeout_s', 600)))
                entry = {'name': name, 'stage': 'up', 'ok': r.get('ok'), 'seconds': r['_s'], 'error': r.get('error'),
                         'api': r.get('api'), 'listen': r.get('listen')}
                if log is not None:
                    log.append(entry)
                print(json.dumps({'fixture': entry}), flush=True)
                if r.get('ok'):
                    FIXTURES[name] = dict(spec, secrets=r.get('secrets'))
                    # L4-0124: a fixture's lab-only CA goes into the device user trust store for this run (removed at down)
                    added = [trust_cli(['add-root', path]) for path in r.get('trust_roots') or []]
                    FIXTURES[name]['trusted'] = [x['added']['sha256'][:16] for x in added if x.get('ok')]
                    entry['trusted_roots'] = len(FIXTURES[name]['trusted'])
                    if len(FIXTURES[name]['trusted']) != len(r.get('trust_roots') or []):
                        entry['ok'] = False
                        entry['error'] = 'trust add-root failed'
                continue
            port = int(fx['port'])
            if port in seen:
                continue
            seen.add(port)
            d = (root / fx['dir']).resolve()
            err, logp = subprocess.DEVNULL, None
            if out_dir is not None:
                logp = Path(out_dir) / ('static-%d.log' % port)
                err = open(logp, 'ab')
            p = subprocess.Popen([sys.executable, '-u', '-m', 'http.server', str(port), '--bind', '127.0.0.1', '--directory', str(d)],
                                 stdout=subprocess.DEVNULL, stderr=err, start_new_session=True)
            if logp is not None:
                err.close()
                p.fl_static = (port, logp)
            procs.append(p)
    time.sleep(1 if procs else 0)
    return procs


def _run_all(a, here, out_dir, run_list, flows, variant, fixtures, fixture_log):
    """the scoreboard's workers and flake-retry passes (lab 4 L4-0151: moved out of main() so that main's try/finally covers
    the fixtures from their start; results go to RUN_STATE)"""
    global GATE
    GATE = diskaware.ColdGate(a.cold_max, a.io_some_max, a.cold_wait_max_s, a.cold_hold_max_s, gate_down=a.gate_down)
    order = a.order or ('flow' if GATE.on else 'expect')
    q = queue.Queue()
    if order == 'flow':   # L4-0128: long flows first, so later cold launches overlap earlier apps' flow steps
        prior = None
        if a.order_from:
            try:
                prior = json.loads(Path(a.order_from).read_text())
            except (OSError, ValueError):
                prior = None
        queued = diskaware.order_apps(run_list, flows, prior)
    else:   # longest launches first so the tail is short
        queued = sorted(run_list, key=lambda x: -float(flows[x['name']].get('launch', {}).get('expect_s', 60)))
    for x in queued:
        q.put(x)
    sampler = diskaware.IOSampler(out_dir / 'io.jsonl', GATE)
    sampler.start()
    rows, final, lock = [], {}, threading.Lock()
    t_start = time.time()

    retry_rows = {}   # L4-0137: app -> [rows of each flake-retry pass]
    # L4-0151: main() reads these (the containers fill in place), also after an interrupted run
    RUN_STATE.update(rows=rows, final=final, retry_rows=retry_rows, queued=queued, order=order, t_start=t_start)

    def worker(dev, q=q, rdir=out_dir, k0=0, sink=None):
        while True:
            try:
                app = q.get_nowait()
            except queue.Empty:
                return
            fl_ = flows[app['name']]
            tries = 1 + int(fl_.get('launch', {}).get('retries', a.retries))
            for k in range(k0, k0 + tries):
                try:
                    r = attempt(dev, app, fl_, rdir, a.devices, variant, a.cpus, k, a.label)
                except BaseException as e:   # noqa: BLE001  (a runner bug must not take the device's queue down)
                    # L4-0126: BaseException, not Exception: a SystemExit raised inside attempt() (canon_variant() on a
                    # wrong launcher, turn 29 run A) ended the worker thread silently and dropped its apps without a row.
                    if isinstance(e, KeyboardInterrupt):
                        raise
                    fl(dev, ['down', '--timeout', 120], 180)
                    r = {'app': app['name'], 'device': dev, 'attempt': k, 'launch': 'runner-error', 'usable': False,
                         'usable_detail': {'why': 'runner error: %r' % e}, 'core': 'not-run', 'faults': None}
                if sink is not None:
                    r['flake_retry'] = True
                with lock:
                    rows.append(r)
                    if sink is None:
                        final[app['name']] = r
                    elif r.get('launch') in ('ui', 'no-ui') or k == k0 + tries - 1:
                        sink.setdefault(app['name'], []).append(r)
                print(json.dumps({x: r.get(x) for x in ('app', 'device', 'attempt', 'flake_retry', 'launch', 'first_ui_s', 'usable', 'core', 'preview',
                                                        'steps_ok', 'steps_total', 'faults', 'cpus', 'seconds')} |
                                 {'cold_wait_s': (r.get('cold_gate') or {}).get('cold_wait_s'), 'why': reason(r)[:160]}), flush=True)
                if r.get('launch') in ('ui', 'no-ui'):
                    break

    th = [threading.Thread(target=worker, args=(device,)) for device in a.device_names]
    try:
        for t in th:
            t.start()
            time.sleep(0.5)
        for t in th:
            t.join()
        # L4-0137 flake budget: every app whose first try failed (usable, or a core flow that ran and failed) runs again, once per
        # --flake-retry pass, at the end of the run while the local backends are still up. Its rows go to OUT/_retry and to
        # `flake` on the first-try row; the headline is not changed by them.
        for n in range(a.flake_retry):
            again = [x for x in queued if x['name'] in final and needs_retry(final[x['name']]) and
                     not any(not needs_retry(r) for r in retry_rows.get(x['name'], []))]
            if not again:
                break
            print(json.dumps({'flake_retry': n + 1, 'apps': [x['name'] for x in again]}), flush=True)
            q2 = queue.Queue()
            for x in again:
                q2.put(x)
            th2 = [threading.Thread(target=worker, args=(device, q2, out_dir / '_retry' / str(n + 1), 100 * (n + 1), retry_rows))
                   for device in a.device_names[:len(again)]]
            for t in th2:
                t.start()
                time.sleep(0.5)
            for t in th2:
                t.join()
    finally:
        RUN_STATE['io_summary'] = sampler.stop()


# ---- one flow (lab 4 L4-0151) ---------------------------------------------------------------------------------
# `frostline test flow FILE.json` hands scoreboard flow files to this mode, so the scoreboard and an agent run one format (the
# build stream walked flows/<app>.json by hand: the installed `frostline test flow` read only its Maestro-style YAML).
STEP_KINDS = {'wait', 'screenshot', 'ui_tree', 'changed', 'tap', 'tap_label', 'tap_text', 'tap_any', 'tap_color', 'tap_hosted',
              'expect', 'expect_any', 'expect_gone', 'swipe', 'swipe_label', 'type', 'key', 'key_timeline', 'hold', 'back', 'wait_stable', 'fixture_cmd',
              'color_frac', 'not_blank', 'min_interactive', 'alive', 'multitouch', 'record_start', 'record_stop', 'audio', 'geometry'}   # L4-0152
FLOW_TOP = {'launch', 'usable', 'core', 'fixtures', 'alerts', 'budget_s', 'wave', 'variant', 'mac', 'notes', 'note', 'source', 'why'}


def check_flow(flow, here):
    """every problem with a flow file, before anything runs: unknown step kinds, step lists that are not lists of one-kind
    maps, missing fixture scripts, secret refs to undeclared fixtures (with no --secrets value). [] = runnable"""
    errs = []
    if not isinstance(flow, dict):
        return ['a flow is a JSON object']
    names = set()
    for fx in flow.get('fixtures') or []:
        if fx.get('exec'):
            names.add(fx.get('name') or Path(fx['exec']).stem)
            if not (here / fx['exec']).is_file():
                errs.append('fixture %s: no script at %s' % (fx.get('name'), here / fx['exec']))
        elif fx.get('dir') and not (here / fx['dir']).is_dir():
            errs.append('fixture dir %s missing' % fx['dir'])
    refs = []
    for part, steps in (('usable.before', (flow.get('usable') or {}).get('before')), ('core.steps', (flow.get('core') or {}).get('steps'))):
        if steps is None:
            continue
        if not isinstance(steps, list):
            errs.append('%s is not a list' % part)
            continue
        for i, st in enumerate(steps, 1):
            if not isinstance(st, dict) or not st:
                errs.append('%s step %d: not a step map' % (part, i))
                continue
            k = next(iter(st))
            if k not in STEP_KINDS:
                errs.append('%s step %d: unknown step %r (the first key names the step; known: %s)' % (part, i, k, ', '.join(sorted(STEP_KINDS))))
            if k == 'fixture_cmd' and st[k] not in names:
                errs.append('%s step %d: fixture_cmd %r is not one of this flow\'s fixtures' % (part, i, st[k]))
            v = st[k]
            if isinstance(v, dict) and v.get('secret'):
                refs.append(v['secret'])
            if st.get('type_secret'):
                refs.append(st['type_secret'])
    launch = flow.get('launch') or {}
    refs += [x['secret'] for x in launch.get('app_args', []) if isinstance(x, dict) and x.get('secret')]
    refs += list((launch.get('secret_env') or {}).values())
    for r in refs:
        if r not in USER_SECRETS and r.partition('.')[0] not in names:
            errs.append('secret %r: no fixture %r in this flow and no --secrets value' % (r, r.partition('.')[0]))
    return errs


def flow_app(a, here, name):
    """the app entry to launch for --flow: --app (an added name, or a path), else the registry entry with the flow's name"""
    if a.app:
        if a.app.endswith('.app') or os.sep in a.app:
            return {'name': name, 'app': str(Path(a.app).expanduser())}
        ADDED[a.app] = {'ok': True}   # launched by name (`frostline up NAME`), as an added app is
        return {'name': a.app, 'app': a.app}
    try:
        reg = load_registry(a.apps)['apps']
    except (OSError, ValueError, KeyError):
        reg = []
    x = next((reroot(x, a.app_root) for x in reg if x['name'] == name), None)
    if x and (x.get('app') and Path(x['app']).exists() or (x.get('installed') or {}).get('app')):
        return dict(x)
    return None


def flow_main(a, here):
    """lab 4 L4-0151: one scoreboard flow on one device. Exit 0 = core pass (a gated flow: its preview passed), 11 = it ran and
    did not pass (frostline's flow-failed), 2 = usage, 12 = the file is not a runnable flow (as `frostline test flow` exits for an unsupported YAML command)"""
    fpath = Path(a.flow).expanduser().resolve()
    name = fpath.stem
    out = lambda o: print(json.dumps(o), flush=True)
    try:
        flow = json.loads(fpath.read_text())
    except (OSError, ValueError) as e:
        out({'ok': False, 'cmd': 'flow', 'error': 'unsupported', 'message': 'cannot read %s: %s' % (fpath, e)})
        return 12
    if a.secrets:
        try:
            load_user_secrets(a.secrets)
        except (OSError, ValueError) as e:
            out({'ok': False, 'cmd': 'flow', 'error': 'usage', 'message': '--secrets: %s' % str(e)[:200]})
            return 2
    errs = check_flow(flow, here)
    if a.no_fixtures:   # the user's own servers: secret refs must come from --secrets
        errs = [e for e in errs if not e.startswith('fixture ')]
    if errs:
        out({'ok': False, 'cmd': 'flow', 'error': 'unsupported', 'file': str(fpath), 'message': errs[0], 'problems': errs})
        return 12
    miss = missing_pixel_modules()
    if miss and not a.check:   # lab 4 t90: every step's ready wait checks drawn pixels; say so before a launch, not per step
        out({'ok': False, 'cmd': 'flow', 'error': 'missing-dependency', 'file': str(fpath),
             'message': 'flow pixel checks need %s, which %s not installed' % (' and '.join(miss), 'is' if len(miss) == 1 else 'are'),
             'next': PIXEL_INSTALL})
        return 1
    app = None
    if not a.live:
        app = flow_app(a, here, name)
        if app is None:
            out({'ok': False, 'cmd': 'flow', 'error': 'usage', 'message': 'no app for %s: pass --app NAME|PATH.app (an added app or a '
                 'simulator build) or --live (the app that is up now)' % name})
            return 2
    if a.check:
        steps = (flow.get('core') or {}).get('steps') or []
        out({'ok': True, 'cmd': 'flow', 'file': str(fpath), 'check': True, 'steps': len(steps), 'gate': (flow.get('core') or {}).get('gate'),
             'fixtures': [fx.get('name') or fx.get('dir') for fx in flow.get('fixtures') or []], 'app': (app or {}).get('app') or 'live'})
        return 0
    dev = a.device or 'd1'
    ts = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-flow-' + re.sub(r'[^0-9A-Za-z._-]', '_', name)
    out_dir = Path(a.out) / ts
    out_dir.mkdir(parents=True, exist_ok=True)
    variant = a.variant if a.variant is not None else ''
    fixture_log, procs, secrets, row = [], [], set(), None
    signal.signal(signal.SIGTERM, _term)
    t0 = time.time()
    try:
        if not a.no_fixtures:
            procs += start_fixtures({name: flow}, here, fixture_log, out_dir)
        secrets = fixture_secrets()
        bad = [f for f in fixture_log if f.get('stage') == 'up' and not f.get('ok')]
        if bad:
            row = {'app': name, 'launch': 'not-run', 'usable': False, 'core': 'not-run',
                   'usable_detail': {'why': 'fixture up failed: %s' % ', '.join(f['name'] for f in bad)}}
        elif a.live:
            adir = out_dir / name
            adir.mkdir(parents=True, exist_ok=True)
            sess = session(dev)
            st = fl(dev, ['status'], 30)
            row = {'app': name, 'device': dev, 'mode': 'live', 't0': round(t0, 1), 'run': host_path(sess.get('run')),
                   'app_run': own_app_run(sess.get('run')), 'launch': 'ui' if st.get('app_alive') else 'no-ui'}
            if row['launch'] != 'ui':
                row.update(usable=False, core='not-run', usable_detail={'why': 'no live app (frostline status: app_alive false)'})
            else:
                flow_body(dev, flow, adir, row, time.time() + float(flow.get('budget_s', 240)))
                flow_end(row, t0)
        else:
            tries = 1 + int((flow.get('launch') or {}).get('retries', a.retries))
            for k in range(tries):
                row = attempt(dev, app, flow, out_dir, 1, variant, a.cpus, k, 'flow')
                if row.get('launch') in ('ui', 'no-ui', 'not-landed'):
                    break
    finally:
        _teardown(procs, fixture_log)   # always: also after an error or SIGTERM
    row = row or {'app': name, 'launch': 'runner-error', 'usable': False, 'core': 'not-run'}
    row['fixtures'] = fixture_log
    log_dirs = sorted({row[k] for k in ('app_run', 'run') if row.get(k)})
    scrub = {'results_files': scrub_secrets([out_dir], secrets), 'app_logs_files': scrub_secrets(log_dirs, secrets)}
    scrub['by_service_user'] = service_scrub(secrets)
    scrub['report_values'] = redact_rows([row], secrets)
    passed = row.get('core') == 'pass' or (row.get('core') == 'gated' and row.get('preview') == 'pass')
    report = {'ok': passed, 'cmd': 'flow', 'file': str(fpath), 'name': name, 'format': 'scoreboard', 'cli': CLI['path'],
              'device': a.device, 'mode': 'live' if a.live else 'up', 'seconds': round(time.time() - t0, 1),
              'usable': row.get('usable'), 'core': row.get('core'), 'preview': row.get('preview'), 'why': reason(row) if not passed else None,
              'steps_ok': row.get('steps_ok'), 'steps_total': row.get('steps_total'), 'secret_scrub': scrub, 'output': str(out_dir),
              'row': row}
    (out_dir / 'report.json').write_text(json.dumps(report, indent=1, ensure_ascii=False) + '\n')
    left = secret_audit(out_dir, ts, secrets, log_dirs)
    out({k: report[k] for k in ('ok', 'cmd', 'name', 'mode', 'usable', 'core', 'preview', 'steps_ok', 'steps_total', 'why', 'seconds', 'output')}
        | {'fixtures': [{'name': f.get('name'), 'stage': f.get('stage'), 'ok': f.get('ok')} for f in fixture_log],
           'secret_audit_left': left, 'not_scrubbed': len(set(SCRUB['no_access']) | set(SCRUB['no_write']))})
    return 0 if passed else 11   # frostline's own flow-failed exit


RUN_STATE = {}   # lab 4 L4-0151: _run_all's results for main()


def _term(signum, frame):
    """lab 4 L4-0151: SIGTERM ends the run through the normal teardown (fixtures down, their data deleted)"""
    raise SystemExit(128 + signum)


def static_requests(logp):
    """L4-0173: {request path: {status: count}} from a static server's log (http.server's common log lines)"""
    reqs = {}
    try:
        lines = Path(logp).read_text(errors='replace').splitlines()
    except OSError:
        return None
    for line in lines:
        m = re.search(r'"[A-Z]+ (\S+) HTTP/[0-9.]+" (\d{3})', line)
        if m:
            by = reqs.setdefault(m.group(1)[:200], {})
            by[m.group(2)] = by.get(m.group(2), 0) + 1
    return reqs


def _teardown(procs, fixture_log):
    """lab 4 L4-0151: static file servers and exec fixtures down; every fixture is tried even if one fails"""
    for p in procs:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
        if getattr(p, 'fl_static', None):   # L4-0173
            port, logp = p.fl_static
            fixture_log.append({'name': 'static:%d' % port, 'stage': 'served', 'ok': True, 'log': logp.name,
                                'requests': static_requests(logp)})
    try:
        stop_fixtures(fixture_log)
    except BaseException as e:   # noqa: BLE001  (one fixture's failure must not leave the others up)
        fixture_log.append({'stage': 'down', 'ok': False, 'error': 'teardown: %r' % e})
        for name, fx in list(FIXTURES.items()):
            run_fixture(fx, ['down'], 120)
            FIXTURES.pop(name, None)



def main():
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser()
    ap.add_argument('--apps', default=str(here / 'apps.json'))
    ap.add_argument('--flows', default=str(here / 'flows'))
    ap.add_argument('--devices', type=int, default=4)
    ap.add_argument('--out', default=str(here / 'results'))
    ap.add_argument('--only')
    ap.add_argument('--wave', help='L4-0144: run only the registry entries of this wave (e.g. 4); without it, a wave listed in '
                    'apps.json `separate_waves` is skipped unless --only names its apps')
    ap.add_argument('--label', default='sb')
    ap.add_argument('--retries', type=int, default=1)
    ap.add_argument('--flake-retry', type=int, default=1,
                    help='lab 4 L4-0137: run every app that failed its first try (usable or core) this many more times at the end, '
                    'with the backends still up. The headline counts first tries only; a later pass is a flaky pass, reported apart')
    ap.add_argument('--cpus', default='auto')
    ap.add_argument('--variant')
    ap.add_argument('--app-root', help='canon4.15: the board\'s own copies of the registry bundles (ROOT/<name>/**/<App>.app), used first')
    ap.add_argument('--render', help='re-write the reports and galleries from OUT/<ts>.json (no runs)')
    ap.add_argument('--cli', help='single-device mode: this frostline binary, no --device/--cpus/--slots (L4-0103)')
    ap.add_argument('--cli-device', action='store_true', help='with --cli: the binary has device mode (--device dK, --cpus, --slots): '
                    'run --devices N workers, each session under STATE/frostline-agent/devices/dK (lab 4 L4-0105)')
    ap.add_argument('--gallery', help='the "latest run" gallery file (default scoreboard/gallery.html)')
    # L4-0128: disk-aware scheduling (tools/diskaware.py). Off by default; nightly.py turns it on.
    ap.add_argument('--cold-max', type=int, default=0, help='at most this many cold launches (add/up) at once; 0 = no gate')
    ap.add_argument('--io-some-max', type=float, help='with --cold-max: admit a cold launch only when /proc/pressure/io some avg10 <= this (%%)')
    ap.add_argument('--cold-wait-max-s', type=float, default=180, help='admit anyway (flagged) after waiting this long for the IO threshold')
    ap.add_argument('--cold-hold-max-s', type=float, default=60, help='release a cold slot after this long even if up has not returned')
    ap.add_argument('--gate-down', action='store_true', help='with --cold-max: teardowns (down) take a cold slot too')
    ap.add_argument('--order', choices=('expect', 'flow'), help='queue order: expect = longest expected launch first (default without '
                    '--cold-max), flow = longest flow first so cold launches overlap flows (default with --cold-max)')
    ap.add_argument('--order-from', help='with --order flow: a previous run.py result JSON whose per-app flow times set the order')
    ap.add_argument('--launch-by', choices=('name', 'path'), default='name',
                    help='installed kit (lab 4 L4-0136): name = `add` every app once before the run (an unchanged build is kept) and '
                    'launch the added copy by name, as a user does, so its first-touch order record replays; path = `up --app PATH` '
                    '(no order record: the order key is the app path, and records are made for added apps)')
    ap.add_argument('--build-variant', default='xcode', help='lab 4 L4-0139: xcode (default), linux or xcode,linux. linux runs each '
                    'app\'s apps.json `linux_bundle` (an archive or .app) as `<name>.linux` with the same flow; the Xcode build stays '
                    'the headline and the md, gallery and diff get an xcode-vs-linux column ("\u2014" without a bundle)')
    ap.add_argument('--linux-root', help='base for relative linux_bundle paths (default: the directory above the scoreboard, the mirror root)')
    ap.add_argument('--auto-allow-alerts', action='store_true', help='canon4.24: answer every system alert with allow (the opt-in; '
                    'default: alerts appear as on the Mac and flows answer them, unless the flow says "alerts": "allow")')
    # lab 4 L4-0151: one flow format. `frostline test flow FILE.json` (and this) runs one scoreboard flow on one device
    fa = ap.add_argument_group('one flow (lab 4 L4-0151; `frostline test flow FILE.json` runs this)')
    fa.add_argument('--flow', metavar='FILE.json', help='run this one scoreboard flow (flows/<name>.json schema) and exit: its fixtures '
                    'up, the app up (--app) or the live session (--live), usable checks, core steps, fixtures down, report.json')
    fa.add_argument('--app', help='with --flow: an added app name or an .app path to launch (default: the registry entry named like '
                    'the flow file)')
    fa.add_argument('--live', action='store_true', help='with --flow: run on the app that is already up (no up, no down)')
    fa.add_argument('--secrets', metavar='FILE', help='JSON {"FIXTURE.KEY": value} or {"FIXTURE": {"KEY": value}} ("-" = stdin) for '
                    '{"secret": ...} steps and launch args; values win over a fixture\'s own and are never printed or written')
    fa.add_argument('--no-fixtures', action='store_true', help='with --flow: do not start the flow\'s fixtures (your own server; '
                    'its values come from --secrets)')
    fa.add_argument('--device', help='with --flow: the frostline device (dK) to drive; default: the solo session')
    fa.add_argument('--check', action='store_true', help='with --flow: check the file (steps, fixtures) and exit; nothing runs')
    a = ap.parse_args()
    if a.flow:   # L4-0151
        if not a.cli:
            a.cli = os.environ.get('FROSTLINE_CLI') or shutil.which('frostline') or 'frostline'
        a.cli_device = bool(a.device)
        a.devices = 1
        if a.out == str(here / 'results'):
            a.out = str(here / 'results' / 'flows')
    try:
        a.device_names = board_devices(a.devices) if not a.cli or a.cli_device else ['d1']
    except ValueError as e:
        sys.exit('board preflight: %s' % e)
    global AUTO_ALLOW_ALERTS
    AUTO_ALLOW_ALERTS = bool(a.auto_allow_alerts)
    variants = buildvariant.parse(a.build_variant)
    if a.gallery:
        CLI['gallery'] = a.gallery
    if a.cli:
        CLI.update(path=a.cli, single=not a.cli_device)
        if not os.environ.get('FROSTLINE_LAUNCHER'):   # canon4.17 (lab 4 turn 29 note): the --cli kit's own launcher checks variants
            kl = Path(os.path.realpath(a.cli)).parents[1] / 'stack/runner/launch.py'
            if kl.is_file():
                global LAUNCHER
                LAUNCHER = kl
        if not a.cli_device:
            a.devices = 1
        TRUST_DEVICES[:] = [a.device] if a.flow and a.device else a.device_names if a.cli_device else [None]
        try:
            st = json.loads(subprocess.run([a.cli, 'status'], capture_output=True, text=True, timeout=60, env=ENV).stdout)
            CLI.update(state=(st.get('config') or {}).get('state'), mode=(st.get('config') or {}).get('mode'))
        except (ValueError, subprocess.TimeoutExpired, OSError):
            pass
        if CLI['mode'] == 'installed' and a.variant is None:
            a.variant = ''   # the lab's variant tokens name lab-only cores; an installed kit runs its own default
    if a.flow:   # L4-0151
        sys.exit(flow_main(a, here))
    if a.render:
        doc = json.loads(Path(a.render).read_text())
        registry = load_registry(a.apps)['apps']
        final = {r['app']: r for r in doc['final']}
        meta = {k: doc[k] for k in ('ts', 'host', 'devices', 'wall_s', 'variant', 'recipe', 'apps_per_hour', 'registry', 'cli', 'cli_mode', 'cli_state',
                                    'fixtures', 'secret_scrub', 'scheduler', 'io', 'builds') if k in doc}
        summary = summarise(list(final.values()), registry)
        write_reports(Path(a.render).parent / meta['ts'], meta['ts'], meta, doc['attempts'], final, registry, summary)
        print(json.dumps(summary))
        return
    reg_doc = load_registry(a.apps)
    only = a.only.split(',') if a.only else None
    # L4-0144: a wave the registry keeps apart (`separate_waves`, wave 4: the honest test) runs only with --wave N or --only
    sep = {str(w) for w in reg_doc.get('separate_waves', [])}
    registry = [reroot(x, a.app_root) for x in reg_doc['apps']
                if (not only or x['name'] in only) and
                (str(x.get('wave')) == str(a.wave) if a.wave else (only is not None or str(x.get('wave')) not in sep))]
    flows = {}
    for x in registry:
        p = Path(a.flows) / ('%s.json' % x['name'])
        flows[x['name']] = json.loads(p.read_text()) if p.exists() else {}
    # L4-0139: the Linux-built twins (same flow); without 'xcode' only the twins run
    twins, build_meta = buildvariant.twins(registry, variants, a.linux_root or here.parent, Path(a.out) / '_linux-bundles')
    for t in twins:
        flows[t['name']] = flows[t['twin_of']]
    run_list = (registry if 'xcode' in variants else []) + twins
    variant = a.variant if a.variant is not None else reg_doc.get('variant', '')
    vc = canon_variant(variant)   # canon4.15: canon's accepted tokens only
    if vc['dropped']:
        print(json.dumps({'variant': variant, 'accepted': vc['accepted'], 'dropped': vc['dropped']}), flush=True)
    variant_dropped, variant = vc['dropped'], vc['accepted']
    ts = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + ('-' + a.label if a.label != 'sb' else '')
    out_dir = Path(a.out) / ts
    out_dir.mkdir(parents=True, exist_ok=True)
    added = add_all(run_list, a.launch_by) if CLI['mode'] == 'installed' else None
    fixture_log = []
    fixtures, secrets = [], set()
    signal.signal(signal.SIGTERM, _term)   # L4-0151: a SIGTERM still runs the fixture teardown below
    try:   # L4-0151: from the first fixture up to the last worker, the teardown in `finally` always runs
        fixtures += start_fixtures(flows, here, fixture_log, out_dir)
        secrets = fixture_secrets()
        _run_all(a, here, out_dir, run_list, flows, variant, fixtures, fixture_log)
    finally:
        _teardown(fixtures, fixture_log)
    io_summary = RUN_STATE.get('io_summary')
    rows, final, retry_rows, queued, order = (RUN_STATE[k] for k in ('rows', 'final', 'retry_rows', 'queued', 'order'))
    t_start = RUN_STATE['t_start']
    wall = time.time() - t_start
    recipes = sorted({r.get('recipe') for r in rows if r.get('recipe')})
    meta = {'ts': ts, 'host': os.uname().nodename, 'devices': a.devices, 'wall_s': round(wall, 1), 'variant': variant,
            'cli': CLI['path'], 'cli_mode': CLI['mode'] or 'lab', 'cli_state': CLI['state'],
            'recipe': ','.join(recipes) or None, 'apps_per_hour': round(len(final) / (wall / 3600), 1) if wall else None,
            'registry': str(Path(a.apps).resolve()), 'fixtures': fixture_log, 'variant_dropped': variant_dropped, 'apps_missing': [x['name'] for x in run_list if x.get('app_missing')], 'builds': build_meta,
            'scheduler': {'order': order, 'queue': [x['name'] for x in queued], 'cold_max': a.cold_max, 'io_some_max': a.io_some_max,
                          'cold_wait_max_s': a.cold_wait_max_s, 'cold_hold_max_s': a.cold_hold_max_s, 'gate_down': a.gate_down,
                          'cold_events': [list(e) for e in GATE.events]},
            'io': io_summary, 'launch_by': added or {'mode': 'path'}}
    # canon4.26 (security): every row's session and app run dirs (stderr.log and every per-session log), not only the apps
    # with an exec fixture, and also when no fixture was up (the password shape still applies). Counted, never shown.
    log_dirs = sorted({r[k] for r in rows for k in ('app_run', 'run') if r.get(k)})
    meta['secret_scrub'] = {'results_files': scrub_secrets([out_dir], secrets or set()),
                            'app_logs_files': scrub_secrets(log_dirs, secrets or set())}
    meta['secret_scrub']['by_service_user'] = service_scrub(secrets)   # L4-0151: the dirs the caller cannot reach (installed kit)
    meta['flake_retry'] = a.flake_retry
    for name, r in final.items():
        apply_flake(r, retry_rows.get(name, []))
    # L4-0139: the row pass runs even when no fixture was up this run (the password shape still applies)
    # L4-0138: the reports (OUT/<ts>.json, .md, the galleries) are written from the rows after the file scrub above, and
    # a row can hold what the app showed: a failed step's `visible` labels listed Element X's password field value
    # (MEASURED t39-a/b/c, redacted by hand). Redact the rows themselves before anything is written.
    meta.setdefault('secret_scrub', {})['report_values'] = redact_rows([rows, final], secrets)
    summary = summarise(list(final.values()), registry)
    write_reports(out_dir, ts, meta, rows, final, registry, summary)
    secret_audit(out_dir, ts, secrets, log_dirs)
    print(json.dumps({'ts': ts, 'wall_s': meta['wall_s'], 'summary': {k: summary[k] for k in summary if k != 'top_reasons'}}), flush=True)


if __name__ == '__main__':
    main()
