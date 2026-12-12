#!/usr/bin/env bash
# Frostline: what the host needs so an ordinary account can have its own device namespace (tenancy P2). Run by install.sh as root,
# once per install or upgrade; safe to run again. Nothing here gives any account a privilege on the host:
#   1. the namespace service: three system units (frostline-nsd.socket, frostline-nsd-root.socket, frostline-nsd.service) for stack/tools/frostline_nsd.py. It is
#      root's, socket-activated on /run/frostline-nsd/nsd.sock (every account may connect: it takes the caller's identity from the
#      kernel) and does a fixed list of operations: make the caller's mount namespace, start the core, a device's supervisor and
#      tree, and a kit tool inside it as the caller, make a launch's own mounts. No AppArmor profile, no user namespace and no
#      kernel.apparmor_restrict_unprivileged_userns change: the host keeps whatever it restricts. (Round 1 of this lane used a
#      profile and a sysctl fallback; this script removes both when it finds them.)
#   2. the mount points the namespace binds the account's state and settings over (/var/lib/frostline, /etc/frostline)
#   3. privileged ports: a device's forwards listen on 127.100.x.y:PORT, often 80 and 443; the kernel lets an account bind below 1024
#      only with this sysctl: net.ipv4.ip_unprivileged_port_start=80 (/etc/sysctl.d/62-frostline-ports.conf; --no-low-ports skips it;
#      ports 1-79 stay root's: ssh, dns, mail). It is box-wide: any account may then bind 80-1023. Reversible by deleting the file.
#   4. resource usage stays the account's own (#2124): systemd keeps no counters for an account's slice, user manager or login
#      sessions, and the system bus answers no process list to an account other than root (see private_usage below).
# Usage: userns-setup.sh --account NAME --kits DIR --kit DIR [--no-low-ports] [--check]
set -euo pipefail
ACCOUNT=""; KITS=""; KIT=""; LOWPORTS=1; CHECK=0
while [ $# -gt 0 ]; do case "$1" in
  --account) ACCOUNT=$2; shift ;; --kits) KITS=$2; shift ;; --kit) KIT=$2; shift ;;
  --no-low-ports) LOWPORTS=0 ;; --check) CHECK=1 ;;
  *) echo "userns-setup.sh: unknown option $1" >&2; exit 2 ;; esac; shift; done
[ -n "$ACCOUNT" ] && [ -n "$KITS" ] && [ -n "$KIT" ] || { echo "userns-setup.sh: --account, --kits and --kit are required" >&2; exit 2; }
say() { printf '%s\n' "$*"; }
SELFTEST=("$KIT/stack/tools/frostline_launch.py" selftest)
selftest() { runuser -u "$ACCOUNT" -- "${SELFTEST[@]}" >/dev/null 2>&1; }

# 4. resource usage (#2124). The namespace service closes an account's cgroup files to other accounts when its core starts
# (frostline_nsd.py close_account_cgroups), but PID 1 reads cgroups as root and answers any local caller on the system bus: without
# this, `systemctl show user@UID.service -p MemoryCurrent,CPUUsageNSec,TasksCurrent` (by any path that names the unit, escaped
# differently or by invocation ID) tells one account how hard another's devices run, and `systemctl status` or GetUnitProcesses
# lists its device units with their pids and command lines. So: accounting is off for every user slice, user manager and login
# session (systemd answers "[not set]"; the controllers the manager is delegated, and every limit, stay: accounting is only what
# systemd reports, and root reads the cgroup files), and the system bus refuses process lists of any unit to accounts other than
# root (their `systemctl status` prints the unit without its process tree). Box-wide; each file says how to undo it.
private_usage() { # [SYSTEMD_DIR DBUS_DIR]
  local systemd=${1:-/etc/systemd/system} dbus=${2:-/etc/dbus-1/system.d} unit f text i
  local undo="# Frostline (userns-setup.sh, #2124): other accounts must not read this account's resource usage. Delete to undo."
  for unit in user-.slice:Slice user@.service:Service session-.scope:Scope; do
    f=$systemd/${unit%:*}.d/90-frostline-private-usage.conf
    text=$(printf '%s\n[%s]\nCPUAccounting=no\nMemoryAccounting=no\nTasksAccounting=no\nIOAccounting=no\nIPAccounting=no' \
      "$undo" "${unit#*:}")
    install -d -m 0755 "${f%/*}"
    printf '%s\n' "$text" > "$f.new"   # one command a line: errexit does not see a failure inside an && list
    chmod 0644 "$f.new"
    mv -f "$f.new" "$f"
  done
  text='<?xml version="1.0"?>
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-BUS Bus Configuration 1.0//EN" "https://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<!-- Frostline (userns-setup.sh, #2124): only root gets a unit'"'"'s process list (unit names, pids, command lines). Delete to undo. -->
<busconfig>
  <policy context="default">
    <deny send_destination="org.freedesktop.systemd1" send_interface="org.freedesktop.systemd1.Manager" send_member="GetUnitProcesses"/>'
  for i in Service Slice Scope Socket Mount Swap; do
    text+="
    <deny send_destination=\"org.freedesktop.systemd1\" send_interface=\"org.freedesktop.systemd1.$i\" send_member=\"GetProcesses\"/>"
  done
  text+='
  </policy>
</busconfig>'
  f=$dbus/frostline-private-usage.conf
  install -d -m 0755 "$dbus"
  printf '%s\n' "$text" > "$f.new"
  chmod 0644 "$f.new"
  mv -f "$f.new" "$f"
}

