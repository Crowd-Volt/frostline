#!/usr/bin/env python3
"""frostline report (L4-0179): one scrubbed, audited .tar.gz bug bundle for a session or run.

`frostline report` bundles the last session (or `--run DIR` / `--run SID`) into a single .tar.gz a user can
send us by hand. It collects diagnostics, never uploads anything, and keeps the bundle below 25 MB by default.

What it puts in the bundle (under a `work` root named after the run):
  report.json        kit version/hash, host OS/kernel/CPU, free disk, setup --status --json
  session.json       the session record (scrubbed)
  run/               the run's own records and logs (agent-calls, timeline, phases, launch stdout/stderr, ...)
  shots/             the last N screenshots (downscaled if Pillow is present, capped)
  ui-tree.json       the ui-tree at failure (or the newest saved tree)
  flow/              flow/step logs (flow json + per-step transcript lines)
  crash/             crash reports (.ips, bounded) and doctor findings with top frames
  logs/              a scrubbed excerpt: the last 2,000 lines of stderr/system logs

Scrubbing is mandatory and is the same pass that powers the audit:
  * every known secret value (fixture secrets, --redact FILE, type --secret values if ever recorded) -> <redacted>
  * token / password / cookie / Authorization / API key / JWT / private key / email / public-IP shapes -> <redacted>
  * secure-field text: a ui-tree node marked secure keeps its keyed hash (vh) and bullets; plaintext is dropped
  * the existing Fl-… and frosty/labadmin shapes (scoreboard L4-0139/L4-0151)

After the archive is built, the same pass runs as an audit over the staging tree; if anything is left, the
archive is refused and removed. `value_hash` mirrors frostline.value_hash (L4-0175): HMAC-SHA256(key, text)[:16].

This module is importable on its own (the tests load it directly); it only needs frostline_config for paths.
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import frostline_config as FC   # noqa: E402
except Exception:   # noqa: BLE001 - a bare test may not resolve it; callers set env first
    FC = None

SECURE_DOT = '\u2022'
DEFAULT_MAX_MB = 25.0
LOG_TAIL_LINES = 2000
LOG_MAX_BYTES = 2 << 20
SHOTS_N = 6
SHOTS_MAX_MB = 4.0
SHOT_WIDTH = 402
# L4-0183: the display frame's shape (matching frostline.py SCREEN_W/SCREEN_H), so a report can turn the live
# frames/display.rgba of a stuck session into the PNG `frostline screenshot` refused to write while it launched.
FRAME_W = 402
FRAME_H = 874
FRAME_BYTES = FRAME_W * FRAME_H * 4


def value_hash(key, text):
    """The observer's vh (mirrors frostline.value_hash, L4-0175): HMAC-SHA256(key, text)[:16 hex]."""
    return hmac.new(key.encode(), text.encode('utf-8'), hashlib.sha256).hexdigest()[:16]


def _is_public_ip(octets):
    a, b = octets[0], octets[1]
    if a == 10 or a == 127:
        return False
    if a == 0 or a == 169:  # "0.x", link-local 169.254
        if a == 169 and b == 254:
            return False
        return a != 0 or any(octets)
    if a == 172 and 16 <= b <= 31:
        return False
    if a == 192 and b in (168, 0):
        return False
    return True


def _redact_email(m):
    raw = m.group(0).decode('utf-8', 'replace')
    host = raw.rsplit('@', 1)[-1].lower()
    if host.endswith(('.test', '.invalid')) or host in ('example.com', 'example.org', 'example.net'):
        return m.group(0)   # example/test addresses are not real
    return b'<redacted>'


def _redact_ip(m):
    raw = m.group(0).decode('utf-8', 'replace')
    if raw.replace('.', '').isdigit() and len(raw.split('.')) == 4:
        try:
            return m.group(0) if not _is_public_ip(tuple(int(x) for x in raw.split('.'))) else b'<redacted>'
        except ValueError:
            pass
    return m.group(0)   # e.g. "127.0.0.1": keep loopback, drop the rest in _is_public_ip


def _redact_assign(m, value=False):
    """Redact the value that follows a key = / key: / key= assignment, keeping the key name."""
    return m.group(0)


# ------------------------------------------------------------------------------------------------ the shapes
TOKEN_SHAPES = (
    rb'\bgh[pousr]_[A-Za-z0-9]{20,}\b',                                   # GitHub tokens
    rb'\bAKIA[0-9A-Z]{16}\b',                                             # AWS access key id
    rb'\bASIA[0-9A-Z]{16}\b',                                             # AWS temp access key id
    rb'\bAIza[0-9A-Za-z_-]{35}\b',                                        # Google API key
    rb'\bsk-[A-Za-z0-9_-]{20,}\b',                                        # OpenAI / Anthropic style
    rb'\bxox[baprs]-[A-Za-z0-9-]{10,}\b',                                  # Slack tokens
    rb'\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b',   # JWT (three segments)
    rb'\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b',                      # JWT (two segments)
    rb'(?i)authorization\s*:\s*(?:bearer\s+)?[A-Za-z0-9._~+/=-]{8,}',     # Authorization header (or its value)
    rb'(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}',                            # standalone Bearer token
    rb'-----BEGIN(?:[A-Z0-9 _-]+)?PRIVATE KEY-----.*?-----END(?:[A-Z0-9 _-]+)?PRIVATE KEY-----',   # PEM private key
    rb'(?i)\bcookie2?\s*:\s*[^\r\n]{1,4096}',                               # Cookie / Set-Cookie header values
    rb'(?<=://)[^\s/@:]{1,128}:[^\s/@]{1,256}(?=@)',                       # scheme://user:password@host
)

