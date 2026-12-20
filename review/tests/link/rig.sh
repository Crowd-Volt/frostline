#!/bin/bash
# rig.sh RTT_MS LOSS_PERCENT COMMAND...: run COMMAND as a browser's machine whose link to the canvas server has that round trip and
# that loss each way. All of it lives in network namespaces this script makes and that end with it: no interface of the machine
# is touched. Needs unprivileged user namespaces, iproute2, sch_netem. In COMMAND's world the server is 100.64.0.1: a tailnet
# address, as the edge listens on one only (-listen-tailnet) or on loopback; these namespaces reach no real tailnet.
#   LINK_VIA=edge|pipe   what stands between (pipe: a plain forward, as before)     LINK_SCROLL=1   a screen that never rests
#   LINK_LANES=4        connections for pictures
#   LINK_UPSTREAM=unix:PATH  a real canvas server instead of the stand-in (an `ssh -L PATH:127.0.0.1:7447 LAB`; the edge gives it
#                        Host LINK_UPSTREAM_HOST, 127.0.0.1:7447 by default); LINK_TOKEN_FILE is its token's
#   LINK_DOOR=9482       also let a browser of this machine in, over the same link: http://127.0.0.1:9482/
#   LINK_SCENE_RECS=F   the stand-in's `scene` plays this recording    LINK_CANVASKIT=DIR  CanvasKit for the drawn renderer
#   LINK_RATE=2mbit      the link's capacity too                                    LINK_REVIEW     the review folder to serve
# measure.mjs and smoke.mjs need PLAYWRIGHT_MODULES (the node_modules folder that holds playwright-core) and CHROME if Chrome is elsewhere.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
if [ "${LINK_INSIDE:-}" != 1 ]; then
    if [ -n "${LINK_DOOR:-}" ]; then
        LINK_DOOR_DIR=$(mktemp -d); export LINK_DOOR_DIR
        python3 "$here/pipe.py" "127.0.0.1:$LINK_DOOR" "$LINK_DOOR_DIR/door" & door=$!
        trap 'kill $door; rm -rf "$LINK_DOOR_DIR"' EXIT
        LINK_INSIDE=1 unshare -rn --kill-child --fork --pid --mount-proc bash "$0" "$@"
        exit $?
    fi
    LINK_INSIDE=1 exec unshare -rn --kill-child --fork --pid --mount-proc bash "$0" "$@"
fi
rtt=$1 loss=$2; shift 2
review=${LINK_REVIEW:-$(dirname "$(dirname "$here")")}
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
sysctl -qw net.ipv6.conf.all.disable_ipv6=1 net.ipv6.conf.default.disable_ipv6=1
ip link set lo up
ip link add srv0 type veth peer name cli0
unshare -n sleep infinity & far=$!
for _ in $(seq 100); do [ "$(readlink /proc/$far/ns/net)" != "$(readlink /proc/self/ns/net)" ] && break; sleep 0.02; done
ip link set cli0 netns $far
there() { nsenter -t $far -n "$@"; }
there sysctl -qw net.ipv6.conf.all.disable_ipv6=1
there ip link set lo up
shape() { echo netem delay $((rtt / 2))ms loss "$loss%" limit 20000 ${LINK_RATE:+rate $LINK_RATE}; }
ip addr add 100.64.0.1/24 dev srv0; there ip addr add 100.64.0.2/24 dev cli0
# a tunnel's packets: 1280 bytes each, every one lost or not by itself (no 64 KB super-packets)
ip link set srv0 mtu 1280 gso_max_segs 1 gso_max_size 1280 up; there ip link set cli0 mtu 1280 gso_max_segs 1 gso_max_size 1280 up
tc qdisc add dev srv0 root $(shape); there tc qdisc add dev cli0 root $(shape)
if [ -n "${LINK_UPSTREAM:-}" ]; then
    up=$LINK_UPSTREAM token=$LINK_TOKEN_FILE device=${LINK_DEVICE:-}
else
    up=127.0.0.1:7447 token=$tmp/token device=phone
    echo linktesttoken-linktesttoken > "$token"; chmod 600 "$token"
    cp "$here/device.py" "$tmp/frostline"; chmod +x "$tmp/frostline"
    python3 "$review/live/live.py" --listen 127.0.0.1:7447 --token-file "$token" --cli "$tmp/frostline" --allow-host 100.64.0.1:8482 \
        ${LINK_CANVASKIT:+--canvaskit "$LINK_CANVASKIT"} \
        ${LINK_DOOR:+--allow-host 127.0.0.1:$LINK_DOOR} > "$tmp/live.log" 2>&1 &
    for _ in $(seq 200); do curl -s -o /dev/null http://127.0.0.1:7447/ && break; sleep 0.05; done
fi
if [ "${LINK_VIA:-edge}" = pipe ]; then python3 "$here/pipe.py" 100.64.0.1:8482 "${up#unix:}" &
else "${LINK_EDGE:?the built review/edge}" -listen 100.64.0.1:8482 -listen-tailnet -upstream "$up" ${LINK_V:+-v} ${LINK_LANES:+-lanes $LINK_LANES} \
    ${LINK_UPSTREAM:+-upstream-host "${LINK_UPSTREAM_HOST:-127.0.0.1:7447}"} ${LINK_DOOR:+-allow-host 127.0.0.1:$LINK_DOOR} & fi
[ -z "${LINK_DOOR:-}" ] || there python3 "$here/pipe.py" "$LINK_DOOR_DIR/door" 100.64.0.1:8482 &
for _ in $(seq 100); do there curl -s -o /dev/null http://100.64.0.1:8482/ && break; sleep 0.05; done
export LINK_URL="http://100.64.0.1:8482/#t=$(cat "$token")${device:+&d=$device}"
there "$@"
