#!/bin/bash
set -euo pipefail
config=${1:?offline DNS configuration}
shift
/usr/sbin/dnsmasq --keep-in-foreground --conf-file="$config" &
dns_pid=$!
for _ in $(seq 1 40); do
    kill -0 "$dns_pid" 2>/dev/null || break
    if (: >/dev/tcp/127.0.0.1/15353) 2>/dev/null && kill -0 "$dns_pid" 2>/dev/null; then
        if [ -n "${FROSTLINE_BOARD_METRO_CACHE:-}" ]; then
            [ -d "$FROSTLINE_BOARD_METRO_CACHE" ] || { echo 'board Metro cache is missing' >&2; exit 1; }
            python3 -B "$(dirname "$0")/rn-packager.py" --port 18082 --cache "$FROSTLINE_BOARD_METRO_CACHE" &
            metro_pid=$!
            ready=0
            for _ in $(seq 1 40); do
                kill -0 "$metro_pid" 2>/dev/null || break
                if curl -fs --max-time 1 http://127.0.0.1:18082/status | grep -qx 'packager-status:running'; then
                    ready=1
                    break
                fi
                sleep 0.05
            done
            [ "$ready" = 1 ] || { echo 'board Metro replay did not start' >&2; exit 1; }
        fi
        # The resolver and Metro replay stay in this systemd service cgroup until the board exits.
        exec "$@"
    fi
    sleep 0.05
done
echo 'board fixture DNS did not start' >&2
exit 1
