#!/usr/bin/env bash
# Frostline installer. Target: a fresh Ubuntu 24.04 LTS arm64 machine (VM or bare metal).
#
#   sudo ./install.sh                      show what it will do, ask once, install (finds the kit next to this script)
#   sudo ./install.sh --yes                the same without the question (CI, scripts, agents)
#   ./install.sh --check                   report only; changes nothing (no sudo needed)
#
# Options:
#   --kit FILE        the kit archive (.tar or .tar.zst, defaults to the newest kit next to this script)
#                     For .tar.zst, install zstd before running this script.
#   --prefix DIR      code root, FROSTLINE_HOME (default /opt/frostline; root-owned, read-only)
#   --state DIR       state root, FROSTLINE_STATE (default /var/lib/frostline; never under /run or /tmp)
#   --user NAME       service user (default frostline)
#   --no-setup        skip `frostline setup` (the iOS runtime from Apple, about 12 min) at the end
#   --image FILE      canon4.26 (CI): set the runtime up from a kit-pinned runtime image (`frostline setup --export-image`
#                     on a set-up machine) instead of downloading it: about 13 GB of disk instead of 80, mounted read-only;
#                     - reads it from stdin (curl URL | sudo ./install.sh --yes --image -), so it is on disk only once
#   --no-prewarm      with setup: skip its first launch (the first `frostline up` does that one-time work instead)
#   --keep-prev       on an upgrade, keep the previous kit (PREFIX-kits/prev) even when no device uses it any more
#   --warm-timeout S  team upgrade: override the kit's wait for cache admission
#   --no-admin-rule   do not let the installing admin run frostline without a password
#   --team            several people on this box (lab 4 L4-0226): creates the groups frostline-users (may run frostline; each
#                     member gets their own default device and app names) and frostline-admin (may act on anyone's device
#                     or app with --force), and one sudo rule for the users group. Add people with
#                     `sudo usermod -aG frostline-users NAME`. A box where frostline-users already exists keeps it on upgrade.
#   --single-owner    one person (or one CI job) owns every device on this box: start the kernel's page merging (ksmd) at
#                     boot and let devices join it (about twice as many idle devices fit in the same memory). Never on a team
#                     box: it is refused with --team. --no-single-owner turns it off again. The choice is kept on upgrade.
#   -v, --verbose     every check and every command's output (the log always has them)
#   --force           continue although a platform check failed (unsupported; for experiments)
#   --lab-validation  Frostline developers only: install beside a Frostline lab tree
#
# Upgrade: run the new kit's installer the same way. Kits are versioned directories, PREFIX-kits/<release>-<content sha>,
# and PREFIX is a link to the active one (root ruling 9). The new kit is unpacked beside the old one and PREFIX is flipped
# in one rename: running devices are not stopped and keep the kit they launched with (the CLI exports the resolved kit
# path to everything it starts) until their next launch. A retired kit is removed only when no process uses it any more.
# The state (the iOS runtime, your apps, their data) is kept; setup reuses the runtime and rebuilds only what changed.
# The first upgrade from an unversioned PREFIX (a plain directory, canon4.37 and older) still stops the service user's
# devices once: they were launched with PREFIX itself and cannot keep it while it becomes a link.
#
# What it does: checks the machine (arm64 with ARMv8.4 RCPC2 and JSCVT, Ubuntu 24.04, kernel >= 6.8 with PROCMAP_QUERY (6.11+), 4 KiB pages, >= 2 CPUs, an 8 GiB machine or larger,
# >= 45 GB free for a first install: the floors are one block, FLOOR_MEM_MIB .. FLOOR_DISK_GB, below), installs packages (python3, git, xz-utils, zstd, curl, ca-certificates, iproute2, util-linux,
# binutils; in the background, optional: mesa-vulkan-drivers libllvm19 for Metal; after the install: clang-19/llvm-19 for
# Metal shaders, ffmpeg for record --video, build-essential for the DNS-SD fallback build), raises fs.inotify.max_user_watches and max_user_instances, creates the service user (lingering on), adds one sudo
# drop-in (PID-scoped teardown helpers for the service user; `frostline` for the admin), unpacks the kit, adds the
# `frostline` command and the daily cleanup timer, then runs `frostline setup` and `frostline selftest`.
set -euo pipefail

LABVAL=0; MODE=""; PREFIX=/opt/frostline; STATE=/var/lib/frostline; SVC_USER=frostline; KIT=""; RUN_SETUP=1; FORCE=0; RECOVER_ONLY=0;
INSTALL_ARGS=("$@")
VERBOSE=0; ADMIN_RULE=1; ASK=0; IMAGE=""; PREWARM=1; KEEP_PREV=0; TEAM=0; SINGLE_OWNER=""; TEAM_WARM_TIMEOUT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --check) MODE=check ;;
    --recover-team-update) MODE=install; RECOVER_ONLY=1 ;;
    --yes|-y) MODE=install ;;
    --uninstall) MODE=uninstall ;;   # review 16 (lab 5 r24): remove the guard units this installer wrote
    --prefix) PREFIX="$2"; shift ;;
    --state) STATE="$2"; shift ;;
    --user) SVC_USER="$2"; shift ;;
    --kit) KIT="$2"; shift ;;
    --no-setup) RUN_SETUP=0 ;;
    --image) IMAGE="$2"; shift ;;
    --no-prewarm) PREWARM=0 ;;
    --keep-prev) KEEP_PREV=1 ;;   # canon4.34: frostline update keeps the previous kit for --rollback
    --warm-timeout)
      if [ "$#" -lt 2 ] || ! [[ "$2" =~ ^[1-9][0-9]{0,3}$ ]] || [ "$2" -gt 7200 ]; then
        echo 'install.sh: --warm-timeout must be an integer from 1 to 7200 seconds' >&2
        exit 2
      fi
      TEAM_WARM_TIMEOUT="$2"; shift ;;
    --no-admin-rule) ADMIN_RULE=0 ;;
    --team) TEAM=1; TEAM_ASKED=1 ;;   # lab 4 L4-0226
    --single-owner) SINGLE_OWNER=1 ;;   # lab 5 r34: KSM page merging of devices (root's ruling: single-owner boxes only)
    --no-single-owner) SINGLE_OWNER=0 ;;
    --force) FORCE=1 ;;
    -v|--verbose) VERBOSE=1 ;;
    --lab-validation) LABVAL=1 ;;
    -h|--help) sed -n '2,31p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "install.sh: unknown option $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done
if [ "${TEAM_ASKED:-0}" = 1 ] && [ "$SINGLE_OWNER" = 1 ]; then echo "install.sh: --single-owner and --team together: a team box never merges device pages (see --help)" >&2; exit 2; fi
# canon4.26: --image - keeps the streamed image on fd 3; nothing else in the installer may read it
if [ "$IMAGE" = - ]; then exec 3<&0 0</dev/null; fi
if [ -z "$MODE" ]; then
  if [ -t 0 ] && [ -t 1 ]; then MODE=install; ASK=1
  else echo "install.sh: pass --yes to install without a terminal (or --check to only report)" >&2; exit 2; fi
fi
# review 16 (lab 5 r24): the guard units live outside the kit directories, so removing the kit left them enabled behind
# (an enabled timer calling a helper that is gone). This is the uninstall for exactly them: stop, disable, remove, and
# drop the kernel table when no forward is live. The kit, STATE, the service user and the sudoers drop-in are not touched.
if [ "$MODE" = uninstall ]; then
  [ "$(id -u)" = 0 ] || { echo "install.sh --uninstall must run as root: sudo bash install.sh --uninstall" >&2; exit 2; }
  GUARD_UNITS="frostline-forward-guard.service frostline-forward-guard-refresh.service frostline-forward-guard-monitor.service frostline-forward-guard.timer"
  # review 16/17 (root's decision): the WHOLE critical section - live-forward check, unit stop/disable/removal, table
  # drop, verification - runs in ONE privileged call that holds the supervisor's activation lock throughout, so nothing
  # can start between the check and the teardown. Its refusal (a live forward, an inspection failure, a stop/removal
  # failure) is a HARD STOP: install.sh exits non-zero and no step after the failure ran.
  # review 19 (root's ninth read): the teardown moved OUT of the helper the service account's sudo line covers. This is
  # the installer-only entry point: no sudoers entry names it (the service account's line names only the verbs above),
  # so a service-account or member `sudo ... frostline_guard_uninstall.py` is refused by sudo itself before Python runs.
  # The call clears SUDO_UID/SUDO_USER/SUDO_GID so the script's own defense-in-depth check sees the installer's root shell.
  if ! OUT=$(/usr/bin/env -u SUDO_UID -u SUDO_USER -u SUDO_GID /usr/bin/python3 -I -B "$PREFIX/stack/tools/frostline_guard_uninstall.py" 2>&1); then
    echo "install.sh: the guard uninstall refused or failed: $OUT" >&2
    echo "install.sh: the steps stop at the first failure; the message above names what is still active or present" >&2
    exit 1
  fi
  echo "$OUT" | sed -n 's/.*"units_removed": *\[//p' >/dev/null 2>&1 || true
  echo "install.sh: guard units removed ($OUT)"
  # The box service's units live outside the kit directories too.
  if [ -e /etc/systemd/system/frostline-core.service ] || [ -e /etc/systemd/system/frostline-core.socket ]; then
    systemctl disable --now frostline-core.service frostline-core.socket >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/frostline-core.service /etc/systemd/system/frostline-core.socket /etc/frostline/callers.json \
      /etc/tmpfiles.d/frostline.conf /etc/frostline/core-switch.lock
    systemctl daemon-reload
    echo "install.sh: frostline-core units removed"
  fi
  echo "install.sh: a full uninstall still removes $PREFIX, ${PREFIX}-kits, $STATE and /etc/sudoers.d/frostline."
  exit 0
fi
case "$STATE" in (/run/*|/tmp/*|/dev/shm/*) echo "install.sh: --state $STATE is a tmpfs here and empties on reboot; use a disk path (default /var/lib/frostline)" >&2; exit 2;; esac
# lab 4 L4-0246 (review #5 N6): the root helpers open STATE by name, trusting every folder above it. So each existing parent of
# STATE (up to /) must be owned by root and not group/other-writable, and STATE must be its resolved path (the helpers refuse
# anything else): otherwise the service user, or anyone who can write a parent, could move STATE under the helpers.
ROOT_UID=0
state_parents_ok() {   # state_parents_ok DIR: prints the first unsafe parent and returns 1, or returns 0
  local d=$1 p st
  case "$d" in (/*) ;; (*) echo "$d (not an absolute path)"; return 1;; esac
  p=$(realpath -m -- "$d") || { echo "$d (cannot be resolved)"; return 1; }
  [ "$p" = "$d" ] || { echo "$d (it resolves to $p; pass that path)"; return 1; }
  while [ "$p" != / ]; do
    p=$(dirname -- "$p")
    [ -e "$p" ] || continue
    st=$(stat -c '%u %a' -- "$p") || { echo "$p (cannot be read)"; return 1; }
    if [ "${st%% *}" != "$ROOT_UID" ] || [ $(( 8#${st#* } & 8#022 )) -ne 0 ]; then
      echo "$p (owner uid ${st%% *}, mode ${st#* }: must be root-owned and not writable by group or others)"; return 1; fi
  done
  return 0
}
# REVIEW-1430 F1/F5: the kit prefix gets the same parent rule as STATE: sudo rules name kits under PREFIX-kits, so every
# folder above PREFIX must be root's and writable only by root, and the name itself plain (no whitespace, globs, quotes,
# "&" or backslash: the rules are literal paths). PREFIX may be a link (a versioned kit); its parent must not.
prefix_parents_ok() {   # prefix_parents_ok PREFIX: prints why it is refused and returns 1, or returns 0
  local d=$1 parent
  [[ "$d" =~ ^/[A-Za-z0-9._/-]+$ ]] && [[ "$d" != */ ]] && [[ "$d" != *//* ]] && [[ "/$d/" != */./* ]] && [[ "/$d/" != */../* ]] \
    || { echo "$d (use an absolute path of letters, digits, '.', '_', '-' and '/')"; return 1; }
  parent=$(dirname -- "$d")
  [ "$d" != / ] && [ "$parent" != "$d" ] || { echo "$d (not a folder below /)"; return 1; }
  state_parents_ok "$parent/x" >/dev/null || { state_parents_ok "$parent/x"; return 1; }
  [ "$(realpath -m -- "$parent")" = "$parent" ] || { echo "$parent (it resolves elsewhere; pass the resolved path)"; return 1; }
  return 0
}
if ! bad_prefix=$(prefix_parents_ok "$PREFIX"); then
  echo "install.sh: --prefix $PREFIX is refused: $bad_prefix. Every folder above the kit prefix must be root-owned and writable only by root (default /opt/frostline)" >&2; exit 2
fi
if ! bad_parent=$(state_parents_ok "$STATE"); then
  echo "install.sh: --state $STATE is refused: $bad_parent. Every folder above the state root must be root-owned and writable only by root; use a path like /var/lib/frostline or /srv/frostline" >&2; exit 2
fi
if [ -z "$KIT" ]; then   # the newest kit next to this script, then in the current directory
  KIT=$(ls -t -- "$(dirname "$0")"/frostline-kit-*.tar{,.zst} ./frostline-kit-*.tar{,.zst} 2>/dev/null | head -1 || true)
fi

# ---- output: one line per step; details in the log ----------------------------------------------------------------
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-}" != dumb ]; then G=$'\e[32m'; R=$'\e[31m'; Y=$'\e[33m'; D=$'\e[2m'; B=$'\e[1m'; N=$'\e[0m'; else G=; R=; Y=; D=; B=; N=; fi
case "${LANG:-}${LC_ALL:-}" in (*UTF-8*|*utf8*) OKM='✓'; BADM='✗'; WARNM='!';; (*) OKM='+'; BADM='x'; WARNM='!';; esac
LOG=/var/log/frostline-install.log
if [ "$MODE" = install ] && [ "$(id -u)" -ne 0 ]; then echo "install.sh: run it with sudo: sudo $0 $*" >&2; exit 2; fi

# A B10 updater can pass these flags before it knows the incoming kit requires a warm team update.
getent group frostline-users >/dev/null 2>&1 && TEAM=1
if [ "$MODE" = install ] && [ "$TEAM" = 1 ] && [ "$KEEP_PREV" = 1 ]; then
  if [ "$PREWARM" = 0 ] || [ "$RUN_SETUP" = 0 ]; then
    printf '  Team updates require runtime setup and a warm shared cache. Run frostline update without --no-warm.\n' >&2
    exit 2
  fi
fi

# The state, wrappers and units are host-wide. Recovery runs under the caller's lock.
if [ "$MODE" = install ] && [ -z "${FROSTLINE_INSTALL_RECOVER_PREV:-}" ]; then
  if [ "${FROSTLINE_TEAM_UPDATE:-0}" = 1 ]; then
    if ! [ /proc/self/fd/0 -ef /run/frostline-install.lock ]; then
      printf 'install.sh: the detached update did not receive the installer lock\n' >&2
      exit 1
    fi
    exec {install_lock}<&0 0</dev/null
  else
    exec {install_lock}>>/run/frostline-install.lock
  fi
  if ! flock -n "$install_lock"; then
    # flock(1)'s PID can be gone while its open file description is still locked.
    holder=$(python3 -I - "$install_lock" 2>/dev/null <<'PY'
import glob
import os
from pathlib import Path
import re
import sys

info = os.fstat(int(sys.argv[1]))
expected = os.major(info.st_dev), os.minor(info.st_dev), info.st_ino
holders = {}
for name in glob.iglob("/proc/[0-9]*/fdinfo/[0-9]*"):
    fd = Path(name)
    pid = int(fd.parts[2])
    if pid in holders:
        continue
    try:
        for line in fd.read_text().splitlines():
            fields = line.split()
            if fields[:1] != ["lock:"] or fields[2] != "FLOCK":
                continue
            major, minor, inode = fields[6].split(":")
            if (int(major, 16), int(minor, 16), int(inode)) != expected:
                continue
            try:
                groups = Path(f"/proc/{pid}/cgroup").read_text()
            except OSError:
                groups = ""
            units = re.findall(r"/([A-Za-z0-9_.@-]+\.(?:service|scope))(?=/|$)", groups, re.M)
            holders[pid] = units[-1] if units else ""
            break
    except (OSError, ValueError, IndexError):
        continue
if holders:
    pid = min(holders, key=lambda p: (not holders[p].startswith("frostline-team-update."), p))
    unit = holders[pid]
    print(f"pid {pid}" + (f", unit {unit}" if unit else ""))
PY
    )
    printf 'install.sh: another Frostline install or update is already running%s\n' "${holder:+ ($holder)}" >&2
    exit 1
  fi
fi
# canon4.35.2 (review): the fallback log is a fresh mktemp file, never a fixed /tmp name a local user could create (or link) first
# and every file derived from it ($LOG.optional.sh, which root runs, $LOG.packages, $LOG.metal ...) lives in a private mktemp
# folder (review of N1: a predictable sibling of a visible log name could be planted and run as root)
if [ "$MODE" = install ]; then
  if ! : > "$LOG" 2>/dev/null; then LOGDIR=$(mktemp -d /tmp/frostline-install.XXXXXXXX) && LOG=$LOGDIR/install.log && : > "$LOG" || LOG=/dev/null; fi
