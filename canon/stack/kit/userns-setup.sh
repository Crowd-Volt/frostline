#!/usr/bin/env bash
# Frostline: what the host needs so an ordinary account can have its own device namespace (tenancy P2). Run by install.sh as root,
# once per install or upgrade; safe to run again. Nothing here gives any account a privilege on the host:
#   1. the AppArmor profile that lets the kit's launcher (frostline_launch.py) create a user namespace (Ubuntu 24.04 restricts it);
#      when the profile cannot do it on this host, the one documented fallback: kernel.apparmor_restrict_unprivileged_userns=0
#      (/etc/sysctl.d/61-frostline-userns.conf; reversible: delete the file, sysctl -w kernel.apparmor_restrict_unprivileged_userns=1)
#   2. the mount points the namespace binds the account's state and settings over (/var/lib/frostline, /etc/frostline)
#   3. privileged ports: a device's forwards listen on 127.100.x.y:PORT, often 80 and 443; the kernel lets an account bind below 1024
#      only with this sysctl: net.ipv4.ip_unprivileged_port_start=80 (/etc/sysctl.d/62-frostline-ports.conf; --no-low-ports skips it;
#      ports 1-79 stay root's: ssh, dns, mail). It is box-wide: any account may then bind 80-1023. Reversible by deleting the file.
# Usage: userns-setup.sh --account NAME --kits DIR --kit DIR [--no-low-ports] [--check]
set -euo pipefail
ACCOUNT=""; KITS=""; KIT=""; LOWPORTS=1; CHECK=0
while [ $# -gt 0 ]; do case "$1" in
  --account) ACCOUNT=$2; shift ;; --kits) KITS=$2; shift ;; --kit) KIT=$2; shift ;;
  --no-low-ports) LOWPORTS=0 ;; --check) CHECK=1 ;;
  *) echo "userns-setup.sh: unknown option $1" >&2; exit 2 ;; esac; shift; done
[ -n "$ACCOUNT" ] && [ -n "$KITS" ] && [ -n "$KIT" ] || { echo "userns-setup.sh: --account, --kits and --kit are required" >&2; exit 2; }
say() { printf '%s\n' "$*"; }
PROFILE=/etc/apparmor.d/frostline-launch
SELFTEST=("$KIT/stack/tools/frostline_launch.py" selftest)
selftest() { runuser -u "$ACCOUNT" -- "${SELFTEST[@]}" >/dev/null 2>&1; }

if [ "$CHECK" = 1 ]; then selftest && say "userns: the launcher can make $ACCOUNT's namespace" || { say "userns: the launcher cannot make a namespace for $ACCOUNT"; exit 1; }; exit 0; fi
[ "$(id -u)" = 0 ] || { echo "userns-setup.sh: run as root" >&2; exit 2; }

# 2. mount points (only mount points: the namespace puts the account's own folders over them; nothing is written there)
install -d -m 0755 -o root -g root /var/lib/frostline /etc/frostline

# 1. AppArmor
if [ -d /sys/kernel/security/apparmor ] && command -v apparmor_parser >/dev/null 2>&1; then
  tmp=$(mktemp); sed "s|@KITS@|$KITS|g" "$KIT/install/apparmor/frostline-launch" > "$tmp"
  if ! cmp -s "$tmp" "$PROFILE" 2>/dev/null; then install -m 0644 "$tmp" "$PROFILE"; fi
  rm -f "$tmp"
  apparmor_parser -r "$PROFILE"
  say "userns: AppArmor profile $PROFILE loaded"
fi
if ! selftest; then
  restrict=$(sysctl -n kernel.apparmor_restrict_unprivileged_userns 2>/dev/null || echo 0)
  if [ "$restrict" = 1 ]; then
    say "userns: the profile did not let the launcher make a namespace; fallback: kernel.apparmor_restrict_unprivileged_userns=0 (reversible, see $0)"
    printf '# Frostline (userns-setup.sh): Ubuntu denies capabilities inside an unprivileged user namespace; the AppArmor profile for the\n# launcher did not cover this host. Delete this file and run: sysctl -w kernel.apparmor_restrict_unprivileged_userns=1\nkernel.apparmor_restrict_unprivileged_userns = 0\n' > /etc/sysctl.d/61-frostline-userns.conf
    sysctl -q -w kernel.apparmor_restrict_unprivileged_userns=0
  fi
  if ! selftest; then
    echo "userns-setup.sh: $ACCOUNT still cannot create a user namespace here:" >&2
    runuser -u "$ACCOUNT" -- "${SELFTEST[@]}" >&2 || true
    echo "  (the kernel needs CONFIG_USER_NS and user.max_user_namespaces > 0; a container needs them from its host)" >&2
    exit 1
  fi
fi
say "userns: $ACCOUNT can have its own device namespace"

# 3. privileged ports
if [ "$LOWPORTS" = 1 ]; then
  cur=$(sysctl -n net.ipv4.ip_unprivileged_port_start 2>/dev/null || echo 1024)
  if [ "$cur" -gt 80 ]; then
    printf '# Frostline (userns-setup.sh): device forwards listen on 127.100.x.y:PORT, often 80 and 443. Delete this file and run:\n# sysctl -w net.ipv4.ip_unprivileged_port_start=1024   to undo.\nnet.ipv4.ip_unprivileged_port_start = 80\n' > /etc/sysctl.d/62-frostline-ports.conf
    sysctl -q -w net.ipv4.ip_unprivileged_port_start=80
    say "ports: an account may bind ports 80 and up (net.ipv4.ip_unprivileged_port_start=80)"
  else
    say "ports: unprivileged ports already start at $cur"
  fi
fi