if [ "$CHECK" = 1 ]; then selftest && say "namespace service: it can make $ACCOUNT's namespace" || { say "namespace service: it cannot make a namespace for $ACCOUNT"; exit 1; }; exit 0; fi
[ "$(id -u)" = 0 ] || { echo "userns-setup.sh: run as root" >&2; exit 2; }

# 0. what round 1 of the launcher left on a host: the AppArmor profile for a user-runnable file and the sysctl fallback
if [ -e /etc/apparmor.d/frostline-launch ]; then
  command -v apparmor_parser >/dev/null 2>&1 && apparmor_parser -R /etc/apparmor.d/frostline-launch 2>/dev/null || true
  rm -f /etc/apparmor.d/frostline-launch
  say "removed the launcher's AppArmor profile (the namespace service needs none)"
fi
if [ -e /etc/sysctl.d/61-frostline-userns.conf ]; then
  rm -f /etc/sysctl.d/61-frostline-userns.conf
  [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] && sysctl -q -w kernel.apparmor_restrict_unprivileged_userns=1 || true
  say "removed the fallback that switched kernel.apparmor_restrict_unprivileged_userns off (it is on again)"
fi

# 2. mount points (only mount points: the namespace puts the account's own folders over them; nothing is written there).
# /var/lib/frostline is root's alone (0700: a mount needs no access to its target): on a box moved from the 4.38 service-user layout it
# is that layout's old state, which the installer closes once no move still reads it (#2133). An existing one is not reopened here.
install -d -m 0755 -o root -g root /etc/frostline
[ -d /var/lib/frostline ] || install -d -m 0700 -o root -g root /var/lib/frostline

# 1. the service: units for this kit, started now, restarted when the kit it serves changed. The kit is root's, and so is every folder
# above it (the units run its files as root); its path goes into a unit file, so it has plain characters only.
case "$KIT" in /*) ;; *) echo "userns-setup.sh: --kit must be an absolute path" >&2; exit 2 ;; esac
case "$KIT" in *[!A-Za-z0-9._/+-]*|"") echo "userns-setup.sh: the kit path $KIT has characters a unit file cannot take safely" >&2; exit 2 ;; esac
p=$KIT
while [ "$p" != / ] && [ -n "$p" ]; do
  [ -d "$p" ] && [ ! -L "$p" ] && [ "$(stat -c %u "$p")" = 0 ] && [ -z "$(find "$p" -maxdepth 0 -perm /022)" ] || {
    echo "userns-setup.sh: $p is not root's or can be written by others: the namespace service runs the kit's files as root" >&2; exit 2; }
  p=$(dirname "$p")
done
private_usage   # 4., before the daemon-reload below, which applies its drop-ins to the slices and managers that run now
for u in frostline-nsd.socket frostline-nsd-root.socket frostline-nsd.service; do
  sed "s|@PREFIX@|$KIT|g" "$KIT/install/systemd/$u" > "/etc/systemd/system/$u.new"
  mv -f "/etc/systemd/system/$u.new" "/etc/systemd/system/$u"
done
systemctl daemon-reload
# the bus reads its policy again now (dbus-broker only reloads when asked); a box without a system bus has nothing to refuse
if [ -S /run/dbus/system_bus_socket ]; then
  busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig >/dev/null || {
    echo "userns-setup.sh: the system bus did not read its policy again; until it does, every account may list another's processes" >&2
    exit 1; }
fi
say "resource usage: no account reads another's counters or process lists from systemd"
systemctl enable --now frostline-nsd.socket frostline-nsd-root.socket >/dev/null 2>&1
if systemctl is-active --quiet frostline-nsd.service; then
  # a running service of another kit (or of this one before a change to its files) is replaced: the namespaces it made stay for the
  # processes in them, new ones are made by the new service
  systemctl restart frostline-nsd.service
fi
if ! selftest; then
  echo "userns-setup.sh: the namespace service cannot make $ACCOUNT's namespace here:" >&2
  runuser -u "$ACCOUNT" -- "${SELFTEST[@]}" >&2 || true
  journalctl -u frostline-nsd -n 8 --no-pager >&2 2>/dev/null || true
  exit 1
fi
say "namespace service: $ACCOUNT can have its own device namespace"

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