else LOG=/dev/null; fi
T0=$(date +%s)
FAIL=0; WOULD=0; WARNS=()
log()  { printf '%s %s\n' "$(date +%H:%M:%S)" "$*" >> "$LOG"; }
say()  { # say STATUS NAME DETAIL: OK lines only with -v or --check; WARN/FAIL always
  log "$1 $2 ${3:-}"
  case "$1" in
    OK)   [ "$VERBOSE" = 1 ] || [ "$MODE" = check ] && printf '  %s%s%s %-30s %s%s%s\n' "$G" "$OKM" "$N" "$2" "$D" "${3:-}" "$N"; true ;;
    INFO) [ "$VERBOSE" = 1 ] || [ "$MODE" = check ] && printf '  %s·%s %-30s %s%s%s\n' "$D" "$N" "$2" "$D" "${3:-}" "$N"; true ;;
    WARN) printf '  %s%s%s %-30s %s\n' "$Y" "$WARNM" "$N" "$2" "${3:-}"; WARNS+=("$2") ;;
    FAIL) printf '  %s%s%s %-30s %s\n' "$R" "$BADM" "$N" "$2" "${3:-}" ;;
    WOULD) printf '  %s→%s %-30s %s%s%s\n' "$D" "$N" "$2" "$D" "${3:-}" "$N" ;;
  esac
}
ok()   { say OK "$1" "${2:-}"; }
bad()  { say FAIL "$1" "${2:-}"; FAIL=$((FAIL+1)); }
would(){ say WOULD "$1" "${2:-}"; WOULD=$((WOULD+1)); }
warn() { say WARN "$1" "${2:-}"; }
PHASE=preflight
doit() { # doit "what" cmd...: in the install phase run it (output to the log) and print one line; else report
  local d="$1"; shift
  if [ "$PHASE" != apply ]; then would "$d" "$*"; return 0; fi
  local t=$(date +%s); log "RUN $d: $*"
  if [ "$VERBOSE" = 1 ]; then "$@" 2>&1 | tee -a "$LOG"; rc=${PIPESTATUS[0]}; else "$@" >> "$LOG" 2>&1; rc=$?; fi
  if [ "$rc" = 0 ]; then printf '  %s%s%s %-30s %s%ss%s\n' "$G" "$OKM" "$N" "$d" "$D" "$(( $(date +%s) - t ))" "$N"
  else printf '  %s%s%s %s\n' "$R" "$BADM" "$N" "$d"; tail -n 8 "$LOG" | sed 's/^/      /'
       printf '    %sLog:%s %s\n    %sNext:%s %s\n' "$D" "$N" "$LOG" "$D" "$N" "${DOIT_NEXT:-fix the error above, then run this installer again (it resumes)}"; exit 1; fi
}
# canon4.35.2 (review): stop the background shared-cache job named in the service user's holder file. The file is read with
# O_NOFOLLOW (a regular file only); the PID is pinned with a pidfd first, then checked (the service user's frostline.py
# _cache-build), then signalled through the pidfd: a PID reused after the check is never hit. Exit 0 when there is nothing to stop.
# The versioned-kit switch (root ruling 9). adopt PREFIX KITS ID: an unversioned PREFIX directory becomes KITS/ID and
# PREFIX a link to it. activate PREFIX KITS ID: KITS/ID.partial (just unpacked) becomes KITS/ID, the active kit is
# remembered as KITS/prev, and PREFIX is flipped to KITS/ID in one rename. prune PREFIX KITS KEEP_PREV: every other kit
# directory that no process uses (exe, cwd, root, an open file, a mapping, or FROSTLINE_HOME in its environment) is
# removed; one in use is kept for a later install. Prints one JSON line.
KIT_SWITCH_PY='
import json, os, re, shutil, stat, sys, tempfile

# REVIEW-1430: every path this helper trusts is checked, never assumed.
#   - names: PREFIX matches PATH_RE (absolute, no whitespace, globs, quotes, "&" or backslash), kit basenames NAME_RE;
#   - KITS and every kit directory: a real directory (lstat: never a link), owned by OWNER (root: install.sh passes 0),
#     not writable by group or others, and KITS is its own canonical path;
#   - sudo rules are rendered here by literal string replacement over those checked paths (no shell expansion).
PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")
NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")

def fail(msg):
    print(json.dumps({"ok": False, "error": msg}))
    raise SystemExit(1)

def good_path(p):
    return bool(PATH_RE.match(p)) and "//" not in p and not p.endswith("/") and all(c not in (".", "..") for c in p.split("/")[1:])

def owned_dir(p, owner):
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == owner and not (st.st_mode & 0o022)

def check_kits(kits, owner, create=False):
    if not good_path(kits):
        fail("%r is not an allowed kit folder path" % kits)
    if not os.path.lexists(kits):
        if not create:
            return False
        os.mkdir(kits, 0o755)
        os.chmod(kits, 0o755)
    if not owned_dir(kits, owner):
        fail("%s must be a real directory owned by uid %d and writable only by its owner" % (kits, owner))
    if os.path.realpath(kits) != kits:
        fail("%s is not its own canonical path" % kits)
    return True

def kit_dirs(kits, owner):
    out = []
    for name in sorted(os.listdir(kits)):
        path = os.path.join(kits, name)
        if name == "prev" or name.endswith(".partial") or not NAME_RE.match(name) or name in (".", ".."):
            continue
        if os.path.islink(path) or not os.path.isdir(path):
            continue
        if not owned_dir(path, owner):
            print("frostline: %s is not owned by uid %d or is writable by others: not authorized" % (path, owner), file=sys.stderr)
            continue
        out.append(path)
    return out

def flip(link, target):
    tmp = link + ".new"
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(target, tmp)
    os.replace(tmp, link)

def under(path, root):
    path = os.path.normpath(path)
    return path == root or path.startswith(root + "/")

# users: PIDs of processes that use anything under root: exe, cwd, root, any open fd, any mapping, any cmdline word (a
# sudo-run helper names its script there), or FROSTLINE_HOME; each read on its own (one unreadable item never hides the
# others) and compared as strings (never resolved as root: an untrusted path is never followed).
def users(root):
    found = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        base = "/proc/" + pid
        hit = False
        for name in ("exe", "cwd", "root"):
            try:
                hit = hit or under(os.readlink(base + "/" + name), root)
            except OSError:
                pass
        try:
            fds = os.listdir(base + "/fd")
        except OSError:
            fds = []
        for fd in fds:
            if hit:
                break
            try:
                hit = under(os.readlink(base + "/fd/" + fd), root)
            except OSError:
                pass
        for item, sep in (("maps", b"\n"), ("cmdline", b"\0"), ("environ", b"\0")):
            if hit:
                break
            try:
                with open(base + "/" + item, "rb") as f:
                    data = f.read(1 << 20)
            except OSError:
                continue
            for word in data.split(sep):
                text = word.decode(errors="replace")
                if item == "maps":
                    parts = text.split(None, 5)
                    text = parts[5].strip() if len(parts) == 6 else ""
                elif item == "environ":
                    if not text.startswith("FROSTLINE_HOME="):
                        continue
                    text = text[len("FROSTLINE_HOME="):]
                if text.startswith("/") and under(text, root):
                    hit = True
                    break
        if hit:
            found.append(int(pid))
    return found

cmd = sys.argv[1]
out = {"cmd": cmd, "ok": True}
if cmd == "kits":            # kits KITS OWNER: check (and make, 0755) the kit folder
    check_kits(sys.argv[2], int(sys.argv[3]), create=True)
elif cmd == "roots":         # roots PREFIX KITS OWNER [PLANNED_ID]: the directories sudo rules may name, one per line
    prefix, kits, owner = sys.argv[2], sys.argv[3], int(sys.argv[4])
    planned = sys.argv[5] if len(sys.argv) > 5 else ""
    if not good_path(prefix):
        fail("%r is not an allowed prefix" % prefix)
    if os.path.isdir(prefix) and not os.path.islink(prefix):   # an unversioned kit (before its adoption): PREFIX itself
        if not owned_dir(prefix, owner):
            fail("%s is not a directory owned by uid %d and closed to group and others" % (prefix, owner))
        print(prefix)
        raise SystemExit(0)
    roots = kit_dirs(kits, owner) if check_kits(kits, owner) else []
    if planned and NAME_RE.match(planned) and os.path.join(kits, planned) not in roots:
        roots.append(os.path.join(kits, planned))   # a plan run: the kit this install would unpack
    for r in roots:
        print(r)
    raise SystemExit(0)
elif cmd == "rules":         # rules PREFIX TEMPLATE ROOT...: TEMPLATE (written for PREFIX) once per root, comma-separated
    prefix, template, roots = sys.argv[2], sys.argv[3], sys.argv[4:]
    if not good_path(prefix) or not roots or any(not good_path(r) for r in roots) or (prefix + "/") not in template:
        fail("refused to render sudo rules: a path outside the allowed characters, or no root")
    print(", ".join(template.replace(prefix + "/", r + "/") for r in roots))
    raise SystemExit(0)
elif cmd == "adopt":         # adopt PREFIX KITS ID OWNER: an unversioned PREFIX directory becomes KITS/ID, PREFIX a link
    prefix, kits, kid, owner = sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])
    if not NAME_RE.match(kid):
        fail("bad kit id %r" % kid)
    check_kits(kits, owner, create=True)
    dest = os.path.join(kits, kid)
    if os.path.lexists(dest):
        fail("adopt: %s exists" % dest)
    os.rename(prefix, dest)
    flip(prefix, dest)
    out["adopted"] = dest
elif cmd == "kept":          # kept KITS ID SHA OWNER: exit 0 when KITS/ID may be reused as is (else unpack it again)
    kits, kid, sha, owner = sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])
    dest = os.path.join(kits, kid)
    if not NAME_RE.match(kid) or not check_kits(kits, owner) or not owned_dir(dest, owner):
        raise SystemExit(1)
    try:
        with open(os.path.join(dest, "stack", "KIT-FILES.json"), "rb") as f:
            if json.load(f).get("content_sha256") != sha:
                raise SystemExit(1)
        for top, dirs, files in os.walk(dest):   # REVIEW-1430 r2: every entry root-owned, nothing group/world writable
            for n in dirs + files:
                st = os.lstat(os.path.join(top, n))
                if st.st_uid != owner or (not stat.S_ISLNK(st.st_mode) and st.st_mode & 0o022):
                    raise SystemExit(1)
    except (OSError, ValueError):
        raise SystemExit(1)
    raise SystemExit(0)
elif cmd == "place":         # place KITS ID OWNER: KITS/ID.partial (just unpacked) becomes KITS/ID
    kits, kid, owner = sys.argv[2], sys.argv[3], int(sys.argv[4])
    if not NAME_RE.match(kid):
        fail("bad kit id %r" % kid)
    check_kits(kits, owner)
    dest = os.path.join(kits, kid)
    if os.path.isdir(dest + ".partial") and not os.path.islink(dest + ".partial"):
        if os.path.lexists(dest):
            shutil.rmtree(dest)
        os.rename(dest + ".partial", dest)
    if not owned_dir(dest, owner):
        fail("place: %s is not an unpacked kit owned by uid %d" % (dest, owner))
    out["placed"] = dest
elif cmd == "activate":      # activate PREFIX KITS ID OWNER: remember the active kit as KITS/prev, flip PREFIX to KITS/ID
    prefix, kits, kid, owner = sys.argv[2], sys.argv[3], sys.argv[4], int(sys.argv[5])
    restore_prev = sys.argv[6] if len(sys.argv) > 6 else None
    if not NAME_RE.match(kid) or not good_path(prefix):
        fail("bad kit id or prefix")
    check_kits(kits, owner)
    dest = os.path.join(kits, kid)
    if not owned_dir(dest, owner):
        fail("activate: %s is not an unpacked kit owned by uid %d" % (dest, owner))
    old = os.path.realpath(prefix) if os.path.islink(prefix) else None
    prevlink = os.path.join(kits, "prev")
    if restore_prev == "-":
        if os.path.islink(prevlink):
            os.unlink(prevlink)
    elif restore_prev is not None:
        retained = os.path.join(kits, restore_prev)
        if retained not in kit_dirs(kits, owner):
            fail("restore: previous kit %s is not a checked kit directory" % retained)
        flip(prevlink, retained)
    elif old and old != dest:
        flip(prevlink, old)
    flip(prefix, dest)
    out.update(active=dest, prev=os.path.realpath(prevlink) if os.path.islink(prevlink) else None)
elif cmd == "prev-id":       # prev-id KITS OWNER: remember a checked rollback target before activation
    kits, owner = sys.argv[2], int(sys.argv[3])
    prevlink = os.path.join(kits, "prev")
    prev = os.path.realpath(prevlink) if os.path.islink(prevlink) else ""
    print(os.path.basename(prev) if check_kits(kits, owner) and prev in kit_dirs(kits, owner) else "-")
    raise SystemExit(0)
