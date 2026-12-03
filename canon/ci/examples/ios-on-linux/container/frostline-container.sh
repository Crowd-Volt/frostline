#!/bin/sh
# Starts Frostline in a privileged Docker container and installs it there. Run from the folder with the Dockerfile and the
# release files. A privileged container is root on its host: use it only on a disposable or dedicated machine.
#   ./frostline-container.sh [NAME]     then: ./frostline-container.sh NAME frostline up settings
set -eu
name=${1:-frostline}
[ $# -gt 0 ] && shift
in_box() { docker exec -u ci -w /var/lib/ci "$name" sh -c 'XDG_RUNTIME_DIR=/run/user/$(id -u) exec "$@"' sh "$@"; }
if [ $# -gt 0 ]; then in_box "$@"; exit; fi
docker build -t frostline-box .
docker run -d --name "$name" --hostname "$name" --privileged --cgroupns=private --tmpfs /run --tmpfs /run/lock --tmpfs /tmp \
  -v "$name-lib:/var/lib" frostline-box
docker exec "$name" systemctl is-system-running --wait || true
# the iOS runtime comes from Apple into the volume (4 to 11 minutes). Not --single-owner: page merging is the host's switch.
docker exec "$name" sh -c 'bash /opt/release/install-*.sh --yes --user ci'
echo "ready: $0 $name frostline up settings"
