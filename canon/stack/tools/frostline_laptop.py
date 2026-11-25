#!/usr/bin/env python3
"""frostline client (lab 4, 2026-11-18): put the laptop client on a Mac or Linux laptop in one command, no repo checkout.

The box ships the client (stack/remote/frostline, python3 stdlib only) and hands it out:

  frostline client                 the one command to run on your laptop, for this box and your account
  frostline client --script        a sha256-checked POSIX installer for the client and shipped extensions, meant for
                                   `ssh YOU@BOX frostline client --script | sh -s ssh://YOU@BOX`
  frostline client --file          the client itself, on stdout

The installer writes $FROSTLINE_BIN/frostline (default ~/.local/bin/frostline), adds a context for the box when given one
(`frostline context add NAME ssh://YOU@BOX` probes the box once) and prints the MCP line that runs over the client.
After that every verb runs from the laptop: `frostline add ./My.app` uploads (resumable) and adds, `frostline up ./My.app`,
`frostline screenshot out.png`, `frostline flb run .`, `frostline mcp`.
"""
import base64
import hashlib
import json
import os
import re
import sys
from pathlib import Path


def kit_root():
    here = Path(__file__).resolve().parents[2]   # kit: <kit>/stack/tools ; repo: canon/stack/tools
    return here if (here / 'stack').is_dir() else Path(os.environ.get('FROSTLINE_HOME') or '/opt/frostline')


def client_path(root=None):
    root = Path(root) if root else kit_root()
    for p in (root / 'stack/remote/frostline', root / 'remote/frostline'):
        if p.is_file():
            return p
    return None


def client_version(data):
    m = re.search(rb"^CLIENT_VERSION = '([^']+)'", data, re.M)
    return m.group(1).decode() if m else '?'


def installer_payload(root: str | Path | None, client: bytes, release: str | None) -> bytes:
    from frostline_ext import MANIFEST_SUFFIX, MAX_MANIFEST_BYTES, NAME, parse_manifest

    root = Path(root) if root is not None else kit_root()
    inventory = root / 'stack/KIT-FILES.json'
    extension_files = {}
    legacy_files = []
    if inventory.is_file():
        files = json.loads(inventory.read_text())['files']
        verified = {}
        base = Path('libexec/frostline')
        for rel, digest in files.items():
            path = Path(rel)
            if not path.is_relative_to(base):
                continue
            if '..' in path.parts or any((root / part).is_symlink() for part in (path, *path.parents) if part.is_relative_to('libexec')):
                raise ValueError(f'invalid shipped extension path: {rel}')
            local = path.relative_to(base)
            name = str(local).removesuffix(MANIFEST_SUFFIX)
            is_manifest = name != str(local) and NAME.fullmatch(name)
            is_executable = len(local.parts) == 1 and local.name.startswith('frostline-')
            # Older installers included support files and used a longer manifest suffix.
            if is_manifest:
                legacy_files.append(name + '.extension.json')
            elif not is_executable:
                legacy_files.append(str(local))
            with (root / path).open('rb') as stream:
                if is_manifest:
                    data = stream.read(MAX_MANIFEST_BYTES + 1)
                else:
                    data = stream.read() if is_executable else None
                if data is None or (is_manifest and len(data) > MAX_MANIFEST_BYTES):
                    stream.seek(0)
                    observed = hashlib.file_digest(stream, 'sha256')
                else:
                    observed = hashlib.sha256(data)
            if observed.hexdigest() != digest:
                raise ValueError(f'shipped extension does not match kit: {rel}')
            if data is not None:
                verified[str(local)] = (data, digest)
        for manifest, (data, _) in verified.items():
            name = manifest.removesuffix(MANIFEST_SUFFIX)
            if name == manifest:
                continue
            try:
                public = parse_manifest(name, data)
            except ValueError:
                continue  # doctor reports malformed manifests on the box
            if public is None:
                continue
            filename = 'frostline-' + name
            if filename not in verified or not os.access(root / base / filename, os.X_OK):
                raise ValueError(f'shipped extension is missing or not executable: {base / filename}')
            binary, digest = verified[filename]
            extension_files[filename] = {'data': base64.b64encode(binary).decode(), 'sha256': digest, 'executable': True}
    return json.dumps({
        'release': release,
        'client': base64.b64encode(client).decode(),
        'extensions': extension_files,
        'legacy_files': sorted(legacy_files),
    }, sort_keys=True).encode()


