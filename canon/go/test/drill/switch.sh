#!/usr/bin/env bash
# Kit-switch drill (#1403 verification r3, item 1): the kit's REAL frostline-core units, rendered as install.sh renders them
# but under a drill name, lock and socket path, on systemd. While the switch lock exists neither unit starts, by hand or
# through the socket's dependency, and nothing answers on the socket; the hold also stops a running core. Once the lock is
# gone both start and a call is served. Needs sudo. Usage: switch.sh WORKDIR
set -euo pipefail
work=$(realpath -m -- "${1:?usage: switch.sh WORKDIR}")
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd); go=$(cd "$here/../.." && pwd); kit="$go/../stack/kit/systemd"
unit=frostline-core-switchdrill
lock=/etc/$unit/core-switch.lock
sock=/run/$unit/core.sock
policy=/etc/$unit/callers.json
me=$(id -un)
mkdir -p "$work/home/bin" "$work/home/stack/tools" "$work/state" "$work/libexec"
ln -sfn "$go/../stack/tools/verbs" "$work/home/stack/tools/verbs"
printf '#!/bin/sh\necho %s\n' "'{\"ok\":true}'" > "$work/home/bin/frostline"
chmod 0755 "$work/home/bin/frostline"
(cd "$go" && CGO_ENABLED=0 go build -trimpath -o "$work/libexec/frostline-core" ./cmd/frostline-core &&
  go build -o "$work/callone" ./test/budget/callone)
sudo install -d -o root -g root -m 0755 /etc/$unit
printf '{"admin_uid":null,"users_gid":null,"svc_uid":%s}\n' "$(id -u)" | sudo tee "$policy" >/dev/null
sudo chmod 0644 "$policy"
for f in socket service; do   # install.sh's CORE_UNITS_SH substitution, then the drill's names and paths
  sed -e "s|@SVC_USER@|$me|g" -e "s|@SVC_UID@|$(id -u)|g" -e "s|@PREFIX@|$work|g" \
      -e "s|/etc/frostline/core-switch.lock|$lock|g" -e "s|/run/frostline/core.sock|$sock|g" \
      -e "s|frostline-core\.socket|$unit.socket|g" \
      -e "s|^ExecStart=\(.*\) serve$|ExecStart=\1 serve --home $work/home --state $work/state --callers $policy|" \
      "$kit/frostline-core.$f" | sudo tee /etc/systemd/system/$unit.$f >/dev/null
done
grep -q "^ConditionPathExists=!$lock$" /etc/systemd/system/$unit.socket
grep -q "^ConditionPathExists=!$lock$" /etc/systemd/system/$unit.service
cleanup() {
  sudo systemctl stop $unit.service $unit.socket 2>/dev/null || true
  sudo rm -f /etc/systemd/system/$unit.socket /etc/systemd/system/$unit.service "$lock" "$policy"
  sudo rmdir /etc/$unit 2>/dev/null || true
  sudo systemctl daemon-reload
}
trap cleanup EXIT
sudo systemctl daemon-reload
sudo systemctl stop $unit.service $unit.socket 2>/dev/null || true
fail=0
check() { if "$@"; then echo "PASS $label"; else echo "FAIL $label"; fail=1; fi; }
inactive() { ! sudo systemctl is-active --quiet "$1"; }
served() { sudo "$work/callone" "$sock" tap '{"x":1,"y":2}' d1 >/dev/null 2>&1; }
hold() { sudo install -o root -g root -m 0644 /dev/null "$lock"; sudo systemctl stop $unit.socket $unit.service; }
# 1. A fresh switch: the lock exists, nothing ran yet.
hold
sudo systemctl start $unit.socket || true
label="locked: the socket does not start"; check inactive $unit.socket
label="locked: nothing listens"; check eval '! served'
sudo systemctl start $unit.service || true
label="locked: the service does not start"; check inactive $unit.service
# 2. Released: both start and a call is served.
sudo rm -f "$lock"
sudo systemctl start $unit.socket
label="released: a call is served (socket activation)"; check served
label="released: the service runs"; check sudo systemctl is-active --quiet $unit.service
# 3. Mid-switch, the core running: the hold stops it; no start, by hand or by a connection, brings it back.
hold
label="held: the running core stopped"; check inactive $unit.service
sudo systemctl start $unit.socket || true
sudo systemctl start $unit.service || true
label="held: a start by hand is refused"; check inactive $unit.service
label="held: a connection is refused"; check eval '! served'
label="held: the core stays down after the connection"; check inactive $unit.service
# 4. The switch ends.
sudo rm -f "$lock"
sudo systemctl start $unit.socket
label="after the switch: a call is served"; check served
exit $fail
