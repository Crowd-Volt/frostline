#!/usr/bin/env python3
"""EXPERIMENTAL, OFF BY DEFAULT (canon/remote/SERVE.md). Run it only on loopback behind a TLS proxy with header/body timeouts and
per-client connection limits: serve's own idle-connection defence (T1) is a mitigation that holds at about 400 idle connects a
second and fails near 2,000. `install` tokens need --i-know-install-is-experimental until review 4's F1-F3 are fixed.

frostline serve: the remote
client's https endpoint. A small HTTP API in front of this box's `frostline` CLI, run as the box account that owns it (a member on
a team box: serve as a member, not an admin), with scoped tokens. Design: canon/remote/DESIGN.md. The client
(`canon/remote/frostline`) talks to it with `frostline context add NAME https://host:port --token-file F` (http:// on loopback or
through a tunnel).

  frostline_serve.py token create --name ci --scope drive,install [--device d1 ...] [--ttl 8h]   prints the token once
  frostline_serve.py token ls | revoke NAME
  frostline_serve.py serve [--listen 127.0.0.1:4800] [--i-understand-public] [--view URL --view-token-file F]

Scopes:
  drive    the device verbs in VERBS (up, down, tap, type, screenshot, record, ui-tree, logs ...), each with its own options
  install  add, remove, push-file, data (an app's data)
  admin    any verb, any option, flb and source sync: a build runs the project's own code (script phases, plugins, macros) as
           this account, which owns the token store and the audit log, so building is admin (review H3)
A scoped token's command is checked against VERBS: the verb, every option and every positional argument has a kind, paths must be
inside the token's own area, and the argv the CLI gets is rebuilt from the checked parts (anything not in the table is refused:
--force, --solo, --shared, --exec-host, --sigtrace, --variant, --device ...). A token naming devices acts on those only: the device
is forced on every call.

Boundaries (second review): an app installed or launched through serve is native code run by the box's service user. On a
single-user box the service user is the account that runs serve, so such an app can read the token store, the audit log and
every token's area: there `install` (and `drive` of an app someone else installed) is not a boundary. It is one only on a
team box where serve runs as a member account (not an admin, not the service user). Tokens of one account share its app store,
session history and MCP stage folder; an unpinned drive token has the whole viewer.

Each token has its own area, SPOOL/<token name>/ (uploads in up/, outputs in out/; mode 700): uploads, outputs and /v1/files stay
inside it. The spool is not the remote client's ~/.frostline-remote (which holds a viewer token).

Routes (Bearer token on all but a bare /v1/health; one request per connection):
  GET  /v1/health                 {ok, service}; with a token also version, release, format, spool (the token's area), user
  POST /v1/cli                    {argv: [verb, ...], device?, timeout?, stdin_b64?} -> {rc, stdout_b64, stderr}
  POST /v1/upload?name=FILE       raw body -> {path}  (in the token's area; 2 GiB max)
  GET  /v1/files?path=P           a file (bytes) or a folder (tar, regular files only) in the token's area
  POST /v1/sync?tree=NAME&base=H  (admin) a plain tar of changed source files + .frostline-manifest.json -> {tree, written, ...}
  ANY  /v1/view/PATH              (with --view) the viewer routes in VIEW_ROUTES, proxied with the viewer's token; drive tokens
                                  that are not device-pinned. A request carrying Origin (a browser) is refused: browsers come
                                  through the client's forwarder, which checks Host, Origin and its own login cookie
  GET  /v1/devices/DEV/{stream.avcc,stream.mjpeg,screenshot.png}, WS /v1/devices/DEV/input   one device (pinned tokens too)
  POST /mcp                       MCP streamable HTTP (JSON responses; Mcp-Session-Id): one `frostline mcp` per session, bound to
                                  its token; every tools/call needs an id and is checked through VERBS like /v1/cli; DELETE ends it
Loopback unless --listen names another address AND --i-understand-public is given (put it behind Tailscale, a Cloudflare tunnel
or a reverse proxy with TLS). Tokens are kept as sha256 only (mode 600); every request is one audit line (0600; token name, verb,
device, status, ms; never typed text or file contents).
"""
import argparse, base64, errno, fcntl, hashlib, hmac, http.client, json, math, os, re, secrets, shutil, socket, stat, subprocess, sys, \
    tarfile, threading, time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import ThreadingUnixStreamServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import frostline_users as USERS

MEMBER_WRAPPER = '/usr/local/bin/frostline'
AGENT_TOKEN_PREFIX = 'flad_'
AGENT_TOKEN = re.compile(r'flad_[A-Za-z0-9_-]{43}')
AGENT_TTL_MAX = 86400
AGENT_JOURNAL_MAX = 4 << 20

VERSION = '0.2.0'
CONF = Path(os.environ.get('FROSTLINE_SERVE_HOME') or Path.home() / '.config' / 'frostline-serve')
TOKENS = CONF / 'tokens.json'
AUDIT = CONF / 'audit.jsonl'
SPOOL = Path(os.environ.get('FROSTLINE_SERVE_SPOOL') or Path.home() / '.local' / 'share' / 'frostline-serve' / 'spool')
MAX_UPLOAD = 2 << 30
MAX_JSON = 8 << 20
AREA_QUOTA = int(os.environ.get('FROSTLINE_SERVE_SPOOL_GB', '20')) << 30   # per token: uploads, trees and outputs together
UPLOAD_TTL_S = float(os.environ.get('FROSTLINE_SERVE_UPLOAD_TTL_S', '3600'))   # abandoned uploads swept after 1 h with no live session
_LAST_SWEEP = [0.0]


def _any_live_session(state_dir=None):
    """True when an MCP session or live device session is active (so expired-upload sweep never deletes an in-use upload)."""
    if MCP_SESSIONS:
        return True
    try:
        if state_dir is None:
            st_env = os.environ.get('FROSTLINE_STATE')
            if st_env:
                state_dir = Path(st_env) / 'frostline-agent'
            else:
                import frostline_config as FC
                state_dir = FC.resolve(export=False).state / 'frostline-agent'
        agent = Path(state_dir)
        paths = [agent / 'session.json']
        devs = agent / 'devices'
        if devs.is_dir():
            paths += [d / 'session.json' for d in devs.iterdir() if d.is_dir()]
        for sp in paths:
            if not sp.is_file():
                continue
            try:
                rec = json.loads(sp.read_text())
            except (OSError, ValueError):
                continue
            if rec.get('state') not in ('ended', 'failed'):
                pid = rec.get('supervisor_pid')
                if not pid or os.path.exists('/proc/%d' % int(pid)):
                    return True
    except (Exception, SystemExit):
        return False   # no frostline state configured on this host (e.g. standalone serve test): no live device session
    return False


def sweep_expired_uploads(spool_root=None, ttl_s=None, now=None, has_live_session=None):
    """Server-side expiry: remove per-upload dirs under SPOOL/<token>/up/* older than ttl_s when no live session exists."""
    ttl = UPLOAD_TTL_S if ttl_s is None else float(ttl_s)
    if ttl <= 0:
        return []
    if (has_live_session or _any_live_session)():
        return []
    t_now = time.time() if now is None else float(now)
    root = Path(SPOOL if spool_root is None else spool_root)
    removed = []
    if not root.is_dir() or root.is_symlink():
        return removed
    for tok_dir in sorted(root.iterdir()):
        if tok_dir.is_symlink() or not tok_dir.is_dir():
            continue
        up_dir = tok_dir / 'up'
        if up_dir.is_symlink() or not up_dir.is_dir():
            continue
        try:
            ufd = os.open(str(up_dir), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            continue
        try:
            for name in os.listdir(ufd):
                try:
                    st = os.lstat(name, dir_fd=ufd)
                except OSError:
                    continue
                if not stat.S_ISDIR(st.st_mode):
                    continue
                try:
                    dfd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=ufd)
                except OSError:
                    continue
                try:
                    newest = st.st_mtime
                    children = os.listdir(dfd)
                    all_reg = True
                    for child in children:
                        cst = os.lstat(child, dir_fd=dfd)
                        if not stat.S_ISREG(cst.st_mode):
                            all_reg = False
                            break
                        newest = max(newest, cst.st_mtime)
                    if all_reg and t_now - newest >= ttl:
                        for child in children:
                            try:
                                os.unlink(child, dir_fd=dfd)
                            except OSError:
                                pass
                        os.close(dfd)
                        dfd = None
                        try:
                            os.rmdir(name, dir_fd=ufd)
                            removed.append(str(up_dir / name))
                        except OSError:
                            pass
                except OSError:
                    pass
                finally:
                    if dfd is not None:
                        os.close(dfd)
        finally:
            os.close(ufd)
    return removed


def _maybe_sweep_uploads():
    now = time.monotonic()
    if now - _LAST_SWEEP[0] >= 60.0:
        _LAST_SWEEP[0] = now
        try:
            sweep_expired_uploads()
        except Exception:
            pass
MIN_FREE = 10 << 30                                                          # never fill the box's disk below this
MAX_CONNECTIONS = 1024     # open connections (beyond it: 503 at once)
PREAUTH_MAX = 256          # connections still sending their request line + headers; a new one evicts the oldest (review 3 T1:
                           # 256 idle unauthenticated sockets gave every token 503; now idle sockets cannot starve a client
                           # that sends its request at once)
MAX_AUTHED = 64            # concurrent requests with a valid token
MAX_PER_TOKEN = 8          # concurrent requests per token
HEADER_S = 3               # the whole request line + headers must arrive within this (review 2 N5, review 3 T1)
MAX_CHILDREN = 4           # concurrent CLI calls per token
UPLOAD_BASE_S, UPLOAD_RATE = 60, 256 << 10   # an upload's body must arrive within 60 s + 1 s per 256 KiB
MAX_SESSIONS = 4           # MCP sessions per token
AUDIT_MAX = 64 << 20       # past this audit.jsonl is renamed audit-<UTC time>.jsonl (never deleted: review 2 N6)
UNAUTH_PER_MIN = 60        # audit lines per minute for requests without a valid token; the rest are counted in one line
NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')
DEVICE = re.compile(r'^[0-9A-Za-z][0-9A-Za-z-]{0,39}$')
SCOPES = ('drive', 'install', 'admin')

# ------------------------------------------------------------------------------------------------------------ the verb table
# Kinds: F flag; N a finite number; N2 two numbers; W a word (no '/', no NUL; letters, digits and . _ : , @ + % = # ( ) - space);
# T free text (never a path the CLI opens); A an app (an added app's name, owner/name, or a path in the area); PI a path in the
# token's area (or an app bundle its own flb built); PO an output path in the area; PO- the same, or '-' (stdout).
# T+ text that may be given more than once (action='append'); COND a `wait --for` condition (first-ui | ready | device-gone |
# cache-ready | background-idle, or run-done RUN, or file PI); RUN a run record name (last or a name): the run must be one of
# the call's own device (checked against RUN/session.json through the CLI before the call, then pinned by name).
_DRIVE_WAIT = {'--timeout': 'N'}
# lab 5 r5 (#685): every action can say what must happen after it
EXPECT_ACTIONS = ('tap', 'double-tap', 'swipe', 'hold', 'key', 'type', 'tap-label', 'back', 'pinch')
_EXPECT_OPTS = {'--expect-visible': 'T+', '--expect-gone': 'T+', '--expect-change': 'F', '--expect-navigated': 'F',
                '--expect-contains': 'F', '--expect-timeout': 'W', '--step': 'W'}
WAIT_CONDS = {'first-ui': None, 'ready': None, 'device-gone': None, 'cache-ready': None, 'background-idle': None,
              'run-done': 'RUN', 'file': 'PI'}
