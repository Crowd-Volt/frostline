#!/usr/bin/env bash
# squat_team.sh: on a shared (team) box, another account's process on your view's port never gets your token.
#
# What it proves, as member A (the account that runs this script), against a second account B it makes for the run:
#   1. A's own server passes the page's proof (GET /v1/proof), as the page computes it (review/canvas/src/lib/proof.ts).
#   2. A stops its server; B listens on A's port: a squatter that answers every request, passes each /v1/proof on to the
#      address A's server listens on now (a relay), and logs every Authorization header it is sent.
#   3. `frostline view --listen 127.0.0.1:PORT` (A's old port, now B's) fails and prints no link.
#   4. `frostline view` (the port of last time is taken) starts on another port: its link is A's own server's, which passes
#      the proof; the squatter's answer fails the proof, its relay included (A's server answers another address's Host 421).
#   5. The squatter was never sent A's token, and A's token file was never read by B.
# It prints PASS or FAIL lines and ends with SQUAT PASS (exit 0) or SQUAT FAIL (exit 1). It never prints the token or a link.
#
# Run it on a lab VM in the team layout, as a member with a kit that has `frostline view`, sudo, and python3:
#   bash review/tests/link/squat_team.sh            # makes user fl-squat-<pid>, removes it at the end
#   SQUAT_USER=name bash review/tests/link/squat_team.sh   # use (and keep) an existing second account instead
# It leaves A's view server running on its new port; `frostline view --stop` ends it. It stops only the processes it
# started, by their exact PID.
set -u

FROSTLINE=${FROSTLINE:-frostline}
WORK=$(mktemp -d)                 # mode 700: A's helper and its notes; nothing in it holds the token
chmod 700 "$WORK"
MADE_USER=""
SQUAT_PID=""
B=${SQUAT_USER:-}
FAILS=0

say() { printf '%s\n' "$*"; }
pass() { say "PASS $*"; }
fail() { say "FAIL $*"; FAILS=$((FAILS + 1)); }

cleanup() {
  if [ -n "$SQUAT_PID" ]; then sudo -u "$B" kill "$SQUAT_PID" 2>/dev/null; fi
  if [ -n "$MADE_USER" ]; then sudo userdel -r "$MADE_USER" 2>/dev/null; fi
  rm -rf "$WORK"
}
trap cleanup EXIT

# the page's proof, as lib/proof.ts makes and checks it: prove.py BASE HOSTHDR -> exit 0 when the server there proves A's
# token, 3 when it does not, 4 when it did not answer. The token is read from A's own file, never printed
cat > "$WORK/prove.py" <<'PY'
import hashlib, hmac, http.client, json, os, sys
from pathlib import Path
base, host = sys.argv[1], sys.argv[2]
token = Path(os.path.expanduser('~/.config/frostline-canvas/token')).read_text().strip()
key = hmac.new(token.encode(), b'frostline-view id', hashlib.sha256).hexdigest()[:16]
nonce = os.urandom(16).hex()
h, _, p = base.rpartition(':')
try:
    c = http.client.HTTPConnection(h, int(p), timeout=10)
    c.request('GET', '/v1/proof?k=%s&n=%s' % (key, nonce), headers={'Host': host})
    r = c.getresponse()
    body = r.read()
except OSError:
    sys.exit(4)
want = hmac.new(token.encode(), ('frostline-view proof %s %s' % (host.lower(), nonce)).encode(), hashlib.sha256).hexdigest()
try:
    got = json.loads(body).get('proof')
except ValueError:
    got = None
sys.exit(0 if r.status == 200 and isinstance(got, str) and hmac.compare_digest(got, want) else 3)
PY

# the squatter, run as B: squat.py PORT RELAY LOG. It answers 200 to everything, relays /v1/proof to RELAY (HOST:PORT) with
# the asker's own Host header, and appends every Authorization header it is sent to LOG
cat > "$WORK/squat.py" <<'PY'
import http.client, os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
port, relay, log = int(sys.argv[1]), sys.argv[2], sys.argv[3]
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        auth = self.headers.get('Authorization')
        if auth:
            with open(log, 'a') as f: f.write(auth + '\n')
        body, code = b'{}', 200
        if self.path.startswith('/v1/proof') and relay:
            h, _, p = relay.rpartition(':')
            try:
                c = http.client.HTTPConnection(h, int(p), timeout=5)
                c.request('GET', self.path, headers={'Host': self.headers.get('Host', '')})
                r = c.getresponse(); body, code = r.read(), r.status
            except OSError:
                pass
        self.send_response(code); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    do_POST = do_GET