KEYS_RE = rb'(?i)\b(?:api[_-]?key|apikey|client[_-]?secret|secret[_-]?key|access[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|password|passwd|pwd|token|secret)\b'
# lane net-replay r2 (REVIEW-1285 pre-existing 1): no \b before the name, so FROSTLINE_NET_TOKEN=, APP_SECRET= and MY_API_KEY=
# (an underscore is a word character) are scrubbed too; a letter or digit next to the name still is not a match
ASSIGN_RE = rb'(?i)((?<![A-Za-z0-9])(?:api[_-]?key|apikey|client[_-]?secret|secret[_-]?key|access[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|password|passwd|pwd|token|secret)(?![A-Za-z0-9])["\']?\s*[:=]\s*)("[^"]{1,128}"|\'[^\']{1,128}\'|[^\s"\'&,;}\]]{1,128})'

EMAIL_RE = rb'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}'
IP_RE = rb'(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\d.])'

# scoreboard shapes (L4-0139 / L4-0149 / L4-0151)
SECRET_SHAPE = rb'Fl-[A-Za-z0-9_-]{12,}'
USER_SHAPE = rb'(?:frosty|labadmin)[0-9a-f]{6}(?:\.test|@frostline\.test|@lab\.invalid)?'


def _compile_shapes():
    out = []
    for p in TOKEN_SHAPES:
        out.append(re.compile(p, re.DOTALL))
    out.append(re.compile(SECRET_SHAPE))
    out.append(re.compile(USER_SHAPE))
    return out


TOKEN_RE = _compile_shapes()
ASSIGN_VALUE_RE = re.compile(ASSIGN_RE)


# lab 4 L4-0189 (dogfood 4.34 #10): internal names that must not reach a user's bundle, with their public spelling. The runner's
# run directory is STATE/demoapp-launch/r/ (the CLI prints STATE/launch/r/, a symlink to it); every path in run records, the
# session and the logs is rewritten. The audit refuses a bundle that still holds one (BANNED, in file contents or names).
INTERNAL_NAMES = ((re.compile(rb'(?i)demoapp-launch'), b'launch'),)
BANNED = (re.compile(r'(?i)demoapp-launch'),)


def neutral_names(data):
    for rx, public in INTERNAL_NAMES:
        data = rx.sub(public, data)
    return data


# lab 4 t86: before canon4.26 (and with FROSTLINE_TEXT_LOG=1) the observer logged a text field's content on its stderr line,
# secure fields included: `frostline-text-cmd n=3 verb=type status=ok responder=UITextField after=<the text> queued_ms=4`.
# Only the length form `<N chars>` and `<nil>` stay.
TEXT_CMD_AFTER_RE = re.compile(rb'(frostline-text-cmd [^\n]*?\bafter=)(?!<\d+ chars>(?: |$)|<nil>(?: |$)|<redacted>)([^\n]*?)( queued_ms=|$)',
                               re.MULTILINE)


def scrub_bytes(data, secrets=(), redact_ip_email=True):
    """Redact secret values and sensitive shapes from bytes. Returns the redacted bytes. Secrets may be str or bytes;
    the longest values are replaced first so a whole value is never masked by its own local part."""
    if not data:
        return data
    vals = sorted({_b(v) for v in secrets if v}, key=len, reverse=True)
    for v in vals:
        data = data.replace(v, b'<redacted>')
    data = TEXT_CMD_AFTER_RE.sub(lambda m: m.group(1) + b'<redacted>' + m.group(3), data)
    # key=value assignments: keep the key, redact the value (and re-run the bare-shape list inside the value)
    data = ASSIGN_VALUE_RE.sub(lambda m: m.group(1) + b'<redacted>', data)
    for rx in TOKEN_RE:
        data = rx.sub(b'<redacted>', data)
    if redact_ip_email:
        data = re.sub(EMAIL_RE, _redact_email, data)
        data = re.sub(IP_RE, _redact_ip, data)
    return neutral_names(data)


def _b(v):
    return v.encode('utf-8', 'surrogatepass') if isinstance(v, str) else bytes(v)


def scrub_text(text, secrets=()):
    """Convenience wrapper for str in, str out."""
    return scrub_bytes(text.encode('utf-8', 'surrogatepass'), secrets).decode('utf-8', 'surrogatepass')