VERBS = {
    'up': ('drive', ['A'], {'--name': 'W', '--minutes': 'N', '--timeout': 'N', '--time-scale': 'N', '--ui-timeout': 'N',
                            '--appearance': 'W', '--language': 'W', '--locale': 'W', '--device-type': 'W', '--status-bar-941': 'F', '--auto-allow-alerts': 'F',
                            '--doctor': 'F', '--clear-state': 'F', '--keychain': 'F', '--keep-keychain': 'F', '--location': 'W',
                            '--dev': 'F', '--metro': 'F', '--no-wait': 'F', '--app': 'PI', '--app-arg': 'T'}),
    # (review 2 N7: --secrets/--secret-env/--secret-arg set any environment variable of the app, DYLD_* included: admin only)
    'down': ('drive', [], dict(_DRIVE_WAIT)),
    'relaunch': ('drive', [], {'--timeout': 'N', '--clear-state': 'F', '--keychain': 'F', '--keep-keychain': 'F', '--app': 'PI',
                               '--until': 'W', '--app-only': 'F'}),
    'tap': ('drive', ['N', 'N'], {'--hold': 'N', '--text': 'T', '--contains': 'F', '--nth': 'N', '--wait': 'N', '--ocr-only': 'F'}),
    'double-tap': ('drive', ['N', 'N'], {'--hold': 'N', '--gap': 'N'}),
    'swipe': ('drive', ['N', 'N', 'N', 'N', 'N'], {'--duration': 'N', '--ease': 'W'}),
    'pinch': ('drive', ['N', 'N', 'N', 'N'], {'--distance': 'N', '--angle': 'N'}),
    'multitouch': ('drive', ['PI'], {}),
    'hold': ('drive', ['N', 'N'], {'--ms': 'W', '--to': 'N2', '--move-ms': 'W', '--after-ms': 'W'}),
    'type': ('drive', ['T'], {'--via': 'W', '--no-verify': 'F', '--secret': 'F', '--no-check': 'F'}),
    'key': ('drive', ['W'], {'--count': 'N', '--hold': 'W', '--gap': 'W', '--down': 'F', '--up': 'F', '--timeline': 'W'}),
    'open-url': ('drive', ['T'], {'--inline-png': 'F'}),
    'back': ('drive', [], dict(_DRIVE_WAIT)),
    'restart-app': ('drive', [], dict(_DRIVE_WAIT)),
    'snapshot': ('drive', [], dict(_DRIVE_WAIT)),
    'rotate': ('drive', ['W'], {'--wait': 'N'}),
    'screenshot': ('drive', ['PO-'], {'--native': 'F', '--scale': 'W'}),
    'record': ('drive', ['PO'], {'--seconds': 'N:600', '--background': 'F', '--stop': 'F', '--region': 'W', '--scale': 'W', '--video': 'F',
                                 '--no-audio': 'F', '--raw': 'F', '--max-mb': 'N:2048', '--slowmo': 'N:1000', '--strip': 'F',
                                 '--strip-every': 'N', '--strip-count': 'N:200', '--motion': 'F'}),
    'ui-tree': ('drive', [], {'--all': 'F', '--compact': 'F', '--diff': 'F'}),
    'find': ('drive', ['T'], {'--contains': 'F', '--index': 'N', '--wait': 'N', '--hold': 'N', '--no-settle': 'F', '--drawn': 'F'}),
    'tap-label': ('drive', ['T'], {'--contains': 'F', '--index': 'N', '--wait': 'N', '--hold': 'N', '--no-settle': 'F', '--drawn': 'F'}),
    'wait-for': ('drive', ['T'], {'--gone': 'F', '--contains': 'F', '--timeout': 'N', '--fail-if': 'T+', '--ignore-alerts': 'F', '--appear-within': 'N', '--still-for': 'N', '--new': 'F', '--include-typed': 'F'}),
    'wait-stable': ('drive', ['N'], {'--timeout': 'N'}),
    'ocr': ('drive', [], {'--text': 'T', '--contains': 'F'}),
    'status': ('drive', [], {}),
    'control': ('drive', ['W'], {}),
    'devices': ('drive', ['W'], {}),
    'logs': ('drive', [], {'--since': 'N', '--cursor': 'N', '--tail': 'N', '--grep': 'T', '--level': 'W', '--js': 'F', '--native': 'F',
                           '--app-stdout': 'F'}),
    'motion': ('drive', ['W', 'PO'], {'--element': 'W', '--channel': 'W', '--plot': 'PO', '--every': 'N', '--fields': 'W', '--top': 'N',
                                      '--target-fps': 'N', '--layers': 'W', '--frames': 'W', '--mb': 'N:2048', '--max-mb': 'N:2048'}),
    'strip': ('drive', ['PI'], {'--out': 'PO', '--name': 'W', '--every': 'N', '--count': 'N:200', '--from': 'N', '--to': 'N',
                                '--cols': 'N:50', '--crop': 'W', '--element': 'W', '--motion': 'PI'}),
    # review 2 N1: no --run / run positional: a session id names any device's run (screenshots, logs); the default is the
    # forced device's last session
    'report': ('drive', [], {'--out': 'PO', '--max-mb': 'N:200', '--shots': 'N:50'}),
    'doctor': ('drive', [], {'--last': 'F', '--bisect': 'F', '--max-launches': 'N', '--out': 'PO'}),
    'audio': ('drive', [], {'--out': 'PO', '--fps': 'N', '--window': 'N', '--per-window': 'F'}),
    'apps': (('drive', 'install'), [], {}),
    'version': (('drive', 'install'), [], {}),
    'add': ('install', ['PI'], {'--name': 'W', '--no-warm': 'F', '--metro-url': 'W', '--no-metro': 'F', '--replace': 'F'}),
    'remove': ('install', ['A'], {}),
    'push-file': ('install', ['A', 'PI', 'T'], {'--to': 'W'}),
    'data': ('install', ['W', 'A'], {'--all': 'F', '--keychain': 'F', '--keep-keychain': 'F'}),
    # tooling verbs of 11-17/18 (#695 #697 #700 #701 #714, lab 5 #685). Admin only, by being absent: gc (#711: removes run
    # records of every device), down --all / --wait (#700: every device of the account), capture (#706: runs flow files,
    # whose takeScreenshot / startRecording paths and runFlow files serve cannot confine), flow and test as before.
    'ps': ('drive', [], {}),                                    # output: the token's own devices only (pinned)
    'look': ('drive', ['PO'], {'--native': 'F', '--scale': 'W', '--labels': 'N:200', '--all-labels': 'F', '--inline-png': 'F'}),
    'stats': ('drive', [], {'--seconds': 'N:600'}),
    'wait': ('drive', [], {'--for': 'COND', '--timeout': 'N'}),
    'expect': ('drive', [], {'--visible': 'T+', '--gone': 'T+', '--change': 'F', '--navigated': 'F', '--contains': 'F',
                             '--timeout': 'W', '--step': 'W'}),
    'run': ('drive', ['W', 'RUN'], {'--limit': 'N:200', '--all': 'F'}),   # show [RUN] | list; list output: own device's runs
    'appearance': ('drive', ['W'], {'--wait': 'N:600'}),   # light | dark on the live device (lab 2 t134, dd4bc5b5)
    'posture': ('drive', ['W'], {'--wait': 'N:600'}),      # closed | half | open on the live device (lab 3 v190)
}
for _v in EXPECT_ACTIONS:
    VERBS[_v][2].update(_EXPECT_OPTS)
# lab 5 r6 (#703): input verbs wait for changed-then-still; and the small options of the same train
SETTLE_ACTIONS = ('tap', 'double-tap', 'swipe', 'hold', 'key', 'type', 'tap-label', 'back')
for _v in SETTLE_ACTIONS:
    VERBS[_v][2].update({'--no-wait': 'F', '--settle-timeout': 'W', '--strict': 'F'})
VERBS['swipe'][2].update({'--curve': 'W', '--no-kick': 'F'})
VERBS['wait-stable'][2].update({'--whole': 'F'})
VERBS['up'][2].update({'--framestats': 'F'})   # #714
VERBS['ui-tree'][2].update({'--text': 'F'})     # #712
# logs of a run record (#695): --run RUN, or --service / --launcher, which read the device's last run (pinned by serve)
VERBS['logs'][2].update({'--run': 'RUN', '--service': 'W', '--launcher': 'F', '--all': 'F'})
GLOBAL_FLAGS = {'--json'}
WORD = re.compile(r'^[A-Za-z0-9._:,@+%=#() -]{1,200}$')
APPNAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(/[A-Za-z0-9][A-Za-z0-9_.-]{0,63})?$')
RUNNAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$')


class Refused(Exception):
    def __init__(self, status, error, message):
        super().__init__(message)
        self.status, self.error, self.message = status, error, message


def scopes_of(rec):
    return set(rec.get('scopes') or [])


def is_admin(rec):
    return 'admin' in scopes_of(rec)


def area(rec):
    """the token's own spool area (700)"""
    d = SPOOL / rec['name']
    SPOOL.mkdir(parents=True, mode=0o700, exist_ok=True)
    d.mkdir(mode=0o700, exist_ok=True)
    os.chmod(SPOOL, 0o700)
    os.chmod(d, 0o700)
    return d


def inside(path, root):
    p, r = os.path.realpath(path), os.path.realpath(root)
    return p == r or p.startswith(r + '/')


def check_path(v, rec, built, out=False):
    """an absolute path inside the token's area (relative = from the area), or an app bundle its own flb built"""
    if not isinstance(v, str) or not v or '\0' in v or len(v) > 4096 or v.startswith('~'):
        raise Refused(403, 'path', 'a path in your area (no ~)')
    p = os.path.normpath(v if v.startswith('/') else os.path.join(area(rec), v))
    if inside(p, area(rec)) or (not out and any(inside(p, b) for b in built)):
        return p
    raise Refused(403, 'path', 'paths must be in your area on the box (%s): %s' % ('SPOOL/' + rec['name'], v[:200]))


def check_value(kind, v, rec, built):
    if kind == 'N' or kind.startswith('N:'):
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise Refused(403, 'usage', 'a number: %r' % str(v)[:40])
        if not math.isfinite(f):
            raise Refused(403, 'usage', 'a finite number')
        if kind.startswith('N:') and not (0 <= f <= float(kind[2:])):
            raise Refused(403, 'usage', 'at most %s here' % kind[2:])   # review 2 N3: outputs are bounded
        return str(v)
    if kind == 'W':
        if not isinstance(v, str) or not WORD.fullmatch(v) or re.fullmatch(r'[. ]+', v):
            raise Refused(403, 'usage', 'a word (letters, digits and . _ : , @ + %% = # ( ) - space; no /, not only dots): %r' % str(v)[:60])
        return v
    if kind in ('T', 'T+'):
        if not isinstance(v, str) or '\0' in v or len(v) > 4096:
            raise Refused(403, 'usage', 'text up to 4096 characters')
        return v
    if kind == 'A':
        if isinstance(v, str) and APPNAME.fullmatch(v) and not os.path.exists(os.path.join(area(rec), v)):
            return v   # an added app's name (the CLI looks it up in the app store, not on disk)
        return check_path(v, rec, built)
    if kind in ('PI', 'PO', 'PO-'):
        if kind == 'PO-' and v == '-':
            return v
        return check_path(v, rec, built, out=kind != 'PI')
    if kind == 'RUN':   # a name only (the CLI also takes a path under RUNS: not from a token); ownership: own_runs()
        if not isinstance(v, str) or not RUNNAME.fullmatch(v):
            raise Refused(403, 'usage', 'a run name (frostline run list), or last: %r' % str(v)[:60])
        return v
    raise Refused(403, 'usage', 'unknown kind')


def checked_argv(rec, argv, built=()):
    """the argv the CLI gets for a scoped token: verb, options and positionals checked against VERBS, then rebuilt (options as
    --opt=value, flags alone, positionals last, `--` before them when a text positional starts with '-'). Admin: as given,
    but never a --device option (the device comes from the device field)."""
    argv = [str(x) for x in argv]
    if not argv or argv[0].startswith('-'):
        raise Refused(400, 'usage', 'argv starts with a verb')
    if any(x == '--device' or x.startswith('--device=') for x in argv):
        raise Refused(400, 'usage', 'pass the device as the device field')
    if is_admin(rec):
        return argv
    verb = argv[0]
    spec = VERBS.get(verb)
    sc = scopes_of(rec)
    if spec is None or not (set(spec[0] if isinstance(spec[0], tuple) else (spec[0],)) & sc):
        raise Refused(403, 'scope', 'the token has no scope for %s (scopes: %s)' % (verb, ','.join(sorted(sc))))
    _, pos_kinds, opt_kinds = spec
    opts, flags, pos, i, rest, seen, tail = [], [], [], 1, False, set(), []
    while i < len(argv):
        x = argv[i]
        i += 1
        if rest:
            pos.append(x)
            continue
        if x == '--':
            rest = True
            continue
        if x in GLOBAL_FLAGS:
            flags.append(x)
            continue
        if x.startswith('--'):
            name, eq, val = x.partition('=')
            kind = opt_kinds.get(name)
            if kind is None:
                raise Refused(403, 'option', '%s %s is not allowed for this token (admin only, or unknown)' % (verb, name[:60]))
            if name in seen and not kind.endswith('+'):   # review 3 L1: argparse takes the last value, serve's reserve read the first
                raise Refused(403, 'usage', '%s given twice' % name)
            seen.add(name)
            if kind == 'COND':   # wait --for COND [ARG]: separate words (nargs='+'), placed last so nothing else is eaten
                vals = [val] if eq else []
                if not vals and i < len(argv):
                    vals.append(argv[i]); i += 1
                if not vals or vals[0] not in WAIT_CONDS:
                    raise Refused(403, 'usage', '--for takes %s' % ' | '.join(WAIT_CONDS))
                more = WAIT_CONDS[vals[0]]
                if more:
                    if i >= len(argv):
                        raise Refused(403, 'usage', '--for %s needs %s' % (vals[0], 'a run name' if more == 'RUN' else 'a path'))
                    vals.append(check_value(more, argv[i], rec, built)); i += 1
                tail = [name] + vals
                continue
            if kind == 'F':   # (a flag)
                if eq:
                    raise Refused(403, 'usage', '%s takes no value' % name)
                flags.append(name)
            elif kind == 'N2':
                vals = [val] if eq else []
                while len(vals) < 2 and i < len(argv):
                    vals.append(argv[i]); i += 1
                if len(vals) != 2:
                    raise Refused(403, 'usage', '%s takes two numbers' % name)
                opts += [name] + [check_value('N', v, rec, built) for v in vals]
            else:
                if not eq:
                    if i >= len(argv):
                        raise Refused(403, 'usage', '%s needs a value' % name)
                    val = argv[i]; i += 1
                    if val.startswith('--'):   # review 3 L7: a flag-like value would be read as the next option
                        raise Refused(403, 'usage', '%s needs a value, not %s' % (name, val[:40]))
                opts.append('%s=%s' % (name, check_value(kind, val, rec, built)))
            continue
        if x.startswith('-') and x != '-':
            raise Refused(403, 'option', 'short options are not allowed for this token: %s' % x[:40])
        pos.append(x)
    if len(pos) > len(pos_kinds):
        raise Refused(403, 'usage', '%s takes at most %d arguments' % (verb, len(pos_kinds)))
    if any(v.startswith('--') for v in pos):
        # review 2 N10: the CLI looks for --force (and --solo, --device) anywhere in argv, also after `--`
        raise Refused(403, 'usage', 'text starting with -- is not accepted here')
    pos = [check_value(k, v, rec, built) for k, v in zip(pos_kinds, pos)]
    if verb == 'run' and (not pos or pos[0] not in ('show', 'list') or (pos[0] == 'list' and len(pos) > 1)):
        raise Refused(403, 'usage', 'run show [last|NAME] or run list')
    if verb == 'wait' and not tail:
        raise Refused(403, 'usage', 'wait needs --for CONDITION')
    dash = any(p.startswith('-') and p != '-' for p in pos)
    if tail and pos:
        raise Refused(403, 'usage', '%s takes no arguments with --for' % verb)
    return [verb] + flags + opts + (['--'] if dash else []) + pos + tail


def device_for(rec, device):
    """the device the call runs on: a pinned token's (forced; another is refused), else the device field (a name) or none"""
    if device is not None and (not isinstance(device, str) or not DEVICE.fullmatch(device)):
        raise Refused(400, 'usage', 'device is a name')
    devs = rec.get('devices') or []
    if devs and not is_admin(rec):
        if device and device not in devs:
            raise Refused(403, 'device', 'this token may not act on device %s' % device)
        if not device:
            if len(devs) > 1:
                raise Refused(403, 'device', 'this token acts on %s: pass device' % ','.join(devs))
            device = devs[0]
    return device


# ------------------------------------------------------------------------------------------------------------- token store
def _lock():
    CONF.mkdir(parents=True, exist_ok=True)
    os.chmod(CONF, 0o700)
    fd = os.open(CONF / '.lock', os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def _load():
    try:
        return json.loads(TOKENS.read_text())
    except (OSError, ValueError):
        return {}


def _save(d):
    CONF.mkdir(parents=True, exist_ok=True)
    os.chmod(CONF, 0o700)
    tmp = CONF / ('.tokens.%s' % secrets.token_hex(6))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, TOKENS)


def ttl_seconds(s):
    m = re.fullmatch(r'(\d+)([smhd])', s or '')
    if not m:
        raise SystemExit('--ttl is N s|m|h|d, e.g. 8h')
    return int(m.group(1)) * {'s': 1, 'm': 60, 'h': 3600, 'd': 86400}[m.group(2)]


def valid(rec):
    if not isinstance(rec, dict):
        return False
    expires = rec.get('expires')
    return not expires or (type(expires) in (int, float) and time.time() < expires)


def agent_record_valid(rec):
    if not valid(rec) or rec.get('surface') != 'agent-device' or rec.get('scopes') != ['drive']:
        return False
    created, expires = rec.get('created'), rec.get('expires')
    return (type(created) in (int, float) and type(expires) in (int, float)
            and created <= time.time() < expires and 0 < expires - created <= AGENT_TTL_MAX)


