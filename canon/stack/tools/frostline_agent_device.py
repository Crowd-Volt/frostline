"""Phase 1 of the agent-device HTTP daemon protocol, served by frostline serve."""
import collections
import json
import math
import platform
import re
import threading
import time
import uuid
from dataclasses import dataclass, field

PROTOCOL = 3
BODY_BYTES = 4 << 20
REQUEST_TARGET_BYTES = 2048
SESSION_MAX = 2
IDLE_SECONDS = 30 * 60
RATE_PER_MINUTE = 60
BURST = 20
NODE_MAX = 5000
COMMANDS = ('devices', 'open', 'close', 'snapshot', 'press', 'click')
SESSION_NAME = re.compile(r'[A-Za-z0-9_.-]{1,64}')
REF = re.compile(r'@?(e[1-9][0-9]*)(?:~s([0-9]+))?')
APP_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_. +()-]{0,199}')
INTERACTIVE = {'button', 'text-field', 'text-view', 'search', 'switch', 'slider', 'link', 'cell', 'tab'}


class Failure(Exception):
    def __init__(self, status, code, message, reason=None, hint=None):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.reason, self.hint = reason, hint

    def wire(self):
        code = {'INVALID_ARGS': -32602, 'INVALID_REQUEST': -32600, 'PARSE_ERROR': -32700}.get(self.code, -32000)
        data = {'code': self.code, 'message': self.message}
        if self.reason:
            data['details'] = {'reason': self.reason}
        if self.hint:
            data['hint'] = self.hint
        return {'code': code, 'message': self.message, 'data': data}


def invalid(message='Invalid command arguments', reason=None):
    return Failure(400, 'INVALID_ARGS', message, reason)


def unsupported(reason='frostline_verb_unsupported', hint=None):
    return Failure(400, 'UNSUPPORTED_OPERATION', 'Unsupported operation', reason,
                   hint or 'Supported commands: ' + ', '.join(COMMANDS))


def number(value, low, high):
    try:
        if isinstance(value, bool):
            raise ValueError
        n = float(value)
        if not math.isfinite(n) or not low <= n <= high:
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        raise invalid('Expected a number from %g to %g' % (low, high)) from None
    return n


def bounded_ms(value, low, high):
    try:
        if type(value) not in (int, float) or not math.isfinite(value):
            raise invalid('Expected a finite duration in milliseconds')
    except OverflowError:
        raise invalid('Expected a finite duration in milliseconds') from None
    return int(max(low, min(high, value)))


def classify(raw):
    cls = raw.get('cls', '').lower()
    if raw.get('secure'):
        return 'SecureTextField', 'text-field'
    for needle, xcui, kind in (
        ('search', 'SearchField', 'search'), ('textfield', 'TextField', 'text-field'),
        ('textview', 'TextView', 'text-view'), ('switch', 'Switch', 'switch'),
        ('slider', 'Slider', 'slider'), ('navigationbar', 'NavigationBar', 'navigation-bar'),
        ('tabbar', 'TabBar', 'tab-bar'), ('link', 'Link', 'link'), ('cell', 'Cell', 'cell'),
    ):
        if needle in cls:
            return xcui, kind
    if raw.get('field'):
        return 'TextField', 'text-field'
    if raw.get('button') or 'button' in cls or 'control' in cls:
        return 'Button', 'button'
    if 'image' in cls:
        return 'Image', 'image'
    if 'scrollview' in cls or 'tableview' in cls or 'collectionview' in cls:
        return 'ScrollView', 'scroll-area'
    if raw.get('statictext') or any(raw.get(k) for k in ('label', 'text')) or 'label' in cls:
        return 'StaticText', 'text'
    return 'Other', 'other'


def display_label(node):
    fields = ('value', 'label') if node['kind'] in ('text-field', 'text-view', 'search') else ('label', 'value')
    return next((str(node[k]) for k in (*fields, 'identifier') if node.get(k)), '')