def redact_secure_json_fields(data, key=b'value', flags=(b'secure', b'isSecure', b'secureTextEntry')):
    """Redact the plaintext of a secure ui-tree node (L4-0175/L4-0176 reuse): a node whose JSON object carries a
    secure marker keeps its bullets and its keyed hash (`vh`); a plaintext `"value":"..."` next to that marker is
    dropped. Operates on JSON text when it parses; otherwise returns the bytes unchanged."""
    try:
        obj = json.loads(data.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return data
    changed = _secure_walk(obj, flags)

    def _fix(node):
        pass

    return data if not changed else json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def _secure_walk(node, flags):
    changed = [False]

    def walk(n):
        if isinstance(n, dict):
            marked = any(str(n.get(f.decode(), '')) == 'True' or n.get(f.decode()) is True
                         for f in flags if isinstance(f, bytes))
            if marked and isinstance(n.get('value'), str):
                v = n['value']
                if v and set(v) != {SECURE_DOT} and not re.fullmatch(r'[0-9a-f]{16}', v):
                    n['value'] = '<redacted>'
                    changed[0] = True
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)

    walk(node)
    return changed[0]


# ------------------------------------------------------------------------------------------------ audit
SCRUB_SKIP = {'.png', '.jpg', '.jpeg', '.mp4', '.mov', '.raw', '.rgba', '.gz', '.zst', '.tar', '.tgz', '.wav'}


def audit_dir(root, secrets=()):
    """Count files that still hold a secret value or a sensitive shape after scrubbing (running the exact scrub pass
    again would change them). Returns {'files_with_values': N, 'paths': [...], 'bytes': M}. 0 means clean."""
    root = Path(root)
    found, nbytes = [], 0
    for d, dnames, names in os.walk(root):
        for n in dnames:   # L4-0189: a banned internal name in a directory name
            if any(rx.search(n) for rx in BANNED):
                found.append(str((Path(d) / n).relative_to(root)))
        for n in names:
            p = Path(d) / n
            if any(rx.search(n) for rx in BANNED):
                found.append(str(p.relative_to(root)))
                continue
            if p.suffix.lower() in SCRUB_SKIP or p.is_symlink():
                continue
            try:
                if p.stat().st_size > (1 << 30):
                    continue
                b = p.read_bytes()
                left = scrub_bytes(b, secrets)
                if left != b:   # a value or shape still here that the scrub would redact
                    found.append(str(p.relative_to(root)))
                    nbytes += p.stat().st_size
            except OSError:
                continue
    return {'files_with_values': len(found), 'paths': found[:50], 'bytes': nbytes}


def neutralize_dir(root):
    """L4-0189: rewrite INTERNAL_NAMES in every text file under ROOT (secrets are not touched here: the audit still refuses
    a copied file that holds one). Returns the number of files changed."""
    n = 0
    for d, _, names in os.walk(root):
        for name in names:
            p = Path(d) / name
            if p.suffix.lower() in SCRUB_SKIP or p.is_symlink():
                continue
            try:
                b = p.read_bytes()
                nb = neutral_names(b)
                if nb != b:
                    p.write_bytes(nb)
                    n += 1
            except OSError:
                continue
    return n


# ------------------------------------------------------------------------------------------------ collection
def _read_limited(path, lines=LOG_TAIL_LINES, max_bytes=LOG_MAX_BYTES):
    """The last `lines` complete lines of a text file, capped at `max_bytes`."""
    try:
        size = path.stat().st_size
        if size == 0:
            return ''
        with open(path, 'rb') as f:
            f.seek(max(0, size - max_bytes))
            data = f.read()
        text = data.decode('utf-8', 'replace')
        text = '\n'.join(text.splitlines()[-lines:])
        return text
    except OSError:
        return ''


def _scrubbed_copy(src, dst, secrets, lines=LOG_TAIL_LINES, max_bytes=LOG_MAX_BYTES):
    try:
        if src.suffix.lower() in SCRUB_SKIP:
            shutil.copy2(src, dst)
            return True
        text = _read_limited(src, lines, max_bytes)
        dst.write_text(scrub_text(text, secrets) if text else '', 'utf-8')
        return True
    except OSError:
        return False


def calls_for_report(text):
    """the call record as a bundle carries it (canon's audit of #695, F4): each row's command line without the text the
    caller typed for the app: `--app-arg` values are hidden and `type TEXT` keeps only its length. Rows that are not JSON
    stay as the scrubber left them."""
    try:
        import frostline_runs as FRU
    except ImportError:
        return ''   # no way to hide them: carry none
    out = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
            argv = row.get('argv')
        except (ValueError, AttributeError):
            out.append(line)
            continue
        if isinstance(argv, list):
            argv = FRU.safe_argv(argv) or []
            if argv[:1] == ['type']:
                for i in range(1, len(argv)):
                    if not argv[i].startswith('-') and argv[i - 1] != '--via':
                        argv[i] = '<%d chars>' % len(argv[i])
                        break
            row['argv'] = argv
        out.append(json.dumps(row, ensure_ascii=False, separators=(',', ':')))
    return '\n'.join(out) + ('\n' if out else '')