def target():
    """USER@HOST as the laptop reaches this box (the same rule as the MCP line)"""
    import frostline_human as H
    user = os.environ.get('FROSTLINE_CALLER') or os.environ.get('SUDO_USER') or os.environ.get('USER') or 'you'
    return '%s@%s' % ('you' if user == 'frostline' else user, H.connect_host())


def context_name(host):
    n = re.sub(r'[^A-Za-z0-9_.-]', '-', host.split('@')[-1].split(':')[0]).strip('-.') or 'box'
    return n[:63]


SCRIPT = r'''#!/bin/sh
# Frostline laptop client %(version)s and shipped extensions.
set -eu
TARGET="${1:-}"
DEST="${FROSTLINE_BIN:-$HOME/.local/bin}"
command -v python3 >/dev/null 2>&1 || { echo "frostline client: python3 is missing (macOS: xcode-select --install)" >&2; exit 1; }
mkdir -p "$DEST"
TMP="$(mktemp "$DEST/.frostline.XXXXXX")"
trap 'rm -f "$TMP"' EXIT
cat > "$TMP" <<'FROSTLINE_CLIENT_B64'
%(b64)s
FROSTLINE_CLIENT_B64
python3 - "$TMP" %(payload_sha)s %(sha)s "$DEST" <<'FROSTLINE_INSTALL'
import base64
import hashlib
import json
import os
import re
import shlex
import stat
import sys
import tempfile
from pathlib import Path

def checked(data, digest):
    if hashlib.sha256(data).hexdigest() != digest:
        sys.exit("frostline client: sha256 mismatch, nothing installed")
    return data

def publish(path, data, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, pending = tempfile.mkstemp(prefix=".frostline-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            os.fchmod(output.fileno(), mode)
        os.replace(pending, path)
    finally:
        Path(pending).unlink(missing_ok=True)

def extension_path(name):
    path = Path(name)
    if not path.parts or path.is_absolute() or ".." in path.parts:
        sys.exit("frostline client: invalid extension path")
    return path

payload = json.loads(checked(base64.b64decode(Path(sys.argv[1]).read_bytes()), sys.argv[2]))
client = checked(base64.b64decode(payload["client"]), sys.argv[3])
root = Path.home() / ".local/libexec/frostline"
files = {}
for name, entry in payload["extensions"].items():
    path = extension_path(name)
    files[path] = (checked(base64.b64decode(entry["data"]), entry["sha256"]), entry)
try:
    root.mkdir(mode=0o755, parents=True, exist_ok=True)
    info = root.lstat()
except OSError as error:
    sys.exit(f"frostline client: cannot prepare {root}: {error.strerror}")
problem = f"frostline client: {root} must be a caller-owned directory with no group or other write permission"
if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
    sys.exit(problem)
if info.st_mode & 0o022:
    sys.exit(f"{problem}. Run chmod go-w {shlex.quote(str(root))} and retry.")
try:
    previous = json.loads((root / ".release.json").read_text())
except (OSError, ValueError):
    previous = {}
if not isinstance(previous, dict):
    previous = {}
previous_extensions = previous.get("extensions")
if "schema" not in previous and isinstance(previous_extensions, dict):
    legacy_paths = [extension_path(name) for name in payload.get("legacy_files", [])]
    for path in legacy_paths:
        if all(not (root / parent).is_symlink() for parent in path.parents):
            (root / path).unlink(missing_ok=True)
for path, (data, entry) in files.items():
    publish(root / path, data, 0o755 if entry["executable"] else 0o644)
inventory = {
    "schema": 2,
    "release": payload["release"],
    "extensions": {
        path.name.removeprefix("frostline-"): entry["sha256"]
        for path, (_, entry) in files.items()
        if len(path.parts) == 1 and path.name.startswith("frostline-") and entry["executable"]
    },
}
publish(root / ".release.json", json.dumps(inventory, sort_keys=True).encode(), 0o644)
if isinstance(previous_extensions, dict):
    for name in previous_extensions.keys() - inventory["extensions"].keys():
        if re.fullmatch(r"[a-z][a-z0-9-]{0,31}", name):
            (root / ("frostline-" + name)).unlink(missing_ok=True)
publish(Path(sys.argv[4]) / "frostline", client, 0o755)
FROSTLINE_INSTALL
echo "installed $DEST/frostline (client %(version)s, sha256 %(sha12)s)"
case ":$PATH:" in
  *":$DEST:"*) ;;
  *) echo "add it to PATH:  echo 'export PATH=\"$DEST:\$PATH\"' >> ~/.zprofile && export PATH=\"$DEST:\$PATH\"" ;;
esac
if [ -n "$TARGET" ]; then
  "$DEST/frostline" context add %(name)s "$TARGET"
  "$DEST/frostline" context use %(name)s
fi
echo "next:  frostline up settings      (or: frostline add ./MyApp.app && frostline up MyApp)"
echo "MCP:   $DEST/%(mcp_install)s"
'''