def line(node, with_ref=False):
    label = display_label(node)
    markers = []
    if node.get('enabled') is False:
        markers.append('[disabled]')
    if node.get('selected'):
        markers.append('[selected]')
    if isinstance(node.get('checked'), bool):
        markers.append('[checked]' if node['checked'] else '[unchecked]')
    return ' '.join(([f"@{node['ref']}"] if with_ref else []) + [f"[{node['kind']}]"]
                    + ([json.dumps(label, ensure_ascii=False)] if label else []) + markers)


@dataclass
class Snapshot:
    nodes: list
    points: dict
    viewport: dict
    truncated: bool


def bounds(values, count):
    if isinstance(values, list) and len(values) >= count and all(
        type(v) in (int, float) and -100000 <= v <= 100000 for v in values[:count]
    ):
        return [round(v, 1) for v in values[:count]]
    return None


def map_snapshot(tree, app, options):
    width, height = (874, 402) if tree.get('orientation') in (3, 4) else (402, 874)
    viewport = {'width': width, 'height': height}
    nodes, points, indices, descendants = [], {}, {}, set()
    scope = options.get('snapshotScope', '').strip().casefold()
    depth_limit = options.get('snapshotDepth', 5000)
    root_depth = None
    raw_mode = options.get('snapshotRaw', False)
    only_interactive = options.get('snapshotInteractiveOnly', False)
    if not scope:
        nodes.append(dict(index=0, ref='e1', type='Application', role='XCUIElementTypeApplication',
                          kind='application', label=app, rect=dict(x=0, y=0, **viewport),
                          depth=0, enabled=True, hittable=True))
    for raw in tree.get('nodes') or []:
        xcui, kind = classify(raw)
        depth = raw.get('d', 0) + 1
        parent = raw.get('p')
        password = bool(raw.get('secure'))
        label = raw.get('label') or (None if password else raw.get('text')) or raw.get('id')
        value = None if password else raw.get('value')
        if scope:
            if root_depth is None and scope in ' '.join(str(x) for x in (label, value, raw.get('id')) if x).casefold():
                root_depth = depth
            elif root_depth is None or parent not in descendants:
                continue
            descendants.add(raw.get('i'))
            depth -= root_depth
        if depth > depth_limit or (not raw_mode and raw.get('vis') is False):
            continue
        if not raw_mode and kind not in INTERACTIVE and (only_interactive or not (label or value or raw.get('id'))):
            continue
        if len(nodes) == NODE_MAX:
            return Snapshot(nodes, points, viewport, True)
        frame = bounds(raw.get('f'), 4)
        center = bounds(raw.get('c'), 2)
        if not center and frame and min(frame[2:]) > 0:
            center = [round(frame[0] + frame[2] / 2, 1), round(frame[1] + frame[3] / 2, 1)]
        enabled = not raw.get('disabled', False)
        hittable = bool(enabled and raw.get('vis', True) and not raw.get('noint') and center
                        and 0 <= center[0] < width and 0 <= center[1] < height)
        index = len(nodes)
        ref = f'e{index + 1}'
        node = dict(index=index, ref=ref, type=xcui, role=raw.get('cls') or xcui, kind=kind,
                    depth=depth, enabled=enabled, hittable=hittable)
        parent_index = indices.get(parent, None if scope else 0)
        if parent_index is not None:
            node['parentIndex'] = parent_index
        indices[raw.get('i')] = index
        if label:
            node['label'] = str(label)
        if value is not None and value != '':
            node['value'] = str(value)
        if raw.get('id'):
            node['identifier'] = str(raw['id'])
        if frame:
            node['rect'] = dict(zip(('x', 'y', 'width', 'height'), frame))
        if kind in ('text-field', 'text-view', 'search'):
            node.update(editable=enabled, password=password)
        for key in ('selected', 'checked', 'heading', 'placeholder', 'keyboard'):
            if key in raw:
                node[key] = raw[key]
        nodes.append(node)
        if hittable:
            points[ref] = center
    return Snapshot(nodes, points, viewport, bool(tree.get('truncated')))