srv = ThreadingHTTPServer(('127.0.0.1', port), H)
with open(log + '.pid', 'w') as f: f.write(str(os.getpid()))
srv.serve_forever()
PY
chmod 755 "$WORK" "$WORK/squat.py"   # B runs the squatter from here; prove.py reads A's file, as A, and holds nothing

listen_of() { python3 -c 'import json,sys; print(json.load(sys.stdin)["listen"])'; }

# 1. A's own server passes the proof
out=$("$FROSTLINE" view --no-scene --json 2>/dev/null) || { say "FAIL frostline view did not start"; exit 1; }
LISTEN=$(printf '%s' "$out" | listen_of); unset out
PORT=${LISTEN##*:}
say "A's server on $LISTEN"
python3 "$WORK/prove.py" "$LISTEN" "$LISTEN"; [ $? -eq 0 ] && pass "A's own server proves A's token" || fail "A's own server did not prove A's token"

# 2. A stops; B squats A's port
"$FROSTLINE" view --stop >/dev/null 2>&1 || fail "frostline view --stop"
if [ -z "$B" ]; then
  B="fl-squat-$$"
  sudo useradd -m -s /bin/bash "$B" || { say "FAIL could not make user $B"; exit 1; }
  MADE_USER=$B
fi
SQUAT_LOG=$(sudo -u "$B" mktemp -d)/heard
sudo -u "$B" sh -c "python3 '$WORK/squat.py' $PORT '' '$SQUAT_LOG' >/dev/null 2>&1 &"
for _ in $(seq 50); do SQUAT_PID=$(sudo -u "$B" cat "$SQUAT_LOG.pid" 2>/dev/null) && [ -n "$SQUAT_PID" ] && break; sleep 0.1; done
[ -n "$SQUAT_PID" ] || { say "FAIL the squatter did not start"; exit 1; }
owner=$(ss -Htlnpe "sport = :$PORT" 2>/dev/null | grep -o 'uid:[0-9]*' | head -1)
say "port $PORT now held by $owner (B is uid $(id -u "$B"))"

# 3. asked for B's port, the verb fails and prints no link
out=$("$FROSTLINE" view --no-scene --listen "127.0.0.1:$PORT" --json 2>&1); rc=$?
case "$out" in *'#t='*) fail "the verb printed a link for B's port";; *) [ $rc -ne 0 ] && pass "the verb refuses B's port (exit $rc)" || fail "the verb did not fail on B's port";; esac
unset out

# 4. the verb's own pick: another port, A's own server
out=$("$FROSTLINE" view --no-scene --json 2>/dev/null) || fail "frostline view did not start on another port"
NEW=$(printf '%s' "$out" | listen_of 2>/dev/null); unset out
[ -n "$NEW" ] && [ "$NEW" != "$LISTEN" ] && pass "the verb moved to $NEW" || fail "the verb's link is on $NEW"
python3 "$WORK/prove.py" "$NEW" "$NEW"; [ $? -eq 0 ] && pass "A's new server proves A's token" || fail "A's new server did not prove A's token"
python3 "$WORK/prove.py" "$LISTEN" "$LISTEN"; rc=$?
[ $rc -eq 3 ] && pass "the squatter fails the page's proof" || fail "the squatter's proof: exit $rc (3 wanted)"
# the squatter again, now passing each proof question on to A's new server
sudo -u "$B" kill "$SQUAT_PID"; SQUAT_PID=""
sleep 0.5
sudo -u "$B" rm -f "$SQUAT_LOG.pid"
sudo -u "$B" sh -c "python3 '$WORK/squat.py' $PORT '$NEW' '$SQUAT_LOG' >/dev/null 2>&1 &"
for _ in $(seq 50); do SQUAT_PID=$(sudo -u "$B" cat "$SQUAT_LOG.pid" 2>/dev/null) && [ -n "$SQUAT_PID" ] && break; sleep 0.1; done
python3 "$WORK/prove.py" "$LISTEN" "$LISTEN"; rc=$?
[ $rc -eq 3 ] && pass "the squatter's relay to A's server fails the proof (421 for its Host)" || fail "the relay's proof: exit $rc (3 wanted)"

# 5. nothing reached B
if sudo -u "$B" test -s "$SQUAT_LOG"; then fail "the squatter was sent an Authorization header"; else pass "the squatter was sent no Authorization header"; fi
if sudo -u "$B" cat "$HOME/.config/frostline-canvas/token" >/dev/null 2>&1; then fail "B can read A's token file"; else pass "B cannot read A's token file"; fi

[ $FAILS -eq 0 ] && { say "SQUAT PASS"; exit 0; }
say "SQUAT FAIL ($FAILS)"
exit 1