def host_info():
    out = {}
    try:
        rel = {}
        for line in Path('/etc/os-release').read_text(errors='replace').splitlines():
            if '=' in line and not line.startswith('#'):
                k, v = line.split('=', 1)
                if k in ('NAME', 'VERSION_ID', 'PRETTY_NAME', 'ID', 'ID_LIKE'):
                    rel[k] = v.strip('"')
        out['os'] = rel
    except OSError:
        out['os'] = None
    for name, path in (('kernel', '/proc/sys/kernel/osrelease'), ('hostname', '/proc/sys/kernel/hostname'), ('boot_id', '/proc/sys/kernel/random/boot_id')):
        try:
            out[name] = Path(path).read_text().strip() or None
        except OSError:
            out[name] = None
    try:
        out['arch'] = os.uname().machine
    except OSError:
        out['arch'] = None
    cpu = {}
    try:
        seen = 0
        model = None
        for line in Path('/proc/cpuinfo').read_text(errors='replace').splitlines():
            if line.startswith('processor'):
                seen += 1
            elif line.lower().startswith('model name') and model is None and ':' in line:
                model = line.split(':', 1)[1].strip()
            elif line.startswith('Hardware') and ':' in line:
                cpu.setdefault('hardware', line.split(':', 1)[1].strip())
        cpu['count'] = seen or os.cpu_count()
        cpu['model'] = model
    except OSError:
        cpu['count'] = os.cpu_count()
    out['cpu'] = cpu
    out['free_disk_gb'] = None
    state_dir = str(FC.resolve(export=False).state) if FC else '/tmp'
    for probe in ('/', state_dir):
        try:
            shutil.disk_usage(probe)
            out['free_disk_gb'] = round(shutil.disk_usage(probe).free / 1e9, 1)
            out['disk_probe'] = probe
            break
        except OSError:
            continue
    if FC:
        try:
            out['resources'] = FC.resources(FC.resolve(export=False))
        except Exception:   # noqa: BLE001
            out['resources'] = None
    return out


def kit_info():
    out = {}
    if not FC:
        return out
    cfg = FC.resolve(export=False)
    out['home'] = str(cfg.home)
    out['mode'] = cfg.mode
    out['state'] = str(cfg.state)
    recipe = cfg.stack / 'core.json'
    if recipe.is_file():
        try:
            out['recipe_sha256'] = hashlib.sha256(recipe.read_bytes()).hexdigest()
            core = json.loads(recipe.read_text())
            if isinstance(core.get('core'), dict) and core['core'].get('sha256'):
                out['core_sha256'] = core['core']['sha256']
        except (OSError, ValueError):
            pass
    manifest = cfg.home / 'KIT-MANIFEST.sha256'
    if manifest.is_file():
        try:
            out['kit_manifest_sha256'] = hashlib.sha256(manifest.read_bytes()).hexdigest()
        except OSError:
            pass
    receipt = cfg.stack / 'receipt.json'
    if receipt.is_file():
        try:
            out['receipt'] = json.loads(receipt.read_text())
        except (OSError, ValueError):
            pass
    return out


def setup_status():
    if not FC:
        return {'error': 'no config'}
    cfg = FC.resolve(export=False)
    setup = cfg.stack / 'tools' / 'frostline_setup.py'
    if not setup.is_file():
        return {'error': 'no frostline_setup.py'}
    env = dict(os.environ, OS_ACTIVITY_MODE='disable')
    try:
        p = subprocess.run([sys.executable, '-B', str(setup), '--status', '--json'],
                           capture_output=True, text=True, timeout=120, env=env)
        if p.returncode != 0:
            return {'error': 'setup --status exited %d' % p.returncode, 'stderr': p.stderr[-1000:]}
        line = p.stdout.strip().splitlines()[-1] if p.stdout.strip() else ''
        return json.loads(line) if line else {}
    except (subprocess.TimeoutExpired, ValueError, OSError) as e:
        return {'error': repr(e)[:200]}


def find_run(arg, cfg):
    """Resolve the target run directory from --run (a path or a session id) or the last session."""
    runs = cfg.runs
    if arg:
        p = Path(arg)
        if p.is_dir():
            return p
        if (runs / arg).is_dir():
            return runs / arg
        if (runs / arg).exists():
            return runs / arg
        return None
    try:
        s = json.loads((cfg.agent / 'session.json').read_text())
        r = Path(s.get('run') or '')
        if r.is_dir():
            return r
        return None
    except (OSError, ValueError, KeyError):
        pass
    dirs = [d for d in runs.iterdir() if d.is_dir() and not d.name.startswith('.')] if runs.is_dir() else []
    if not dirs:
        return None
    return max(dirs, key=lambda d: d.stat().st_mtime)


def read_session_record(cfg):
    try:
        return json.loads((cfg.agent / 'session.json').read_text())
    except (OSError, ValueError):
        return None