def token_lookup(tok):
    """(record with its 'hash', or None)"""
    h = hashlib.sha256(tok.encode()).hexdigest()
    found = None
    for k, rec in _load().items():
        if hmac.compare_digest(k, h) and valid(rec):
            found = dict(rec, hash=k)
    return found


def valid_hashes():
    return {k for k, r in _load().items() if valid(r)}


# ----------------------------------------------------------------------------------------------------------------- audit
_AUDIT_LOCK = threading.Lock()
_UNAUTH = {'minute': 0, 'n': 0}


def audit(rec, verb, device, rc, ms, phase=None, surface=None, session=None):
    """one line per request (review 2 N8: also a start line for long calls). Lines without a valid token are rate-limited
    (UNAUTH_PER_MIN a minute, then one count line), and the file is renamed, never replaced, when it grows (review 2 N6)"""
    now = time.time()
    line = {'t': round(now, 3), 'token': (rec or {}).get('name'), 'verb': str(verb)[:200],
            'device': None if device is None else str(device)[:64], 'rc': rc, 'ms': round(ms)}
    if phase:
        line['phase'] = phase
    if surface:
        line.update(surface=surface, session=session, status=rc)
    lines = []
    with _AUDIT_LOCK:
        if not rec:
            m = int(now // 60)
            if m != _UNAUTH['minute']:
                if _UNAUTH['n'] > UNAUTH_PER_MIN:
                    lines.append({'t': round(now, 3), 'token': None, 'verb': 'unauthenticated-summary', 'device': None,
                                  'rc': None, 'ms': 0, 'dropped': _UNAUTH['n'] - UNAUTH_PER_MIN, 'minute': _UNAUTH['minute']})
                _UNAUTH.update(minute=m, n=0)
            _UNAUTH['n'] += 1
            if _UNAUTH['n'] <= UNAUTH_PER_MIN:
                lines.append(line)
        else:
            lines.append(line)
        if not lines:
            return
        try:
            CONF.mkdir(parents=True, exist_ok=True)
            try:
                if os.path.getsize(AUDIT) > AUDIT_MAX:
                    base = time.strftime('audit-%Y%m%dT%H%M%S', time.gmtime())
                    k = 0
                    while (CONF / ('%s-%d.jsonl' % (base, k))).exists():   # review 3 L6: never replace a rotated file
                        k += 1
                    os.rename(AUDIT, CONF / ('%s-%d.jsonl' % (base, k)))
            except OSError:
                pass
            fd = os.open(AUDIT, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                os.fchmod(fd, 0o600)
                os.write(fd, ''.join(json.dumps(x) + '\n' for x in lines).encode())
            finally:
                os.close(fd)
        except OSError as e:
            sys.stderr.write('frostline-serve: audit write failed: %s\n' % e)


# ---------------------------------------------------------------------------------------------- per-token resources, revoke
RES_LOCK = threading.Lock()
PREAUTH = __import__('collections').OrderedDict()   # connections still sending headers, oldest first
PREAUTH_LOCK = threading.Lock()
AUTHED = threading.BoundedSemaphore(MAX_AUTHED)
RES = {}   # token hash -> {'children': set(Popen), 'socks': set(socket)}


def res(th):
    with RES_LOCK:
        return RES.setdefault(th, {'children': set(), 'socks': set()})


def revoker(endpoint=None):
    """every 5 s: a revoked or expired token loses its MCP sessions, running CLI calls and proxied sockets"""
    while True:
        time.sleep(5)
        try:
            live = valid_hashes()
        except Exception:   # noqa: BLE001
            continue
        if endpoint:
            endpoint.sweep(live)
        with MCP_LOCK:
            for k in [k for k, s in MCP_SESSIONS.items() if s.token_hash not in live or time.time() - s.last > McpSession.IDLE_S
                      or s.p.poll() is not None]:
                MCP_SESSIONS.pop(k).close()
        with RES_LOCK:
            dead = [th for th in RES if th not in live]
            for th in dead:
                r = RES.pop(th)
                for p in r['children']:
                    kill_group(p)
                for s in r['socks']:
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass


BUILT = {}   # token hash -> realpaths of app bundles its flb calls built (admin tokens only build; kept for relaunch --app)


def note_built(th, out):
    try:
        app = json.loads(out.decode(errors='replace').strip().splitlines()[-1]).get('app')
    except (ValueError, IndexError, AttributeError):
        return
    if isinstance(app, str) and app.endswith('.app') and os.path.isdir(app) and not os.path.islink(app):
        BUILT.setdefault(th, set()).add(os.path.realpath(app))


INODE_COST = 4096   # review 3 L2: an empty file or folder costs this much of the quota


def area_bytes(d):
    n = 0
    for r, ds, fs in os.walk(d):
        n += INODE_COST * len(ds)
        for f in fs:
            try:
                n += os.lstat(os.path.join(r, f)).st_size + INODE_COST
            except OSError:
                pass
    return n


RESERVED = {}   # token name -> bytes promised to requests in flight (review 2 N3: parallel uploads each passed the check alone)
_ROOM_LOCK = threading.Lock()


HELD_OUT = {}   # token name -> up-front output reservations in flight (review 4 F4: the disk floor counts them, all tokens)


class room:
    """reserve N bytes of the token's own quota (and of the disk above MIN_FREE) for one request; 507 when they are not there.
    A context manager: the reservation ends with the request (what was written then counts in area_bytes).
    - floor=False only for verbs that write nothing (NOFLOOR): cleanup works on a full disk, writers do not (review 4 F1).
    - The area is walked once, when the request starts, outside any lock; the figure is kept here (review 4 F3: each upload
      receive walked the whole area under the global lock).
    - An up-front reservation (outputs, add/push-file sources) also counts against the disk floor for every token while it is
      held (review 4 F4); an upload's reservation grows in 1 MiB steps as the bytes arrive (`more`), against the token's own
      quota, and does not block other tokens (review 3 T3)."""
    def __init__(self, rec, n, floor=True, upfront=True):
        self.name, self.n, self.a, self.floor, self.upfront = rec['name'], 0, area(rec), floor, upfront
        self.base = area_bytes(self.a)
        self.more(n, initial=True)

    def more(self, n, initial=False):
        if n <= 0 and not (initial and self.floor):
            return
        with _ROOM_LOCK:
            st = os.statvfs(self.a)
            held = sum(HELD_OUT.values()) if self.upfront else 0
            if self.floor and st.f_bavail * st.f_frsize - held - n < MIN_FREE:
                raise Refused(507, 'space', 'the box disk is full (below its free-space floor)')
            if self.base + RESERVED.get(self.name, 0) + n > AREA_QUOTA:
                raise Refused(507, 'space', 'your area quota is full')
            RESERVED[self.name] = RESERVED.get(self.name, 0) + n
            if self.upfront:
                HELD_OUT[self.name] = HELD_OUT.get(self.name, 0) + n
            self.n += n

    def __enter__(self):
        return self

    def __exit__(self, *a):
        with _ROOM_LOCK:
            RESERVED[self.name] = RESERVED.get(self.name, 0) - self.n
            if RESERVED[self.name] <= 0:
                RESERVED.pop(self.name, None)
            if self.upfront:
                HELD_OUT[self.name] = HELD_OUT.get(self.name, 0) - self.n
                if HELD_OUT[self.name] <= 0:
                    HELD_OUT.pop(self.name, None)


# review 4 F1: the verbs that write nothing (or only free space) may run below the disk floor; every other one meets it
NOFLOOR = {'down', 'remove', 'data', 'tap', 'double-tap', 'swipe', 'pinch', 'hold', 'type', 'key', 'back', 'rotate', 'ui-tree',
           'find', 'tap-label', 'wait-for', 'wait-stable', 'ocr', 'status', 'devices', 'apps', 'version', 'logs',
           'ps', 'stats', 'wait', 'expect', 'run', 'appearance'}


def needs_floor(argv):
    """whether a call must meet the disk floor: every verb that writes (NOFLOOR lists the ones that do not; a screenshot to
    stdout writes nothing either)"""
    if not argv:
        return False   # not a tool call (initialize, tools/list ...): nothing written
    return not (argv[0] in NOFLOOR or (argv[0] == 'screenshot' and argv[-1] == '-'))


def source_bytes(rec, argv):
    """review 4 F1: add and push-file copy their source out of the area (app store, app container): reserve its size"""
    if argv[0] not in ('add', 'push-file'):
        return 0
    src = next((x for x in argv[1:] if x.startswith('/')), None)
    if not src:
        return 0
    try:
        if os.path.isdir(src):
            return area_bytes(src)
        return os.path.getsize(src)
    except OSError:
        return 0


OUT_VERBS = {'record', 'screenshot', 'motion', 'strip', 'report', 'doctor', 'audio', 'look'}
ADD_MAX = int(os.environ.get('FROSTLINE_SERVE_ADD_MAX', '20'))   # review 3 T2: app-store copies a token may make


def output_reserve(rec, argv):
    """bytes to hold for a CLI call that writes into the area (review 2 N3: outputs were never counted): a record's --max-mb
    (serve adds --max-mb=512 when none is given), 64 MiB for the other writers, 0 for the rest. Admin: nothing"""
    if is_admin(rec) or argv[0] not in OUT_VERBS:
        return 0
    if argv[0] == 'screenshot' and argv[-1] == '-':
        return 0   # review 3 T3: to stdout, nothing written
    if argv[0] == 'record':
        mb = next((x.split('=', 1)[1] for x in argv if x.startswith('--max-mb=')), None)
        if mb is None:
            argv.insert(1, '--max-mb=512')
            mb = 512
        return int(float(mb)) << 20
    return 64 << 20


_APPS_LOCK = threading.Lock()


def _apps_file(rec):
    """review 4 F2: the token's live apps, kept under CONF (the token cannot write there), not in its area"""
    d = CONF / 'apps'
    d.mkdir(parents=True, mode=0o700, exist_ok=True)
    return d / (token_id(rec) + '.json')


def _apps(rec):
    """the token's live app names; None when the list cannot be read (then the token counts as full)"""
    f = _apps_file(rec)
    if not f.exists():
        return []
    try:
        lst = json.loads(f.read_text())
        return lst if isinstance(lst, list) and all(isinstance(x, str) for x in lst) else None
    except (OSError, ValueError):
        return None


def _save_apps(rec, lst):
    f = _apps_file(rec)
    tmp = f.with_name('.%s.%s' % (f.name, secrets.token_hex(4)))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as fo:
        json.dump(lst, fo)
    os.replace(tmp, f)


def app_name(argv):
    """the name an add / remove acts on (scoped add needs --name: review 4 F2), without an owner/ prefix"""
    if argv[0] == 'add':
        n = next((x.split('=', 1)[1] for x in argv if x.startswith('--name=')), None)
    else:
        n = next((x for x in argv[1:] if not x.startswith('-')), None)
    return n.split('/')[-1] if n else None


def add_allowed(rec, argv):
    """review 3 T2 / review 4 F2: each add copies the app into the box's app store, outside the area: at most ADD_MAX live
    apps per token. A name already listed (a replace) is free; any other add needs room; remove takes the name off"""
    name = app_name(argv)
    if not name:
        raise Refused(400, 'usage', 'add needs --name NAME for this token (the app count is kept by name)')
    with _APPS_LOCK:
        lst = _apps(rec)
        if lst is None:
            raise Refused(507, 'space', 'this token\'s app list cannot be read: ask the box admin')
        if name not in lst and len(lst) >= ADD_MAX:
            raise Refused(507, 'space', 'this token has %d apps (the most it may): remove one first' % len(lst))


def note_app(rec, argv, ok):
    """after a successful add or remove: keep the live list"""
    if not ok:
        return
    name = app_name(argv)
    if not name:
        return
    with _APPS_LOCK:
        lst = _apps(rec)
        if lst is None:
            return
        if argv[0] == 'add' and name not in lst:
            lst.append(name)
        elif argv[0] == 'remove' and name in lst:
            lst.remove(name)
        _save_apps(rec, lst)


def default_outputs(rec, argv):
    """a scoped `look` without a path writes into the token's area (out/look-TIME.png), where /v1/files can read it; the CLI's
    default is the device's run record, which the token cannot fetch"""
    if not is_admin(rec) and argv and argv[0] == 'look' and not any(not x.startswith('-') for x in argv[1:]):
        (area(rec) / 'out').mkdir(mode=0o700, exist_ok=True)
        argv.append(str(area(rec) / 'out' / (time.strftime('look-%Y%m%dT%H%M%S', time.gmtime()) + '-%s.png' % secrets.token_hex(3))))
    return argv


def _same_device(a, b):
    return (a or None) == (b or None)


def run_device(path):
    """the device a run record was made on (RUN/session.json 'device'; the default device has none), or False when the record
    cannot be read (then it is nobody's: fail closed)"""
    try:
        if not isinstance(path, str) or not path.startswith('/'):
            return False
        s = json.loads((Path(path) / 'session.json').read_text())
        return s.get('device') if isinstance(s, dict) else False
    except (OSError, ValueError):
        return False


def run_names(argv):
    """the indexes in ARGV of run names a scoped call reads (run show NAME, logs --run=NAME, wait --for run-done NAME), and
    whether the call reads the device's last run without naming it (run show, logs --service/--launcher)"""
    at, implicit = [], False
    if argv[0] == 'run' and len(argv) > 1 and 'show' in argv:
        k = argv.index('show')
        if k + 1 < len(argv) and not argv[k + 1].startswith('-'):
            at.append(k + 1)
        else:
            implicit = True
    if argv[0] == 'logs':
        k = next((j for j, x in enumerate(argv) if x.startswith('--run=')), None)
        if k is not None:
            at.append(k)
        elif any(x.startswith('--service=') or x == '--launcher' for x in argv):
            implicit = True
    if argv[0] == 'wait' and '--for' in argv:
        k = argv.index('--for')
        if argv[k + 1:k + 2] == ['run-done']:
            at.append(k + 2)
    return at, implicit


def resolve_run(rec, device, name, cwd):
    """the run NAME means for this call (through the CLI: `run show NAME --json` on the call's device), refused unless it was
    made on that device. -> the run's own name (pinned: a later `up` cannot change what the call reads)"""
    cmd = ['frostline'] + (['--device', device] if device else []) + ['run', 'show', name, '--json']
    rc, out, _ = run_cli(rec, cmd, None, 60, cwd)
    try:
        r = json.loads(out.decode(errors='replace').strip().split('\n')[-1])
    except (ValueError, IndexError):
        r = None
    if rc != 0 or not isinstance(r, dict) or not r.get('ok'):
        raise Refused(404, 'not-found', 'no run %s on this device (frostline run list)' % name[:80])
    dev = run_device(r.get('path'))
    got = os.path.basename(str(r.get('path') or '').rstrip('/'))
    if dev is False or not _same_device(dev, device) or not RUNNAME.fullmatch(got or '-'):
        raise Refused(403, 'run', 'run %s is not one of this device\'s runs' % name[:80])
    return got


def own_runs(rec, device, argv, cwd):
    """scoped calls read only runs made on their own device (pinned: the token's device; else the device field). A named or
    implicit run (last, --service, --launcher) is resolved and checked, then passed by name. -> (argv, the resolved name)"""
    if is_admin(rec) or not argv:
        return argv, None
    at, implicit = run_names(argv)
    got = None
    for k in at:
        v = argv[k].split('=', 1)[1] if argv[k].startswith('--run=') else argv[k]
        got = resolve_run(rec, device, v, cwd)
        argv[k] = '--run=' + got if argv[k].startswith('--run=') else got
    if implicit:
        got = resolve_run(rec, device, 'last', cwd)
        if argv[0] == 'run':
            argv.insert(argv.index('show') + 1, got)
        else:
            argv.append('--run=' + got)
    return argv, got


def _last_json(out):
    lines = out.decode(errors='replace').rstrip('\n').split('\n')
    return lines, json.loads(lines[-1])


def only_my_ps(out, devs):
    """`ps` for a pinned token: its own devices, no other device's leftovers, not the box's live count"""
    try:
        lines, r = _last_json(out)
        rows = [d for d in r.get('devices') or [] if isinstance(d, dict) and d.get('device') in devs]
        r = {'ok': r.get('ok', True), 'devices': rows, 'live': len(rows), 'leftover': [], 'clean': True}
        if rows:
            r['next'] = 'frostline down   (each of your devices; --all is the box admin\'s)'
        lines[-1] = json.dumps(r)
        return '\n'.join(lines).encode()
    except (ValueError, IndexError, AttributeError):
        return json.dumps({'ok': False, 'error': 'filtered', 'message': 'ps not readable'}).encode()


def only_my_runs(out, device, limit):
    """`run list` for a scoped token: the runs made on the call's device, at most LIMIT"""
    try:
        lines, r = _last_json(out)
        rows = [x for x in r.get('runs') or [] if isinstance(x, dict) and _same_device(run_device(x.get('path')), device)
                and run_device(x.get('path')) is not False][:limit]
        r = {'ok': r.get('ok', True), 'runs': rows, 'count': len(rows), 'next': 'frostline run show NAME'}
        lines[-1] = json.dumps(r)
        return '\n'.join(lines).encode()
    except (ValueError, IndexError, AttributeError):
        return json.dumps({'ok': False, 'error': 'filtered', 'message': 'run list not readable'}).encode()


RUN_LIST_SCAN = 200   # a scoped run list asks the CLI for this many, then keeps the device's own


def list_limit(rec, argv):
    """a scoped run list: ask the CLI for RUN_LIST_SCAN rows (others' are dropped after), keep the caller's --limit"""
    if is_admin(rec) or not argv or argv[0] != 'run' or 'list' not in argv:
        return None
    want = 20
    for j, x in enumerate(argv):
        if x.startswith('--limit='):
            want = max(1, min(200, int(float(x.split('=', 1)[1]))))
            argv[j] = '--limit=%d' % RUN_LIST_SCAN
            break
    else:
        argv.insert(1, '--limit=%d' % RUN_LIST_SCAN)
    return want


def filter_output(rec, argv, device, out, want=None):
    """what a scoped token may read of a call's answer (review 2 N12 for devices; ps and run list the same way)"""
    if is_admin(rec) or not argv:
        return out
    if argv[0] == 'devices' and rec.get('devices'):
        return only_my_devices(out, rec['devices'])
    if argv[0] == 'ps' and rec.get('devices'):
        return only_my_ps(out, rec['devices'])
    if argv[0] == 'run' and 'list' in argv:
        return only_my_runs(out, device, want or 20)
    return out


def only_my_devices(out, devs):
    """`devices` for a pinned token lists its own devices only"""
    lines = out.decode(errors='replace').rstrip('\n').split('\n')
    try:
        r = json.loads(lines[-1])
        if isinstance(r.get('types'), list):
            return out
        r = {'ok': r.get('ok', True), 'devices': [d for d in r.get('devices') or [] if isinstance(d, dict) and d.get('device') in devs]}
        lines[-1] = json.dumps(r)   # review 3 L4: not the box's live count or CPU set either
        return '\n'.join(lines).encode()
    except (ValueError, IndexError, AttributeError):
        return json.dumps({'ok': False, 'error': 'filtered', 'message': 'device list not readable'}).encode()


def run_cli(rec, cmd, stdin, timeout, cwd, *, connected=None, env=None):
    """one CLI call as a registered child of the token (killed if the token is revoked); at most MAX_CHILDREN at once"""
    with RES_LOCK:
        if connected is not None and not agent_record_valid(_load().get(rec['hash'])):
            raise Refused(401, 'unauthorized', 'A valid member and device token is required')
        r = RES.setdefault(rec['hash'], {'children': set(), 'socks': set()})
        if len(r['children']) >= MAX_CHILDREN:
            raise Refused(429, 'busy', 'at most %d calls at once per token' % MAX_CHILDREN)
        # review 3 L3: its own process group, so a revoke or a timeout ends the CLI's children too
        # An admin token can forward any verb. Keep that route out of local PATH extension discovery.
        child_env = dict(os.environ if env is None else env, FROSTLINE_SERVE_CHILD='1') if cmd[0] == 'frostline' else env
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, cwd=str(cwd), env=child_env, start_new_session=True)
        r['children'].add(p)
    bufs, over = {'out': [], 'err': []}, []

    def pump(f, key, cap):
        n = 0
        while True:
            b = f.read(1 << 16)
            if not b:
                break
            n += len(b)
            if n > cap:   # review 3 L9: output held in memory is capped
                over.append(key)
                kill_group(p)
                break
            bufs[key].append(b)
    th = [threading.Thread(target=pump, args=(p.stdout, 'out', MAX_OUTPUT), daemon=True),
          threading.Thread(target=pump, args=(p.stderr, 'err', 1 << 20), daemon=True)]
    for x in th:
        x.start()
    try:
        if stdin is not None:
            try:
                p.stdin.write(stdin); p.stdin.close()
            except OSError:
                pass
        try:
            if connected is None:
                p.wait(timeout=timeout)
            else:
                deadline = time.monotonic() + timeout
                while p.poll() is None:
                    if not connected():
                        terminate_group(p)
                        raise Refused(499, 'cancelled', 'Client disconnected')
                    try:
                        p.wait(timeout=min(0.25, max(0, deadline - time.monotonic())))
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= deadline:
                            raise
            code = p.returncode
        except subprocess.TimeoutExpired:
            kill_group(p)
            code = 124
        for x in th:
            x.join(2)   # a grandchild holding the pipes does not keep the answer
        if over:
            return 125, b'', b'output larger than %d bytes: stopped' % MAX_OUTPUT
        return code, b''.join(bufs['out']), (b''.join(bufs['err']) if code != 124 else b'timeout')
    finally:
        # (no group kill after a normal exit: background jobs a verb starts, such as a recorder, may share the group)
        with RES_LOCK:
            r['children'].discard(p)


MAX_OUTPUT = 64 << 20


def terminate_group(p):
    import signal
    try:
        os.killpg(p.pid, signal.SIGTERM)
        p.wait(timeout=3)
    except subprocess.TimeoutExpired:
        kill_group(p)
        p.wait()
    except ProcessLookupError:
        p.wait()


def kill_group(p):
    """end a CLI call's whole process group (its own children too): on timeout, revoke and output overflow"""
    try:
        os.killpg(p.pid, 9)
    except OSError:
        pass
    try:
        p.kill()
    except OSError:
        pass


# ------------------------------------------------------------------------------------------------------------------ sync
class _Limited:
    def __init__(self, f, n):
        self.f, self.left = f, n

    def read(self, n=-1):
        n = self.left if n is None or n < 0 else min(n, self.left)
        b = self.f.read(n) if n else b''
        self.left -= len(b)
        return b


def _open_dir(root_fd, parts, create):
    """walk PARTS below ROOT_FD with O_NOFOLLOW: a link anywhere on the way is refused (no check-then-open race)"""
    fd = os.dup(root_fd)
    try:
        for c in parts:
            try:
                nfd = os.open(c, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(c, 0o700, dir_fd=fd)
                nfd = os.open(c, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except NotADirectoryError:
                if not create:
                    raise
                os.unlink(c, dir_fd=fd)   # a file (or a link) where the tree now has a folder
                os.mkdir(c, 0o700, dir_fd=fd)
                nfd = os.open(c, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd); fd = nfd
        return fd
    except BaseException:
        os.close(fd)
        raise


def _rel_ok(name):
    parts = name.split('/')
    return name and not name.startswith('/') and all(p not in ('', '.', '..') for p in parts) and len(parts) < 64 and \
        '\0' not in name and len(name) < 1024


def _rmtree_fd(dfd, name):
    """remove NAME (a folder) below DFD without following links"""
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
    try:
        for e in os.listdir(fd):
            st = os.stat(e, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(st.st_mode):
                _rmtree_fd(fd, e)
            else:
                os.unlink(e, dir_fd=fd)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=dfd)


def _prune(dfd, rel, files, counter):
    """delete, below DFD, every file or link not in FILES (paths relative to the tree), and empty folders; by fd"""
    for e in os.listdir(dfd):
        r = (rel + '/' + e) if rel else e
        st = os.stat(e, dir_fd=dfd, follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            sub = os.open(e, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
            try:
                _prune(sub, r, files, counter)
                empty = not os.listdir(sub)
            finally:
                os.close(sub)
            if empty:
                os.rmdir(e, dir_fd=dfd)
        elif r not in files:
            os.unlink(e, dir_fd=dfd)
            counter[0] += 1


def sync_tree(rec, tree, base, stream, limit):
    """mirror a client's source tree into AREA/src/TREE: STREAM is a plain (uncompressed) tar whose first member is
    .frostline-manifest.json ({files: [every path], hash}); the other members are the files that changed since BASE. Regular
    files from the list only; no sparse members; at most LIMIT bytes written in all (the body length)."""
    src = area(rec) / 'src'
    src.mkdir(mode=0o700, exist_ok=True)
    state = src / ('.%s.sync' % tree)
    try:
        have = state.read_text().strip()
    except OSError:
        have = ''
    if base and base != have:
        return 409, {'ok': False, 'error': 'base', 'message': 'the box has another version of this tree: send everything'}
    root_fd = os.open(str(src), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    written = 0
    deleted = [0]
    total = 0
    try:
        tfd = _open_dir(root_fd, [tree], True)
        try:
            with tarfile.open(fileobj=stream, mode='r|') as tf:   # plain tar only: a compressed body could expand past the quota
                first = tf.next()
                if first is None or first.name != '.frostline-manifest.json' or not first.isreg() or first.size > (64 << 20):
                    return 400, {'ok': False, 'error': 'usage', 'message': 'the tar starts with .frostline-manifest.json'}
                man = json.loads(tf.extractfile(first).read())
                if not isinstance(man, dict) or not isinstance(man.get('files'), list):
                    return 400, {'ok': False, 'error': 'usage', 'message': 'bad manifest'}
                files = set(str(x) for x in man['files'])
                if len(files) > 200000 or not all(_rel_ok(x) for x in files):
                    return 400, {'ok': False, 'error': 'usage', 'message': 'bad file list'}
                for m in iter(tf.next, None):   # (iterating tf would yield the manifest again)
                    if not m.isreg() or m.issparse() or m.type == tarfile.GNUTYPE_SPARSE or not _rel_ok(m.name) or m.name not in files:
                        return 400, {'ok': False, 'error': 'usage', 'message': 'only regular files from the list: %s' % m.name[:200]}
                    total += m.size
                    if total > limit:
                        return 400, {'ok': False, 'error': 'usage', 'message': 'members larger than the body'}
                    *dirs, leaf = m.name.split('/')
                    dfd = _open_dir(tfd, dirs, True)
                    try:
                        try:
                            st = os.stat(leaf, dir_fd=dfd, follow_symlinks=False)
                            if stat.S_ISDIR(st.st_mode):
                                _rmtree_fd(dfd, leaf)   # a folder became a file
                            else:
                                os.unlink(leaf, dir_fd=dfd)
                        except FileNotFoundError:
                            pass
                        ffd = os.open(leaf, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755 if m.mode & 0o111 else 0o644,
                                      dir_fd=dfd)
                        with os.fdopen(ffd, 'wb') as f:
                            src_f, left = tf.extractfile(m), m.size
                            while left:
                                b = src_f.read(min(left, 1 << 20))
                                if not b:
                                    break
                                f.write(b); left -= len(b)
                        written += 1
                    finally:
                        os.close(dfd)
            _prune(tfd, '', files, deleted)
        finally:
            os.close(tfd)
    finally:
        os.close(root_fd)
    h = str(man.get('hash') or '')[:128]
    state.write_text(h)
    return 200, {'ok': True, 'tree': str(src / tree), 'written': written, 'deleted': deleted[0], 'hash': h}


# -------------------------------------------------------------------------------------------------------------------- MCP
class McpSession:
    """one `frostline mcp` process (stdio) per MCP session, bound to the token that opened it"""
    IDLE_S = 1800

    def __init__(self, rec, token_hash):
        self.rec, self.token_hash = rec, token_hash
        devs = rec.get('devices') or []
        self.device = devs[0] if len(devs) == 1 and not is_admin(rec) else None
        self.p = subprocess.Popen(['frostline'] + (['--device', self.device] if self.device else []) + ['mcp', '--no-look-path'],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=str(area(rec)),
                                  start_new_session=True)   # review 4 (L3 on MCP): close ends its CLI children too
        self.answers, self.cv, self.last = {}, threading.Condition(), time.time()
        self.writer = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        while True:
            line = self.p.stdout.readline(MAX_OUTPUT + 1)
            if not line:
                break
            if len(line) > MAX_OUTPUT:   # review 4 (L9 on MCP): an answer larger than the cap ends the session
                self.close()
                break
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if isinstance(m, dict) and 'id' in m and ('result' in m or 'error' in m):
                with self.cv:
                    self.answers[json.dumps(m['id'])] = m
                    self.cv.notify_all()

    def send(self, msg, wait=True, timeout=1800):
        with self.writer:
            self.last = time.time()
            self.p.stdin.write((json.dumps(msg) + '\n').encode())
            self.p.stdin.flush()
        if not wait:
            return None
        key, end = json.dumps(msg.get('id')), time.time() + timeout
        with self.cv:
            while key not in self.answers:
                if self.p.poll() is not None or not self.cv.wait(timeout=max(0.1, end - time.time())) and time.time() > end:
                    return {'jsonrpc': '2.0', 'id': msg.get('id'), 'error': {'code': -32603, 'message': 'the MCP server ended or timed out'}}
            return self.answers.pop(key)

    def close(self):
        kill_group(self.p)


MCP_SESSIONS = {}
MCP_LOCK = threading.Lock()
MCP_METHODS = {'initialize', 'ping', 'tools/list', 'tools/call'}                     # requests forwarded (with an id)
MCP_NOTIFICATIONS = {'notifications/initialized', 'notifications/cancelled'}        # forwarded without an answer
# tools whose CLI argv the table decides (through the MCP server's own argv_for); every other tool is admin only
MCP_TOOLS = {'up', 'down', 'relaunch', 'status', 'control', 'screenshot', 'tap', 'tap_label', 'tap_text', 'ocr', 'swipe', 'pinch', 'multitouch',
             'type', 'hold', 'key', 'back', 'rotate', 'ui_tree', 'find', 'wait_stable', 'wait_for', 'logs', 'doctor', 'snapshot',
             'devices', 'apps', 'double_tap', 'restart_app', 'record', 'add', 'push_file', 'report', 'motion', 'strip',
             # tooling verbs (#695 #697 #700 #701 #714, lab 5 #685); gc_plan and down_all stay admin only
             'look', 'stats', 'ps', 'wait', 'run_show', 'run_list', 'expect', 'appearance'}
MCP_PATH_ARGS = {'dir', 'file', 'target', 'source', 'secrets_file', 'out', 'plot', 'recording', 'run'}
_MCPMOD = []


def mcp_module():
    """the MCP server's own argv builder (frostline_mcp.argv_for): the table for tool calls is the one the CLI calls use"""
    if not _MCPMOD:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        saved = sys.argv
        sys.argv = ['frostline-mcp']
        try:
            import frostline_mcp
        finally:
            sys.argv = saved
        _MCPMOD.append(frostline_mcp)
    return _MCPMOD[0]


def mcp_schema(tool):
    """the property names of TOOL in serve's copy of the MCP tool table (None when it cannot be read)"""
    try:
        for name, _, schema in mcp_module().TOOLS:
            if name == tool:
                return set((schema or {}).get('properties') or {})
    except Exception:   # noqa: BLE001
        return None
    return set()


def mcp_check(sess, msg):
    """a tools/call against the token: the tool must be one the table covers (or the token admin), the device is forced, path
    arguments are made absolute in the token's area, and the argv the MCP server will build passes checked_argv"""
    prm = msg.get('params')
    if not isinstance(prm, dict):
        raise Refused(400, 'usage', 'params must be an object')
    tool, args = str(prm.get('name') or ''), prm.get('arguments') or {}
    if not isinstance(args, dict):
        raise Refused(400, 'usage', 'arguments must be an object')
    dev = device_for(sess.rec, args.get('device'))
    if dev:
        args['device'] = dev
    else:
        args.pop('device', None)
    prm['arguments'] = args
    if tool == 'cli':
        try:
            argv = mcp_module().passthrough_argv(args.get('argv'))
        except ValueError as e:
            raise Refused(400, 'usage', str(e)) from e
        argv = default_outputs(sess.rec, checked_argv(sess.rec, argv, BUILT.get(sess.token_hash, ())))
        argv, _ = own_runs(sess.rec, dev, argv, area(sess.rec))
        output_reserve(sess.rec, argv)  # insert the same recording size cap as the CLI route
        args['argv'] = argv
        (area(sess.rec) / 'out').mkdir(mode=0o700, exist_ok=True)
        return tool, dev, argv
    if is_admin(sess.rec):
        return tool, dev, None
    if tool not in MCP_TOOLS:
        raise Refused(403, 'scope', 'tool %s is admin only' % tool[:60])
    schema = mcp_schema(tool)
    if schema is None:   # review 4: fail closed when serve cannot read its MCP table
        raise Refused(503, 'mcp', 'serve cannot read its MCP tool table')
    extra = sorted(set(args) - set(schema) - {'device'})
    if extra:   # review 3 L7: an argument serve's MCP table does not know is never forwarded
        raise Refused(400, 'usage', 'unknown arguments for %s: %s' % (tool, ', '.join(extra)[:120]))
    a = area(sess.rec)
    check = dict(args)
    # MCP outputs: the MCP server writes as the service user, which cannot enter the token's area (in the account's home), so
    # a recording is a plain name, prefixed with the token's name, that the MCP server places in the caller's own MCP folder
    # (/var/tmp/frostline-stage-UID/mcp/records); /v1/files lets the token read its own names there (MCP_OUT_ROOTS)
    if tool == 'record' and not is_admin(sess.rec):
        # review 3 T2: the MCP record tool carries no size cap and writes outside the token's area (the caller's MCP folder),
        # so it is neither reserved nor counted: scoped tokens record through /v1/cli (capped, in the area)
        raise Refused(403, 'scope', 'record over MCP is not open to scoped tokens yet: use the CLI route (frostline record)')
    if tool == 'record':
        d = args.get('dir')
        if not d:
            if (args.get('action') or 'run') == 'stop':
                raise Refused(400, 'usage', 'record stop needs the dir start returned')
            d = time.strftime('rec-%Y%m%dT%H%M%S', time.gmtime()) + '-' + secrets.token_hex(3)
        # review 2 N2: names were matched by the token NAME as a prefix (ci matched ci-2's takes): a fixed-length token id
        if not isinstance(d, str) or '/' in d or not NAME.fullmatch(d):
            raise Refused(400, 'usage', 'record dir: a plain name (letters, digits, . _ -)')
        if not d.startswith(token_id(sess.rec) + '-'):
            d = '%s-%s' % (token_id(sess.rec), d)
        args['dir'], check['dir'] = d, os.path.join(str(a), d)
    if tool == 'multitouch':
        # review 2 N3: the MCP server's argv_for writes the fingers to a temp file; check them here without it
        f = args.get('fingers')
        if not (isinstance(f, list) and 0 < len(f) <= 5 and all(isinstance(x, list) and 0 < len(x) <= 2000 and all(
                isinstance(s, list) and len(s) == 3 and all(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
                                                            for n in s) for s in x) for x in f)):
            raise Refused(400, 'usage', 'fingers: up to 5 lists of up to 2000 [t_ms, x, y] samples')
        checked_argv(sess.rec, ['multitouch'], ())
        return tool, dev, ['multitouch']
    for k in MCP_PATH_ARGS & set(args):
        if k == 'source' and tool != 'push_file':   # logs' source is native/js/...: made a path, it broke every logs call
            continue
        v = check[k]
        if isinstance(v, str) and v and not v.startswith('/') and not v.startswith('~') and not (k == 'run' and '/' not in v):
            check[k] = args[k] = os.path.join(str(a), v)
    if tool == 'report' and not args.get('out'):
        check['out'] = args['out'] = os.path.join(str(a), 'out', time.strftime('report-%Y%m%dT%H%M%S', time.gmtime()))
    if tool == 'screenshot':
        argv = ['screenshot', '-']
    elif tool == 'devices':
        argv = ['devices', 'types'] if check.get('types') else ['devices']
    elif tool == 'look':   # the MCP server runs look itself (an image block): the same argv, checked here
        argv = ['look', '--inline-png'] + (['--native'] if check.get('native') else []) + \
            (['--labels', str(check['labels'])] if check.get('labels') is not None else []) + \
            (['--all-labels'] if check.get('all_labels') else [])
    elif tool == 'wait' and check.get('condition') == 'file' and isinstance(check.get('arg'), str) and \
            not check['arg'].startswith(('/', '~')):
        check['arg'] = args['arg'] = os.path.join(str(a), check['arg'])
        argv = mcp_module().argv_for(tool, {k: v for k, v in check.items() if k != 'device'})
    else:
        try:
            argv = mcp_module().argv_for(tool, {k: v for k, v in check.items() if k != 'device'})
        except (KeyError, ValueError, TypeError) as e:
            raise Refused(400, 'usage', 'tool arguments: %s' % str(e)[:200])
    argv = checked_argv(sess.rec, argv, BUILT.get(sess.token_hash, ()))
    if tool == 'look':   # the MCP look returns the picture inline; a path in the run record is not the caller's
        argv = [x for x in argv if not x.startswith('/')]
    if tool == 'run_list':   # ask for more, keep the device's own (filter_output)
        args['limit'] = RUN_LIST_SCAN
    argv, got = own_runs(sess.rec, dev, argv, a)
    if got:   # the MCP server builds its own argv from the arguments: pin the resolved run there too
        args['arg' if tool == 'wait' else 'run'] = got
    (a / 'out').mkdir(mode=0o700, exist_ok=True)
    return tool, dev, argv


def mcp_out_roots():
    """where the box's MCP server puts a caller's named recordings: this account's stage (the frostline command makes it)"""
    return [Path('/var/tmp/frostline-stage-%d' % os.getuid()) / 'mcp' / 'records']


def token_id(rec):
    """a fixed-length id for a token's names in shared folders (16 hex digits: no name can be a prefix of another's)"""
    return 't' + hashlib.sha256(rec['name'].encode()).hexdigest()[:16]


def mcp_out_path(p, rec):
    """(root, parts) when P is one of this token's MCP recordings (TOKENID-... under an MCP output root), else None"""
    if not isinstance(p, str) or not p.startswith('/') or '\0' in p:
        return None
    n = os.path.normpath(p)
    for root in mcp_out_roots():
        r = str(root)
        if n.startswith(r + '/'):
            parts = n[len(r) + 1:].split('/')
            if parts[0].startswith(token_id(rec) + '-'):
                return root, parts
    return None


# ------------------------------------------------------------------------------------------------------------------- view
class ViewTarget:
    """the account's own `frostline view` on loopback (--view URL --view-token-file F); its token is read on every request"""
    def __init__(self, url, token_file):
        u = urlsplit(url)
        if u.scheme != 'http' or u.hostname not in ('127.0.0.1', '::1'):
            raise SystemExit('--view must be the loopback URL (127.0.0.1 or ::1) of this account\'s frostline view')
        self.host, self.port, self.token_file = u.hostname, u.port or 80, token_file

    def token(self):
        try:
            return Path(self.token_file).read_text().strip()
        except OSError:
            return ''


VIEW = None
HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'te', 'trailer', 'transfer-encoding', 'upgrade',
       'authorization', 'cookie', 'host', 'set-cookie', 'content-length', 'origin', 'referer'}
_DEV = r'[0-9A-Za-z][0-9A-Za-z-]{0,39}'
VIEW_ROUTES = [   # (method, path pattern, kind) the whole-viewer proxy passes; anything else is 404
    ('GET', r'/', 'page'), ('GET', r'/v1/host', 'read'), ('GET', r'/v1/devices', 'read'), ('GET', r'/v1/ops/[0-9A-Za-z-]{1,64}', 'read'),
    ('POST', r'/v1/devices/%s/open' % _DEV, 'open'), ('POST', r'/v1/devices/%s/attach' % _DEV, 'act'),
    ('POST', r'/v1/devices/%s/close' % _DEV, 'act'), ('GET', r'/v1/devices/%s/screenshot\.png' % _DEV, 'read'),
    ('GET', r'/v1/devices/%s/stream\.(avcc|mjpeg)' % _DEV, 'read'), ('GET', r'/v1/devices/%s/input' % _DEV, 'ws'),
]
DEVICE_ROUTE = re.compile(r'/v1/devices/(%s)/(stream\.avcc|stream\.mjpeg|screenshot\.png|input)' % _DEV)


# ------------------------------------------------------------------------------------------------------------- the server
_HEALTH = {}


def health_info():
    if time.time() - _HEALTH.get('t', 0) > 60:
        try:
            r = subprocess.run(['frostline', '--version', '--json'], capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
            v = json.loads(r.stdout.decode().strip().splitlines()[-1])
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            v = {}
        _HEALTH.update(t=time.time(), v=v)
    return _HEALTH.get('v') or {}


class H(BaseHTTPRequestHandler):
    """one request per connection (no keep-alive: an unread body can never become the next request); strict Content-Length;
    one audit line per request, refusals and exceptions included"""
    protocol_version = 'HTTP/1.1'
    timeout = 30   # header and body reads; a long CLI call does not read the socket, and websockets clear it

    def log_message(self, *a):
        pass

    def setup(self):
        super().setup()
        with PREAUTH_LOCK:
            PREAUTH[id(self)] = self.connection
            while len(PREAUTH) > PREAUTH_MAX:
                _, old = PREAUTH.popitem(last=False)
                try:
                    old.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        # review 2 N5: the request line and headers must all arrive within HEADER_S (a per-read timeout let one byte per
        # 29 s hold a slot for ever)
        self._hdr_timer = threading.Timer(HEADER_S, self._header_deadline)
        self._hdr_timer.daemon = True
        self._hdr_timer.start()

    def _header_deadline(self):
        audit(None, 'header-timeout', None, 408, HEADER_S * 1000)
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def finish(self):
        self._hdr_timer.cancel()
        with PREAUTH_LOCK:
            PREAUTH.pop(id(self), None)
        super().finish()

    def send_error(self, code, message=None, explain=None):
        """http.server's own refusals (a request line too long, bad headers) happen before a do_ method: audit them too"""
        if not getattr(self, '_in_run', False):
            audit(None, 'http-error', None, code, 0)
        self.close_connection = True
        super().send_error(code, message, explain)

    # -- plumbing
    def send_response(self, code, message=None):
        self._status = code
        super().send_response(code, message)
        self.send_header('Connection', 'close')
        self.close_connection = True

    def send_json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b)))
        self.end_headers(); self.wfile.write(b)

    def body_length(self, cap):
        """the request body length: none or one plain decimal Content-Length (no Transfer-Encoding) up to CAP"""
        if self.headers.get_all('transfer-encoding'):
            raise Refused(501, 'usage', 'Transfer-Encoding is not supported: send Content-Length')
        cl = self.headers.get_all('content-length') or []
        if len(cl) > 1:
            raise Refused(400, 'usage', 'one Content-Length')
        if not cl:
            return 0
        if not re.fullmatch(r'\d{1,12}', cl[0].strip()):
            raise Refused(400, 'usage', 'Content-Length is a non-negative number')
        n = int(cl[0])
        if n > cap:
            raise Refused(413, 'usage', 'at most %d bytes' % cap)
        return n

    def token(self):
        a = self.headers.get('authorization') or ''
        rec = token_lookup(a[7:].strip()) if a.lower().startswith('bearer ') else None
        return rec if rec and rec.get('surface') != 'agent-device' else None

    def _run(self, method):
        self._in_run = True
        self._hdr_timer.cancel()
        with PREAUTH_LOCK:
            PREAUTH.pop(id(self), None)   # the headers are in
        self._status, self._rec, self._verb, self._dev, t0 = None, None, '%s %s' % (method, urlsplit(self.path).path[:120]), None, time.time()
        try:
            self.dispatch(method)
        except Refused as e:
            if self._status is None:
                self.send_json(e.status, {'ok': False, 'error': e.error, 'message': e.message})
        except Exception as e:   # noqa: BLE001
            sys.stderr.write('frostline-serve: %s %s: %r\n' % (method, self._verb, e))
            if self._status is None:
                try:
                    self.send_json(500, {'ok': False, 'error': 'internal'})
                except OSError:
                    pass
            else:
                self.close_connection = True
        finally:
            audit(self._rec, self._verb, self._dev, self._status, (time.time() - t0) * 1000)

    def do_GET(self):
        self._run('GET')

    def do_POST(self):
        self._run('POST')

    def do_DELETE(self):
        self._run('DELETE')

    def do_PUT(self):
        self._run('PUT')

    # -- routes
    def dispatch(self, method):
        u = urlsplit(self.path)
        n = self.body_length(MAX_UPLOAD if u.path in ('/v1/upload', '/v1/sync') else MAX_JSON)
        if method in ('GET', 'DELETE') and n:
            raise Refused(400, 'usage', 'no body on %s' % method)
        rec = self.token()
        self._rec = rec
        if u.path == '/v1/health' and method == 'GET':
            self._verb = 'health'
            out = {'ok': True, 'service': 'frostline-serve'}
            if rec:
                v = health_info()
                out.update(version=VERSION, release=v.get('release'), format=v.get('format'), spool=str(area(rec)),
                           user=os.environ.get('USER'))
            return self.send_json(200, out)
        if not rec:
            raise Refused(401, 'unauthorized', 'a valid bearer token')
        with self.slot(rec):
            return self.route(method, u, rec, n)

    def slot(self, rec):
        """an authenticated request's slot: MAX_AUTHED in all and MAX_PER_TOKEN per token (503/429 at once, never a silent
        close), and its socket registered so that revoking the token cuts it (review 2 N4: a video stream outlived revoke)"""
        h = self

        class Slot:
            def __enter__(self_):
                if not AUTHED.acquire(blocking=False):
                    raise Refused(503, 'busy', 'the endpoint is busy: try again')
                r = res(rec['hash'])
                with RES_LOCK:
                    if r.setdefault('requests', 0) >= MAX_PER_TOKEN:
                        AUTHED.release()
                        raise Refused(429, 'busy', 'at most %d requests at once per token' % MAX_PER_TOKEN)
                    r['requests'] += 1
                    r['socks'].add(h.connection)
                return self_

            def __exit__(self_, *a):
                r = res(rec['hash'])
                with RES_LOCK:
                    r['requests'] = r.get('requests', 1) - 1
                    r['socks'].discard(h.connection)
                AUTHED.release()
        return Slot()

    def route(self, method, u, rec, n):
        if self.view_route(rec, method, u):
            return
        if u.path == '/mcp':
            self._verb = 'mcp'
            if method == 'POST':
                return self.mcp_post(rec, n)
            if method == 'DELETE':
                return self.mcp_delete(rec)
            self.send_response(405); self.send_header('Allow', 'POST, DELETE'); self.send_header('Content-Length', '0'); self.end_headers()
            return
        if u.path == '/v1/files' and method == 'GET':
            return self.files(rec, (parse_qs(u.query).get('path') or [''])[0])
        if u.path == '/v1/files' and method == 'DELETE':
            return self.delete_upload(rec, (parse_qs(u.query).get('path') or [''])[0])
        if u.path == '/v1/upload' and method == 'POST':
            return self.upload(rec, (parse_qs(u.query).get('name') or [''])[0], n)
        if u.path == '/v1/sync' and method == 'POST':
            q = parse_qs(u.query)
            return self.sync(rec, (q.get('tree') or [''])[0], (q.get('base') or [''])[0], n)
        if u.path == '/v1/cli' and method == 'POST':
            return self.cli(rec, n)
        raise Refused(404, 'no-route', 'no such route')

    def delete_upload(self, rec, p):
        """Delete one regular file the token uploaded under SPOOL/<token>/up/, without following symlinks."""
        self._verb = 'files-delete'
        if not p:
            raise Refused(400, 'usage', 'path=')
        full = check_path(p, rec, (), out=True)
        root = area(rec) / 'up'
        base = next((r for r in (str(root), os.path.realpath(root)) if full.startswith(r + '/')), None)
        if base is None:
            raise Refused(403, 'path', 'only uploaded files in your area may be deleted')
        parts = os.path.relpath(full, base).split('/')
        if any(x in ('', '.', '..') for x in parts):
            raise Refused(403, 'path', 'a plain path in your upload area')
        try:
            rfd = os.open(str(root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            raise Refused(404, 'not-found', 'no such file')
        try:
            try:
                dfd = _open_dir(rfd, parts[:-1], False) if len(parts) > 1 else os.dup(rfd)
            except OSError:
                raise Refused(404, 'not-found', 'no such file')
            try:
                st = os.lstat(parts[-1], dir_fd=dfd)
                if not stat.S_ISREG(st.st_mode):
                    raise Refused(403, 'path', 'not a regular file')
                os.unlink(parts[-1], dir_fd=dfd)
            except FileNotFoundError:
                raise Refused(404, 'not-found', 'no such file')
            finally:
                os.close(dfd)
            if len(parts) == 2:   # reclaim the empty per-upload 0700 directory
                try:
                    os.rmdir(parts[0], dir_fd=rfd)
                except OSError:
                    pass
        finally:
            os.close(rfd)
        return self.send_json(200, {'ok': True})

    def files(self, rec, p):
        """a file, or a folder as a tar of its regular files, from the token's area or its own MCP recordings; every step by
        fd from that root with O_NOFOLLOW (review 2 N14), FIFOs and devices never opened"""
        self._verb = 'files'
        if not p:
            raise Refused(400, 'usage', 'path=')
        hit = mcp_out_path(p, rec)
        if hit:
            root, parts = hit
        else:
            full = check_path(p, rec, (), out=True)
            root = area(rec)
            base = next((r for r in (str(root), os.path.realpath(root)) if full == r or full.startswith(r + '/')), None)
            if base is None:
                raise Refused(403, 'path', 'a path in your area')
            rel = os.path.relpath(full, base)
            parts = [] if rel == '.' else rel.split('/')
        if any(x in ('', '.', '..') for x in parts):
            raise Refused(403, 'path', 'a plain path in your area')
        try:
            rfd = os.open(str(root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            raise Refused(404, 'not-found', 'no such file')
        try:
            try:
                dfd = _open_dir(rfd, parts[:-1], False) if parts else os.dup(rfd)
            except OSError:
                raise Refused(404, 'not-found', 'no such file (or a link on the way)')
            try:
                if parts:
                    try:
                        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
                    except OSError:
                        raise Refused(404, 'not-found', 'no such file (or a link)')
                else:
                    fd = os.dup(dfd)
                st = os.fstat(fd)
                if stat.S_ISDIR(st.st_mode):
                    return self.send_tree(fd)
                try:
                    if not stat.S_ISREG(st.st_mode):
                        raise Refused(403, 'path', 'only regular files and folders')
                    self.send_response(200); self.send_header('Content-Type', 'application/octet-stream')
                    self.send_header('Content-Length', str(st.st_size)); self.end_headers()
                    left = st.st_size
                    while left > 0:
                        b = os.read(fd, min(left, 1 << 20))
                        if not b:
                            break
                        self.wfile.write(b); left -= len(b)
                finally:
                    os.close(fd)
            finally:
                os.close(dfd)
        finally:
            os.close(rfd)

    def send_tree(self, top_fd):
        """a folder (fd, closed here) as a streamed tar of its regular files, walked by fd, at most MAX_UPLOAD bytes"""
        self.send_response(200); self.send_header('Content-Type', 'application/x-tar'); self.end_headers()
        budget = [MAX_UPLOAD]

        class W:
            def write(_, b):
                budget[0] -= len(b)
                if budget[0] < 0:
                    raise OSError('folder larger than %d bytes' % MAX_UPLOAD)
                self.wfile.write(b)

        def walk(dfd, rel, tf, depth):
            if depth > 32:
                return
            for e in sorted(os.listdir(dfd)):
                try:
                    st = os.stat(e, dir_fd=dfd, follow_symlinks=False)
                except OSError:
                    continue
                r = (rel + '/' + e) if rel else e
                if stat.S_ISDIR(st.st_mode):
                    sub = os.open(e, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
                    try:
                        walk(sub, r, tf, depth + 1)
                    finally:
                        os.close(sub)
                elif stat.S_ISREG(st.st_mode):
                    try:
                        fd = os.open(e, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
                    except OSError:
                        continue
                    with os.fdopen(fd, 'rb') as fo:
                        fst = os.fstat(fo.fileno())
                        if not stat.S_ISREG(fst.st_mode):
                            continue
                        ti = tarfile.TarInfo(r)
                        ti.size, ti.mode, ti.mtime = fst.st_size, 0o644, int(fst.st_mtime)
                        tf.addfile(ti, fo)
        try:
            with tarfile.open(fileobj=W(), mode='w|') as tf:
                walk(top_fd, '', tf, 0)
        finally:
            os.close(top_fd)

    def upload(self, rec, name, n):
        self._verb = 'upload'
        _maybe_sweep_uploads()
        if not NAME.fullmatch(name):
            raise Refused(400, 'usage', 'name=FILE (a plain name)')
        if not ({'install', 'admin'} & scopes_of(rec)):
            raise Refused(403, 'scope', 'uploads need install or admin')
        # review 3 T3: the quota is reserved as the bytes arrive (a declared 2 GiB trickled at one byte per 27 s held it all),
        # and the body has a deadline (60 s + 256 KiB/s)
        deadline = time.time() + UPLOAD_BASE_S + n / UPLOAD_RATE
        d = area(rec) / 'up'
        d.mkdir(mode=0o700, exist_ok=True)
        d = d / secrets.token_hex(8)
        d.mkdir(mode=0o700)
        left = n
        try:
            with room(rec, INODE_COST * 2, upfront=False) as rm:
                got = 0
                fd = os.open(d / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, 'wb') as f:
                    while left:
                        if time.time() > deadline:
                            raise Refused(408, 'timeout', 'the upload was too slow')
                        b = self.rfile.read1(min(left, 1 << 20))   # one receive: the deadline is checked between them
                        if not b:
                            break
                        got += len(b)
                        if got > rm.n - INODE_COST * 2:   # reserve in 1 MiB steps (review 4 F3)
                            rm.more(max(1 << 20, got - (rm.n - INODE_COST * 2)))
                        f.write(b); left -= len(b)
            if left:
                raise Refused(400, 'usage', 'the body ended early')
        except BaseException:
            shutil.rmtree(d, ignore_errors=True)
            raise
        return self.send_json(200, {'ok': True, 'path': str(d / name), 'bytes': n})

    def sync(self, rec, tree, base, n):
        self._verb = 'sync'
        if not NAME.fullmatch(tree):
            raise Refused(400, 'usage', 'tree=NAME (a plain name)')
        if not is_admin(rec):
            raise Refused(403, 'scope', 'source sync and flb are admin: a build runs the project\'s code as this account')
        try:
            with room(rec, n):
                code, body = sync_tree(rec, tree, base, _Limited(self.rfile, n), n)
        except (tarfile.TarError, OSError, ValueError) as e:
            code, body = 400, {'ok': False, 'error': 'sync', 'message': '%s: %s' % (type(e).__name__, str(e)[:200])}
        return self.send_json(code, body)

    def cli(self, rec, n):
        try:
            req = json.loads(self.rfile.read(n) or b'{}')
        except ValueError:
            raise Refused(400, 'usage', 'a JSON object')
        if not isinstance(req, dict) or not isinstance(req.get('argv'), list):
            raise Refused(400, 'usage', '{argv: [verb, ...]}')
        argv = [str(x) for x in req['argv']]
        self._verb = (argv[0] if argv else '')[:40]
        device = device_for(rec, req.get('device'))
        self._dev = device
        if argv and argv[0] == 'flb' and not is_admin(rec):
            raise Refused(403, 'scope', 'flb is admin: a build runs the project\'s code as this account')
        argv = default_outputs(rec, checked_argv(rec, argv, BUILT.get(rec['hash'], ())))
        want = list_limit(rec, argv)
        argv, _ = own_runs(rec, device, argv, area(rec))   # runs of the call's own device only (refused before anything runs)
        reserve = output_reserve(rec, argv)   # (may add --max-mb to a record)
        timeout = req.get('timeout')
        if timeout is None:
            timeout = 1800
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
            raise Refused(400, 'usage', 'timeout is a positive number of seconds')
        stdin = None
        if req.get('stdin_b64') is not None:
            try:
                stdin = base64.b64decode(req['stdin_b64'], validate=True)
            except (ValueError, TypeError):
                raise Refused(400, 'usage', 'stdin_b64 is base64')
        if argv[0] == 'flb':
            cmd = ['flb'] + argv[1:]
        else:
            cmd = ['frostline'] + (['--device', device] if device else []) + argv
        t0 = time.time()
        (area(rec) / 'out').mkdir(mode=0o700, exist_ok=True)
        audit(rec, self._verb, device, None, 0, phase='start')   # review 2 N8: a long call leaves a line before it ends
        if argv[0] == 'add' and not is_admin(rec):
            add_allowed(rec, argv)
        with room(rec, reserve + source_bytes(rec, argv), floor=needs_floor(argv)):
            rc, out, err = run_cli(rec, cmd, stdin, min(float(timeout), 4 * 3600), area(rec))
        if argv[0] in ('add', 'remove') and not is_admin(rec):
            note_app(rec, argv, rc == 0)
        out = filter_output(rec, argv, device, out, want)   # review 2 N12 (devices); ps and run list the same way
        if argv[0] == 'flb' and rc == 0:
            note_built(rec['hash'], out)
        return self.send_json(200, {'ok': rc == 0, 'rc': rc, 'stdout_b64': base64.b64encode(out).decode(),
                                    'stderr': err.decode(errors='replace')[-20000:], 'ms': round((time.time() - t0) * 1000)})

    # -- MCP
    def mcp_post(self, rec, n):
        try:
            msg = json.loads(self.rfile.read(n) or b'{}')
        except ValueError:
            return self.send_json(400, {'jsonrpc': '2.0', 'error': {'code': -32700, 'message': 'parse error'}})
        if not isinstance(msg, dict):
            return self.send_json(400, {'jsonrpc': '2.0', 'error': {'code': -32600, 'message': 'one JSON-RPC message per request'}})
        method = str(msg.get('method') or '')
        self._verb = 'mcp:' + method[:60]
        sid = self.headers.get('mcp-session-id')
        with MCP_LOCK:
            sess = MCP_SESSIONS.get(sid) if sid else None
        if sid and (sess is None or not hmac.compare_digest(sess.token_hash, rec['hash'])):
            return self.send_json(404, {'jsonrpc': '2.0', 'id': msg.get('id'), 'error': {'code': -32001, 'message': 'no such session'}})
        if method in MCP_NOTIFICATIONS and 'id' not in msg:
            if sess is None:
                return self.send_json(400, {'jsonrpc': '2.0', 'error': {'code': -32600, 'message': 'initialize first'}})
            sess.send(msg, wait=False)
            self.send_response(202); self.send_header('Mcp-Session-Id', sid); self.send_header('Content-Length', '0'); self.end_headers()
            return
        if method not in MCP_METHODS or 'id' not in msg or msg.get('id') is None:
            # review C1: a tools/call without an id was forwarded as a notification, past every check
            return self.send_json(400, {'jsonrpc': '2.0', 'id': msg.get('id'), 'error': {
                'code': -32600, 'message': 'requests need an id; methods: %s' % ', '.join(sorted(MCP_METHODS))}})
        if sess is None:
            if method != 'initialize':
                return self.send_json(400, {'jsonrpc': '2.0', 'id': msg.get('id'), 'error': {'code': -32600, 'message': 'initialize first'}})
            with MCP_LOCK:
                if sum(1 for s in MCP_SESSIONS.values() if s.token_hash == rec['hash']) >= MAX_SESSIONS:
                    raise Refused(429, 'busy', 'at most %d MCP sessions per token' % MAX_SESSIONS)
                sess = McpSession(rec, rec['hash'])
                sid = secrets.token_urlsafe(24)
                MCP_SESSIONS[sid] = sess
        tool, margv = None, None
        if method == 'tools/call':
            try:
                _a = (msg.get('params') or {}).get('arguments') if isinstance(msg.get('params'), dict) else None
                want = _a.get('limit') if isinstance(_a, dict) else None   # run_list: the caller's limit (mcp_check raises it)
                tool, dev, margv = mcp_check(sess, msg)
                self._verb, self._dev = 'mcp:' + tool[:60], dev
                audit(rec, self._verb, dev, None, 0, phase='start')
            except Refused as e:
                self._verb = 'mcp:' + str((msg.get('params') or {}).get('name') if isinstance(msg.get('params'), dict) else '')[:60]
                return self.mcp_answer(sid, {'jsonrpc': '2.0', 'id': msg.get('id'), 'result': {
                    'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': e.error, 'message': e.message,
                                                                 'next': {'tool': 'help', 'arguments': {}}})}],
                    'isError': True}}, refused=True)
        reserve = (output_reserve(rec, margv) + source_bytes(rec, margv)) if margv else 0
        try:
            if margv and margv[0] == 'add' and not is_admin(rec):
                add_allowed(rec, margv)
            with room(rec, reserve, floor=needs_floor(margv)):   # review 3 T2 / review 4 F1
                ans = sess.send(msg)
        except Refused as e:   # an MCP client reads it as a tool error
            return self.mcp_answer(sid, {'jsonrpc': '2.0', 'id': msg.get('id'), 'result': {
                'content': [{'type': 'text', 'text': json.dumps({'ok': False, 'error': e.error, 'message': e.message,
                                                                 'next': {'tool': 'help', 'arguments': {}}})}],
                'isError': True}}, refused=True)
        if margv and margv[0] in ('add', 'remove') and not is_admin(rec):
            note_app(rec, margv, not (ans.get('result') or {}).get('isError'))
        if margv and margv[0] in ('devices', 'ps', 'run') and not is_admin(rec):   # review 2 N12; ps and run list the same way
            want = max(1, min(200, int(want))) if isinstance(want, (int, float)) and not isinstance(want, bool) and \
                math.isfinite(want) else 20
            try:
                for c in ans['result']['content']:
                    if c.get('type') == 'text':
                        c['text'] = filter_output(rec, margv, dev, c['text'].encode(), want).decode()
            except (KeyError, TypeError, AttributeError):
                ans = {'jsonrpc': '2.0', 'id': msg.get('id'), 'error': {'code': -32603, 'message': 'answer not readable'}}
        return self.mcp_answer(sid, ans)

    def mcp_answer(self, sid, ans, refused=False):
        b = json.dumps(ans).encode()
        self.send_response(200)   # MCP clients read a refusal as a tool error (isError), not an HTTP failure
        self.send_header('Content-Type', 'application/json'); self.send_header('Mcp-Session-Id', sid)
        self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
        if refused:
            self._status = 403   # the audit line says refused

    def mcp_delete(self, rec):
        sid = self.headers.get('mcp-session-id')
        with MCP_LOCK:
            sess = MCP_SESSIONS.get(sid)
            if sess and hmac.compare_digest(sess.token_hash, rec['hash']):
                MCP_SESSIONS.pop(sid).close()
                return self.send_json(200, {'ok': True})
        raise Refused(404, 'no-session', 'no such session')

    # -- view
    def view_route(self, rec, method, u):
        """True when the request was a view request (answered here)"""
        m = DEVICE_ROUTE.fullmatch(u.path)
        if not (u.path.startswith('/v1/view/') or u.path == '/v1/view' or m):
            return False
        self._verb = 'view ' + u.path[:120]
        if VIEW is None:
            raise Refused(501, 'no-view', 'start serve with --view URL --view-token-file F')
        if self.headers.get('origin') is not None:
            # review H6: a browser request (it always carries Origin on POST and websockets); browsers come through the client's
            # forwarder, which checks Host, Origin and its own login cookie, then drops Origin
            raise Refused(403, 'origin', 'browser requests go through `frostline view` on your machine')
        if not ({'drive', 'admin'} & scopes_of(rec)):
            raise Refused(403, 'scope', 'the viewer needs drive')
        if m:
            dev = device_for(rec, m.group(1))
            self._dev = dev
            if method != 'GET':
                raise Refused(405, 'usage', 'GET only')
            return self.view_proxy(method, '/v1/devices/%s/%s' % (quote(dev), m.group(2)), rec,
                                   'ws' if m.group(2) == 'input' else 'read') or True
        if rec.get('devices') and not is_admin(rec):
            raise Refused(403, 'scope', 'the whole viewer needs a drive token for every device (this one is pinned): use '
                                        '/v1/devices/DEV/stream.avcc and /input')
        rest = u.path[len('/v1/view'):] or '/'
        kind = next((k for meth, pat, k in VIEW_ROUTES if meth == method and re.fullmatch(pat, rest)), None)
        if kind is None:
            raise Refused(404, 'no-route', 'not a viewer route this endpoint passes')
        if kind == 'ws' and (self.headers.get('upgrade') or '').lower() != 'websocket':
            raise Refused(400, 'usage', 'websocket expected')
        self.view_proxy(method, rest + (('?' + u.query) if u.query else ''), rec, kind)
        return True

    def view_proxy(self, method, vpath, rec, kind='read'):
        if (self.headers.get('upgrade') or '').lower() == 'websocket' or self.headers.get('upgrade'):
            if kind != 'ws':   # review 2 N11: a tunnel only for the input route
                raise Refused(400, 'usage', 'Upgrade only on the input route')
            return self.view_ws(vpath, rec)
        if kind == 'ws':
            raise Refused(400, 'usage', 'websocket expected')
        n = self.body_length(MAX_JSON)
        body = self.rfile.read(n) if n else None
        if kind == 'open' and body:
            try:
                b = json.loads(body)
            except ValueError:
                raise Refused(400, 'usage', 'a JSON body')
            if not isinstance(b, dict) or ('app' in b and (not isinstance(b['app'], str) or not APPNAME.fullmatch(b['app']))):
                # review M4: the viewer's open takes an app path too; through serve only an added app's name
                raise Refused(403, 'path', 'open takes an added app name here, not a path')
        h = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        h.update({'Authorization': 'Bearer ' + VIEW.token(), 'Host': '%s:%d' % (VIEW.host, VIEW.port)})
        c = http.client.HTTPConnection(VIEW.host, VIEW.port, timeout=60)
        try:
            c.request(method, vpath, body=body, headers=h)
            r = c.getresponse()
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            if r.getheader('Content-Length') is not None:
                self.send_header('Content-Length', r.getheader('Content-Length'))
            self.end_headers()
            while True:   # streams (AVCC, MJPEG) pass through as they come
                b = r.read1(65536) if hasattr(r, 'read1') else r.read(65536)
                if not b:
                    break
                self.wfile.write(b); self.wfile.flush()
        except OSError:
            self.close_connection = True
        finally:
            c.close()

    def view_ws(self, vpath, rec):
        up = socket.create_connection((VIEW.host, VIEW.port), timeout=30)
        lines = ['GET %s HTTP/1.1' % vpath, 'Host: %s:%d' % (VIEW.host, VIEW.port), 'Authorization: Bearer ' + VIEW.token(),
                 'Upgrade: websocket', 'Connection: Upgrade']
        for k in ('Sec-WebSocket-Key', 'Sec-WebSocket-Version', 'Sec-WebSocket-Protocol', 'Sec-WebSocket-Extensions'):
            v = self.headers.get(k)
            if v:
                lines.append('%s: %s' % (k, v.replace('\r', '').replace('\n', '')))
        up.sendall(('\r\n'.join(lines) + '\r\n\r\n').encode())
        head = b''
        while b'\r\n\r\n' not in head and len(head) < 16384:   # the viewer's answer first: tunnel only after its 101
            b = up.recv(1)
            if not b:
                break
            head += b
        first = head.split(b'\r\n', 1)[0]
        self.close_connection = True
        if b' 101 ' not in first + b' ':
            up.close()
            raise Refused(502, 'view', 'the viewer did not switch protocols: %s' % first.decode(errors='replace')[:80])
        self._status = 101
        self.connection.sendall(head)
        self.wfile.flush()
        client = self.connection
        up.settimeout(None); client.settimeout(None)
        r = res(rec['hash'])
        with RES_LOCK:
            r['socks'].update((up, client))

        def pump(a, b):
            try:
                while True:
                    d = a.recv(65536)
                    if not d:
                        break
                    b.sendall(d)
            except OSError:
                pass
            finally:
                for s in (a, b):
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
        th = threading.Thread(target=pump, args=(up, client), daemon=True)
        th.start()
        pump(client, up)
        th.join(5)
        with RES_LOCK:
            r['socks'].difference_update((up, client))


class ConnectionLimit:
    daemon_threads = True
    slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):   # review M3/2 N5: bounded threads, and an answer rather than a silent close
            audit(None, 'over-capacity', None, 503, 0)
            try:
                request.settimeout(1)
                request.sendall(b'HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
                request.close()
            except OSError:
                pass
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Server(ConnectionLimit, ThreadingHTTPServer):
    pass


class AgentDeviceServer(ConnectionLimit, ThreadingUnixStreamServer):
    journal_lock = threading.Lock()

    def verify_request(self, request, client_address):
        import struct
        try:
            credentials = request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('iII'))
            _, uid, _ = struct.unpack('iII', credentials)
            return uid == self.member[0]
        except OSError:
            return False


def agent_device_member():
    import pwd
    uid = os.getuid()
    name = pwd.getpwuid(uid).pw_name
    if uid == 0 or os.geteuid() != uid or name == 'frostline' or USERS.is_admin(name) or not USERS.in_group(name, USERS.USERS_GROUP):
        raise SystemExit('--agent-device must run under an ordinary frostline-users member account')
    return uid, name


def agent_device_pin(member, device):
    return device in USERS.own_devices(member) and not (set(USERS.reserved_by(device)) - {member})


class AgentDeviceHandler(H):
    @property
    def adapter(self):
        return self.server.adapter

    def send_error(self, code, message=None, explain=None):
        # The HTTP parser's message can contain the original request line.
        if code == 414:
            message = f'Request target limit is {self.adapter.REQUEST_TARGET_BYTES} bytes'
        else:
            message = None
        super().send_error(code, message)

    def _run(self, method):
        self._in_run = True
        self._hdr_timer.cancel()
        self._status = None
        self.member_token = self.device = self.request_id = self.session_name = None
        self.verb = 'http'
        start = time.monotonic()
        failure = None
        try:
            try:
                data = self.agent_route(method, self.server.endpoint)
            except self.adapter.Failure as err:
                failure = err
            except Refused as err:
                failure = self.adapter.Failure(err.status, err.error.upper(), err.message)
            except OSError:
                failure = self.adapter.Failure(499, 'CANCELLED', 'Client disconnected')
            except Exception:  # noqa: BLE001
                sys.stderr.write('frostline-serve: internal agent-device error\n')
                failure = self.adapter.Failure(500, 'INTERNAL_ERROR', 'Internal agent-device error')
            if self.member_token and (not failure or failure.status != 429):
                try:
                    self.journal(failure.status if failure else 200)
                except OSError:
                    failure = self.adapter.Failure(503, 'JOURNAL_FAILED', 'Could not write the usage journal. Check device state before retrying.')
            if failure:
                self.rpc_error(failure)
            else:
                self.send_json(200, data)
        except OSError:
            pass
        finally:
            audit(self.member_token, self.verb, self.device, self._status, (time.monotonic() - start) * 1000,
                  surface='agent-device', session=self.session_name)

    def rpc_error(self, err):
        if self._status is not None:
            return
        obj = json.dumps({'jsonrpc': '2.0', 'id': self.request_id, 'error': err.wire()}).encode()
        try:
            self.send_response(err.status)
            if err.reason == 'instance_mismatch':
                self.send_header('x-agent-device-instance-mismatch', 'true')
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(obj)))
            self.end_headers()
            self.wfile.write(obj)
        except OSError:
            pass

    def authenticate(self):
        auth = self.headers.get('Authorization', '')
        presented = [auth[7:].strip() if auth.lower().startswith('bearer ') else None,
                     self.headers.get('X-Agent-Device-Token')]
        tokens = [t for t in presented if t is not None]
        denied = self.adapter.Failure(401, 'UNAUTHORIZED', 'A valid member and device token header is required')
        if not tokens or not all(AGENT_TOKEN.fullmatch(t) for t in tokens):
            raise denied
        if not all(hmac.compare_digest(tokens[0], other) for other in tokens):
            raise denied
        rec = token_lookup(tokens[0])
        uid, member = self.server.member
        devices = rec.get('devices') if rec else None
        if (not agent_record_valid(rec) or rec.get('uid') != uid or not isinstance(devices, list)
                or len(devices) != 1 or not agent_device_pin(member, devices[0])):
            raise denied
        self.member_token, self.device = rec, devices[0]
        return rec

    def read_request(self):
        size = self.body_length(self.adapter.BODY_BYTES)
        timer = threading.Timer(10, self._header_deadline)
        timer.daemon = True
        timer.start()
        try:
            body = self.rfile.read(size)
        finally:
            timer.cancel()
        if len(body) != size:
            raise self.adapter.Failure(400, 'INVALID_REQUEST', 'Incomplete request body')
        try:
            request = json.loads(body)
        except (ValueError, RecursionError):
            raise self.adapter.Failure(400, 'PARSE_ERROR', 'Invalid JSON body') from None
        if not isinstance(request, dict) or request.get('jsonrpc') != '2.0' or not isinstance(request.get('params'), dict):
            raise self.adapter.Failure(400, 'INVALID_REQUEST', 'Expected one JSON-RPC 2.0 request with object params')
        params = request['params']
        params_token = params.pop('token', None)
        # Only the credential fields may carry a token. In particular never reflect one in an id or pass it to argv.
        if AGENT_TOKEN_PREFIX in json.dumps(request):
            raise self.adapter.invalid('Credentials belong in the authentication fields')
        ident = request.get('id')
        if not (type(ident) is int and abs(ident) <= 2**53 - 1 or isinstance(ident, str) and len(ident) <= 128):
            raise self.adapter.Failure(400, 'INVALID_REQUEST', 'Expected a request id of at most 128 characters')
        self.request_id = ident
        return request, params, params_token

    def agent_route(self, method, endpoint):
        if len(self.path.encode('latin-1')) > self.adapter.REQUEST_TARGET_BYTES:
            raise self.adapter.Failure(414, 'INVALID_REQUEST', f'Request target limit is {self.adapter.REQUEST_TARGET_BYTES} bytes')
        path = self.path.removeprefix('/agent-device')
        if path == '/health' and method == 'GET':
            self.verb = 'health'
            rec = self.authenticate()
            with self.slot(rec):
                endpoint.rate_limit(rec['hash'])
                if self.body_length(self.adapter.BODY_BYTES):
                    raise self.adapter.invalid('Health takes no request body')
                return endpoint.health()
        if path != '/rpc' or method != 'POST':
            raise self.adapter.Failure(404, 'INVALID_REQUEST', 'No such agent-device route')
        rec = self.authenticate()
        with self.slot(rec):
            endpoint.rate_limit(rec['hash'])
            request, params, token = self.read_request()
            if token is not None and (not isinstance(token, str) or not AGENT_TOKEN.fullmatch(token)
                                      or not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), rec['hash'])):
                raise self.adapter.Failure(401, 'UNAUTHORIZED', 'The body token must match the authenticated header')
            instance = self.headers.get('x-agent-device-instance')
            if instance is not None and instance != endpoint.instance:
                raise self.adapter.Failure(409, 'INSTANCE_MISMATCH', 'Daemon instance changed', 'instance_mismatch')
            if request.get('method') not in ('agent_device.command', 'agent-device.command'):
                raise self.adapter.unsupported()
            if params.get('command') in self.adapter.COMMANDS:
                self.verb = params['command']
            name = params.get('session') or 'default'
            if isinstance(name, str) and self.adapter.SESSION_NAME.fullmatch(name):
                self.session_name = name
            with PREAUTH_LOCK:
                PREAUTH.pop(id(self), None)
            result = endpoint.command(rec['hash'], self.server.member[1], self.device, params, self.agent_cli)
        return {'jsonrpc': '2.0', 'id': self.request_id, 'result': {'ok': True, 'data': result}}

    def journal(self, status):
        # The endpoint has a journal even when a device has no run yet.
        record = {'t': round(time.time(), 3), 'via': 'agent-device', 'device': self.device,
                  'argv': [self.verb], 'result': {'cmd': self.verb, 'status': status, 'ok': status == 200}}
        line = (json.dumps(record) + '\n').encode()
        path = self.server.journal_path
        with self.server.journal_lock:
            with open_agent_journal(path) as journal:
                if os.fstat(journal.fileno()).st_size + len(line) <= AGENT_JOURNAL_MAX:
                    journal.write(line)
                    return
            os.replace(path, path.with_suffix('.jsonl.1'))
            with open_agent_journal(path) as journal:
                journal.write(line)

    def agent_cli(self, args, timeout):
        import select
        watch = select.poll()
        events = select.POLLHUP | select.POLLERR | select.POLLNVAL | getattr(select, 'POLLRDHUP', 0)
        watch.register(self.connection, events)
        if watch.poll(0):
            raise self.adapter.Failure(499, 'CANCELLED', 'Client disconnected')
        argv = [MEMBER_WRAPPER, '--device', self.device, *args, '--json']
        rc, out, _ = run_cli(self.member_token, argv, None, timeout, Path.home(),
                             connected=lambda: not watch.poll(0), env=agent_wrapper_env())
        if rc == 124:
            raise self.adapter.Failure(504, 'TIMEOUT', 'The Frostline call reached its deadline')
        try:
            _, data = _last_json(out)
        except (ValueError, IndexError):
            data = {}
        if not isinstance(data, dict) or rc or not data.get('ok', False):
            code = data.get('error') if isinstance(data, dict) else None
            if code == 'permission':
                raise self.adapter.Failure(403, 'PERMISSION_DENIED', 'The member cannot access the pinned device')
            raise self.adapter.Failure(409, 'COMMAND_FAILED', 'The Frostline command failed on the pinned device')
        return data