def settle_diff(before, after):
    old = [line(n) for n in before if n['kind'] != 'application']
    new = [(line(n), n) for n in after.nodes if n['kind'] != 'application']
    old_counts = collections.Counter(old)
    new_counts = collections.Counter(text for text, _ in new)
    unchanged = sum((old_counts & new_counts).values())
    remaining = new_counts.copy()
    removed = []
    for text in old:
        if remaining[text]:
            remaining[text] -= 1
        else:
            removed.append({'kind': 'removed', 'text': text})
    remaining = old_counts.copy()
    added, tail = [], []
    for text, node in new:
        ref = node['ref']
        if remaining[text]:
            remaining[text] -= 1
            if node['kind'] in INTERACTIVE and ref in after.points and len(tail) < 20:
                entry = {'ref': ref, 'role': node['kind']}
                if label := display_label(node):
                    entry['label'] = label
                tail.append(entry)
        else:
            added.append({'kind': 'added', 'text': line(node, with_ref=True), 'ref': ref})
    lines = removed[:min(8, max(0, 80 - len(added)))] + added[:80]
    issued = {item['ref'] for item in lines if 'ref' in item}
    if issued & after.points.keys():
        tail = []
    issued.update(n['ref'] for n in tail)
    diff = {'summary': {'additions': len(added), 'removals': len(removed), 'unchanged': unchanged}, 'lines': lines}
    if len(lines) < len(added) + len(removed) or after.truncated:
        diff['truncated'] = True
    return diff, tail, issued


@dataclass
class Frame:
    generation: int
    nodes: list
    points: dict
    issued: set | None


@dataclass
class Session:
    device: str
    app: str
    bundle: str
    run: str
    app_pid: int | None = None
    last_used: float = field(default_factory=time.monotonic)
    frame: Frame | None = None
    options: dict = field(default_factory=lambda: {'snapshotInteractiveOnly': True})


@dataclass
class Bucket:
    credits: float
    last: float


BOOL_FLAGS = {
    'devices': set(), 'open': {'relaunch', 'clearAppState'}, 'close': {'shutdown'},
    'snapshot': {'snapshotInteractiveOnly', 'snapshotRaw'}, 'press': {'double', 'doubleTap', 'settle'},
}
BOOL_FLAGS['click'] = BOOL_FLAGS['press']
VALUE_FLAGS = {
    'devices': set(), 'open': set(), 'close': set(), 'snapshot': {'snapshotDepth', 'snapshotScope'},
    'press': {'hold', 'holdMs', 'settleQuietMs', 'timeoutMs'},
}
VALUE_FLAGS['click'] = VALUE_FLAGS['press']
COMMON_FLAGS = {'platform', 'target', 'device', 'udid', 'daemonBaseUrl', 'verbose', 'json'}


def command_args(params, device):
    cmd = params.get('command')
    if cmd not in COMMANDS:
        raise unsupported()
    args, flags = params.get('positionals', []), params.get('flags', {})
    name = params.get('session') or 'default'
    if not isinstance(name, str) or not SESSION_NAME.fullmatch(name):
        raise invalid('Session names use at most 64 letters, digits, periods, underscores or hyphens')
    if not isinstance(args, list) or len(args) > 2 or not all(isinstance(x, str) for x in args) or not isinstance(flags, dict):
        raise invalid()
    if flags.get('platform', 'ios') != 'ios' or flags.get('target', 'mobile') != 'mobile':
        raise unsupported('platform_unsupported', 'Frostline serves iOS simulator sessions (--platform ios).')
    for key in ('device', 'udid'):
        if any(key in source and source[key] not in (device, f'frostline-{device}') for source in (flags, params)):
            raise Failure(403, 'PERMISSION_DENIED', 'The token is pinned to a different device', 'device_mismatch')
    if any(k in flags for k in ('launchConsole', 'launch-console')) or 'source' in params or 'sourceBundle' in params:
        raise invalid('Remote host paths and scripts are denied', 'REMOTE_HOST_INPUT_DENIED')
    if 'launchArgs' in flags or 'launchArgs' in params:
        raise invalid('Launch arguments are disabled for agent-device in phase 1')
    if flags.keys() - (COMMON_FLAGS | BOOL_FLAGS[cmd] | VALUE_FLAGS[cmd]):
        raise unsupported()
    if any(key in flags and type(flags[key]) is not bool for key in BOOL_FLAGS[cmd]):
        raise invalid()
    if cmd not in ('open', 'press', 'click') and args:
        raise invalid()
    return cmd, name, args, flags


