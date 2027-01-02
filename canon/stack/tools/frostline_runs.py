"""What a run was and what it wrote (tooling lane, TOOLING-GAP-AUDIT row 1).

  frostline run show [last|NAME] --json     one object: kit, route, app, how it started, boot stages, cache state, screen
                                            scale, time scale, renderer line, how it ended, the logs it kept
  frostline run list [--limit N]            the runs on this box, newest first
  frostline logs --run last|NAME [--native|--app-stdout|--service S] [--grep RE] [--tail N]

Why: in 7 days agents found the newest run directory by hand 651 times, parsed result.json 460 times, scraped stderr.log
1,997 times and read run records with sudo 1,039 times. The CLI already runs as the service user, so it reads the record
and prints it: the caller needs no sudo and no path.

Everything printed from a log goes through the report's scrubber (frostline_scrub.scrub_bytes): known secret values,
token shapes, key=value secrets and the text of secure fields (frostline-text-cmd after=...) are replaced before a line
leaves this process. Nothing here writes into a run record."""
import errno
import json
import os
import re
import signal
import stat
import sys
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

import frostline_errors as ERR

INTERNAL = ('prewarm-', 'bgcache-', 'prewarm-order-', 'lsprep-', 'kbd-', 'cache-')   # the kit's own launches, not the caller's
LINE_MAX = 2000
SCRUB_MAX = 65536   # a line is scrubbed whole (up to this) and cut to LINE_MAX after: a secret across the cut never shows its start
REDACTED = '<redacted>'
SERVICE_NAME = re.compile(r'[A-Za-z0-9_.+-]{1,120}')
RENDERER_RX = re.compile(rb'(?i)^[^\n]*(?:lavapipe|llvmpipe|vulkan (?:device|driver)|physical device|indium[^\n]{0,40}device)[^\n]*$', re.M)


GUEST_JSON_MAX = 8 << 20   # result.json and other device-rewritable JSON


def _guest_anchor():
    """the state root's two spellings (as configured, resolved): the host-owned folder guest paths are resolved beneath.
    From FROSTLINE_STATE, which frostline_config.resolve() exports in every entry point; () without it."""
    root = os.environ.get('FROSTLINE_STATE')
    if not root:
        return ()
    root = os.path.normpath(root)
    return (root, os.path.realpath(root))


# a launch's own write roots (guest_policy: PATH_BENEATH on each): the guest rewrites anything below one, never its own entry;
# the shallowest one, since a guest can name its own folder dn-<hex8> below a root
RUN_ROOT = re.compile(r'(.*?/(?:launch/r/[^/]+|dn-[0-9a-f]{8}))/')
_ERRNO_WHY = {errno.ELOOP: 'a symbolic link', errno.ENOTDIR: 'below a file that is not a folder', errno.EXDEV: 'outside its folder'}


def _anchor_of(p, anchor) -> str | None:
    """the host-owned folder P is opened beneath: ANCHOR when given, else the state root, else P's own run root; None
    outside all of them"""
    roots = (os.path.normpath(str(anchor)),) if anchor is not None else _guest_anchor()
    base = next((r for r in roots if p.startswith(r.rstrip('/') + '/')), None)
    if base is None and anchor is None and (m := RUN_ROOT.match(p)):
        base = m.group(1)
    return base


def _why_fd(fd, uid, directory=False) -> str | None:
    """None when the open FD is an acceptable guest file (regular, one link) or folder, owned by UID; else why not"""
    try:
        st = os.fstat(fd)
    except OSError:
        return 'unreadable'
    if directory:
        return None if stat.S_ISDIR(st.st_mode) and st.st_uid == uid else \
            'not a folder' if not stat.S_ISDIR(st.st_mode) else 'owned by uid %d' % st.st_uid
    return ('a FIFO' if stat.S_ISFIFO(st.st_mode) else 'a folder' if stat.S_ISDIR(st.st_mode) else
            'not a regular file' if not stat.S_ISREG(st.st_mode) else
            'hard-linked (%d links)' % st.st_nlink if st.st_nlink != 1 else
            'owned by uid %d' % st.st_uid if st.st_uid != uid else None)


def _errno_why(e) -> str:
    return _ERRNO_WHY.get(e.errno, 'unreadable (%s)' % errno.errorcode.get(e.errno or 0, 'error'))


def _open_guest(path, anchor, directory=False):
    """(fd, None) for an acceptable guest file (or folder), (None, None) when it is missing, (None, why) when refused"""
    import frostline_openat as FOA
    p = os.path.normpath(str(path))
    if not (base := _anchor_of(p, anchor)):   # no folder of the host's to open it beneath: a swapped parent would be followed
        return None, _refused(p, 'outside the state root and every run folder')
    parent, name = os.path.split(p)
    try:   # every folder below the anchor without a link (openat2 RESOLVE_BENEATH|NO_SYMLINKS, else one O_NOFOLLOW each)
        afd = os.open(base, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            dfd = FOA.open_beneath(afd, os.path.relpath(parent, base), os.O_PATH | os.O_DIRECTORY)
        finally:
            os.close(afd)
        try:
            uid = os.fstat(dfd).st_uid
            fd = FOA.open_beneath(dfd, name, os.O_RDONLY | (os.O_DIRECTORY if directory else os.O_NONBLOCK))
        finally:
            os.close(dfd)
    except OSError as e:
        return (None, None) if e.errno == errno.ENOENT else (None, _refused(p, _errno_why(e)))
    why = _why_fd(fd, uid, directory)
    if why is None:
        return fd, None
    os.close(fd)
    return None, _refused(p, why)


_REFUSED = set()


def _refused(p, why):
    """one stderr line (the core's journal, or the CLI's stderr) per refused name and reason in this process; no content.
    The name is the guest's: repr, so a newline in it cannot forge a second line"""
    if why and (p, why) not in _REFUSED:
        if len(_REFUSED) >= 4096:   # a long-lived core: bounded
            _REFUSED.clear()
        _REFUSED.add((p, why))
        print('frostline: refused guest file %r: it is %s' % (p, why), file=sys.stderr)
    return why


def open_guest_dir(path, *, anchor=None) -> int | None:
    """An O_RDONLY|O_DIRECTORY fd on a guest folder (run/p/frames) to list (os.listdir(fd)) and open beneath
    (open_guest_at), or None: opened as open_guest_file opens a file, no link in any component, owned by its parent's owner"""
    return _open_guest(path, anchor, directory=True)[0]


def open_guest_at(dirfd, name, *, label=None) -> tuple[int | None, str | None]:
    """(fd, None) on the guest file NAME beneath the folder fd DIRFD (from open_guest_dir); (None, None) when it is
    missing; (None, why) when refused: never a link, a FIFO never blocks, a regular file with one link owned by the
    folder's owner. LABEL names it in the refusal line."""
    import frostline_openat as FOA
    try:
        uid = os.fstat(dirfd).st_uid
        fd = FOA.open_beneath(dirfd, name, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as e:
        return (None, None) if e.errno == errno.ENOENT else (None, _refused(label or name, _errno_why(e)))
    why = _why_fd(fd, uid)
    if why is None:
        return fd, None
    os.close(fd)
    return None, _refused(label or name, why)


def open_guest_file(path, *, anchor=None):
    """An fd on a file an untrusted guest can create or swap (its stderr/stdout/JS logs, result.json, frames receipts), or
    None. Like the Go core's adapters/guest, through frostline_openat.open_beneath: below the anchor (the state root unless
    given; its own path may hold links) no component may be a link, so neither the file nor a parent folder the guest
    swapped (run/p/frames) is followed; O_NONBLOCK so a FIFO never blocks; then fstat on that fd: a regular file with one
    link, owned by its folder's owner. A path below no anchor is refused. The caller pread/close it."""
    return _open_guest(path, anchor)[0]


def guest_file_refusal(path, *, anchor=None):
    """why open_guest_file refuses PATH ('a symbolic link', 'a FIFO', 'hard-linked (2 links)', ...), or None when it is
    missing or acceptable: a short reason for the run's log, never the link's target"""
    fd, why = _open_guest(path, anchor)
    if fd is not None:
        os.close(fd)
    return why


def read_guest_json(path, limit=GUEST_JSON_MAX):
    """a device-rewritable JSON object (RUN/result.json) through read_guest_file; None if missing, refused, over LIMIT,
    not JSON or not an object"""
    raw = read_guest_file(path, limit + 1)
    if not raw or len(raw) > limit:
        return None
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError):   # SEC-2548 F1: '[' * 200000 is under LIMIT and breaks the decoder's stack
        return None
    return obj if isinstance(obj, dict) else None


def read_guest_file(path, limit, *, tail=False, anchor=None):
    """Up to `limit` bytes of a guest-writable file through open_guest_file: b'' for a symlink (of the file or a parent),
    FIFO, directory, device, hard link, foreign file, missing file or any error, so a guest cannot leak a host file by name
    nor hang or OOM the reader. `tail=True` reads the last `limit` bytes; the read is bounded by `limit` whatever the size."""
    fd = open_guest_file(path, anchor=anchor)
    if fd is None:
        return b''
    try:
        size = os.fstat(fd).st_size
        start = max(0, size - limit) if tail else 0
        want = min(limit, size - start)
        return os.pread(fd, want, start) if want > 0 else b''
    except OSError:
        return b''
    finally:
        os.close(fd)


def _json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def _stored(action, run_dir):
    import frostline_sessions as SS

    return SS.run_doc(action, Path(run_dir).name)   # the run's copy of its session record or its boot record


def _iso(t):
    try:
        return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(float(t)))
    except (TypeError, ValueError):
        return None


def is_internal(name):
    return name.startswith(INTERNAL)


PRIVATE_RUN = 'a run of a private device'
DEVICE_RUN = re.compile(r'agent-\d{8}T\d{6}-\d+-(.+)')