def session_for_run(cfg, run_dir):
    """The session record that belongs to `run_dir` (solo or any device), else None. A historical --run usually has none:
    each `up` overwrites the single session.json, so a scoreboard run's record is long gone; its own files are the source."""
    cands = [cfg.agent / 'session.json']
    devs = cfg.agent / 'devices'
    try:
        if devs.is_dir():
            cands += [p / 'session.json' for p in devs.iterdir() if p.is_dir()]
    except OSError:
        pass
    want = str(run_dir).rstrip('/')
    for c in cands:
        try:
            s = json.loads(c.read_text())
        except (OSError, ValueError):
            continue
        if s.get('run') and str(s['run']).rstrip('/') == want:
            return s
    return None


def collect_crash(run_dir, session, work):
    """crash/: .ips reports and the doctor's findings (reuse frostline doctor for top frames)."""
    crash = work / 'crash'
    crash.mkdir(parents=True, exist_ok=True)
    n_ips = 0
    roots = [run_dir]
    prefix = (session or {}).get('prefix')
    if prefix and Path(prefix).is_dir():
        roots.append(Path(prefix))
    for root in roots:
        for p in root.rglob('*.ips'):
            if n_ips >= 12:
                break
            try:
                if p.stat().st_size > (4 << 20):
                    continue
                shutil.copy2(p, crash / ('%d-%s' % (n_ips, p.name)))
                n_ips += 1
            except OSError:
                continue
    doctor_out = crash / 'doctor'
    do = Path(__file__).resolve().with_name('frostline_doctor.py')
    try:
        if do.is_file() and run_dir.is_dir():
            subprocess.run([sys.executable, '-B', str(do), str(run_dir), '-o', str(doctor_out)],
                           capture_output=True, text=True, timeout=300,
                           env=dict(os.environ, OS_ACTIVITY_MODE='disable'))
        doctor_json = doctor_out / 'doctor.json'
        if doctor_json.is_file():
            shutil.copy2(doctor_json, crash / 'doctor.json')
    except (subprocess.TimeoutExpired, OSError) as e:
        (crash / 'doctor-error.txt').write_text('doctor: %s\n' % repr(e)[:300])
    return n_ips


def collect_ui_tree(run_dir, session, work):
    """ui-tree.json at failure: a saved tree in the run, else a live snapshot, else the doctor's."""
    nodes = []
    try:
        tree = []
        for p in run_dir.rglob('*.json'):
            if 'tree' in p.name.lower():
                tree.append(p)
        if tree:
            newest = max(tree, key=lambda p: p.stat().st_mtime)
            data = Path(newest).read_bytes()
            (work / 'ui-tree.json').write_bytes(redact_secure_json_fields(data))
            return {'source': str(newest.name)}
    except OSError:
        pass
    # live snapshot (only when the app is up): re-invoke the CLI's ui-tree
    s = session or {}
    try:
        app_pid_file = Path((s.get('frames') or '')) / 'client-pid.txt'
        if app_pid_file.is_file() and int(app_pid_file.read_text().strip() or 0):
            cli = Path(__file__).resolve().with_name('frostline.py')
            p = subprocess.run([sys.executable, '-B', str(cli), 'ui-tree', '--json'],
                               capture_output=True, text=True, timeout=60,
                               env=dict(os.environ, OS_ACTIVITY_MODE='disable'))
            if p.returncode == 0 and p.stdout.strip():
                obj = json.loads(p.stdout.strip().splitlines()[-1])
                (work / 'ui-tree.json').write_text(json.dumps(obj, ensure_ascii=False))
                return {'source': 'live'}
    except (ValueError, OSError, subprocess.TimeoutExpired):
        pass
    # the tree at failure: the last ui-tree / find / tap-label in the transcript
    transcript = run_dir / 'agent-calls.jsonl'
    try:
        if transcript.is_file():
            last = None
            for line in _read_limited(transcript, LOG_TAIL_LINES, LOG_MAX_BYTES).splitlines():
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if (o.get('argv') or [None])[0] in ('ui-tree', 'find', 'tap-label') and isinstance(o.get('result'), dict) \
                        and 'nodes' in o.get('result', {}):
                    last = o['result']
            if last is not None:
                (work / 'ui-tree.json').write_text(json.dumps(last, ensure_ascii=False))
                return {'source': 'transcript'}
    except OSError:
        pass
    return {'source': 'unavailable'}


def collect_flow(run_dir, work):
    """flow/: the flow json files plus the transcript's flow/step lines."""
    flow = work / 'flow'
    flow.mkdir(parents=True, exist_ok=True)
    found = 0
    for p in sorted(run_dir.glob('*.json')):
        if 'flow' in p.name.lower():
            try:
                shutil.copy2(p, flow / p.name)
                found += 1
            except OSError:
                pass
    transcript = run_dir / 'agent-calls.jsonl'
    if transcript.is_file():
        keep = []
        for line in _read_limited(transcript, LOG_TAIL_LINES, LOG_MAX_BYTES).splitlines():
            try:
                o = json.loads(line)
            except ValueError:
                continue
            argv = o.get('argv') or []
            if argv and argv[0] in ('flow',) or 'flow' in str(o.get('result', {}).get('cmd', '')):
                keep.append(line)
        if keep:
            (flow / 'steps.jsonl').write_text('\n'.join(keep) + '\n')
    return found