def run(argv, root=None, json_out=True, release=None):
    p = client_path(root)
    if not p:
        return _emit({'ok': False, 'cmd': 'client', 'error': 'not-in-kit', 'message': 'this kit has no laptop client (stack/remote/frostline)',
                      'next': 'install a kit that includes the laptop client'}, json_out, 1)
    data = p.read_bytes()
    sha, ver = hashlib.sha256(data).hexdigest(), client_version(data)
    import frostline_human as H
    t = target()
    mcp_install = H.mcp_install_line()
    name = context_name(t)
    one = 'ssh %s frostline client --script | sh -s ssh://%s' % (t, t)
    if '--file' in argv:
        sys.stdout.buffer.write(data)
        return 0
    if '--script' in argv:
        try:
            payload = installer_payload(root, data, release)
        except (OSError, ValueError, KeyError) as error:
            return _emit({'ok': False, 'cmd': 'client', 'error': 'verify',
                          'message': str(error), 'next': 'check the installed kit'}, json_out, 1)
        b64 = base64.b64encode(payload).decode()
        sys.stdout.write(SCRIPT % {'version': ver, 'b64': '\n'.join(b64[i:i + 76] for i in range(0, len(b64), 76)),
                                   'payload_sha': hashlib.sha256(payload).hexdigest(),
                                   'sha': sha, 'sha12': sha[:12], 'name': name, 'mcp_install': mcp_install})
        return 0
    return _emit({'ok': True, 'cmd': 'client', 'version': ver, 'sha256': sha, 'bytes': len(data), 'context': name,
                  'install': one, 'mcp': mcp_install,
                  'then': ['frostline up settings', 'frostline add ./MyApp.app', 'frostline screenshot out.png'],
                  'needs': 'python3 and ssh on the laptop; your ssh access to this box (Tailscale is enough)',
                  'next': 'run `install` on your laptop, not here'}, json_out, 0)


def _emit(out, json_out, code):
    if json_out:
        print(json.dumps(out))
    elif out.get('ok'):
        print('On your laptop (Mac or Linux), one command:\n\n  %s\n\nIt installs programs supplied by this box on your laptop. '
              'It installs ~/.local/bin/frostline (client %s, %d bytes, '
              'sha256 %s) and adds the context "%s".\nThen: frostline up settings   |   MCP: %s' % (
                  out['install'], out['version'], out['bytes'], out['sha256'][:12], out['context'], out['mcp']))
    else:
        print('%s\nnext: %s' % (out['message'], out['next']), file=sys.stderr)
    return code
