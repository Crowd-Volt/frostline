#!/bin/bash
set -euo pipefail
config=${1:?offline DNS configuration}
shift
/usr/sbin/dnsmasq --keep-in-foreground --conf-file="$config" &
dns_pid=$!
for _ in $(seq 1 40); do
    kill -0 "$dns_pid" 2>/dev/null || break
    if (: >/dev/tcp/127.0.0.1/15353) 2>/dev/null && kill -0 "$dns_pid" 2>/dev/null; then
        # The resolver stays in this systemd service cgroup until the board exits.
        exec "$@"
    fi
    sleep 0.05
done
echo 'board fixture DNS did not start' >&2
exit 1