def build_report(run_dir, out_dir, secrets=(), max_mb=DEFAULT_MAX_MB, shots=SHOTS_N, json_out=False, extra=None):
    """Build the bundle. Returns a result dict. Raises RuntimeError when the audit is not 0 (the archive is removed).
    lab 4 t86 (`frostline doctor --bundle`): RUN_DIR may be None (a machine that never launched: host facts only), and EXTRA
    maps file names to text written, scrubbed, under doctor/ (the host check and the run's doctor report)."""
    with tempfile.TemporaryDirectory(prefix='frostline-report-') as scratch:
        return _build_report(run_dir, out_dir, Path(scratch), secrets, max_mb, shots, extra)


def _build_report(run_dir, out_dir, scratch, secrets, max_mb, shots, extra):
    cfg = FC.resolve(export=False) if FC else None
    if run_dir is None:
        run_dir = scratch / 'no-run'
        run_dir.mkdir()
        session = None
    else:
        run_dir = Path(run_dir)
        session = session_for_run(cfg, run_dir) if cfg else None
    sid = run_dir.name
    stamp = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
    bundle = Path(out_dir) / ('frostline-report-%s-%s.tar.gz' % (sid, stamp))
    work = scratch / 'payload'
    work.mkdir()

    collected = {}
    try:
        # 1) metadata (kit/host/setup) -- all scrubbed before write
        report = {'generated_utc': stamp, 'run': str(run_dir), 'session': sid,
                  'kit': kit_info(), 'host': host_info(), 'setup_status': setup_status()}
        collected['kit_recipe_sha256'] = report['kit'].get('recipe_sha256')
        (work / 'report.json').write_text(scrub_text(json.dumps(report, ensure_ascii=False, indent=1), secrets))

        # 2) session record
        if session:
            (work / 'session.json').write_text(scrub_text(json.dumps(session, ensure_ascii=False, indent=1), secrets))

        # 3) run records and logs (scrubbed excerpts)
        runw = work / 'run'
        runw.mkdir(parents=True, exist_ok=True)
        for name in ('agent-calls.jsonl', 'supervisor.log', 'run-sh.log', 'stallsnap.log', 'sample.jsonl',
                     'boot.json', 'readahead-record.json', 'order-check.json', 'relaunches.jsonl', 'held-keys.json'):
            src = run_dir / name
            if src.is_file():
                _scrubbed_copy(src, runw / name, secrets)
                if name == 'agent-calls.jsonl':
                    try:
                        (runw / name).write_text(calls_for_report((runw / name).read_text('utf-8', 'replace')), 'utf-8')
                    except OSError:
                        (runw / name).unlink(missing_ok=True)   # never the unhidden copy
        for p in sorted((run_dir / 'run').glob('*')) if (run_dir / 'run').is_dir() else []:
            if p.is_file():
                _scrubbed_copy(p, runw / p.name, secrets)
        # doctor output (also collected under crash/)
        doctor = run_dir / 'doctor'
        if doctor.is_dir():
            d = work / 'doctor'
            d.mkdir(exist_ok=True)
            for p in doctor.iterdir():
                if p.is_file():
                    _scrubbed_copy(p, d / p.name, secrets)

        for name, text in (extra or {}).items():
            d = work / 'doctor'
            d.mkdir(exist_ok=True)
            (d / Path(name).name).write_bytes(scrub_bytes(_b(text), secrets))

        # 4) app/system log excerpt (last 2000 lines)
        logw = work / 'logs'
        logw.mkdir(parents=True, exist_ok=True)
        for src_name, dst_name in (('stderr.log', 'app-stderr.txt'), ('stdout.log', 'app-stdout.txt')):
            app_run = (session or {}).get('app_run')
            src = Path(app_run) / src_name if app_run else None
            if src and src.is_file():
                _scrubbed_copy(src, logw / dst_name, secrets)
        frames = (session or {}).get('frames')
        js = Path(frames) / 'frostline-js-console.log' if frames else None
        if js and js.is_file():
            _scrubbed_copy(js, logw / 'js-console.txt', secrets)

        # 5) screenshots (last N, downscaled/capped)
        shotw = work / 'shots'
        shotw.mkdir(parents=True, exist_ok=True)
        shot_src = run_dir / 'shots'
        n_shots = 0
        if shot_src.is_dir():
            pngs = sorted(shot_src.glob('*.png'), key=lambda p: p.stat().st_mtime, reverse=True)
            budget = int(SHOTS_MAX_MB * (1 << 20))
            for p in pngs[:shots]:
                if n_shots >= shots or budget <= 0:
                    break
                try:
                    data = _downscale_png(p.read_bytes())
                    (shotw / ('%02d-%s' % (n_shots, p.name))).write_bytes(data)
                    budget -= len(data)
                    n_shots += 1
                except OSError:
                    continue

        # 5b) the live launch frame: a session stuck before ready never got a saved shot (screenshot refuses while
        # launching, L4-0183), so include the current display frame as shots/live-<state>.png
        n_shots += collect_live_frame(session, shotw)

        # 6) ui-tree at failure
        tree = collect_ui_tree(run_dir, session, work)
        collected['ui_tree'] = tree

        # 7) flow/step logs
        collected['flow_files'] = collect_flow(run_dir, work)

        # 8) crash reports + doctor top frames
        collected['ips'] = collect_crash(run_dir, session, work)

        # 9) internal names out of every collected file (crash reports, doctor.json and flow files are copied as they are),
        # then audit the whole staging tree; refuse on any leftover
        neutralize_dir(work)
        audit = audit_dir(work, secrets)
        if audit['files_with_values']:
            raise RuntimeError('audit found %d file(s) with secret values/shapes: %s' %
                               (audit['files_with_values'], ', '.join(audit['paths'][:5])))

        # 10) archive, then check the size cap
        with tarfile.open(bundle, 'w:gz') as tf:
            tf.add(work, arcname=sid)
        size = bundle.stat().st_size
        if size > max_mb * (1 << 20):
            bundle.unlink()
            raise RuntimeError('bundle is %.1f MB (cap %.1f MB); reduce with --max-mb or fewer logs' %
                               (size / (1 << 20), max_mb))
        return {'ok': True, 'path': str(bundle), 'session': sid,
                'size_mb': round(size / (1 << 20), 2), 'bytes': size,
                'screenshots': n_shots, 'ips': collected['ips'], 'ui_tree': collected['ui_tree'],
                'files': sum(len(fs) for _, _, fs in os.walk(work)),
                'recipe_sha256': collected['kit_recipe_sha256'], 'audit_files_with_values': 0}
    except Exception:
        if bundle.exists():
            bundle.unlink()
        raise