@contextmanager
def open_agent_journal(path):
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, 'ab') as journal:
        info = os.fstat(journal.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise OSError('usage journal must be a private regular file')
        yield journal


def agent_wrapper_env():
    return {k: v for k, v in os.environ.items()
            if k not in ('FROSTLINE_HOME', 'FROSTLINE_SERVICE_USER') and not k.startswith('PYTHON')}


def require_private_device_reads():
    try:
        result = subprocess.run([MEMBER_WRAPPER, '--version', '--json'], stdin=subprocess.DEVNULL,
                                capture_output=True, check=True, timeout=5, env=agent_wrapper_env())
        _, version = _last_json(result.stdout)
        if isinstance(version, dict) and version.get('private_device_reads') is True:
            return version.get('version') or VERSION
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    raise SystemExit('frostline serve --agent-device requires the installed kit with per-member device read rules (PR #897)')


def agent_socket_path(uid):
    import pwd
    home = Path(pwd.getpwuid(uid).pw_dir)
    for directory in (home, *home.parents):
        info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, uid) or info.st_mode & 0o022
                or directory == home and info.st_uid != uid):
            raise OSError('member home and its parents must be trusted directories without group or world write access')
    private = home / '.frostline-agent-device'
    private.mkdir(mode=0o700, exist_ok=True)
    info = private.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or stat.S_IMODE(info.st_mode) != 0o700:
        raise OSError('agent-device socket directory must be owned by the member with mode 0700')
    return private / 'http.sock'


