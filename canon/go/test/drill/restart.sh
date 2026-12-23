#!/usr/bin/env bash
# Restart drill (design §9, W1-core acceptance): frostline-core under systemd socket activation with N concurrent callers;
# the service is restarted R times while they call. Pass: zero refused connects. In-flight calls past the 5 s drain end
# outcome_unknown (exit 20, a started mutation: tap) or service_restarting (exit 22, a read: look).
# Runs the service as system units (the core requires a root-owned socket in a root-controlled directory and a root-owned
# caller policy, as installed) under the invoking user, and the callers as root (root is exempt from the per-uid connection
# cap; a member would get typed busy past 8). Needs sudo. Usage: restart.sh WORKDIR [CALLERS] [RESTARTS]
set -euo pipefail
work=$(realpath -m -- "${1:?usage: restart.sh WORKDIR [CALLERS] [RESTARTS]}")
callers=${2:-50}; restarts=${3:-3}
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd); go=$(cd "$here/../.." && pwd)
unit=frostline-core-drill
sock=/run/$unit/core.sock
policy=/etc/$unit/callers.json
me=$(id -un)
mkdir -p "$work/home/bin" "$work/home/stack/tools" "$work/state" "$work/logs"
ln -sfn "$go/../stack/tools/verbs" "$work/home/stack/tools/verbs"
cat > "$work/home/bin/frostline" <<'SH'
#!/bin/sh
case "$*" in *long*) trap 'exit 130' INT; sleep 60 & wait ;; esac
sleep 0.2; echo '{"ok":true}'
SH
chmod 0755 "$work/home/bin/frostline"
(cd "$go" && CGO_ENABLED=0 go build -trimpath -o "$work/frostline-core" ./cmd/frostline-core && go build -o "$work/callone" ./test/budget/callone)
sudo install -d -o root -g root -m 0755 /etc/$unit
printf '{"admin_uid":null,"users_gid":null,"svc_uid":%s}\n' "$(id -u)" | sudo tee "$policy.new" >/dev/null
sudo chmod 0644 "$policy.new"; sudo mv -f "$policy.new" "$policy"
sudo tee /etc/systemd/system/$unit.socket >/dev/null <<UNIT
[Socket]
ListenStream=$sock
SocketUser=root
SocketGroup=root
SocketMode=0666
DirectoryMode=0755
PassCredentials=yes
Backlog=4096
UNIT
sudo tee /etc/systemd/system/$unit.service >/dev/null <<UNIT
[Unit]
Requires=$unit.socket
After=$unit.socket
[Service]
Type=notify
NotifyAccess=main
User=$me
ExecStart=$work/frostline-core serve --home $work/home --state $work/state --callers $policy
WatchdogSec=300
TimeoutStopSec=15
KillMode=process
UNIT
sudo systemctl daemon-reload
sudo systemctl stop $unit.service $unit.socket 2>/dev/null || true
sudo systemctl start $unit.socket
deadline=$((SECONDS + 20 + restarts * 15))
# Each caller loops until the deadline: mostly short taps, every 10th a long look that a restart must end.
loop='i=0; while [ $SECONDS -lt '$deadline' ]; do i=$((i+1)); v=tap; a="{\"x\":1,\"y\":2}"; d=d$1
  if [ $((i % 10)) = 0 ]; then v=look; a="{}"; fi
  if [ $((i % 25)) = 0 ]; then v=tap; d=long$1; fi
  "$2" "$3" "$v" "$a" "$d" >/dev/null 2>&1; echo "$v $?" ; done'
sudo -v
for c in $(seq "$callers"); do
  sudo env SECONDS=$SECONDS bash -c "$loop" _ "$c" "$work/callone" "$sock" > "$work/logs/caller-$c.log" &
done
sleep 10
for r in $(seq "$restarts"); do
  t0=$(date +%s%N); sudo systemctl restart $unit.service; t1=$(date +%s%N)
  echo "restart $r took $(( (t1 - t0) / 1000000 )) ms"
  sleep 10
done
wait
sudo systemctl stop $unit.service $unit.socket
cat "$work"/logs/caller-*.log | sort | uniq -c | sort -rn
echo "refused connects (exit 70): $(cat "$work"/logs/caller-*.log | grep -c ' 70$' || true)"