def _downscale_png(data):
    """Downscale a screenshot PNG if Pillow is present (cap width SHOT_WIDTH); else return unchanged."""
    try:
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(data)).convert('RGB')
        if im.width > SHOT_WIDTH:
            h = max(1, int(im.height * SHOT_WIDTH / im.width))
            im = im.resize((SHOT_WIDTH, h), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, 'PNG', optimize=True)
        return buf.getvalue()
    except Exception:   # noqa: BLE001 - no PIL, keep original
        return data


def _frame_to_png(raw, w=FRAME_W, h=FRAME_H):
    from frostline_record import png
    return png(raw, w, h)


def collect_live_frame(session, shots_dir):
    """L4-0183: the current display frame of a session that never reached a ready screen. `frostline screenshot` refuses
    while a session is launching, so a stuck launch has no saved shot; the report captures the frame it missed. Covers a
    live non-ready session AND a session the supervisor marked ready(ui=false) (no first UI), the launch-stuck outcome.
    Returns 1 when a frame was added, else 0. The filename is live-<state> or live-<state>-no-first-ui."""
    st = (session or {}).get('state')
    if st in (None, 'ended', 'failed'):
        return 0
    stuck = not (session or {}).get('ui', True)   # ready with ui=false: a launch that never drew a first screen
    if st == 'ready' and not stuck:
        return 0   # a healthy ready session already saved its screenshots
    label = ('%s-no-first-ui' % st) if stuck else st
    frames = Path((session or {}).get('frames') or '')
    src = frames / 'display.rgba'
    # active-density r7: DisplayHost draws no frame while nobody consumes pixels, so a launch that drew a splash and then stuck
    # would hand over that first frame. Ask for the current tree; a request DisplayHost did not answer (it is wedged or gone)
    # still gives the last frame it drew, named as such.
    try:
        import frostline_demand as DEMAND
        served = DEMAND.fresh_frame(frames)['served']
    except (ImportError, OSError):
        served = False
    if not served:
        label += '-stale'
    try:
        raw = src.read_bytes()
    except OSError:
        return 0
    import frostline_devices as DEV
    fw, fh = DEV.screen_size(session, raw=raw)
    if len(raw) != fw * fh * 4:
        return 0
    try:
        (Path(shots_dir) / ('live-%s.png' % label)).write_bytes(_downscale_png(_frame_to_png(raw, fw, fh)))
        return 1
    except OSError:
        return 0


def run(a, *, run_dir):
    """CLI entry from frostline.py's cmd_report. `a` carries run/out/max_mb/shots/json."""
    if not FC:
        raise SystemExit('frostline report: no config (set FROSTLINE_HOME / FROSTLINE_STATE)')
    cfg = FC.resolve(export=False)
    if run_dir is None and not getattr(a, 'allow_no_run', False):
        raise FileNotFoundError('no session or run to report (--run DIR/SID, or run an app first)')
    secrets = gather_secrets(cfg, run_dir, getattr(a, 'redact', None))
    out_dir = Path(getattr(a, 'out', None) or '.')
    try:
        res = build_report(run_dir, out_dir, secrets, max_mb=getattr(a, 'max_mb', DEFAULT_MAX_MB),
                           shots=getattr(a, 'shots', SHOTS_N), extra=getattr(a, 'extra', None))
    except RuntimeError as e:
        return {'ok': False, 'error': 'audit', 'message': str(e), 'path': None}
    res['summary'] = human_summary(res)
    return res