SHUT_RUN = 'is a private device\'s: only a call with its key reaches it, and none after its word has ended'


def _key_sum() -> str:
    """the sum of the key this command holds (FROSTLINE_DEVICE_KEY names its file, as canon/go/cli/callerio/device_key.go reads it), '' for
    none: a file of ours that nobody else can read, with one line of 32 to 256 plain characters"""
    try:
        fd = os.open(os.path.expanduser(os.environ.get('FROSTLINE_DEVICE_KEY') or ''), os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
    except (OSError, ValueError):
        return ''
    with os.fdopen(fd, 'rb') as f:
        at = os.fstat(fd)
        if not stat.S_ISREG(at.st_mode) or at.st_uid != os.geteuid() or at.st_mode & 0o077:
            return ''
        key = f.read(4096).removesuffix(b'\n').removesuffix(b'\r')
    if not re.fullmatch(rb'[!-~]{32,256}', key):
        return ''
    import hashlib  # here, not at the start: every command imports this module (test_cli_dispatch_budget)

    return hashlib.sha256(key).hexdigest()


def opens(state: 'str | os.PathLike[str]', device: str) -> bool:
    """whether the key this command holds is that of the private DEVICE, for a command that the core did not see"""
    word, key = _json(Path(state) / 'private' / 'devices' / f'{device}.json'), _key_sum()
    return bool(key and isinstance(word, dict) and word.get('sum') == key)


def hidden_runs(runs_dir: 'str | os.PathLike[str]', mine: str | None = None, *, keyed: bool = False) -> Callable[[str], bool]:
    """whether a run, by its name, was made by a private device (`up --private`) other than MINE, the device this command was let through
    to. The core alone decides who reaches one (service/custody.go); here a list, or a choice of the newest, leaves it out. The core keeps
    the words and the marks in STATE/private (canon/go/private); one that cannot be read hides its run.
    KEYED: the core did not see this command (`run` runs in the caller's own process), so nobody let it through to MINE: the key it
    holds decides, for every device."""
    book = Path(runs_dir).parent / 'private'
    key = _key_sum() if keyed else ''

    def names(folder: str) -> set[str]:
        try:
            return set(os.listdir(book / folder))
        except FileNotFoundError:
            return set()

    words, marks = {n[:-5] for n in names('devices') if n.endswith('.json')}, names('runs')

    def ours(device: object) -> dict[str, object] | None:
        """the word of DEVICE when this command reaches it"""
        if device not in words or not keyed and device != mine:
            return None
        word = _json(book / 'devices' / f'{device}.json')
        return word if word and (not keyed or key and word.get('sum') == key) else None   # two sums, of a file of ours: no secret to time

    def hidden(run: str) -> bool:
        if run in marks:
            mark = _json(book / 'runs' / run)
            word = ours(mark.get('device')) if mark else None
            return not (mark and word and mark.get('id') == word.get('id'))
        made = DEVICE_RUN.fullmatch(run)
        return bool(made) and made[1] in words and (ours(made[1]) is None if keyed else made[1] != mine)
    return hidden


def list_runs(runs_dir, limit=20, internal=False, owner=None, read_owner=None, mine: str | None = None, *, keyed: bool = False):
    """the run records under RUNS, newest first: [{run, path, started, internal}], without those of a private device other than MINE"""
    out = []
    hidden = hidden_runs(runs_dir, mine, keyed=keyed)
    try:
        dirs = [d for d in Path(runs_dir).iterdir() if d.is_dir() and not d.name.startswith('.')]
    except OSError:
        dirs = []
    for d in dirs:
        if is_internal(d.name) and not internal or hidden(d.name):
            continue
        if owner is not None and read_owner is not None and read_owner(d) != owner:
            continue
        try:
            out.append((d.stat().st_mtime, d))
        except OSError:
            continue
    out.sort(key=lambda x: x[0], reverse=True)
    return [{'run': d.name, 'path': str(d), 'changed': _iso(t), **({'internal': True} if is_internal(d.name) else {})}
            for t, d in out[:limit]]


def resolve(name, runs_dir, session=None, owner=None, read_owner=None, mine: str | None = None, *, keyed: bool = False):
    """the run directory NAME means: 'last' (or nothing) = this device's last session, else the newest record that is not
    one of the kit's own launches; a run name; or a path under RUNS. -> (Path or None, how)"""
    runs_dir = Path(runs_dir)
    if name in (None, '', 'last'):
        if session and session.get('run') and Path(session['run']).is_dir() and not is_internal(Path(session['run']).name) and \
                not hidden_runs(runs_dir, mine, keyed=keyed)(Path(session['run']).name) and \
                (owner is None or read_owner is None or read_owner(Path(session['run'])) == owner):   # never the kit's own launch
            return Path(session['run']), 'this device\'s last session'
        rows = list_runs(runs_dir, 1, owner=owner, read_owner=read_owner, mine=mine, keyed=keyed)
        return (Path(rows[0]['path']), 'the newest run record') if rows else (None, 'no run records yet')
    p = Path(name)
    if not p.is_absolute():
        p = runs_dir / name
    try:
        ok = p.is_dir() and p.resolve().parent == runs_dir.resolve()
    except OSError:
        ok = False
    if ok and keyed and hidden_runs(runs_dir, mine, keyed=True)(p.resolve().name):   # the core refuses it by itself (custody.go reachRun)
        return None, f'the run {p.resolve().name} {SHUT_RUN}'
    return (p, 'named') if ok else (None, 'no run named %s' % name)


def session_of(run_dir, candidates=()):
    """the session record of RUN: a stored record (CANDIDATES) that still names it, else its own copy (the core keeps one under the
    run's id in its store)"""
    want = str(run_dir).rstrip('/')
    for s in candidates:   # a stored record that still names this run is the freshest
        if isinstance(s, dict) and str(s.get('run') or '').rstrip('/') == want:
            return s, 'session record'
    s = _stored('run-get', run_dir)
    if isinstance(s, dict) and s.get('run'):
        return s, 'run record'
    return None, None


def _first_call(run_dir):
    try:
        with open(Path(run_dir) / 'agent-calls.jsonl', 'rb') as f:
            return json.loads(f.readline().decode('utf-8', 'replace'))
    except (OSError, ValueError):
        return None


def _calls(run_dir, last=5):
    """how many CLI calls the run saw, how many failed, and the last few (verb, ok, error): never their arguments' text"""
    n = bad = 0
    tail = []
    try:
        with open(Path(run_dir) / 'agent-calls.jsonl', 'rb') as f:
            for raw in f:
                try:
                    row = json.loads(raw.decode('utf-8', 'replace'))
                except ValueError:
                    continue
                n += 1
                res = row.get('result') if isinstance(row.get('result'), dict) else {}
                ok = res.get('ok', True)
                bad += 0 if ok else 1
                argv = row.get('argv') or []
                tail.append({'t': _iso(row.get('t')), 'verb': argv[0] if argv else None, 'ok': bool(ok),
                             **({'error': res.get('error')} if not ok else {})})
                tail = tail[-last:]
    except OSError:
        return None
    return {'count': n, 'failed': bad, 'last': tail}


# launch options whose value is text the caller typed for the app: never shown. (--secret-arg / --secret-env / --secrets
# carry a name or a path, the values come from a file or stdin.)
ARGV_HIDDEN = ('--app-arg',)
HIDDEN = '<hidden>'


def safe_argv(argv, scrub=None):
    """the `up` line of a run for `run show`: the value of every --app-arg replaced by <hidden> (both `--app-arg V` and
    `--app-arg=V`), and every other word passed through the log scrubber (token shapes, key=value secrets, known values)"""
    if not isinstance(argv, list):
        return None
    out, hide = [], False
    for x in argv:
        x = str(x)
        if hide:
            out.append(HIDDEN)
            hide = False
            continue
        opt = x.split('=', 1)[0]
        if opt in ARGV_HIDDEN:
            hide = '=' not in x
            out.append(opt if hide else opt + '=' + HIDDEN)
            continue
        if scrub:
            try:
                x = scrub(x.encode('utf-8', 'replace')).decode('utf-8', 'replace')
            except Exception:   # noqa: BLE001 - a scrubber that cannot read a word must not print it
                x = HIDDEN
        out.append(x)
    return out


def safe_variant(variant):
    """the variant of a run for `run show`: an --app-arg travels to the runner as an `arg.<hex of the value>` token of the
    variant, so those tokens are shown as arg.<hidden> (canon's audit of #695: the hex of a typed value is the value)"""
    if not variant:
        return None
    return '+'.join('arg.' + HIDDEN if t.startswith('arg.') else t for t in str(variant).split('+'))


def _text(value, scrub=None):
    """free text from a run file (an exception text of the launcher), through the scrubber"""
    b = str(value).encode('utf-8', 'replace')[:SCRUB_MAX]
    return (scrub(b) if scrub else b)[:LINE_MAX].decode('utf-8', 'replace')


def _renderer(app_run, scrub=None):
    """the renderer device line of a run with a Metal layer (GPU or lavapipe), from the head of the app's stderr, scrubbed
    like every other log line"""
    try:
        head = read_guest_file(Path(app_run) / 'stderr.log', 2 << 20)
    except TypeError:
        return None
    m = RENDERER_RX.search(head)
    if not m:
        return None
    line = m.group(0)[:SCRUB_MAX]
    if scrub:
        line = scrub(line)   # scrubbed whole, cut after
    return line.decode('utf-8', 'replace').strip()[:300]


def _log_files(run_dir, app_run, frames):
    out = {}
    for key, p in (('native', app_run and Path(app_run) / 'stderr.log'), ('app-stdout', app_run and Path(app_run) / 'stdout.log'),
                   ('js', frames and Path(frames) / 'frostline-js-console.log'), ('launcher', Path(run_dir) / 'run-sh.log')):
        try:   # lstat, not is_file: a guest symlink at a log name must not have its target's size reported
            if p and stat.S_ISREG(os.lstat(p).st_mode):
                out[key] = {'bytes': os.lstat(p).st_size}
        except OSError:
            pass
    sv = services(run_dir, frames)
    if sv:
        out['services'] = sorted(sv)
    return out


def server_death(app_run):
    """tooling lane r6 (lab 3 v141): the runner's record of a darlingserver that died under the app (RUN/result.json key
    `server_death`), or None: no record, the server lived, or it went down in a `frostline down` (teardown)."""
    d = (read_guest_json(Path(app_run) / 'result.json') or {}).get('server_death') if app_run else None
    return d if isinstance(d, dict) and not d.get('teardown') else None


def server_last_words(lines: list[str]) -> list[str]:
    """the last three LINES of a log of the phone's server; of one that wrote its stack (DARLINGSERVER_FATAL_BACKTRACE=1) the stack too"""
    fatal = next((i for i, x in enumerate(lines) if 'd187-fatal-signal' in x), len(lines) - 1)
    return lines[max(0, fatal - 2):]


def server_death_line(d):
    """one line for a person: darlingserver died (SIGKILL) 6.3 s into generation 1"""
    how = d.get('exit_signal') or ('exit status %s' % d.get('exit_status') if d.get('exit_status') is not None else 'no status')
    t = d.get('t_run_s')
    return 'darlingserver died (%s)%s%s' % (how, ' %.1f s' % t if isinstance(t, (int, float)) else '',
                                           ' into generation %s' % d['generation'] if d.get('generation') is not None else '')


def phone_over(s: dict) -> str | None:
    """why no app can start any more in the launch of session S: its darlingserver died, or its unit stopped. None while one can"""
    if death := server_death(s.get('app_run')):
        return "the phone's server died: " + server_death_line(death)
    return ENDED_REASON if (rec := unit_record(s)) and os.path.lexists(rec) else None


def phone_died(s: dict, app_run: object) -> tuple[str, str] | None:
    """(kind, why) when the app is gone because its whole phone is: its darlingserver died, or the kernel ended the unit for memory.
    None while only the app has ended."""
    if death := server_death(app_run):
        return 'server-died', server_death_line(death)
    return ('out-of-memory', OOM_REASON) if unit_oom(s, lambda **_: None) else None


# SEC-2578 S4: the launcher's lines about the app's processes, in the one grammar Go autopsy compiles too
# (go/domain/autopsy/testdata/receipts/grammar.json, its rules and the forged.json cases both sides run)
LAUNCHED = re.compile(rb'linux-display launched actual-child pid=([1-9][0-9]{0,9})(?: mono_us=[0-9]{1,20})?\r*$', re.M)
REAL_CHILD_EXIT = re.compile(rb'linux-display real-child pid=([1-9][0-9]{0,9}) waited=(-?[0-9]{1,10}) status=([0-9a-f]{1,16})'
                             rb'(?: mono_us=[0-9]{1,20})?\r*$', re.M)   # the launcher's waitpid receipt
APP_ABORT = re.compile(rb'^frostline-abort pid=(\d+) ', re.M)   # the runtime's abort hook: the pid that called abort()
# density-5: an app's last words before abort(), as autopsy reads them: libc++abi's or ObjC's uncaught exception, Swift, a JS runtime
LAST_WORDS = re.compile(rb'^[^\n]{0,256}?(?:libc\+\+abi: terminating|Terminating app due to uncaught exception|Fatal error: '
                        rb'|Unhandled JS Exception: )[^\n]*$', re.M)
# the core's lines about a crash (a Swift trap, a bad address): which process, where its program counter was and the calls above it
FAULT = re.compile(rb'^darling: native-fault-addr tid=([1-9][0-9]{0,9}) pid=([1-9][0-9]{0,9}) signal=[0-9]{1,3} ', re.M)
FAULT_AT = re.compile(rb'^darling: native-fault-symbol tid=([1-9][0-9]{0,9}) what=(pc|f[0-9]{1,2}) addr=0x[0-9A-Fa-f]{1,16} '
                      rb'image=([^\s]{1,120}) offset=0x([0-9A-Fa-f]{1,16})(?: |$)', re.M)
# dj-field B14: DisplayHost's provider image ended by a SIGKILL nobody outside sent (killed=0) = its own render watchdog
# (display.c FIRST_FRAME_KERNEL_WATCHDOG); display.c logs the budget it armed when host pressure moved it.
# lab 3 device A/B (2026-11-23): the launcher's mono_us= stamp follows killed=
STAGE_IMAGE_EXIT = re.compile(rb'linux-display bootstrap-stage image pid=([1-9][0-9]{0,9}) waited=(-?[0-9]{1,10}) status=([0-9a-f]{1,16})'
                              rb' killed=([0-9]{1,10})(?: mono_us=[0-9]{1,20})?\r*$', re.M)
WATCHDOG_BUDGET = re.compile(rb'^linux-display render-watchdog budget=(\d{1,10})s base=(\d{1,10})s stall=(\d{1,10})%$', re.M)
WATCHDOG_BASE_S = 25
CRASH_WORDS = 20   # how many lines before a crash can hold the app's words about it
TAIL_BYTES = 128 << 10   # how much of the end of stderr.log app_exit reads


def wait_end(hexstatus: bytes) -> tuple | None:
    """SEC-2578: a receipt's wait status as ('signal', name) or ('exit', code), as autopsy decodes it; None for a status no process
    ends with (stopped, continued, past 16 bits), which the guest could have written and os.W* would overflow on."""
    status = int(hexstatus, 16)
    if status > 0xffff:
        return None
    if os.WIFSIGNALED(status) and 1 <= os.WTERMSIG(status) <= 64:
        try:
            return ('signal', signal.Signals(os.WTERMSIG(status)).name)
        except ValueError:
            return ('signal', 'signal %d' % os.WTERMSIG(status))
    return ('exit', os.WEXITSTATUS(status)) if os.WIFEXITED(status) else None


def watchdog_kill(raw: bytes, stage_pid: int | None = None) -> dict | None:
    """the render watchdog's kill as this stderr tail tells it, or None: {budget_s, stall_pct} from the last budget line before the
    kill (no line = the calm 25 s budget). Only a provider image that died by SIGKILL its launcher did not send counts. The app
    can write these lines: only stage_reap's host record says a kill happened; STAGE_PID (that record's) picks its line."""
    for m in reversed(list(STAGE_IMAGE_EXIT.finditer(raw or b''))):
        if m[1] != m[2] or m[4] != b'0' or wait_end(m[3]) != ('signal', 'SIGKILL'):
            continue
        if stage_pid is not None and m[1] != str(stage_pid).encode():
            continue
        budgets = list(WATCHDOG_BUDGET.finditer(raw, 0, m.start()))
        last = budgets[-1] if budgets else None
        return {'budget_s': int(last[1]) if last else WATCHDOG_BASE_S, 'stall_pct': int(last[3]) if last else None,
                'pid': int(m[1])}
    return None


STAGE_REAPS = 'stage-reaps.json'   # the runner's record (runtime/app-runner/run.py stage_reap_save)


def _int(v) -> bool:
    """a JSON integer (a bool or a float is not one)"""
    return isinstance(v, int) and not isinstance(v, bool)


def stage_reap(app_run, pid: int) -> dict | None:
    """SEC-2571 N2: how the DisplayHost stage image of the generation that ran app PID ended, from the runner's record in the
    run's host-owned control folder (R/control/<run name>/stage-reaps.json), or None: no record, no generation the kernel placed
    PID in, or that generation has not ended. Its stage one wrote the reap to a pipe neither DisplayHost nor the app ever held, so
    unlike the `bootstrap-stage image` line in the app's stderr.log the app cannot write it. SEC-2595 F4: of the generations that
    ran PID the newest decides, so a reused pid never takes an older generation's end. {pid, waited, status (hex), killed,
    generation, leader, apps, stages}"""
    import frostline_config as FC
    name = Path(app_run).name
    if not re.fullmatch(r'\d{8}T\d{6}Z-[0-9a-f]{4}', name):
        return None
    try:
        fd = os.open(Path(FC.resolve(export=False).state) / 'control' / name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or st.st_mode & 0o7777 != 0o700:
            return None
        rfd = os.open(STAGE_REAPS, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
        try:
            if not stat.S_ISREG(os.fstat(rfd).st_mode):
                return None
            rows = json.loads(os.read(rfd, 1 << 20)).get('generations')
        finally:
            os.close(rfd)
    except (OSError, ValueError, AttributeError, RecursionError):
        return None
    finally:
        os.close(fd)
    row = None
    for r in rows if isinstance(rows, list) else []:
        apps = r.get('apps') if isinstance(r, dict) else None
        if (isinstance(apps, list) and all(map(_int, apps)) and pid in apps and _int(r.get('generation'))
                and (row is None or r['generation'] >= row['generation'])):
            row = r
    return row if row is not None and all(k in row for k in ('pid', 'waited', 'status', 'killed')) else None


def reap_is_watchdog(reap: dict) -> bool:
    """a stage image the kernel ended by a SIGKILL its stage one did not send, of a stage the runner saw as the app's kernel parent
    SEC-2595 F5: that is DisplayHost's own render watchdog, or any other SIGKILL from outside stage one: the kernel's
    OOM killer, or, on a host whose Landlock cannot scope signals (ABI below 6, Linux before 6.12), the app's own kill"""
    pid, status, stages = reap.get('pid'), reap.get('status'), reap.get('stages')
    return (_int(pid) and pid == reap.get('waited') and _int(reap.get('killed')) and reap.get('killed') == 0
            and isinstance(stages, list) and all(map(_int, stages)) and pid in stages
            and isinstance(status, str) and re.fullmatch(r'[0-9a-f]{1,8}', status) is not None
            and wait_end(status.encode()) == ('signal', 'SIGKILL'))


def watchdog_text(k: dict) -> str:
    """one line for a person: who killed it and why"""
    stall = f" (host stall {k['stall_pct']}% when it was armed)" if k.get('stall_pct') is not None else ''
    return (f"Frostline's render watchdog killed the device's DisplayHost, not your app: no frame finished within its "
            f"{k['budget_s']} s budget{stall}. The host was too busy (or a render hung)")


def take_end_for_dead_app(cur: dict) -> dict | None:
    """dj-field B14: a recorder's end check for a session that is up while its app is gone (a crash, our render watchdog)"""
    gone = app_gone(cur)
    if not gone:
        return None
    return {'state': 'app-exited', 'reason': gone['what'], 'ended_unix': time.time(),
            **({'killed_by': gone['killed_by']} if gone.get('killed_by') else {})}


WATCHDOG_NEXT = ERR.Step('device', 'list', hint='run fewer devices, takes or builds at once on this machine, then relaunch; autopsy shows the evidence',
                         ways=[ERR.Step('relaunch'), ERR.Step('autopsy')])   # Go's inputverbs.tapWatchdogNext
OWN_CHECK = 'own-check'   # app_exit's killed_by when Frostline's own check of its files ended the app, with own_check: what it found
OWN_CHECK_NEXT = ERR.Step('doctor', hint='take the device down if you started it, then start the app again; if it ends so again, doctor looks at the files')   # Go's observe.ownCheckNext


def launch_unit(s):
    """the systemd unit this session's launch runs in, as the supervisor recorded it when it spawned the launch, or None"""
    return s.get('unit')


def walled(s: dict) -> bool:
    """whether session S's device is walled (up --own-localhost): it numbers its own processes, so a number that it writes down, and one that this
    record keeps of its app, is no process's out here (process_of). The variant says it whoever asked for it (up_effects.localhost_word)."""
    return 'ownlocalhost' in (s.get('variant') or '').split('+')


def process_of(s: dict, number: int, ended: bool = False) -> int | None:
    """This machine's number of the process that the device of session S calls NUMBER, None when its launch has none. Whoever opens /proc, a pidfd or
    sends a signal asks here first; the log, the record and `status` keep the device's own number. ENDED: also one that has ended and that its
    parent has not taken in yet."""
    if not walled(s):
        return number if below_session(s, number) else None
    unit = launch_unit(s) if s.get('run') else None
    if not unit:
        return None
    import frostline_unit as FUN
    me = os.getuid()
    app = Path(CGROUP_FS, f'user.slice/user-{me}.slice/user@{me}.service/app.slice')
    places = [app / 'app-frostline.slice' / (unit + '.service'), app / (unit + '.service')]   # launch.py DEVICE_SLICE, then where an older kit had it
    return FUN.named(next((p for p in places if p.is_dir()), None), number, ended)


def numbered_here(s: dict, number: int) -> int:
    """NUMBER, which session S's device wrote down, as this machine calls that process: the same for an ordinary device, whoever has it; for a
    walled one process_of, or 0, which no process has"""
    return (process_of(s, number) or 0) if walled(s) else number


def below_session(s, pid):
    """lab 3 v163: whether the kernel places PID inside this session's launch. frames/client-pid.txt is device-written, so the
    metrics read for "the app" must not be another process's. An installed kit's launch runs in its own systemd unit: PID's
    cgroup must be that unit's (the device cannot move a process into it; its writes are confined). Otherwise PID must be below
    the session's runner (s['runsh_pid'], a process the CLI started). Without a unit or runner PID, membership is unknown.
    A walled device's PID is its own number (process_of)."""
    if walled(s):
        return process_of(s, pid) is not None
    unit = launch_unit(s) if s.get('run') else None
    if unit:
        try:
            cgroups = Path('/proc/%d/cgroup' % pid).read_text()
        except OSError:
            return False
        return any(line.rsplit('/', 1)[-1] == unit + '.service' for line in cgroups.splitlines())
    root = s.get('runsh_pid')
    if not root:
        return False
    cur = pid
    for _ in range(32):
        try:
            cur = int(Path('/proc/%d/stat' % cur).read_text().rsplit(')', 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return False
        if cur == root:
            return True
        if cur <= 1:
            return False
    return False


def dead_app_pid(s):
    if not s.get('frames'):
        return None
    try:   # the receipt is guest/device-written: no symlink into the host namespace, no block on a FIFO
        pid = int(read_guest_file(Path(s['frames']) / 'client-pid.txt', 64))
    except ValueError:
        return None
    if pid <= 1:
        return None
    here = process_of(s, pid, ended=True) or 0 if walled(s) else pid   # 0: no process has it
    try:
        state = Path('/proc/%d/stat' % here).read_text().rsplit(')', 1)[-1].split()[:1]
    except FileNotFoundError:
        exit_ = s.get('app_exit') or {}
        return pid if exit_.get('pid') == pid and exit_.get('verified') is True else None
    except OSError:
        return None
    return pid if state in (['Z'], ['X']) and (walled(s) or below_session(s, pid)) else None


APP_EXITED = 'app exited'
BOUND_REACHED = 'app bound reached'
ENDED_EARLY = 'the launch ended before its --minutes ran out, and nothing recorded why (run show has what is known)'
BOUND_SLACK_S = 60   # the runner starts nothing again in its last seconds: a launch that ends this close to its bound ran out
RELAUNCH_LEFT = 'a relaunch brought no app up, and nobody ran another'
SERVER_DIED = "the device's darlingserver died, and its app with it: run show says how"
GRACE_S = 180   # an app that ended is waited for 60 s (runtime/app-runner/run.py), then the launch is taken down


def started_again(s: dict, exit_: dict) -> bool:
    """whether an app was started in session S after the end that EXIT_ (its app_exit) tells of. A relaunch of an app that had ended by itself
    names no process it came from (from_pid is null, for none was there any more): then the times say it."""
    pid, relaunches = exit_.get('pid'), s.get('relaunches') or []
    last = relaunches[-1] if relaunches and relaunches[-1].get('pid') != pid else {}
    if last and any(r.get('from_pid') == pid for r in relaunches):
        return True
    seen, left = seen_at(exit_), s.get('relaunch_abandoned') or {}
    return seen is not None and max(last.get('t0') or 0, left.get('t0') or 0) > seen


def end_reason(s: dict, now: float) -> str:
    """why a session is over whose launch ended by itself, when nothing has said it yet: its app had ended and nobody started it
    again, or its --minutes ran out. The receipt of the app's pid can be gone by now (the launch took its frames away), so the
    record of the exit decides, unless a relaunch came after it. A start that Frostline's own check ended is over for that reason."""
    exit_ = s.get('app_exit') or {}
    pid = exit_.get('pid')
    if s.get('own_check') and not s.get('relaunches'):
        return ERR.own_check_text(s['own_check'])
    if exit_.get('killed_by') == OWN_CHECK:   # nothing starts again in a launch whose files did not pass
        return ERR.own_check_text(exit_['own_check'])
    bound = s.get('bound_end') or (s['t_up'] + s['app_seconds'] if s.get('t_up') and s.get('app_seconds') else None)
    early = bound is not None and now < bound - BOUND_SLACK_S
    if early and server_death(s.get('app_run')):   # it takes the app with it: that is no end of the app's own
        return SERVER_DIED
    if pid and not started_again(s, exit_):
        seen = seen_at(exit_)
        # at the bound a record alone is no proof: the runner itself starts an app that died at its start once more
        if early or dead_app_pid(s) == pid or seen is not None and now - seen < GRACE_S:
            return APP_EXITED
    if not early:
        return BOUND_REACHED
    return RELAUNCH_LEFT if s.get('relaunch_abandoned') else ENDED_EARLY


def seen_at(exit_: dict) -> float | None:
    """when the supervisor saw the app of EXIT_ (app_exit) gone, in seconds since 1970"""
    import calendar  # here: it brings datetime, and a tap starts without either (tests/test_cli_dispatch_budget.py)

    try:
        return float(calendar.timegm(time.strptime(exit_['observed_at'], '%Y-%m-%dT%H:%M:%SZ')))
    except (KeyError, TypeError, ValueError):
        return None


def put_away_s(s: dict) -> int | None:
    """how many seconds after its app ended the session was over, or None when the record does not say"""
    seen = seen_at(s.get('app_exit') or {})
    ended = s.get('ended')
    if seen is None or isinstance(ended, bool) or not isinstance(ended, (int, float)) or ended < seen:
        return None
    return round(ended - seen)


def put_away_text(s: dict) -> str:
    """what became of a session after its app had ended: nobody started it again"""
    after = put_away_s(s)
    return 'nobody started it again, and its device was put away' + ('' if after is None else f' {after} s later')


def pid_reaped(pid: int, s: dict | None = None) -> bool:
    """whether PID, as session S's device calls it, is gone from the kernel: reaped by its parent (a zombie still has /proc/PID)"""
    if s and walled(s):
        return process_of(s, pid, ended=True) is None
    return not os.path.exists('/proc/%d' % pid)


def app_exit(s, pid, scrub=None, reaped_before=False):
    """Read bounded evidence for this PID. Only the waitpid receipt gives an exit status. REAPED_BEFORE: the caller saw PID
    reaped before an earlier read of this log, so the launcher's receipt, written right after its waitpid, is in it now.

    SEC-2578 I-b: the app shares that log and can write status=0 for itself before it dies. A failed end is final at once (of
    a pid's receipts the first failed one wins, so no later line changes it); a clean one is recorded but `settled` only on a
    read after the reap, and until then every read looks again."""
    exit_ = dict(s.get('app_exit') or {})
    if exit_.get('pid') != pid:
        exit_ = {'pid': pid, 'observed_at': _iso(time.time())}
    settled = exit_.get('settled') is True
    if not s.get('app_run') or (settled and 'killed_by' in exit_):
        return exit_
    log = Path(s['app_run']) / 'stderr.log'
    # a guest symlink/FIFO reads as empty. SEC-2592 S4-4: a window that starts mid-line is read from its cut: the patterns are not
    # anchored to a line's start, so a receipt in the cut line is the one Go reads in the whole line, and the cut invents none
    raw = read_guest_file(log, TAIL_BYTES, tail=True)
    # SEC-2571 N2: who killed DisplayHost comes from the runner's host record only; a stderr line is the app's to write (the
    # budget and stall it names are only shown). No record yet (the generation has not ended) = ask again later
    reap = stage_reap(s['app_run'], pid)
    if exit_.get('killed_by') == OWN_CHECK:   # the supervisor's word (_record_dead_app): it ended the device's host too
        pass
    elif reap is not None and reap_is_watchdog(reap):
        exit_.update(killed_by='render-watchdog', watchdog=watchdog_kill(raw or b'', reap['pid'])
                     or {'budget_s': WATCHDOG_BASE_S, 'stall_pct': None, 'pid': reap['pid']})
    elif reap is not None:
        exit_['killed_by'] = None
    if not raw:   # no receipt, and no host file leaked into log_tail: an empty log keeps [], a refused one says so
        why = guest_file_refusal(log)
        if scrub and (why or os.path.lexists(log)):
            exit_['log_tail'] = ['stderr.log not read: it is %s' % why] if why else []
        return exit_
    # SEC-2571 N1, SEC-2578 S2: the app can write receipt lines itself; its end is the first failed one (autopsy's rule)
    ends = [] if settled else [e for r in REAL_CHILD_EXIT.finditer(raw) if r[1] == r[2] == str(pid).encode() and (e := wait_end(r[3]))]
    end = next((e for e in ends if e != ('exit', 0)), ends[0] if ends else None)
    if end:   # the receipts decide again on every read until settled: a later failed one outranks a clean one recorded before
        exit_.pop('exit_signal', None)
        exit_.pop('exit_status', None)
        exit_['exit_signal' if end[0] == 'signal' else 'exit_status'] = end[1]
        if end != ('exit', 0) or reaped_before:
            exit_['settled'] = True
    if any(m[1] == str(pid).encode() for m in APP_ABORT.finditer(raw)) and 'exit_status' not in exit_:
        exit_.setdefault('exit_signal', 'SIGABRT')
    if scrub:   # the whole tail is scrubbed before anything is quoted: a secret that spans lines is redacted in all of it
        clean = scrub(raw)
        reason = abort_reason(clean, pid)
        if reason:
            exit_['abort_reason'] = reason
        if exit_.get('exit_signal') and (at := fault_at(clean, pid)):
            exit_['fault_at'] = at
        lines = clean.decode('utf-8', 'replace').splitlines()
        exit_['log_tail'] = [line[:300] for line in lines if line.strip()][-4:]
    return exit_


def abort_reason(clean: bytes, pid: int) -> str | None:
    """density-5: the app's last words, the fatal line after pid's launch and before its abort, from an already scrubbed tail. Swift's
    own errors end in a trap, not in abort(): before a crash only the last CRASH_WORDS lines count, as an app that goes on after such
    a line (a caught JS exception) says nothing about a crash long after it. The guest wrote them: a control or format character (an escape, CR, a bidi
    override) shows as '?', then the line is cut to 240."""
    me = str(pid).encode()
    aborts = [m for m in APP_ABORT.finditer(clean) if m[1] == me]
    ends = aborts or [m for m in FAULT.finditer(clean) if m[2] == me]
    if not ends:
        return None
    end = ends[-1].start()
    launched = max((m.end() for m in LAUNCHED.finditer(clean, 0, end) if m[1] == str(pid).encode()), default=0)
    said = clean[launched:end]
    if not aborts:   # the core writes the frames of the crash before its address: they are no lines of the app
        said = b'\n'.join([line for line in said.splitlines() if not line.startswith(b'darling: native-fault')][-CRASH_WORDS:])
    words = list(LAST_WORDS.finditer(said))
    if not words:
        return None
    return guest_words(words[-1][0].decode('utf-8', 'replace'))


def fault_at(clean: bytes, pid: int) -> str | None:
    """where app process PID crashed, `at IMAGE+0xOFFSET`, from the core's lines in an already scrubbed tail; None when they are not
    there. Swift's fatalError traps inside Apple's shared cache, a call through a bad pointer in no image at all: then the nearest
    call above that has a name of its own."""
    if not (faults := [m for m in FAULT.finditer(clean) if m[2] == str(pid).encode()]):
        return None
    calls = (m for m in FAULT_AT.finditer(clean, faults[-1].start()) if m[1] == faults[-1][1])
    if not (own := next((m for m in calls if not m[3].startswith((b'dyld_sim_shared_cache', b'anon', b'unmapped'))), None)):
        return None
    how = 'at' if own[2] == b'pc' else 'in a call from'
    return guest_words(f"{how} {program_name(own[3].decode('utf-8', 'replace'))}+0x{own[4].decode().lower()}")


def program_name(name: str) -> str:
    """a program's NAME as a crash shows it: up to 64 letters, digits and . _ + - as they are, anything else in quotes and cut at 64"""
    if re.fullmatch(r'[A-Za-z0-9._+-]{1,64}', name):
        return name
    shown = (name[:64] + '...' * (len(name) > 64)).replace('\\', '\\\\').replace('"', '\\"')
    return f'"{shown}"'


def guest_words(text: str) -> str | None:
    """a line the guest wrote, shown safely: a control or format character (an escape, CR, a bidi override) as '?', cut to 240"""
    return ''.join('?' if unicodedata.category(c) in ('Cc', 'Cf', 'Zl', 'Zp') else c for c in text).strip()[:240] or None


def aborted_text(reason: str, also: bool = False) -> str:
    """an abort's reason as the app's own claim, quoted and escaped"""
    return 'its log %ssays it aborted: "%s"' % ('also ' if also else '', reason.replace('\\', '\\\\').replace('"', '\\"'))


def app_gone(s, alive=None, scrub=None):
    """DOGFOOD-3 F4: the one answer to "is this session's app gone, and why", for status, run show and doctor. None while
    the app runs, was never up, is being relaunched or went down with its session. Else {why, what, next}:
    why server-died (the runner's server_death record) or app-exited (the session is ready, its app process is not there)."""
    s = s or {}
    death = server_death(s.get('app_run'))
    if death:
        return {'why': 'server-died', 'what': server_death_line(death),
                'next': ERR.Step('run', 'show', hint='what died and its last lines. Then take the device down if you started it, and start the app again')}
    if s.get('state') == 'ended' and s.get('reason') == APP_EXITED and s.get('app_exit'):
        gone = app_ended(s['app_exit']['pid'], s['app_exit'])
        return dict(gone, what=f"{gone['what']}; {put_away_text(s)}") if put_away_s(s) is not None else gone
    if s.get('state') == 'ready' and alive is not False and (pid := dead_app_pid(s)) is not None:
        exit_ = app_exit(s, pid, scrub)
    else:
        return None
    return app_ended(pid, exit_)


def exit_words(exit_: dict) -> str:
    """how an app ended, from its evidence EXIT_ (app_exit), as it stands behind "exited" or "ended": ' (SIGTRAP)', then why when known"""
    how = exit_.get('exit_signal')
    if 'exit_status' in exit_:
        how = 'exit status %d' % exit_['exit_status']
    elif how and exit_.get('fault_at'):
        how = f"{how} {exit_['fault_at']}"
    detail = ' (%s)' % how if how else ''
    reason = exit_.get('abort_reason')
    if exit_.get('killed_by') == OWN_CHECK:
        return f"{detail}: {ERR.own_check_text(exit_['own_check'])}"
    if exit_.get('killed_by') == 'render-watchdog':   # SEC-2571 N2: the watchdog's line is in the app's log too; keep its abort
        return f"{detail}: {watchdog_text(exit_['watchdog'])}{'; ' + aborted_text(reason, also=True) if reason else ''}"
    # Apple's rule for scenes (frostline_ios_end), or a Go library that the phone left alone (frostline_go_ended); app_ended says what to do
    if by := exit_.get('ended_by_ios') or exit_.get('go_refused'):
        return f"{detail}: {by['why']}"
    return detail + (': ' + aborted_text(reason) if reason else '')


def app_ended(pid: int, exit_: dict, when: str = 'while the session stayed up') -> dict:
    """how app process PID ended, from its evidence EXIT_ (app_exit): {why, what, next, pid, app_exit}. One wording for status, run show,
    doctor and a relaunch whose app ended at its start (WHEN)."""
    what = f'the app (pid {pid}) exited {when}{exit_words(exit_)}'
    if exit_.get('killed_by') == 'render-watchdog':
        return {'why': 'app-exited', 'killed_by': 'render-watchdog', 'pid': pid, 'app_exit': exit_, 'what': what, 'next': WATCHDOG_NEXT}
    if exit_.get('killed_by') == OWN_CHECK:
        return {'why': 'app-exited', 'killed_by': OWN_CHECK, 'pid': pid, 'app_exit': exit_, 'what': what, 'next': OWN_CHECK_NEXT}
    if by := exit_.get('ended_by_ios') or exit_.get('go_refused'):
        return {'why': 'app-exited', 'pid': pid, 'app_exit': exit_, 'what': what, 'next': ERR.Step(*by.get('up', ()), hint=by['hint'])}
    return {'why': 'app-exited', 'pid': pid, 'what': what,
            'app_exit': exit_,
            'next': ERR.app_exited_next()}


TOUCH_REFUSED = 'the app (pid %d) shows its picture and hears no touch: its question for touches got no answer, because this phone learned too late which process the app is'
DEAF_SURE_S = 1.0


def deaf_app(s: dict) -> dict | None:
    """{pid, what, why, next} for an app that iOS refused its touches at its start (the device's note for this very process,
    runtime/arm-display/touch_asker.h), or None. It never asks again, so nothing but a new start helps: such a start has failed.
    iOS asks twice, and the note of the first refusal goes with the second one's yes: a note is believed only when it still stands DEAF_SURE_S later."""
    until = None
    while True:
        try:
            refused, pid = (int(read_guest_file(Path(s['frames']) / name, 64)) for name in ('touch-refused.txt', 'client-pid.txt'))
        except (OSError, ValueError, KeyError):
            return None
        if refused != pid or pid <= 1:
            return None
        until = until or time.monotonic() + DEAF_SURE_S
        if time.monotonic() >= until:
            break
        time.sleep(0.02)
    return {'pid': pid, 'what': TOUCH_REFUSED % pid, **ERR.no_touch({'touch_refused': True})}


def show(run_dir, session, how, kit, route, cli, device=None, alive=None, now=None, scrub=None):
    """one object for `frostline run show`. scrub = the log scrubber (bytes -> bytes) for the free-text fields: the launch
    line, the renderer line, the cache reason and the end cause"""
    run_dir = Path(run_dir)
    now = now or time.time()
    s = session or {}
    first = _first_call(run_dir) or {}
    res0 = first.get('result') if isinstance(first.get('result'), dict) else {}
    app_run = s.get('app_run')
    result = (read_guest_json(Path(app_run) / 'result.json') if app_run else None) or {}
    app = s.get('app') or res0.get('app') or {}
    src = os.path.basename(str(app.get('source') or '').rstrip('/'))
    state = s.get('state')
    if state not in (None, 'ended', 'failed') and alive is False:
        state = 'orphaned'
    limits = run_limits(run_dir, app_run, s.get('frames'), s=s)
    out: dict[str, Any]
    out = {'ok': True,
           # tooling lane (CENSUS-fixed-limits, "make them loud"): a bound of ours that this run hit comes before everything else
           **({'limits_hit': limits, 'limits_note': '; '.join(limit_text(e) for e in limits if e['hit'])[:1200] or None} if limits else {}),
           'run': run_dir.name, 'path': str(run_dir), 'found_by': how, 'device': device,
           'state': state or 'unknown',
           'kit': kit, 'route': route, 'cli': cli,
           'app': {'name': src[:-4] if src.endswith('.app') else None, 'display': app.get('display'),
                   'bundle_id': app.get('bundle_id'), 'version': app.get('version')} if app else None,
           'launch': {'argv': safe_argv(first.get('argv'), scrub), 'variant': safe_variant(s.get('variant')),
                      'minutes': round(s['app_seconds'] / 60.0, 1) if s.get('app_seconds') else None,
                      'time_scale': int(((s.get('time_scale') or {}).get('n')) or 1) if s else None,
                      'ready_by': s.get('ready_by')},
           'times': {'started': _iso(s.get('t_up') or first.get('t')), 'ready': _iso(s.get('ready_at')), 'ended': _iso(s.get('ended')),
                     'up_s': round(s['ready_at'] - s['t_up'], 1) if s.get('ready_at') and s.get('t_up') else res0.get('up_s'),
                     'lived_s': round((s.get('ended') or now) - s['t_up'], 1) if s.get('t_up') else None,
                     'remaining_s': round(s['bound_end'] - now, 1) if s.get('bound_end') and state == 'ready' else None},
           'boot': s.get('boot') or _stored('boot-get', run_dir) or res0.get('boot'),
           'end': None, 'runtime': None, 'calls': _calls(run_dir), 'logs': _log_files(run_dir, app_run, s.get('frames'))}
    if state in ('ended', 'failed', 'orphaned'):
        # the reason of a failed launch quotes the launcher's last lines (failure_detail): free text, so through the scrubber
        out['end'] = {'cause': (_text(s['reason'], scrub)[:600] if s.get('reason') else None)
                      or ('the supervisor is gone (crashed or killed)' if state == 'orphaned' else None),
                      'launcher_exit': s.get('runsh_exit'), 'leftover': s.get('leftover'), 'reaped': s.get('reaped')}
    if result:
        dc = result.get('dyld_cache') or {}
        vc = result.get('view_cache') or {}
        sc = result.get('screen_scale') or {}
        dp = result.get('device_profile') or {}
        ts = result.get('time_scale')
        out['runtime'] = {
            'shared_cache': {'state': dc.get('state'), **({'reason': _text(dc['reason'], scrub)[:200]} if dc.get('reason') else {})} if dc else None,
            'resource_view': vc.get('state'),
            'screen_scale': {'app': sc.get('app'), 'display_px': sc.get('display_px')} if sc else None,
            **({'device_profile': {k: dp.get(k) for k in ('id', 'name', 'points', 'sha256') if k in dp}} if dp else {}),
            'time_scale': ts if not isinstance(ts, dict) else {k: ts.get(k) for k in ('n', 'token') if k in ts},
            'cpus': (result.get('cpu_list') or {}).get('cpus'),
            'child_env': result.get('child_env_passthrough'),
            'renderer': _renderer(app_run, scrub) or 'no Metal renderer line in this run (CPU compositor only)',
            'app_run': app_run}
    death = server_death(app_run)
    if death:   # lab 3 v141: the first thing to know about this run, before the app's own last lines
        tails = {k: [_text(x, scrub)[:300] for x in server_last_words(death.get(k) or [])] for k in ('log_tail', 'dserver_log_tail')}
        out = dict({'ok': out.pop('ok'), 'server_died': dict({'what': server_death_line(death)},
                    **{k: death.get(k) for k in ('pid', 'exit_status', 'exit_signal', 't_run_s', 'generation', 'kept', 'app_pid', 'log')},
                    **tails)}, **out)
    if not session:
        out['note'] = ('this run has no session record of its own (it predates the core\'s copy of its record, and a later `up` replaced the '
                       'device\'s record): state, times and end cause are not known; boot and calls come from the run\'s own files')
    # dogfood 12-14: `doctor RUN` is gone (autopsy), and a launch refused before iOS started has no native log to show
    native = bool(app_run) and (Path(app_run) / 'stderr.log').is_file()
    lines = ERR.Step('logs', '--run', run_dir.name, *(('--native', '--tail', 40) if native else ('--launcher',)),
                     hint="logs has the app's last lines" if native else "logs has the launch's own lines")
    out['next'] = ERR.Step(ways=[lines, ERR.Step('autopsy', '--run', run_dir.name, hint='autopsy says what went wrong')])
    if s.get('app_exit'):
        out['app_exit'] = s['app_exit']
    gone = app_gone(s, alive, scrub) if state == 'ready' else None
    if gone:   # DOGFOOD-3 F4: the same answer status and doctor give; a dead server keeps its own first place (above)
        out['state'] = 'ended' if gone['why'] == 'server-died' else 'app-exited'
        out['end'] = {'cause': gone['what'], 'why': gone['why'], 'session_up': gone['why'] == 'app-exited'}
        if gone['why'] == 'app-exited':
            out['app_exit'] = gone['app_exit']
            out['times']['remaining_s'] = None
            out['next'] = gone['next']
    elif state == 'ended' and not death and (gone := app_gone(s, alive, scrub)):   # its device was put away after it: how it ended, and when it was put away
        out['end'] = {**(out['end'] or {}), 'cause': gone['what'], 'why': gone['why'], 'session_up': False}
    if any(e['hit'] for e in limits):
        out['next'] = ERR.Step('logs', '--run', run_dir.name, '--native', '--grep', 'frostline-limit-hit', hint=LIMIT_HINT, ways=[out['next']])
    if death:
        out['next'] = ERR.Step('logs', '--run', run_dir.name, '--native', '--grep', 'frostline-server-died', hint='the line says when the server died',
                               ways=[out['next']])
    return out


# ---------------------------------------------------------------------------------------------------- limits hit

# One line, written by whichever component refused, blocked or dropped something because of a fixed bound of ours
# :
#   frostline-limit-hit name=<id> lane=<lane> pid=<n> proc=<name> value=<n> limit=<n> real=<n|unbounded> action=<...> n=<count> t_us=<mono>
# printed at the first hit and at every power of two (n = the total so far); action=high-water = 75 % of the bound, not a hit.
LIMIT_MARK = b'frostline-limit-hit '
LIMIT_FIELD = re.compile(r'([a-z_]+)=(\S+)')
LIMIT_LINE_MAX = 600
LIMIT_SCAN_FILES = 96
LIMIT_SCAN_BYTES = 1 << 30   # per call, over all files; the offsets are kept, so the next call goes on from there
LIMIT_ROWS_MAX = 4000
NEAR = 'high-water'
# the registry: what the bound is, in words an app developer can act on. A name that is not here is still shown, with the
# lane the line names as its owner. Rows are the census table's (# = its row).
LIMITS = {
    'workqueue-threads': ('lab 3', 'worker threads of one process (#1)', 'the app queued more concurrent work than the core runs at once: work stalls, it is not lost'),
    'workqueue-request-queue': ('lab 3', 'pending worker-thread requests of one process (#1)', 'thread requests were held back: dispatch work starts late'),
    'workloop-table': ('lab 3', 'workloop records of one process (#2)', 'a serial queue with a source could not register: its events never arrive (a hang on that queue)'),
    'uis-daemon-clients': ('lab 3', 'UIKit app-support clients served at once (#3)', 'a system daemon or extension was refused UIKit start-up: its UI does not appear'),
    'ulock-waiter-table': ('lab 3', 'addresses with a waiting thread (#4)', 'a lock wait was refused: a thread spins or returns early'),
    'objc-thread-scan-snapshot': ('lab 3', 'threads in one Objective-C scan (#5)', 'a process has more threads than one scan holds: cache collection is skipped'),
    'scene-layers': ('lab 2', 'layers composed for one scene (#13)', 'a scene with more layers than the compositor takes was refused: that window stays blank'),
    'view-service-hid-slots': ('lab 2', 'view services that receive touches at once (#18)', 'one more view service got no input: taps in its sheet go nowhere'),
    'live-scenes': ('lab 2', 'secondary scenes alive at once (#19)', 'a new scene was refused: the sheet or second window does not open'),
    'metal-drawable-pool': ('lab 3', 'drawable textures kept for reuse (Metal layer)', 'a drawable was freed instead of reused: slower frames, nothing lost'),
    'metal-msl-compile-wait': ('lab 3', 'wait for one shader compile (#14)', 'a shader did not compile in time: what it draws is missing'),
    'metal-shader-untranslatable': ('lab 3', 'shader functions Frostline cannot translate yet (Iridium; the line names function, stage, reason)', 'that function was replaced by a stub that draws or computes nothing: what it draws is missing, the app keeps running (FROSTLINE_INDIUM_STUB=0: nil, as before)'),
    'metal-shader-slow': ('lab 3', 'seconds one shader function takes to translate (Iridium; the line names it and says wait or done)', 'the app waits for that shader, and what it draws or computes comes that much later'),
    'metal-drawables-in-flight': ('lab 3', 'drawables the app may hold at once (Metal layer)', 'nextDrawable waited a second and gave up: a dropped frame'),
    'unit-pids': ('canon', 'threads and processes of the whole device (#9)', 'the device hit its task budget: thread creation fails'),
    'unit-memory': ('canon', 'memory of the whole device (#12)', 'the device hit its memory budget: something was killed'),
    'app-address-space': ('canon', 'address space of the app (#10)', 'a large mapping was refused'),
    'app-descriptors': ('canon', 'open descriptors of the app (#20)', 'open, socket or thread creation fails with "too many open files"'),
    'mach-msg2-refused': ('lab 3', 'kinds of Mach message calls the core refused, one per option word, not one per call (the native log line mach-msg2-refused has the word in hex)',
                          'the caller got an error where iOS serves it: a message may be lost, and whoever waits for it waits on'),
    'guest-confinement-setup': ('lab 3', 'confinement setup of a process DisplayHost starts (the nested Landlock domain; proc names the '
                                'program, value the Linux error)', 'that process was not started: the app stops the launch; a hosted '
                                'job\'s services answer "no such service" for the rest of the launch, so its callers get an error at once'),
}
LIMIT_HINT = ("this is a bound of Frostline, not a bug in the app: say which limit and which app to the owner (report makes the bundle), and read the "
              "app's behaviour after t_us with that in mind")


def parse_limit_line(raw):
    """one frostline-limit-hit line (bytes, from the mark on) as a dict, or None when it is not one (no name, no count)"""
    text = raw[:LIMIT_LINE_MAX].decode('utf-8', 'replace')
    f = dict(LIMIT_FIELD.findall(text))
    name = f.get('name')
    if not name or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}', name):
        return None

    def num(k):
        try:
            return int(f[k])
        except (KeyError, ValueError):
            return None
    return {'name': name, 'lane': (f.get('lane') or '')[:16], 'pid': num('pid'), 'proc': (f.get('proc') or '')[:64],
            'value': num('value'), 'limit': num('limit'), 'real': (f.get('real') or '')[:24], 'action': (f.get('action') or 'hit')[:24],
            'n': num('n') or 1, 't_us': num('t_us')}


def limit_log_files(run_dir, app_run=None, frames=None):
    """the text logs of a run a limit line can be in: the app's record (stderr.log holds the app and the display chain,
    server.log is darlingserver's; relaunch generations in sub-folders), the launcher's log and the device's service logs"""
    out, seen = [], set()

    def take(p):
        try:
            if p.is_symlink() or not p.is_file():
                return
            key = (p.stat().st_dev, p.stat().st_ino)
        except OSError:
            return
        if key not in seen and len(out) < LIMIT_SCAN_FILES:
            seen.add(key)
            out.append(p)
    tops = ([Path(app_run)] if app_run else []) + ([Path(run_dir)] if run_dir else [])
    for top in tops:   # the logs that matter first: a record also holds a hundred build logs (MEASURED on the test VM)
        for name in ('stderr.log', 'server.log', 'stdout.log', 'run-sh.log'):
            take(top / name)
    for top in tops:
        try:
            entries = sorted(top.iterdir())
        except OSError:
            continue
        for p in entries:
            if p.name.endswith(('-compile.stderr', '-link.stderr', '-compile.stdout', '-link.stdout')):
                continue   # the runtime's build steps: no component that writes limit lines
            if p.name.endswith(('.log', '.stderr', '.out')):
                take(p)
            elif p.name.startswith(('server-g', 'frames-logs', 'gen-')) and not p.is_symlink() and p.is_dir():
                try:
                    for q in sorted(p.iterdir()):
                        if q.name.endswith(('.log', '.stderr', '.out')):
                            take(q)
                except OSError:
                    pass
    for p in services(run_dir, frames).values():
        take(Path(p))
    return out


def _scan_limit_file(path, start, budget):
    """the limit lines of one file from byte `start`: (rows, the offset to go on from, bytes read)"""
    rows, pos, used = [], start, 0
    fd = open_guest_file(path)   # no TOCTOU follow of a symlink swapped in after take()'s lstat; a FIFO never blocks
    if fd is None:
        return rows, pos, used
    try:
        with os.fdopen(fd, 'rb') as f:
            f.seek(start)
            carry = b''
            while used < budget:
                block = f.read(1 << 20)
                if not block:
                    break
                used += len(block)
                buf = carry + block
                at = buf.find(LIMIT_MARK)
                while at >= 0:
                    end = buf.find(b'\n', at)
                    if end < 0:
                        break   # the line is not whole yet
                    row = parse_limit_line(buf[at:end])
                    if row:
                        rows.append(row)
                    at = buf.find(LIMIT_MARK, end)
                if at >= 0:
                    keep = len(buf) - at   # a started line: read it again with the next block (or the next call)
                    carry = buf[at:] if keep <= LIMIT_LINE_MAX else b''
                else:
                    carry = buf[-len(LIMIT_MARK):]   # the mark may be cut in two
                pos = f.tell() - len(carry)
    except OSError:
        pass
    return rows, pos, used


def limit_rows(files, cache=None, tag=None):
    """every limit line in these logs. cache = a JSON file that keeps the rows and each file's offset (so `status` reads only
    what was written since the last call); it is rewritten when it can be, and ignored when it does not fit the files."""
    state = _json(cache) if cache else None
    state = state if isinstance(state, dict) and isinstance(state.get('files'), dict) and isinstance(state.get('rows'), list) \
        and state.get('tag') == tag else {'files': {}, 'rows': []}   # tag = the run the cache is of: another run starts empty
    rows, offsets, budget, changed = list(state['rows'])[:LIMIT_ROWS_MAX], {}, LIMIT_SCAN_BYTES, False
    for p in files:
        try:
            st = os.stat(p)
        except OSError:
            continue
        was = state['files'].get(str(p))
        start = was[1] if isinstance(was, list) and len(was) == 2 and was[0] == st.st_ino and isinstance(was[1], int) and 0 <= was[1] <= st.st_size else 0
        if was and start == 0 and was[1]:   # the file was replaced or cut: its old rows cannot be told apart, start over
            return _rescan(files, cache, tag)
        new, pos, used = _scan_limit_file(p, start, budget) if st.st_size > start else ([], start, 0)
        budget -= used
        for r in new:
            if len(rows) < LIMIT_ROWS_MAX:
                rows.append(dict(r, file=os.path.basename(str(p))))
        changed = changed or pos != start or str(p) not in state['files']
        offsets[str(p)] = [st.st_ino, pos]
    if cache and changed:
        try:
            tmp = '%s.%d.tmp' % (cache, os.getpid())
            with open(tmp, 'w') as f:
                json.dump({'tag': tag, 'files': offsets, 'rows': rows}, f)
            os.replace(tmp, cache)
        except OSError:
            pass
    return rows


def _rescan(files, cache, tag=None):
    try:
        os.unlink(cache)
    except (OSError, TypeError):
        pass
    return limit_rows(files, cache, tag)


def limits_hit(rows):
    """the rows as one entry per limit, hits first (most hits first), then the limits a run only came near (high-water).
    n in a line is that process's total so far, so a limit's count = the sum over processes of the largest n seen."""
    by = {}
    for r in rows:
        e = by.setdefault(r['name'], {'per_pid': {}, 'near': {}, 'first': None, 'last': r})
        side = e['near'] if r['action'] == NEAR else e['per_pid']
        key = (r.get('pid'), r.get('proc'))
        if key not in side or (r['n'] or 0) >= (side[key]['n'] or 0):
            side[key] = r
        if r['action'] != NEAR and (e['first'] is None or (r['t_us'] is not None and (e['first']['t_us'] is None or r['t_us'] < e['first']['t_us']))):
            e['first'] = r
    out = []
    for name, e in by.items():
        hit = bool(e['per_pid'])
        side = e['per_pid'] if hit else e['near']
        rs = list(side.values())
        top = max(rs, key=lambda r: (r['n'] or 0, r['value'] or 0))
        owner, what, means = LIMITS.get(name, (top['lane'] or 'unknown', 'a fixed bound of the Frostline layer (not in this kit\'s registry)', None))
        first = e['first'] or top
        out.append({'name': name, 'hit': hit, 'action': top['action'], 'count': sum(r['n'] or 1 for r in rs) if hit else 0,
                    'value': max((r['value'] for r in rs if r['value'] is not None), default=None), 'limit': top['limit'], 'real': top['real'] or None,
                    'proc': top['proc'] or None, 'pid': top['pid'], 'processes': len(rs), 'first_t_us': first['t_us'],
                    'owner': owner, 'what': what, 'means': means, 'log': top.get('file')})
    out.sort(key=lambda x: (not x['hit'], -x['count'], x['name']))
    return out


def limit_text(e):
    """one plain line for a limit entry"""
    if e['name'] == 'guest-confinement-setup':
        return 'NOT STARTED %s: guest-confinement-setup failed (Linux error %s); %s' % (
            e['proc'] or 'pid %s' % e['pid'], e['value'], e['means'])
    if e['hit']:
        return 'LIMIT HIT %s: %s %s at %s of %s (real system: %s), %d time%s in %s%s' % (
            e['name'], e['what'], e['action'], e['value'], e['limit'], e['real'] or 'not stated', e['count'], '' if e['count'] == 1 else 's',
            e['proc'] or 'pid %s' % e['pid'], '; ' + e['means'] if e['means'] else '')
    return 'near a limit %s: %s reached %s of %s in %s (75 %% mark, nothing refused)' % (e['name'], e['what'], e['value'], e['limit'], e['proc'] or 'pid %s' % e['pid'])


def _cgroup_module():
    try:
        import frostline_cgroup
        return frostline_cgroup
    except Exception:
        return None


def recorded_cgroup(path):
    """the `cgroup` record of a result.json or unit-cgroup.json: None when the file is missing, not JSON, or JSON
    that is not an object (a list or a string must not break `run show`, `status` or `doctor`)"""
    rec = read_guest_json(path) if os.path.basename(str(path)) == 'result.json' else _json(path)   # result.json: device-rewritable
    return rec.get('cgroup') if isinstance(rec, dict) else None


def _own_file(path, cap):
    """up to CAP + 1 bytes of PATH if it is a regular file this uid owns, else None: no link followed, no FIFO waited on (as Go)"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except (OSError, TypeError, ValueError):
        return None
    try:
        st = os.fstat(fd)
        return os.read(fd, cap + 1) if stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() else None
    finally:
        os.close(fd)


def own_text(path, cap=1 << 20):
    """the first CAP bytes of PATH as text by _own_file's rules (a regular file this uid owns, no link, no FIFO waited on), or None"""
    return None if (b := _own_file(path, cap)) is None else b[:cap].decode(errors='replace')


def unit_record(s) -> str:
    """the unit-cgroup.json of session S's own controller (ExecStopPost writes it before --collect), or '': SEC-2632 F1, the
    controller of the unit the supervisor recorded (frostline_launch.launch_controller), never what RUN/run/launch.stdout names"""
    import frostline_launch as FLA
    found = FLA.launch_controller(FLA.state_root(), launch_unit(s) if isinstance(s, dict) else None)
    return os.path.join(found[0], 'unit-cgroup.json') if found else ''


def controller_cgroup(s=None):
    """the `cgroup` record of session S's own unit-cgroup.json (unit_record), read through its controller's descriptor (SEC-2668
    NIT-4), or None. Only the stop hook writes one, and only there: one in the run folder was planted."""
    import frostline_launch as FLA
    rec = FLA.controller_json(FLA.state_root(), launch_unit(s) if isinstance(s, dict) else None, 'unit-cgroup.json')
    return rec.get('cgroup') if isinstance(rec, dict) else None


CGROUP_FS = '/sys/fs/cgroup'
OOM_REASON = 'out of memory: the kernel ended the whole device at a memory ceiling (frostline limits shows yours)'
ENDED_REASON = 'the launch ended before its bound: its unit stopped (run show says how)'


def unit_ended(s: dict, update: Callable[..., None]) -> bool:
    """the launch unit stopped (ExecStopPost wrote its record) while the session is ready, before its bound: run.sh would wait
    on the bound with nothing to serve and the device would list as ready. True, with ENDED_REASON, ends the session now.
    A relaunch changes nothing of that: it starts the app again inside the same unit, so none comes once the unit stopped (a phone
    whose server died in the middle of one stayed `relaunching`, and `down` waited 200 s for a monitor that nobody had told)."""
    if s.get('state') not in ('ready', 'relaunching') or time.time() >= (s.get('bound_end') or float('inf')) or not ((rec := unit_record(s)) and os.path.lexists(rec)):
        return False
    # a recorded app exit, a dead server or a relaunch that brought no app keeps _supervise_end's own reason (end_reason)
    if s['state'] == 'ready' and not s.get('app_exit') and not server_death(s.get('app_run')):
        update(reason=ENDED_REASON)
    return True


def unit_oom(s, update) -> bool:
    """DESIGN-team-mem: a memory kill ends a whole device unit (OOMPolicy=kill) while run.sh waits on its bound. True once the
    unit's cgroup or its stop record counts a kernel OOM kill, or the record says oom-kill (systemd may record the group
    kill as `signal`); the session then takes OOM_REASON and its supervisor stops it."""
    import frostline_launch as FLA
    found, module, unit, uid = FLA.controller_json(FLA.state_root(), launch_unit(s), 'unit-cgroup.json'), _cgroup_module(), launch_unit(s), os.getuid()
    # the unit's own count while its cgroup is there: systemd can SIGKILL the hook that writes the record (lab 12-10)
    app = f'{CGROUP_FS}/user.slice/user-{uid}.slice/user@{uid}.service/app.slice'
    cg = f'{app}/app-frostline.slice/{unit}.service'   # launch.py DEVICE_SLICE
    if unit and not os.path.isdir(cg) and os.path.isdir(f'{app}/{unit}.service'):
        cg = f'{app}/{unit}.service'   # a unit an older kit launched
    live = _own_file(cg + '/memory.events', 4096) if unit else None
    try:
        rec = found if isinstance(found, dict) else {}
        cg_rec = {'files': {'memory.events': live.decode()}} if live else rec.get('cgroup')
        oom = rec.get('service_result') == 'oom-kill' or (module and module.counters(cg_rec)['memory']['oom_kill'] > 0)
    except (ValueError, AttributeError, TypeError):   # not JSON, or not the record's shape
        oom = False
    if oom and live and found is None:   # root 12-10: no record, so the unit's counters go in its place (never over one, via a link or into a FIFO)
        FLA.create_controller_file(FLA.state_root(), unit, 'unit-cgroup.json', json.dumps(
            {'cgroup': {'unit': unit + '.service', 'files': module.read_dir(cg)}, 'note': SAVED_NOTE}).encode())
    if oom:
        update(reason=OOM_REASON)
    return bool(oom)


SAVED_NOTE = 'counters saved by the supervisor at the memory kill: the stop hook wrote no record'


def cgroup_rows(cgroup, source='result.json'):
    """the limit rows a recorded unit cgroup accounting implies ([] when none was recorded, or the module is not here):
    rows 9 and 12, kept with the record so `run show` and `doctor` read them like any other limit line"""
    module = _cgroup_module()
    if module is None or not isinstance(cgroup, dict):
        return []
    try:
        return list(module.rows(cgroup, source=source))
    except TypeError:
        try:
            return list(module.rows(cgroup))
        except Exception:
            return []
    except Exception:
        return []


def run_limits(run_dir, app_run=None, frames=None, cache=None, s=None):
    """the limits a run hit or came near, for run show, status and doctor: [] when none. cache = a file outside the run
    record (status keeps one per session, so a live device's logs are read once, not on every call)"""
    rows = limit_rows(limit_log_files(run_dir, app_run, frames), cache, tag=str(run_dir))
    if app_run:
        rows = rows + cgroup_rows(recorded_cgroup(Path(app_run) / 'result.json'), source='result.json')
    rows = rows + cgroup_rows(controller_cgroup(s), source='unit-cgroup.json')
    return limits_hit(rows)


# ---------------------------------------------------------------------------------------------------- logs

HELPER_LOG_SKIP = ('stderr.log', 'app.stderr')   # the app's own log is `logs --native`
HELPER_LOG_CAP = 256 << 10


def helper_logs(app_run):
    """the launch helpers' own stderr files in an app run (dns-sd.stderr, ...): {name: path}, empty ones left out"""
    out = {}
    try:
        for p in Path(app_run).iterdir():
            if p.name.endswith('.stderr') and p.name not in HELPER_LOG_SKIP and p.is_file() and not p.is_symlink() \
                    and SERVICE_NAME.fullmatch(p.name[:-len('.stderr')]) and p.stat().st_size:
                out[p.name[:-len('.stderr')]] = p
    except (OSError, TypeError):
        pass
    return out


def keep_helper_logs(app_run, dest):
    """copy the last HELPER_LOG_CAP bytes of each helper log into DEST (RUN/frames-logs), 0600 -> the names kept"""
    kept = []
    for name, p in sorted(helper_logs(app_run).items()):
        data = read_guest_file(p, HELPER_LOG_CAP, tail=True)   # SEC-2516 F4: from the fd that was checked, never reopened by name
        if not data:
            continue
        try:
            Path(dest).mkdir(parents=True, exist_ok=True)
            fd = os.open(str(Path(dest) / (name + '.stderr')), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'wb') as f:
                f.write(data)
            kept.append(name)
        except OSError:
            continue
    return kept


def services(run_dir, frames=None, app_run=None):
    """the device's service logs a run has: {name: path}. Live device: PREFIX/frames/NAME.stderr; after down:
    RUN/frames-logs/NAME.stderr (kept by the supervisor; kits before that keep none)"""
    out = dict(helper_logs(app_run)) if app_run else {}   # a launch helper that failed: its log in the app run
    for d in ([Path(run_dir) / 'frames-logs'] if run_dir else []) + ([Path(frames)] if frames else []):
        try:
            for p in d.iterdir():
                if p.name.endswith('.stderr') and p.is_file() and not p.is_symlink():
                    out[p.name[:-len('.stderr')]] = p   # a live device's file wins (it is listed last)
        except OSError:
            continue
    return out