@contextmanager
def agent_socket_lock(path):
    fd = os.open(path.with_name('listener.lock'), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise OSError('agent-device listener lock must be a private regular file')
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def socket_identity(info):
    return info.st_dev, info.st_ino


def bind_agent_socket(path):
    try:
        return AgentDeviceServer(str(path), AgentDeviceHandler)
    except OSError as busy:
        if busy.errno != errno.EADDRINUSE:
            raise
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.25)
            try:
                probe.connect(str(path))
            except ConnectionRefusedError:
                if socket_identity(path.lstat()) != socket_identity(info):
                    raise busy from None
                path.unlink()
            except OSError:
                raise busy from None
            else:
                raise busy
        return AgentDeviceServer(str(path), AgentDeviceHandler)


@contextmanager
def agent_listener(path):
    # Server startup and cleanup share a lock. A second starter cannot race stale socket removal.
    with agent_socket_lock(path):
        old_mask = os.umask(0o177)
        try:
            server = bind_agent_socket(path)
        finally:
            os.umask(old_mask)
        identity = socket_identity(path.lstat())
    with server:
        try:
            yield server
        finally:
            with agent_socket_lock(path):
                try:
                    if socket_identity(path.lstat()) == identity:
                        path.unlink()
                except FileNotFoundError:
                    pass