class Endpoint:
    def __init__(self, version):
        self.version = version
        self.instance = uuid.uuid4().hex
        self.lock = threading.Lock()
        self.devices = {}
        self.sessions = {}
        self.buckets = {}
        self.generation = 0

    def health(self):
        return {'ok': True, 'service': 'agent-device-daemon', 'version': f'frostline-{self.version}-ad3',
                'rpcProtocolVersion': PROTOCOL, 'instanceId': self.instance, 'hostArch': platform.machine().replace('aarch64', 'arm64'),
                'capabilities': []}

    def sweep(self, live):
        with self.lock:
            now = time.monotonic()
            for key, session in list(self.sessions.items()):
                if key[0] not in live or now - session.last_used >= IDLE_SECONDS:
                    del self.sessions[key]
            for token in self.buckets.keys() - live:
                del self.buckets[token]

    def rate_limit(self, token):
        now = time.monotonic()
        with self.lock:
            bucket = self.buckets.setdefault(token, Bucket(BURST, now))
            bucket.credits = min(BURST, bucket.credits + (now - bucket.last) * RATE_PER_MINUTE / 60)
            bucket.last = now
            if bucket.credits < 1:
                raise Failure(429, 'RATE_LIMITED', f'At most {RATE_PER_MINUTE} requests/minute (health and RPC) with burst {BURST}', 'rate_limited')
            bucket.credits -= 1

    def expire_frames(self, device):
        with self.lock:
            for session in self.sessions.values():
                if session.device == device:
                    session.frame = None

    def publish(self, session, snapshot, issued=None):
        with self.lock:
            self.generation += 1
            session.frame = Frame(self.generation, snapshot.nodes, snapshot.points, issued)
            return self.generation

    def command(self, token, member, device, params, cli):
        cmd, name, args, flags = command_args(params, device)
        with self.lock:
            device_lock = self.devices.setdefault(device, threading.Lock())
        key = token, name
        start = time.monotonic()
        limit = {'devices': 15, 'close': 15, 'open': 180, 'snapshot': 30, 'press': 30, 'click': 30}[cmd]
        if cmd in ('press', 'click') and flags.get('timeoutMs', 0):
            limit = 60
        if not device_lock.acquire(timeout=limit):
            raise Failure(429, 'BUSY', f'Device busy for {limit} seconds')
        try:
            def run(*args):
                remaining = start + limit - time.monotonic()
                if remaining <= 0:
                    raise Failure(504, 'TIMEOUT', f'Command deadline is {limit} seconds')
                return cli(args, remaining)

            with self.lock:
                session = self.sessions.get(key)
                if session and time.monotonic() - session.last_used >= IDLE_SECONDS:
                    del self.sessions[key]
                    session = None
                if session:
                    session.last_used = time.monotonic()
            try:
                return self.dispatch(cmd, key, session, args, flags, member, device, run)
            finally:
                if session:
                    with self.lock:
                        session.last_used = time.monotonic()
        finally:
            device_lock.release()

    def dispatch(self, cmd, key, session, args, flags, member, device, run):
        descriptor = {'platform': 'ios', 'appleOs': 'ios', 'kind': 'simulator', 'target': 'mobile',
                      'id': f'frostline-{device}', 'name': f'Frostline iPhone 17 ({device})',
                      'model': 'iPhone 17', 'osVersion': '26.5'}
        if cmd == 'devices':
            status = run('status')
            return {'devices': [dict(descriptor, booted=status.get('state') == 'ready')]}
        if cmd == 'open':
            with self.lock:
                if not session and sum(t == key[0] for t, _ in self.sessions) >= SESSION_MAX:
                    raise Failure(429, 'BUSY', f'At most {SESSION_MAX} sessions per token', 'session_limit')
                if not session and len(self.sessions) >= SESSION_MAX:
                    raise Failure(429, 'BUSY', f'At most {SESSION_MAX} sessions per member', 'session_limit')
                # Reserve capacity before releasing the lock to launch on this device.
                if not session:
                    self.sessions[key] = Session(device, '', '', '')
            try:
                result, new_session = self.open(key[1], args, flags, member, device, descriptor, run)
            except BaseException:
                if not session:
                    with self.lock:
                        self.sessions.pop(key, None)
                raise
            with self.lock:
                self.sessions[key] = new_session
            return result
        if cmd == 'close':
            if flags.get('shutdown'):
                self.expire_frames(device)
                run('down', *(['--session', session.run] if session else []))   # REVIEW-1286 F8: the session this connection opened
            with self.lock:
                self.sessions.pop(key, None)
            return {'session': key[1]}
        if not session:
            raise Failure(400, 'INVALID_ARGS', 'Open an app in this session first', 'session_not_found')
        if cmd == 'snapshot':
            options = {k: v for k, v in flags.items() if k.startswith('snapshot')}
            if 'snapshotDepth' in options:
                depth = options['snapshotDepth']
                if type(depth) is not int or not 0 <= depth <= NODE_MAX:
                    raise invalid(f'Snapshot depth must be an integer from 0 to {NODE_MAX}')
            if 'snapshotScope' in options and (not isinstance(options['snapshotScope'], str) or not options['snapshotScope'].strip()):
                raise invalid('Snapshot scope must be nonempty text')
            session.frame = None
            snapshot = self.read_snapshot(session, options, run)
            partial = {n['ref'] for n in snapshot.nodes} if options.get('snapshotScope') else None
            session.options = options
            generation = self.publish(session, snapshot, partial)
            return {'nodes': snapshot.nodes, 'truncated': snapshot.truncated, 'appName': session.app, 'appBundleId': session.bundle,
                    'viewport': snapshot.viewport, 'refsGeneration': generation, 'backend': 'xctest',
                    'snapshotQuality': {'state': 'healthy', 'backend': 'tree'}}
        return self.press(session, args, flags, run)

    def open(self, name, args, flags, member, device, descriptor, run):
        if len(args) > 1:
            raise invalid()
        app = args[0] if args else None
        if app and ('://' in app or app.startswith('file:')):
            if app.startswith('file:'):
                raise invalid('Remote host paths are denied', 'REMOTE_HOST_INPUT_DENIED')
            raise unsupported('deep_link_unsupported')
        if args and (not APP_NAME.fullmatch(app) or app.lower().endswith('.app')):
            raise invalid('Use an installed app name or bundle identifier', 'REMOTE_HOST_INPUT_DENIED')
        status = run('status')
        active = status.get('app') or {}
        ready = status.get('state') == 'ready'
        # The installed apps catalogue resolves aliases that differ from the app display or bundle name.
        if app:
            catalog = run('apps').get('apps') or []
            resolved = resolve_app(catalog, member, app)
            if not resolved:
                raise Failure(404, 'COMMAND_FAILED', 'No installed app exactly matches the requested name')
            launch_name, bundle = resolved
            same = ready and bundle == active.get('bundle_id')
        else:
            same = ready
        clear = ['--clear-state'] if flags.get('clearAppState') else []
        if not same:
            if not app:
                raise invalid('Name the installed app to launch')
            self.expire_frames(device)
            if ready:   # REVIEW-1286 F8: the session status just named, never one that began since
                run('down', *(['--session', status['session']] if status.get('session') else []))
            run('up', launch_name, *clear)
            status = run('status')
        elif flags.get('relaunch') or clear:
            self.expire_frames(device)
            run('relaunch', *clear)
            status = run('status')
        active = status.get('app') or {}
        if status.get('state') != 'ready' or not active.get('bundle_id'):
            raise Failure(409, 'COMMAND_FAILED', 'No ready app on the pinned device')
        session = Session(device, active.get('display') or active['bundle_id'], active['bundle_id'], status['session'], status.get('app_pid'))
        out = {k: descriptor[k] for k in ('platform', 'target', 'id', 'kind', 'model', 'osVersion')}
        out.update(session=name, appName=session.app, appBundleId=session.bundle, device=descriptor['name'],
                   device_udid=descriptor['id'], ios_simulator_device_set=None)
        return out, session

    def check_app(self, session, run):
        status = run('status')
        if (status.get('session') != session.run or status.get('state') != 'ready'
                or (status.get('app') or {}).get('bundle_id') != session.bundle
                or status.get('app_pid') != session.app_pid):
            self.expire_frames(session.device)
            raise Failure(409, 'COMMAND_FAILED', 'The device session changed. Open the app again.', 'device_session_changed')

    def read_snapshot(self, session, options, run):
        self.check_app(session, run)
        return map_snapshot(run('ui-tree', *(['--all'] if options.get('snapshotRaw') else [])), session.app, options)

    def press(self, session, args, flags, run):
        quiet = bounded_ms(flags.get('settleQuietMs', 250), 100, 5000)
        timeout = bounded_ms(flags.get('timeoutMs', 10000), 1000, 30000)
        frame = session.frame
        if len(args) == 1 and (match := REF.fullmatch(args[0])):
            ref, generation = match.groups()
            if frame is None:
                raise invalid('Snapshot refs expired. Run snapshot again.', 'ref_frame_expired')
            if generation is not None and generation != str(frame.generation):
                raise invalid('Stale snapshot generation. Run snapshot again.', 'ref_generation_mismatch')
            if frame.issued is not None and generation is None:
                raise invalid('Use a pinned ref from the partial frame.', 'plain_ref_requires_complete_frame')
            if (frame.issued is not None and ref not in frame.issued) or ref not in frame.points:
                raise invalid('The ref is not tappable in this frame.', 'ref_not_found')
            x, y = frame.points[ref]
        elif len(args) == 2:
            ref = None
            x, y = [number(p, 0, 874) for p in args]
        else:
            raise unsupported('selector_unsupported', 'Use a ref from snapshot -i or x y coordinates.')
        hold = flags.get('holdMs', flags.get('hold'))
        tap = ('tap', str(x), str(y), '--no-wait')
        if flags.get('double') or flags.get('doubleTap'):
            tap += ('--count', '2')
        if hold is not None:
            tap += ('--hold', str(int(number(hold, 1, 10000))))
        options = session.options
        settling = flags.get('settle', False)
        self.check_app(session, run)
        before = frame.nodes if frame is not None else []
        self.expire_frames(session.device)
        start = time.monotonic()
        run(*tap)
        data = {'x': x, 'y': y, 'message': f'Tapped {args[0] + " " if ref else ""}({x:g}, {y:g})'}
        if ref:
            data['ref'] = ref
        if settling:
            data['settle'] = self.settle(session, options, before, quiet, timeout, start, run)
        return data

    def settle(self, session, options, before, quiet, timeout, start, run):
        result = {'settled': False, 'quietMs': quiet, 'timeoutMs': timeout, 'captures': 0}
        try:
            pixel = run('wait-stable', f'wall:{quiet}ms', '--or-after', f'wall:{timeout / 1000:g}s')
            after = self.read_snapshot(session, options, run)
            diff, tail, issued = settle_diff(before, after)
            result.update(settled=bool(pixel.get('still')), captures=1, diff=diff,
                          refsGeneration=self.publish(session, after, issued))
            if tail:
                result['tail'] = tail
        except Failure:
            result['hint'] = 'Could not capture a settled change. Run snapshot again.'
        result['waitedMs'] = round((time.monotonic() - start) * 1000)
        return result



def resolve_app(catalog, member, requested):
    visible = [row for row in catalog if (row.get('shared') or row.get('owner') == member)
               and isinstance(row.get('up'), str) and APP_NAME.fullmatch(row['up'])
               and not row['up'].lower().endswith('.app') and row.get('bundle_id')]
    for field in ('up', 'name', 'bundle_id', 'display'):
        matches = [row for row in visible if row.get(field) == requested]
        if matches:
            if len(matches) == 1:
                return matches[0]['up'], matches[0]['bundle_id']
            return None
    return None
