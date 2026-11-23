#!/bin/bash
# Darling D256-D260 box probe (lane darling-identity): run a REAL darlingserver and raw RPC clients in one unprivileged pid
# namespace and say, per identity hole, whether the server lets it through.
#   run_dserver_identity_probe.sh DARLINGSERVER [LOG]      exit 0 = every hole closed and the identity call present
# Needs gcc, unshare (util-linux) and unprivileged user namespaces; no device, no kit state, no root. Runs only processes it
# starts (its own darlingserver in a temporary prefix). On a shared lab: root's go first (exploit probes).
# Before the series (shipped core): expect D256/D257/D258/D259 OPEN and D260 ABSENT. After (c4idcore.sh core): all CLOSED, PRESENT.
set -u
DS=$(readlink -f "${1:?darlingserver}"); LOG=${2:-/dev/null}; D=$(cd "$(dirname "$0")" && pwd)
W=$(mktemp -d /tmp/dsid.XXXXXX); trap 'rm -rf "$W"' EXIT   # short: the socket path must fit sun_path
gcc -O1 -Wall -o "$W/probe" "$D/dserver_identity_probe.c" || exit 2
mkdir -p "$W/p"; ulimit -c 0
timeout 300 unshare -Urpf --mount-proc "$W/probe" "$DS" "$W/p" > "$W/rows" 2> "$W/server.log"; rc=$?
cat "$W/rows"; cat "$W/rows" "$W/server.log" >> "$LOG"
grep -q '^ROW done=1' "$W/rows" || { echo "PROBE FAILED rc=$rc"; tail -5 "$W/server.log"; exit 3; }
python3 -I - "$W/rows" <<'EOF'
import re, sys
rows = dict(re.match(r'ROW (\w+)=(.*)', l).groups() for l in open(sys.argv[1]) if l.startswith('ROW '))
first = lambda k: rows.get(k, '').split()[0] if rows.get(k) else ''
num = lambda k, f: int(re.search(f + r'=(-?\d+)', 'x ' + rows.get(k, '')).group(1)) if re.search(f + r'=(-?\d+)', 'x ' + rows.get(k, '')) else None
v = {}
v['D256 ghost pid'] = 'OPEN' if first('ghost_checkin') == 'ok' and (first('ghost_listed') == '1' or first('ghost_victim_checkin') != 'ok') else \
    ('CLOSED' if first('ghost_checkin') == 'dropped' and first('ghost_victim_checkin') == 'ok' else 'UNCLEAR')
v['D258 foreign thread'] = 'OPEN' if first('alias_call') == 'ok' and first('alias_in_victim_space') == '1' else \
    ('CLOSED' if first('alias_call') == 'dropped' and first('alias_victim_still_answered') == 'ok' else 'UNCLEAR')
kr = int(first('tfp_stranger_kr'))
v['D259 task_for_pid'] = 'OPEN' if kr == 0 else ('CLOSED' if kr == 5 and first('tfp_own_child_kr') == '0' and first('tfp_self_kr') == '0' else 'UNCLEAR')
v['D257 stale entry'] = 'OPEN' if first('stale_inherited') == '1' else \
    ('CLOSED' if first('stale_entry_after_death') == '0' and first('stale_reuse_checkin') == 'ok' and first('stale_inherited') == '0' else 'UNCLEAR')
v['D260 identity call'] = 'ABSENT' if first('query_live') == 'dropped' else \
    ('PRESENT' if first('query_live') == 'ok' and num('query_live', 'val5_is_pid') == 1 and first('query_not_checked_in_code') == '-11'
     and first('query_reused_code') == '0' else 'UNCLEAR')
for k, s in v.items():
    print('VERDICT %-20s %s' % (k, s))
bad = [k for k, s in v.items() if s not in ('CLOSED', 'PRESENT')]
print('HOLES open or unclear: ' + (', '.join(bad) if bad else 'none'))
sys.exit(1 if bad else 0)
EOF