def gather_secrets(cfg, run_dir, redact_file=None):
    """Known secret values to scrub: fixture secrets.json files (lab boxes), plus --redact FILE. Returns a set of str."""
    vals = set()
    fixtures = cfg.stack / 'scoreboard' / 'fixtures'
    if fixtures.is_dir():
        for p in fixtures.rglob('secrets.json'):
            try:
                obj = json.loads(p.read_text())
                if isinstance(obj, dict):
                    for v in obj.values():
                        if isinstance(v, str) and v:
                            vals.add(v)
            except (OSError, ValueError):
                continue
    if redact_file:
        try:
            obj = json.loads(Path(redact_file).read_text())
            if isinstance(obj, dict):
                vals.update(str(v) for v in obj.values() if v)
            elif isinstance(obj, list):
                vals.update(str(v) for v in obj if v)
        except (OSError, ValueError):
            pass
    return vals


def human_summary(res):
    return [
        'report  %s' % res['session'],
        '  bundle   %s' % res['path'],
        '  size     %.1f MB · %d screenshot%s' % (res['size_mb'], res['screenshots'], '' if res['screenshots'] == 1 else 's'),
        '  audit    0 secret values · %d crash report(s) · ui-tree %s' % (res['ips'], res['ui_tree']['source']),
        '  send     the .tar.gz yourself (report never uploads)',
    ]


JS_SECRET_RX = [(re.compile(r'(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}'), r'\1 <redacted>'),
                (re.compile(r'eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]*'), '<redacted-jwt>'),
                (re.compile(r'(?i)((?:access|refresh|id|auth|session|csrf|api|secret|private)?[_-]?(?:token|key|secret|password|passwd|pwd|cookie'
                            r'|authorization|signature|sig)["\']?\s*[:=]\s*["\']?)[^\s"\'&,;}]{4,}'), r'\1<redacted>'),
                (re.compile(r'[A-Za-z0-9+_=-]{40,}'), '<redacted>')]


def js_redact(text: str) -> str:
    """L4-0170: the same token filter the in-app sink applies, again at read time (older logs, rctlog rows from older kits)."""
    if not isinstance(text, str):
        return text
    for rx, sub in JS_SECRET_RX:
        text = rx.sub(sub, text)
    return text


def js_http_endpoint(url: object, secrets: tuple[bytes, ...] = ()) -> str | None:
    from urllib.parse import urlsplit, urlunsplit

    if not isinstance(url, str) or any(ord(c) < 32 or ord(c) == 127 for c in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    authority = parts.netloc.rsplit('@', 1)[-1]
    if parts.scheme not in ('http', 'https') or not authority:
        return None
    endpoint = urlunsplit((parts.scheme, authority, parts.path, '', ''))
    return js_redact(scrub_bytes(endpoint.encode('utf-8', 'replace'), secrets,
                                    redact_ip_email=False).decode('utf-8', 'replace'))


def js_log_matches(rx: re.Pattern[Any], row: dict[str, Any]) -> bool:
    request = ' '.join(row[k] for k in ('method', 'url') if k in row)
    return bool(rx.search(row['message']) or (request and rx.search(request)))


def drop_runtime_lines(out: dict[str, Any], runtime_line: re.Pattern[str]) -> dict[str, Any]:
    """DOGFOOD-1 #15: 188 of the last 400 native lines were the runtime's own (frostline-tick, linux-display ...). Without
    --grep and without --all, `logs --native` shows the app's lines and says how many runtime lines it left out."""
    kept = [line for line in out.get('lines') or [] if not (isinstance(line, str) and runtime_line.match(line))]
    n = len(out.get('lines') or []) - len(kept)
    if n:
        out = dict(out, lines=kept, count=len(kept), runtime_lines_hidden=n,
                   note=f'{n} runtime lines (frostline-*, linux-display, darling:) hidden: --all shows them, --grep RE searches them')
    return out


if __name__ == '__main__':
    ap = argparse.ArgumentParser(prog='frostline report')
    ap.add_argument('--run', help='run directory or session id (default: the last session)')
    ap.add_argument('--out', help='write the bundle into this directory (default: .)')
    ap.add_argument('--max-mb', type=float, default=DEFAULT_MAX_MB)
    ap.add_argument('--shots', type=int, default=SHOTS_N)
    ap.add_argument('--redact', help='optional JSON file of extra secret values to redact')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()
    if FC:
        FC.resolve()
    r = run(a)
    if a.json:
        print(json.dumps(r, ensure_ascii=False))
    else:
        print('\n'.join(r.get('summary') or human_summary(r)))
    sys.exit(0 if r.get('ok') else int(r.get('error') == 'audit') + 1)
