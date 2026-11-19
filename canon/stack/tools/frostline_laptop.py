#!/usr/bin/env python3
"""frostline client (lab 4, 2026-11-18): put the laptop client on a Mac or Linux laptop in one command, no repo checkout.

The box ships the client (stack/remote/frostline, python3 stdlib only) and hands it out:

  frostline client                 the one command to run on your laptop, for this box and your account
  frostline client --script        a POSIX sh installer with the client inside (sha256 checked), meant for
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


def target():
    """USER@HOST as the laptop reaches this box (the same rule as the MCP line)"""
    import frostline_human as H
    user = os.environ.get('FROSTLINE_CALLER') or os.environ.get('SUDO_USER') or os.environ.get('USER') or 'you'
    return '%s@%s' % ('you' if user == 'frostline' else user, H.connect_host())


def context_name(host):
    n = re.sub(r'[^A-Za-z0-9_.-]', '-', host.split('@')[-1].split(':')[0]).strip('-.') or 'box'
    return n[:63]


SCRIPT = r'''#!/bin/sh
# Frostline laptop client %(version)s, handed out by %(release)s. Installs one file; needs python3 and ssh.
set -eu
TARGET="${1:-}"
DEST="${FROSTLINE_BIN:-$HOME/.local/bin}"
command -v python3 >/dev/null 2>&1 || { echo "frostline client: python3 is missing (macOS: xcode-select --install)" >&2; exit 1; }
mkdir -p "$DEST"
TMP="$DEST/.frostline.$$"
trap 'rm -f "$TMP" "$TMP.b64"' EXIT
cat > "$TMP.b64" <<'FROSTLINE_CLIENT_B64'
%(b64)s
FROSTLINE_CLIENT_B64
python3 -c 'import base64, hashlib, sys
d = base64.b64decode(open(sys.argv[1], "rb").read())
if hashlib.sha256(d).hexdigest() != sys.argv[2]:
    sys.exit("frostline client: sha256 mismatch, nothing installed")
open(sys.argv[3], "wb").write(d)' "$TMP.b64" %(sha)s "$TMP"
chmod 755 "$TMP"
mv "$TMP" "$DEST/frostline"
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
        b64 = base64.b64encode(data).decode()
        sys.stdout.write(SCRIPT % {'version': ver, 'release': release or 'this box', 'b64': '\n'.join(b64[i:i + 76] for i in range(0, len(b64), 76)),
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
        print('On your laptop (Mac or Linux), one command:\n\n  %s\n\nIt installs ~/.local/bin/frostline (client %s, %d bytes, '
              'sha256 %s) and adds the context "%s".\nThen: frostline up settings   |   MCP: %s' % (
                  out['install'], out['version'], out['bytes'], out['sha256'][:12], out['context'], out['mcp']))
    else:
        print('%s\nnext: %s' % (out['message'], out['next']), file=sys.stderr)
    return code