def serve_agent_device():
    import signal
    import frostline_agent_device as AD

    member = agent_device_member()
    version = require_private_device_reads()
    os.umask(0o077)
    os.close(_lock())
    SPOOL.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(SPOOL, 0o700)
    def stop(signum, frame):
        raise SystemExit(0)

    previous = signal.signal(signal.SIGTERM, stop)
    try:
        path = agent_socket_path(member[0])
        with agent_listener(path) as server:
            server.member = member
            server.adapter = AD
            server.journal_path = path.with_name('agent-calls.jsonl')
            server.endpoint = AD.Endpoint(version)
            threading.Thread(target=revoker, args=(server.endpoint,), daemon=True).start()
            sys.stderr.write(f'frostline-serve agent-device on {path}\n')
            server.serve_forever()
    except OSError as err:
        raise SystemExit(f'frostline serve --agent-device could not use its private socket: {err.strerror or err}') from None
    finally:
        signal.signal(signal.SIGTERM, previous)


def main():
    ap = argparse.ArgumentParser(prog='frostline serve')
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('serve'); s.add_argument('--listen'); s.add_argument('--i-understand-public', action='store_true')
    s.add_argument('--agent-device', action='store_true', help='serve the agent-device protocol on a private Unix socket')
    s.add_argument('--view', help='this account\'s frostline view on loopback (http://127.0.0.1:PORT): /v1/view and device streams')
    s.add_argument('--view-token-file', help='the view token file (re-read on every request)')
    t = sub.add_parser('token'); ts = t.add_subparsers(dest='tcmd', required=True)
    c = ts.add_parser('create', help='drive: the device verbs; install: add/remove apps; admin: everything (flb and source sync '
                                     'included: a build runs project code as this account). An unpinned drive token also gets '
                                     'the whole viewer: every device the account sees, open and stop.')
    c.add_argument('--name', required=True); c.add_argument('--scope', required=True)
    c.add_argument('--device', action='append'); c.add_argument('--ttl')
    c.add_argument('--agent-device', action='store_true', help='issue a token for this member and one device (8h default, 24h max)')
    c.add_argument('--i-know-install-is-experimental', action='store_true',
                   help='allow an install-scope token while review 4 F1-F3 (disk floor, add cap, upload walk) are open')
    ts.add_parser('ls'); r = ts.add_parser('revoke'); r.add_argument('name')
    a = ap.parse_args()
    if a.cmd == 'token':
        fd = _lock()
        try:
            d = _load()
            if a.tcmd == 'create':
                scopes = [x for x in a.scope.split(',') if x]
                if 'build' in scopes:
                    raise SystemExit('token create: there is no build scope any more: a build runs the project\'s own code as this '
                                     'account (it owns the token store), so it needs admin')
                bad = [x for x in scopes if x not in SCOPES]
                if bad or not scopes or not NAME.fullmatch(a.name) or any(r_.get('name') == a.name for r_ in d.values()):
                    raise SystemExit('token create: unknown scope %s, a bad name, or the name exists' % bad)
                if any(not DEVICE.fullmatch(x) for x in (a.device or [])):
                    raise SystemExit('token create: --device takes device names')
                if a.agent_device and scopes != ['drive']:
                    raise SystemExit('agent-device tokens require exactly the drive scope')
                if 'install' in scopes and not a.i_know_install_is_experimental:
                    raise SystemExit('token create: install tokens are experimental (an install token can fill the box disk and '
                                     'slow other tokens until review 4 F1-F3 land): give no outside user one; to make one '
                                     'anyway add --i-know-install-is-experimental')
                if 'admin' in scopes and a.device:
                    raise SystemExit('token create: an admin token is not pinned to devices (review 2 N15): drop --device or admin')
                if (SPOOL / a.name).exists():
                    raise SystemExit('token create: %s still exists (an older token\'s area): remove it first' % (SPOOL / a.name))
                for root in mcp_out_roots():
                    try:
                        if any(e.startswith(token_id({'name': a.name}) + '-') for e in os.listdir(root)):
                            raise SystemExit('token create: an older token named %s left recordings in %s: remove them first' % (a.name, root))
                    except OSError:
                        pass
                ttl = ttl_seconds(a.ttl or ('8h' if a.agent_device else '30d'))
                binding = {}
                if a.agent_device:
                    uid, member = agent_device_member()
                    if len(a.device or []) != 1 or not agent_device_pin(member, a.device[0]):
                        raise SystemExit('agent-device tokens need exactly 1 --device owned by this member')
                    if AGENT_TOKEN_PREFIX in a.name:
                        raise SystemExit('Use a name distinct from a credential')
                    if not 0 < ttl <= AGENT_TTL_MAX:
                        raise SystemExit('agent-device token TTL must be larger than 0 and at most 24h')
                    binding = {'surface': 'agent-device', 'uid': uid}
                tok = (AGENT_TOKEN_PREFIX if a.agent_device else '') + secrets.token_urlsafe(32)
                created = time.time()
                d[hashlib.sha256(tok.encode()).hexdigest()] = {'name': a.name, 'scopes': scopes, 'devices': a.device or None,
                                                               'created': created, 'expires': created + ttl, **binding}
                _save(d)
                print(tok)
                return
            if a.tcmd == 'ls':
                print(json.dumps([{k: v for k, v in r_.items()
                                   if r_.get('surface') != 'agent-device' or k in ('name', 'scopes', 'devices', 'expires')}
                                  for r_ in d.values()], indent=1))
                return
            if a.tcmd == 'revoke':
                d = {k: v for k, v in d.items() if v.get('name') != a.name}
                _save(d)
                # review 2 N9: a later token with the same name must not inherit the area or the recordings
                left = []
                if NAME.fullmatch(a.name):
                    shutil.rmtree(SPOOL / a.name, ignore_errors=True)
                    if (SPOOL / a.name).exists():
                        left.append(str(SPOOL / a.name))
                    for root in mcp_out_roots():
                        try:
                            for e in os.listdir(root):
                                if e.startswith(token_id({'name': a.name}) + '-'):
                                    shutil.rmtree(root / e, ignore_errors=True)
                                    if (root / e).exists():
                                        left.append(str(root / e))   # review 3 L8: say what could not be removed
                        except OSError:
                            pass
                if left:
                    print(json.dumps({'ok': False, 'revoked': a.name, 'left': left,
                                      'next': 'remove these by hand (sudo rm -rf ...) before a new token takes this name'}))
                    return
                print(json.dumps({'ok': True, 'revoked': a.name, 'note': 'a running serve ends its sessions within 5 s'}))
                return
        finally:
            os.close(fd)
    if a.agent_device:
        if a.listen is not None or a.i_understand_public or a.view or a.view_token_file:
            raise SystemExit('--agent-device uses a private Unix socket and accepts no TCP or view options')
        return serve_agent_device()
    host, _, port = (a.listen if a.listen is not None else '127.0.0.1:4800').rpartition(':')
    host = host.strip('[]')
    try:
        socket.inet_pton(socket.AF_INET6 if ':' in host else socket.AF_INET, host)
    except OSError:
        raise SystemExit('--listen takes an IP address and a port (127.0.0.1:4800), not a host name')
    if host not in ('127.0.0.1', '::1') and not a.i_understand_public:
        raise SystemExit('frostline serve: loopback only unless --i-understand-public (put it behind Tailscale, a tunnel or a TLS proxy)')
    if host not in ('127.0.0.1', '::1'):
        sys.stderr.write('frostline serve: WARNING: plain HTTP on %s: tokens travel in clear text unless a TLS proxy or Tailscale '
                         'carries them\n' % host)
    global VIEW
    # the CLI and flb run as children: a 077 umask inherited from the shell made flb's .app folders 700, which the CLI (as the
    # service user) cannot read; secrets here are written with explicit modes
    os.umask(0o022)
    if a.view:
        if not a.view_token_file:
            raise SystemExit('--view needs --view-token-file')
        VIEW = ViewTarget(a.view, a.view_token_file)
    SPOOL.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(SPOOL, 0o700)
    threading.Thread(target=revoker, daemon=True).start()
    Server.address_family = socket.AF_INET6 if ':' in host else socket.AF_INET
    srv = Server((host, int(port)), H)
    sys.stderr.write('frostline-serve %s on http://%s:%s/ (spool %s)\n' % (VERSION, host, port, SPOOL))
    srv.serve_forever()


if __name__ == '__main__':
    main()