elif cmd == "pending":        # pending KITS OWNER write|read|warming|restoring|clear
    kits, owner, action = sys.argv[2], int(sys.argv[3]), sys.argv[4]
    check_kits(kits, owner)
    journal = os.path.join(kits, ".update-pending.json")
    fields = ("candidate", "previous", "rollback", "state", "service", "admin_rule", "lab_validation")
    def save(row):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=kits, prefix=".pending-", delete=False) as tmp:
            try:
                json.dump(row, tmp)
                tmp.flush()
                os.fchmod(tmp.fileno(), 0o644)
                os.fsync(tmp.fileno())
                os.replace(tmp.name, journal)
            finally:
                if os.path.exists(tmp.name):
                    os.unlink(tmp.name)
    if action == "write":
        if os.path.lexists(journal):
            fail("a team update journal already exists")
        save(dict(zip(fields, sys.argv[5:], strict=True)))
    elif action in ("read", "warming", "restoring"):
        with os.fdopen(os.open(journal, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != owner or info.st_mode & 0o022:
                fail("the team update journal must be a protected regular file")
            row = json.load(stream)
        known = kit_dirs(kits, owner)
        for key in ("candidate", "previous", "rollback"):
            name = row[key]
            if key == "rollback" and name == "-":
                continue
            if not NAME_RE.fullmatch(name) or os.path.join(kits, name) not in known:
                fail("the team update journal names an unavailable kit")
        if not row["state"].startswith("/") or "\n" in row["state"] or not re.fullmatch(r"[a-zA-Z0-9_-]+", row["service"]):
            fail("the team update journal has an invalid state or service account")
        if row["admin_rule"] not in ("0", "1") or row["lab_validation"] not in ("0", "1"):
            fail("the team update journal has invalid installer options")
        phase = row.get("phase", "switching")
        if phase not in ("switching", "warming", "restoring"):
            fail("the team update journal has an invalid phase")
        if action == "read":
            print(*(row[k] for k in fields), phase, sep="\n")
            raise SystemExit(0)
        row["phase"] = action
        save(row)
    elif action == "clear":
        os.unlink(journal)
    else:
        fail("unknown pending update action")
    fd = os.open(kits, os.O_RDONLY | os.O_DIRECTORY)
    os.fsync(fd)
    os.close(fd)
elif cmd == "prune":         # prune PREFIX KITS KEEP_PREV OWNER: remove the kits no process uses
    prefix, kits, keep_prev, owner = sys.argv[2], sys.argv[3], sys.argv[4] == "1", int(sys.argv[5])
    if not check_kits(kits, owner):
        fail("no kit folder")
    active = os.path.realpath(prefix)
    prevlink = os.path.join(kits, "prev")
    prev = os.path.realpath(prevlink) if os.path.islink(prevlink) else None
    removed, in_use = [], {}
    for path in kit_dirs(kits, owner):
        if os.path.dirname(path) != kits or path == active or (keep_prev and path == prev):
            continue
        pids = users(path)
        if pids:
            in_use[path] = pids[:8]
            continue
        shutil.rmtree(path)
        removed.append(path)
    if prev and not os.path.isdir(prev):
        os.unlink(prevlink)
    out.update(removed=removed, in_use=in_use, active=active)
else:
    fail("usage: kits|roots|rules|adopt|kept|place|activate|prev-id|pending|prune")
print(json.dumps(out))
'
STOP_BG_PY='
import contextlib, fcntl, json, os, pwd, select, signal, stat, sys
holder, svc = sys.argv[1:3]
keep_kit = sys.argv[3] if len(sys.argv) > 3 else ""
KEPT = -1
try:
    dfd = os.open(os.path.dirname(holder), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
except Exception as e:
    print("nothing to stop (%s)" % e.__class__.__name__); sys.exit(0)


def stop_holder():
    # Stop the cache job named in the holder file: its pid, None when there is nothing of the service user to stop, KEPT for the staged kit.
    try:
        fd = os.open(os.path.basename(holder), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            print("holder is not a regular file: left alone"); return None
        pid = int(json.loads(os.read(fd, 65536) or b"{}").get("pid") or 0)
        if not 1 < pid < 1 << 22:
            return None
        pfd = os.pidfd_open(pid)
    except Exception as e:
        print("nothing to stop (%s)" % e.__class__.__name__); return None
    try:
        uid = os.stat("/proc/%d" % pid).st_uid
        argv = open("/proc/%d/cmdline" % pid, "rb").read().split(b"\0")
    except OSError:
        return None
    if uid != pwd.getpwnam(svc).pw_uid or b"_cache-build" not in argv or not any(x.endswith(b"frostline.py") for x in argv):
        print("pid %d is not a cache job of the service user: left alone" % pid); return None
    if keep_kit and os.fsencode(os.path.join(keep_kit, "stack/tools/frostline.py")) in argv:
        print("kept pid %d for cache admission on retry" % pid); return KEPT
    with contextlib.suppress(ProcessLookupError):
        signal.pidfd_send_signal(pfd, signal.SIGTERM)
        # Foreground launches can freeze the worker. Let it receive SIGTERM.
        signal.pidfd_send_signal(pfd, signal.SIGCONT)
    poll = select.poll()
    poll.register(pfd, select.POLLIN)
    if not poll.poll(10000):
        with contextlib.suppress(ProcessLookupError):
            signal.pidfd_send_signal(pfd, signal.SIGKILL)
        if not poll.poll(5000):
            sys.exit("the old shared-cache worker did not exit after SIGTERM and SIGKILL")
    return pid


pid = stop_holder()
if pid is None or pid == KEPT:
    sys.exit(0)

# The path remains in place: removing a flock file can create two independent locks.
try:
    lock = os.open("bgcache.lock", os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
except FileNotFoundError:
    lock = None
if lock is not None:
    if not stat.S_ISREG(os.fstat(lock).st_mode):
        sys.exit("the shared-cache lock is not a regular file")
    for attempt in range(3):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            # The old kit can start another worker between the first one dying and our flock: stop that one too, up to twice.
            if attempt == 2 or stop_holder() in (None, KEPT):
                sys.exit("another shared-cache worker acquired the lock during reconciliation")
for name in ("bgcache.holder", "bgcache.starting", "bgcache.want"):
    with contextlib.suppress(FileNotFoundError):
        os.unlink(name, dir_fd=dfd)
# A completed receipt for the staged kit is still useful on retry, even if an old worker owned the lock.
record_kit = None
with contextlib.suppress(OSError, ValueError, AttributeError):
    with os.fdopen(os.open("bgcache.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd), "rb") as record:
        if stat.S_ISREG(os.fstat(record.fileno()).st_mode):
            record_kit = json.loads(record.read(1 << 20)).get("kit")
if not keep_kit or record_kit != keep_kit:
    with contextlib.suppress(FileNotFoundError):
        os.unlink("bgcache.json", dir_fd=dfd)
print("stopped pid %d and released the shared-cache lock" % pid)
'
STOP_BG_SESSION_PY='
import json, os, pwd, re, stat, sys
agent, svc, keep_kit, owner = sys.argv[1:5]
owner, roots = int(owner), sys.argv[5:]
try:
    fd = os.open(agent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    for part in ("devices", "bgcache"):
        fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
    sf = os.open("session.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    if not stat.S_ISREG(os.fstat(sf).st_mode):
        sys.exit(0)
    s = json.loads(os.read(sf, 1 << 20))
    sid, pid = s["id"], int(s["supervisor_pid"])
    if not re.fullmatch(r"bgcache-\d{8}T\d{6}", sid) or s.get("state") in ("ended", "failed") or not 1 < pid < 1 << 22:
        sys.exit(0)
    pfd = os.pidfd_open(pid)
    uid = os.stat("/proc/%d" % pid).st_uid
    argv = open("/proc/%d/cmdline" % pid, "rb").read().split(b"\0")
except SystemExit:
    raise
except Exception:
    sys.exit(0)
cli = next((x for x in argv if x.endswith(b"/stack/tools/frostline.py")), None)
if uid != pwd.getpwnam(svc).pw_uid or b"_supervise" not in argv or os.fsencode(sid) not in argv or cli is None:
    sys.exit(0)
if keep_kit and cli == os.fsencode(os.path.join(keep_kit, "stack/tools/frostline.py")):
    print("note: kept the warm-up %s of the staged kit" % sid); sys.exit(0)
# The service user chose that path (its session file, its process argv): only a kit directory the installer itself lists as a root
# kit, with the whole chain to bin/frostline owned by root (OWNER) and closed to group and others, is ever run.
kit = os.path.realpath(os.path.dirname(os.path.dirname(os.path.dirname(os.fsdecode(cli)))))
def closed(path, kind):
    st = os.lstat(path)
    return kind(st.st_mode) and st.st_uid == owner and not st.st_mode & 0o022
try:
    ok = (kit in roots and closed(kit, stat.S_ISDIR) and closed(os.path.join(kit, "bin"), stat.S_ISDIR)
          and closed(os.path.join(kit, "bin/frostline"), stat.S_ISREG))
except OSError:
    ok = False
if not ok:
    print("note: the warm-up %s runs from %s, which is not a root-owned kit: left alone" % (sid, kit)); sys.exit(0)
print("STOP\t%s\t%s\t%s" % (os.path.join(kit, "bin/frostline"), sid, kit))
'
# REVIEW-1559: stopping the old worker leaves the warm-up session it started on bgcache (an `up` supervisor of the old kit, up to
# 23 min). Take it down with the old kit own `down`, as the service user, so the new kit worker finds the device free. The session
# is read without following links and its supervisor pinned by pidfd and checked (service user, `_supervise`, that session id, a
# kit frostline.py) before anything runs. Best effort: a refusal is a warning, the update goes on.
stop_old_cache_session() {   # stop_old_cache_session AGENT_DIR SVC_USER KEEP_KIT   (STATE, PREFIX, KITS, ROOT_UID from the installer)
  local out line bin sid kit
  local -a roots
  mapfile -t roots < <(python3 -I -c "$KIT_SWITCH_PY" roots "$PREFIX" "$KITS" "$ROOT_UID") || roots=()
  [ "${#roots[@]}" -gt 0 ] || { echo "warning: no root-owned kit directory to take the old warm-up from: left to end by itself"; return 0; }
  out=$(python3 -I -c "$STOP_BG_SESSION_PY" "$1" "$2" "$3" "$ROOT_UID" "${roots[@]}") || { echo "warning: could not read the shared-cache warm-up session"; return 0; }
  printf '%s\n' "$out" | grep -v '^STOP' || true
  line=$(printf '%s\n' "$out" | grep '^STOP' | head -n 1 || true)
  [ -n "$line" ] || return 0
  bin=$(printf '%s' "$line" | cut -f2); sid=$(printf '%s' "$line" | cut -f3); kit=$(printf '%s' "$line" | cut -f4)
  # As the other service-user calls above: sudo -H with the caller identity and the kit and state named explicitly, so the kit that
  # runs is the old one whatever FROSTLINE_HOME the installer inherited; a new session and no stdin, so no terminal of the admin.
  if timeout 240 setsid -w sudo -n -u "$2" -H env -u SUDO_USER -u SUDO_UID -u SUDO_GID -u SUDO_COMMAND -u FROSTLINE_CALLER -u FROSTLINE_DEVICE \
      FROSTLINE_HOME="$kit" FROSTLINE_STATE="$STATE" FROSTLINE_OUTPUT=json "$bin" --device bgcache down --session "$sid" \
      --why "kit update: the old kit warm-up" < /dev/null; then
    echo "stopped the old kit warm-up $sid"
  else
    echo "warning: could not stop the old kit warm-up $sid (rc=$?): it ends by itself within its 23 minutes"
  fi
  return 0
}
# canon4.35.2 (review N1): the state folders belong to the service user, who may already own (and so can replace) any entry
# under STATE. `install -d -o USER` on an existing path followed a planted link and chowned its target to the service user (root
# on upgrade). Create only what is missing (mkdir never follows a link; chown -h never does either), never chown or chmod an
# existing entry, and refuse a link or a non-directory, or an existing folder the service user does not own, with a clear error.
state_dirs() {   # state_dirs STATE SUB...: STATE (its parent is root's) by root, each SUB inside it by the service user
  local d top=$1 par
  for d in "$@"; do
    if [ -L "$d" ]; then echo "install.sh: refusing: $d is a symbolic link (remove it and run the installer again)" >&2; return 1; fi
    if [ -e "$d" ]; then
      [ -d "$d" ] || { echo "install.sh: refusing: $d exists and is not a folder" >&2; return 1; }
      if [ "$(stat -c %U -- "$d")" != "$SVC_USER" ]; then
        # a fresh disk mounted at STATE is root's: STATE alone may be handed over once, when its parent is root's and not
        # writable by others (nothing but root could have put it there)
        par=$(dirname -- "$d")
        if [ "$d" = "$top" ] && [ "$(stat -c %U -- "$d")" = root ] && [ "$(stat -c %U -- "$par")" = root ] && \
           [ $(( 0$(stat -c %a -- "$par") & 022 )) = 0 ]; then
          chown -h -- "$SVC_USER:$SVC_USER" "$d" && chmod 0700 -- "$d" || return 1; continue
        fi
        echo "install.sh: refusing: $d exists and is not owned by $SVC_USER" >&2; return 1
      fi
      continue
    fi
    if [ "$d" = "$top" ]; then mkdir -m 0700 -- "$d" && chown -h -- "$SVC_USER:$SVC_USER" "$d" || return 1
    else runuser -u "$SVC_USER" -- mkdir -m 0700 -- "$d" || return 1; fi   # inside STATE: made by its owner, nothing to chown
  done
}
set +e   # doit handles exit codes itself
trap 'printf "\n  %sStopped.%s Run the installer again to resume.\n" "$Y" "$N"; exit 130' INT

echo "${B}Frostline installer${N} ${D}($([ "$MODE" = check ] && echo 'check only: nothing will change' || echo "log: $LOG"))${N}"

restore_previous_kit() {
  if [ -z "$previous_active" ]; then
    printf '  The active kit has no admitted shared cache. See frostline doctor --host.\n' >&2
    return 1
  fi
  local active
  active=$(readlink -f -- "$PREFIX") || return 1
  if [ "$active" != "$KITS/$KIT_ID" ] && [ "$active" != "$previous_active" ]; then
    printf '  The active kit changed during warm-up. Check frostline update --list.\n' >&2
    return 1
  fi
  python3 -I -c "$KIT_SWITCH_PY" pending "$KITS" "$ROOT_UID" restoring >> "$LOG" 2>&1 || return 1
  # Reuse the installer switch, sudo rules, units and runtime setup for the previous kit.
  # A restore skips the warm gate and preserves the original rollback target and kit directories.
  local -a restore=(--yes --kit "$previous_active" --prefix "$PREFIX" --state "$STATE" --user "$SVC_USER" --team)
  [ "$ADMIN_RULE" = 1 ] || restore+=(--no-admin-rule)
  [ "$LABVAL" = 0 ] || restore+=(--lab-validation)
  local installer="$KITS/$KIT_ID/install/install.sh"
  trap '' INT TERM HUP
  printf '  Restoring the previous kit after the cache warm-up was interrupted or failed.\n' >&2
  if FROSTLINE_INSTALL_RECOVER_PREV="$previous_rollback" FROSTLINE_RECOVERY_CANDIDATE="$KITS/$KIT_ID" \
    bash "$installer" "${restore[@]}" >> "$LOG" 2>&1 &&
    [ "$(readlink -f -- "$PREFIX")" = "$previous_active" ] &&
    [ "$(python3 -I -c "$KIT_SWITCH_PY" prev-id "$KITS" "$ROOT_UID")" = "$previous_rollback" ] &&
    python3 -I -c "$KIT_SWITCH_PY" pending "$KITS" "$ROOT_UID" clear >> "$LOG" 2>&1; then
    printf '  Restored the previous kit after the shared-cache warm-up failed. Retry the update when the host is quiet.\n' >&2
    return 0
  fi
  printf '  Could not restore the previous kit automatically. See %s and frostline update --list.\n' "$LOG" >&2
  return 1
}

abort_team_update() {
  local status=$1
  trap - EXIT
  trap '' INT TERM HUP
  if [ -n "${warm_pid:-}" ]; then
    # sudo relays TERM to the waiter. The cache builder runs in its own session.
    kill -TERM "$warm_pid" 2>/dev/null || true
    wait "$warm_pid" 2>/dev/null || true
  fi
  restore_previous_kit || true
  exit "$status"
}

recover_pending_update() (
  local journal="$KITS/.update-pending.json" row
  local -a fields
  if [ ! -e "$journal" ] && [ ! -L "$journal" ]; then return 0; fi
  row=$(python3 -I -c "$KIT_SWITCH_PY" pending "$KITS" "$ROOT_UID" read) || return 1
  mapfile -t fields <<< "$row"
  KIT_ID=${fields[0]} previous_active="$KITS/${fields[1]}" previous_rollback=${fields[2]}
  STATE=${fields[3]} SVC_USER=${fields[4]} ADMIN_RULE=${fields[5]} LABVAL=${fields[6]}
  if ! state_parents_ok "$STATE"; then return 1; fi
  # Once setup completed, the current kit's durable admission is the commit record. A kill between
  # the waiter reporting success and journal removal must not undo it. A restore in progress still wins.
  if [ "${fields[7]}" = warming ] && [ "$(readlink -f -- "$PREFIX")" = "$KITS/$KIT_ID" ] &&
    sudo -n -u "$SVC_USER" -H env -u SUDO_USER FROSTLINE_HOME="$KITS/$KIT_ID" FROSTLINE_STATE="$STATE" \
      "$KITS/$KIT_ID/bin/frostline" wait --for cache-ready --timeout 1 --json >> "$LOG" 2>&1; then
    python3 -I -c "$KIT_SWITCH_PY" pending "$KITS" "$ROOT_UID" clear >> "$LOG" 2>&1 || return 1
    printf '  The interrupted update completed. Keeping %s.\n' "$KIT_ID" >&2
    if [ "$RECOVER_ONLY" = 1 ]; then
      printf 'frostline-update-recovery {"state":"kept","kit":"%s"}\n' "$KIT_ID"
    fi
    return 0
  fi
  printf '  Recovering a previous interrupted Frostline team update.\n' >&2
  restore_previous_kit
)

KITS="${PREFIX}-kits"
recover_prev=${FROSTLINE_INSTALL_RECOVER_PREV:-}
if [ "$MODE" = install ] && [ -z "$recover_prev" ]; then
  if ! recover_pending_update; then
    printf 'install.sh: could not recover the interrupted team update; see %s\n' "$LOG" >&2
    exit 1
  fi
  [ "$RECOVER_ONLY" = 0 ] || exit 0
fi

# ---- 0. kit and machine identity -------------------------------------------------------------------------------------
if [ -e /run/ios-linux-lab-1000/frostline-canon3/CHECKPOINT.md ] || [ -e /etc/frostline/lab ]; then
  if [ "$MODE" = install ] && [ "$LABVAL" = 1 ]; then warn "not a Frostline lab" "lab tree detected; --lab-validation: installing beside it"
  elif [ "$MODE" = install ]; then bad "not a Frostline lab" "lab tree detected: refusing to install here"; exit 1
  else warn "not a Frostline lab" "lab tree detected: an install would refuse"; fi
else ok "not a Frostline lab"; fi
KIT_SHA=""; KIT_VER=""; KIT_DIR=0
# REVIEW-1430 r2: the one kit name (KIT-FILES.json on stdin): "canon X.Y.Z" from the release, else the format version. Every kit
# id (kit_id below) comes from it: the kit being installed, an unpacked --kit DIR and an adopted unversioned kit alike.
kit_name(){ python3 -c 'import json,re,sys;d=json.load(sys.stdin);m=re.search(r"canon(\d+\.\d+(?:\.\d+){0,2})",str(d.get("release") or ""));print("canon "+m.group(1) if m else d.get("version",""))'; }
if [ -n "$KIT" ] && [ -d "$KIT" ]; then
  # REVIEW-1430 F4: an already unpacked kit in PREFIX-kits (frostline update --rollback re-activates the previous one): a
  # checked kit directory there whose own content hash names it; nothing is unpacked, the rest of the install runs as usual.
  kd=$(realpath -e -- "$KIT" 2>/dev/null || true); kst=$(stat -c '%u %a' -- "$kd" 2>/dev/null || true)
  if [ -n "$kd" ] && [ -n "$kst" ] && [ "$(dirname -- "$kd")" = "${PREFIX}-kits" ] && [ ! -L "$KIT" ] && \
     [ "${kst%% *}" = "$ROOT_UID" ] && [ $(( 8#${kst#* } & 8#022 )) -eq 0 ] && [ -f "$kd/stack/KIT-FILES.json" ]; then
    KIT_SHA=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["content_sha256"])' "$kd/stack/KIT-FILES.json")
    KIT_VER=$(kit_name < "$kd/stack/KIT-FILES.json")
    KIT="$kd"; KIT_DIR=1
    ok "kit" "$(basename "$kd") (unpacked in ${PREFIX}-kits, $KIT_VER, content ${KIT_SHA:0:12})"
  else bad "kit" "$KIT is not an unpacked kit directory in ${PREFIX}-kits owned by root"; fi
elif [ -n "$KIT" ]; then
  if [ -f "$KIT" ]; then
    if [ "$(od -An -tx1 -N4 -- "$KIT" | tr -d '[:space:]')" = 28b52ffd ] && ! command -v zstd >/dev/null; then
      echo "install.sh: this kit needs zstd. Run sudo apt-get install -y zstd, then retry." >&2
      exit 2
    fi
    members=$(tar -tf "$KIT" 2>/dev/null) || { bad "kit" "$KIT is not a readable tar"; members=""; }
    missing_k=()
    for m in ./bin/frostline ./stack/tools/frostline.py ./stack/tools/kit_verify.py ./stack/tools/frostline_derive.py \
             ./stack/tools/frostline_runtimes.py ./stack/runtimes/runtime_descriptor.py \
             ./stack/KIT-FILES.json ./stack/core.json ./install/systemd/frostline-gc.service ./install/systemd/frostline-gc.timer; do
      grep -qxF -- "$m" <<< "$members" || missing_k+=("$m")
    done
    grep -q '^\./stack/setup/manifests/' <<< "$members" || missing_k+=("./stack/setup/manifests/*")
    grep -q '^\./stack/runtimes/ios-.*\.json$' <<< "$members" || missing_k+=("./stack/runtimes/ios-*.json")   # #1255 review R3
    if [ ${#missing_k[@]} -eq 0 ]; then
      KIT_SHA=$(tar -xOf "$KIT" ./stack/KIT-FILES.json | python3 -c 'import json,sys;print(json.load(sys.stdin)["content_sha256"])')
      KIT_VER=$(tar -xOf "$KIT" ./stack/KIT-FILES.json | kit_name)
      ok "kit" "$(basename "$KIT") ($(du -h "$KIT" | cut -f1), $KIT_VER, content ${KIT_SHA:0:12})"
    else bad "kit" "$KIT lacks: ${missing_k[*]}"; fi
  else bad "kit" "$KIT not found"; fi
else
  [ "$MODE" = install ] && bad "kit" "no frostline-kit-*.tar or .tar.zst next to install.sh: pass --kit FILE" || warn "kit" "no kit found: kit checks skipped (pass --kit FILE)"
fi
RESUME=0; UPGRADE=0; LEGACY=0; OLD_ID=""
kit_id(){ printf '%s-%s' "${1:-kit}" "${2:0:12}" | tr -c 'A-Za-z0-9._-' '-'; }
KIT_ID=$(kit_id "$KIT_VER" "$KIT_SHA")
if [ "$KIT_DIR" = 1 ] && [ "$(basename -- "$KIT")" != "$KIT_ID" ]; then bad "kit" "$KIT is not named for its content ($KIT_ID)"; fi
if [ -e "$PREFIX" ]; then
  cur=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["content_sha256"])' "$PREFIX/stack/KIT-FILES.json" 2>/dev/null || true)
  if [ -n "$cur" ] && [ "$cur" = "$KIT_SHA" ]; then RESUME=1; ok "prefix" "$PREFIX holds this kit: resuming"
  elif [ -n "$cur" ] && [ -n "$KIT_SHA" ] && [ -x "$PREFIX/bin/frostline" ]; then   # canon4.23: upgrade in place
    UPGRADE=1; curver=$(python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d.get("release") or d.get("version",""))' "$PREFIX/stack/KIT-FILES.json" 2>/dev/null || true)   # canon4.37.6 (DOGFOOD-2 N4): the release (canon4.37.5), not the kit format number (4.12.0)
    ok "prefix" "$PREFIX holds Frostline ${curver:-${cur:0:12}}: upgrading beside it (runtime, apps and state kept)"
  else bad "prefix" "$PREFIX holds another install (remove it, or pass --prefix DIR)"; fi
  if [ "$UPGRADE" = 1 ] && [ ! -L "$PREFIX" ]; then   # an unversioned kit (a plain directory): adopted into KITS once
    LEGACY=1; OLD_ID=$(kit_id "$(kit_name < "$PREFIX/stack/KIT-FILES.json")" "$cur")
    warn "prefix" "$PREFIX is an unversioned kit: this one upgrade stops the running devices (later ones do not)"
  fi
else ok "prefix" "$PREFIX (new)"; fi

WRAP=/usr/local/bin/frostline
# REVIEW-1430 r2: the wrapper carries a marker line naming its PREFIX (WRAP_MARK); a wrapper from before versioned kits names
# "$PREFIX/" in its exec lines instead. The marker ends in "/" so that an older installer (whose ours() looks for "$PREFIX/"
# and the "frostline (install.sh)" line) still recognises this wrapper: going back to an older kit by its tarball works.
WRAP_MARK="# frostline-wrapper prefix=$PREFIX/"
ours(){ [ -f "$1" ] && [ ! -L "$1" ] && grep -qF 'frostline (install.sh)' "$1" && { grep -qxF "$WRAP_MARK" "$1" || grep -qF "$PREFIX/" "$1"; }; }
ours_old(){ [ -f "$1" ] && [ ! -L "$1" ] && grep -qF "exec $PREFIX/bin/frostline" "$1"; }
if [ -e "$WRAP" ] || [ -L "$WRAP" ]; then
  if ours "$WRAP" || ours_old "$WRAP"; then ok "command" "$WRAP (this install's)"
  elif [ "$LABVAL" = 1 ]; then WRAP=/usr/local/sbin/frostline
    if { [ -e "$WRAP" ] || [ -L "$WRAP" ]; } && ! ours "$WRAP" && ! ours_old "$WRAP"; then bad "command" "$WRAP exists and is not this install's"
    else warn "command" "/usr/local/bin/frostline is the lab's; --lab-validation: $WRAP"; fi
  else bad "command" "$WRAP exists and is not Frostline's ($(readlink "$WRAP" 2>/dev/null || echo file)): remove it first"; fi
else ok "command" "$WRAP (new)"; fi

# ---- 1. platform -----------------------------------------------------------------------------------------------------
arch=$(uname -m); [ "$arch" = aarch64 ] && ok "arch" "$arch" || bad "arch" "$arch (Frostline runs on arm64 Linux only)"
. /etc/os-release 2>/dev/null || true
[ "${ID:-}" = ubuntu ] && [ "${VERSION_ID:-}" = 24.04 ] && ok "os" "$PRETTY_NAME" || warn "os" "${PRETTY_NAME:-unknown} (tested: Ubuntu 24.04 LTS)"
kv=$(uname -r); kmaj=${kv%%.*}; krest=${kv#*.}; kmin=${krest%%.*}
{ [ "$kmaj" -gt 6 ] || { [ "$kmaj" -eq 6 ] && [ "$kmin" -ge 8 ]; }; } && ok "kernel" "$kv" || bad "kernel" "$kv (needs 6.8 or newer)"
# lab 3 v161 (MEASURED on Ubuntu 24.04 6.8.0-1073-azure): without the PROCMAP_QUERY ioctl (Linux 6.11+) no app ever draws:
# mldr's VM guard and the TPIDRRO emulation fail closed. Ask the running kernel (a backport passes); frostline_hostcheck.py
# procmap_query_check is the same probe for `frostline doctor --host`.
pq=$(python3 -c 'import errno,fcntl,os,struct
try:
    fd=os.open("/proc/self/maps",os.O_RDONLY)
    fcntl.ioctl(fd,0xC0686611,bytearray(struct.pack("<QQQ",104,0x10,0)+bytes(80)),True); print("ok")
except OSError as e: print("missing" if e.errno in (errno.ENOTTY,errno.EINVAL,errno.EOPNOTSUPP) else "unknown:"+(e.strerror or "?"))' 2>/dev/null || echo "unknown:no python3")
case "${kv##*-}" in azure) kpkg=linux-azure;; aws) kpkg=linux-aws;; gcp) kpkg=linux-gcp;; oracle) kpkg=linux-oracle;; *) kpkg=linux-generic-hwe-24.04;; esac
case "$pq" in
  ok) ok "kernel PROCMAP_QUERY" "answered" ;;
  missing) bad "kernel PROCMAP_QUERY" "$kv lacks it (Linux 6.11+; Ubuntu 24.04's 6.8 GA and -lts-24.04 kernels lack it): sudo apt-get install -y $kpkg && sudo reboot, then run this installer again" ;;
  *) warn "kernel PROCMAP_QUERY" "could not probe (${pq#unknown:})" ;;
esac
# gpu trial (MEASURED on AWS g5g, Graviton2): Frostline's core and Apple's JavaScriptCore use instructions an ARMv8.2 CPU
# lacks; every launch then dies with SIGILL. Stop here with the reason (frostline_hostcheck.py CPU_REQUIRED is the same list).
if [ "$arch" = aarch64 ]; then
  feats=" $(awk -F: '/^Features/{print $2; exit}' /proc/cpuinfo 2>/dev/null) "; cpumiss=""
  for f in ilrcpc jscvt atomics asimdrdm lrcpc; do case "$feats" in *" $f "*) ;; *) cpumiss="$cpumiss $f" ;; esac; done
  cpupart=$(awk -F: '/^CPU part/{gsub(/ /,"",$2); print $2; exit}' /proc/cpuinfo 2>/dev/null)
  if [ "$feats" = "  " ]; then warn "cpu features" "no feature list in /proc/cpuinfo"
  elif [ -n "$cpumiss" ]; then bad "cpu features" "CPU part ${cpupart:-?} lacks:$cpumiss (needs ARMv8.4 at Apple M1 level: Neoverse N2/V2 or newer, e.g. Azure Dpsv6, AWS Graviton4; Graviton2, Ampere Altra and Cortex-A7x boards cannot run Frostline)"
  else ok "cpu features" "ilrcpc jscvt (part ${cpupart:-?})"; fi
fi
ps=$(getconf PAGESIZE); [ "$ps" = 4096 ] && ok "page size" "$ps" || bad "page size" "$ps (needs 4 KiB pages; 16K/64K kernels can't run Darling arm64)"
ncpu=$(nproc --all)
if [ "$ncpu" -ge 4 ]; then ok "cpus" "$ncpu"
elif [ "$ncpu" -ge 2 ]; then warn "cpus" "$ncpu (works; launches are faster with 4+)"
else bad "cpus" "$ncpu (needs 2 or more)"; fi
# canon4.37.9 (setup 5): the machine floors, in this one block. frostline_hostcheck.py carries the same two memory numbers and
# tools/tests/test_floors.py compares them with these lines. MEASURED on fresh VMs with 4.37.8.2: setup peaks at 6.0 GiB of
# memory and 35 GB of disk; installs forced at 7.8 GiB and at 41 GB free completed and launched apps. Memory is compared in
# MiB of MemTotal, because a machine sold as 8 GiB reports about 7.7 GiB and one sold as 12 GiB about 11.6 GiB.
FLOOR_MEM_MIB=7400    # an 8 GiB machine: below this the install is refused
WARN_MEM_MIB=11400    # below a 12 GiB machine: a warning, not a refusal
FLOOR_DISK_GB=45      # free space for a first install (no runtime on this machine yet)
SETUP_KEEP_FREE_GB=15 # what `frostline setup` must leave free on a first install. It was 30: with that, setup refused a machine
                      # this block had just accepted ("setup needs 17.8 GB with 30.0 GB kept free; 42.7 GB free"). The largest ask of
                      # setup is 26.3 GB (the disk image 8.5 GB + the runtime 17.8 GB, when setup needs a DMG); tests/test_floors.py checks
                      # that this number and that ask fit under FLOOR_DISK_GB
mem_mib=$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo); mem=$(awk '/MemTotal/{printf "%.1f", $2/1048576}' /proc/meminfo)
if [ "$mem_mib" -ge "$WARN_MEM_MIB" ]; then ok "memory" "${mem} GiB"
elif [ "$mem_mib" -ge "$FLOOR_MEM_MIB" ]; then warn "memory" "${mem} GiB (works; 12 GiB or more is recommended, 16 GiB is the tested size)"
else bad "memory" "${mem} GiB (needs an 8 GiB machine or larger)"; fi
dfp="$STATE"; while [ ! -e "$dfp" ] && [ "$dfp" != / ]; do dfp=$(dirname "$dfp"); done   # canon4.26: STATE may be its own disk
free_gb=$(df --output=avail -BG "$dfp" 2>/dev/null | tail -1 | tr -dc 0-9); free_gb=${free_gb:-0}
if [ -n "$IMAGE" ] && [ "$IMAGE" != - ] && [ ! -r "$IMAGE" ]; then bad "image" "$IMAGE is not a readable file"; fi
if [ -d "$STATE/cache/runtimes/ios-26.5-23F77-arm64" ]; then need_gb=20; why_gb="the runtime is already here; launches need about 5 GB each"
elif [ -n "$IMAGE" ]; then need_gb=13; why_gb="the 8.7 GB runtime image, 3.2 GB derived inputs, plus a launch"
else need_gb=$FLOOR_DISK_GB; why_gb="17 GB runtime, about 18 GB more while setting up, plus launches"; fi
[ "$free_gb" -ge "$need_gb" ] && ok "disk" "${free_gb} GB free for $STATE" || bad "disk" "${free_gb} GB free for $STATE (needs $need_gb: $why_gb)"
command -v systemctl >/dev/null && [ -d /run/systemd/system ] && ok "systemd" "$(systemctl --version | head -1)" || bad "systemd" "systemd must be PID 1 (launches are systemd --user units)"
# lab 4 L4-0246 (review #5 N5): with user_allow_other, a FUSE mount in a launch folder can make the root helpers wait forever
if grep -qs '^[[:space:]]*user_allow_other' /etc/fuse.conf; then warn "fuse" "/etc/fuse.conf has user_allow_other: a FUSE mount in a launch folder can hang frostline snapshot and the image helper; remove it unless you need it"; fi

# ---- 2. packages -----------------------------------------------------------------------------------------------------
# canon4.15 (lab 3 v34 0223): the kit carries prebuilt DNS-SD and LZFSE helpers, so a C compiler is optional (local fallbacks only)
# lab 4 t90 (clean-box dogfood: `frostline flow` on a scoreboard .json flow failed "drawn check failed: No module named 'PIL'"):
# flows check pixels (drawn content, colour, frame motion) with Pillow and numpy; they install with binutils in the background.
PKGS=(python3 git xz-utils zstd curl ca-certificates iproute2 util-linux binutils python3-pil python3-numpy)
OPT=(gdb strace bpftrace)   # canon4.35.1: build-essential installs after the install (below)
missing=(); for p in "${PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p"); done
pyv=$(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null || echo 0); python3 -c 'import sys;sys.exit(sys.version_info<(3,10))' 2>/dev/null && ok "python" "$pyv" || bad "python" "$pyv (needs 3.10+)"
mo=(); for p in "${OPT[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || mo+=("$p"); done
[ ${#mo[@]} -eq 0 ] && ok "diagnostics (optional)" "${OPT[*]}" || say INFO "diagnostics (optional)" "not installed: ${mo[*]} (frostline snapshot / doctor --sigtrace)"

# ---- 3. kernel settings ----------------------------------------------------------------------------------------------
SYSCTL_FILE=/etc/sysctl.d/60-frostline.conf; want=(); floors=()
SYSCTL_DIRS=(/etc/sysctl.d /run/sysctl.d /usr/local/lib/sysctl.d /usr/lib/sysctl.d /lib/sysctl.d); SYSCTL_CONF=/etc/sysctl.conf
chk() {
  local k=$1 min=$2 cur
  cur=$(sysctl -n "$k" 2>/dev/null) || cur=0
  if [[ "$cur" =~ ^[0-9]+$ ]] && [ "$cur" -ge "$min" ]; then
    ok "sysctl $k" "$cur"
    floors+=("$k = $cur")
  else
    want+=("$k")
    floors+=("$k = $min")
  fi
}
chk fs.inotify.max_user_watches 262144
# MEASURED on lab 5: the shared service user exhausted the default 128 at 22 devices. Later devices' displays fell
# back to 60 Hz polling. MEASURED with the idle stack (11-22, lab 5, Settings): about 9 instances per device (111 at 12,
# 201 at 22 devices for the service user), so the default 128 runs out near 14 devices; 8192 leaves ample headroom for
# dense hosts and other users of inotify. This is a ceiling, not an allocation.
chk fs.inotify.max_user_instances 8192
chk vm.max_map_count 1048576
chk kernel.pid_max 4194304

sysctl_config() {
  local input=$SYSCTL_FILE
  [ -e "$input" ] || input=/dev/null
  awk -v newfile="$([ "$input" = /dev/null ] && echo 1)" -v settings="$(printf '%s\n' "${floors[@]}")" '
    BEGIN {
      n = split(settings, rows, "\n")
      for (i = 1; i <= n; i++) {
        split(rows[i], fields, " = ")
        keys[i] = fields[1]
        floor[fields[1]] = fields[2]
      }
      if (newfile) print "# Frostline (install.sh)"
    }
    /^[[:space:]]*[^#;=[:space:]][^=]*=/ {
      eq = index($0, "=")
      key = substr($0, 1, eq - 1)
      gsub(/^[[:space:]]*-?[[:space:]]*|[[:space:]]+$/, "", key)
      # sysctl treats slash-first keys as path syntax.
      if (index(key, "/") && !index(key, ".")) gsub(/\//, ".", key)
      if (key in floor) {
        seen[key] = 1
        rhs = substr($0, eq + 1)
        value = rhs
        sub(/[;#].*$/, "", value)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", value)
        if (value !~ /^[0-9]+$/ || value + 0 < floor[key] + 0) {
          suffix = match(rhs, /[[:space:]]*[;#]/) ? substr(rhs, RSTART) : ""
          $0 = substr($0, 1, eq) " " floor[key] suffix
        }
      }
    }
    { print }
    END {
      for (i = 1; i <= n; i++) if (!(keys[i] in seen)) print rows[i]
    }
  ' "$input"
}

# Persisted settings that sysctl --system would replay AFTER our file and that set a managed key below its floor.
# Read-only: prints "file:line: key = value" for each one. Order follows sysctl --system: drop-ins sorted by name
# (the first directory wins for a repeated name), then /etc/sysctl.conf last.
sysctl_later_overrides() {
  local LC_ALL=C dir f base seen=" " rows="" later=()
  for dir in "${SYSCTL_DIRS[@]}"; do
    for f in "$dir"/*.conf; do
      [ -f "$f" ] || continue
      base=${f##*/}
      case "$seen" in *" $base "*) continue ;; esac
      seen+="$base "
      [[ "$base" > "${SYSCTL_FILE##*/}" ]] && rows+="$base"$'\t'"$f"$'\n'
    done
  done
  while IFS=$'\t' read -r base f; do [ -n "$f" ] && later+=("$f"); done < <(printf '%s' "$rows" | sort -t $'\t' -k1,1)
  [ -f "$SYSCTL_CONF" ] && later+=("$SYSCTL_CONF")
  [ ${#later[@]} -gt 0 ] || return 0
  awk -v settings="$(printf '%s\n' "${floors[@]}")" '
    BEGIN { n = split(settings, rows, "\n"); for (i = 1; i <= n; i++) { split(rows[i], f, " = "); floor[f[1]] = f[2] } }
    /^[[:space:]]*[^#;=[:space:]][^=]*=/ {
      eq = index($0, "="); key = substr($0, 1, eq - 1); gsub(/^[[:space:]]*-?[[:space:]]*|[[:space:]]+$/, "", key)
      if (index(key, "/") && !index(key, ".")) gsub(/\//, ".", key)
      value = substr($0, eq + 1); sub(/[;#].*$/, "", value); gsub(/^[[:space:]]+|[[:space:]]+$/, "", value)
      if ((key in floor) && value ~ /^[0-9]+$/) { last[key] = FILENAME ":" FNR ": " key " = " value; lastv[key] = value + 0 }
    }
    END { for (k in last) if (lastv[k] < floor[k] + 0) print last[k] }
  ' "${later[@]}" 2>/dev/null | sort
}

# Raises the persisted floors in Frostline's own drop-in and, for each managed key whose live value is below its floor,
# that key alone with sysctl -w. It never runs sysctl --system or -p (that replays every drop-in on the box and can
# change settings Frostline does not own), and it never replaces a symlink or any file other than its own.
apply_sysctl_floors() {
  local tmp entry key minimum actual rc=0 changed=0 line
  if [ -L "$SYSCTL_FILE" ] || { [ -e "$SYSCTL_FILE" ] && [ ! -f "$SYSCTL_FILE" ]; }; then
    printf '%s is %s, not a regular file. Frostline will not replace it or write through it, so nothing was changed. Remove it or make it a regular file, then run the installer again; the settings Frostline needs are:\n' \
      "$SYSCTL_FILE" "$([ -L "$SYSCTL_FILE" ] && echo "a symlink to $(readlink -- "$SYSCTL_FILE")" || echo "not a regular file")" >&2
    printf '  %s\n' "${floors[@]}" >&2
    return 1
  fi
  if ! cmp -s "$SYSCTL_FILE" <(sysctl_config); then
    tmp=$(mktemp "$SYSCTL_FILE.XXXXXX") || return 1
    if ! { sysctl_config > "$tmp" &&
           { if [ -e "$SYSCTL_FILE" ]; then
               chown --reference="$SYSCTL_FILE" "$tmp" && chmod --reference="$SYSCTL_FILE" "$tmp"
             else
               chmod 0644 "$tmp"
             fi; } &&
           mv -f -- "$tmp" "$SYSCTL_FILE"; }; then
      rm -f -- "$tmp"
      return 1
    fi
    echo "sysctl: updated $SYSCTL_FILE"
    changed=1
  fi
  for entry in "${floors[@]}"; do
    key=${entry%% = *}
    minimum=${entry##* = }
    actual=$(sysctl -n "$key" 2>/dev/null) || actual=unavailable
    if ! [[ "$actual" =~ ^[0-9]+$ ]] || [ "$actual" -lt "$minimum" ]; then
      if sysctl -w "$key=$minimum" >/dev/null; then
        echo "sysctl: raised $key from $actual to $minimum"
        changed=1
      else
        printf 'sysctl -w %s=%s failed\n' "$key" "$minimum" >&2
        rc=1
      fi
    fi
  done
  for entry in "${floors[@]}"; do
    key=${entry%% = *}
    minimum=${entry##* = }
    actual=$(sysctl -n "$key" 2>/dev/null) || actual=unavailable
    if ! [[ "$actual" =~ ^[0-9]+$ ]] || [ "$actual" -lt "$minimum" ]; then
      printf 'sysctl %s is %s after setting it (needs at least %s).\n' "$key" "$actual" "$minimum" >&2
      rc=1
    fi
  done
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    key=${line##*: }; key=${key%% = *}
    for entry in "${floors[@]}"; do [ "${entry%% = *}" = "$key" ] && minimum=${entry##* = }; done
    printf 'sysctl: %s is loaded after %s and sets a value below the floor (needs at least %s); it would lower the setting again at boot. Raise or remove it.\n' \
      "$line" "$SYSCTL_FILE" "$minimum" >&2
    rc=1
  done < <(sysctl_later_overrides)
  [ "$changed" = 1 ] || echo "sysctl: nothing to change"
  return "$rc"
}

stage_kit() {
  doit "Kit folder $KITS" python3 -I -c "$KIT_SWITCH_PY" kits "$KITS" "$ROOT_UID"
  if python3 -I -c "$KIT_SWITCH_PY" kept "$KITS" "$KIT_ID" "$KIT_SHA" "$ROOT_UID" >/dev/null 2>&1; then
    ok "Files in $KITS/$KIT_ID" "kept (checked: root-owned, not group or world writable)"
  elif [ "$KIT_DIR" = 1 ]; then
    printf 'install.sh: the unpacked kit is no longer protected or complete: %s\n' "$KIT" >&2
    exit 1
  else
    doit "Unpack $KITS/$KIT_ID" bash -c '
      set -e
      rm -rf -- "$1"
      mkdir -m 0755 -- "$1"
      tar -xf "$2" -C "$1" --no-same-owner
      chown -R root:root "$1"
      chmod -R a+rX,go-w "$1"
    ' _ "$KITS/$KIT_ID.partial" "$KIT"
  fi
  doit "Kit in place: $KITS/$KIT_ID" python3 -I -c "$KIT_SWITCH_PY" place "$KITS" "$KIT_ID" "$ROOT_UID"
}

detach_team_update() {
  kill "$follower" 2>/dev/null || true
  printf '  The team update continues through systemd. Progress: %s/progress\n' "$job" >&2
  exit "$1"
}

team_warm_override() {
  local file=$1 owner mode size seconds
  if [ ! -e "$file" ] && [ ! -L "$file" ]; then return 0; fi
  if [ -L "$file" ] || [ ! -f "$file" ] || ! state_parents_ok "$file" >/dev/null ||
    ! read -r owner mode size < <(stat -c '%u %a %s' -- "$file") ||
    [ "$owner" != "$ROOT_UID" ] || [ $((8#$mode & 8#022)) -ne 0 ]; then
    printf 'install.sh: %s must be a root-owned regular file, not writable by group or others.\n' "$file" >&2
    return 2
  fi
  seconds=$(head -c 5 -- "$file") || return 2
  if [ "$size" -gt 5 ] || ! [[ "$seconds" =~ ^[1-9][0-9]{0,3}$ ]] || [ "$seconds" -gt 7200 ]; then
    printf 'install.sh: %s must contain an integer from 1 to 7200 seconds.\n' "$file" >&2
    return 2
  fi
  printf '%s\n' "$seconds"
}

run_detached_team_update() {
  local candidate="$KITS/$KIT_ID" job launcher follower status unit_status progress_fd status_fd
  local -a args=("${INSTALL_ARGS[@]}" --yes --kit "$candidate")
  if [ -z "$TEAM_WARM_TIMEOUT" ]; then
    TEAM_WARM_TIMEOUT=$(team_warm_override /etc/frostline/update-warm-seconds) || return $?
    [ -z "$TEAM_WARM_TIMEOUT" ] || args+=(--warm-timeout "$TEAM_WARM_TIMEOUT")
  fi
  local -a pass_env=(--setenv=FROSTLINE_TEAM_UPDATE=1)
  local key
  for key in SUDO_USER FROSTLINE_SETUP_CACHE FROSTLINE_NO_METAL_LIBS FROSTLINE_NO_SHADER_COMPILER FROSTLINE_NO_FFMPEG FROSTLINE_NO_BUILD_ESSENTIAL; do
    [ -z "${!key+x}" ] || pass_env+=("--setenv=$key=${!key}")
  done
  job=$(mktemp -d /var/tmp/frostline-team-update.XXXXXXXX) || return 1
  if [ -n "$IMAGE" ]; then
    if [ "$IMAGE" = - ]; then cat <&3 > "$job/image"; else cp --reflink=auto -- "$IMAGE" "$job/image"; fi
    status=$?
    if [ "$status" != 0 ]; then rm -rf -- "$job"; return "$status"; fi
    args+=(--image "$job/image")
  fi
  if ! { : > "$job/progress" && : > "$job/status" &&
    exec {progress_fd}<"$job/progress" {status_fd}<"$job/status"; }; then
    rm -rf -- "$job"; return 1
  fi
  # PID 1 receives the actual locked descriptor. All three streams are regular files, independent
  # of the SSH session. The follower can drain the last lines even after the unit removes the files.
  # Environment expansion is off, so the stop hook receives single-dollar shell variables.
  systemd-run --quiet --wait --pipe --collect --service-type=exec --property=KillMode=process --expand-environment=no \
    --property="ExecStopPost=/bin/sh -c 'echo \"\$EXIT_STATUS\" > \"\$1/status\"; rm -rf -- \"\$1\"' _ $job" \
    "--setenv=FROSTLINE_TEAM_UPDATE_JOB=$job" \
    --unit="${job##*/}" "${pass_env[@]}" \
    /bin/bash "$candidate/install/install.sh" "${args[@]}" <&"$install_lock" >> "$job/progress" 2>&1 &
  launcher=$!
  exec {install_lock}>&-
  tail --pid="$launcher" -n +1 -s 0.2 -f "/proc/self/fd/$progress_fd" &
  follower=$!
  trap 'detach_team_update 130' INT
  trap 'detach_team_update 143' TERM
  trap 'detach_team_update 129' HUP
  wait "$launcher"; status=$?
  wait "$follower" || true
  trap - INT TERM HUP
  if read -r unit_status <&"$status_fd" && [[ "$unit_status" =~ ^[0-9]{1,3}$ ]] && [ "$unit_status" -le 255 ]; then
    status=$unit_status
  elif [ "$status" = 0 ]; then
    printf 'install.sh: the detached update did not report its exit status.\n' >&2
    status=1
  fi
  exec {progress_fd}<&- {status_fd}<&-
  rm -rf -- "$job"
  return "$status"
}

# ---- preflight result: stop before any change ---------------------------------------------------------------------------
if [ "$FAIL" -gt 0 ]; then
  echo; echo "  ${R}${BADM}${N} ${B}This machine can't run Frostline yet${N} ($FAIL problem$([ $FAIL = 1 ] || echo s) above). Nothing was changed."
  [ "$MODE" = install ] && [ "$FORCE" = 0 ] && { echo "    ${D}Next:${N} fix them and run the installer again (or --force for an unsupported experiment)"; exit 1; }
fi
CPU_MODEL=$(lscpu 2>/dev/null | awk -F: '/Model name/{gsub(/^ +/,"",$2);print $2;exit}')
[ "$FAIL" = 0 ] && echo "  ${G}${OKM}${N} This machine is ready  ${D}(arm64 · ${PRETTY_NAME:-Linux} · kernel ${kv%%-*} · ${ncpu} CPUs · ${mem} GiB · ${free_gb} GB free)${N}"
if [ "$MODE" = install ] && [ "$ASK" = 1 ]; then
  echo
  echo "  It will install Frostline ${KIT_VER} into $PREFIX, keep its state in $STATE (service user \"$SVC_USER\"),"
  [ "$RUN_SETUP" = 1 ] && echo "  then download Apple's iOS 26.5 simulator runtime (8.5 GB, anonymous) and check every file, then build this machine's shared cache once. About 12 minutes."
  printf "  Go ahead? [Y/n] "; read -r ans || ans=n
  case "$ans" in (''|y|Y|yes|YES) ;; (*) echo "  Nothing was changed."; exit 0;; esac
fi
[ "$MODE" = install ] && PHASE=apply
team_update=0
if [ "$PHASE" = apply ] && [ "$TEAM" = 1 ] && [ "$KEEP_PREV" = 1 ]; then
  if [ "${FROSTLINE_TEAM_UPDATE:-0}" = 1 ]; then
    team_update=1
  elif [ "$KIT_DIR" = 0 ]; then
    stage_kit
    if ! cmp -s -- "$0" "$KITS/$KIT_ID/install/install.sh"; then
      printf 'install.sh: the staged kit does not carry this installer; use the installer supplied with that kit.\n' >&2
      exit 1
    fi
    run_detached_team_update
    exit $?
  fi
fi
echo
export DEBIAN_FRONTEND=noninteractive
# canon4.21 goal 3: binutils (readelf/nm, first needed by setup's first launch, ~10 min later) installs in the background while
# setup downloads and unpacks; setup's first launch waits for /run/frostline-install-packages.pending to go (MEASURED canon4.21
# r1 VMs: "Packages (binutils)" 15-23 s in the foreground). Everything else setup needs from the start stays in the foreground.
LATE=(binutils python3-pil python3-numpy); early=(); late=()
for p in "${missing[@]}"; do case " ${LATE[*]} " in (*" $p "*) late+=("$p");; (*) early+=("$p");; esac; done
PKG_MARK=/run/frostline-install-packages.pending; PKG_RC=/run/frostline-install-packages.rc; PKG_PID=""
# canon4.37.9 (setup 6): refresh the package lists once before the first install, whenever a package is missing. MEASURED on a
# fresh VM with zstd removed and stale lists: apt-get ended with "has no installation candidate" and no next step. A refresh
# that fails does not stop the install (one unreachable extra source must not block packages the main archive serves): it is
# said and logged, and the install goes on with the lists this machine has. A package step that fails names the command to run.
pkg_next() { echo "sudo apt-get update && sudo apt-get install -y $*   then run this installer again (it resumes)"; }
if [ ${#missing[@]} -gt 0 ] && [ "$PHASE" = apply ]; then
  log "RUN Package lists: apt-get update -qq"
  apt-get update -qq >> "$LOG" 2>&1 || { log "apt-get update failed; going on with the package lists this machine has"; warn "package lists" "could not be refreshed (apt-get update failed); going on with the lists this machine has"; }
fi
if [ ${#early[@]} -gt 0 ]; then DOIT_NEXT=$(pkg_next "${early[*]}"); doit "Packages (${early[*]})" apt-get install -y -qq --no-install-recommends "${early[@]}"; unset DOIT_NEXT; fi
if [ ${#late[@]} -gt 0 ] && [ "$PHASE" = apply ] && [ "$RUN_SETUP" = 1 ]; then
  rm -f "$PKG_RC"; : > "$PKG_MARK"; log "RUN Packages (${late[*]}), in the background: apt-get install ${late[*]}"
  # canon4.37.2 r3: a new VM image's package index can name a version the archive no longer has (MEASURED on a pristine
  # Ubuntu 24.04 VM: python3-pil 404, apt-get rc 100, the install ended with exit 1). One `apt-get update`, then once more.
  ( apt_late() { apt-get install -y -qq --no-install-recommends -o DPkg::Lock::Timeout=600 "${late[@]}" >> "$LOG.packages" 2>&1; }
    apt_late || { echo "retry after apt-get update" >> "$LOG.packages"; apt-get update -qq >> "$LOG.packages" 2>&1; apt_late; }
    echo $? > "$PKG_RC"; rm -f "$PKG_MARK" ) &
  PKG_PID=$!; PKG_T0=$(date +%s)
  printf '  %s%s%s %-30s %sin the background%s\n' "$G" "$OKM" "$N" "Packages (${late[*]})" "$D" "$N"
elif [ ${#late[@]} -gt 0 ]; then DOIT_NEXT=$(pkg_next "${late[*]}"); doit "Packages (${late[*]})" sh -c 'apt-get install -y -qq --no-install-recommends -o DPkg::Lock::Timeout=600 "$@" || { apt-get update -qq; apt-get install -y -qq --no-install-recommends -o DPkg::Lock::Timeout=600 "$@"; }' sh "${late[@]}"; unset DOIT_NEXT
fi
[ ${#missing[@]} -eq 0 ] && ok "packages" "${PKGS[*]}"
# canon4.22 goal 1: Flutter apps draw through the Indium Metal layer, which needs the host's Vulkan driver (lavapipe) and LLVM 19.
# Optional and in the background after the packages above (one dpkg lock): never gates setup, never fails the install; without
# them a Flutter app launches without Metal and `frostline up` says so. FROSTLINE_NO_METAL_LIBS=1 skips it.
METAL_PKGS=(mesa-vulkan-drivers libllvm19); mm=(); for p in "${METAL_PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || mm+=("$p"); done
if [ ${#mm[@]} -gt 0 ] && [ "${FROSTLINE_NO_METAL_LIBS:-0}" != 1 ] && [ "$PHASE" = apply ]; then
  log "RUN Metal libraries (${mm[*]}), in the background, optional"
  ( while [ -e "$PKG_MARK" ]; do sleep 2; done
    apt-get install -y -qq --no-install-recommends "${mm[@]}" >> "$LOG.metal" 2>&1 && echo ok > "$LOG.metal.rc" || echo fail > "$LOG.metal.rc" ) &
  METAL_PID=$!
  printf '  %s%s%s %-30s %sin the background (Flutter apps; optional)%s\n' "$G" "$OKM" "$N" "Metal libraries" "$D" "$N"
elif [ ${#mm[@]} -gt 0 ]; then say INFO "Metal libraries (optional)" "not installed: ${mm[*]} (Flutter apps launch without Metal)"; fi
# canon4.35 (alpha dogfood 4.34: React Native Skia blank on a fresh install, "MSL source compilation is not configured"): run-time
# Metal shader compilation needs clang-19, llvm-19, llvm-19-dev (universe), pinned to the build the labs run (the MSL compiler
# plugin is built against it; root); the current build when the archive no longer has it. Its own optional step after the Metal
# libraries: a fresh cloud image may not have universe's package lists yet (MEASURED canon4.35 r3 VM: "Unable to locate package
# clang-19" took the Metal libraries down with it when they shared one apt call), so the lists are refreshed first when needed.
# FROSTLINE_NO_SHADER_COMPILER=1 skips it.
# canon4.35 r8 (MEASURED r5 VMs: with these apt steps running during the runtime unpack, "Unpack and check" took 6m32s instead
# of about 5m and the install 693-716 s): they run AFTER the install, detached (frostline selftest warns until they land).
LLVM_PIN="1:19.1.1-1ubuntu1~24.04.2"
SHADER_PKGS=(clang-19 llvm-19 llvm-19-dev); sm=(); for p in "${SHADER_PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || sm+=("$p"); done
[ "${FROSTLINE_NO_SHADER_COMPILER:-0}" = 1 ] && sm=()
# lab 4 L4-0189 (dogfood 4.34 #5): `frostline record --video` encodes with ffmpeg; FROSTLINE_NO_FFMPEG=1 skips it.
VIDEO_PKGS=(ffmpeg); vm=(); for p in "${VIDEO_PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || vm+=("$p"); done
[ "${FROSTLINE_NO_FFMPEG:-0}" = 1 ] && vm=()
# canon4.35.1 (root: the team box's fresh 4.34 install had no gcc, so `frostline doctor` failed "no gcc"): launches use the kit's
# prebuilt DNS-SD daemon, and gcc is only the fallback build when it does not fit; build-essential installs with the packages
# above, after the install. FROSTLINE_NO_BUILD_ESSENTIAL=1 skips it.
BUILD_PKGS=(build-essential); bm=(); for p in "${BUILD_PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || bm+=("$p"); done
[ "${FROSTLINE_NO_BUILD_ESSENTIAL:-0}" = 1 ] && bm=()
optional_after_install(){   # writes and starts the detached optional-packages job (shader compiler, video encoder, C compiler)
  local job="$LOG.optional.sh"
  { printf '#!/bin/bash\n# Frostline install: optional packages after the install (shader compiler: pinned LLVM 19; video encoder)\n'
    printf 'exec >> %q 2>&1\n' "$LOG.optional"
    printf 'echo "$(date -u +%%FT%%TZ) start"\n'
    printf 'apt-cache show clang-19 >/dev/null 2>&1 && apt-cache show ffmpeg >/dev/null 2>&1 || apt-get update -qq\n'
    if [ ${#sm[@]} -gt 0 ]; then
      printf 'apt-get install -y -qq --no-install-recommends -o DPkg::Lock::Timeout=900 %s || { echo "LLVM 19 %s is not in the archive; installing the current build"; apt-get install -y -qq --no-install-recommends -o DPkg::Lock::Timeout=900 %s; } && echo "shader compiler: ok" || echo "shader compiler: FAILED (sudo apt install %s)"\n' \
        "$(for p in "${sm[@]}"; do printf '%s=%s ' "$p" "$LLVM_PIN"; done)" "$LLVM_PIN" "${sm[*]}" "${sm[*]}"
    fi
    if [ ${#vm[@]} -gt 0 ]; then
      printf 'apt-get install -y -qq --no-install-recommends -o DPkg::Lock::Timeout=900 %s && echo "video encoder: ok" || echo "video encoder: FAILED (sudo apt install %s)"\n' "${vm[*]}" "${vm[*]}"
    fi
    if [ ${#bm[@]} -gt 0 ]; then
      printf 'apt-get install -y -qq --no-install-recommends -o DPkg::Lock::Timeout=900 %s && echo "C compiler: ok" || echo "C compiler: FAILED (sudo apt install %s)"\n' "${bm[*]}" "${bm[*]}"
    fi
    printf 'echo "$(date -u +%%FT%%TZ) done"\n'; } > "$job"
  chmod 0700 "$job"
  (
    if [ -n "${install_lock:-}" ]; then exec {install_lock}>&-; fi
    exec setsid nohup bash "$job"
  ) > /dev/null 2>&1 < /dev/null &
}
if [ $(( ${#sm[@]} + ${#vm[@]} + ${#bm[@]} )) -gt 0 ] && [ "$PHASE" = apply ]; then
  printf '  %s%s%s %-30s %safter the install, in the background (run-time Metal shaders, record --video, C compiler; optional)%s\n' "$G" "$OKM" "$N" "Shader compiler, video, gcc" "$D" "$N"
elif [ $(( ${#sm[@]} + ${#vm[@]} + ${#bm[@]} )) -gt 0 ]; then say INFO "Shader compiler, video, gcc (optional)" "after the install: ${sm[*]} ${vm[*]} ${bm[*]}"; fi
if [ ${#want[@]} -gt 0 ] || ! cmp -s "$SYSCTL_FILE" <(sysctl_config); then
  doit "Kernel settings (inotify, map count, pids)" apply_sysctl_floors
fi

# ---- 4. user and lingering --------------------------------------------------------------------------------------------
if id "$SVC_USER" >/dev/null 2>&1; then ok "user" "$SVC_USER exists ($(id -u "$SVC_USER"))"
else doit "Service user $SVC_USER" useradd --system --home-dir "$STATE/home" --shell /usr/sbin/nologin "$SVC_USER"; fi
lg=$(loginctl show-user "$SVC_USER" -p Linger --value 2>/dev/null || echo no)
[ "$lg" = yes ] && ok "lingering" "$SVC_USER" || doit "Lingering for $SVC_USER (systemd --user)" loginctl enable-linger "$SVC_USER"

# ---- 5. sudo drop-in --------------------------------------------------------------------------------------------------
ADMIN="${SUDO_USER:-}"; [ "$ADMIN" = root ] && ADMIN=""
if [ "$TEAM" = 1 ]; then
  for g in frostline-users frostline-admin; do
    getent group "$g" >/dev/null 2>&1 && ok "group" "$g" || doit "Group $g" groupadd "$g"
  done
  # lab 4 L4-0228 (#438 review L2): the installing admin's own calls carry SUDO_USER=<admin>; without the group they were an
  # ordinary member (no --force, no solo session, no setup/update)
  if [ -n "$ADMIN" ]; then
    id -nG "$ADMIN" 2>/dev/null | tr ' ' '\n' | grep -qx frostline-admin && ok "admin" "$ADMIN in frostline-admin" || \
      doit "Add $ADMIN to frostline-admin and frostline-users" usermod -aG frostline-admin,frostline-users "$ADMIN"
  fi
fi
# The sudo rules (step 5) as a function (REVIEW-1430 F4): written once the new kit is unpacked (before PREFIX flips, so its
# helpers are named before anything runs them) and again right after prune, so a pruned or rolled-back kit drops out at
# once. Each write is visudo-checked and replaces the file atomically.
# A kit that predates versioned sudo rules (ruling 9: rules name the resolved kit folders, never the PREFIX link) asks sudo for
# its helpers by the literal PREFIX path, so a rollback to it must carry the rules that kit itself writes. Only blocks that
# were reviewed are used: the rules block of the target's installer is read once (no-follow from PREFIX-kits down, every
# directory and the file root-owned and not group or world writable), hashed, and handed back only when its sha256 is on
# this frozen list. Any other block, including a future kit's, gets the current rules alone.
LEGACY_SUDOERS_BLOCKS=(
  2e4bbafa1af922b1ee6249c7ffc96bdc8beac8a5de667def40a48fb738b8bafb   # alpha 4.37.10 and 4.37.14
  4c5d12ef924003110869af19b00ba75ff229a7d8ddd8c83b780e66e25816d6c1   # alpha 4.37.17, 4.37.18 (B10) and 4.37.19 (B11, 7667c8f1b1b1): the same installer
)
LEGACY_RULES_PY='
import hashlib, os, stat, sys
kits, kit_id, root_uid = sys.argv[1], sys.argv[2], int(sys.argv[3])
pins = set(sys.argv[4:])
flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
def sealed(fd, directory):
    st = os.fstat(fd)
    kind = stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)
    return kind and st.st_uid == root_uid and not st.st_mode & 0o022
try:
    fd = os.open(kits, flags | os.O_DIRECTORY)
    if not sealed(fd, True):
        sys.exit(2)
    for part in (kit_id, "install"):
        fd = os.open(part, flags | os.O_DIRECTORY, dir_fd=fd)
        if not sealed(fd, True):
            sys.exit(2)
    fd = os.open("install.sh", flags, dir_fd=fd)
    if not sealed(fd, False):
        sys.exit(2)
    with os.fdopen(fd, "rb") as handle:
        data = handle.read()
except OSError:
    sys.exit(2)
lines = data.split(b"\n")
state = 0
block = None
for index, line in enumerate(lines):
    if state == 0 and line.startswith(b"SUDOERS_APPLY_PY="):
        state = 1
    elif state == 1 and line == bytes([39]):
        state = 2
    elif state == 2 and line == b"{":
        start, state = index, 3
    elif state == 3 and line == b"} > \"$SUDOERS_TMP\"":
        block = b"\n".join(lines[start:index]) + b"\n}\n"
        break
if block is None:
    sys.exit(2)
if hashlib.sha256(block).hexdigest() in pins:
    sys.stdout.buffer.write(block)
    sys.exit(0)
sys.exit(3 if b"KIT_SWITCH_PY" in data else 4)
'

write_sudoers() {
  mapfile -t kit_roots < <(python3 -I -c "$KIT_SWITCH_PY" roots "$PREFIX" "$KITS" "$ROOT_UID" $([ "$PHASE" = apply ] || printf '%s' "$KIT_ID"))
  if [ ${#kit_roots[@]} -eq 0 ]; then bad "sudoers" "no checked kit directory to name in the sudo rules"; [ "$PHASE" = apply ] && exit 1; return 0; fi
SUDOERS=/etc/sudoers.d/frostline
# lab 4 L4-0240 (review #3 R6): the draft goes into a fresh mktemp file (not a predictable /tmp name a local user could create first).
# review 20 (root's tenth read): in the apply phase the candidate is a hidden SIBLING of the destination, so the replace is one
# rename on the same filesystem - never a cross-filesystem move, never a window with no file or a half-written file. A
# dot-named file in /etc/sudoers.d is ignored by sudo, so even a candidate that is mid-write is never read as policy. A
# plan/check run writes its draft in /tmp and never touches /etc/sudoers.d.
if [ "$PHASE" = apply ]; then
  SUDOERS_TMP=$(mktemp "$(dirname "$SUDOERS")/.frostline-sudoers.XXXXXXXX") || { echo "install.sh: cannot create a temporary file" >&2; exit 1; }
else
  SUDOERS_TMP=$(mktemp /tmp/frostline-sudoers.XXXXXXXX) || { echo "install.sh: cannot create a temporary file" >&2; exit 1; }
fi
legacy_rc=0
legacy_block=$(python3 -I -c "$LEGACY_RULES_PY" "$KITS" "$KIT_ID" "$ROOT_UID" "${LEGACY_SUDOERS_BLOCKS[@]}" 2>/dev/null) || legacy_rc=$?
[ "$legacy_rc" = 4 ] && warn "sudo rules" "$KIT_ID predates versioned rules and its rules are not pinned: run that kit's own installer after the switch"
[ "$legacy_rc" = 2 ] && [ "$PHASE" = apply ] && warn "sudo rules" "the rules block of ${KIT_ID}'s installer could not be read (not found, or not sealed): the current rules apply"
[ "$legacy_rc" = 0 ] || legacy_block=""
# Keep an EXIT trap that is already set (the team-update abort): run ours first, then it.
exit_trap=$(trap -p EXIT); set -- ""; [ -z "$exit_trap" ] || eval "set -- $exit_trap"; saved_exit=${3:-}
trap 'rc=$?; rm -f "$SUDOERS_TMP"; (exit "$rc"); '"$saved_exit" EXIT   # the abort gets the exit status, not rm's
# review 20: fsync the validated candidate, then rename it into place; the parent directory is fsynced too so the rename is
# durable. A cross-filesystem move would copy-then-unlink and expose a window with no file or a half-written one.
SUDOERS_APPLY_PY='
import os, sys
tmp, dst = sys.argv[1:3]
fd = os.open(tmp, os.O_RDONLY)
try:
    os.fsync(fd)
finally:
    os.close(fd)
os.replace(tmp, dst)
dfd = os.open(os.path.dirname(dst), os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(dfd)
finally:
    os.close(dfd)
'
# SUDOERS_DRAFT_BEGIN
{
  printf '%s\n' "# Frostline (install.sh). The service user's PID-scoped teardown and diagnostics helpers:"
  # review 19/20 (root's ninth and tenth reads): the service account's helper line names the verbs it actually uses. The
  # wildcard `frostline_mount.py *` also covered `forward-guard --uninstall-units`, so the teardown was reachable through
  # the service account's sudo even though the helper refused it; the teardown now lives in an installer-only script
  # (frostline_guard_uninstall.py) and this line cannot name it. `forward-guard --check` is the doctor's inspection.
  # `tmpfs` is the launcher's private prefix mount (runner/run.sh); dropping it silently sends an eligible launch to disk.
  svc_rule="/usr/bin/python3 -B $PREFIX/stack/tools/killrun.py *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py mount *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py umount *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py tmpfs *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py image-install *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py image-mount *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py image-umount *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py image-remove *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py forward-guard --check, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py net-lock *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_nsguard.py *, /usr/bin/python3 -B $PREFIX/stack/tools/stallsnap.py *, /usr/bin/bash $PREFIX/stack/tools/sigtrace.sh *"
  # root ruling 9, REVIEW-1430 F2/F5: helpers run from the kit their caller resolved, so the rule above (written for PREFIX)
  # is rendered once per checked kit directory: the resolved kit folders under PREFIX-kits (root-owned, never links), never
  # the PREFIX link itself; an unversioned PREFIX (before its adoption) names itself. Literal paths, rendered by
  # KIT_SWITCH_PY (no shell word splitting, globbing or pattern replacement).
  render(){ python3 -I -c "$KIT_SWITCH_PY" rules "$PREFIX" "$1" "${kit_roots[@]}"; }
  svc_rule=$(render "$svc_rule") || { echo "install.sh: the sudo rules could not be rendered" >&2; exit 1; }
  printf '%s\n' "$SVC_USER ALL=(root) NOPASSWD: $svc_rule"
  # Preserve UI-test overrides and app-child switches across sudo, plus device selection and
  # documented per-call tuning. Keep paths, programs and machine policy out of env_keep.
  cat <<EOF
# The frostline command keeps these when it hands a command to the service user:
Defaults>$SVC_USER env_keep += "FROSTLINE_OUTPUT FROSTLINE_CALLER NO_COLOR COLUMNS"
Defaults>$SVC_USER env_keep += "FROSTLINE_UITEST_* FROSTLINE_UITARGET_* FROSTLINE_CHILD_ENV_*"
Defaults>$SVC_USER env_keep += "FROSTLINE_DEVICE FROSTLINE_DEVICE_SLOTS FROSTLINE_EXEC_SLOTS"
Defaults>$SVC_USER env_keep += "FROSTLINE_BOOTSTRAP_EVIDENCE_DIR"
Defaults>$SVC_USER env_keep += "FROSTLINE_RESERVE_ON_8"
Defaults>$SVC_USER env_keep += "FROSTLINE_SW_RASTER_WAIT"
Defaults>$SVC_USER env_keep += "FROSTLINE_APP_DATA_PERIOD FROSTLINE_DYLD_CACHE FROSTLINE_XCT_DYLD_CACHE FROSTLINE_XCT_DERIVED"
Defaults>$SVC_USER env_keep += "FROSTLINE_EXEC_TIMEOUT FROSTLINE_FRAMELOGS FROSTLINE_NO_PROGRESS FROSTLINE_READY_ALERT_S FROSTLINE_TREE_WAIT FROSTLINE_FLOW_AX_TREE"
Defaults>$SVC_USER env_keep += "FROSTLINE_GLASS_NATIVE FROSTLINE_GLASS_GAUSS_ORIGINAL FROSTLINE_HOST_HOME FROSTLINE_INTERFACE_COORDS"
Defaults>$SVC_USER env_keep += "FROSTLINE_IOHID_INJECTOR FROSTLINE_OCR_FETCH FROSTLINE_PREWARM_KBD FROSTLINE_PLAN_NATIVE FROSTLINE_TAP_SHADOW"
Defaults>$SVC_USER env_keep += "FROSTLINE_MONITOR_MIN_PERIOD_S"
Defaults>$SVC_USER env_keep += "FROSTLINE_CTRL_SOCKET"
Defaults>$SVC_USER env_keep += "FROSTLINE_ADAPTIVE_RATE"
Defaults>$SVC_USER env_keep += "FROSTLINE_STAGES"
EOF
  # Forward setup enters the privileged supervisor directly so sudo still knows the member's uid (one entry per kit).
  forward_rule="/usr/bin/python3 -I -B $PREFIX/stack/tools/frostline_mount.py forward-run *"
  forward_rule=$(render "$forward_rule") || exit 1
  bin_rule=$(render "$PREFIX/bin/frostline") || exit 1   # the CLI, per kit (the wrapper resolves PREFIX once)
  # review 13 I1: on a team box a forward must come from the member's own account (request() refuses the service uid
  # there, and device code runs as the service user), so the service user gets no root forward-run at all; the
  # %frostline-users line below is the way in. Single-user boxes keep it: the box has no member to name the caller.
  if [ "$TEAM" != 1 ]; then
    printf '%s\n' "$SVC_USER ALL=(root) NOPASSWD: $forward_rule"
  fi
  if [ "$ADMIN_RULE" = 1 ] && [ -n "$ADMIN" ]; then
    printf '%s\n' "# The admin who installed Frostline runs it without a password (only this command, only as $SVC_USER):"
    printf '%s\n' "$ADMIN ALL=($SVC_USER) NOPASSWD: $bin_rule"
    printf '%s\n' "$ADMIN ALL=(root) NOPASSWD: $forward_rule"
  fi
  if [ "$TEAM" = 1 ]; then   # lab 4 L4-0226: everyone in frostline-users runs it (as themselves to the CLI: sudo names them)
    printf '%s\n' "# Team box: members of frostline-users run frostline (only this command, only as $SVC_USER):"
    printf '%s\n' "%frostline-users ALL=($SVC_USER) NOPASSWD: $bin_rule"
    printf '%s\n' "%frostline-users ALL=(root) NOPASSWD: $forward_rule"
  fi
} > "$SUDOERS_TMP"
# SUDOERS_DRAFT_END
# A pinned pre-versioned-rules kit being activated (a rollback to B10): its own reviewed block is ADDED to the rules above, which
# keep naming every kit in use, so a device still running on the kit rolled back from keeps its sudo and a failed switch leaves
# the current rules intact. The next install of a versioned kit rewrites the file without it.
if [ -n "$legacy_block" ]; then ( eval "$legacy_block" ) >> "$SUDOERS_TMP"; fi
if [ -e "$SUDOERS" ] && cmp -s "$SUDOERS" "$SUDOERS_TMP"; then ok "sudoers" "$SUDOERS"; rm -f "$SUDOERS_TMP"
else doit "Sudo rules${ADMIN:+ (incl. $ADMIN runs frostline)}" sh -c 'chmod 0440 "$1" && visudo -c -f "$1" >/dev/null && python3 -I -c "$2" "$1" "$3"' _ "$SUDOERS_TMP" "$SUDOERS_APPLY_PY" "$SUDOERS"; fi
rm -f "$SUDOERS_TMP"   # L4-0240: a plan run (or a refused draft) leaves no file behind
[ -z "$legacy_block" ] || ok "sudo rules" "also the pinned rules block of ${KIT_ID}'s installer (it predates versioned rules)"
if [ -n "$saved_exit" ]; then trap -- "$saved_exit" EXIT; else trap - EXIT; fi
}

# ---- 6. files ---------------------------------------------------------------------------------------------------------
# The box service is held for the whole switch by a root-owned lock, then stopped, socket included. Both units carry
# ConditionPathExists=!/etc/frostline/core-switch.lock and frostline-core refuses to serve while it exists, so no start, by a
# connection, a dependency or by hand, runs against a half-replaced kit, whether it was running or not. (Runtime masks do
# not hold: units in /etc/systemd/system take precedence over masks in /run.) The units step below removes the lock only
# after the new units are written. A failed install leaves the lock, so the core stays down, across reboots too, until the
# next install (fail closed). Its directories are
# made first, root's, so they exist before any device of the new kit can start: /etc/frostline (the caller policy) and
# /run/frostline (the socket; nsguard masks it in every guarded tree, and masks only what exists), recreated at each
# boot by tmpfiles before any user manager runs.
CORE_HOLD_SH='set -e
install -d -o root -g root -m 0755 /etc/frostline
printf "%s\n" "d /run/frostline 0755 root root -" > /etc/tmpfiles.d/frostline.conf
systemd-tmpfiles --create /etc/tmpfiles.d/frostline.conf
install -o root -g root -m 0644 /dev/null /etc/frostline/core-switch.lock
if [ -e /etc/systemd/system/frostline-core.socket ] || [ -e /etc/systemd/system/frostline-core.service ]; then
  systemctl stop frostline-core.socket frostline-core.service
fi'
doit "Hold the Frostline core for the switch" sh -c "$CORE_HOLD_SH"
if [ "$UPGRADE" = 1 ]; then   # canon4.23: the old kit's background jobs (and, on an unversioned kit, its devices)
  SVC_UID=$(id -u "$SVC_USER")
  # canon4.34: the background shared-cache job setup starts runs outside that manager and outlived it: after an update it kept the
  # background lock (reorder passes, ~30 min), so the new kit's cache never built and every launch ran uncached beside its launches
  # (MEASURED fresh VM, 65-75 s per app). Stop it by the PID in its own holder file, after checking that PID is that job.
  # canon4.35.2 (review): the holder file is the service user's, so root reads it without following a link and signals a pidfd
  # opened BEFORE the identity check (that job, that user), never a bare PID that could be reused after the check.
  BGH="$STATE/frostline-agent/bgcache.holder"
  if [ -e "$BGH" ] || [ -L "$BGH" ]; then
    # A recovering update keeps the worker for the staged kit. Retrying that kit also keeps its existing worker.
    keep_cache_kit=''
    if [ -n "$recover_prev" ]; then
      keep_cache_kit=${FROSTLINE_RECOVERY_CANDIDATE:?}
    elif [ "$team_update" = 1 ]; then
      keep_cache_kit="$KITS/$KIT_ID"
    fi
    doit "Reconcile the background shared-cache job" python3 -I -c "$STOP_BG_PY" "$BGH" "$SVC_USER" "$keep_cache_kit"
  fi
  keep_cache_kit=''
  if [ -n "$recover_prev" ]; then keep_cache_kit=${FROSTLINE_RECOVERY_CANDIDATE:?}; elif [ "$team_update" = 1 ]; then keep_cache_kit="$KITS/$KIT_ID"; fi
  doit "Stop the old kit shared-cache warm-up" stop_old_cache_session "$STATE/frostline-agent" "$SVC_USER" "$keep_cache_kit"
  if [ -f /etc/systemd/system/frostline-readahead.service ]; then
    doit "Stop runtime page prefetch" systemctl stop frostline-readahead.service
  fi
  doit "Clear the previous kit's boot replay selection" sudo -u "$SVC_USER" rm -f -- "$STATE/protected/readahead/.gen-last.json"
  # root ruling 9: running devices are not stopped; they keep their kit. Only an unversioned kit's devices are, once.
  if [ "$LEGACY" = 1 ]; then
    doit "Stop the running Frostline (once: unversioned kit)" systemctl stop "user@$SVC_UID.service"
    doit "Old kit to $KITS/$OLD_ID" python3 -I -c "$KIT_SWITCH_PY" adopt "$PREFIX" "$KITS" "$OLD_ID" "$ROOT_UID"
    doit "Start the service user's manager" systemctl start "user@$SVC_UID.service"
  fi
fi
# REVIEW-1663 B2: the Go core's state store holds device and run owners; a kit from before it reads devices/NAME/owner.json and
# runs/ID/owner.json. When the kit being replaced has the store and the kit being activated does not (a rollback, or the recovery
# of a failed update), the replaced kit's core first writes the owners out as those files and clears its rows and import marker
# (`frostline-core owners export`, one transaction), so the next start of a kit with the store imports whatever the files hold by
# then (the old kit's own claims win). The core is stopped by the switch lock above. It runs as the service user, the owner of the
# store directory and of every tree it writes into: as root it would leave root-owned WAL files in the service's 0700 store
# folder and could be walked through a link a device planted in its own tree. A failure stops the install before the switch.
owners_for_old_kit(){ # OLD_KIT_DIR NEW_KIT_DIR
  [ -x "$1/libexec/frostline-core" ] && grep -q '"_owner"' "$1/stack/tools/verbs.json" 2>/dev/null || return 0
  ! grep -q '"_owner"' "$2/stack/tools/verbs.json" 2>/dev/null || return 0
  doit "Owners to owner.json for $(basename -- "$2")" sudo -u "$SVC_USER" "$1/libexec/frostline-core" owners export --state "$STATE"
}
previous_active='' previous_rollback='-'
if [ "$PHASE" != apply ]; then
  write_sudoers   # a plan: the rules this install would write
elif [ "$RESUME" = 0 ]; then
  if [ -L "$PREFIX" ] || [ ! -e "$PREFIX" ]; then   # versioned: unpack beside the active kit, then flip PREFIX
    stage_kit
    write_sudoers   # the new kit is named before PREFIX points at it
    activate_prev=()
    if [ -n "$recover_prev" ]; then
      activate_prev+=("$recover_prev")
    elif [ "$team_update" = 1 ] && [ -L "$PREFIX" ]; then
      previous_active=$(readlink -f -- "$PREFIX") || exit 1
      previous_rollback=$(python3 -I -c "$KIT_SWITCH_PY" prev-id "$KITS" "$ROOT_UID") || exit 1
      doit "Journal the team update" python3 -I -c "$KIT_SWITCH_PY" pending "$KITS" "$ROOT_UID" write \
        "$KIT_ID" "${previous_active##*/}" "$previous_rollback" "$STATE" "$SVC_USER" "$ADMIN_RULE" "$LABVAL"
      trap 'abort_team_update $?' EXIT
      trap 'abort_team_update 130' INT
      trap 'abort_team_update 143' TERM
      trap 'abort_team_update 129' HUP
    fi
    if [ -L "$PREFIX" ]; then owners_for_old_kit "$(readlink -f -- "$PREFIX")" "$KITS/$KIT_ID"; fi
    doit "Active kit: $PREFIX -> $KITS/$KIT_ID" python3 -I -c "$KIT_SWITCH_PY" activate "$PREFIX" "$KITS" "$KIT_ID" "$ROOT_UID" "${activate_prev[@]}"
    # REVIEW-1430 F3: the long-running guard monitor runs a root helper by PREFIX; restart it on the new kit
    doit "Guard monitor on the new kit" sh -c "systemctl try-restart frostline-forward-guard-monitor.service || true"
  else bad "prefix" "$PREFIX is still a directory: the switch to versioned kits did not happen"; exit 1; fi
else
  write_sudoers   # a resume: the same kit, the rules as they should be now
  if [ -n "$recover_prev" ]; then
    if [ -L "$PREFIX" ]; then owners_for_old_kit "$(readlink -f -- "$PREFIX")" "$KITS/$KIT_ID"; fi
    doit "Restore the rollback target" python3 -I -c "$KIT_SWITCH_PY" activate "$PREFIX" "$KITS" "$KIT_ID" "$ROOT_UID" "$recover_prev"
  fi
fi
doit "State in $STATE" sh -c "install -d -o root -g root -m 0755 /etc/frostline && printf '%s\n' '$STATE' > /etc/frostline/state && printf '%s\n' '$PREFIX' > /etc/frostline/home && printf '%s\n' '$SVC_USER' > /etc/frostline/user && printf '%s\n' '$WRAP' > /etc/frostline/wrapper && chmod 0644 /etc/frostline/state /etc/frostline/home /etc/frostline/user /etc/frostline/wrapper"
doit "State folders in $STATE" state_dirs "$STATE" "$STATE/home" "$STATE/cache" "$STATE/apps" "$STATE/logs" "$STATE/core-io"
# lab 4 L4-0243 (review #4 F2): the image store, made by root (root-owned 0755 from the start; mkdir never follows a link and
# an existing entry is left alone: frostline_mount.py checks it on a descriptor before every use)
doit "The image store in $STATE/images" sh -c "mkdir -m 0755 '$STATE/images' 2>/dev/null || true"
WRAPPER="#!/bin/sh
# frostline (install.sh): resolve the active kit before starting its pinned Go front.
$WRAP_MARK
K=\$(readlink -f $PREFIX) || exit 1
if [ -x \"\$K/libexec/frostline-client/frostline-linux-arm64\" ]; then exec \"\$K/libexec/frostline-client/frostline-linux-arm64\" \"\$@\"; fi
export FROSTLINE_HOME=\$K FROSTLINE_STATE=$STATE FROSTLINE_WRAPPER=$WRAP
if [ \"\$(id -un)\" = $SVC_USER ]; then exec \$K/bin/frostline \"\$@\"; fi
if [ \"\${1:-}\" = update ] && [ -f /usr/local/lib/frostline/frostline_update.py ]; then exec python3 -B /usr/local/lib/frostline/frostline_update.py \"\$@\"; fi
exec python3 -B \$K/stack/tools/frostline_client.py \"\$@\"
"
# REVIEW-1430 r2: written without any shell quoting of its text (printf of a variable to a new temp file), checked (sh -n, the
# marker, the exact text), then renamed over WRAP; any failure fails the install
write_wrapper(){
  local t; t=$(mktemp "$WRAP.tmp.XXXXXX") || return 1
  if printf '%s' "$WRAPPER" > "$t" && chmod 0755 "$t" && sh -n "$t" && ours "$t" && [ "$(cat -- "$t"; printf x)" = "${WRAPPER}x" ] \
     && mv -f -- "$t" "$WRAP"; then return 0; fi
  rm -f -- "$t"; echo "install.sh: could not write $WRAP" >&2; return 1
}
doit "The frostline command" write_wrapper
# canon4.34: `frostline update` (run as the admin) lives outside the kit, so it works from whichever kit is active after a rollback
if [ "$PHASE" = preflight ] || [ -f "$PREFIX/stack/tools/frostline_commands/defaults.py" ]; then
  doit "The frostline update defaults" sh -c "install -d -m 0755 /usr/local/lib/frostline/frostline_commands &&
    install -m 0644 '$PREFIX/stack/tools/frostline_commands/__init__.py' '$PREFIX/stack/tools/frostline_commands/defaults.py' /usr/local/lib/frostline/frostline_commands"
fi
if [ "$PHASE" = preflight ] || [ -f "$PREFIX/stack/tools/frostline_update.py" ]; then
  doit "The frostline update command" sh -c "install -d -m 0755 /usr/local/lib/frostline && install -m 0644 '$PREFIX/stack/tools/frostline_update.py' /usr/local/lib/frostline/frostline_update.py"
fi

# ---- 7. systemd housekeeping -----------------------------------------------------------------------------------------
if [ "$PHASE" = preflight ] || [ -f "$PREFIX/install/systemd/frostline-gc.timer" ]; then
  doit "Daily cleanup timer" sh -c "cp '$PREFIX/install/systemd/frostline-gc.service' '$PREFIX/install/systemd/frostline-gc.timer' /etc/systemd/system/ && systemctl daemon-reload && systemctl enable --now frostline-gc.timer"
else warn "systemd" "the kit has no install/systemd units: daily cleanup skipped"; fi
# ---- 7b. the box service (frostline-core) ----------------------------------------------------------------------------
# The caller policy as data, from the same variables as the sudoers rules above: the admin who runs frostline (unless
# --no-admin-rule), the users group on a team box, the service user. frostline-core admits peers on
# /run/frostline/core.sock by their kernel credentials against it (design §3). Root-owned, 0644, replaced atomically.
CALLERS=/etc/frostline/callers.json
CALLERS_SH='set -e
admin=null; users=null
if [ "$2" = 1 ] && [ -n "$3" ]; then admin=$(id -u "$3"); fi
if [ "$4" = 1 ]; then users=$(getent group frostline-users | cut -d: -f3); fi
tmp=$(mktemp "$(dirname "$1")/.callers.XXXXXXXX")
printf "{\"admin_uid\":%s,\"users_gid\":%s,\"svc_uid\":%s}\n" "$admin" "$users" "$(id -u "$5")" > "$tmp"
chmod 0644 "$tmp" && mv -f "$tmp" "$1"'
# The units are filled in with the service user and prefix. A restart drains frostline-core (5 s) while systemd keeps the
# socket, so callers wait instead of being refused; devices run in the service user's own manager and are not touched.
CORE_UNITS_SH='set -e
u=$(id -u "$1")
kit=$(readlink -f -- "$2")
for f in frostline-core.socket frostline-core.service; do
  sed -e "s|@SVC_USER@|$1|g" -e "s|@SVC_UID@|$u|g" -e "s|@PREFIX@|$kit|g" "$kit/install/systemd/$f" > "/etc/systemd/system/$f"
done
# A member serve unit points into this kit (its pinned client builds and its catalog): refresh it, then restart the running
# instances after the core below, so a kit switch never leaves the old serve binary answering with the old pins.
serve_unit=frostline-serve@.service
if [ -f "$kit/install/systemd/$serve_unit" ]; then
  sed -e "s|@PREFIX@|$kit|g" "$kit/install/systemd/$serve_unit" > "/etc/systemd/system/$serve_unit"
fi
systemctl daemon-reload
rm -f /etc/frostline/core-switch.lock
systemctl enable frostline-core.socket frostline-core.service
systemctl start frostline-core.socket
systemctl restart frostline-core.service
for unit in $(systemctl list-units "frostline-serve@*.service" --state=active --plain --no-legend | cut -d" " -f1); do
  systemctl restart "$unit"
done'
if [ "$PHASE" = preflight ] || [ -f "$PREFIX/install/systemd/frostline-core.service" ]; then
  doit "Caller policy ($CALLERS)" sh -c "$CALLERS_SH" _ "$CALLERS" "$ADMIN_RULE" "$ADMIN" "$TEAM" "$SVC_USER"
  doit "Frostline core service (/run/frostline/core.sock)" sh -c "$CORE_UNITS_SH" _ "$SVC_USER" "$PREFIX"
else
  doit "Release the Frostline core switch lock" rm -f /etc/frostline/core-switch.lock
  warn "systemd" "the kit has no frostline-core units: the box service is not installed"
fi
# canon4.26: a runtime image (setup --import-image) is mounted again at boot by the kit's mount helper (root, loop, ro)
if [ "$PHASE" = preflight ] || grep -q "image-boot" "$PREFIX/stack/tools/frostline_mount.py" 2>/dev/null; then
  IMG_UNIT="[Unit]
Description=Frostline: mount the runtime image read-only
After=local-fs.target
RequiresMountsFor=$STATE

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py image-boot

[Install]
WantedBy=multi-user.target
"
  doit "Runtime image mount at boot" sh -c "printf '%s' '$IMG_UNIT' > /etc/systemd/system/frostline-image.service && systemctl daemon-reload && systemctl enable frostline-image.service"
fi
# Replay a current local launch profile after mounting the runtime. The service yields to foreground devices.
if [ "$PHASE" = preflight ] || grep -q "boot-replay" "$PREFIX/stack/tools/readahead.py" 2>/dev/null; then
  READAHEAD_UNIT="[Unit]
Description=Frostline: prefetch recorded runtime pages
Requires=frostline-image.service
After=frostline-image.service
ConditionPathExists=$STATE/protected/dyld/kit-generations.json

[Service]
Type=simple
User=$SVC_USER
Nice=19
IOSchedulingClass=idle
IOWeight=10
CPUQuota=100%
RuntimeMaxSec=90
TimeoutStopSec=2
MemoryMax=4G
NoNewPrivileges=yes
Environment=FROSTLINE_READAHEAD_QD=8 FROSTLINE_READAHEAD_CHUNK_KB=1024 FROSTLINE_READAHEAD_BUDGET=3221225472
ExecStart=/usr/bin/python3 -I -B $PREFIX/stack/tools/readahead.py boot-replay $STATE $PREFIX

[Install]
WantedBy=multi-user.target
"
  doit "Runtime page prefetch at boot" sh -c "printf '%s' '$READAHEAD_UNIT' > /etc/systemd/system/frostline-readahead.service && systemctl daemon-reload && systemctl enable frostline-readahead.service"
elif [ -f /etc/systemd/system/frostline-readahead.service ]; then
  doit "Disable runtime page prefetch" systemctl disable frostline-readahead.service
fi
# review 13 (lab 5 r23) T2: the device address range is guarded from boot, before any device's first forward and again
# after any nftables reload. An admin who reloads nftables (or restarts the nftables service) drops live forwards' rules:
# their supervisors end those forwards visibly within CHECK_S (5 s). Nothing else listens on the range, so the guard only
# ever refuses a listener that does not carry the supervisor's mark.
# review 16 (lab 5 r24): the monitor service re-asserts the guard from nftables' own netlink events (an admin's flush, a
# docker/ufw/firewalld reload) within milliseconds; the timer (15 s, accuracy 1 s) is the backstop; and every unit carries
# ConditionPathExists on the helper, so a removed kit cannot leave an enabled unit calling a missing file.
if [ "$PHASE" = preflight ] || grep -q "forward-guard" "$PREFIX/stack/tools/frostline_mount.py" 2>/dev/null; then
  GUARD_UNIT="[Unit]
Description=Frostline: guard the device address range for forwards
After=local-fs.target
Before=systemd-user-sessions.service
Wants=nftables.service
After=nftables.service
PartOf=nftables.service
ConditionPathExists=/usr/sbin/nft
ConditionPathExists=$PREFIX/stack/tools/frostline_mount.py

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/python3 -I -B $PREFIX/stack/tools/frostline_mount.py forward-guard

[Install]
WantedBy=multi-user.target
"
  GUARD_MONITOR="[Unit]
Description=Frostline: re-assert the device address guard when the ruleset changes (nftables events)
After=local-fs.target
Before=systemd-user-sessions.service
Wants=nftables.service
After=nftables.service
PartOf=nftables.service
ConditionPathExists=/usr/sbin/nft
ConditionPathExists=$PREFIX/stack/tools/frostline_mount.py

[Service]
Type=simple
ExecStart=/usr/bin/python3 -I -B $PREFIX/stack/tools/frostline_mount.py guard-monitor
Restart=always
RestartSec=1
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
"
  # review 15 N1, tightened by review 16: the unit follows nftables.service on a restart (PartOf=) and the timer is the
  # backstop for the paths no event reaches (for example nft absent so long that the monitor cannot run): 15 s, accuracy 1 s.
  GUARD_REFRESH="[Unit]
Description=Frostline: re-assert the device address guard (the timer backstop run)
ConditionPathExists=/usr/sbin/nft
ConditionPathExists=$PREFIX/stack/tools/frostline_mount.py

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I -B $PREFIX/stack/tools/frostline_mount.py forward-guard
"
  GUARD_TIMER="[Unit]
Description=Frostline: re-assert the device address guard every 15 seconds (backstop)

[Timer]
Unit=frostline-forward-guard-refresh.service
OnBootSec=15s
OnUnitActiveSec=15s
AccuracySec=1s

[Install]
WantedBy=timers.target
"
  doit "Device address guard at boot, its ruleset monitor, and the backstop timer" sh -c "printf '%s' '$GUARD_UNIT' > /etc/systemd/system/frostline-forward-guard.service && printf '%s' '$GUARD_MONITOR' > /etc/systemd/system/frostline-forward-guard-monitor.service && printf '%s' '$GUARD_REFRESH' > /etc/systemd/system/frostline-forward-guard-refresh.service && printf '%s' '$GUARD_TIMER' > /etc/systemd/system/frostline-forward-guard.timer && systemctl daemon-reload && systemctl enable --now frostline-forward-guard.service frostline-forward-guard-monitor.service frostline-forward-guard.timer && systemctl start frostline-forward-guard-refresh.service"
fi

# The updater that calls this installer can come from an older kit.
warm_team_update() {
  if [ "$team_update" != 1 ]; then return 0; fi
  printf '  Warming the shared cache for this team update%s ...\n' "${TEAM_WARM_TIMEOUT:+ (up to $TEAM_WARM_TIMEOUT s)}"
  local receipt="$FROSTLINE_TEAM_UPDATE_JOB/warm.json" status
  local -a budget=()
  [ -z "$TEAM_WARM_TIMEOUT" ] || budget=(--timeout "$TEAM_WARM_TIMEOUT")
  if [ -n "$previous_active" ]; then
    doit "Journal the cache wait" python3 -I -c "$KIT_SWITCH_PY" pending "$KITS" "$ROOT_UID" warming
  fi
  sudo -n -u "$SVC_USER" -H env -u SUDO_USER FROSTLINE_WARM_PROGRESS=1 "$WRAP" \
    _warm-wait --since "$setup_since" "${budget[@]}" --json {install_lock}>&- > "$receipt" &
  warm_pid=$!
  wait "$warm_pid"; status=$?
  warm_pid=
  if [ "$status" = 0 ]; then
    if [ -n "$previous_active" ]; then
      doit "Complete the team update journal" python3 -I -c "$KIT_SWITCH_PY" pending "$KITS" "$ROOT_UID" clear
      trap - EXIT INT TERM HUP
    fi
    printf 'frostline-update-warm %s\n' "$(< "$receipt")"
    return 0
  fi
  python3 -c '
import json, sys
try:
    row = json.load(sys.stdin)
except ValueError:
    row = {}
print(row.get("message") or row.get("skipped") or row.get("state") or "No cache warm-up result was returned.", file=sys.stderr)
' < "$receipt"
  return 1
}

# ---- 8. runtime: setup prints its own progress (one line per stage) ----------------------------------------------------
if [ "$RUN_SETUP" = 1 ] && [ "$PHASE" = apply ]; then
  # A shared stable view outlives its devices, and the mount helper never lets a launch replace a view others may use: an update
  # whose view differs under the same key would have its first launch refused while the old one holds the path. Release the
  # ones no launch uses (best effort: the tool always exits 0; a launch that still finds the path held keeps its private view).
  # Never fatal: a rollback runs this with the OLDER kit's tool (PREFIX already points at the target), which does not know the flag
  # (or stable roots at all), and the release is best effort in any case.
  doit "Release unused shared stable views" sh -c 'sudo -u "$1" -H env -u SUDO_USER python3 -B "$2" --release-stable || true' _ "$SVC_USER" "$PREFIX/stack/tools/frostline_views.py"
  echo
  log "RUN frostline setup"
  setup_since=$(date +%s)
  if [ -n "$IMAGE" ]; then   # canon4.26: root reads the image; setup hands it to the mount helper, which checks the kit pin
    sud=(sudo -u "$SVC_USER" -H env FROSTLINE_OUTPUT=human "$WRAP" setup --cache-dir "$STATE/cache" --import-image - --min-free-gb 1)
    [ "$PREWARM" = 1 ] || sud+=(--no-prewarm); [ "$VERBOSE" = 1 ] && sud+=(-v)
    if [ "$IMAGE" = - ]; then setup_ok(){ "${sud[@]}" <&3; }; else setup_ok(){ "${sud[@]}" < "$IMAGE"; }; fi   # - : streamed in (CI)
  else
    setup_ok(){ sudo -u "$SVC_USER" -H env FROSTLINE_OUTPUT=human ${FROSTLINE_SETUP_CACHE:+FROSTLINE_SETUP_CACHE=$FROSTLINE_SETUP_CACHE} "$WRAP" setup --cache-dir "$STATE/cache" --min-free-gb $SETUP_KEEP_FREE_GB $([ "$PREWARM" = 1 ] || echo --no-prewarm) $([ "$VERBOSE" = 1 ] && echo -v); }
  fi
  if ! setup_ok; then
    [ -n "$PKG_PID" ] && wait "$PKG_PID"
    printf '\n  %sNext:%s fix the problem above, then: sudo %s   (it resumes)\n' "$D" "$N" "$0"; exit 1
  fi
  if [ -n "$PKG_PID" ]; then wait "$PKG_PID"; prc=$(cat "$PKG_RC" 2>/dev/null || echo 1); cat "$LOG.packages" >> "$LOG" 2>/dev/null; rm -f "$LOG.packages" "$PKG_MARK"
    [ "$prc" = 0 ] || { printf '  %s%s%s Packages (%s) failed (apt-get rc %s)\n    %sLog:%s %s\n    %sNext:%s %s\n' "$R" "$BADM" "$N" "${late[*]}" "$prc" "$D" "$N" "$LOG" "$D" "$N" "$(pkg_next "${late[*]}")"; exit 1; }; fi
  if [ -n "${METAL_PID:-}" ]; then wait "$METAL_PID"; cat "$LOG.metal" >> "$LOG" 2>/dev/null; rm -f "$LOG.metal"   # canon4.22 (optional)
    [ "$(cat "$LOG.metal.rc" 2>/dev/null)" = ok ] && ok "Metal libraries" "${mm[*]}" || warn "Metal libraries" "not installed (Flutter apps launch without Metal): sudo apt install ${mm[*]}"; rm -f "$LOG.metal.rc"; fi
  # Setup writes the active kit pin to STATE/machine.json and prepares STATE/derived. The shared-cache worker launches
  # Settings through that same state, so a staged kit cannot warm against the previous kit's launch inputs.
  if ! warm_team_update; then
    trap - EXIT
    if restore_previous_kit; then
      printf 'update not applied: cache warm failed\n' >&2
      exit 4   # frostline_update.py maps this to the same error for JSON callers
    fi
    exit 1
  fi
  doit "Self-test" sudo -u "$SVC_USER" -H "$WRAP" selftest --json
  if [ $(( ${#sm[@]} + ${#vm[@]} + ${#bm[@]} )) -gt 0 ]; then optional_after_install   # canon4.35 r8: detached, after everything above
    printf '  %s%s%s %-30s %sstarted (%s); log: %s%s\n' "$G" "$OKM" "$N" "Shader compiler, video, gcc" "$D" "${sm[*]} ${vm[*]} ${bm[*]}" "$LOG.optional" "$N"; fi
elif [ "$RUN_SETUP" = 1 ]; then would "runtime" "frostline setup (Apple iOS 26.5, about 12 min) + selftest"
else
  say INFO "runtime" "skipped (--no-setup); later: frostline setup"
  if [ "$PHASE" = apply ] && [ -f "$STATE/machine.json" ] && [ -f "$PREFIX/stack/tools/frostline_setup.py" ]; then
    doit "Base-layer custody" sudo -u "$SVC_USER" -H env FROSTLINE_HOME="$(readlink -f "$PREFIX")" FROSTLINE_STATE="$STATE" /usr/bin/nice -n 19 /usr/bin/python3 -B "$(readlink -f "$PREFIX")/stack/tools/frostline_setup.py" --refresh-custody --json
  fi
fi

# lab 5 r34 (root's ruling on #1183): device page merging (KSM). MEASURED lab 5 r33: 12-15 -> 23-24 idle devices in 14 GiB.
# Merged pages are copy-on-write, so a write fault's timing tells a device whether another device holds the same page: a
# cross-member side channel. So it is on only where the admin says one owner has the box (--single-owner, kept in
# /etc/frostline/ksm), never on a team box; launch.py's auto mode reads the same file and the team group.
KSM_FILE=/etc/frostline/ksm; KSM_NOW=$(cat "$KSM_FILE" 2>/dev/null || true)
if [ "$TEAM" = 1 ]; then
  [ "$SINGLE_OWNER" = 1 ] && warn "--single-owner" "ignored: this is a team box (frostline-users); page merging stays off"
  if [ "$KSM_NOW" = single-owner ]; then
    doit "Page merging off (team box)" sh -c "printf 'team\n' > '$KSM_FILE' && chmod 0644 '$KSM_FILE' && python3 -B '$PREFIX/stack/tools/frostline_ksm.py' disable --no-persist"
  fi
elif [ "$SINGLE_OWNER" = 1 ] || { [ -z "$SINGLE_OWNER" ] && [ "$KSM_NOW" = single-owner ]; }; then
  doit "Page merging for devices (single-owner box)" sh -c "printf 'single-owner\n' > '$KSM_FILE' && chmod 0644 '$KSM_FILE' && python3 -B '$PREFIX/stack/tools/frostline_ksm.py' enable --persist"
elif [ "$SINGLE_OWNER" = 0 ] && [ "$KSM_NOW" = single-owner ]; then
  doit "Page merging off (--no-single-owner)" sh -c "printf 'shared\n' > '$KSM_FILE' && chmod 0644 '$KSM_FILE' && python3 -B '$PREFIX/stack/tools/frostline_ksm.py' disable --no-persist"
fi
echo
if [ "$MODE" = check ]; then
  echo "  ${D}$WOULD change$([ $WOULD = 1 ] || echo s) would be made. Nothing was changed.${N}"; [ "$FAIL" -eq 0 ]; exit $?
fi
# Once versioned, the legacy rollback directory must not survive a restore.
if [ -L "$PREFIX" ] && [ -d "$KITS" ]; then
  doit "Remove the unversioned rollback directory" rm -rf -- "$PREFIX.prev"
fi
# Recovery restores the old rollback pointer and keeps the installed kits for a retry.
if [ "$RUN_SETUP" = 1 ] && [ -d "$KITS" ] && [ -z "$recover_prev" ]; then
  log "upgrade: $(python3 -I -c "$KIT_SWITCH_PY" prune "$PREFIX" "$KITS" "$KEEP_PREV" "$ROOT_UID" 2>&1)"
  write_sudoers   # REVIEW-1430 F4: a pruned (or rolled-back-from, unused) kit's rules go at once
fi
ELAPSED=$(( $(date +%s) - T0 ))
newver=$(python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d.get("release") or "")' "$PREFIX/stack/KIT-FILES.json" 2>/dev/null || true)
[ "$UPGRADE" = 1 ] && echo "${G}${OKM}${N} ${B}Upgraded from ${curver:-the previous kit}${newver:+ to $newver}${N}  ${D}(your apps and their data are kept)${N}"
echo "${G}${OKM}${N} ${B}Frostline is installed${N}  ${D}($((ELAPSED/60))m $(printf %02d $((ELAPSED%60)))s)${N}"
[ -n "$ADMIN" ] && [ "$ADMIN_RULE" = 1 ] && echo "  ${D}$ADMIN can run frostline directly; it runs as the $SVC_USER user.${N}"
cat <<EOF

  Next:
    frostline add MyApp.app      ${D}install your iOS simulator build (.app, .zip or .tar.gz)${N}
    frostline up MyApp           ${D}launch it and wait for its first screen${N}
    frostline up settings        ${D}no app handy? open iOS Settings${N}

  Agents:  run frostline client on this box for the laptop setup.
           On the laptop: frostline mcp install --client claude --device ${ADMIN:-you}
EOF
# canon4.37.6 (DOGFOOD-2 N4): the team block is for a box that has a team: --team in this run, or more than one member
TEAM_MEMBERS=$(getent group frostline-users 2>/dev/null | cut -d: -f4 | tr ',' '\n' | grep -c . || true)
if [ "$TEAM" = 1 ] && { [ "${TEAM_ASKED:-0}" = 1 ] || [ "${TEAM_MEMBERS:-0}" -gt 1 ]; }; then   # lab 4 L4-0236 (#438 second review): what team mode is, in plain words, where the admin sees it
  cat <<EOF

  ${B}Team box.${N} Add people with: sudo usermod -aG frostline-users NAME   ${D}(admins: -aG frostline-admin too)${N}
  ${B}Team members are trusted.${N} Team mode keeps members from tripping over each other (own devices, own apps,
  refusals on others' devices), but any member's app or tool code can read shared state and can take over other
  members' devices. Only add people you'd give admin access to the box.
EOF
fi
