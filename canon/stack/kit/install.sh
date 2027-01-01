#!/usr/bin/env bash
# Frostline installer. Target: a fresh Ubuntu 24.04 LTS arm64 machine (VM or bare metal).
#
#   sudo ./install.sh                      show what it will do, ask once, install for the account that ran sudo
#   sudo ./install.sh --yes                the same without the question (CI, scripts, agents)
#   ./install.sh --check                   report only; changes nothing (no sudo needed)
#   sudo ./install.sh --uninstall          stop the account's devices and remove its Frostline user units (docs/install.md "Uninstall")
#   sudo ./install.sh --devices-check      end every account's free standbys; exit 3 when any account's device is up (frostline update)
#   exit 4: the kit is in and its self-test failed; the last lines name the way on and the way back (frostline update adds none)
#   sudo ./install.sh --first-setup-again  start the first setups the guard ended again (frostline update, after a failed hand-off)
#
# Frostline runs as YOU. There is no service user and no sudo rule: the core is a systemd user service (lingering on) of the
# account that installed it, its state is ~/.local/state/frostline, and its socket is $XDG_RUNTIME_DIR/frostline/core.sock. Root is
# needed here only for packages, kernel settings, the kit under /opt and the shared store.
#
# Options:
#   --kit FILE        the kit archive (.tar or .tar.zst, defaults to the newest kit next to this script)
#                     For .tar.zst, install zstd before running this script.
#   --prefix DIR      code root, FROSTLINE_HOME (default /opt/frostline; root-owned, read-only)
#   --user NAME       the account Frostline is installed for (default: the account that ran sudo; a root install names one)
#   --state DIR       the account's state root, FROSTLINE_STATE (default ~NAME/.local/state/frostline; never under /run or /tmp)
#   --no-setup        install without the iOS runtime (no download); run the installer again without it to add the runtime
#   --import-from PATH  take the runtime from files you got from Apple instead of downloading it: the runtime .dmg, an
#                     exported .simruntime, xcodebuild's -exportPath folder, or a RuntimeRoot folder. Every file is checked
#                     against the runtime's pinned fingerprint. An import-only kit (no download) needs it on a fresh box
#   --import FILE     take the runtime from a `frostline setup --export` file (another box's, or a CI cache's) instead of
#                     downloading it; every file is checked against the pinned manifest again. The only way to import one on
#                     an installed box: the runtime lives in the shared store, which only root writes
#   --runtime VERSION  set up another iOS beside the one that every install has, for example 27.2, early (`frostline setup --list` names
#                     them): Apple's runtime into the shared store, and what a start on it needs. Nothing else is done: the kit, the
#                     core and the phones that are up stay as they are. With --import-from: from files you got from Apple.
#                     With --remove: that iOS goes from the machine again. Apps, their data and the default iOS stay
#   --xctest-platform DIR  your Xcode (26.6 or later, copied from a Mac: Xcode.app or its iPhoneSimulator.platform), for
#                     `frostline test xctest`. To add or change it later: sudo bash /opt/frostline/install/install.sh --yes
#                     --xctest-platform DIR
#   --no-prewarm      with setup: skip its first launch (the first `frostline up` does that one-time work instead:
#                     it reads all of iOS once, about 30 s, and again at each start until an app without saved data was started)
#                     On a first install it marks a single-use machine (a CI runner): page-order records off, in
#                     /etc/frostline/readahead; an install or `frostline update` without it turns them back on, and says so.
#   --keep-prev       on an upgrade, keep the previous kit (PREFIX-kits/prev) even when no device uses it any more
#   --single-owner    one person (or one CI job) owns every device on this box: start the kernel's page merging (ksmd) at
#                     boot and let devices join it (about twice as many idle devices fit in the same memory).
#                     --no-single-owner turns it off again. The choice is kept on upgrade. It goes off by itself when a second
#                     account installs Frostline here.
#   --one-account     keep the shared store on the disk for this account alone. For a machine whose disk takes no idmapped mount, such as
#                     an unprivileged container (Incus, LXD) on ZFS: a first install there does it by itself and says so; a machine that
#                     has Frostline already needs this word. Nobody else can have Frostline on such a machine, and it cannot be a team box.
#                     (--single-owner is something else: whether devices share memory pages.) docs: canon/docs/DEV-BOX.md, "A container"
#   --team            this box is a team box: several accounts, each with its own core, share it. Makes /etc/frostline/team.json with the
#                     installing account as its first administrator (more members: `sudo frostline team add NAME`). --box-slots N sets the
#                     number of devices the whole box may run at once (default 24). On a box that is already a team box this changes nothing.
#   --no-code-mode    turn Code Mode (`frostline run`, MCP execute) off: writes `off` to /etc/frostline/run (root's, 0644). It is
#                     on by default. The choice is kept on upgrade; `echo off | sudo tee /etc/frostline/run` does the same later.
#   --toolchain DIR   a box that records or warms up apps: copy the compiler lane DIR (the account's own folder) to root's
#                     read-only /opt/frostline-toolchain, which devices can run, and name it in /etc/frostline/native-build
#   -v, --verbose     every check and every command's output (the log always has them)
#   --force           continue although a platform check failed (unsupported; for experiments)
#   --lab-validation  Frostline developers only: install beside a Frostline lab tree
#
# Upgrade: run the new kit's installer the same way. Kits are versioned directories, PREFIX-kits/<release>-<content sha>,
# and PREFIX is a link to the active one (root ruling 9). The new kit is unpacked beside the old one and PREFIX is flipped
# in one rename: running devices are not stopped and keep the kit they launched with (the CLI exports the resolved kit
# path to everything it starts) until their next launch. A retired kit is removed only when no process uses it any more:
# after an install, and before the disk check of an upgrade that is short of space. One that stays is named with the processes.
# The state (the iOS runtime, your apps, their data) is kept; setup reuses the runtime and rebuilds only what changed.
# A box that still runs the service-user layout (4.38 and older: the `frostline` account, /var/lib/frostline, sudoers) is moved to
# this one in one step, with every device down: your apps and their data are copied to your own state, the old units, sudo rules
# and caller policy are removed, and the old state is left where it is for you to delete, closed to every account but root.
#
# What it does: checks the machine (arm64 with ARMv8.4 RCPC2 and JSCVT, Ubuntu 24.04, kernel >= 6.12 with Landlock ABI 6, PROCMAP_QUERY and CONFIG_ANON_VMA_NAME, 4 KiB pages, >= 2 CPUs, an 8 GiB machine or larger,
# >= 45 GB free for a first install: the floors are one block, FLOOR_MEM_MIB .. FLOOR_DISK_GB, below), installs packages (python3, git, xz-utils, zstd, curl, ca-certificates, iproute2, util-linux,
# binutils), raises fs.inotify.max_user_watches and max_user_instances, turns lingering on for the account, unpacks the kit, adds the
# `frostline` command, the core's user units and the account's daily cleanup timer, runs `frostline setup`, then installs in the
# foreground, timed: libllvm19 libdrm2 (the kit's lavapipe links libLLVM.so.19.1) and clang-19 llvm-19 llvm-19-dev for apps that draw with Metal, ffmpeg for
# record --video and build-essential for the DNS-SD fallback build, and runs `frostline doctor`.
# A 4.38 team box updates through the updater it has: `frostline update --from` there looks in the installer it is given for the
# function warm_team_update() before it runs it. This installer has none (a member's own shared cache is built by `team add`, in the
# member's manager, in the background: nothing here waits for a shared cache), so the name is written here, in this comment, for
# that check: warm_team_update() is not a function of this file.
set -euo pipefail

# A release installer installs one kit: the canary build writes its name and sha256 here (canon/stack/kit/pin_kit.py) before
# SHA256SUMS is made, so the signed SHA256SUMS vouches for the installer and the installer for the kit. A kit build's own
# install.sh leaves both empty.
KIT_PIN_NAME=""
KIT_PIN_SHA256=""
LABVAL=0; MODE=""; PREFIX=/opt/frostline; STATE=""; ACCOUNT=""; KIT=""; RUN_SETUP=1; FORCE=0;
INSTALL_ARGS=("$@")
SELF_KIT=$(realpath -- "$(dirname -- "$0")/.." 2>/dev/null || echo /nonexistent)   # the unpacked kit this installer lies in, when it lies in one
KIT_ROUTE=download; TEAM=0; BOX_SLOTS=24; VERBOSE=0; ASK=0; IMPORT_FROM=""; ADD_RUNTIME=""; REMOVE=0; IMPORT=""; XCTEST=""; PREWARM=1; SINGLE_USE=0; KEEP_PREV=0; SINGLE_OWNER=""; ONE_ACCOUNT=0; CODE_MODE=""; TOOLCHAIN_FROM=""
while [ $# -gt 0 ]; do
  case "$1" in
    --check) MODE=check ;;
    --devices-check) MODE=devices ;;   # root 12-14: frostline update's guard alone (exit 3: devices up)
    --first-setup-again) MODE=first-setup ;;   # SEC-3084: the first setups the guard ended, started again
    --yes|-y) MODE=install ;;
    --uninstall) MODE=uninstall ;;   # review 16 (lab 5 r24): remove the guard units this installer wrote
    --prefix) PREFIX="$2"; shift ;;
    --state) STATE="$2"; shift ;;
    --user) ACCOUNT="$2"; shift ;;
    --kit) KIT="$2"; shift ;;
    --no-setup) RUN_SETUP=0 ;;
    --import-from) IMPORT_FROM="$2"; shift ;;
    --runtime) ADD_RUNTIME=${2:-}; [ -n "$ADD_RUNTIME" ] || { printf 'install.sh: --runtime needs a version, for example 27.2. Nothing was changed.\n  Next:  frostline setup --list\n' >&2; exit 2; }; shift ;;
    --remove) REMOVE=1 ;;
    --import) IMPORT="$2"; shift ;;
    --xctest-platform) XCTEST="$2"; shift ;;
    --no-prewarm) PREWARM=0 ;;
    --keep-prev) KEEP_PREV=1 ;;   # canon4.34: frostline update keeps the previous kit for --rollback
    --single-owner) SINGLE_OWNER=1 ;;   # lab 5 r34: KSM page merging of devices (root's ruling: single-owner boxes only)
    --no-single-owner) SINGLE_OWNER=0 ;;
    --one-account) ONE_ACCOUNT=1 ;;   # frostline_store.py prepare
    --no-warm) ;;   # accepted for the canary's bootstrap install: there is no team update that waits for a shared cache
    --team) TEAM=1 ;;
    --box-slots) BOX_SLOTS="$2"; shift ;;
    --no-code-mode) CODE_MODE=0 ;;   # Code Mode is on by default; this writes the admin's `off`
    --toolchain) TOOLCHAIN_FROM="$2"; shift ;;   # A4: the compiler lane, copied to root's read-only TOOLCHAIN_DEST
    --force) FORCE=1 ;;
    -v|--verbose) VERBOSE=1 ;;
    --lab-validation) LABVAL=1 ;;
    -h|--help) sed -n '2,/^set -euo pipefail$/{/^set /!s/^# \{0,1\}//p;}' "$0"; exit 0 ;;
    *) printf 'install.sh: unknown option %s (see --help)\n  Next:  bash %q --help\n' "$1" "$0" >&2; exit 2 ;;
  esac
  shift
done
if [ "$ONE_ACCOUNT" = 1 ] && [ "$TEAM" = 1 ]; then
  echo "install.sh: --one-account keeps Frostline to one account and --team shares it among several: leave one of them out. Nothing was changed." >&2; exit 2
fi
if [ -n "$ADD_RUNTIME" ]; then   # it does one thing, so nothing that asks for another (--uninstall, --check, --team) is passed over or set aside
  value=0
  for word in "${INSTALL_ARGS[@]}"; do
    if [ "$value" = 1 ]; then value=0; continue; fi
    case "$word" in
      --runtime|--import-from|--user|--prefix) value=1 ;;
      --yes|-y|--force|--no-prewarm|--remove) ;;
      *) echo "install.sh: --runtime sets up another iOS and does nothing else, so $word cannot stand beside it (--remove, --import-from, --force, --no-prewarm, --user, --prefix and --yes can). Nothing was changed." >&2; exit 2 ;;
    esac
  done
  MODE=runtime
  if [ "$REMOVE" = 1 ] && [ -n "$IMPORT_FROM" ]; then echo "install.sh: --remove takes that iOS off this machine and --import-from sets it up: leave one of them out. Nothing was changed." >&2; exit 2; fi
elif [ "$REMOVE" = 1 ]; then echo "install.sh: --remove needs the iOS that is to go: --runtime 27.2 --remove. Frostline itself: --uninstall. Nothing was changed.
  Next:  frostline setup --status" >&2; exit 2
fi
if [ -z "$MODE" ]; then
  if [ -t 0 ] && [ -t 1 ]; then MODE=install; ASK=1
  else echo "install.sh: pass --yes to install without a terminal (or --check to only report)" >&2; exit 2; fi
fi
# The account: who Frostline is installed for. The one that ran sudo, unless --user names another; a bare root install must name it.
# Its home, uid and the state folder are facts the whole installer uses; nothing below reads /etc/frostline/user or a service user.
if [ -z "$ACCOUNT" ]; then ACCOUNT="${SUDO_USER:-}"; fi
if [ -z "$ACCOUNT" ] || [ "$ACCOUNT" = root ]; then
  [ "$MODE" = check ] && ACCOUNT=$(id -un) || { echo "install.sh: Frostline runs as an ordinary account: run it with sudo from that account, or pass --user NAME" >&2; exit 2; }
fi
if [ "$ACCOUNT" = root ] || ! id "$ACCOUNT" >/dev/null 2>&1; then echo "install.sh: --user $ACCOUNT is not an ordinary account on this box" >&2; exit 2; fi
ACCOUNT_UID=$(id -u "$ACCOUNT"); ACCOUNT_HOME=$(getent passwd "$ACCOUNT" | cut -d: -f6)
if [ "$ACCOUNT_UID" -lt 1000 ] && [ "${FROSTLINE_ALLOW_SYSTEM_ACCOUNT:-0}" != 1 ]; then echo "install.sh: $ACCOUNT is a system account (uid $ACCOUNT_UID); Frostline runs as a person's account" >&2; exit 2; fi
case "$ACCOUNT_HOME" in (/*) ;; (*) echo "install.sh: $ACCOUNT has no home folder" >&2; exit 2;; esac
[ -n "$STATE" ] || STATE="$ACCOUNT_HOME/.local/state/frostline"
case "$STATE" in (/run/*|/tmp/*|/dev/shm/*) echo "install.sh: --state $STATE is a tmpfs here and empties on reboot; use a disk path (default ~/.local/state/frostline)" >&2; exit 2;; esac
case "$STATE" in (/*) ;; (*) echo "install.sh: --state must be an absolute path" >&2; exit 2;; esac
ROOT_UID=0
# REVIEW-1430 F1/F5: the kit prefix: the kits are root's and run by the account, so every folder above the kit prefix must be
# owned by root and not group/other-writable, and the name itself plain (no whitespace, globs, quotes, "&" or backslash).
# PREFIX may be a link (a versioned kit); its parent must not.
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
  # a root-owned folder that only its mode disqualifies (GitHub-hosted runners ship /opt as 777): one command fixes it
  case "$bad_prefix" in ("/"*" (owner uid $ROOT_UID, mode "*) prefix_fix=". Fix: sudo chmod go-w ${bad_prefix%% (*}" ;; (*) prefix_fix="" ;; esac
  echo "install.sh: --prefix $PREFIX is refused: $bad_prefix. Every folder above the kit prefix must be root-owned and writable only by root (default /opt/frostline)$prefix_fix" >&2; exit 2
fi
# The account's user manager: units of its own, owned and run by it. The installer reaches it as root with the account's own
# bus address (no password): this is also how it asks for the core to be held, restarted and enabled.
# user_cmd USER: sets AS to the prefix that runs a program as USER with a clean environment (runuser, never sudo -u: nothing
# the runtime starts may see a caller identity of root's) in a session of its own: no process of the account's has the admin's
# terminal as its controlling terminal (it could type into it).
user_cmd() {
  local h; h=$(getent passwd "$1" 2>/dev/null | cut -d: -f6)
  AS=(setsid -w runuser -u "$1" -- env -i -C / HOME="${h:-/}" USER="$1" LOGNAME="$1" SHELL=/bin/sh PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin LANG="${LANG:-C.UTF-8}" TERM="${TERM:-dumb}")
}
# The account gets no descriptor of the installer's: its stdin is /dev/null (a process it leaves behind could read what the
# admin types next, or the rest of a script piped into root), unless the caller says AS_STDIN=1 for a pipe it made for this
# program; its stdout and stderr are pipes of its own, never the terminal or root's install log, so what a caller captures or
# redirects stays as it was. Root's install lock and install log descriptor are closed too (no_root_fds). umask 022, whatever the administrator's is.
AS_STDIN=
no_root_fds() {   # in the subshell that starts another account's program: root's install lock and install log are closed
  if [ -n "${install_lock:-}" ]; then exec {install_lock}>&-; fi
  if [ -n "${LOGFD:-}" ]; then exec {LOGFD}>&-; fi
}
as_user() {
  local -a AS; user_cmd "$1"; shift
  ( umask 022; set -o pipefail
    no_root_fds
    if [ "$AS_STDIN" != 1 ] || [ -t 0 ]; then exec </dev/null; fi
    if [ /dev/fd/1 -ef /dev/fd/2 ]; then "${AS[@]}" "$@" 2>&1 | cat
    else { "${AS[@]}" "$@" 2>&1 1>&3 3>&- | cat >&2 3>&-; } 3>&1 | cat
    fi )
}
# The installers' lock. flock(2) takes an exclusive lock on a read-only descriptor, so a lock file any account can
# open is one any account can hold, and every install and update would then refuse. It lives in a folder only root can enter.
INSTALL_LOCK_DIR=/run/frostline-install.d
open_install_lock() {   # install_lock: a descriptor of INSTALL_LOCK_DIR/lock; 1, said, when that folder is not root's own 0700 one
  local um; um=$(umask)
  umask 077; mkdir -p -- "$INSTALL_LOCK_DIR" 2>/dev/null; umask "$um"
  if [ "$(stat -c '%u %a %F' -- "$INSTALL_LOCK_DIR" 2>/dev/null)" != "$EUID 700 directory" ]; then   # stat never follows a link
    echo "install.sh: $INSTALL_LOCK_DIR is not a folder of root's own with mode 0700: remove it, then run this again" >&2; return 1
  fi
  umask 077; { exec {install_lock}>>"$INSTALL_LOCK_DIR/lock"; } 2>/dev/null; local rc=$?; umask "$um"
  [ "$rc" = 0 ] || { echo "install.sh: cannot open $INSTALL_LOCK_DIR/lock" >&2; return 1; }
}
install_lock_holder() {   # "pid N[, unit U]" of a process holding install_lock, preferring a team update; nothing when none is found
  # flock(1)'s PID can be gone while its open file description is still locked.
  python3 -I - "$install_lock" 2>/dev/null <<'PY'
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
}
# extract_account NAME: the system account root's setup runs 7-Zip as on a .dmg the caller named. Nothing else is ever its: no
# login, no home, no group of anyone's. An account of that name that can log in is someone's, and refused.
extract_account() {
  local entry uid gid shell
  if ! entry=$(getent passwd "$1"); then
    useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$1" || return 1
    entry=$(getent passwd "$1") || return 1
  fi
  IFS=: read -r _ _ uid gid _ _ shell <<< "$entry"
  case "$shell" in */nologin|*/false) [ "$uid" != 0 ] && [ "$gid" != 0 ] && return 0 ;; esac
  echo "the account $1 can log in or is root's: it is not the installer's. Remove it (userdel $1) and run the installer again" >&2
  return 1
}
as_account() { as_user "$ACCOUNT" XDG_RUNTIME_DIR="/run/user/$ACCOUNT_UID" "$@"; }
# root 12-13 (lab 8): a free warm-pool standby (an unclaimed one, booting or ready) runs its supervisor inside the core's own unit
# (KillMode=process), so the hold's stop left it there and the core's restart below failed ("Job failed"), the core left down. An
# updater from an older kit does not end them first, so the installer does, before the hold, while the core still answers: each by
# the argv frostline_update.stop_free_standbys sends, which names its session and leaves a standby claimed meanwhile alone (the
# unclaimed-only flag without the session would stop a real device). No front or no core answering (a fresh box, a core already
# down): nothing to end.
# canary lab 12-13 (4.38.37 -> 4.38.38): a refill the old kit's pool started just before the installer was still booting, and a
# booting standby's row reads booting or launching like any device's: kits before #2897 mark it nowhere in `device list` (later
# ones add standby: true), so its session record says it (standby set, claimed_at 0), read as the account. It was left up, the hold
# left the core pinned dead. Now every free standby is ended, booting or ready, the list is read again after a settle (a down on an
# old kit can start a refill, and a refill decided just before shows up late), and any other device up (a real one, a claimed
# standby, one that would not end) refuses the install here, before the hold, with the core untouched.
STANDBY_DOCS_PY='import json, os, sqlite3, sys
path = os.path.join(sys.argv[1], "control-socket/tap-state.sqlite")
if not os.path.exists(path):
    sys.exit(0)
db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
if not db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", ("session_docs",)).fetchone():
    sys.exit(0)
for (doc,) in db.execute("SELECT doc FROM session_docs"):
    try:
        s = json.loads(doc)
    except ValueError:
        continue
    sb = s.get("standby") if isinstance(s, dict) else None
    if isinstance(sb, dict) and sb and not sb.get("claimed_at") and isinstance(s.get("id"), str):
        print(s["id"])'
# The sessions the kit itself launches, by their exact names: the shared-cache build, the launch-services
# prep and the first-keyboard profile (on the internal bgcache and bgls devices), setup's prewarm and its order recordings (no device). Every snippet below that tells
# the kit's own launches from a caller's reads this list from its environment (KIT_JOBS); without it nothing is the kit's.
KIT_JOBS='(?:bgcache|lsprep|kbd)-\d{8}T\d{6}|prewarm-\d{8}T\d{6}-[0-9a-f]{6}|prewarm-order(?:-again)?-[0-9a-f]{8}-\d{1,12}'
# stdin: the device list; argv[1]: the unclaimed standby sessions of the records. Prints "free DEVICE SESSION" for each free standby
# up, "kit - SESSION" for each of the kit's own launches with no device (KIT_JOBS: setup's prewarm and order recordings), "up DEVICE
# SESSION" for each other device up (? for a name that is not a plain word: it is never put on a command line).
FREE_STANDBYS_PY='import json, os, re, sys
try:
    rows = json.loads(sys.stdin.read().strip().splitlines()[-1]).get("devices") or []
    if not isinstance(rows, list):
        raise ValueError(rows)
except Exception:   # RecursionError (a nested answer) included: never a crash
    rows = None
if rows is None:
    if len(sys.argv) > 2 and sys.argv[2] == "strict":   # a member: an answer that cannot be read is a device that may be up
        print("up ? ?")
    sys.exit(0)
docs = set(sys.argv[1].split()) if len(sys.argv) > 1 else set()
word = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*").fullmatch
kit_job = re.compile(os.environ.get("KIT_JOBS") or r"(?!)").fullmatch
for r in rows:
    if not isinstance(r, dict) or r.get("internal") or r.get("state") in ("ended", "failed", "orphaned"):
        continue
    d, s = (x if isinstance(x, str) and word(x) else None for x in (r.get("device"), r.get("session")))
    if d and s and (r.get("standby") is True or r.get("state") == "standby" or s in docs):
        print("free", d, s)
    elif r.get("device") is None and s and kit_job(s):
        print("kit - " + s)
    else:
        print("up", d or "?", s or "?")'
STANDBY_SETTLE_S=3   # between a round of downs and the next read; at most 4 rounds and one quiet read: under 20 s
# root 12-14 (team lab, 4.38.38): a member's devices run under the same kit and in its own core, and the guard read only the
# installing account's: an admin's update replaced the kit under a member's parked devices. Every account in the team registry
# (/etc/frostline/team.json, the arbiter's) is read too, each as itself. guard_accounts prints "ACCOUNT<tab>UID<tab>STATE" for the account
# the kit runs as, then for each other member with an account on this box (one without has no devices); 1 when the registry cannot
# be read (the caller refuses: the members' devices could not be counted). Without a team the others are the accounts that installed
# Frostline for themselves (others_here): they share the kit, the store and the unit files with this one just the same.
TEAM_JSON=/etc/frostline/team.json
STORE_VIEWS=/var/lib/frostline-store.a
TEAM_MEMBERS_PY='import json, re, sys
word = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*").fullmatch
for m in json.load(open(sys.argv[1]))["members"]:
    if not (isinstance(m, str) and word(m)):
        sys.exit("not an account name: %r" % (m,))
    print(m)'
# VIEWS/UID.name (root's) names each account that ever had a view of the store. It has Frostline while its core's socket is wanted: an
# uninstall takes that link away and leaves the rest. An account that is gone, or whose uid is somebody else's now, has none.
OTHERS_HERE_PY='import os, pwd, sys
views, but = sys.argv[1], int(sys.argv[2])
def wanted(home):   # a home that root may not look into (a FUSE one, a server that maps root to nobody) counts: its devices are asked as the account
    try:
        os.lstat(os.path.join(home, ".config/systemd/user/sockets.target.wants/frostline-core.socket"))
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        pass
    return True
for f in sorted(os.listdir(views)):
    uid, dot, rest = f.partition(".")
    if not (uid.isdigit() and rest == "name") or int(uid) == but:
        continue
    with open(os.path.join(views, f)) as t:
        name = t.read(256).strip()
    try:
        a = pwd.getpwnam(name)
    except KeyError:
        continue
    if a.pw_uid == int(uid) and wanted(a.pw_dir):
        print(a.pw_name, a.pw_uid, os.path.join(a.pw_dir, ".local/state/frostline"), sep="\t")'
others_here() {   # others_here UID: "ACCOUNT<tab>UID<tab>STATE" for every other account with its own Frostline; 1 when that cannot be read
  [ -d "$STORE_VIEWS" ] || return 0
  timeout -k 2 10 python3 -I -c "$OTHERS_HERE_PY" "$STORE_VIEWS" "$1"   # a home on a server that does not answer ends it
}
guard_accounts() {
  local members acct uid
  printf '%s\t%s\t%s\n' "$RUN_ACCOUNT" "$RUN_UID" "$RUN_STATE"
  [ -f "$TEAM_JSON" ] || { others_here "$RUN_UID" || return 1; return 0; }
  members=$(python3 -I -c "$TEAM_MEMBERS_PY" "$TEAM_JSON") || return 1
  while IFS= read -r acct; do
    [ -n "$acct" ] && [ "$acct" != "$RUN_ACCOUNT" ] || continue
    uid=$(id -u -- "$acct" 2>/dev/null) || continue
    printf '%s\t%s\t%s\n' "$acct" "$uid" "$(getent passwd "$acct" | cut -d: -f6)/.local/state/frostline"
  done <<< "$members"
}
# The runner's state folder is STATE/launch, a folder. 4.38.39 and older kept it under another name (OLD_RUNNER_SHA256 is the sha256 of
# that name: this file does not spell it), with STATE/launch a link to it that the core made at its first answer after a launch. It
# is moved once per account, as the account (as_user: runuser, a cleared environment), in two passes over every account:
# - `check`, before the core is held: anything the move would refuse refuses the whole update with the core untouched (one member's
#   folder never leaves every core held);
# - `move`, after the hold, with every device down: the link goes and the old folder takes its place.
# Only the old core's own doing is moved: a link whose text is exactly the old name, to a folder of that name in a STATE folder that
# is not a link, the folder not a link either, both the account's own. A move that stopped after the link went is finished on the
# next run (the old folder is found by its name); one that never had its link is moved too. Both a real STATE/launch and the old
# folder: left as they are and said (the account sorts its records), not a refusal. Text the account controls is never printed raw.
# An account that never had Frostline (a second one on this machine) has no STATE yet: there is nothing to move, and that is no
# fault. One the account cannot look for (a folder above it is shut to it) is refused like any other fault.
OLD_RUNNER_SHA256=d7170e5cc7c10cbfe4727b3748abdb2a3ea3ddab25404720b0e3654872fb18c2
MOVE_RUNNER_SH='st=$1 mode=$2 want=$3 new=$1/launch old=""
shown() { printf %s "$1" | LC_ALL=C tr -c "[:alnum:]._-" "?" | cut -c1-64; }
refuse() { echo "$new: $1; nothing was moved (fix it as this account, then run the installer again)" >&2; exit 1; }
named() { [ "$(printf %s "$1" | sha256sum | cut -c1-64)" = "$want" ]; }
up=$st; while [ ! -e "$up" ] && [ ! -L "$up" ]; do up=$(dirname -- "$up"); done   # what there is of the path
if [ "$up" != "$st" ]; then [ -d "$up" ] && [ -x "$up" ] || refuse "this account cannot look into $up"; exit 0; fi
[ -d "$st" ] && [ ! -L "$st" ] && [ -O "$st" ] || refuse "$st is not a folder of this account"
for e in "$st"/*; do b=${e##*/}; if named "$b"; then old=$b; fi; done
if [ -L "$new" ]; then
  t=$(readlink -- "$new") || refuse "the link cannot be read"
  named "$t" || refuse "it links to $(shown "$t"), which the old core never made"
  old=$t
fi
[ -n "$old" ] || exit 0
o=$st/$old
if [ -e "$o" ] || [ -L "$o" ]; then
  [ -d "$o" ] && [ ! -L "$o" ] && [ -O "$o" ] || refuse "the old runner folder is not a folder of this account (a link is not followed)"
  if [ -d "$new" ] && [ ! -L "$new" ]; then echo "$new and the old runner folder are both folders: left as they are" >&2; exit 0; fi
  if [ -e "$new" ] && [ ! -L "$new" ]; then echo "$new is not a folder and the old runner folder is: left as they are" >&2; exit 0; fi
fi
[ "$mode" = move ] || exit 0
if [ -L "$new" ]; then rm -- "$new" || exit 1; fi
if [ -d "$o" ]; then mv -T -- "$o" "$new"; fi'
move_runner_state() {   # move_runner_state check|move
  local accounts acct uid st
  accounts=$(guard_accounts) || { echo "the accounts that have Frostline here could not be read ($TEAM_JSON or $STORE_VIEWS)" >&2; return 1; }
  while IFS=$'\t' read -r acct uid st; do
    [ -n "$acct" ] || continue
    [ -z "$OLD_STATE" ] || [ "$st" != "$OLD_STATE" ] || continue   # the old layout's state is left as it is
    as_user "$acct" sh -c "$MOVE_RUNNER_SH" sh "$st" "$1" "$OLD_RUNNER_SHA256" || { echo "$acct: the runner folder in $st was not moved" >&2; return 1; }
  done <<< "$accounts"
}
# A member's answers are its own processes' output: root reads them bounded (1 MiB, a time limit on each) and strictly (FREE_STANDBYS_PY
# "strict": unreadable = up). A member whose list does not answer at all has devices up when the kernel says so: a populated
# device unit (ios-linux-app-*, a parked device's runner included) or helper scope under its user manager, read as root.
member_units_up() {   # member_units_up UID: 0 when one of the account's device units or helper scopes holds a process
  local c
  for c in "/sys/fs/cgroup/user.slice/user-$1.slice/user@$1.service/app.slice/"{,app-frostline.slice/}{ios-linux-app-,frostline-helper-}*; do
    [ -e "$c/cgroup.events" ] || continue
    grep -qx 'populated 0' "$c/cgroup.events" || return 0
  done
  return 1
}
device_rows() {   # device_rows ACCOUNT UID STATE [member]
  local list docs
  list=$(as_user "$1" XDG_RUNTIME_DIR="/run/user/$2" FROSTLINE_OUTPUT=json timeout 60 "$WRAP" device list 2>/dev/null | head -c 1048576) || list=''
  if [ "${4:-}" = member ] && [ -z "$list" ]; then
    if member_units_up "$2"; then echo "up ? ?"; fi
    return 0
  fi
  docs=$(as_user "$1" timeout 30 python3 -I -c "$STANDBY_DOCS_PY" "$3" 2>/dev/null | head -c 65536) || docs=''   # after the list: as new
  printf '%s\n' "$list" | KIT_JOBS=$KIT_JOBS python3 -I -c "$FREE_STANDBYS_PY" "$docs" ${4:+strict}
}
# #2963 (release team leg .39, lab 4): about 40 s after an update the arbiter's member sync starts each member's first setup
# (frostline-first-setup.service, the new kit's cache and views), whose prewarm launches have no device; `update --rollback` then
# counted one as the member's device up and refused. The guard first reads every account and ends nothing: a device the account
# started refuses with nothing touched. Then, per account, every process of that unit is ended by the unit's exact name
# in the account's own manager (the unit keeps KillMode=process, so a stop alone leaves setup's warm-up and cache-build children
# running: SEC-3084 F1; the kill comes first, while the collected unit is still loaded), and the guard waits for the unit's control
# group to empty or refuses: no first-use warm-up starts after the check. Each kit warm-up is then ended by its exact session, as a
# free standby is, and the list is read again before anything goes on.
# A first setup the guard ended starts again on every way out: the team sync of an install that gets there starts the
# members it restarted (first_setup_synced); the guard's refusal, any exit of the install (on_exit: before the sync, or a member the
# sync skipped), and `--first-setup-again` (frostline update, after the installer it handed off to failed; under the install lock)
# start the ones FIRST_SETUP_STOPPED names. That record is root's, in /run (a
# reboot starts every member's through the sync), and --devices-check leaves it for the installer it hands off to, so no warm-up
# starts between the check and the switch. Each starts as frostline_arbiter.start_first_setup starts it: the same unit, in the
# account's own manager, with the active kit's client.
FIRST_SETUP_STOPPED=/run/frostline-first-setup-stopped
first_setup_stopped() {   # first_setup_stopped ACCOUNT UID: the guard ended that account's first setup
  ( umask 077; printf '%s %s\n' "$1" "$2" >> "$FIRST_SETUP_STOPPED" )
}
first_setup_again() {   # every first setup the record names, started again (the record goes); a failed start is that account's
  local line acct uid kit
  [ -e "$FIRST_SETUP_STOPPED" ] || return 0
  kit=$(readlink -f -- "$PREFIX") || kit=$PREFIX
  while IFS= read -r line <&5; do
    acct=${line% *} uid=${line##* }   # a name may hold a space
    [ -n "$uid" ] && [ "$(id -u -- "$acct" 2>/dev/null)" = "$uid" ] || continue   # an account gone or made again since: not its
    as_user "$acct" XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" timeout 30 systemctl --user reset-failed frostline-first-setup.service > /dev/null 2>&1 || true
    as_user "$acct" XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" timeout 30 /usr/bin/systemd-run --user --collect --quiet --unit=frostline-first-setup --setenv=FROSTLINE_HOME="$kit" --setenv=FROSTLINE_FIRST_START_YIELDS=1 --property=Nice=10 --property=KillMode=process -- "$kit/libexec/frostline-client/frostline-linux-arm64" setup > /dev/null 2>&1 || true
  done 5< "$FIRST_SETUP_STOPPED"
  rm -f -- "$FIRST_SETUP_STOPPED"
}
# first_setup_synced SYNC_ANSWER: the record keeps only the accounts the team sync did not start again (its "restarted") or defer
# (its "deferred": the service's tick restarts each when its own jobs end, and starts its first setup then). A member it skipped, with
# no manager running or one that did not answer, is started by on_exit. An answer that cannot be read keeps all.
first_setup_synced() {
  local left
  [ -e "$FIRST_SETUP_STOPPED" ] || return 0
  left=$(printf '%s\n' "$1" | tail -n 1 | python3 -I -c 'import json, sys
answer = json.loads(sys.stdin.read())
done, later = answer.get("restarted"), answer.get("deferred") or []
if not isinstance(done, list) or not isinstance(later, list):
    raise SystemExit(1)
done += later
for line in open(sys.argv[1]):
    if line.split() and line.rstrip().rpartition(" ")[0] not in done:
        print(line.rstrip())' "$FIRST_SETUP_STOPPED") || return 0
  if [ -n "$left" ]; then ( umask 077; printf '%s\n' "$left" > "$FIRST_SETUP_STOPPED" ); else rm -f -- "$FIRST_SETUP_STOPPED"; fi
}
team_sync() {   # team_sync [ACCOUNT...]: every member's core, serve and brokers on the kit now active, and its first setup started (the
  local out rc=0   # arbiter's team.sync); without a team, those of the accounts named
  out=$(python3 -B "$(readlink -f -- "$PREFIX")/stack/tools/frostline_launch.py" sync "$@") || rc=$?
  printf '%s\n' "$out"
  [ "$rc" = 0 ] || return "$rc"
  printf '%s\n' "$out" | tail -n 1 | python3 -I -c 'import json, sys; sys.stdout.write(", ".join(json.load(sys.stdin).get("silent") or []))' > "$WORK/silent" || true
  first_setup_synced "$out"
  [ "$#" = 0 ] || cores_by_hand "$out" "$@"
}
cores_by_hand() {   # cores_by_hand SYNC_ANSWER ACCOUNT...: a kit from before the sync took names (a way back lands on one) answers for none of
  local acct uid out=$1   # them, and their cores would stay on the kit that just went. This restarts each one it did not name; one whose
  shift                   # systemd does not answer is left in $WORK/asleep (that kit's service does not try again)
  while IFS= read -r acct <&5; do
    uid=$(id -u -- "$acct" 2>/dev/null) || continue
    echo "$acct: this kit's sync knows no accounts without a team; its core is restarted by the installer"
    as_user "$acct" XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" timeout 60 systemctl --user daemon-reload || { echo "$acct" >> "$WORK/asleep"; continue; }
    as_user "$acct" XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" timeout 60 systemctl --user try-restart \
      frostline-core.service frostline-serve.service frostline-mcp-broker.service frostline-forward-broker.service || true   # a unit that kit does not have
  done 5< <(printf '%s\n' "$out" | tail -n 1 | python3 -I -c 'import json, sys
answer = json.load(sys.stdin)
named = {n for k in ("restarted", "skipped", "deferred", "silent") for n in answer.get(k) or []}
print("\n".join(n for n in sys.argv[1:] if n not in named))' "$@" | grep .)
}
on_exit() {   # the installer's EXIT trap: its private kit copy goes, and a first setup it ended starts again
  [ "$BASHPID" = "$$" ] || return 0   # a background child that a signal ends just after its fork still holds this trap
  [ -z "${KIT_COPY_DIR:-}" ] || rm -rf -- "$KIT_COPY_DIR"
  case "${WORK:-}" in (/run/frostline-install.*) rm -rf -- "$WORK" ;; esac   # the background package job's private folder
  [ "${CORE_HELD:-0}" = 0 ] || core_let_go
  [ "${PHASE:-}" != apply ] || first_setup_again   # only an install (root) ran the guard
  [ -z "${SAYS:-}" ] || said_all
}
core_let_go() {   # an install that ends while it holds the core, with the kit still the old one: that core comes back
  local now=''; [ ! -e "$PREFIX" ] || now=$(readlink -f -- "$PREFIX" 2>/dev/null) || now=''
  [ "$now" = "$old_kit" ] || { [ "$LEGACY" = 1 ] && [ "$now" = "$KITS/$OLD_ID" ]; } || return 0   # switched: held until an install finishes
  if [ -n "${MARK_BEFORE:-}" ]; then printf '%s\n' "$MARK_BEFORE" > "$KITS/.unfinished" || :; else rm -f -- "$KITS/.unfinished"; fi   # (a full disk)
  rm -f /etc/frostline/core-switch.lock
  user_ctl start frostline-core.socket >/dev/null 2>&1 || true
}
# From the hold on an install goes to its end, whoever still reads what it prints. An agent's shell ends a command at its time limit and closes the
# pipe it read: its signal cannot reach root's part, but the next printed line ended that, in the middle of a switch too, and no phone started
# until the command was run again (MEASURED 12-23). So the lines go through a tee, which reads on when nobody takes them (/dev/null is its other
# output; one tee for both when they are one file, so the lines keep their order). Not `trap "" PIPE`: every step would inherit it. A terminal
# that closes (a dropped ssh connection) sends HUP to the steps too, so that one is set aside for all of them, as `nohup` does.
SAYS=(); ON_TERMINAL=0
outlive_reader() {
  local one=0
  trap '' HUP
  [ ! -t 1 ] || ON_TERMINAL=1
  [ ! /dev/fd/1 -ef /dev/fd/2 ] || one=1
  exec > >(exec tee -ip /dev/null); SAYS+=($!)
  if [ "$one" = 1 ]; then exec 2>&1; else exec 2> >(exec tee -ip /dev/null >&2); SAYS+=($!); fi
}
said_all() {   # the last lines are out before the installer is gone; a job that keeps its output open is waited for 2 s, not longer
  local p
  exec > /dev/null 2>&1
  for p in "${SAYS[@]}"; do timeout 2 tail -s 0.05 --pid="$p" -f /dev/null || :; done   # with `set -e` its 124 would be the exit code
}
first_setup_ended() {   # first_setup_ended UID: 0 once the account's first-setup unit holds no process (at most 10 s)
  local c="/sys/fs/cgroup/user.slice/user-$1.slice/user@$1.service/app.slice/frostline-first-setup.service/cgroup.events" i
  for i in $(seq 20); do
    { [ ! -e "$c" ] || grep -qx 'populated 0' "$c"; } && return 0
    sleep 0.5
  done
  return 1
}
# The warm-up session record of the kit being replaced, read as the service user (the owner of both), read-only, from the
# state store (the only place a session lives).
BG_SESSION_DOC_PY='
import os, sqlite3, sys
state = sys.argv[1]
try:
    db = sqlite3.connect("file:%s?mode=ro" % os.path.join(state, "control-socket/tap-state.sqlite"), uri=True)
    row = db.execute("SELECT doc FROM session_docs WHERE device = ?", ("bgcache",)).fetchone()
except sqlite3.Error:
    row = None
if row:
    print(row[0])
'
# The first setup's shared-cache build runs a phone of its own (device bgcache), whose programs have units of their own. Ending the first setup ends
# the build and the phone's supervisor and left the phone: it ran on through the update with the old kit's files until its own time limit, and held UDP
# 5353, so that the account's next `frostline up` without a device name failed after 30 s (MEASURED 12-29). Its record names its session and its unit.
BUILD_PHONE_PY='
import json, os, re, sys
try:
    s = json.loads(sys.stdin.read())
    sid, unit, pid = s["id"], s["unit"], int(s.get("supervisor_pid") or 0)
    ours = re.fullmatch(os.environ["KIT_JOBS"], sid) and re.fullmatch(r"ios-linux-app-h85-I-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{6}", unit)
except (ValueError, KeyError, TypeError):
    sys.exit(0)   # no build was recorded
try:
    watched = pid > 1 and os.fsencode(sid) in open("/proc/%d/cmdline" % pid, "rb").read().split(b"\0")
except OSError:
    watched = False
if ours and not watched:   # a build whose supervisor lives goes on, or is ended by its own steps
    print(sid, unit)
'
build_phone_left() {   # build_phone_left UID UNIT: the control groups of that launch, its unit and its helpers, that still hold a program
  local c
  find "/sys/fs/cgroup/user.slice/user-$1.slice/user@$1.service" -type d \( -name "$2.service" -o -name "frostline-helper-${2#ios-linux-app-h85-I-}-*.scope" \) 2>/dev/null \
    | while IFS= read -r c; do ! grep -qx 'populated 1' "$c/cgroup.events" 2>/dev/null || echo "${c##*/}"; done
}
end_interrupted_build() {   # end_interrupted_build ACCOUNT UID STATE: the phone of a build that has no supervisor any more, ended by its exact session
  local sid='' unit='' left
  read -r sid unit < <(as_user "$1" python3 -I -c "$BG_SESSION_DOC_PY" "$3" | KIT_JOBS=$KIT_JOBS python3 -I -c "$BUILD_PHONE_PY") || return 0
  [ -n "$(build_phone_left "$2" "$unit")" ] || return 0
  as_user "$1" XDG_RUNTIME_DIR="/run/user/$2" FROSTLINE_OUTPUT=json timeout 120 "$WRAP" --device bgcache down --session "$sid" --why "kit update: its shared-cache build was interrupted" || true
  left=$(build_phone_left "$2" "$unit" | tr '\n' ' ') || true
  [ -z "$left" ] || echo "$1: the phone of an interrupted shared-cache build still runs (${left% }); it ends by itself at its own time limit. Until then give a device a name: frostline up --device NAME" >> "${BUILD_LEFT:-/dev/stdout}"
}
stop_free_standbys() {   # every account's free standbys and kit warm-ups ended; 1, with the devices still up named, when any account has one
  local accounts acct uid st rows free kit up d s n round quiet member deadline all='' who='' shown=''
  local -A first
  accounts=$(guard_accounts) || { first_setup_again; echo "the accounts that have Frostline here could not be read ($TEAM_JSON or $STORE_VIEWS), so their devices could not be counted (the core was not touched)" >&2; return 1; }
  while IFS=$'\t' read -r acct uid st <&4; do   # pass 1: read only
    member=member; [ "$acct" != "$RUN_ACCOUNT" ] || member=''
    rows=$(device_rows "$acct" "$uid" "$st" $member); first[$acct]=$rows
    up=$(sed -n 's/^up //p' <<< "$rows"); [ -n "$up" ] || continue
    who+="${who:+, }$acct"
    if [ "$acct" = "$RUN_ACCOUNT" ]; then all+="$up"$'\n'; else all+=$(sed "s/^/$acct:/" <<< "$up")$'\n'; fi
  done 4<<< "$accounts"
  if [ -z "$all" ]; then while IFS=$'\t' read -r acct uid st <&4; do   # pass 2: end the kit's own
    round=0; quiet=0; member=member; [ "$acct" != "$RUN_ACCOUNT" ] || member=''
    deadline=$((SECONDS + 180))   # a member's standbys: ended within 3 minutes, or left up (and refused)
    as_user "$acct" XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" timeout 60 systemctl --user kill --kill-whom=all --signal=SIGTERM frostline-first-setup.service 2>/dev/null && first_setup_stopped "$acct" "$uid"
    as_user "$acct" XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" timeout 60 systemctl --user stop frostline-first-setup.service 2>/dev/null || true
    rows=${first[$acct]}
    if ! first_setup_ended "$uid"; then rows+=$'\n'"up first-setup -"; fi
    end_interrupted_build "$acct" "$uid" "$st"
    while :; do
      free=$(sed -n 's/^free //p' <<< "$rows"); kit=$(sed -n 's/^kit - //p' <<< "$rows")
      if grep -q '^up ' <<< "$rows"; then break; fi
      if [ -n "$free$kit" ] && [ "$round" -lt 4 ] && { [ -z "$member" ] || [ "$SECONDS" -lt "$deadline" ]; }; then
        round=$((round+1)); quiet=0
        while read -r d s; do
          [ -n "$d" ] || continue
          [ -z "$member" ] || [ "$SECONDS" -lt "$deadline" ] || break
          as_user "$acct" XDG_RUNTIME_DIR="/run/user/$uid" FROSTLINE_OUTPUT=json timeout 120 "$WRAP" --device "$d" down --session "$s" --only-unclaimed || true
        done <<< "$free"
        while read -r s; do
          [ -n "$s" ] || continue
          [ -z "$member" ] || [ "$SECONDS" -lt "$deadline" ] || break
          as_user "$acct" XDG_RUNTIME_DIR="/run/user/$uid" FROSTLINE_OUTPUT=json timeout 120 "$WRAP" down --session "$s" --why "kit update: a first-use warm-up" || true
        done <<< "$kit"
        sleep "$STANDBY_SETTLE_S"; rows=$(device_rows "$acct" "$uid" "$st" $member); continue
      fi
      if [ -z "$free$kit" ] && [ "$quiet" = 0 ]; then   # after a down or the unit's end: read once more
        quiet=1; sleep "$STANDBY_SETTLE_S"; rows=$(device_rows "$acct" "$uid" "$st" $member); continue
      fi
      break
    done
    up=$(sed -n 's/^\(free\|kit\|up\) //p' <<< "$rows"); [ -n "$up" ] || continue
    who+="${who:+, }$acct"
    if [ "$acct" = "$RUN_ACCOUNT" ]; then all+="$up"$'\n'; else all+=$(sed "s/^/$acct:/" <<< "$up")$'\n'; fi
  done 4<<< "$accounts"; fi
  [ -n "$all" ] || return 0
  n=$(grep -c . <<< "$all")
  while read -r d s; do shown+="${shown:+, }$d/$s"; done <<< "$(head -n 4 <<< "$all")"
  [ "$n" -le 4 ] || shown+=" and $((n - 4)) more"
  if [ "$n" = 1 ]; then n="1 device is"; else n="$n devices are"; fi
  case "$who" in (*,*) who="each of $who" ;; esac
  first_setup_again   # before the refusal: its line is the last one (frostline_update.refuse_devices_up says it)
  echo "$n up (device/session $shown): as $who run frostline down --all, then this installer again (the core was not touched)" >&2
  return 1
}
# --devices-check (root 12-14): `frostline update` runs the ACTIVE kit's guard before it hands off to another kit's installer (an
# older target's has no guard, or one that reads only its caller's devices; a rollback lands on one). It ends every account's free
# standbys and exits 0, or 3 with the devices still up named (as the install's refusal below). It changes nothing else.
if [ "$MODE" = devices ]; then
  [ "$(id -u)" -eq 0 ] || { echo "install.sh: --devices-check reads every account's devices: run it with sudo" >&2; exit 2; }
  WRAP=/usr/local/bin/frostline; RUN_ACCOUNT=$ACCOUNT; RUN_UID=$ACCOUNT_UID; RUN_STATE=$STATE
  stop_free_standbys || exit 3
  exit 0
fi
if [ "$MODE" = first-setup ]; then   # frostline update, after the installer it handed off to failed
  [ "$(id -u)" -eq 0 ] || { echo "install.sh: --first-setup-again starts other accounts' first setup: run it with sudo" >&2; exit 2; }
  # under the installers' own lock: an install that runs meanwhile owns the record. One that holds it past the wait
  # leaves the record for its own exit or sync
  open_install_lock || exit 0
  if ! flock -n "$install_lock"; then   # frostline update waits here: say on whom, never sit silent
    holder=$(install_lock_holder)
    printf 'install.sh: waiting for the install lock%s, up to 10 minutes\n' "${holder:+ (held by $holder)}" >&2
    flock -w 600 "$install_lock" || exit 0
  fi
  first_setup_again
  exit 0
fi
# --runtime VERSION --remove. Its phones first: one that rests after a `down`, ready for the next `up`, is Frostline's own and is ended; one that somebody uses
# refuses, with the command that ends it. Phones on another iOS are not touched. RUNTIME_DOCS_PY prints the sessions of the account's records that name
# the iOS; device_rows says which of them are up. The setup looks once more itself, at the files that processes have open.
RUNTIME_DOCS_PY='import json, os, sqlite3, sys
path = os.path.join(sys.argv[1], "control-socket/tap-state.sqlite")
if not os.path.exists(path):
    sys.exit(0)
db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
if not db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", ("session_docs",)).fetchone():
    sys.exit(0)
for (doc,) in db.execute("SELECT doc FROM session_docs"):
    try:
        s = json.loads(doc)
    except ValueError:
        continue
    if isinstance(s, dict) and isinstance(s.get("id"), str) and "runtime." + sys.argv[2] in str(s.get("variant") or "").split("+"):
        print(s["id"])'
remove_runtime() {
  local key accounts acct uid st member rows on kind d s up=''
  key=$(python3 -I -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import frostline_setup; print(frostline_setup.runtime_named(sys.argv[2]))' "$(dirname -- "$store_tool")" "$ADD_RUNTIME") || return 2
  WRAP=/usr/local/bin/frostline; RUN_ACCOUNT=$ACCOUNT; RUN_UID=$ACCOUNT_UID; RUN_STATE=$STATE
  accounts=$(guard_accounts) || { echo "install.sh: the accounts that have Frostline here could not be read, so their phones could not be looked at. Nothing was removed." >&2; return 1; }
  while IFS=$'\t' read -r acct uid st <&4; do
    member=member; [ "$acct" != "$RUN_ACCOUNT" ] || member=''
    on=$(as_user "$acct" timeout 30 python3 -I -c "$RUNTIME_DOCS_PY" "$st" "$key" 2>/dev/null | head -c 65536) || on=''
    [ -n "$on" ] || continue
    rows=$(device_rows "$acct" "$uid" "$st" $member)
    while read -r kind d s; do
      grep -qxF -- "$s" <<< "$on" || continue
      if [ "$kind" = free ]; then
        as_user "$acct" XDG_RUNTIME_DIR="/run/user/$uid" FROSTLINE_OUTPUT=json timeout 120 "$WRAP" --device "$d" down --session "$s" --only-unclaimed > /dev/null || true
      elif [ "$kind" = up ]; then up+="  as $acct:  frostline --device $d down"$'\n'; fi
    done <<< "$rows"
  done 4<<< "$accounts"
  if [ -n "$up" ]; then
    printf 'install.sh: iOS %s is in use, and nothing was removed. End its phones first, then run this again:\n%s' "$ADD_RUNTIME" "$up" >&2; return 3
  fi
  python3 -B "$store_tool" remove --key "$key" --prefix "$PREFIX"
}
# --runtime VERSION (frostline_setup.beside_command names it): `frostline setup --key VERSION` as root, in the shared store, and the derive that
# makes its launch inputs, both by the ACTIVE kit's own tools. Then every account that has a view of the store sees the new machine.json
# in its running namespace. No step of an install runs: no kit is unpacked, no core is held or started again, no phone is asked down.
if [ "$MODE" = runtime ]; then
  [ "$(id -u)" -eq 0 ] || { echo "install.sh: --runtime writes the store that every account reads: run it with sudo" >&2; exit 2; }
  store_tool=$(readlink -f -- "$PREFIX")/stack/tools/frostline_store.py store=$(cat /etc/frostline/store 2>/dev/null) || store=""
  [ -f "$store_tool" ] && [ -f "$store/machine.json" ] || { echo "install.sh: Frostline is not set up here yet: sudo bash install.sh --yes, then this again" >&2; exit 2; }
  # the default iOS and a name that the kit does not know are refused by the active kit's setup, which knows both, before anything is written
  python3 -I -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import frostline_setup; sys.exit(frostline_setup.beside(sys.argv[2]))' "$(dirname -- "$store_tool")" "$ADD_RUNTIME" || exit 2
  open_install_lock || exit 1
  if ! flock -n "$install_lock"; then
    holder=$(install_lock_holder)
    printf 'install.sh: a Frostline install or update is running%s: run this again when it has ended\n' "${holder:+ ($holder)}" >&2; exit 1
  fi
  if [ "$REMOVE" = 1 ]; then remove_runtime; exit; fi
  python3 -B "$store_tool" build --min-free-gb 10 -- --key "$ADD_RUNTIME" ${IMPORT_FROM:+--import-from "$IMPORT_FROM"} $([ "$FORCE" = 1 ] && echo --force) \
    | awk -v later="$PREWARM" '{ bare = $0; gsub(/\033\[[0-9;]*m/, "", bare) } bare ~ /^[{].*[}]$/ { next }
      later == 1 && bare ~ /^✓ iOS .* is (set up|ready)/ { skip = 1; next } skip && bare ~ /^( |$)/ { next } { skip = 0; print; fflush() }' || exit 1   # what to run next is said once, by the account's own setup below
  left=0
  views=$store.d; [ ! -f /etc/frostline/store-owner ] || views=${store%/*}.d   # a one-owner store lies in a closed folder, its view beside that
  # an account that left keeps no view: only who has Frostline here, or every folder when that cannot be read
  RUN_ACCOUNT=$ACCOUNT RUN_UID=$ACCOUNT_UID RUN_STATE=$STATE
  here=$(guard_accounts) && here=$(cut -f2 <<< "$here") || here=""
  for view in "$views"/*; do   # one folder an account, by its uid (UID.own beside it: what it published)
    uid=${view##*/}; case "$uid" in (*[!0-9]*) continue ;; esac
    [ -z "$here" ] || grep -qx -- "$uid" <<< "$here" || continue
    acct=$(id -nu -- "$uid" 2>/dev/null) || continue   # an account that is gone
    python3 -B "$store_tool" attach --uid "$uid" > /dev/null || { left=1; echo "install.sh: $acct does not see it yet: run this again, or restart the machine" >&2; }
  done
  # its first start, as the account: what the first `up --runtime` would do otherwise. A phone that is up stays up; the setup says so then
  if [ "$left" = 0 ] && [ "$PREWARM" = 1 ]; then as_account env FROSTLINE_OUTPUT=human /usr/local/bin/frostline setup --key "$ADD_RUNTIME" || left=1; fi
  exit "$left"
fi
user_ctl() { as_account DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$ACCOUNT_UID/bus" systemctl --user "$@"; }
# SEC-2425-r3 MED-2 (a team box): Ubuntu's cron and at open their PAM session through common-session-noninteractive, which has no
# pam_systemd, so a member's cron or at job ran in system.slice/cron.service: outside its own slice, its memory ceiling and user.slice's
# cap, where a global OOM kills other members' devices first. A pam-auth-update profile (the sanctioned way to add to the common-*
# files: no package's conffile is edited, so no cron upgrade is held) puts the session of a member's (uid 1000-59999, the arbiter's
# range) cron or at job in its own user-UID.slice; `required`: a job logind does not place does not run (pam_systemd skips logind when
# /run/systemd/seats is missing, which systemd-tmpfiles makes at sysinit before cron and atd start, and logind is bus-activated; or when
# the daemon itself already runs inside a session, which only root can start it in). Debian cron and atd only: cronie's PAM service is
# crond and systemd-cron has none, so preflight refuses a team box with either.
# Every other service and account (jobs that run as root or a system account, sudo, su, sshd, systemd-user) skips it. ROOT (the
# functions' first argument, "" on a box) is pam-auth-update's --root, for the tests.
# SEC-2489 F1: logind's SessionsMax (8192) is box-wide, and every member job is now a session, so a member that left thousands of them
# behind would get every other member's cron and at jobs refused. TEAM_CRON_SESSION (pam_exec, as root, around pam_systemd) refuses a
# member's cron or at job while the member holds TEAM_CRON_SESSIONS sessions (logind's own count, /run/systemd/users/UID, what sd-login
# reads), one job of the member at a time (a lock per member) so a burst of jobs cannot pass the count together; a job at the cap is
# refused before it waits for the lock. 64 sessions a member keeps a full team (99 members, 6336) well under logind's limit.
TEAM_CRON_GATE="pam_succeed_if.so quiet service in cron:atd uid >= 1000 uid < 60000"
TEAM_CRON_SESSION=/usr/local/libexec/frostline-team-cron-session
TEAM_CRON_SESSIONS=64
team_cron_profile() {
  printf '%s\n' "Name: Frostline team box: a member's cron and at jobs run in its own user slice (install.sh)" "Default: yes" \
    "Priority: 0" "Session-Type: Additional" "Session:" "	[success=ignore default=3]	$TEAM_CRON_GATE" \
    "	requisite	pam_exec.so quiet type=open_session $TEAM_CRON_SESSION begin" "	required	pam_systemd.so" \
    "	optional	pam_exec.so quiet type=open_session $TEAM_CRON_SESSION end"
}
# team_cron_session_script [ROOT]: the session check pam_exec runs as root (PAM_USER is the job's account, set by cron or atd). "begin"
# refuses a member at the cap at once (before and while it waits), else takes the member's lock and checks again under it; "end", after
# pam_systemd, releases the lock if it is still its own. A lock whose holder is gone is broken at once, one whose holder is already in
# a user slice (past pam_systemd: a member can stop its own new session there, SEC-2489-r3 N1) after 1 s, one older than 300 s too (a
# reused pid); two jobs breaking the same dead lock together can both pass, a bounded overshoot that the next count corrects. A job
# that waits 10 s for its member's lock is refused.
team_cron_session_script() {
  local s
  s=$(cat <<'EOF'
#!/bin/sh
# Frostline (install.sh): a team member's cron and at sessions, at most @CAP@ (SEC-2489 F1). begin runs before pam_systemd and end
# after it, both in the PAM process ($PPID). The lock is a symlink to that process's pid, so a dead holder's lock is broken at once.
u=$(id -u -- "$PAM_USER" 2>/dev/null) || exit 1
d='@ROOT@/run/frostline-team-cron'; f='@ROOT@/run/systemd/users/'$u; l=$d/$u
# brk: breaks the lock of holder $p, only while it is still that holder's (another waiter may have broken it and taken it already)
brk() { [ "$(readlink -- "$l" 2>/dev/null)" = "$p" ] && rm -f -- "$l"; }
full() { n=0; if [ -r "$f" ]; then set -- $(sed -n 's/^SESSIONS=//p' "$f"); n=$#; fi; [ "$n" -ge @CAP@ ]; }
case "$1" in (end) [ "$(readlink -- "$l" 2>/dev/null)" = "$PPID" ] && rm -f -- "$l"; exit 0 ;; (begin) ;; (*) exit 1 ;; esac
full && exit 1
mkdir -p -m 0700 -- "$d" || exit 1
i=0
until ln -sT -- "$PPID" "$l" 2>/dev/null; do
  full && exit 1
  if p=$(readlink -- "$l" 2>/dev/null); then
    if ! kill -0 "$p" 2>/dev/null; then brk; continue; fi
    # a holder already in a user slice is past pam_systemd, its session counted (or a reused pid): the lock guards nothing (SEC-2489-r3)
    if [ "$i" -ge 5 ]; then cg=; { read -r cg < "@ROOT@/proc/$p/cgroup"; } 2>/dev/null; case $cg in (*/user.slice/*) brk; continue ;; esac; fi
    if [ "$i" -eq 0 ] && t=$(stat -c %Y -- "$l" 2>/dev/null) && [ $(( $(date +%s) - t )) -gt 300 ]; then brk; continue; fi
  fi
  i=$((i + 1)); [ "$i" -le 50 ] || exit 1; sleep 0.2
done
full && { rm -f -- "$l"; exit 1; }
exit 0
EOF
)
  s=${s//@ROOT@/"${1:-}"}; s=${s//@CAP@/"$TEAM_CRON_SESSIONS"}
  printf '%s\n' "$s"
}
# team_cron_in_force FILE: the profile's session lines are in FILE, together and as written
team_cron_in_force() {
  local want
  want=$(team_cron_profile | awk 'f { $1 = $1; print "session " $0 } /^Session:/ { f = 1 }')
  [ "$(awk -v g="$TEAM_CRON_GATE" -v n="$(printf '%s\n' "$want" | wc -l)" 'c >= n { exit } c { $1 = $1; print; c++; next }
    $1 == "session" && index($0, g) { $1 = $1; print; c = 1 }' "$1" 2>/dev/null)" = "$want" ]
}
# team_cron_pam ARG...: pam-auth-update, waiting out debconf's lock (unattended-upgrades, another package's postinst) for up to 10 min,
# as long as the package steps wait for dpkg's lock
team_cron_pam() {
  local out i
  for i in $(seq 120); do
    out=$(DEBIAN_FRONTEND=noninteractive pam-auth-update "$@" 2>&1) && { [ -z "$out" ] || printf '%s\n' "$out"; return 0; }
    case "$out" in (*"locked by another process"*) sleep 5 ;; (*) printf '%s\n' "$out"; return 1 ;; esac
  done
  printf '%s\n' "$out"; return 1
}
# team_cron_ready [ROOT]: what keeps the profile from working, said, or nothing (preflight runs it, before any change)
team_cron_ready() {
  local r=${1:-} s bad=""
  command -v pam-auth-update >/dev/null || { echo "pam-auth-update is missing: sudo apt-get install libpam-runtime, then run this installer again"; return 1; }
  for s in cron atd; do   # a PAM file that skips the noninteractive session never reaches the profile
    [ -f "$r/etc/pam.d/$s" ] || continue
    grep -qE '^[[:space:]]*(@include|session[[:space:]]+(include|substack))[[:space:]]+common-session-noninteractive([[:space:]]|$)' "$r/etc/pam.d/$s" \
      || bad+="${bad:+ }/etc/pam.d/$s"
  done
  if [ -e "$r/etc/pam.d/crond" ] || [ -e "$r/lib/systemd/system-generators/systemd-crontab-generator" ] || [ -e "$r/usr/lib/systemd/system-generators/systemd-crontab-generator" ]; then
    echo "this box runs cronie or systemd-cron, which a member's job does not reach Frostline's profile through: a team box runs Debian's cron (sudo apt-get install cron), then this installer again"
    return 1
  fi
  [ -z "$bad" ] || { echo "$bad does not include common-session-noninteractive, so a member's job there is not placed in its slice: put the package's line back (@include common-session-noninteractive), then run this installer again"; return 1; }
}
team_cron() {   # team_cron [ROOT]
  local r=${1:-} p
  p="$r/usr/share/pam-configs/frostline-team-cron"
  team_cron_ready "$r" || return 1
  if [ "$(cat -- "$r$TEAM_CRON_SESSION" 2>/dev/null)" != "$(team_cron_session_script "$r")" ]; then
    mkdir -p -- "$r${TEAM_CRON_SESSION%/*}" && team_cron_session_script "$r" > "$r$TEAM_CRON_SESSION.new" \
      && chmod 0755 -- "$r$TEAM_CRON_SESSION.new" && mv -f -- "$r$TEAM_CRON_SESSION.new" "$r$TEAM_CRON_SESSION" \
      || { rm -f -- "$r$TEAM_CRON_SESSION.new"; return 1; }
  fi
  # pam-auth-update reads every file in its folder but one whose name ends in ~: a half-written profile is never one
  team_cron_profile > "$p.new~" && chmod 0644 -- "$p.new~" && mv -f -- "$p.new~" "$p" || { rm -f -- "$p.new~"; return 1; }
  team_cron_pam --enable frostline-team-cron ${r:+--root "$r"} || return 1
  # pam-auth-update leaves all the common-* files as they are, and exits 0, when any of them was edited by hand inside its block
  team_cron_in_force "$r/etc/pam.d/common-session-noninteractive" && return 0
  echo "a /etc/pam.d/common-* file was edited by hand inside pam-auth-update's block (or its saved state in /var/lib/pam is missing)," \
    "so pam-auth-update changed none of them and a member's cron and at jobs still run outside its slice. Move those edits into a" \
    "profile in /usr/share/pam-configs (or below the '# end of pam-auth-update config' line), then run sudo pam-auth-update --enable" \
    "frostline-team-cron --force (it writes every common-* file again from the profiles, and hand edits inside the block are lost)," \
    "then this installer again"
  return 1
}
team_cron_off() {   # team_cron_off [ROOT]
  local r=${1:-} p
  p="$r/usr/share/pam-configs/frostline-team-cron"
  if [ ! -e "$p" ]; then rm -rf -- "$r$TEAM_CRON_SESSION" "$r/run/frostline-team-cron"; return 0; fi
  team_cron_pam --remove frostline-team-cron ${r:+--root "$r"} || return 1
  if grep -qF "$TEAM_CRON_GATE" "$r/etc/pam.d/common-session-noninteractive" "$r/etc/pam.d/common-session" 2>/dev/null; then
    echo "a /etc/pam.d/common-* file was edited by hand, so pam-auth-update did not take Frostline's lines out; $p stays. Move the" \
      "hand edits into a profile, then run sudo pam-auth-update --remove frostline-team-cron --force and remove $p"
    return 1
  fi
  rm -rf -- "$p" "$r$TEAM_CRON_SESSION" "$r/run/frostline-team-cron"
}
# team_cron_left [CGROUP_DIR]: what cron or at started for members before this install (the installer prints it as a WARN)
team_cron_left() {
  local cg=${1:-/sys/fs/cgroup/system.slice} s p u n=0 names=""
  for s in cron atd; do   # what started before this install stays where it is until it ends; no process ids of others
    [ -r "$cg/$s.service/cgroup.procs" ] || continue
    while read -r p; do
      u=$(stat -c %u -- "/proc/$p" 2>/dev/null) || continue
      [ "$u" -ge 1000 ] && [ "$u" -lt 60000 ] || continue
      n=$((n + 1)); u=$(id -nu -- "$u" 2>/dev/null || echo "uid $u")
      case " $names " in (*" $u "*) ;; (*) names+="${names:+, }$u" ;; esac
    done < "$cg/$s.service/cgroup.procs"
  done
  [ "$n" = 0 ] || echo "$n process(es) of $names started by cron or at before this install run outside their slice until they end"
}
# the box's old service-user layout (4.38 and older): the facts that mean this install moves it. See "5. the service-user layout".
OLD_LAYOUT=0
if [ -e /etc/frostline/user ] || [ -e /etc/sudoers.d/frostline ] || [ -e /etc/systemd/system/frostline-core.service ]; then OLD_LAYOUT=1; fi
# A 4.38 team box (that layout and the group frostline-users), or one whose team move by an older installer started and stopped (its
# plan and started marker outlive the files above): alpha-4.38.33's installer moves it to per-member state, and this kit no longer carries
# that move. Preflight refuses it below, before any change.
OLD_TEAM=0
if { [ "$OLD_LAYOUT" = 1 ] && getent group frostline-users >/dev/null 2>&1; } \
   || { [ -f /etc/frostline/team-migration.started ] && [ -f /etc/frostline/team-migration.json ]; }; then OLD_TEAM=1; fi
# uninstall_account: the account's own Frostline stops and its user units go. Its devices first (the app units and their helper
# scopes, the shared-cache device too), then each unit by itself: `systemctl disable --now A B C` is all or nothing, and one name
# this layout never had (frostline-ns.service) left every unit enabled and the core running with its unit file gone (first-hour,
# fresh VM 12-11). What stays is named, with where docs/install.md removes it.
ACCOUNT_UNITS='frostline-core.socket frostline-core.service frostline-gc.timer frostline-gc.service frostline-readahead.service
  frostline-serve.service frostline-mcp-broker.socket frostline-mcp-broker.service frostline-forward-broker.socket frostline-forward-broker.service'
uninstall_account() {
  local u left others
  others=$(others_here "$ACCOUNT_UID" 2>/dev/null | cut -f1 | paste -sd, -) || others='other accounts (they could not be read)'
  user_ctl stop 'ios-linux-app-*.service' 'frostline-helper-*.scope' >/dev/null 2>&1 || true
  for u in $ACCOUNT_UNITS; do user_ctl disable --now "$u" >/dev/null 2>&1 || true; done
  user_ctl kill frostline-core.service >/dev/null 2>&1 || true   # KillMode=process: a stop leaves its workers (readahead, a supervisor) running
  # the unit files are the machine's: they go with the last account that has Frostline
  [ -n "$others" ] || for u in $ACCOUNT_UNITS; do rm -f "/etc/systemd/user/$u"; done
  # the hold of an install that did not finish keeps every account's core off a half-switched kit
  if [ -z "$others" ]; then rm -f /etc/frostline/core-switch.lock
  elif [ -e /etc/frostline/core-switch.lock ]; then echo "install.sh: the last install here did not finish, and nobody's phones start until one does: ${others//,/, } can run it again"; fi
  user_ctl daemon-reload >/dev/null 2>&1 || true
  left=$(user_ctl list-units --no-legend --plain --state=active 'frostline-*' 'ios-linux-app-*' 2>/dev/null | awk '{printf "%s ", $1}') || left=''
  if [ -n "$others" ]; then echo "install.sh: $ACCOUNT's devices are stopped and its Frostline user units are off; the unit files stay for ${others//,/, }"
    # the shared parts go under a running core of the others otherwise: MEASURED 2026-12-29, no device could start for them after it
    echo "install.sh: Frostline stays on this machine for ${others//,/, }: leave the shared parts alone (the kits, the store, /etc/frostline, the service frostline-nsd), their devices need them"
  else echo "install.sh: $ACCOUNT's devices are stopped and its Frostline user units removed"; fi
  [ -z "$left" ] || echo "install.sh: still running for $ACCOUNT: $left(systemctl --user stop them as $ACCOUNT)"
  if [ -n "$others" ]; then
    echo "install.sh: what is $ACCOUNT's alone stays too; docs/install.md \"While another account keeps Frostline\" removes it: your view of the store and its root service frostline-store@$ACCOUNT_UID," \
      "your state ($STATE: parts are read-only, remove it with sudo) and lingering for $ACCOUNT."
    return 0
  fi
  echo "install.sh: these stay; docs/install.md \"Uninstall\" removes them: the root services frostline-nsd and frostline-store@$ACCOUNT_UID," \
    "/etc/frostline (with the warm pool's policy folder pool/), the kits ($PREFIX, ${PREFIX}-kits), the compiler lane copy (/opt/frostline-toolchain), the shared store (/var/lib/frostline-store*), your state ($STATE: parts are" \
    "read-only, remove it with sudo), /usr/local/bin/frostline, /etc/sysctl.d/*frostline*.conf, the resource usage files" \
    "(/etc/systemd/system/{user-.slice,user@.service,session-.scope}.d/90-frostline-private-usage.conf," \
    "/etc/dbus-1/system.d/frostline-private-usage.conf), lingering for $ACCOUNT and the account frostline-extract."
}
if [ "$MODE" = uninstall ]; then
  [ "$(id -u)" = 0 ] || { echo "install.sh --uninstall must run as root: sudo bash install.sh --uninstall" >&2; exit 2; }
  if ! open_install_lock; then exit 1; fi
  if ! flock -n "$install_lock"; then
    holder=$(install_lock_holder)
    printf 'install.sh: a Frostline install or update is running%s: uninstall when it has ended\n' "${holder:+ ($holder)}" >&2
    exit 1
  fi
  uninstall_account
  # a team box's profile is the box's, not the account's: it goes only when the box is no team box any more
  [ -f /etc/frostline/team.json ] || team_cron_off || echo "install.sh: the team box's cron profile could not be removed (above)" >&2
  exit 0
fi
# run from the installed kit (PREFIX/install/install.sh), to add to it or to resume: that kit
if [ -z "$KIT" ] && [ "$(realpath -q -- "$(dirname "$0")")" = "$(realpath -q -- "$PREFIX/install")" ]; then KIT=$(realpath -- "$PREFIX"); fi
if [ -z "$KIT" ] && [ -n "$KIT_PIN_SHA256" ]; then   # a release installer: its own kit, never another one beside it
  KIT="$(dirname "$0")/$KIT_PIN_NAME"
elif [ -z "$KIT" ]; then   # the newest kit next to this script (any other: --kit)
  KIT=$(ls -t -- "$(dirname "$0")"/frostline-kit-*.tar{,.zst} 2>/dev/null | head -1 || true)
fi

# ---- output: one line per step; details in the log ----------------------------------------------------------------
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-}" != dumb ]; then G=$'\e[32m'; R=$'\e[31m'; Y=$'\e[33m'; D=$'\e[2m'; B=$'\e[1m'; N=$'\e[0m'; else G=; R=; Y=; D=; B=; N=; fi
case "${LANG:-}${LC_ALL:-}" in (*UTF-8*|*utf8*) OKM='✓'; BADM='✗'; WARNM='!';; (*) OKM='+'; BADM='x'; WARNM='!';; esac
LOG=/var/log/frostline-install.log
if [ "$MODE" = install ] && [ "$(id -u)" -ne 0 ]; then echo "install.sh: run it with sudo: sudo $0 $*" >&2; exit 2; fi

# team_add_command ACCOUNT: the command that takes it into the team of this machine, whole. `team add` names in its invite the address
# that the members' services listen on: the administrator's in serve-listen, else the tailnet's. Where that is 127.0.0.1 alone (a laptop
# comes over ssh), it ends with 2 and changes nothing unless --host says so.
team_add_command() {
  local listen=""
  [ ! -r "${TEAM_JSON%/*}/serve-listen" ] || read -r listen < "${TEAM_JSON%/*}/serve-listen" || true
  [ -n "$listen" ] || listen=$(ip -o addr show 2>/dev/null | awk '$2 ~ /^tailscale/ && $4 ~ /^(100[.]|fd7a:115c:a1e0:)/ { sub("/.*", "", $4); print $4; exit }') || true
  case "$listen" in (""|127.*|::1) echo "sudo frostline team add $1 --host 127.0.0.1" ;; (*) echo "sudo frostline team add $1" ;; esac
}
# store_owner [RECORD]: the uid that a one-owner store belongs to (frostline_store_mode.py), or nothing on a shared machine; 1, said, when
# the record is there and names nobody.
store_owner() {
  local record=${1:-/etc/frostline/store-owner}
  [ -e "$record" ] || return 0
  python3 -I -c 'import json, sys
uid = json.load(open(sys.argv[1]))["uid"]
sys.exit(0 if type(uid) is int and uid > 0 and not print(uid) else 1)' "$record" 2>/dev/null \
    || { echo "install.sh: $record cannot be read, so whose Frostline this machine has is not known. Nothing was changed." >&2; return 1; }
}
if [ "$MODE" = install ]; then
  one=$(store_owner) || exit 1
  if [ -n "$one" ] && { [ "$one" != "$ACCOUNT_UID" ] || [ "$TEAM" = 1 ]; }; then
    echo "  ${R}${BADM}${N} ${B}Frostline on this machine is for one account, $(id -nu -- "$one" 2>/dev/null || echo "uid $one")${N}: its disk cannot show the store to several. Nothing was changed."
    echo "    ${D}Next:${N} install on a machine of its own for $([ "$TEAM" = 1 ] && echo "a team" || echo "$ACCOUNT")   (canon/docs/DEV-BOX.md, \"A container\")"
    exit 1
  fi
fi
# On a team machine an account outside the team starts no phone (the arbiter refuses it), so its own install says what gives it a place.
# One that has Frostline here already goes on: this is its update.
if [ "$MODE" = install ] && [ -f "$TEAM_JSON" ] && members=$(python3 -I -c "$TEAM_MEMBERS_PY" "$TEAM_JSON" 2>/dev/null) \
   && ! grep -qxF -- "$ACCOUNT" <<< "$members" && [ ! -L "$ACCOUNT_HOME/.config/systemd/user/sockets.target.wants/frostline-core.socket" ]; then
  echo "  ${R}${BADM}${N} ${B}$ACCOUNT is not on this machine's team${N}. Nothing was changed."
  echo "    ${D}Next:${N} $(team_add_command "$ACCOUNT")   (docs/team.md)"
  exit 1
fi

# The state, wrappers and units are host-wide: one installer at a time.
if [ "$MODE" = install ]; then
  open_install_lock || exit 1
  if ! flock -n "$install_lock"; then
    holder=$(install_lock_holder)
    printf 'install.sh: another Frostline install or update is already running%s\n' "${holder:+ ($holder)}" >&2
    exit 1
  fi
fi
# The folder of the log is not root's alone (Ubuntu's /var/log is root:syslog 0775, not sticky): that group can rename, link or
# replace any name in it, root's own folders included, at any moment. So root never opens a name there: it makes the log in a
# fresh folder of its own (mode 0700), entered by its inode, and renames it onto the name (a rename replaces whatever sits there,
# a link, a FIFO or a device, without opening or following it). It then checks on the open descriptor that it is the plain
# root-owned file of that name, and from then on writes only through the descriptor: a name changed later reaches nothing.
# Nothing root runs or reads back lives there: the background package job keeps its output and status in WORK, a private mktemp
# folder under /run (on_exit removes it). canon4.35.2 (review): the fallback log is a fresh mktemp file, never a fixed /tmp name.
open_log() {   # open_log PATH VAR: VAR names a descriptor appending to PATH, a new root-owned plain file; 1 when it is not
  local p=$1 fd="" got want d here=$PWD
  want="$(realpath -e -- "$(dirname -- "$p")" 2>/dev/null)/$(basename -- "$p")"   # a linked folder above is the box's own layout
  d=$(mktemp -d -- "$(dirname -- "$want")/.frostline-log.XXXXXXXX" 2>/dev/null) || return 1
  # from here on by its inode: a rename of the folder, or a link put in its place, changes nothing; a folder swapped in before root
  # went in is not root's own, empty and 0700, and is refused
  if builtin cd -- "$d" 2>/dev/null && [ "$(stat -c '%u %a' -- . 2>/dev/null)" = "$EUID 700" ] && [ -z "$(ls -A -- . 2>/dev/null)" ]; then
    { exec {fd}>>new; } 2>/dev/null && mv -fT -- new "$want" 2>/dev/null || { [ -z "$fd" ] || exec {fd}>&-; fd=""; }
    rm -f -- new
  fi
  builtin cd -- "$here" || true
  rmdir -- "$d" 2>/dev/null || true   # a folder put in its place is someone else's and empty: left alone when not
  [ -n "$fd" ] || return 1
  got=$(readlink -- "/proc/$$/fd/$fd" 2>/dev/null || true)
  if [ "$got" != "$want" ] || [ "$(stat -L -c '%u %h %s %F' -- "/proc/$$/fd/$fd" 2>/dev/null)" != "$EUID 1 0 regular empty file" ]; then   # root's, when root installs
    exec {fd}>&-; return 1
  fi
  printf -v "$2" '%s' "$fd"
}
# What an installer that was killed left behind goes, about 1 GB each time. No other installer runs beside this one (the install lock), but
# another `frostline update` may be making its copy right now, before it asks for that lock: a copy goes only when it is over an hour old.
broken_off_goes() {   # broken_off_goes KITS COPIES
  local d
  for d in "$1"/*.partial "$2"/frostline-update.???????? "$2"/frostline-kit.????????; do
    [ -d "$d" ] && [ ! -L "$d" ] && [ -O "$d" ] || continue
    case "$d" in (*.partial) ;; (*) [ -n "$(find "$d" -maxdepth 0 -mmin +60)" ] || continue ;; esac
    rm -rf -- "$d" && log "left behind by an install that did not finish, removed: $d" || :   # one that stays is only room: rm has said it
  done
}
KIT_COPY_DIR=""; PHASE=""; CORE_HELD=0   # on_exit reads them: never a value the caller's environment brought
trap on_exit EXIT
WORK=/dev/null; LOGFD=""
if [ "$MODE" = install ]; then
  if ! open_log "$LOG" LOGFD; then LOGDIR=$(mktemp -d /tmp/frostline-install.XXXXXXXX) && LOG=$LOGDIR/install.log && open_log "$LOG" LOGFD || LOG=/dev/null; fi
  WORK=$(mktemp -d /run/frostline-install.XXXXXXXX) || { echo "install.sh: no private folder under /run" >&2; exit 1; }
else LOG=/dev/null; fi
[ -n "$LOGFD" ] || exec {LOGFD}>>/dev/null
T0=$(date +%s)
FAIL=0; WOULD=0; WARNS=()
log()  { printf '%s %s\n' "$(date +%H:%M:%S)" "$*" >&"$LOGFD"; }
# onboarding 12-16: setup printed its Next hints mid-install (two minutes before the end), and the store build its raw JSON answer.
# A step the installer runs keeps both in the log only: the closing Next block below is the one, printed once, at the end. The
# Next, Or and Hint lines are also held in $WORK/held-next: a step that FAILS prints them (held_next), as its own fix comes before the
# installer's generic one.
hints_to_log() { local held=/dev/null; [ ! -d "$WORK" ] || { held=$WORK/held-next; : > "$held"; }; awk -v to="/dev/fd/$LOGFD" -v held="$held" '
  /^  (Next|Or|Hint):/ { skip = 1; print >> to; print >> held; next } skip && /^      / { print >> to; print >> held; next }
  { skip = 0 } /^[{].*[}]$/ { print >> to; next } { print; fflush() }'; }
held_next() { cat -- "$WORK/held-next" 2>/dev/null || true; }
# The self-test is `frostline doctor`: its JSON goes to the log, the failed checks to the terminal as sentences ($WORK/selftest: doit prints it).
SELFTEST_PY='
import json, sys
try:
    with open(sys.argv[1]) as f:
        d = json.loads(f.read().strip().splitlines()[-1])
except (OSError, ValueError, IndexError):
    d = {}
rows = [c for c in d.get("checks") or [] if c.get("status") == "fail"]
for c in rows:
    print("%s: %s" % (c.get("name"), " ".join(str(c.get("saw")).split())[:300]))
if not rows:
    print(" ".join(str(d.get("message") or "frostline doctor gave no answer").split())[:300])
with open(sys.argv[2], "w") as f:
    f.write((rows and rows[0].get("fix") or "frostline doctor   (it names what failed)") + "\n")
if rows and all(c.get("name") in ("disk", "disk floor") for c in rows):   # only the room: nothing the kit did, and nothing the kit before would mend
    with open(sys.argv[3], "w") as f:
        f.write(" ".join(str(rows[-1].get("saw")).split())[:300] + "\n")
'
# What setup noted of the first start of the kit that is in (frostline_setup.prewarm). "failed": why it did not reach the home screen, nothing
# otherwise; "slow": the same, when it only ran out of time. "worked": "yes" when one did; nothing when none was made, ran out of time, or
# found no place.
FIRST_START_PY='
import json, sys
state, prefix, asked = sys.argv[1:]
try:
    with open(state + "/prewarm-core.json") as f, open(prefix + "/stack/KIT-FILES.json") as g:
        noted, kit = json.load(f), json.load(g).get("content_sha256")
        failed, worked = noted.get("failed"), noted.get("kits")
except (OSError, ValueError, AttributeError):
    sys.exit()
if asked == "worked":
    print("yes" if kit and isinstance(worked, list) and kit in worked else "")
elif isinstance(failed, dict) and kit and failed.get("kit") == kit and (asked == "failed" or failed.get("slow")):
    print(" ".join(str(failed.get("why")).split())[:300])
'
first_start() { as_account python3 -I -c "$FIRST_START_PY" "$STATE" "$PREFIX" "$1" 2>/dev/null | tr -cd '[:print:]'; }   # first_start failed|slow|worked
selftest() {
  local rc=0 said
  rm -f -- "$WORK/selftest" "$WORK/selftest.fix" "$WORK/selftest.room" "$WORK/selftest.slow"
  as_account "$WRAP" doctor --json > "$WORK/doctor" || rc=$?
  cat -- "$WORK/doctor"
  [ "$rc" = 0 ] || python3 -I -c "$SELFTEST_PY" "$WORK/doctor" "$WORK/selftest.fix" "$WORK/selftest.room" > "$WORK/selftest"
  # Only with a kit to go back to, also when this one is installed a second time, and only the start this install made.
  # MEASURED 12-23: a kit none of whose phones started was "installed".
  if [ "$rc" = 0 ] && [ "${PREWARM:-1}" = 1 ] && [ -f "$KITS/prev/stack/KIT-FILES.json" ]; then
    said=$(first_start failed)
    if [ -n "$said" ]; then
      rc=1; echo "$said" > "$WORK/selftest"; echo "frostline up settings   (it says what stops it)" > "$WORK/selftest.fix"
      first_start slow > "$WORK/selftest.slow"
    fi
  fi
  return "$rc"
}
# selftest_end: the last lines of an install whose self-test failed: what failed, the fix, and as the very last one the way back. No way
# back from a rollback (its previous kit is the one just left), nor to a kit from before per-user cores. A disk that is too full is no
# fault of the kit: the last line is what makes room.
selftest_end() {
  local what="its self-test failed"
  [ ! -s "$WORK/selftest.slow" ] || what="no phone has started on it yet"   # the machine's fault or the kit's: nobody knows yet
  if [ -s "$WORK/selftest.room" ]; then
    printf '  %s%s%s %sThe kit is in, but no phone starts until the disk has room:%s %s\n' "$R" "$BADM" "$N" "$B" "$N" "$(cat -- "$WORK/selftest.room")"
    printf '    %sNext:%s    %s\n' "$D" "$N" "$(cat -- "$WORK/selftest.fix")"
    return 0
  fi
  printf '  %s%s%s %sThe kit is in, but %s:%s %s\n' "$R" "$BADM" "$N" "$B" "$what" "$N" "$(head -n 1 -- "$WORK/selftest" 2>/dev/null || echo "see $LOG")"
  printf '    %sNext:%s    %s\n' "$D" "$N" "$(cat -- "$WORK/selftest.fix" 2>/dev/null || echo "frostline doctor")"
  if [ "$OLD_LAYOUT" != 1 ] && [ "${KIT_DIR:-0}" != 1 ] && [ -f "$KITS/prev/stack/tools/frostline_nsd.py" ]; then
    printf '    %sGo back:%s frostline update --rollback\n' "$D" "$N"
  elif [ "$OLD_LAYOUT" = 1 ]; then echo "    Do not roll back: the previous kit predates per-user cores."; fi
}
say()  { # say STATUS NAME DETAIL: OK lines only with -v or --check; WARN/FAIL always
  log "$1 $2 ${3:-}"
  case "$1" in
    OK)   [ "$VERBOSE" = 1 ] || [ "$MODE" = check ] && printf '  %s%s%s %-30s %s%s%s\n' "$G" "$OKM" "$N" "$2" "$D" "${3:-}" "$N"; true ;;
    INFO) [ "$VERBOSE" = 1 ] || [ "$MODE" = check ] && printf '  %s·%s %-30s %s%s%s\n' "$D" "$N" "$2" "$D" "${3:-}" "$N"; true ;;
    WARN) printf '  %s%s%s %-30s %s\n' "$Y" "$WARNM" "$N" "$2" "${3:-}"; WARNS+=("$2${3:+: $3}") ;;
    FAIL) printf '  %s%s%s %-30s %s\n' "$R" "$BADM" "$N" "$2" "${3:-}" ;;
    WOULD) printf '  %s→%s %-30s %s%s%s\n' "$D" "$N" "$2" "$D" "${3:-}" "$N" ;;
  esac
}
ok()   { say OK "$1" "${2:-}"; }
bad()  { say FAIL "$1" "${2:-}"; FAIL=$((FAIL+1)); }
would(){ say WOULD "$1" "${2:-}"; WOULD=$((WOULD+1)); }
warn() { say WARN "$1" "${2:-}"; }
warn_summary() { # the install's warnings again at its end: a WARN mid-install scrolls past, and the exit is 0.
  # Control bytes are dropped.
  [ "${#WARNS[@]}" -gt 0 ] || return 0
  echo "  ${Y}${WARNM}${N} ${B}Warnings${N}  ${D}(also in the log: $LOG)${N}"
  printf '%s\n' "${WARNS[@]}" | LC_ALL=C tr -d '\000-\011\013-\037\177' | awk '!seen[$0]++ { print "      " $0 }'
}
PHASE=preflight
# Founder rule (no silent install step). MEASURED 12-14, fresh VM in a pseudo-terminal: a step printed nothing until it ended
# (package lists 14 s, the account's views 24 s). On a terminal, the running step's line shows the time spent, redrawn every
# second, with DOIT_EST ("usually about 25 s") when the step has one; tick_stop ends the redraw by the PID tick_start started,
# and the redraw ends by itself once the shell that started it is gone (set -e, a doit_soft subshell's exit).
# KILL, not TERM: bash runs the installer's EXIT trap in a child that TERM ends right after the fork, so a step of a few
# milliseconds deleted the installer's private folder (3 of 3 fresh VMs, 12-22: raw bash errors, packages after setup).
TICK=
doit_tick() { while kill -0 "$4" 2>/dev/null; do printf '\r\033[K  %s%s%s %-30s %s%ss%s%s' "$D" "…" "$N" "$1" "$D" "$(( $(date +%s) - $2 ))" "${3:+  ($3)}" "$N"; sleep 1; done; }
tick_start() { local me=$BASHPID; TICK=; if [ "$VERBOSE" != 1 ] && { [ -t 1 ] || [ "$ON_TERMINAL" = 1 ]; }; then doit_tick "$1" "$(date +%s)" "${DOIT_EST:-}" "$me" & TICK=$!; fi; return 0; }
tick_stop() { [ -n "$TICK" ] || return 0; kill -KILL "$TICK" 2>/dev/null || true; wait "$TICK" 2>/dev/null || true; TICK=; printf '\r\033[K'; }
doit() { # doit "what" cmd...: in the install phase run it (output to the log) and print one line; else report
  local d="$1"; shift
  if [ "$PHASE" != apply ]; then if [ "$VERBOSE" = 1 ]; then would "$d" "$*"; else would "$d"; fi; return 0; fi
  local t=$(date +%s); log "RUN $d: $*"
  tick_start "$d"
  if [ "$VERBOSE" = 1 ]; then "$@" 2>&1 | tee -a "/dev/fd/$LOGFD"; rc=${PIPESTATUS[0]}; else "$@" >&"$LOGFD" 2>&1; rc=$?; fi
  tick_stop
  if [ "$rc" = 0 ]; then printf '  %s%s%s %-30s %s%ss%s\n' "$G" "$OKM" "$N" "$d" "$D" "$(( $(date +%s) - t ))" "$N"
  else printf '  %s%s%s %s\n' "$R" "$BADM" "$N" "$d"
       if [ -s "${DOIT_SAID:-}" ]; then sed 's/^/      /' -- "$DOIT_SAID"; else tail -n 8 "/dev/fd/$LOGFD" | sed 's/^/      /'; fi   # DOIT_SAID: the step's own words
       printf '    %sLog:%s %s\n    %sNext:%s %s\n' "$D" "$N" "$LOG" "$D" "$N" "${DOIT_NEXT:-fix the error above, then run the same install command again (it resumes)}"; exit "${DOIT_RC:-1}"; fi
}
doit_soft() { ( doit "$@" ) || SELFTEST_FAILED=1; }   # doit "what" cmd...: a failure is printed as doit prints it, and the install goes on
# canon4.35.2 (review): stop the background shared-cache job named in the service user's holder file. The file is read with
# O_NOFOLLOW (a regular file only); the PID is pinned with a pidfd first, then checked (the service user's frostline.py
# _cache-build), then signalled through the pidfd: a PID reused after the check is never hit. Exit 0 when there is nothing to stop.
# The versioned-kit switch (root ruling 9). adopt PREFIX KITS ID: an unversioned PREFIX directory becomes KITS/ID and
# PREFIX a link to it. activate PREFIX KITS ID: KITS/ID.partial (just unpacked) becomes KITS/ID, the active kit is
# remembered as KITS/prev, and PREFIX is flipped to KITS/ID in one rename. prune PREFIX KITS KEEP_PREV: every other kit
# directory that no process uses (exe, cwd, root, an open file, a mapping, or FROSTLINE_HOME in its environment) is
# removed; one in use is kept for a later install. Prints one JSON line.
KIT_SWITCH_PY='
import ctypes, json, os, pwd, re, shutil, stat, sys, tempfile

# REVIEW-1430: every path this helper trusts is checked, never assumed.
#   - names: PREFIX matches PATH_RE (absolute, no whitespace, globs, quotes, "&" or backslash), kit basenames NAME_RE;
#   - KITS and every kit directory: a real directory (lstat: never a link), owned by OWNER (root: install.sh passes 0),
#     not writable by group or others, and KITS is its own canonical path;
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

# on_disk: everything written under path is on the disk before a name leads to it. A rename can reach the disk before the files it names:
# MEASURED 12-23 (ext4, the power cut 9 s after a switch), PREFIX led to the new kit and 1915 of its 1953 files were empty. Every frostline
# command then said nothing and ended 0, the rollback too, and the installer refused the prefix. One flush of the file system
# (2.8 s there, for the 257 MB just unpacked), because a flush of each file is one journal commit for each of them.
def on_disk(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if ctypes.CDLL(None, use_errno=True).syncfs(fd) != 0:
            fail("%s could not be written to the disk: %s" % (path, os.strerror(ctypes.get_errno())))
    finally:
        os.close(fd)

# no_release: a kit that says it is none (a clone under trial, clone_on_phone.py). While a release is the way back it stays the way back:
# a second trial, or an update from one, would else prune the only release on the machine
def no_release(kit):
    try:
        with open(os.path.join(kit, "stack", "KIT-RELEASE.json"), "rb") as f:
            return "not_a_release" in json.load(f)
    except (OSError, ValueError, TypeError):
        return False

# release: a whole kit that does not say it is none. What a clean-up or a power cut left of one is no way back
def release(kit):
    try:
        with open(os.path.join(kit, "stack", "KIT-FILES.json"), "rb") as f:
            files = json.load(f)["files"]
        return bool(files) and all(os.path.lexists(os.path.join(kit, name)) for name in files) and not no_release(kit)
    except (OSError, ValueError, TypeError, KeyError):
        return False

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

def mounted(root):
    """whether anything is mounted at or below root (mount points as /proc/self/mountinfo spells them)"""
    with open("/proc/self/mountinfo", "rb") as f:
        rows = f.read().decode(errors="surrogateescape").splitlines()
    for row in rows:
        point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), row.split()[4])
        if under(point, root):
            return True
    return False

def describe(pid):
    """PID, account and command name of a process, as far as they can still be read. Any account names its own process
    (prctl PR_SET_NAME, 15 bytes): what is not printable is said as ?, so the install output root reads carries no terminal control
    (SEC-3499-delta D1)"""
    try:
        with open("/proc/%d/comm" % pid, "rb") as f:
            comm = "".join(ch if ch.isprintable() else "?" for ch in f.read(64).decode(errors="replace").strip())
        uid = os.stat("/proc/%d" % pid).st_uid
    except OSError:
        return "PID %d, ended since" % pid
    try:
        account = pwd.getpwuid(uid).pw_name
    except KeyError:
        account = str(uid)
    return "PID %d %s of %s" % (pid, comm, account)

cmd = sys.argv[1]
out = {"cmd": cmd, "ok": True}
if cmd == "kits":            # kits KITS OWNER: check (and make, 0755) the kit folder
    check_kits(sys.argv[2], int(sys.argv[3]), create=True)
elif cmd == "roots":         # roots PREFIX KITS OWNER: the kit directories the installer lists as owned by root, one per line
    prefix, kits, owner = sys.argv[2], sys.argv[3], int(sys.argv[4])
    if not good_path(prefix):
        fail("%r is not an allowed prefix" % prefix)
    if os.path.isdir(prefix) and not os.path.islink(prefix):   # an unversioned kit (before its adoption): PREFIX itself
        if not owned_dir(prefix, owner):
            fail("%s is not a directory owned by uid %d and closed to group and others" % (prefix, owner))
        print(prefix)
        raise SystemExit(0)
    for r in kit_dirs(kits, owner) if check_kits(kits, owner) else []:
        print(r)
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
        on_disk(dest + ".partial")   # a later install keeps a kit that has its name: only a whole one may have it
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
    on_disk(dest)   # what was added since it got its name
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
        kept = os.path.realpath(prevlink) if os.path.islink(prevlink) else None
        if not (no_release(old) and kept != dest and kept in kit_dirs(kits, owner) and release(kept)):
            flip(prevlink, old)
    flip(prefix, dest)
    out.update(active=dest, prev=os.path.realpath(prevlink) if os.path.islink(prevlink) else None)
elif cmd == "prev-id":       # prev-id KITS OWNER: remember a checked rollback target before activation
    kits, owner = sys.argv[2], int(sys.argv[3])
    prevlink = os.path.join(kits, "prev")
    prev = os.path.realpath(prevlink) if os.path.islink(prevlink) else ""
    print(os.path.basename(prev) if check_kits(kits, owner) and prev in kit_dirs(kits, owner) else "-")
    raise SystemExit(0)
elif cmd == "prune":         # prune PREFIX KITS KEEP_PREV OWNER [KEEP_ID]: remove the retired kits no process uses
    prefix, kits, keep_prev, owner = sys.argv[2], sys.argv[3], sys.argv[4] == "1", int(sys.argv[5])
    staged = os.path.join(kits, sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] else None
    if not check_kits(kits, owner):
        fail("no kit folder")
    active = os.path.realpath(prefix)
    prevlink = os.path.join(kits, "prev")
    prev = os.path.realpath(prevlink) if os.path.islink(prevlink) else None
    keep_prev = keep_prev or bool(prev) and no_release(active) and release(prev)   # a trial leaves the release, whoever asks
    removed, in_use, failed = [], {}, {}
    for path in kit_dirs(kits, owner):
        if os.path.dirname(path) != kits or path in (active, staged) or (keep_prev and path == prev):
            continue
        pids = users(path)
        if pids:
            in_use[path] = pids[:8]
            continue
        if mounted(path):   # rmtree would go into the mount and delete what is mounted there
            failed[path] = "something is mounted below it"
            continue
        try:
            shutil.rmtree(path)
        except OSError as error:
            failed[path] = str(error)
            continue
        removed.append(path)
    if prev and not os.path.isdir(prev):
        os.unlink(prevlink)
    out.update(removed=removed, in_use=in_use, failed=failed, active=active)
elif cmd == "held":          # held, a prune answer on stdin: one line for each retired kit that stays, and why
    lines = sys.stdin.read().strip().splitlines()
    try:
        answer = json.loads(lines[-1])
        held, failed = answer["in_use"], answer["failed"]
    except (IndexError, KeyError, ValueError):
        print("the retired kits could not be pruned: " + (lines[-1][:300] if lines else "no answer"))
        sys.exit(0)
    for path, pids in sorted(held.items()):
        print("%s stays: a process still uses it (%s); an install after it ends removes it"
              % (path, ", ".join(describe(pid) for pid in pids)))
    for path, why in sorted(failed.items()):
        print("%s stays: %s" % (path, why))
    sys.exit(0)
else:
    fail("usage: kits|roots|adopt|kept|place|activate|prev-id|prune|held")
print(json.dumps(out))
'
STOP_BG_PY='
import contextlib, fcntl, json, os, pwd, select, signal, stat, sys, time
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
    launches = []
    with contextlib.suppress(ProcessLookupError):
        signal.pidfd_send_signal(pfd, signal.SIGSTOP)   # a stopped job starts no further launch while they are listed
    try:
        launches = launches_of(pid, uid)
    finally:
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
    await_launches(launches)
    return pid


def await_launches(fds):
    # A launch outlives its job and goes on to bring a session up, which the take-down that follows misses while it is not
    # recorded yet: an install then left that session on bgcache for its 23 minutes (lab 7, 12-03). Each gets 20 seconds
    # to end by itself (a warm one is up in ten; a longer one is recorded by then). It is never signalled: a launch killed
    # between starting its supervisor and recording it leaves a session no `down` of the installer finds (lab 7).
    end = time.monotonic() + 20
    for fd in fds:
        poll = select.poll()
        poll.register(fd, select.POLLIN)
        poll.poll(max(0, int((end - time.monotonic()) * 1000)))
        os.close(fd)


def launches_of(job, uid):
    # The pidfds of the launches a cache job is running: its own children that run `--device bgcache ... up`.
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            fd = os.pidfd_open(int(name))   # before the reads: the signal reaches the process they described, or none
        except OSError:
            continue
        try:
            with open("/proc/%s/stat" % name, "rb") as f:
                parent = int(f.read().rsplit(b")", 1)[1].split()[1])
            words = open("/proc/%s/cmdline" % name, "rb").read().split(b"\0")
            ours = parent == job and os.stat("/proc/%s" % name).st_uid == uid and b"bgcache" in words and b"up" in words
        except (OSError, ValueError, IndexError):
            ours = False
        if ours:
            found.append(fd)
        else:
            os.close(fd)
    return found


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
# The app to start the account's background pass with again, only while one runs or is starting (read as the account, whose
# files these are). A build queued behind that pass says it first, then the last build's record (which the first stop of an
# update removes, so a new kit's order or LaunchServices pass may run without one), then the pass's own argument.
BG_PASS_APP_PY='
import json, os, sys
def load(name):
    try:
        with open(os.path.join(sys.argv[1], name)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None
def argv(pid):
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            words = f.read().split(bytes(1))
    except (OSError, TypeError, ValueError):
        return []
    return [os.fsdecode(w) for w in words] if b"_cache-build" in words else []
holder = load("bgcache.holder")
running = argv(holder.get("pid") if isinstance(holder, dict) else None) or argv(load("bgcache.starting"))
if running:
    apps = [r.get("app") for r in (load("bgcache.want"), load("bgcache.json")) if isinstance(r, dict)]
    if "--app" in running[:-1]:
        apps.append(running[running.index("--app") + 1])
    own = len(sys.argv) > 2 and any(w.startswith(sys.argv[2] + "/") for w in running)
    build = own and not {"--reorder-only", "--ls-only"} & set(running)
    print("build" if build else "pass", next((a for a in apps if a), ""))
'
# Where the kit in DIR keeps who is up and who owns what: a kit with the state store (frostline-core's _session, _owner) in the
# "store", a kit from before it in session.json and owner.json "files". The installer never moves anything between the two.
kit_session_source(){ if grep -q '"_session"' "$1/stack/tools/verbs.json" 2>/dev/null; then echo store; else echo files; fi; }
STOP_BG_SESSION_PY='
import json, os, pwd, re, stat, sys
agent, svc, keep_kit, owner = sys.argv[1:5]
owner, roots = int(owner), sys.argv[5:]
try:
    s = json.loads(sys.stdin.read())
    sid, pid = s["id"], int(s["supervisor_pid"])
    # Every job the kit itself runs on bgcache: the cache build, the launch-services prep, prewarm and its order recording (canary
    # 11-29: an order recording the old kit started 2 min before the update was skipped here, then refused the update as live): KIT_JOBS
    if (not re.fullmatch(os.environ.get("KIT_JOBS") or r"(?!)", sid)
            or s.get("state") in ("ended", "failed") or not 1 < pid < 1 << 22):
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
rel = "bin/frostline"
try:
    ok = kit in roots and closed(kit, stat.S_ISDIR)
    if ok:
        try:   # a kit whose core serves `down` has none in its CLI (that refuses it): the client front is the way in
            # root reads it, so it must be a root file: every folder of the way and the file closed to group and others and
            # owned by root, never through a link (a link to elsewhere, or a FIFO, is no kit file), the file by the descriptor
            # that was checked (REVIEW-1787 N1)
            for part in ("stack", "stack/tools"):
                if not closed(os.path.join(kit, part), stat.S_ISDIR):
                    raise OSError(part)
            fd = os.open(os.path.join(kit, "stack/tools/core-dispatch.json"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
            with os.fdopen(fd, "rb") as f:
                st = os.fstat(f.fileno())
                if not (stat.S_ISREG(st.st_mode) and st.st_uid == owner and not st.st_mode & 0o022 and st.st_size < 1 << 20):
                    raise OSError("core-dispatch.json")
                if "down" in json.loads(f.read()).get("go", ()):
                    rel = "libexec/frostline-client/frostline-linux-" + {"aarch64": "arm64", "arm64": "arm64", "x86_64": "amd64"}[os.uname().machine]
        except (OSError, ValueError, KeyError, AttributeError):
            pass
        here = kit
        for part in rel.split("/")[:-1]:
            here = os.path.join(here, part)
            ok = ok and closed(here, stat.S_ISDIR)
        ok = ok and closed(os.path.join(kit, rel), stat.S_ISREG)
except OSError:
    ok = False
if not ok:
    print("note: the warm-up %s runs from %s, which is not a root-owned kit: left alone" % (sid, kit)); sys.exit(0)
print("STOP\t%s\t%s\t%s" % (os.path.join(kit, rel), sid, kit))
'
# REVIEW-1559: stopping the old worker leaves the warm-up session it started on bgcache (an `up` supervisor of the old kit, up to
# 23 min). Take it down with the old kit own `down`, as the service user, so the new kit worker finds the device free. The session
# is read from its record (BG_SESSION_DOC_PY) and its supervisor pinned by pidfd and checked (service user, `_supervise`, that session id, a
# kit frostline.py) before anything runs. Best effort: a refusal is a warning, the update goes on.
prune_retired_kits() {   # prune_retired_kits KEEP_PREV [KEEP_ID]: removes the retired kits no process uses; says why one stays
  local answer line
  answer=$(python3 -I -c "$KIT_SWITCH_PY" prune "$PREFIX" "$KITS" "$1" "$ROOT_UID" "${2:-}" 2>&1)
  log "upgrade: $answer"
  case "$answer" in (*'"removed": []'*) ;; (*'"removed": ['*) GONE=1 ;; esac
  while IFS= read -r line; do
    [ -z "$line" ] || warn "retired kit" "$line"
  done < <(printf '%s\n' "$answer" | python3 -I -c "$KIT_SWITCH_PY" held)
}

# A kit change leaves the replaced kit's published shared cache (about 3 GB) and resource views in the store. What no installed kit and
# no running device uses is removed (frostline_store.py prune) by the INCOMING kit's tool: the installed one may predate it. Never
# fails the install.
run_cache_prune() {   # run_cache_prune KIT_DIR_OR_TAR [PRUNE_OPTION...]: the tool's last line; 1: it failed, 0 with nothing: this kit has none
  local t="" tool="$1/stack/tools/frostline_store.py" store rc=0
  store=$(cat -- /etc/frostline/store 2>/dev/null) || store=/var/lib/frostline-store
  [ -d "$store.a" ] || return 0
  if [ ! -d "$1" ]; then
    t=$(mktemp -d /run/frostline-prune.XXXXXX) || return 0
    tar -xf "$1" -C "$t" --no-same-owner --wildcards '*stack/tools/*.py' 2>/dev/null || true
    tool="$t/stack/tools/frostline_store.py"
  fi
  if grep -q '^def prune_published' "$tool" 2>/dev/null; then   # a rollback runs this installer over a kit from before it
    python3 -B -E -s "$tool" prune --prefix "$PREFIX" --kits "$KITS" --account "$ACCOUNT" --state "$STATE" "${@:2}" 2>&1 | tail -n 1
    rc=${PIPESTATUS[0]}
  fi
  [ -z "$t" ] || rm -rf -- "$t"
  return "$rc"
}
prune_shared_caches() {   # prune_shared_caches KIT_DIR_OR_TAR [PRUNE_OPTION...]   (STATE, PREFIX, KITS, ACCOUNT from the installer)
  local answer whose="no installed kit or running device uses"
  case " $* " in (*" --active-only "*) whose="only the kit before the active one used" ;; esac
  if answer=$(run_cache_prune "$@"); then
    [ -n "$answer" ] || return 0
    log "shared caches: $answer"
    case "$answer" in (*'"count": 0,'*) ;; (*'"count": '*) GONE=1 ;; esac
    # the count holds the views too (a kit's prepared copy of iOS's files)
    printf '%s\n' "$answer" | python3 -I -c 'import json,sys
d=json.load(sys.stdin); v=sum(len((a.get("views") or {}).get("removed") or []) for a in d.get("accounts") or [])
d["count"] and print("%d %s removed, %s GB" % (d["count"], sys.argv[1], d["gb"]) + (" (%d of them %s)" % (v, "a view" if v == 1 else "views") if v else ""))' "$whose" |
      while IFS= read -r answer; do ok "shared caches" "$answer"; done || true
  else log "shared caches: $answer"; warn "shared caches" "the unused ones could not be removed (see the log)"; fi
}

# What an update needs until its first phone is up, asked before anything is changed: the room every launch of the account asks to find
# free, the kit (its copy and itself), and a shared cache unless this kit has one here. MEASURED 12-23: with 13 GB free the kit went
# in, took the old kit's cache over, left 9.5 GB, and every launch was refused from then on. Nothing of the archive runs for it:
# its two numbers are read out of its tools as text (kit_number), and the reckoning runs as the account, whose files it reads.
# The floor is the account's own when its administrator set one on its core (FROSTLINE_MIN_FREE_GB; its gc says what its launches
# use): that is, when it is not the number the installed kit is written with (WAS; 0.2.0 and older wrote 10 inside a function).
ROOM_PY='
import json, os, sys
state, kit = sys.argv[1:3]
said = float(sys.argv[4]) if sys.argv[4] else None   # 0 is a floor too
size, was, new, cache, copies, view = (float(x or 0) for x in [sys.argv[3], *sys.argv[5:10]])
floor = said if said is not None and said != (was or 10) else new or said or 10
top = state + "/protected/dyld"
try:
    row = json.load(open(top + "/kit-generations.json")).get("manifest:" + kit) or {}
    keys = [k for k in [row.get("key"), *(row.get("keys") or [])] if isinstance(k, str) and k]
except (OSError, ValueError, AttributeError, TypeError):
    keys = []
there = state
while not os.path.exists(there) and there != "/":
    there = os.path.dirname(there)
def away(name):   # it lies on another disk than the state (canon/docs/DEV-BOX.md, "A container"), and this one carries nothing of it
    try:
        return os.stat(state + "/protected/" + name).st_dev != os.stat(state).st_dev
    except OSError:
        return False
known = any(os.path.isdir(top + "/" + k) for k in keys)
if known or away("dyld"):
    cache = 0
if known or away("views"):   # a cache is built on the kit s own view
    view = 0
v = os.statvfs(there)
free, launch = v.f_bavail * v.f_frsize, int(floor * 1e9) + 500_000_000   # and what the first launch writes beside it
need, mine = launch + int(size + cache + view), int(copies * size)   # said to a person: with the archive copies of this very update, which are on the disk now
print(json.dumps({"ok": free >= need, "need": "%.1f" % ((need + mine) / 1e9 + 0.05), "free": "%.1f" % ((free + mine) / 1e9),
                  "want": -(-(need + mine) // 10**9), "need_bytes": need, "free_bytes": free, "launch_bytes": launch}))
'
kit_number() {   # kit_number KIT_DIR_OR_TAR FILE NAME: the number NAME one of the kit's tools is written with; nothing when it has none
  { if [ -d "$1" ]; then cat -- "$1/stack/tools/$2"; else tar -xOf "$1" "./stack/tools/$2"; fi; } 2>/dev/null |
    sed -n "s/^$3 = \([0-9][0-9._]*\).*/\1/p" | head -n 1 | tr -d _
}
FLOOR_SAID="" FLOOR_BAD=""
as_owner() { if [ "$(id -u)" = 0 ]; then as_account "$@"; else "$@"; fi; }   # `--check` runs without root, as the account itself
ask_floor() {   # FLOOR_SAID: the floor this account's launches keep; FLOOR_BAD: what was set and is no number
  # what its administrator set on its core first: the gc of a kit up to 4.38.48 runs beside the core and does not see it
  FLOOR_SAID=$(as_owner timeout 10 systemctl --user show frostline-core.service -p Environment --value 2>/dev/null |
    tr ' ' '\n' | sed -n 's/^FROSTLINE_MIN_FREE_GB=//p' | tail -n 1) || FLOOR_SAID=""
  if [ -n "$FLOOR_SAID" ] && ! grep -qxE '[0-9]{1,6}(\.[0-9]+)?' <<< "$FLOOR_SAID"; then FLOOR_BAD=$(printf %s "$FLOOR_SAID" | tr -cd '[:alnum:]._-' | cut -c1-24) FLOOR_SAID=""; fi
  [ -n "$FLOOR_SAID" ] || FLOOR_SAID=$(as_owner timeout 60 "$WRAP" gc --dry-run --json 2>/dev/null | tail -n 1 | json_word floor_gb) || FLOOR_SAID=""
}
kit_room() {   # kit_room KIT_DIR_OR_TAR: ROOM_PY's answer
  local id size=0 copies=0 view=0 cache   # copies: of the archive, made by this update on the same file system (this one; `frostline update` made two before it)
  if [ -d "$1" ]; then id=$(sha256sum < "$1/KIT-MANIFEST.sha256" 2>/dev/null); else id=$(tar -xOf "$1" ./KIT-MANIFEST.sha256 2>/dev/null | sha256sum); size=$(stat -c %s -- "$1"); fi
  if [ -n "$KIT_COPY_DIR" ] && [ "$(stat -c %d -- "$KIT_COPY_DIR")" = "$(as_owner stat -c %d -- "$STATE" 2>/dev/null)" ]; then
    copies=1; case "$0" in (/var/tmp/frostline-update.*) copies=3 ;; esac
  fi
  [ -n "$FLOOR_SAID" ] || ask_floor
  # the first start of a kit builds its view of the resources of iOS (2.0 GB; none when a kit here makes the same one), and the build of the shared
  # cache needs more than the cache. MEASURED 12-23, 0.2.0 to 0.3.0: 15.0 GB before were 12.4 after, 17.0 were 14.4: no cache, every start slow.
  view_here "$1" || view=$(kit_number "$1" frostline_views.py VIEW_BYTES)
  cache=$(kit_number "$1" frostline_bgbuild.py CACHE_BUILD_BYTES); [ -n "$cache" ] || cache=$(kit_number "$1" frostline_bgbuild.py CACHE_BYTES)   # a kit up to 0.3.0
  as_owner python3 -I -c "$ROOM_PY" "$STATE" "${id%% *}" "$size" "$FLOOR_SAID" "$(kit_number "$PREFIX" frostline_config.py LAUNCH_FLOOR_GB)" \
    "$(kit_number "$1" frostline_config.py LAUNCH_FLOOR_GB)" "$cache" "$copies" "$view"
}
# view_here KIT_DIR_OR_TAR: another kit on this machine has the same files that make a view, so its view serves both: the programs that build it and
# the libraries that go into it (derive/additions*; the view's key holds their receipt). A view depends on a little more (what this machine derived
# from iOS); then one is built after all, as it was before the update asked for it.
view_here() {
  local all mine other makes='/(ui-runtime-inputs|derive)/'
  if [ -d "$1" ]; then all=$(cat -- "$1/KIT-MANIFEST.sha256" 2>/dev/null); else all=$(tar -xOf "$1" ./KIT-MANIFEST.sha256 2>/dev/null); fi
  mine=$(grep -E "$makes" <<< "$all") || return 1
  for other in "$PREFIX" "$KITS"/*/; do
    [ "$(cat -- "$other/KIT-MANIFEST.sha256" 2>/dev/null)" != "$all" ] || continue   # this kit, put here by an install that was cut off
    [ "$(grep -E "$makes" "$other/KIT-MANIFEST.sha256" 2>/dev/null)" != "$mine" ] || return 0
  done
  return 1
}
# json_word NAME: a number or a word of the JSON object on stdin; the account's programs write these, so nothing else of it passes
json_word() { python3 -I -c 'import json,sys; print(json.load(sys.stdin).get(sys.argv[1], ""))' "$1" 2>/dev/null | tr -cd 'A-Za-z0-9.\n'; }
room_ok() { [ "$(json_word ok <<< "$1")" = True ]; }
# What of Frostline's can go, from `frostline gc --dry-run --free-to NEED --json`: line 1 by name and size, largest first; line 2 the next step.
CAN_GO_PY='
import json, sys
need, free, want = float(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3])
try:
    d = json.loads(sys.stdin.read().strip().splitlines()[-1])
except (ValueError, IndexError):
    d = {}
caches = float((d.get("shared_caches") or {}).get("gb") or 0)
records = float(d.get("would_free_gb") or 0) - caches
rows = [(records, "%d records of ended sessions" % int(d.get("count") or 0)), (caches, "old shared caches")]
rows = [r for r in sorted(rows, reverse=True) if r[0] >= 0.05]
if d.get("ok") is False:   # no list is no empty list. The account wrote the answer, so none of its words are repeated here
    pins = d.get("unreadable") == "gc-pins.json"
    print("What of Frostline can go could not be listed" + (": %s/gc-pins.json, which names the runs to keep, cannot be read." % sys.argv[4] if pins else "."))
    print("frostline gc --dry-run (it says why), then this update again")
elif not rows:
    print("Frostline has nothing there that can go without a loss: the rest of the disk is yours.")
    print("free %.1f GB on the disk that holds %s, then this update again" % (need - free, sys.argv[4]))
else:
    short = need - free - sum(r[0] for r in rows)
    print("Can go: " + ", ".join("%.1f GB %s" % r for r in rows) + "." + (" That is %.1f GB too little: the rest of the disk is yours to free." % short if short > 0 else ""))
    print("frostline gc --free-to %d   (it lists what can go; its last line is the command that deletes it. Then this update again)" % want)
'
# update_room KIT_TAR: the disk check of an update. Short of room, the kits no process uses go first, never the active one nor the one
# before it. The shared cache of the kit before goes only when that is enough, and only once this update really goes on: PREV_CACHE
# holds what room_from_prev then asks for. Else the update is refused here: ROOM_CAN says what can go, ROOM_NEXT how.
# GONE: something was removed (prune_retired_kits, prune_shared_caches).
ROOM_NEXT="" ROOM_CAN="" PREV_CACHE="" GONE=""
no_reckoning() { ok "disk" "${free_gb} GB free for $STATE (what this update needs could not be reckoned)"; }
room_after() {   # room_after KIT SECONDS: kit_room after a removal; ZFS counts what was freed only later (MEASURED 12-23: 0 of 419 MB at once, all after 0.3 to 2.5 s)
  local room end=$((SECONDS + $2))
  while room=$(kit_room "$1") && [ -n "$room" ] && ! room_ok "$room" && [ -n "$GONE" ] && [ "$SECONDS" -lt "$end" ]; do sleep 1; done
  printf '%s\n' "$room"
}
update_room() {
  local room need free want can had gb kept="Nothing was changed."
  ask_floor
  [ -z "$FLOOR_BAD" ] || warn "disk" "FROSTLINE_MIN_FREE_GB on the core ($FLOOR_BAD) is no number: launches ask for 10 GB free"
  room=$(kit_room "$1") && [ -n "$room" ] || { no_reckoning; return 0; }
  if ! room_ok "$room" && [ "$MODE" = install ] && [ "$FAIL" -eq 0 ]; then
    had=$room GONE=""
    prune_retired_kits 1 "$KIT_ID"
    prune_shared_caches "$1"   # the caches of the kits just removed
    room=$(room_after "$1" 10) && [ -n "$room" ] || { no_reckoning; return 0; }
    free=$(json_word free <<< "$room")
    if [ "$(( $(json_word free_bytes <<< "$room") - $(json_word free_bytes <<< "$had") ))" -gt 50000000 ]; then
      # said on the terminal: a team update runs again in its own unit and starts the log afresh
      warn "retired kits" "only $(json_word free <<< "$had") GB were free, so the kits before the previous one that no process uses were removed first: $free GB free now"
      kept="Your kit and the one before it (frostline update --rollback) are as they were."
    fi
    if ! room_ok "$room"; then
      gb=$(run_cache_prune "$1" --active-only --dry-run --want-free "$(json_word need_bytes <<< "$room")" | json_word gb)
      case "$gb" in (""|0|0.0) ;; (*) PREV_CACHE=$(json_word need_bytes <<< "$room")
        warn "disk" "$free GB free, and this update needs about $(json_word need <<< "$room"): it removes the previous kit's shared cache ($gb GB) when it starts; the kit itself stays"; return 0 ;; esac
    fi
  fi
  need=$(json_word need <<< "$room") free=$(json_word free <<< "$room") want=$(json_word want <<< "$room")
  if room_ok "$room"; then ok "disk" "$free GB free for $STATE (this update needs about $need)"; return 0; fi
  bad "disk" "This update needs about $need GB free and there are $free. $kept"
  can=$({ as_owner timeout 60 "$WRAP" gc --dry-run --free-to "$want" --json 2>/dev/null || true; } | python3 -I -c "$CAN_GO_PY" "$need" "$free" "$want" "$STATE") || can=""
  ROOM_CAN=$(head -n 1 <<< "$can") ROOM_NEXT=$(tail -n 1 <<< "$can")
}
room_from_prev() {   # after every other refusal, before the core is held: the previous kit's cache makes room, and the room is asked for once more
  [ -n "$PREV_CACHE" ] || return 0
  GONE=""; prune_shared_caches "$KIT" --active-only --want-free "$PREV_CACHE"
  local room; room=$(room_after "$KIT" 30) && [ -n "$room" ] || { no_reckoning; return 0; }
  room_ok "$room" && return 0
  bad "disk" "The disk filled up meanwhile: this update needs about $(json_word need <<< "$room") GB free and there are $(json_word free <<< "$room"). Your kit is as it was${GONE:+; only the shared cache of the kit before it went}."
  printf '    %sNext:%s frostline gc --dry-run   (what can go; then this update again)\n' "$D" "$N"
  return 1
}

stop_old_cache_session() {   # stop_old_cache_session AGENT_DIR SVC_USER KEEP_KIT   (STATE, PREFIX, KITS, ROOT_UID from the installer)
  local out line bin sid kit
  local -a roots
  # a helper that fails prints its error as JSON: that is no kit directory (an unknown verb once turned it into the only "root", and the
  # installer left every old warm-up running: canary 12-01 r16, check 4w), so the status is read, not the lines
  local root_list; root_list=$(python3 -I -c "$KIT_SWITCH_PY" roots "$PREFIX" "$KITS" "$ROOT_UID") || root_list=""
  [ -z "$root_list" ] || mapfile -t roots <<< "$root_list"
  [ "${#roots[@]}" -gt 0 ] || { echo "warning: no root-owned kit directory to take the old warm-up from: left to end by itself"; return 0; }
  local doc; doc=$(as_user "$2" python3 -I -c "$BG_SESSION_DOC_PY" "${OLD_STATE:-$STATE}") || { echo "warning: could not read the shared-cache warm-up session"; return 0; }
  out=$(printf '%s' "$doc" | KIT_JOBS=$KIT_JOBS python3 -I -c "$STOP_BG_SESSION_PY" "$1" "$2" "$3" "$ROOT_UID" "${roots[@]}") || { echo "warning: could not read the shared-cache warm-up session"; return 0; }
  printf '%s\n' "$out" | grep -v '^STOP' || true
  line=$(printf '%s\n' "$out" | grep '^STOP' | head -n 1 || true)
  [ -n "$line" ] || return 0
  bin=$(printf '%s' "$line" | cut -f2); sid=$(printf '%s' "$line" | cut -f3); kit=$(printf '%s' "$line" | cut -f4)
  # The account's clean environment with the kit and state named explicitly, so the kit that runs is the old one whatever
  # FROSTLINE_HOME the installer inherited; a new session and no stdin, so no terminal of the admin.
  local -a AS; user_cmd "$2"
  if ( no_root_fds; set -o pipefail; timeout 240 "${AS[@]}" \
      FROSTLINE_HOME="$kit" FROSTLINE_STATE="${OLD_STATE:-$STATE}" FROSTLINE_OUTPUT=json "$bin" --device bgcache down --session "$sid" \
      --why "kit update: the old kit warm-up" < /dev/null 2>&1 | cat ); then   # pipes of its own, never root's stdout (the log under doit)
    echo "stopped the old kit warm-up $sid"
  else
    echo "warning: could not stop the old kit warm-up $sid (rc=$?): it ends by itself within its 23 minutes"
  fi
  return 0
}
# The state folders belong to the account, which may already own (and so can replace) any entry under STATE. They are made by the
# account itself, never by root (mkdir never follows a link; nothing is chowned), and an existing entry is never chowned or chmod'ed:
# a link or a non-directory, or a folder the account does not own, is refused with a clear error.
state_dirs() {   # state_dirs STATE SUB...: STATE and each SUB inside it, made by the account (STATE's own parents as the account, too)
  local d top=$1
  for d in "$@"; do
    if [ -L "$d" ]; then echo "install.sh: refusing: $d is a symbolic link (remove it and run the installer again)" >&2; return 1; fi
    if [ -e "$d" ]; then
      [ -d "$d" ] || { echo "install.sh: refusing: $d exists and is not a folder" >&2; return 1; }
      [ "$(stat -c %u -- "$d")" = "$ACCOUNT_UID" ] || { echo "install.sh: refusing: $d exists and is not owned by $ACCOUNT" >&2; return 1; }
      continue
    fi
    if [ "$d" = "$top" ]; then as_account mkdir -p -- "$(dirname -- "$d")" && as_account mkdir -m 0700 -- "$d" || return 1
    else as_account mkdir -m 0700 -- "$d" || return 1; fi
  done
}
set +e   # doit handles exit codes itself
trap 'printf "\n  %sStopped.%s Run the same install command again (it resumes).\n" "$Y" "$N"; exit 130' INT

echo "${B}Frostline installer${N} ${D}($([ "$MODE" = check ] && echo 'check only: nothing will change' || echo "log: $LOG"))${N}"

KITS="${PREFIX}-kits"

# others_can_write PATH [tree]: prints the first of PATH and its parents (with tree, also of everything inside PATH) that an account
# other than root and the caller (SUDO_UID, else this account) can change, and who: its owner, every account, or a group with such a
# member (a user's own group has none). A sticky parent such as /tmp does not count for its write bits: others cannot rename what is
# below it. A link at PATH or above it counts only for its owner; a link inside PATH is refused when it leads out of PATH, since what
# it leads to is not checked here. PATH is not followed (lstat). frostline_update.py's others_can_write is the same rule for
# `frostline update --from` (without tree).
OTHERS_CAN_WRITE_PY='
import grp, os, pwd, stat, sys
path, trusted, tree = sys.argv[1], {0, int(sys.argv[2])}, sys.argv[3:] == ["tree"]
groups = {}
def name(uid):
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return "uid %d" % uid
def members(gid):
    if gid in groups:
        return groups[gid]
    found = {p.pw_uid for p in pwd.getpwall() if p.pw_gid == gid}
    try:
        listed = grp.getgrgid(gid).gr_mem
    except KeyError:
        listed = []
    for member in listed:
        try:
            found.add(pwd.getpwnam(member).pw_uid)
        except KeyError:
            pass
    groups[gid] = found
    return found
def loose(p, inside):
    s = os.lstat(p)
    if s.st_uid not in trusted:
        hint = " (run the installer through sudo from that account, or chown it to root)" if trusted == {0} else ""
        return "belongs to " + name(s.st_uid) + hint
    if stat.S_ISLNK(s.st_mode):
        if not inside:
            return None
        real = os.path.realpath(p)
        return None if os.path.commonpath([real, path]) == path else "is a link out of the folder, to " + real
    if not inside and p != path and s.st_mode & stat.S_ISVTX:
        return None
    if s.st_mode & 0o002:
        return "can be written by every account"
    if s.st_mode & 0o020:
        others = sorted(members(s.st_gid) - trusted)
        if others:
            return "can be written by " + ", ".join(map(name, others[:3]))
        if "system.posix_acl_access" in os.listxattr(p):
            return "has an access list that lets more accounts write"
    return None
def stop(error):
    raise error
p = path
while True:
    why = loose(p, False)
    if why or p == "/":
        break
    p = os.path.dirname(p)
if not why and tree and os.path.isdir(path) and not os.path.islink(path):
    for top, dirs, files in os.walk(path, onerror=stop):
        for p in [os.path.join(top, n) for n in dirs + files]:
            why = loose(p, True)
            if why:
                break
        if why:
            break
if why:
    print(p, why)
'
others_can_write() { python3 -I -c "$OTHERS_CAN_WRITE_PY" "$1" "${SUDO_UID:-$(id -u)}" ${2:+"$2"}; }
# source_check PATH [tree]: PATH is already resolved (no link in it) and is the one setup is given, so what is checked is what is read
source_check() {
  local loose
  loose=$(others_can_write "$@") || loose="$1 could not be checked"
  [ -z "$loose" ] || bad "source" "$loose, so what is imported can be changed by more than root and you: make it, and what is in it, writable only by you or root, or copy it somewhere that is"
}
# ---- 0. kit and machine identity -------------------------------------------------------------------------------------
if [ -e /run/ios-linux-lab-1000/frostline-canon3/CHECKPOINT.md ] || [ -e /etc/frostline/lab ]; then
  if [ "$MODE" = install ] && [ "$LABVAL" = 1 ]; then warn "not a Frostline lab" "lab tree detected; --lab-validation: installing beside it"
  elif [ "$MODE" = install ]; then bad "not a Frostline lab" "lab tree detected: refusing to install here"; exit 1
  else warn "not a Frostline lab" "lab tree detected: an install would refuse"; fi
else ok "not a Frostline lab"; fi
KIT_SHA=""; KIT_VER=""; KIT_DIR=0; KIT_FROM=""; KIT_COPY_DIR=""
[ "$MODE" != install ] || [ "$FAIL" != 0 ] || broken_off_goes "$KITS" /var/tmp   # before the room is reckoned; a refused install changes nothing
# private_kit_copy TAR: the installer reads the kit archive only from its own copy in a folder of its own (0700), made once: the
# hash, the member list and the unpack all read that copy. An archive that more accounts than root and the caller can change (it or
# a folder above it) is refused. Sets KIT to the copy.
private_kit_copy() {
  local real loose p
  real=$(realpath -e -- "$1") || { bad "kit" "$1 not found"; return 1; }
  for p in "$(realpath -s -- "$1")" "$real"; do   # the path as given (its links' owners) and the file it names
    loose=$(others_can_write "$p") || loose="$p could not be checked"
    [ -z "$loose" ] || { bad "kit" "$loose: put the kit where only root or you can write, then pass --kit FILE"; return 1; }
  done
  KIT_COPY_DIR=$(mktemp -d /var/tmp/frostline-kit.XXXXXXXX) || { bad "kit" "no private folder for a copy of $real"; return 1; }
  trap on_exit EXIT   # the copy goes on every exit (and a first setup the guard ended starts again)
  cp -- "$real" "$KIT_COPY_DIR/$(basename -- "$real")" || { bad "kit" "$real could not be copied"; return 1; }
  KIT="$KIT_COPY_DIR/$(basename -- "$real")"
}
# pinned_kit FILE: a release installer reads only the kit it was released with (KIT_PIN_SHA256, of the private copy FILE).
# Another kit stops the install here, also with --force: --force is for an unsupported box, never another kit.
pinned_kit() {
  [ -n "$KIT_PIN_SHA256" ] || return 0
  local got
  got=$(sha256sum -- "$1" | cut -d' ' -f1)
  [ "$got" = "$KIT_PIN_SHA256" ] && return 0
  bad "kit" "$KIT_FROM is not the kit this installer was released with (sha256 ${got:0:12}, this installer's is ${KIT_PIN_SHA256:0:12} of $KIT_PIN_NAME): download both from the same release"
  exit 1
}
# kit_special_members TAR: up to 3 of the archive's members that are not files, folders or links (device nodes, FIFOs ...), as
# tar -tv lists them; nothing when there are none. Root unpacks the kit as it is, so such a member would be made as root.
kit_special_members() { tar -tvf "$1" 2>/dev/null | grep -v '^[-dlh]' | head -3 || true; }
# REVIEW-1430 r2: the one kit name (KIT-FILES.json on stdin): "canon X.Y.Z" from the release, else the format version. Every kit
# id (kit_id below) comes from it: the kit being installed, an unpacked --kit DIR and an adopted unversioned kit alike.
kit_name(){ python3 -I -c 'import json,re,sys;d=json.load(sys.stdin);m=re.search(r"canon(\d+\.\d+(?:\.\d+){0,2})",str(d.get("release") or ""));print("canon "+m.group(1) if m else d.get("version",""))'; }
if [ -n "$KIT" ] && [ -d "$KIT" ]; then
  # REVIEW-1430 F4: an already unpacked kit in PREFIX-kits (frostline update --rollback re-activates the previous one): a
  # checked kit directory there whose own content hash names it; nothing is unpacked, the rest of the install runs as usual.
  kd=$(realpath -e -- "$KIT" 2>/dev/null || true); kst=$(stat -c '%u %a' -- "$kd" 2>/dev/null || true)
  if [ -n "$kd" ] && [ -n "$kst" ] && [ "$(dirname -- "$kd")" = "${PREFIX}-kits" ] && [ ! -L "$KIT" ] && \
     [ "${kst%% *}" = "$ROOT_UID" ] && [ $(( 8#${kst#* } & 8#022 )) -eq 0 ] && [ -f "$kd/stack/KIT-FILES.json" ]; then
    KIT_SHA=$(python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["content_sha256"])' "$kd/stack/KIT-FILES.json")
    KIT_VER=$(kit_name < "$kd/stack/KIT-FILES.json")
    KIT="$kd"; KIT_DIR=1
    [ ! -f "$kd/derive/TOKENS.json" ] || KIT_ROUTE=import-only
    ok "kit" "$(basename "$kd") (unpacked in ${PREFIX}-kits, $KIT_VER, content ${KIT_SHA:0:12})"
  else bad "kit" "$KIT is not an unpacked kit directory in ${PREFIX}-kits owned by root"; fi
elif [ -n "$KIT" ]; then
  KIT_FROM=$KIT
  if [ -f "$KIT" ] && private_kit_copy "$KIT" && pinned_kit "$KIT"; then
    if [ "$(od -An -tx1 -N4 -- "$KIT" | tr -d '[:space:]')" = 28b52ffd ] && ! command -v zstd >/dev/null; then
      echo "install.sh: this kit needs zstd. Run sudo apt-get install -y zstd, then retry." >&2
      exit 2
    fi
    members=$(tar -tf "$KIT" 2>/dev/null) || { bad "kit" "$KIT_FROM is not a readable tar"; members=""; }
    special=$(kit_special_members "$KIT")
    [ -z "$special" ] || bad "kit" "$KIT_FROM has members that are not files, folders or links: ${special//$'\n'/; }"
    missing_k=()
    for m in ./bin/frostline ./stack/tools/frostline.py ./stack/tools/kit_verify.py ./stack/tools/frostline_derive.py \
             ./stack/tools/frostline_runtimes.py ./stack/runtimes/runtime_descriptor.py \
             ./stack/KIT-FILES.json ./stack/core.json ./install/systemd/frostline-gc.service ./install/systemd/frostline-gc.timer; do
      grep -qxF -- "$m" <<< "$members" || missing_k+=("$m")
    done
    if grep -qxF ./derive/TOKENS.json <<< "$members"; then KIT_ROUTE=import-only   # kit_variant.py: the user brings the runtime
    else grep -q '^\./stack/setup/manifests/' <<< "$members" || missing_k+=("./stack/setup/manifests/*"); fi
    grep -q '^\./stack/runtimes/ios-.*\.json$' <<< "$members" || missing_k+=("./stack/runtimes/ios-*.json")   # #1255 review R3
    if [ ${#missing_k[@]} -eq 0 ]; then
      KIT_SHA=$(tar -xOf "$KIT" ./stack/KIT-FILES.json | python3 -I -c 'import json,sys;print(json.load(sys.stdin)["content_sha256"])')
      KIT_VER=$(tar -xOf "$KIT" ./stack/KIT-FILES.json | kit_name)
      ok "kit" "$(basename "$KIT") ($(du -h "$KIT" | cut -f1), $KIT_VER, content ${KIT_SHA:0:12})"
    else bad "kit" "$KIT_FROM lacks: ${missing_k[*]}"; fi
  elif [ ! -f "$KIT" ]; then bad "kit" "$KIT not found"; fi
else
  [ "$MODE" = install ] && bad "kit" "no frostline-kit-*.tar or .tar.zst next to install.sh: pass --kit FILE" || warn "kit" "no kit found: kit checks skipped (pass --kit FILE)"
fi
RESUME=0; UPGRADE=0; LEGACY=0; OLD_ID=""
kit_id(){ printf '%s-%s' "${1:-kit}" "${2:0:12}" | tr -c 'A-Za-z0-9._-' '-'; }
KIT_ID=$(kit_id "$KIT_VER" "$KIT_SHA")
if [ "$KIT_DIR" = 1 ] && [ "$(basename -- "$KIT")" != "$KIT_ID" ]; then bad "kit" "$KIT is not named for its content ($KIT_ID)"; fi
if [ -e "$PREFIX" ]; then
  cur=$(python3 -I -c 'import json,sys;print(json.load(open(sys.argv[1]))["content_sha256"])' "$PREFIX/stack/KIT-FILES.json" 2>/dev/null || true)
  if [ -n "$cur" ] && [ "$cur" = "$KIT_SHA" ]; then RESUME=1; ok "prefix" "$PREFIX holds this kit: resuming"
  elif [ -n "$cur" ] && [ -n "$KIT_SHA" ] && [ -x "$PREFIX/bin/frostline" ]; then   # canon4.23: upgrade in place
    UPGRADE=1; curver=$(python3 -I -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d.get("release") or d.get("version",""))' "$PREFIX/stack/KIT-FILES.json" 2>/dev/null || true)   # canon4.37.6 (DOGFOOD-2 N4): the release (canon4.37.5), not the kit format number (4.12.0)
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
{ [ "$kmaj" -gt 6 ] || { [ "$kmaj" -eq 6 ] && [ "$kmin" -ge 12 ]; }; } && ok "kernel" "$kv" || bad "kernel" "$kv (needs 6.12 or newer)"
# lab 3 v161 (MEASURED on Ubuntu 24.04 6.8.0-1073-azure): without the PROCMAP_QUERY ioctl (Linux 6.11+) no app ever draws:
# mldr's VM guard and the TPIDRRO emulation fail closed. Ask the running kernel; frostline_hostcheck.py
# procmap_query_check is the same probe for `frostline doctor`. A probe that cannot answer only warns: the 6.12 floor above
# already implies 6.11, so that is a probing problem, while Landlock's below refuses.
pq=$(python3 -I -c 'import errno,fcntl,os,struct
try:
    fd=os.open("/proc/self/maps",os.O_RDONLY)
    fcntl.ioctl(fd,0xC0686611,bytearray(struct.pack("<QQQ",104,0x10,0)+bytes(80)),True); print("ok")
except OSError as e: print("missing" if e.errno in (errno.ENOTTY,errno.EINVAL,errno.EOPNOTSUPP) else "unknown:"+(e.strerror or "?"))' 2>/dev/null || echo "unknown:no python3")
# kfix: how this distribution gets a Linux 6.13+ kernel (frostline_hostcheck.py kernel_upgrade is the same table for doctor;
# test_procmap_query_check runs this block between its markers and compares the two). MEASURED 12-18 on fresh VMs: Ubuntu 22.04's
# newest kernel (HWE and linux-aws) is 6.8, so no package fixes it; Debian 13's stock 6.12 has every refused need, its backports
# kernel (7.3) adds PIDFD_GET_INFO; an Ubuntu package name on Debian helps no one. os-release values are printed: only
# [A-Za-z0-9._-] of them is kept.
# >>> kernel advice
case "${kv##*-}" in azure) kpkg=linux-azure;; aws) kpkg=linux-aws;; gcp) kpkg=linux-gcp;; oracle) kpkg=linux-oracle;; *) kpkg=linux-generic-hwe-24.04;; esac
osver=$(printf '%s' "${VERSION_ID:-}" | tr -cd 'A-Za-z0-9._-'); oscode=$(printf '%s' "${VERSION_CODENAME:-}" | tr -cd 'A-Za-z0-9._-')
kver=${osver%%.*}; case "$kver" in ''|*[!0-9]*) kver=0;; esac
case "${ID:-}" in
  ubuntu) if [ "$kver" -ge 24 ]; then
            [ "${kver}" -ge 26 ] && [ "$kpkg" = linux-generic-hwe-24.04 ] && kpkg=linux-generic
            kfix="sudo apt-get install -y $kpkg && sudo reboot"
          else kfix="upgrade to Ubuntu 24.04 or newer (no kernel for Ubuntu $osver is new enough)"; fi ;;
  debian) if [ "$kver" -ge 13 ]; then
            case "$kv" in *cloud*) dpkg_k=linux-image-cloud-arm64;; *) dpkg_k=linux-image-arm64;; esac
            kfix="add ${oscode:-trixie}-backports to the apt sources, then sudo apt-get install -y -t ${oscode:-trixie}-backports $dpkg_k && sudo reboot"
          else kfix="upgrade to Debian 13 or newer"; fi ;;
  *) kfix="boot Linux 6.13 or newer from your distribution (untested here: docs/install.md)" ;;
esac
# <<< kernel advice
case "$pq" in
  ok) ok "kernel PROCMAP_QUERY" "answered" ;;
  missing) bad "kernel PROCMAP_QUERY" "$kv lacks it (Linux 6.11+; Ubuntu 24.04's 6.8 GA and -lts-24.04 kernels lack it): $kfix, then run this installer again" ;;
  *) warn "kernel PROCMAP_QUERY" "could not probe (${pq#unknown:})" ;;
esac
# The headless listener knows its caller by PIDFD_GET_INFO (Linux 6.13; frostline_hostcheck.py pidfd_info_check is the same
# probe for `frostline doctor`). Without it headless XCTest and `device spawn` refuse; nothing else needs it, so it only warns.
pi=$(python3 -I -c 'import errno,fcntl,os,struct
try:
    fd=os.pidfd_open(os.getpid())
    fcntl.ioctl(fd,0xC040FF0B,bytearray(struct.pack("=QQ12I",6,0,*[0]*12)),True); print("ok")
except OSError as e: print("missing" if e.errno in (errno.ENOTTY,errno.EINVAL,errno.EOPNOTSUPP) else "unknown:"+(e.strerror or "?"))' 2>/dev/null || echo "unknown:no python3")
case "$pi" in
  ok) ok "kernel PIDFD_GET_INFO" "answered" ;;
  missing) warn "kernel PIDFD_GET_INFO" "$kv lacks it (Linux 6.13+): headless XCTest and device spawn will refuse, launches work; for them: $kfix" ;;
  *) warn "kernel PIDFD_GET_INFO" "could not probe (${pi#unknown:})" ;;
esac
# Every device runs in a Landlock domain that stops it from signalling, or connecting to the abstract unix sockets of, processes
# outside it: Landlock ABI 6, Linux 6.12 (frostline_nsd.py prepare_tree refuses below it; frostline_hostcheck.py
# launch_namespace_check is the same row for doctor). MEASURED 12-18 on 6.8.0-1073-aws with --force: the install ended, then every
# launch refused "Landlock ABI 4 cannot scope signals and abstract sockets". Ask the kernel (landlock_create_ruleset's version
# query, syscall 444). Anything but an ABI number is a refusal: a probe that could not ask proves nothing, and the
# box would install and then refuse every device. test_procmap_query_check runs the probe and row between its markers.
# >>> landlock row
ll=$(python3 -I -c 'import ctypes,os
l=ctypes.CDLL(None,use_errno=True); l.syscall.restype=ctypes.c_long
r=l.syscall(444,None,ctypes.c_size_t(0),ctypes.c_uint(1))
print(r if r>0 else "off:"+os.strerror(ctypes.get_errno()))' 2>&1) || ll="error:$(printf '%s\n' "$ll" | tail -n 1)"
ll=$(printf '%s' "$ll" | tr -cd '[:print:]' | cut -c1-200)
case "$ll" in
  off:*) bad "kernel Landlock" "Landlock is off on $kv (${ll#off:}); devices need it: put landlock in the kernel's lsm= boot parameter, or $kfix" ;;
  ''|*[!0-9]*) bad "kernel Landlock" "could not ask $kv for its Landlock ABI (${ll#error:}); devices need ABI 6 (Linux 6.12+): put that right, then run this installer again" ;;
  *) if [ "$ll" -ge 6 ]; then ok "kernel Landlock" "ABI $ll"
     else bad "kernel Landlock" "$kv has Landlock ABI $ll; devices need ABI 6 (Linux 6.12+), which stops a device from signalling, or reaching the abstract sockets of, processes outside it: $kfix, then run this installer again"; fi ;;
esac
# <<< landlock row
# mldr names every Mach VM_PROT_NONE reservation (prctl PR_SET_VMA_ANON_NAME) and finds it again by that name. A kernel built
# without CONFIG_ANON_VMA_NAME answers EINVAL, the guard fails closed and every app aborts at start (MEASURED 2026-12-19 on Debian
# 13's 6.12.122+deb13-cloud-arm64: DisplayHost aborted 0.4 ms after exec, the launch stopped at 68 s). No version implies the
# option, so ask: name one page, find the name in /proc/self/maps. frostline_hostcheck.py VMA_NAME_PROBE is the same text for
# doctor (test_vma_name_check compares them). Anything but "ok" refuses, as Landlock's row does: a probe that could not ask
# proves nothing, and the box would install and then abort every app.
# >>> vma name row
vn=$(python3 -I -c 'import ctypes,mmap,os
l=ctypes.CDLL(None,use_errno=True); l.mmap.restype=ctypes.c_void_p
l.mmap.argtypes=[ctypes.c_void_p,ctypes.c_size_t,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_long]
n=os.sysconf("SC_PAGE_SIZE"); a=l.mmap(None,n,0,mmap.MAP_PRIVATE|mmap.MAP_ANONYMOUS,-1,0)
if a is None or a==ctypes.c_void_p(-1).value: raise SystemExit("error:mmap "+os.strerror(ctypes.get_errno()))
r=l.prctl(int.from_bytes(b"SVMA","big"),0,ctypes.c_ulong(a),ctypes.c_ulong(n),b"frostline-probe"); e=ctypes.get_errno()
named=any(x.rstrip().endswith("[anon:frostline-probe]") for x in open("/proc/self/maps"))
print("ok" if r==0 and named else "missing:"+os.strerror(e) if r and e==22 else "error:"+(os.strerror(e) if r else "name not in maps"))' 2>&1) || vn="error:$(printf '%s\n' "$vn" | tail -n 1)"
vn=$(printf '%s' "$vn" | tr -cd '[:print:]' | cut -c1-200)
case "$vn" in
  ok) ok "kernel VMA names" "names anonymous memory" ;;
  missing:*) bad "kernel VMA names" "$kv cannot name anonymous memory (prctl PR_SET_VMA_ANON_NAME: ${vn#missing:}): it was built without CONFIG_ANON_VMA_NAME, so mldr's VM guard fails closed and every app aborts at start; boot a kernel built with CONFIG_ANON_VMA_NAME=y: the Ubuntu 24.04 and 26.04 cloud kernels have it (MEASURED on linux-aws and linux-azure); no Debian 13 kernel does (6.12 and trixie-backports 7.3 leave it off), so on Debian use Ubuntu 24.04 or newer, or build your own kernel with it" ;;
  *) bad "kernel VMA names" "could not ask $kv whether it names anonymous memory (${vn#error:}); mldr's VM guard needs CONFIG_ANON_VMA_NAME: put that right, or boot a kernel built with CONFIG_ANON_VMA_NAME=y: the Ubuntu 24.04 and 26.04 cloud kernels have it (MEASURED on linux-aws and linux-azure); no Debian 13 kernel does (6.12 and trixie-backports 7.3 leave it off), so on Debian use Ubuntu 24.04 or newer, or build your own kernel with it" ;;
esac
# <<< vma name row
# gpu trial (MEASURED on AWS g5g, Graviton2): Frostline's core and Apple's JavaScriptCore use instructions an ARMv8.2 CPU
# lacks; every launch then dies with SIGILL. Stop here with the reason (frostline_hostcheck.py CPU_REQUIRED is the same list).
if [ "$arch" = aarch64 ]; then
  feats=" $(awk -F: '/^Features/{print $2; exit}' /proc/cpuinfo 2>/dev/null) "; cpumiss=""
  for f in ilrcpc jscvt atomics asimdrdm lrcpc sha2; do case "$feats" in *" $f "*) ;; *) cpumiss="$cpumiss $f" ;; esac; done
  cpupart=$(awk -F: '/^CPU part/{gsub(/ /,"",$2); print $2; exit}' /proc/cpuinfo 2>/dev/null)
  if [ "$feats" = "  " ]; then warn "cpu features" "no feature list in /proc/cpuinfo"
  elif [ -n "$cpumiss" ]; then bad "cpu features" "CPU part ${cpupart:-?} lacks:$cpumiss (needs ARMv8.4 at Apple M1 level: Neoverse N2/V2 or newer, e.g. Azure Dpsv6, AWS Graviton4; Graviton2, Ampere Altra and Cortex-A7x boards cannot run Frostline)"
  else ok "cpu features" "ilrcpc jscvt (part ${cpupart:-?})"; fi
fi
# /proc hidepid (noaccess, invisible, ptraceable) hides this kit's non-dumpable steps from the account's own core. Under invisible the
# core asks the namespace service about them (#2134 B'); under noaccess or ptraceable it refuses them: setup, up, look, record and
# down fail. The mount's gid= group is exempt. `frostline doctor` has the same row (canon/go/adapters/pyruntime/prochiding.go).
# proc_hiding MOUNTINFO GID...: the hidepid value that hides, or nothing.
proc_hiding() {
  local info=$1; shift
  awk -v groups=" $* " '$5 == "/proc" { split($0, p, " - "); split(p[2], f, " "); if (f[1] == "proc") o = f[3] }
    END { n = split(o, a, ","); h = ""; g = ""
          for (i = 1; i <= n; i++) { if (a[i] ~ /^hidepid=/) h = substr(a[i], 9); if (a[i] ~ /^gid=/) g = substr(a[i], 5) }
          if (g == "") g = "0"   # the kernel shows no gid= for group 0; under ptraceable it weighs no group
          if (h != "" && h != "0" && h != "off" && (h == "ptraceable" || h == "4" || index(groups, " " g " ") == 0)) print h }' "$info"
}
hide=$(proc_hiding /proc/self/mountinfo $(id -G "$ACCOUNT" 2>/dev/null) 2>/dev/null || true)   # unreadable: doctor says it later
case "$hide" in
  "") ok "proc hiding" "none for $ACCOUNT" ;;
  invisible|2) ok "proc hiding" "hidepid=$hide" ;;
  *) bad "proc hiding" "/proc is mounted hidepid=$hide: it hides this kit's own steps from $ACCOUNT's core, which refuses them (setup, up, look, record and down fail): sudo mount --options-source=mtab -o remount,hidepid=invisible /proc and use hidepid=invisible on the /proc line in /etc/fstab, or (not for ptraceable) add $ACCOUNT to the mount's gid= group and restart its user manager (it then sees every process)" ;;
esac
ps=$(getconf PAGESIZE); [ "$ps" = 4096 ] && ok "page size" "$ps" || bad "page size" "$ps (needs 4 KiB pages; 16K/64K kernels can't run Darling arm64)"
# cpus_allowed CGROUPS PROC-CGROUP N: how many of N CPUs a limit (cpu.max) of this process's group or of one above it leaves, rounded down.
# A container that was given two of 32 CPUs shows all 32. `frostline doctor` has the same row (frostline_cgroup.py cpus_allowed).
cpus_allowed() {
  local top=$1 n=$3 g q p; g=$(sed -n 's/^0:://p' "$2" 2>/dev/null); case $g in *..*) g= ;; esac; g=$top${g%/}
  while :; do
    q= p=; { read -r q p < "$g/cpu.max"; } 2>/dev/null || true
    case $q/$p in *[!0-9/]*|/*|*/|*/0*) ;; *) [ "$((q / p))" -ge "$n" ] || n=$((q / p)) ;; esac
    [ "$g" != "$top" ] || break; g=${g%/*}
  done
  echo "$n"
}
ncpu=$(nproc --all); mcpu=$(cpus_allowed /sys/fs/cgroup /proc/self/cgroup "$(env -u OMP_NUM_THREADS -u OMP_THREAD_LIMIT nproc)")   # nproc: those this process may run on
# and a limit somebody set on the phones' own group (canon/docs/DEV-BOX.md); no such group yet: no limit of its own
mcpu=$(cpus_allowed /sys/fs/cgroup <(echo "0::/user.slice/user-$ACCOUNT_UID.slice/user@$ACCOUNT_UID.service/app.slice/app-frostline.slice") "$mcpu")
if [ "$ncpu" -ge 2 ] && [ "$mcpu" -lt "$ncpu" ] && [ "$mcpu" -lt 4 ]; then warn "cpus" "$mcpu of the $ncpu this machine shows, a CPU limit (works; launches are faster with 4+)"
elif [ "$ncpu" -ge 4 ]; then ok "cpus" "$mcpu"
elif [ "$ncpu" -ge 2 ]; then warn "cpus" "$ncpu (works; launches are faster with 4+)"
else bad "cpus" "$ncpu (needs 2 or more)"; fi
# canon4.37.9 (setup 5): the machine floors, in this one block. frostline_hostcheck.py carries the same two memory numbers and
# tools/tests/test_floors.py compares them with these lines. MEASURED on fresh VMs with 4.37.8.2: setup peaks at 6.0 GiB of
# memory and 35 GB of disk; installs forced at 7.8 GiB and at 41 GB free completed and launched apps. Memory is compared in
# MiB of MemTotal, because a machine sold as 8 GiB reports about 7.7 GiB and one sold as 12 GiB about 11.6 GiB.
FLOOR_MEM_MIB=7400    # an 8 GiB machine: below this the install is refused
WARN_MEM_MIB=11400    # below a 12 GiB machine: a warning, not a refusal
DEFAULT_IOS='26.5 ios-26.5 23F77 ios-26.5-23F77 ios-26.5-23F77-arm64' # the iOS of every install, by each name that --runtime takes: the CI action reads it here before the kit is unpacked
FLOOR_DISK_GB=45      # free space for a first install (no runtime on this machine yet)
FLOOR_DISK_NO_PREWARM_GB=36 # the same with --no-prewarm (a CI runner: no first launch and no shared-cache build inside the install).
                      # It covers setup's streamed route, the runtime plus 5 % with SETUP_KEEP_FREE_GB kept; the DMG fallback
                      # asks 8.5 GB more and setup then refuses with its own message. MEASURED 12-18 on a hosted 2-vCPU arm64
                      # runner: the install, a first launch and a flow used 23 GB in all, and the runner ships with about
                      # 34 GB free, 39 GB after deleting its unused SDKs that go in seconds (canon/ci/action/install.sh)
SETUP_KEEP_FREE_GB=15 # what `frostline setup` must leave free on a first install. It was 30: with that, setup refused a machine
                      # this block had just accepted ("setup needs 17.8 GB with 30.0 GB kept free; 42.7 GB free"). The largest ask of
                      # setup is 26.3 GB (the disk image 8.5 GB + the runtime 17.8 GB, when setup needs a DMG); tests/test_floors.py checks
                      # that this number and that ask fit under FLOOR_DISK_GB
mem_mib=$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo); mem=$(awk '/MemTotal/{printf "%.1f", $2/1048576}' /proc/meminfo)
if [ "$mem_mib" -ge "$WARN_MEM_MIB" ]; then ok "memory" "${mem} GiB"
elif [ "$mem_mib" -ge "$FLOOR_MEM_MIB" ]; then warn "memory" "${mem} GiB (works; 12 GiB or more is recommended, 16 GiB is the tested size)"
else bad "memory" "${mem} GiB (needs an 8 GiB machine or larger)"; fi
# runtime_here STATE [POINTER]: the sealed runtime is on this machine: in the shared store (root's, named in /etc/frostline/store,
# where an installed box keeps it; the account's state only has the mount point) or still in a state from before the store. Sealed
# means the layer's receipt is there (a stale folder without it is not a runtime).
runtime_here() {
  local store root
  store=$(cat -- "${2:-/etc/frostline/store}" 2>/dev/null) || store=/var/lib/frostline-store
  # a one-owner store is shut to the account, so its --check looks through its view
  for root in "$1" "$store" "${store%/*}.d/${ACCOUNT_UID:-}"; do [ ! -f "$root/cache/runtimes/ios-26.5-23F77-arm64/receipt.json" ] || return 0; done
  return 1
}
# prepare_store: whether the account sees the store through an idmapped mount, or the store is kept for it alone, is settled before
# anything is downloaded (frostline_store.py prepare). A first install on a disk that takes no such mount goes on by itself, and says it.
# A rollback runs this installer over a kit from before the step (0.5.0 and older). The kit's own tool is asked, not its version: only its own
# "I do not know that word" leaves the step out, and the log says so. Any other failure, and --one-account, goes on to the step and its error.
prepare_store() {
  local others before knows tool="$PREFIX/stack/tools/frostline_store.py" one=() team=()
  if [ "$ONE_ACCOUNT" = 0 ] && ! knows=$(LC_ALL=C python3 -B "$tool" prepare --help 2>&1); then
    case "$knows" in (*"invalid choice: 'prepare'"*)
      log "the store: this kit has no step \"prepare\", so it is left out: its attach asks for the idmapped view itself"
      return 0 ;;
    esac
  fi
  others=$(others_here "$ACCOUNT_UID" | cut -f1 | paste -sd, -) || others='accounts that could not be read'
  [ "$ONE_ACCOUNT" = 0 ] || one=(--one-account)
  [ "$TEAM" = 0 ] || team=(--team)
  before=$(store_owner) || exit 1
  DOIT_NEXT="as the line above says; then run the same install command again (it resumes)" doit "How the store is shown to $ACCOUNT" \
    python3 -B "$tool" prepare --account "$ACCOUNT" --others "$others" "${one[@]}" "${team[@]}"
  if [ -z "$before" ] && [ -n "$(store_owner)" ]; then
    printf '      %s\n' "Frostline on this machine is for $ACCOUNT alone: the store lies on the disk in a folder that only root can enter," \
      "and $ACCOUNT sees it read-only. A second account or a team cannot be added here (canon/docs/DEV-BOX.md, \"A container\")."
  fi
}
# before the disk check: what earlier kit changes left behind comes back first
if [ "$FAIL" -eq 0 ] && [ "$MODE" = install ] && [ -e "$PREFIX" ]; then prune_shared_caches "$KIT"; fi
dfp="$STATE"; while [ ! -e "$dfp" ] && [ "$dfp" != / ]; do dfp=$(dirname "$dfp"); done   # canon4.26: STATE may be its own disk
free_gb=$(df --output=avail -BG "$dfp" 2>/dev/null | tail -1 | tr -dc 0-9); free_gb=${free_gb:-0}
if [ -n "$IMPORT_FROM" ]; then   # setup runs from /, so the path it is given is the resolved one
  if import_real=$(realpath -e -- "$IMPORT_FROM" 2>/dev/null); then IMPORT_FROM=$import_real; ok "import" "$IMPORT_FROM"; source_check "$IMPORT_FROM"
  else bad "import" "$IMPORT_FROM does not exist: pass the runtime .dmg, .simruntime or RuntimeRoot you got from Apple"; fi
fi
if [ -n "$IMPORT" ]; then
  if [ -n "$IMPORT_FROM" ]; then bad "import" "--import and --import-from both name a runtime: pass one"
  elif [ "$RUN_SETUP" = 0 ]; then bad "import" "--import sets up the runtime: drop --no-setup"
  elif import_real=$(realpath -e -- "$IMPORT" 2>/dev/null) && [ -f "$import_real" ]; then IMPORT=$import_real; ok "import" "$IMPORT"; source_check "$IMPORT"
  else bad "import" "$IMPORT is not a file: pass the file frostline setup --export wrote"; fi
fi
if [ "$KIT_ROUTE" = import-only ] && [ "$RUN_SETUP" = 1 ] && [ -z "$IMPORT_FROM$IMPORT" ] && ! runtime_here "$STATE"; then
  bad "runtime" "this kit takes the iOS runtime only from your own copy: run it again with --import-from PATH (Apple's iOS runtime .dmg, the folder xcodebuild -exportPath wrote, or a .simruntime copied from a Mac; docs/install.md \"Bring your own runtime\")"
fi
if [ -n "$XCTEST" ]; then
  if [ "$RUN_SETUP" = 0 ]; then bad "xctest platform" "it is derived onto the runtime: drop --no-setup"
  # resolved once: the check reads this path, and so does root's copy into the shared store (every account's tests load it)
  elif xct_real=$(realpath -e -- "$XCTEST" 2>/dev/null); then XCTEST=$xct_real; ok "xctest platform" "$XCTEST"; source_check "$XCTEST" tree
  else bad "xctest platform" "$XCTEST does not exist: pass the iPhoneSimulator.platform/Developer folder of your Xcode"; fi
  # adding it changes what the account's namespace mounts, so the namespace is made again: a device up in the old one could
  # not be cleaned up from the new one (MEASURED: its `down` answered cleanup-failed)
  live=$(as_account "$WRAP" ps --json 2>/dev/null | python3 -I -c 'import json,sys;print(json.load(sys.stdin).get("live",0))' 2>/dev/null) || live=0
  [ "${live:-0}" = 0 ] || bad "devices up" "$live up: end them first (frostline down --all --wait)"
fi
need_gb=0 why_gb=""   # 0: no first install; the update's own check says it (update_room)
if runtime_here "$STATE"; then
  # A rollback adds nothing to the disk (its kit is unpacked), so no lack of room refuses it: it may be the way out of one.
  if [ "$KIT_DIR" = 1 ]; then LAUNCH_BYTES=$(kit_room "$KIT" | json_word launch_bytes); ok "disk" "${free_gb} GB free for $STATE (this kit is already unpacked)"
  elif [ -f "$KIT" ]; then update_room "$KIT"; fi
elif [ "$PREWARM" = 0 ]; then need_gb=$FLOOR_DISK_NO_PREWARM_GB; SINGLE_USE=1; why_gb="17 GB runtime and what setting it up keeps free; --no-prewarm leaves the first launch for later"
else need_gb=$FLOOR_DISK_GB; why_gb="17 GB runtime, about 18 GB more while setting up, plus launches"; fi
# A first install onto a disk with kits but no runtime prunes first too: never the active kit, the rollback target or the kit being installed.
if [ "$MODE" = install ] && [ "$FAIL" -eq 0 ] && [ "$free_gb" -lt "$need_gb" ] && [ -L "$PREFIX" ] && [ -d "$KITS" ]; then
  short_gb=$free_gb
  prune_retired_kits 1 "$KIT_ID"
  prune_shared_caches "$KIT"   # the caches of the kits just removed
  free_gb=$(df --output=avail -BG "$dfp" 2>/dev/null | tail -1 | tr -dc 0-9); free_gb=${free_gb:-0}
  # said on the terminal: a team update runs again in its own unit and starts the log afresh
  warn "retired kits" "only ${short_gb} GB were free, so the retired kits no process uses were removed first: ${free_gb} GB free now"
fi
if [ "$need_gb" = 0 ]; then :
elif [ "$free_gb" -ge "$need_gb" ]; then ok "disk" "${free_gb} GB free for $STATE"
else
  bad "disk" "This install needs about $need_gb GB free and there are $free_gb. Nothing was changed."
  ROOM_NEXT="free $(( need_gb - free_gb )) GB on the disk that holds $STATE, then run the installer again   (it needs $why_gb)"
fi
command -v systemctl >/dev/null && [ -d /run/systemd/system ] && ok "systemd" "$(systemctl --version | head -1)" || bad "systemd" "systemd must be PID 1 (launches are systemd --user units)"
# lab 4 L4-0246 (review #5 N5): with user_allow_other, a FUSE mount in a launch folder can make the root helpers wait forever
if grep -qs '^[[:space:]]*user_allow_other' /etc/fuse.conf; then warn "fuse" "/etc/fuse.conf has user_allow_other: a FUSE mount in a launch folder can hang frostline autopsy and the image helper; remove it unless you need it"; fi

# ---- 2. packages -----------------------------------------------------------------------------------------------------
# canon4.15 (lab 3 v34 0223): the kit carries prebuilt DNS-SD and LZFSE helpers, so a C compiler is optional (local fallbacks only)
# lab 4 t90 (clean-box dogfood: `frostline test flow` on a scoreboard .json flow failed "drawn check failed: No module named 'PIL'"):
# flows check pixels (drawn content, colour, frame motion) with Pillow and numpy; they install with binutils in the background.
PKGS=(python3 git xz-utils zstd curl ca-certificates iproute2 util-linux binutils python3-pil python3-numpy)
OPT=(gdb strace bpftrace)   # canon4.35.1: build-essential installs after setup, in the foreground (below)
missing=(); for p in "${PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p"); done
pyv=$(python3 -I -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null || echo 0); python3 -I -c 'import sys;sys.exit(sys.version_info<(3,12))' 2>/dev/null && ok "python" "$pyv" || bad "python" "$pyv (needs 3.12+: the namespace service uses os.unshare and os.setns)"
mo=(); for p in "${OPT[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || mo+=("$p"); done
[ ${#mo[@]} -eq 0 ] && ok "diagnostics (optional)" "${OPT[*]}" || say INFO "diagnostics (optional)" "not installed: ${mo[*]} (frostline autopsy; frostline up --sigtrace)"

# ---- 3. kernel settings ----------------------------------------------------------------------------------------------
SYSCTL_FILE=/etc/sysctl.d/60-frostline.conf; want=(); floors=()
SYSCTL_DIRS=(/etc/sysctl.d /run/sysctl.d /usr/local/lib/sysctl.d /usr/lib/sysctl.d /lib/sysctl.d); SYSCTL_CONF=/etc/sysctl.conf
PROC_SYS=/proc/sys; HOSTSET=()
# hosts_own KEY: a setting of the machine around this container. Root in an unprivileged container (Incus, LXD) cannot write it, and
# the kernel shows it there as somebody else's file.
hosts_own() { local u; u=$(stat -c %u -- "$PROC_SYS/${1//.//}" 2>/dev/null) && [ "$u" != 0 ]; }
chk() {
  local k=$1 min=$2 cur
  cur=$(sysctl -n "$k" 2>/dev/null) || cur=0
  if [[ "$cur" =~ ^[0-9]+$ ]] && [ "$cur" -ge "$min" ]; then
    ok "sysctl $k" "$cur"
    floors+=("$k = $cur")
  else
    want+=("$k")
    floors+=("$k = $min")
    ! hosts_own "$k" || HOSTSET+=("$k=$min")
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
# file leases have to be off before an account sees the store (frostline_store.py leases_off). Said here, before iOS is downloaded.
if hosts_own fs.leases-enable && [ "$(sysctl -n fs.leases-enable 2>/dev/null)" != 0 ]; then HOSTSET+=(fs.leases-enable=0); fi
if [ ${#HOSTSET[@]} -gt 0 ]; then
  bad "host settings" "this container cannot change ${HOSTSET[*]}. Run this on the machine that runs the container, then install again: printf '%s\\n' ${HOSTSET[*]} | sudo tee /etc/sysctl.d/60-frostline.conf && sudo sysctl -p /etc/sysctl.d/60-frostline.conf"
fi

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
      chmod -R a+rX,go-w,ug-s "$1"   # no setuid or setgid file or folder in a kit, whatever the archive said
    ' _ "$KITS/$KIT_ID.partial" "$KIT"
  fi
  doit "Kit in place: $KITS/$KIT_ID" python3 -I -c "$KIT_SWITCH_PY" place "$KITS" "$KIT_ID" "$ROOT_UID"
  # Code Mode: root compiles the worker's QuickJS once into the kit, and each run loads that native code read-only
  # (goru-worker/cache.go). Without it a run compiles QuickJS itself (about 0.4 s of CPU), so a failure here stops nothing.
  # The worker runs as root only as the kit pinned it, with an empty environment.
  doit "Code Mode worker cache" sh -c '[ "$(sha256sum < "$1" | cut -d" " -f1)" = "$(cat -- "$1.sha256")" ] && env -i "$1" cache "$2" \
    || { rm -rf -- "$2" "$2.sha256"; echo "no cache: each run compiles QuickJS"; }' _ \
    "$KITS/$KIT_ID/stack/tools/frostline-goru" "$KITS/$KIT_ID/stack/tools/frostline-goru.cache"
}

# SEC-2425-r3 MED-2: what would stop the team box's cron and at placement (team_cron) stops the install here, before any change
if [ -f /etc/frostline/team.json ] || [ "$TEAM" = 1 ]; then
  why=$(team_cron_ready) || bad "team cron" "$why"
fi
# ---- the 4.38 team layout: refused, nothing changed (not even with --force) ---------------------------------------------
if [ "$OLD_TEAM" = 1 ]; then   # --uninstall ended above
  bad "team box" "this box still has the 4.38 team layout (one service user's core for every member); install alpha-4.38.33 first to migrate it, then this release"
  echo "    Next: a team administrator (in both frostline-admin and frostline-users) runs alpha-4.38.33's installer, with every member's devices"
  echo "    down first (frostline down --all as each member); the steps are canon/docs/TEAM-MIGRATION.md at git tag alpha-4.38.33 (no kit ships it)."
  echo "  Nothing was changed."; exit 1
fi
# ---- preflight result: stop before any change ---------------------------------------------------------------------------
if [ "$FAIL" = 1 ] && [ -n "$ROOM_NEXT" ]; then   # the disk alone: its own line said what is missing
  echo; [ -z "$ROOM_CAN" ] || echo "    $ROOM_CAN"
  echo "    ${D}Next:${N} $ROOM_NEXT"; [ "$MODE" != install ] || [ "$FORCE" = 1 ] || exit 1
elif [ "$FAIL" -gt 0 ]; then
  echo; echo "  ${R}${BADM}${N} ${B}This machine can't run Frostline yet${N} ($FAIL problem$([ $FAIL = 1 ] || echo s) above). Nothing was changed."
  [ "$MODE" = install ] && [ "$FORCE" = 0 ] && { echo "    ${D}Next:${N} fix them and run the installer again (or --force for an unsupported experiment)"; exit 1; }
fi
CPU_MODEL=$(lscpu 2>/dev/null | awk -F: '/Model name/{gsub(/^ +/,"",$2);print $2;exit}')
[ "$FAIL" = 0 ] && echo "  ${G}${OKM}${N} This machine is ready  ${D}(arm64 · ${PRETTY_NAME:-Linux} · kernel ${kv%%-*} · ${mcpu} CPUs · ${mem} GiB · ${free_gb} GB free)${N}"
if [ "$MODE" = install ] && [ "$ASK" = 1 ]; then
  echo
  echo "  It will install Frostline ${KIT_VER} into $PREFIX, keep its state in $STATE (account \"$ACCOUNT\"),"
  if [ "$RUN_SETUP" = 1 ] && [ -n "$IMPORT_FROM$IMPORT" ]; then echo "  then copy the iOS simulator runtime from $IMPORT_FROM$IMPORT and check every file, then build this machine's shared cache once."
  elif [ "$RUN_SETUP" = 1 ]; then echo "  then download Apple's iOS 26.5 simulator runtime (8.5 GB, anonymous) and check every file, then build this machine's shared cache once. About 12 minutes."; fi
  printf "  Go ahead? [Y/n] "; read -r ans || ans=n
  case "$ans" in (''|y|Y|yes|YES) ;; (*) echo "  Nothing was changed."; exit 0;; esac
fi
[ "$MODE" = install ] && PHASE=apply
echo
export DEBIAN_FRONTEND=noninteractive
# SEC-2425-r3 MED-2: a team member's cron and at jobs run in its own slice (team_cron, above). Security, so the install's first change:
# nothing of the kit has changed if it stops, it is not gated on the Self-test, and every install puts it back if a package or an
# admin took it away. A first --team install adds it too, before the box is made at the end (a failed Self-test then leaves it on a
# box that is no team box, where the next install removes it). A box that is no longer a team box loses it.
if [ -f /etc/frostline/team.json ] || [ "$TEAM" = 1 ]; then
  if [ "$PHASE" = apply ]; then
    DOIT_NEXT="nothing else was changed: fix what the log says, then run this installer again" \
      doit "Team box: members' cron and at jobs in their own slice" team_cron
    while IFS= read -r l; do [ -z "$l" ] || warn "team cron" "$l"; done < <(team_cron_left)
  elif ! team_cron_in_force /etc/pam.d/common-session-noninteractive; then
    would "Team box: members' cron and at jobs in their own slice"
  fi
elif [ -e /usr/share/pam-configs/frostline-team-cron ]; then
  if [ "$PHASE" != apply ]; then would "Not a team box: its cron and at profile removed"
  # no security stake on a box that is no team box: a refusal is said, and the install goes on
  elif team_cron_off >&"$LOGFD" 2>&1; then ok "team cron" "not a team box: its cron and at profile removed"
  else warn "team cron" "not a team box, but its cron and at profile could not be removed: see $LOG"; fi
fi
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
pkg_next() { echo "sudo apt-get update && sudo apt-get install -y $*   then run the same install command again (it resumes)"; }
if [ ${#missing[@]} -gt 0 ] && [ "$PHASE" = apply ]; then
  log "RUN Package lists: apt-get update -qq"; t_lists=$(date +%s)
  DOIT_EST="usually about 15 s" tick_start "Package lists (apt-get update)"
  if apt-get update -qq >&"$LOGFD" 2>&1; then tick_stop; printf '  %s%s%s %-30s %s%ss%s\n' "$G" "$OKM" "$N" "Package lists (apt-get update)" "$D" "$(( $(date +%s) - t_lists ))" "$N"
  else tick_stop; log "apt-get update failed; going on with the package lists this machine has"; warn "package lists" "could not be refreshed (apt-get update failed); going on with the lists this machine has"; fi
fi
if [ ${#early[@]} -gt 0 ]; then DOIT_NEXT=$(pkg_next "${early[*]}"); doit "Packages (${early[*]})" apt-get install -y -qq --no-install-recommends "${early[@]}"; unset DOIT_NEXT; fi
if [ ${#late[@]} -gt 0 ] && [ "$PHASE" = apply ] && [ "$RUN_SETUP" = 1 ]; then
  rm -f "$PKG_RC"; : > "$PKG_MARK"; log "RUN Packages (${late[*]}), in the background: apt-get install ${late[*]}"
  # canon4.37.2 r3: a new VM image's package index can name a version the archive no longer has (MEASURED on a pristine
  # Ubuntu 24.04 VM: python3-pil 404, apt-get rc 100, the install ended with exit 1). One `apt-get update`, then once more.
  ( apt_late() { apt-get install -y -qq --no-install-recommends -o DPkg::Lock::Timeout=600 "${late[@]}" >> "$WORK/packages" 2>&1; }
    apt_late || { echo "retry after apt-get update" >> "$WORK/packages"; apt-get update -qq >> "$WORK/packages" 2>&1; apt_late; }
    echo $? > "$PKG_RC"; rm -f "$PKG_MARK" ) &
  PKG_PID=$!; PKG_T0=$(date +%s)
  printf '  %s%s%s %-30s %sin the background%s\n' "$G" "$OKM" "$N" "Packages (${late[*]})" "$D" "$N"
elif [ ${#late[@]} -gt 0 ]; then DOIT_NEXT=$(pkg_next "${late[*]}"); doit "Packages (${late[*]})" sh -c 'apt-get install -y -qq --no-install-recommends -o DPkg::Lock::Timeout=600 "$@" || { apt-get update -qq; apt-get install -y -qq --no-install-recommends -o DPkg::Lock::Timeout=600 "$@"; }' sh "${late[@]}"; unset DOIT_NEXT
fi
[ ${#missing[@]} -eq 0 ] && ok "packages" "${PKGS[*]}"
# first-run-metal 12-14 (founder: nothing in the background that leaves a first run broken without an alert). Apps that draw with
# Metal (Flutter, Skia canvases, maps, games, camera apps) need the host's Vulkan driver (lavapipe) and libLLVM 19 for the Indium
# layer, and LLVM 19's compiler for the shaders they compile while running (canon4.35, RN Skia blank: "MSL source compilation is
# not configured"). The toolchain is pinned to the build the labs run (the MSL compiler plugin is built against it; root), or the
# current build when the archive no longer has it. `frostline record --video` and view's video stream encode with
# ffmpeg (lab 4 L4-0189); gcc is the fallback build when the kit's prebuilt DNS-SD daemon does not fit (canon4.35.1).
# They start once setup has published the runtime (its <key>.setup.json in the store), beside setup's last checks and first launch,
# one timed step each, and the install waits for them before the Self-test and prints each step there. canon4.35 r8 MEASURED apt
# steps during the runtime unpack cost ~1.5 min ("Unpack and check" 6m32s vs ~5m), so they never start before the unpack ends;
# after it, beside the first launch, they cost the install nothing (12-16 onboarding-2, fresh D8ps_v6). Nothing is detached: a
# setup that fails waits for them too. A failure says what is off until it is installed and the exact fix; `frostline up` refuses a
# Metal app on a host without them, with the same fix. FROSTLINE_NO_METAL_LIBS=1, FROSTLINE_NO_SHADER_COMPILER=1,
# FROSTLINE_NO_FFMPEG=1 and FROSTLINE_NO_BUILD_ESSENTIAL=1 are the explicit choices to skip one.
# The kit carries its own lavapipe, built against LLVM 19 (build_ours.py): the host gives it libLLVM.so.19.1 and libdrm, never
# its own Mesa (on 24.04 that is LLVM 20, a second LLVM in every Metal app).
METAL_PKGS=(libllvm19 libdrm2); mm=(); for p in "${METAL_PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || mm+=("$p"); done
[ "${FROSTLINE_NO_METAL_LIBS:-0}" = 1 ] && mm=()
LLVM_PIN="1:19.1.1-1ubuntu1~24.04.2"
SHADER_PKGS=(clang-19 llvm-19 llvm-19-dev); sm=(); for p in "${SHADER_PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || sm+=("$p"); done
[ "${FROSTLINE_NO_SHADER_COMPILER:-0}" = 1 ] && sm=()
VIDEO_PKGS=(ffmpeg); vm=(); for p in "${VIDEO_PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || vm+=("$p"); done
[ "${FROSTLINE_NO_FFMPEG:-0}" = 1 ] && vm=()
BUILD_PKGS=(build-essential); bm=(); for p in "${BUILD_PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || bm+=("$p"); done
[ "${FROSTLINE_NO_BUILD_ESSENTIAL:-0}" = 1 ] && bm=()
METAL_EST="about 30 s"; TOOLS_EST="about 45 s"   # MEASURED 12-14, fresh ubuntu:24.04 on a lab: 18-28 s and 40-42 s
METAL_STEP="Metal (GPU-drawn apps)"; METAL_OFF="frostline up refuses apps that draw with Metal (Flutter, Skia canvases, maps, games)"
TOOLS_STEP="Video encoder, C compiler"; TOOLS_OFF="record --video and view's video stream cannot encode, and a launch whose kit DNS-SD daemon does not fit cannot build one"
apt_in() { apt-get install -y -qq --no-install-recommends -o DPkg::Lock::Timeout=600 "$@"; }
pkg_apt() {   # pkg_apt PKG...: the LLVM 19 packages at LLVM_PIN (the current build when the archive no longer has it); lists refreshed first when needed
  local p pinned=()
  for p in "$@"; do case " libllvm19 ${SHADER_PKGS[*]} " in *" $p "*) pinned+=("$p=$LLVM_PIN") ;; *) pinned+=("$p") ;; esac; done
  # canon4.35 r3 (MEASURED VM): a fresh cloud image may not have universe's lists yet ("Unable to locate package clang-19")
  apt-cache show "$@" >/dev/null 2>&1 || apt-get update -qq
  apt_in "${pinned[@]}" && return 0
  echo "the pinned LLVM 19 build ($LLVM_PIN) is not in the archive, or the lists were stale: updating and installing the current build"
  apt-get update -qq && apt_in "$@"
}
pkg_steps() {
  [ $(( ${#mm[@]} + ${#sm[@]} )) -eq 0 ] || pkg_step "$METAL_STEP" "$METAL_OFF" "$METAL_EST" "${mm[@]}" "${sm[@]}"
  [ $(( ${#vm[@]} + ${#bm[@]} )) -eq 0 ] || pkg_step "$TOOLS_STEP" "$TOOLS_OFF" "$TOOLS_EST" "${vm[@]}" "${bm[@]}"
}
pkg_step() {   # pkg_step "what" "what is off until it lands" "about how long" PKG...: one timed step; the install waits for it
  local d="$1" off="$2" est="$3" t; shift 3; t=$(date +%s)
  if [ "$PHASE" != apply ]; then would "$d" "beside setup's first launch, waited for ($est): $*"; return 0; fi
  printf '  %s%s%s %-30s %sinstalling %s (%s%s); without it %s%s\n' "$D" "…" "$N" "$d" "$D" "$*" "$est" "${PKG_WHEN:-}" "$off" "$N"
  log "RUN $d: apt-get install $*"
  if pkg_apt "$@" >&"$LOGFD" 2>&1; then printf '  %s%s%s %-30s %s%ss%s\n' "$G" "$OKM" "$N" "$d" "$D" "$(( $(date +%s) - t ))" "$N"
  else warn "$d" "NOT installed (log: $LOG): until it is, $off. Fix: sudo apt-get update && sudo apt-get install -y $*"; fi
}
PKG_STEPS_PID=""
pkg_steps_beside() {   # the package steps once setup's runtime is in the store (or not at all, when setup ends first); output kept
  [ $(( ${#mm[@]} + ${#sm[@]} + ${#vm[@]} + ${#bm[@]} )) -gt 0 ] || return 0
  local store; store=$(cat -- /etc/frostline/store 2>/dev/null) || store=/var/lib/frostline-store
  ( until compgen -G "$store/cache/runtimes/*.setup.json" > /dev/null; do [ -e "$WORK/setup.done" ] && exit 0; sleep 1; done
    while [ -n "$PKG_PID" ] && [ -e "$PKG_MARK" ]; do sleep 1; done   # the background packages above hold apt's lock until they end
    : > "$WORK/pkgsteps.ran"; PKG_WHEN=", beside setup" pkg_steps ) > "$WORK/pkgsteps" 2>&1 &
  PKG_STEPS_PID=$!
}
pkg_steps_join() {   # wait for them and print their lines; steps setup's runtime never started run here, in the foreground
  : > "$WORK/setup.done"
  if [ -n "$PKG_STEPS_PID" ]; then
    DOIT_EST="started beside setup" tick_start "Packages for Metal, video, builds"; wait "$PKG_STEPS_PID"; tick_stop
    cat "$WORK/pkgsteps" 2>/dev/null; rm -f "$WORK/pkgsteps"; PKG_STEPS_PID=""
    [ ! -e "$WORK/pkgsteps.ran" ] || return 0
  fi
  pkg_steps
}
if [ ${#want[@]} -gt 0 ] || ! cmp -s "$SYSCTL_FILE" <(sysctl_config); then
  doit "Kernel settings (inotify, map count, pids)" apply_sysctl_floors
fi
# A line that another owner loads after Frostline's file wins at the next boot (GitHub's runner images pin two in /etc/sysctl.conf).
# The values in force now are at the floors, so the install goes on; Frostline edits no file that is not its own.
while IFS= read -r line; do
  [ -n "$line" ] || continue
  warn "sysctl after a reboot" "$line is loaded after $SYSCTL_FILE and lowers that setting again at the next boot: raise or remove the line"
done < <(sysctl_later_overrides)

# ---- 4. the account and lingering --------------------------------------------------------------------------------------
# Frostline runs in the account's own systemd user manager, which must run without a login: lingering. A person may turn it on for
# themselves (polkit set-self-linger); the installer does it for them.
ok "account" "$ACCOUNT (uid $ACCOUNT_UID, $ACCOUNT_HOME)"
lg=$(loginctl show-user "$ACCOUNT" -p Linger --value 2>/dev/null || echo no)
[ "$lg" = yes ] && ok "lingering" "$ACCOUNT" || doit "Lingering for $ACCOUNT (systemd --user)" loginctl enable-linger "$ACCOUNT"
if [ "$PHASE" = apply ] && ! [ -S "/run/user/$ACCOUNT_UID/bus" ]; then
  doit "The user manager of $ACCOUNT" sh -c "systemctl start user@$ACCOUNT_UID.service && for i in 1 2 3 4 5 6 7 8 9 10; do [ -S /run/user/$ACCOUNT_UID/bus ] && exit 0; sleep 1; done; exit 1"
fi

# ---- 5. the service-user layout (4.38 and older) ------------------------------------------------------------------------
# Until 4.38 Frostline ran as a `frostline` service user behind a sudoers file, a root-owned caller policy and system units. A box
# in that layout is moved here, once and in this order: the state is read as it is (never chowned: its views share inodes with the
# sealed kit), every device must be down, the old units, sudo rules and policy go, and the apps and their data are COPIED into the
# account's own state. The old state folder is left for the person to delete, its contents untouched; its top folder is closed to every
# account but root when nothing reads it any more (close_old_state, the end of this installer). Nothing is kept as a way back: a rollback
# below this kit across this move is refused.
OLD_STATE=""; OLD_SVC=""
if [ "$OLD_LAYOUT" = 1 ]; then
  OLD_STATE=$(head -1 /etc/frostline/state 2>/dev/null || true); OLD_STATE=${OLD_STATE:-/var/lib/frostline}
  OLD_SVC=$(head -1 /etc/frostline/user 2>/dev/null || true); OLD_SVC=${OLD_SVC:-frostline}
  if [ "$OLD_SVC" = "$ACCOUNT" ]; then bad "service user" "$ACCOUNT is the old service user itself: install for a person's account (--user NAME)"; fi
  warn "old layout" "the $OLD_SVC service user's layout is moved to $ACCOUNT's own (state copied from $OLD_STATE; every device must be down)"
fi
# ---- 6. files ---------------------------------------------------------------------------------------------------------
# The core is held for the whole switch by a lock in the name of its account, then stopped, socket included. Both user units carry
# ConditionPathExists=!/etc/frostline/core-switch.lock and frostline-core refuses to serve while it exists, so no start, by a
# connection, a dependency or by hand, runs against a half-replaced kit, whether it was running or not. The units step below removes
# the lock only after the new units are written. The lock counts only while its installer lives: it is a link to a folder in /run that
# belongs to a unit which ends with this process, however that ends (a kill, a power cut). MEASURED 12-23: a plain file stayed then, and no
# phone started any more, after a reboot either. Both kits are whole at every moment (KIT_SWITCH_PY on_disk), and until the units are
# written they name the old one, so the old core comes back.
# KITS/.unfinished says from the hold to the very end that an install is under way: from which kit, to which, by whose installer, and the same
# folder in /run. With that folder gone it was cut off, and `frostline doctor` and `frostline update` (unfinished_install) say and finish it.
# An active kit without that code (0.2.0) has a core that does not follow the link either: there the unit takes its link away at its end.
# A plain file is an older installer's: it stays until an install finishes.
# /etc/frostline holds only this lock and the admin's switches (run, ksm, probe-origins).
CORE_HOLD_SH='set -e
lock=/etc/frostline/core-switch.lock; mine=frostline-switch-$1; mark=$4/.unfinished; goes=
grep -qs "def unfinished_install" "$2/stack/tools/frostline_update.py" ||
  goes="ExecStopPost=/usr/bin/find $lock -maxdepth 0 -lname /run/$mine -delete"
install -d -o root -g root -m 0755 /etc/frostline
systemd-run --quiet --collect --service-type=exec --unit="$mine" -p RuntimeDirectory="$mine" ${goes:+-p "$goes"} \
  tail -s 0.2 --pid="$1" -f /dev/null
chown "$3" "/run/$mine"
printf "{\"from\": \"%s\", \"to\": \"%s\", \"by\": \"%s\", \"runs\": \"/run/%s\"}\n" "$5" "$6" "$7" "$mine" > "$mark.new"   # kit names: no quote in them
chmod 0644 "$mark.new"; sync -- "$mark.new"; mv -fT "$mark.new" "$mark"
[ -L "$lock" ] || [ ! -e "$lock" ] || exit 0
ln -sfT "/run/$mine" "$lock.new" && mv -fT "$lock.new" "$lock"'
# 12-14 (canary lab 9, 4.38.38): a warm start's bgcache up then down had the core start `_cache-kick --retention`, a detached job in the
# core's own unit (KillMode=process), and the switch stopped the core 0.7 s later: "Unit process 10681 (python3) remains running after
# unit stopped", the restart refused on that leftover and the switch lock stayed, so the core was down until a reboot. The kit that
# started the job is the one being replaced (a 4.38.38 box runs this installer), so the installer deals with it: after the stop it
# waits for the unit's cgroup to empty (CORE_SETTLE_S; the retention pass's own budget is 20 s), then ends the account's own
# `frostline.py _cache-kick` and `_cache-build` jobs and `readahead.py replay-order` page prefetches still in it (lab 8 12-14: a warm start's replay
# outlived "Stop runtime page prefetch" and refused the restart the same way), each by a pidfd opened before its owner and command
# line are checked (a reused pid is never signalled), and waits CORE_END_S more. One job is not waited for: the page recorder of a phone
# that is gone (phone_gone below). A start that the hold itself ends leaves one behind, and it would go on for 240 s: MEASURED 12-23, an
# update from 4.38.48 held the core for 37 s instead of 7 s for it, and every `up` in that time was refused. Anything else left, or a
# job that will not end, refuses the switch before anything was switched: the lock is released and the old core's socket started again,
# and what is left is printed with its recovery.
CORE_SETTLE_S=30; CORE_END_S=10
CORE_JOBS_PY='import os, signal, sys
procs, uid = sys.argv[1], int(sys.argv[2])
gone_only = sys.argv[3:] == ["gone"]   # only page recorders whose phone is gone
def words(pid):
    with open("/proc/%d/cmdline" % pid, "rb") as f:
        return f.read().split(b"\0")
def started(pid):   # in clock ticks since boot
    with open("/proc/%d/stat" % pid) as f:
        return int(f.read().rsplit(")", 1)[1].split()[19])
def phone_gone(pid, argv):
    """readahead.py trace RECORD STOP: its phone never showed a first screen (the supervisor makes STOP then), the `up` that made the
    recorder ended, and no supervisor started since. A recorder that cannot say so counts as one whose phone runs."""
    mark = b"FROSTLINE_READAHEAD_TRACE_PID="
    try:
        stop = argv[argv.index(b"trace") + 2]
        with open("/proc/%d/environ" % pid, "rb") as f:
            up = next(int(e[len(mark):]) for e in f.read().split(b"\0") if e.startswith(mark))
    except (ValueError, IndexError, StopIteration):
        return False
    if not stop.startswith(b"/") or up <= 0:
        return False
    stop = b"/proc/%d/root" % pid + stop   # as the recorder sees it: the state folder of an account is mounted in its namespace only
    if not os.path.isdir(os.path.dirname(stop)) or os.path.lexists(stop):
        return False
    born = started(pid)
    try:
        if started(up) <= born:
            return False   # a process that got the number later is not that `up`
    except OSError:
        pass   # it ended
    for p in filter(str.isdigit, os.listdir("/proc")):
        try:
            if b"_supervise" in words(int(p)) and started(int(p)) >= born:
                return False
        except OSError:
            pass   # it ended meanwhile
    return True
with open(procs) as f:
    pids = [int(x) for x in f.read().split()]
for pid in pids:
    try:
        fd = os.pidfd_open(pid)
    except OSError:
        continue   # gone
    try:
        with open("/proc/%d/status" % pid) as f:   # real, effective, saved and filesystem uid: each that of the account
            uids = next((line.split()[1:5] for line in f if line.startswith("Uid:")), [])
        argv = words(pid)
        signal.pidfd_send_signal(fd, 0)   # still the process the pidfd holds: what was read is its
        ours = len(uids) == 4 and all(int(u) == uid for u in uids)
        # the core own detached jobs: its cache kick and cache job (frostline.py _cache-kick, _cache-build), its page prefetch (readahead.py
        # replay-order) and its page recorder (readahead.py trace), which goes on for 240 s after a start that was refused: MEASURED 12-23,
        # 3 of 3 updates after such a start ended with "end it by the pid above (kill PID)"
        job = any(a.endswith(b"/stack/tools/frostline.py") for a in argv) and (b"_cache-kick" in argv or b"_cache-build" in argv) \
            or any(a.endswith(b"/stack/tools/readahead.py") for a in argv) and (b"replay-order" in argv or b"trace" in argv)
        if gone_only:
            job = job and argv[1:-1].count(b"trace") == 1 and phone_gone(pid, argv)
        if ours and job:
            signal.pidfd_send_signal(fd, signal.SIGTERM)
            print("ended the core job left in its unit: %d %s" % (pid, b" ".join(argv).decode(errors="replace")[:200]))
    except OSError:
        pass   # it ended meanwhile
    finally:
        os.close(fd)'
core_unit_pids() {   # core_unit_pids CGROUP: the live processes in the core unit's cgroup
  local p
  for p in $(cat -- "/sys/fs/cgroup$1/cgroup.procs" 2>/dev/null); do [ ! -e "/proc/$p" ] || echo "$p"; done
}
build_in_core() {   # 0 when the shared-cache build or a hidden phone of the kit's own (KIT_JOBS) runs in the core's unit; setup starts its build outside
  local cg p
  cg=$(user_ctl show -P ControlGroup frostline-core.service 2>/dev/null) || cg=''
  [ -n "$cg" ] || return 1
  for p in $(core_unit_pids "$cg"); do
    tr '\0' ' ' 2>/dev/null < "/proc/$p/cmdline" | grep -qE '/stack/tools/frostline\.py (_cache-build|_supervise (bgcache|lsprep|kbd|prewarm)-)' && return 0
  done
  return 1
}
core_jobs_settle() {   # 0 once the stopped core's unit holds no process (its own cache jobs ended after CORE_SETTLE_S), else 1
  local cg ended=0 end
  cg=$(user_ctl show -P ControlGroup frostline-core.service 2>/dev/null) || cg=''
  [ -n "$cg" ] || return 0
  end=$((SECONDS + CORE_SETTLE_S))
  while [ -n "$(core_unit_pids "$cg")" ]; do
    [ "$ended" = 1 ] || python3 -I -c "$CORE_JOBS_PY" "/sys/fs/cgroup$cg/cgroup.procs" "$ACCOUNT_UID" gone || true
    if [ "$SECONDS" -ge "$end" ]; then
      [ "$ended" = 0 ] || return 1
      python3 -I -c "$CORE_JOBS_PY" "/sys/fs/cgroup$cg/cgroup.procs" "$ACCOUNT_UID" || true
      ended=1; end=$((SECONDS + CORE_END_S))
    fi
    sleep 0.5
  done
  return 0
}
# The install that was cut off after its switch goes on: where it began stays in the mark, or `update --rollback` would not know the way back
BEGAN_PY='import json, sys
m = json.loads(sys.argv[1] or "{}")
if m.get("to") != sys.argv[2]: sys.exit(1)
print(m["from"], m["by"], sep="|")'
hold_core() {
  local held=0 from=${old_kit##*/} by=$KIT_ID began
  [ "$LEGACY" = 0 ] || from=$OLD_ID
  case "$SELF_KIT" in ("$KITS"/*) by=${SELF_KIT##*/} ;; esac   # a rollback: the installer of the kit that is left
  if [ "$from" = "$KIT_ID" ] && began=$(python3 -I -c "$BEGAN_PY" "${MARK_BEFORE:-}" "$KIT_ID" 2>/dev/null); then IFS="|" read -r from by <<< "$began"; fi
  [ ! -e /etc/frostline/core-switch.lock ] || held=1   # an earlier install that did not finish: its kit may be half-switched
  python3 -I -c "$KIT_SWITCH_PY" kits "$KITS" "$ROOT_UID" || return 1   # the mark below goes into it, and a machine without Frostline has none yet
  sh -c "$CORE_HOLD_SH" _ "$$" "$PREFIX" "$ACCOUNT_UID" "$KITS" "$from" "$KIT_ID" "$by" || return 1
  user_ctl stop frostline-core.socket frostline-core.service >/dev/null 2>&1 || true
  core_jobs_settle && return 0
  if [ "$held" = 1 ]; then core_unit_left held || true; else core_unit_left || true; fi   # what is left, and its recovery
  if [ "$held" = 1 ]; then   # SEC-2971 F1: never bring a core back on that kit, nor drop the box-wide hold members' cores keep
    echo "the core's switch lock was already there (an earlier install did not finish): it stays, and the core stays down" >&2
    return 1
  fi
  rm -f /etc/frostline/core-switch.lock   # nothing was switched: the old core comes back
  user_ctl start frostline-core.socket >/dev/null 2>&1 || true
  echo "nothing was switched: the core's switch lock is released and its socket started again" >&2
  return 1
}
# core_unit_left [failed|held]: 0 when the held core's unit holds no process. A process left in it (a supervisor the core started) keeps the
# unit from starting again ("Socket service frostline-core.service already active, refusing"): the cause and the recovery are printed
# and nothing is killed. With "failed" (its restart failed) the recovery is printed even with nothing left in it. With "held" (the
# switch lock stays: an earlier install did not finish) the recovery is the installer again: no start runs while the lock is there. The installer never
# runs the fd store clean itself, even with the cgroup empty: the store holds the core's control channels to the supervisors of devices
# up in their own units (FileDescriptorStorePreserve=yes), handed back at the next start, and a held core with devices up sits in
# dead-resources-pinned normally; a clean drops those channels, which is the account's call.
core_unit_left() {
  local sub cg pids='' p
  sub=$(user_ctl show -P SubState frostline-core.service 2>/dev/null) || sub=''
  cg=$(user_ctl show -P ControlGroup frostline-core.service 2>/dev/null) || cg=''
  [ -z "$cg" ] || pids=$(cat -- "/sys/fs/cgroup$cg/cgroup.procs" 2>/dev/null) || pids=''
  [ -n "$pids" ] || [ "${1:-}" = failed ] || return 0
  {
    if [ -n "$pids" ]; then
      echo "processes left in the core's unit frostline-core.service (${sub:-unknown}) keep it from starting again:"
      for p in $pids; do echo "  $p $(tr '\0' ' ' 2>/dev/null < "/proc/$p/cmdline")"; done
      echo "recovery, as $ACCOUNT: the core is down, so frostline down cannot reach them; each is a device's supervisor or a job of the"
      echo "  core's: if it is not a device you use, end it by the pid above (kill PID), then"
    else echo "the core did not start again (frostline-core.service: ${sub:-unknown}); recovery, as $ACCOUNT:"; fi
    if [ "${1:-}" = held ]; then
      echo "  run the same install command again: the core's switch lock stays until an install finishes, and no start of"\
" frostline-core.socket or .service runs while it is there"
    else
      echo "  systemctl --user clean --what=fdstore frostline-core.service && systemctl --user start frostline-core.socket"
      echo "then run the same install command again (it resumes)"
    fi
  } >&2
  return 1
}
# An update from a kit that knew a session's supervisor by pid alone (before #2134): the new core judges such a record's supervisor
# gone, so it would mark a running device failed and give its slot away. Prints the account's devices that run on such a record.
# With own-jobs (the account whose old warm-up stop_old_cache_session stops, below): the kit's own jobs on bgcache are not devices.
PRE_INODE_LIVE_PY='
import json, os, re, sqlite3, sys
path = os.path.join(sys.argv[1], "control-socket/tap-state.sqlite")
own_jobs = sys.argv[2:] == ["own-jobs"]
if not os.path.exists(path):
    sys.exit(0)
db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)   # any failure exits non-zero: the switch is refused
if not db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", ("session_docs",)).fetchone():
    sys.exit(0)
with open("/proc/sys/kernel/random/boot_id") as f:
    boot = f.read().strip()
for device, doc in db.execute("SELECT device, doc FROM session_docs ORDER BY device"):
    try:
        s = json.loads(doc)
    except ValueError:
        continue
    if not isinstance(s, dict) or s.get("state") in ("ended", "failed") or s.get("supervisor_ino"):
        continue
    if own_jobs and device == "bgcache" and re.fullmatch(os.environ.get("KIT_JOBS") or r"(?!)", str(s.get("id"))):
        continue   # KIT_JOBS, as STOP_BG_SESSION_PY reads it: the installer stops it before the switch
    pid = s.get("supervisor_pid")
    if (s.get("boot_id") and s["boot_id"] != boot) or not isinstance(pid, int) or pid <= 1:
        continue
    try:
        os.close(os.pidfd_open(pid))
    except OSError:
        continue
    print(device)
'
# The old service-user layout moves only with every device down: the records of its state store, judged by the rule the core uses
# (service.Judge; frostline_core.read_session and supervisor_alive). Read as the account that owns them, read-only. Prints the
# devices that are live.
OLD_LAYOUT_LIVE_PY='
import json, os, sqlite3, sys, time
state, source, scope = sys.argv[1:4]
def records():
    path = os.path.join(state, "control-socket/tap-state.sqlite")
    try:
        os.stat(path)
    except FileNotFoundError:
        return
    db = sqlite3.connect("file:%s?mode=ro" % path, uri=True)   # any failure exits non-zero: the move is refused
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", ("session_docs",)).fetchone():
        yield from db.execute("SELECT device, doc FROM session_docs ORDER BY device")
def number(x):
    return x if isinstance(x, (int, float)) else None
def proc(pid, name):
    try:
        with open("/proc/%d/%s" % (pid, name), "rb") as f:
            return f.read()
    except OSError:
        return b""
def live(s):
    if s.get("state") in ("ended", "failed"):
        return False
    with open("/proc/sys/kernel/random/boot_id") as f:
        boot = f.read().strip()
    if s.get("boot_id") and s["boot_id"] != boot:
        return False
    pid, now = s.get("supervisor_pid"), time.time()
    if not isinstance(pid, int) or pid <= 0:   # an up between its record and its supervisor, for 600 s
        t = number(s.get("t_up"))
        return t is not None and now - t < 600
    argv = proc(pid, "cmdline").split(bytes(1))
    if any(a.endswith(b"frostline.py") for a in argv) and b"_supervise" in argv and str(s.get("id")).encode() in argv:
        return True
    t = number(s.get("supervisor_t"))   # 3 s of grace for a supervisor just started: any live process, not a zombie
    stat = proc(pid, "stat")
    return t is not None and 0 <= now - t < 3 and stat[stat.rfind(b")") + 2:][:1] not in (b"Z", b"X", b"")
for device, doc in records():
    if scope == "members" and device in ("bgcache", "bgls"):   # the host own jobs: the installer stops them itself
        continue
    try:
        s = json.loads(doc)
    except ValueError:
        continue
    if isinstance(s, dict) and live(s):
        print(device)
'
# ROOT-RULING-engine-1130 "State: SQLite only": owners and sessions live in the state store and nowhere else. The one-time move
# of a kit's owner.json and session.json files into it, and the export back for a rollback, are gone, so a switch between a
# kit with the store (alpha-4.38.8 and newer; kit_session_source) and a kit without it can carry nothing across: it is refused,
# before anything is touched (the core is not held yet).
# refuse_older_than_one_owner NEW_KIT_DIR: a kit from before the one-owner store asks for an idmapped view, which such a machine cannot make
refuse_older_than_one_owner(){
  local one; one=$(store_owner) || exit 1
  [ -n "$one" ] && [ -n "$1" ] && [ ! -f "$1/stack/tools/frostline_store_mode.py" ] || return 0
  bad rollback "that kit cannot use this machine's store, which is kept on the disk for one account: it would start no phone. To go back to it, uninstall with the shared parts first (docs/install.md)"
  exit 1
}
refuse_store_crossing(){ # OLD_KIT_DIR NEW_KIT_DIR ("" = a tarball of this installer kit, which has the store)
  local old new=store way why
  old=$(kit_session_source "$1")
  [ -z "$2" ] || new=$(kit_session_source "$2")
  case "$old $new" in
    "files store") way=upgrade why="update to alpha-4.38.8 (or newer) first: the one-time move of owner.json/session.json into the state store is gone" ;;
    "store files") way=rollback why="cannot roll back below the state store (alpha-4.38.8 and newer keep owners and sessions in it)" ;;
    *) return 0 ;;
  esac
  bad "$way" "$why"
  exit 1
}
# The app registry's records (who added a shared app, the build it came from, its launch recipe) are rows of the state store in this
# kit, and three files beside each app in a kit before it (alpha-4.38.x). Rolling back to such a kit writes the rows out as the files and
# empties the table, in one transaction (as the service user, the core being held), so the older kit finds its apps as it left them
# and the next start of this kit imports whatever the files hold by then (the older kit's changes win). A kit that has the records is
# recognised by its core: only it holds the table's name. Delete this with the last kit that reads the files.
APPS_TO_FILES_PY='
import json, os, sqlite3, sys
state = sys.argv[1]
path = os.path.join(state, "control-socket/tap-state.sqlite")
if not os.path.exists(path):
    print("no state store: nothing to write"); sys.exit(0)
db = sqlite3.connect(path, timeout=30, isolation_level=None)
db.execute("BEGIN IMMEDIATE")
if not db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", ("app_records",)).fetchone():
    print("no app records: nothing to write"); sys.exit(0)
apps = os.path.join(state, "apps")
def put(path, text):
    tmp = "%s.%d" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(json.loads(text), sort_keys=True) + "\n")
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)
n = 0
for entry, by, source, launch in db.execute("SELECT entry, added_by, source, launch FROM app_records").fetchall():
    parts = entry.split("/")
    if len(parts) > 2 or any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        continue
    folder = os.path.join(apps, *parts[:-1])
    if os.path.islink(folder) or not os.path.isdir(os.path.join(folder, parts[-1] + ".app")):
        continue   # the app is gone, or its owner folder is a link
    stem = os.path.join(folder, parts[-1])
    if by is not None:
        put(stem + ".added.json", json.dumps({"by": by}))
    if source is not None:
        put(stem + ".source.json", source)
    if launch is not None:
        put(stem + ".launch.json", launch)
    n += 1
db.execute("DELETE FROM app_records")
db.execute("DELETE FROM meta WHERE key = ?", ("legacy_apps_imported",))   # the next start of the newer kit takes the files in
db.execute("COMMIT")
print("app records written to files: %d" % n)
'
apps_for_old_kit(){ # OLD_KIT_DIR NEW_KIT_DIR: the kit being replaced has the records in the store, the kit being activated reads files
  grep -aq app_records "$1/libexec/frostline-core" 2>/dev/null || return 0
  ! grep -aq app_records "$2/libexec/frostline-core" 2>/dev/null || return 0
  doit "App records to files for $(basename -- "$2")" as_user "$RUN_ACCOUNT" python3 -I -c "$APPS_TO_FILES_PY" "$RUN_STATE"
}
old_kit=''; new_kit=''; [ "$KIT_DIR" != 1 ] || new_kit=$KIT
if [ "$PHASE" = apply ] && [ -e "$PREFIX" ]; then old_kit=$(readlink -f -- "$PREFIX"); fi
[ -z "$old_kit" ] || refuse_store_crossing "$old_kit" "$new_kit"   # before anything is touched
[ -z "$old_kit" ] || refuse_older_than_one_owner "$new_kit"
if [ "$OLD_LAYOUT" = 1 ] && [ "$PHASE" = apply ]; then   # the old service user's devices: all down before the layout moves
  if live=$(as_user "$OLD_SVC" python3 -I -c "$OLD_LAYOUT_LIVE_PY" "$OLD_STATE" store members 2>/dev/null); then
    [ -z "$live" ] || { bad "devices up" "the old layout moves only with every device down (frostline down --all); up now: ${live//$'\n'/ }"; exit 1; }
  else bad "devices up" "the old layout's session records could not be read ($OLD_STATE), so it is not moved"; exit 1; fi
fi
# The kit being replaced runs, and keeps its records, in the state of whoever owns the box now: the old service user on the old layout.
RUN_STATE=${OLD_STATE:-$STATE}; RUN_ACCOUNT=${OLD_SVC:-$ACCOUNT}; RUN_UID=$(id -u "$RUN_ACCOUNT" 2>/dev/null || echo "$ACCOUNT_UID")
if [ -n "$old_kit" ] && ! grep -q supervisor_ino "$old_kit/stack/tools/frostline_core.py" 2>/dev/null; then   # once: to pidfs inodes
  inode_accounts=$RUN_ACCOUNT
  if [ -f /etc/frostline/team.json ]; then
    inode_accounts=$(python3 -I -c 'import json, sys; print("\n".join(json.load(open(sys.argv[1]))["members"]))' /etc/frostline/team.json) || { bad "devices up" "/etc/frostline/team.json could not be read: the switch to pidfs-inode records is refused"; exit 1; }
  fi
  while IFS= read -r acct; do
    [ -n "$acct" ] || continue
    st="$(getent passwd "$acct" | cut -d: -f6)/.local/state/frostline"; own=""; [ "$acct" != "$RUN_ACCOUNT" ] || { st=$RUN_STATE; own=own-jobs; }
    if live=$(as_user "$acct" KIT_JOBS="$KIT_JOBS" python3 -I -c "$PRE_INODE_LIVE_PY" "$st" ${own:+"$own"} 2>/dev/null); then
      [ -z "$live" ] || { bad "devices up" "$acct's devices were launched by a kit that knew their supervisor by pid alone; this kit would judge them gone: run frostline down --all as $acct, then this installer again; up now: ${live//$'\n'/ }"; exit 1; }
    else bad "devices up" "$acct's session records could not be read ($st): the switch to pidfs-inode records is refused"; exit 1; fi
  done <<< "$inode_accounts"
fi
# exit 3: devices are up (the only step that refuses so; callers can tell it from a failed install, rc 1)
if [ "$UPGRADE" = 1 ]; then DOIT_RC=3 DOIT_NEXT="as the account named above, fix its runner folder, then this installer again (the core was not touched)" doit "Check each account's runner folder" move_runner_state check; fi
[ "$PHASE" != apply ] || trap on_exit EXIT   # SEC-3084: from the guard on, any exit starts the first setups it ended again
BUILD_LEFT=$(mktemp) || BUILD_LEFT=/dev/null   # what end_interrupted_build has to say: the output of a step goes to the log alone
if [ -e "$PREFIX" ]; then DOIT_RC=3 DOIT_NEXT="as each account named above, frostline down --all, then this installer again (the core was not touched)" doit "End the free warm-pool standbys" stop_free_standbys; fi
[ ! -s "$BUILD_LEFT" ] || warn "cache build" "$(cat -- "$BUILD_LEFT")"
[ "$BUILD_LEFT" = /dev/null ] || rm -f -- "$BUILD_LEFT"
# After the standbys' end: each `down` makes the core start the job again for what it still has to record (order records, the first
# keyboard). It then waits for a quiet machine, up to 30 minutes at no load, or runs a phone of its own, and a core with either in its
# unit is not held: MEASURED 12-23, an update refused after 58 s with "end it by the pid above (kill PID)". The same kit once more (an
# install that was cut off) met it too: rc 1 after 45 s, while the build that the first `up` had asked for ran in that unit. A build of this
# kit outside of it goes on.
if [ "$UPGRADE" = 1 ] || build_in_core; then   # canon4.23: the old kit's background jobs (and, on an unversioned kit, its devices)
  # canon4.34: the background shared-cache job setup starts runs outside that manager and outlived it: after an update it kept the
  # background lock (reorder passes, ~30 min), so the new kit's cache never built and every launch ran uncached beside its launches
  # (MEASURED fresh VM, 65-75 s per app). Stop it by the PID in its own holder file, after checking that PID is that job.
  # canon4.35.2 (review): the holder file is the service user's, so root reads it without following a link and signals a pidfd
  # opened BEFORE the identity check (that job, that user), never a bare PID that could be reused after the check.
  BGH="$RUN_STATE/frostline-agent/bgcache.holder"
  if [ -e "$BGH" ] || [ -L "$BGH" ]; then
    # A recovering update keeps the worker for the staged kit. Retrying that kit also keeps its existing worker.
    doit "Reconcile the background shared-cache job" python3 -I -c "$STOP_BG_PY" "$BGH" "$RUN_ACCOUNT" ""
  fi
  doit "Stop the old kit shared-cache warm-up" stop_old_cache_session "$RUN_STATE/frostline-agent" "$RUN_ACCOUNT" ""
fi
# The room is the last refusal: a way out from the hold on must bring the core back (core_let_go), unless an earlier install left the hold
if [ "$PHASE" = apply ] && [ "$RESUME" = 0 ]; then room_from_prev || exit 1; fi
if [ "$PHASE" = apply ]; then MARK_BEFORE=$(cat -- "$KITS/.unfinished" 2>/dev/null) || MARK_BEFORE=; outlive_reader; fi
if [ "$PHASE" = apply ] && [ ! -e /etc/frostline/core-switch.lock ]; then CORE_HELD=1; fi
doit "Hold the Frostline core for the switch" hold_core
if [ "$UPGRADE" = 1 ]; then doit "Move the runner folder to STATE/launch" move_runner_state move; fi
if [ "$UPGRADE" = 1 ]; then
  if [ -f /etc/systemd/system/frostline-readahead.service ]; then
    doit "Stop runtime page prefetch" systemctl stop frostline-readahead.service
  fi
  if [ -f /etc/systemd/user/frostline-readahead.service ]; then
    doit "Stop runtime page prefetch" user_ctl stop frostline-readahead.service
  fi
  doit "Clear the previous kit's boot replay selection" as_user "$RUN_ACCOUNT" rm -f -- "$RUN_STATE/protected/readahead/.gen-last.json"
  # root ruling 9: running devices are not stopped; they keep their kit. Only an unversioned kit's devices are, once.
  if [ "$LEGACY" = 1 ]; then
    doit "Stop the running Frostline (once: unversioned kit)" systemctl stop "user@$RUN_UID.service"
    doit "Old kit to $KITS/$OLD_ID" python3 -I -c "$KIT_SWITCH_PY" adopt "$PREFIX" "$KITS" "$OLD_ID" "$ROOT_UID"
    doit "Start the user manager again" systemctl start "user@$RUN_UID.service"
  fi
fi
# fair_shares_from TARGET OUTGOING: prints OUTGOING when a team box goes from a kit that lends memory to one that does not (a rollback);
# decided from the kits, so an install that resumes after the switch does it too
fair_shares_from() {
  [ -f /etc/frostline/team.json ] && [ -n "$2" ] && grep -q '"fair-shares"' "$2/stack/tools/frostline_nsd.py" 2>/dev/null \
    && ! grep -q '^def member_ceilings' "$1/stack/tools/frostline_arbiter.py" 2>/dev/null && printf '%s\n' "$2"
}
# The old service-user layout (4.38 and older) is moved after the new kit is in place (see move_old_layout).
if [ "$PHASE" != apply ]; then
  :
elif [ "$RESUME" = 0 ]; then
  if [ -L "$PREFIX" ] || [ ! -e "$PREFIX" ]; then   # versioned: unpack beside the active kit, then flip PREFIX
    stage_kit
    if [ -L "$PREFIX" ]; then apps_for_old_kit "$(readlink -f -- "$PREFIX")" "$KITS/$KIT_ID"; fi
    # SEC-2425-r2 M1: a kit that does not lend memory (a rollback) would never lower a borrower's raised ceiling; the active kit puts
    # every member's ceiling back to its share first (borrowed work past a share ends), and again after the namespace service restarts
    if from=$(fair_shares_from "$KITS/$KIT_ID" "$old_kit"); then
      /usr/bin/python3 -IB "$from/stack/tools/frostline_nsd.py" fair-shares \
        && ok "memory ceilings" "every member back to its share (the kit being activated does not lend memory)" \
        || warn "memory ceilings" "could not put the members' ceilings back to their shares"
    fi
    doit "Active kit: $PREFIX -> $KITS/$KIT_ID" python3 -I -c "$KIT_SWITCH_PY" activate "$PREFIX" "$KITS" "$KIT_ID" "$ROOT_UID"
  else bad "prefix" "$PREFIX is still a directory: the switch to versioned kits did not happen"; exit 1; fi
fi
# The move from the old service-user layout (4.38 and older), done by root, in this order: every old unit off and removed, then the
# sudo rules and the caller policy, then the per-person data COPIED (as new files, chowned afterwards: only what was just
# written is ever chowned, never the old tree, whose views share inodes with the sealed kit) into the account's own state.
# The runtime (cache) does NOT come with them: its sealed base layer is custody-checked against the owner that sealed it, so a copy
# owned by the account fails its first check ("base layer metadata changed since sealing"). Setup downloads and seals it again
# for the account (the same twelve minutes as a fresh box). What is not copied (derived caches, protected views, device folders, the
# old core.json) is rebuilt by setup and the next launches. The old state stays where it is.
MOVE_DIRS="apps appdata appdata-snapshots snapshots runs logs"
move_old_layout() {
  local u unit
  for u in frostline-core.socket frostline-core.service frostline-readahead.service frostline-image.service \
           frostline-forward-guard.timer frostline-forward-guard-refresh.service frostline-forward-guard-monitor.service frostline-forward-guard.service; do
    systemctl disable --now "$u" >/dev/null 2>&1 || true
  done
  for unit in $(systemctl list-units "frostline-serve@*" "frostline-forward@*" "frostline-mcp@*" --all --plain --no-legend | cut -d" " -f1); do
    systemctl disable --now "$unit" >/dev/null 2>&1 || true
  done
  if [ -f "$PREFIX/stack/tools/frostline_guard_uninstall.py" ]; then   # the kernel table of the forward guard, when no forward is live
    /usr/bin/env -u SUDO_UID -u SUDO_USER -u SUDO_GID /usr/bin/python3 -I -B "$PREFIX/stack/tools/frostline_guard_uninstall.py" >/dev/null 2>&1 || true
  fi
  rm -f /etc/systemd/system/frostline-core.socket /etc/systemd/system/frostline-core.service /etc/systemd/system/frostline-readahead.service \
    /etc/systemd/system/frostline-image.service /etc/systemd/system/frostline-forward-guard*.service /etc/systemd/system/frostline-forward-guard.timer \
    /etc/systemd/system/frostline-serve@.service /etc/systemd/system/frostline-mcp@.service /etc/systemd/system/frostline-mcp@.socket \
    /etc/systemd/system/frostline-forward@.service /etc/systemd/system/frostline-forward@.socket \
    /etc/systemd/system/frostline-gc.service /etc/systemd/system/frostline-gc.timer /etc/systemd/system/timers.target.wants/frostline-gc.timer
  systemctl disable --now frostline-gc.timer >/dev/null 2>&1 || true
  rm -f /etc/sudoers.d/frostline /etc/frostline/callers.json /etc/frostline/state /etc/frostline/user /etc/frostline/wrapper \
    /etc/tmpfiles.d/frostline.conf /etc/frostline/serve-ports
  rm -rf /run/frostline
  # the old wrapper in /usr/local/sbin runs the CLI as the service user and comes before /usr/local/bin in a shell's PATH
  if grep -q '^# frostline (install.sh)' /usr/local/sbin/frostline 2>/dev/null; then rm -f /usr/local/sbin/frostline; fi
  systemctl daemon-reload
  [ -d "$OLD_STATE" ] || return 0
  if bad_parent=$(state_parents_ok "$OLD_STATE"); then :; else echo "the old state's folders are not root's alone: $bad_parent" >&2; return 1; fi
  # STATE itself is 0700 from the start (the namespace service refuses a state folder anyone else can enter; mkdir -p would make it
  # with the account's umask, 0775 on Ubuntu, and state_dirs below never chmods a folder that exists).
  as_account mkdir -p -- "$(dirname -- "$STATE")" || return 1
  [ -e "$STATE" ] || [ -L "$STATE" ] || as_account mkdir -m 0700 -- "$STATE" || return 1
  # The old service user READS its own tree (tar stores links as links and never follows them; a hard link to a file it cannot read
  # reads nothing) and the account WRITES its own folders: root never reads the old tree and never creates, chowns or chmods
  # anything inside a folder the account controls, so nothing in the old tree (an app ran as that user) or planted by the account
  # can redirect a root write or carry a root-only file across.
  for u in $MOVE_DIRS; do
    [ -d "$OLD_STATE/$u" ] && [ ! -L "$OLD_STATE/$u" ] || continue
    as_account test ! -e "$STATE/$u" && as_account test ! -L "$STATE/$u" || continue   # never over what the account already has
    as_account rm -rf -- "$STATE/$u.moving" && as_account mkdir -m 0700 -- "$STATE/$u.moving" || return 1
    as_user "$OLD_SVC" tar --sparse -C "$OLD_STATE" -cf - -- "$u" | AS_STDIN=1 as_account tar --strip-components=1 --no-same-owner --no-same-permissions -C "$STATE/$u.moving" -xf - || return 1
    as_account chmod 0700 -- "$STATE/$u.moving" && as_account mv -T -- "$STATE/$u.moving" "$STATE/$u" || return 1
  done
  echo "moved: $MOVE_DIRS from $OLD_STATE to $STATE (the old state is untouched)"
}
# The updater and the old tools find the kit by /etc/frostline/home (root's, the kit prefix). Nothing else lives in /etc/frostline
# but the admin's switches (run, ksm, probe-origins) and the switch lock: the account, its state and its socket are not recorded there.
doit "The kit prefix in /etc/frostline/home" sh -c "install -d -o root -g root -m 0755 /etc/frostline && printf '%s\n' '$PREFIX' > /etc/frostline/home && chmod 0644 /etc/frostline/home"
# A4 (root 12-14): a device records and warms up through the installed route, so pbrec inside the device sandbox runs the compiler
# lane. The lane lives in the admin's home, which a device never sees (nsd hides the account's home), so --toolchain DIR copies it
# into TOOLCHAIN_DEST: root's, read-only to everyone (folders 0755, files 0644 or 0755 when any exec bit was set, no set-id bit),
# outside every home, and /etc/frostline/native-build names it (#3088's resolver reads that file). DIR is read AS the installing
# account (tar, never following a link), so root opens nothing in it and the copy holds nothing that account cannot read; DIR must
# be that account's folder. Root only unpacks the stream, through TOOLCHAIN_UNPACK_PY: a name or link that leaves the lane (an
# absolute link, ../ past the top), a device, FIFO or other special file refuses the whole copy, which leaves the previous one in place.
TOOLCHAIN_DEST=/opt/frostline-toolchain
# the three trees runtime/arm-hello/hello.lock.json's compiler block pins (its clang, ld and sdk live in them), whole, at the lock's
# relative paths: nothing else under the lane is copied (a test holds this list to the lock)
TOOLCHAIN_TREES=".local/apple tools/swift-6.3.3-RELEASE-ubuntu24.04-aarch64 tools/cctools"
TOOLCHAIN_UNPACK_PY='import os, stat, sys, tarfile
if not hasattr(os.path, "ALLOW_MISSING"):   # the mark of the June 2025 tarfile filter fixes, which data_filter below relies on
    sys.exit("this python3 lacks the June 2025 tarfile fixes: update it, then run the installer again")
dest = sys.argv[1]
def size(text):
    return len((text or "").encode("utf-8", "surrogateescape"))
def keep(member, path):
    if size(member.name) + size(member.linkname) > 1024:
        raise tarfile.FilterError("%s: its name and link target are over 1024 bytes" % member.name[:80])
    m = tarfile.data_filter(member, path)   # absolute names, .., links that leave dest, device files and FIFOs: refused
    if not (m.isfile() or m.isdir() or m.issym() or m.islnk()):
        raise tarfile.FilterError("%s: not a file, folder or link" % m.name)
    if not m.isdir() and not m.issym() and not (m.mode or 0) & 0o004:   # the copy is every account s: never widen a closed file
        raise tarfile.FilterError("%s: others cannot read it in the lane, so it is not copied where every account can" % m.name)
    mode = 0o755 if m.isdir() or (m.mode or 0) & 0o111 else 0o644
    return m.replace(mode=mode, uid=0, gid=0, uname="root", gname="root", deep=False)
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as t:
    t.extractall(dest, filter=keep)
for top, dirs, files in os.walk(dest):
    for name in dirs + files:
        st = os.lstat(os.path.join(top, name))
        if not stat.S_ISLNK(st.st_mode) and st.st_mode & (stat.S_ISUID | stat.S_ISGID | stat.S_IWGRP | stat.S_IWOTH):
            sys.exit("%s: a set-id or group/other-writable mode survived" % os.path.join(top, name))'
# The lane's binaries were built in the admin's home and some name it in their RUNPATH (MEASURED 12-14: 31 of 80 ELF files, all of
# cctools/bin, find libBlocksRuntime and libtapi there), which a device never sees. Root, in its own unpacked copy, rewrites each such
# entry that points into one of the copied trees to the same folder relative to the file ($ORIGIN/...), in place (the new text is
# never longer), and prints every change to the log. An entry outside the lane's trees, an $ORIGIN entry that climbs out of the copy,
# a runpath whose bytes another string shares, or an ELF file that is not 64-bit little-endian refuses the copy. Nothing on the
# installed route hashes the lane's trees (#3088: hello.py verify_lane is the lab harness's alone), and prebuilt keys hash the argv
# and inputs, never the tools, so the rewrite changes no key and no output.
TOOLCHAIN_RPATH_PY='import os, struct, sys
part, src, final, trees = sys.argv[1], sys.argv[2].rstrip("/"), sys.argv[3].rstrip("/"), sys.argv[4:]
def fail(msg):
    sys.exit("runpath: " + msg)
def inside(p, top):
    return p == top or p.startswith(top + "/")
def rewrite(path, rel):
    with open(path, "rb") as f:
        data = bytearray(f.read())
    if data[:4] != b"\x7fELF":
        return
    if data[4] != 2 or data[5] != 1:
        fail("%s: not a 64-bit little-endian ELF file" % rel)
    def u(fmt, off):
        return struct.unpack_from("<" + fmt, data, off)
    phoff, shoff = u("Q", 0x20)[0], u("Q", 0x28)[0]
    phentsize, phnum, shentsize, shnum = u("HHHH", 0x36)
    loads, dyn = [], None
    for i in range(phnum):
        p_type, _flags, p_offset, p_vaddr, _paddr, p_filesz = u("IIQQQQ", phoff + i * phentsize)
        if p_type == 1:
            loads.append((p_vaddr, p_filesz, p_offset))
        elif p_type == 2:
            dyn = (p_offset, p_filesz)
        elif p_type == 3:   # the loader: the system one only
            interp = bytes(data[p_offset:p_offset + p_filesz]).split(b"\0")[0].decode("utf-8", "surrogateescape")
            if not any(inside(os.path.normpath(interp), d) for d in ("/lib", "/lib64", "/usr/lib", "/usr/lib64")):
                fail("%s: its loader %r is not the system one" % (rel, interp))
    if dyn is None:
        return
    def file_off(vaddr):
        for v, sz, off in loads:
            if v <= vaddr < v + sz:
                return off + vaddr - v
        fail("%s: an address outside every loaded segment" % rel)
    tags, strtab = [], None
    for off in range(dyn[0], dyn[0] + dyn[1], 16):
        tag, val = u("qQ", off)
        if tag == 0:
            break
        tags.append((tag, val))
        if tag == 5:
            strtab = file_off(val)
    def cstr(val):
        if strtab is None:
            fail("%s: a dynamic string with no string table" % rel)
        return bytes(data[strtab + val:data.index(b"\0", strtab + val)]).decode("utf-8", "surrogateescape")
    for name in [cstr(v) for t, v in tags if t == 1]:   # a library named by path is loaded from that path, wherever it is
        if "/" in name:
            fail("%s: it needs the library %r by path" % (rel, name))
    paths = [(t, v) for t, v in tags if t in (15, 29)]
    if not paths:
        return
    refs = [v for t, v in tags if t in (1, 14, 15, 29)]
    for i in range(shnum):
        sh_type, sh_offset, sh_size, sh_entsize = u("I", shoff + i * shentsize + 4)[0], *u("QQ", shoff + i * shentsize + 24), u("Q", shoff + i * shentsize + 56)[0]
        if sh_type == 11 and sh_entsize:
            refs += [u("I", sh_offset + j)[0] for j in range(0, sh_size, sh_entsize)]
    fdir = os.path.dirname(os.path.join(final, rel))
    for _tag, val in paths:
        start = strtab + val
        end = data.index(b"\0", start)
        old = bytes(data[start:end]).decode("utf-8", "surrogateescape")
        if any(val < r <= val + (end - start) for r in refs):
            fail("%s: another string shares the bytes of its runpath" % rel)
        out = []
        for e in old.split(":"):
            if e.startswith("$ORIGIN") or e.startswith("${ORIGIN}"):
                rest = e.split("}", 1)[1] if e.startswith("${") else e[len("$ORIGIN"):]
                if not inside(os.path.normpath(fdir + rest), final):
                    fail("%s: runpath entry %r leaves the lane" % (rel, e))
                out.append(e)
            elif e.startswith("/") and inside(os.path.normpath(e), src) and any(inside(os.path.normpath(e)[len(src) + 1:], t) for t in trees):
                to = os.path.relpath(os.path.join(final, os.path.normpath(e)[len(src) + 1:]), fdir)
                out.append("$ORIGIN" if to == "." else "$ORIGIN/" + to)
            else:
                fail("%s: runpath entry %r is outside the lane%s" % (rel, e, " trees" if inside(e, src) else ""))
        new = ":".join(out)
        if new != old:
            raw = new.encode("utf-8", "surrogateescape")
            if len(raw) > end - start:
                fail("%s: the rewritten runpath is longer than the old one" % rel)
            data[start:end] = raw.ljust(end - start, b"\0")
            print("runpath %s: %s -> %s" % (rel, old, new))
    with open(path, "r+b") as f:
        f.write(data)
for top, dirs, files in os.walk(part):
    for name in files:
        p = os.path.join(top, name)
        if not os.path.islink(p):
            rewrite(p, os.path.relpath(p, part))'
copy_toolchain() {
  local src=$TOOLCHAIN_FROM part="$TOOLCHAIN_DEST.partial"
  case $src in /*) ;; *) echo "--toolchain $src: give the lane's absolute path" >&2; return 1 ;; esac
  if [ -L "$src" ] || [ ! -d "$src" ]; then echo "--toolchain $src: not a folder (a link is not followed)" >&2; return 1; fi
  if [ "$(stat -c %u -- "$src")" != "$ACCOUNT_UID" ]; then echo "--toolchain $src: not $ACCOUNT's folder" >&2; return 1; fi
  local t; for t in $TOOLCHAIN_TREES; do
    [ -d "$src/$t" ] && [ ! -L "$src/$t" ] || { echo "--toolchain $src: $t is not a folder in it" >&2; return 1; }
  done
  local d; for d in / "$(dirname -- "$TOOLCHAIN_DEST")"; do   # the folder the copy goes in: root's own, closed to others, no link
    if [ -L "$d" ] || [ ! -d "$d" ] || [ "$(stat -c %u -- "$d")" != 0 ] || [ $((0$(stat -c %a -- "$d") & 022)) != 0 ]; then
      echo "--toolchain: $d is not a folder of root closed to others; nothing was copied" >&2; return 1
    fi
  done
  rm -rf -- "$part" "$TOOLCHAIN_DEST.old"
  install -d -o root -g root -m 0700 -- "$part"
  if ! as_user "$ACCOUNT" tar -C "$src" --one-file-system -cf - -- $TOOLCHAIN_TREES | python3 -I -c "$TOOLCHAIN_UNPACK_PY" "$part"; then
    rm -rf -- "$part"; echo "--toolchain $src: not copied (above); $TOOLCHAIN_DEST is as it was" >&2; return 1
  fi
  if ! python3 -I -c "$TOOLCHAIN_RPATH_PY" "$part" "$src" "$TOOLCHAIN_DEST" $TOOLCHAIN_TREES; then
    rm -rf -- "$part"; echo "--toolchain $src: not copied (above); $TOOLCHAIN_DEST is as it was" >&2; return 1
  fi
  chown root:root -- "$part" && chmod 0755 -- "$part"
  if [ -e "$TOOLCHAIN_DEST" ] || [ -L "$TOOLCHAIN_DEST" ]; then mv -T -- "$TOOLCHAIN_DEST" "$TOOLCHAIN_DEST.old"; fi
  mv -T -- "$part" "$TOOLCHAIN_DEST" && rm -rf -- "$TOOLCHAIN_DEST.old"
  printf '%s\n' "$TOOLCHAIN_DEST" > /etc/frostline/native-build.partial && chown root:root /etc/frostline/native-build.partial \
    && chmod 0644 /etc/frostline/native-build.partial && mv -T /etc/frostline/native-build.partial /etc/frostline/native-build
}
if [ -n "$TOOLCHAIN_FROM" ]; then doit "The compiler lane in $TOOLCHAIN_DEST" copy_toolchain; fi
# The warm pool's policy folder (/etc/frostline/pool/warm-pool, `N [IDLE_MIN]`, 0 = off): the namespace service binds it read-only into
# each account's namespace, so a change takes effect at the next down. Made here so an admin finds it; one already there is left as it is.
doit "The warm pool's policy folder /etc/frostline/pool" sh -c "[ -d /etc/frostline/pool ] || install -d -o root -g root -m 0755 /etc/frostline/pool"
if [ "$OLD_LAYOUT" = 1 ] && [ "$PHASE" = apply ]; then doit "Move the service-user layout of $OLD_SVC to $ACCOUNT" move_old_layout; fi
doit "State folders in $STATE" state_dirs "$STATE" "$STATE/cache" "$STATE/apps" "$STATE/logs" "$STATE/core-io" "$STATE/frostline-agent"
WRAPPER="#!/bin/sh
# frostline (install.sh): the active kit's pinned Go front. It talks to YOUR core, a user service.
$WRAP_MARK
K=\$(readlink -f $PREFIX) || exit 1
exec \"\$K/libexec/frostline-client/frostline-linux-arm64\" \"\$@\"
"
# REVIEW-1430 r2: written without any shell quoting of its text (printf of a variable to a new temp file), checked (sh -n, the
# marker, the exact text), then renamed over WRAP; any failure fails the install
write_wrapper(){
  local t; t=$(mktemp "$WRAP.tmp.XXXXXX") || return 1
  if printf '%s' "$WRAPPER" > "$t" && chmod 0755 "$t" && sh -n "$t" && ours "$t" && [ "$(cat -- "$t"; printf x)" = "${WRAPPER}x" ] \
     && sync -- "$t" && mv -f -- "$t" "$WRAP"; then return 0; fi
  rm -f -- "$t"; echo "install.sh: could not write $WRAP" >&2; return 1
}
doit "The frostline command" write_wrapper
# `frostline update` runs outside the kit, so it works from whichever kit is active after a rollback
if [ "$PHASE" = preflight ] || [ -f "$PREFIX/stack/tools/frostline_commands/defaults.py" ]; then
  doit "The frostline update defaults" sh -c "install -d -m 0755 /usr/local/lib/frostline/frostline_commands &&
    install -m 0644 '$PREFIX/stack/tools/frostline_commands/__init__.py' '$PREFIX/stack/tools/frostline_commands/defaults.py' /usr/local/lib/frostline/frostline_commands"
fi
if [ "$PHASE" = preflight ] || [ -f "$PREFIX/stack/tools/frostline_update.py" ]; then
  doit "The frostline update command" sh -c "install -d -m 0755 /usr/local/lib/frostline && cd /usr/local/lib/frostline &&
    install -m 0644 '$PREFIX/stack/tools/frostline_update.py' .frostline_update.new && sync .frostline_update.new && mv -f .frostline_update.new frostline_update.py"
fi

# A switch to a kit older than this one (`frostline update --rollback` runs THIS installer over it) leaves the units this
# installer wrote that the older kit does not ship, and the older kit's own setup does not know them. The namespace service of a
# kit before the arbiter listens on whatever socket systemd hands it first: with frostline-nsd-root.socket still enabled that was
# root's socket, nothing accepted on the shared one, and the older kit could not be put back (canary 12-02, the sealed 4.38.10
# under the tenancy stack: `userns-setup.sh: ... refused: timed out`). So they are ended before its setup runs.
drop_units_the_kit_lacks() { # KIT_DIR [SYSTEM_UNIT_DIR USER_UNIT_DIR]
  local kit=$1 system=${2:-/etc/systemd/system} user=${3:-/etc/systemd/user} f
  if [ -f "$system/frostline-nsd-root.socket" ] && [ ! -f "$kit/install/systemd/frostline-nsd-root.socket" ]; then
    systemctl disable --now frostline-nsd-root.socket >/dev/null || return 1
    rm -f -- "$system/frostline-nsd-root.socket" || return 1
    systemctl daemon-reload || return 1
  fi
  for f in frostline-serve.service frostline-mcp-broker.socket frostline-mcp-broker.service \
           frostline-forward-broker.socket frostline-forward-broker.service; do
    { [ -f "$user/$f" ] && [ ! -f "$kit/install/systemd/$f" ]; } || continue
    user_ctl stop "$f" >/dev/null 2>&1 || true   # the account's manager may not run: there is nothing to stop then
    user_ctl disable "$f" >/dev/null 2>&1 || true
    rm -f -- "$user/$f" || return 1
  done
}
if [ "$PHASE" = apply ]; then
  doit "Units the active kit does not ship" drop_units_the_kit_lacks "$(readlink -f -- "$PREFIX")"
fi
# A team box's /proc is hidepid=invisible,gid=frostline-proc (#2134; the team sync sets the mount and the /etc/fstab line). A kit
# from before that (no hide_processes in its arbiter) has a core that refuses its own non-dumpable steps under it, so doctor, setup
# and every launch fail (lab 4, 12-08: `update --rollback` to alpha-4.38.33.1). A switch to such a kit puts /proc back as it
# knows it: the mount first, then the fstab line, then the group. Only what the team sync made (gid= of frostline-proc) is undone.
show_processes_for_kit() { # KIT_DIR [FSTAB MOUNTINFO]
  local kit=$1 tab=${2:-/etc/fstab} info=${3:-/proc/self/mountinfo} gid tmp
  grep -q '^def hide_processes' "$kit/stack/tools/frostline_arbiter.py" 2>/dev/null && return 0
  gid=$(getent group frostline-proc | cut -d: -f3) || true
  [ -n "$gid" ] || return 0
  if awk -v g="gid=$gid" '$5 == "/proc" { split($0, p, " - "); split(p[2], f, " "); if (f[1] == "proc") o = "," f[3] "," }
      END { exit !(index(o, "," g ",") && o ~ /,hidepid=/) }' "$info"; then
    # the live mount's own options (nosuid, nodev, noexec), not the hidden fstab line a plain remount would merge in
    mount --options-source=mtab -o remount,hidepid=off,gid=0 /proc || return 1
  fi
  if [ -f "$tab" ]; then
    tmp="$tab.frostline.tmp"
    awk -v g="gid=$gid" '!/^[ \t]*#/ && $2 == "/proc" && $3 == "proc" && index("," $4 ",", "," g ",") {
        n = split($4, a, ","); o = ""
        for (i = 1; i <= n; i++) if (a[i] !~ /^(hidepid|gid)=/) o = o (o == "" ? "" : ",") a[i]
        if (o == "" || o == "defaults") next
        $4 = o }
      { print }' "$tab" > "$tmp" || { rm -f -- "$tmp"; return 1; }
    if cmp -s -- "$tmp" "$tab"; then rm -f -- "$tmp"
    else chmod 0644 "$tmp" && mv -f -- "$tmp" "$tab" || { rm -f -- "$tmp"; return 1; }; fi
  fi
  groupdel frostline-proc || echo "note: the frostline-proc group stays (groupdel failed); /proc no longer uses it"
}
if [ "$PHASE" = apply ]; then
  doit "The /proc the active kit expects" show_processes_for_kit "$(readlink -f -- "$PREFIX")"
fi
# A kit whose userns-setup.sh has private_usage (#2124) turns systemd's accounting off for user slices, user managers and login
# sessions, and keeps units' process lists on the system bus to root: three drop-ins and a bus policy. A switch to a kit from before
# it (`update --rollback`) leaves them in place, since that kit's userns-setup.sh does not know them, so this step removes them.
share_usage_for_kit() { # KIT_DIR [SYSTEMD_DIR DBUS_DIR BUS_SOCKET]
  local kit=$1 systemd=${2:-/etc/systemd/system} dbus=${3:-/etc/dbus-1/system.d} bus=${4:-/run/dbus/system_bus_socket} f had=
  grep -q '^private_usage()' "$kit/install/userns-setup.sh" 2>/dev/null && return 0
  for f in "$systemd/user-.slice.d/90-frostline-private-usage.conf" "$systemd/user@.service.d/90-frostline-private-usage.conf" \
      "$systemd/session-.scope.d/90-frostline-private-usage.conf" "$dbus/frostline-private-usage.conf"; do
    [ -e "$f" ] || [ -L "$f" ] || continue
    rm -f -- "$f" || return 1
    had=1
  done
  [ -n "$had" ] || return 0
  systemctl daemon-reload || return 1
  [ ! -S "$bus" ] || busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig >/dev/null || return 1
}
if [ "$PHASE" = apply ]; then
  doit "Resource usage the active kit expects" share_usage_for_kit "$(readlink -f -- "$PREFIX")"
fi

# ---- 6b. the account's device namespace (the kit's launcher) ------------------------------------------------------------
# The kit's launcher gives the account its own mount namespace for the core and its devices: root only prepares the host once here
# (the namespace service's units, the empty mount points it binds over, ports 80 and up).
if [ "$PHASE" = apply ]; then
  [ -f "$PREFIX/install/userns-setup.sh" ] && [ -f "$PREFIX/stack/tools/frostline_launch.py" ] \
    || { bad "kit" "this kit has no device namespace launcher: install a current kit"; exit 1; }
  doit "The account's device namespace" bash "$PREFIX/install/userns-setup.sh" --account "$ACCOUNT" --kits "$KITS" --kit "$(readlink -f -- "$PREFIX")"
  # the outgoing kit's workers outlive that restart (KillMode=process): they only lower ceilings from here on (frostline_nsd.orphaned)
  if from=$(fair_shares_from "$(readlink -f -- "$PREFIX")" "$(readlink -f -- "$KITS/prev" 2>/dev/null)"); then
    /usr/bin/python3 -IB "$from/stack/tools/frostline_nsd.py" fair-shares \
      || warn "memory ceilings" "could not put the members' ceilings back to their shares after the switch"
  fi
  # The runtime, its derived inputs and the machine record are built ONCE, by root, into the shared store the account's namespace
  # mounts read-only (frostline_store.py build); the account's view of it must exist before its namespace (and so its core) starts.
  # A derive replaces the store's machine.json by a rename every time; a live namespace binds it by inode. The attach after the build
  # asks frostline-nsd to mount the new file over the old one there (refresh_ns): the core and running devices see it at once.
  doit "The account that unpacks a .dmg" extract_account frostline-extract
  prepare_store
  if [ "$RUN_SETUP" = 1 ]; then
    log "RUN frostline_store.py build"
    if ! python3 -B "$PREFIX/stack/tools/frostline_store.py" build --min-free-gb "$SETUP_KEEP_FREE_GB" \
        ${XCTEST:+--xctest-platform "$XCTEST"} -- ${IMPORT_FROM:+--import-from "$IMPORT_FROM"} ${IMPORT:+--import "$IMPORT"} | hints_to_log; then
      held_next; printf '\n  %sNext:%s fix the problem above, then run the same install command again (it resumes)\n' "$D" "$N"; exit 1
    fi
    [ -z "$XCTEST" ] || ok "Xcode's XCTest files from $XCTEST" "frostline test xctest PATH runs your tests"   # it said nothing (seal audit 12-04)
  fi
  doit "The account's view of the shared store" python3 -B "$PREFIX/stack/tools/frostline_store.py" attach --account "$ACCOUNT"
fi
# etc_put DIR NAME TEXT: root's DIR/NAME = TEXT, 0644, written beside it and renamed over it, so a reader never sees it half
# written and a link at that path is replaced, not followed
etc_put() {
  rm -f -- "$1/$2.partial" && printf '%s\n' "$3" > "$1/$2.partial" && chown root:root -- "$1/$2.partial" && chmod 0644 -- "$1/$2.partial" \
    && mv -T -- "$1/$2.partial" "$1/$2"
}
# readahead_policy DIR: a first install with --no-prewarm is a single-use machine (a CI runner): page-order records cost it CPU in
# its first launch and nothing there replays them (MEASURED 2026-12-18, 2-vCPU hosted runner: the tracer held one CPU for about
# 95 s), so they are off: DIR/readahead, root's, which the namespace service copies into each account's /etc/frostline
# (frostline_nsd.ADMIN_FILES) for frostline_core.readahead_dir. Before section 7 starts the core, whose namespace takes that copy
# and which every later step reuses until the core starts again. An install with the first launch takes it back out and says so, an administrator's own `off` too (F4); an update with --no-prewarm
# (a runtime already here) leaves it as it is.
readahead_policy() {
  if [ "$SINGLE_USE" = 1 ]; then
    doit "Page-order records off (single-use machine: --no-prewarm)" etc_put "$1" readahead off
  elif [ "$PREWARM" = 1 ] && { [ -e "$1/readahead" ] || [ -L "$1/readahead" ]; }; then
    local was="was not a plain file"   # SEC-3454 delta D2: never read through a link, nor block on a FIFO
    if [ -f "$1/readahead" ] && [ ! -L "$1/readahead" ]; then was="said $(head -c 16 -- "$1/readahead" 2>/dev/null | tr -dc 'a-z')"; fi
    doit "Page-order records on again: $1/readahead $was, and an install with the first launch takes it out (write it again after an update to keep them off)" rm -f -- "$1/readahead"
  fi
}
readahead_policy /etc/frostline
# lab 5 r34 (root's ruling on #1183): device page merging (KSM). MEASURED lab 5 r33: 12-15 -> 23-24 idle devices in 14 GiB.
# Merged pages are copy-on-write, so a write fault's timing tells a device whether another device holds the same page: a
# side channel between devices. On a box one person owns that is no secret to keep, so it is on where the admin says so
# (--single-owner, kept in /etc/frostline/ksm); launch.py's auto mode reads the same file.
# ksm_policy DIR KSMROOT: root's DIR/ksm through etc_put, written `single-owner` only once frostline_ksm.py has
# turned merging on (FU-3). A kernel without KSM (no KSMROOT), or a KSMROOT/run this root cannot write (an unprivileged
# container's sysfs is the host's, owned by the overflow uid; SEC-3499 F1) is a warning: the install goes on to start the core
# and release its switch lock, and devices run without page merging; before, enable failed after the core was held and the
# install stopped. The file is read only when it is a plain file (a link or a FIFO is not followed; SEC-3499 F5).
ksm_on() { python3 -B "$PREFIX/stack/tools/frostline_ksm.py" enable --persist && etc_put "$1" ksm single-owner; }
ksm_off() { etc_put "$1" ksm shared && python3 -B "$PREFIX/stack/tools/frostline_ksm.py" disable --no-persist; }
ksm_policy() {
  local now="" others; if [ -f "$1/ksm" ] && [ ! -L "$1/ksm" ]; then now=$(head -c 32 "$1/ksm" 2>/dev/null || true); fi
  if [ ! -f "$TEAM_JSON" ] && { [ "$SINGLE_OWNER" = 1 ] || [ "$now" = single-owner ]; }; then
    others=$(others_here "$ACCOUNT_UID" 2>/dev/null | cut -f1 | paste -sd, -) || others='who could not be read'
    if [ -n "$others" ]; then   # an install begins with every phone ended, so none keeps memory that was merged before
      warn "page merging" "off here: somebody else has Frostline on this machine too (${others//,/, }), and merged memory can tell one person what another's phones hold"
      SINGLE_OWNER=0
    fi
  fi
  if [ "$SINGLE_OWNER" = 1 ] || { [ -z "$SINGLE_OWNER" ] && [ "$now" = single-owner ]; }; then
    if [ ! -d "$2" ]; then warn "page merging" "this kernel has no KSM ($2): devices run without page merging, and the install goes on"
    elif [ ! -w "$2/run" ]; then warn "page merging" "$2/run is not writable here (a container?): devices run without page merging, and the install goes on"
    else doit "Page merging for devices (single-owner box)" ksm_on "$1"; fi
  elif [ "$SINGLE_OWNER" = 0 ] && [ "$now" = single-owner ]; then
    doit "Page merging off" ksm_off "$1"
  fi
}
ksm_policy /etc/frostline /sys/kernel/mm/ksm
# Code Mode is on by default (no file); --no-code-mode writes the admin's `off`. The file is root's, and an upgrade keeps it.
# Both files are among the settings the core's namespace copies when section 7 starts the core, so they are written before it
# 
if [ "$CODE_MODE" = 0 ]; then
  doit "Code Mode off (--no-code-mode)" etc_put /etc/frostline run off
fi
# ---- 7. the account's units: the core and the daily cleanup -----------------------------------------------------------
# User units, in /etc/systemd/user (root's, read-only to everyone), enabled in the account's own manager. The hold stopped the old
# core; callers wait for the new one instead of being refused; devices are launch units of the account's manager and are not touched. The units' kit path is the resolved kit (never the PREFIX link).
install_user_units() {
  local kit f units="frostline-core.socket frostline-core.service frostline-gc.service frostline-gc.timer"
  local restart="frostline-serve.service frostline-mcp-broker.service frostline-forward-broker.service"   # with a unit file each
  kit=$(readlink -f -- "$PREFIX") || return 1
  install -d -o root -g root -m 0755 /etc/systemd/user || return 1
  # a kit from before the arbiter (a rollback runs this installer over it) ships no serve and no brokers
  if [ -f "$kit/install/systemd/frostline-nsd-root.socket" ]; then
    units="$units $restart frostline-mcp-broker.socket frostline-forward-broker.socket"
  else restart=""; fi
  for f in $units; do
    [ -f "$kit/install/systemd/$f" ] || { echo "the kit has no unit $f" >&2; return 1; }
    sed -e "s|@PREFIX@|$kit|g" "$kit/install/systemd/$f" > "/etc/systemd/user/$f.new" || return 1
    # the core is started by the launcher in the account's device namespace, which execs it in place (socket fd and pid kept)
    if [ "$f" = frostline-core.service ]; then
      sed -i -e "s|^ExecStart=.*|ExecStart=$kit/stack/tools/frostline_launch.py core --state %h/.local/state/frostline -- serve|" "/etc/systemd/user/$f.new" || return 1
    fi
    chmod 0644 "/etc/systemd/user/$f.new" && mv -f -- "/etc/systemd/user/$f.new" "/etc/systemd/user/$f" || return 1
  done
  if [ -f "$kit/stack/tools/readahead.py" ] && grep -q "boot-replay" "$kit/stack/tools/readahead.py"; then
    printf '%s' "[Unit]
Description=Frostline: prefetch recorded runtime pages
ConditionPathExists=%h/.local/state/frostline/protected/dyld/kit-generations.json

[Service]
Type=simple
Nice=19
IOSchedulingClass=idle
IOWeight=10
CPUQuota=100%
RuntimeMaxSec=90
TimeoutStopSec=2
MemoryMax=4G
NoNewPrivileges=yes
Environment=FROSTLINE_READAHEAD_QD=8 FROSTLINE_READAHEAD_CHUNK_KB=1024 FROSTLINE_READAHEAD_BUDGET=3221225472
ExecStart=/usr/bin/python3 -I -B $kit/stack/tools/readahead.py boot-replay %h/.local/state/frostline $kit

[Install]
WantedBy=default.target
" > /etc/systemd/user/frostline-readahead.service && chmod 0644 /etc/systemd/user/frostline-readahead.service || return 1
  fi
  user_ctl daemon-reload || return 1
  user_ctl enable frostline-core.socket frostline-gc.timer || return 1
  if [ -f /etc/systemd/user/frostline-readahead.service ]; then user_ctl enable frostline-readahead.service || return 1; fi
  # The questions before the hold (gc, device list) wake the account's core. On an account that is new to this machine it is refused at
  # every start, as its view of the store is not made yet, until the start limit fails the unit; a failed unit keeps its count, so the
  # start below would be refused too (MEASURED 12-23: a second account's first install). Fails harmlessly for a unit that never ran.
  user_ctl reset-failed frostline-core.service frostline-core.socket >/dev/null 2>&1 || true
  # A process left in the core's unit now (the hold ended the core's own jobs): the new kit is in place and its units written, so
  # the lock is released and the core's socket started again (a core left down until a reboot helps no one); what is left and its
  # recovery are printed (12-14).
  core_unit_left || { rm -f /etc/frostline/core-switch.lock; user_ctl start frostline-core.socket >/dev/null 2>&1 || true; return 1; }
  rm -f /etc/frostline/core-switch.lock
  user_ctl start frostline-core.socket frostline-gc.timer || { core_unit_left failed; return 1; }
  # start, never restart: the old core is gone (above), so one that runs by now is the new kit's, and it may already hold a call that
  # waited for it (cli/local afterSwitch). A restart would cut that call.
  user_ctl start frostline-core.service || { core_unit_left failed; return 1; }
  # the account's serve (switched on by `frostline connect`, or by `team add`) and its brokers pick up the new kit; one that
  # is off stays off
  [ -z "$restart" ] || user_ctl try-restart frostline-serve.service frostline-mcp-broker.service frostline-forward-broker.service
}
if [ "$PHASE" = preflight ] || [ -f "$PREFIX/install/systemd/frostline-core.service" ]; then
  doit "Frostline core service (user unit, $STATE)" install_user_units
else
  doit "Release the Frostline core switch lock" rm -f /etc/frostline/core-switch.lock
  warn "systemd" "the kit has no frostline-core units: the core is not installed"
fi
CORE_HELD=0
# The command, the updater and the units, written since the kit's own flush: an updater that is empty after a power cut says nothing and ends 0
[ "$PHASE" != apply ] || doit "All of it on the disk" sync -f -- /etc /usr/local/bin "$PREFIX/"
# SEC-2425-r2 HIGH-1 (a team box): what an account leaves in a tmpfs or in SysV IPC stays charged to it after its processes end, and
# with no swap nothing takes it back, so a member's borrowed memory turned into that would never return to the others. Bounded at
# every boot before logind starts any account's manager, and now: SysV segments end with their last process; 65,536 semaphores and
# 64 message queues of 16 KiB box-wide (about 75 MiB; frostline_arbiter.TEAM_SEM, TEAM_MSGMNI, TEAM_MSGMNB: a device has its own SysV
# namespace with the kernel's defaults, and nothing of the stack uses the host's); every tmpfs anyone may write in (/dev/shm,
# /run/lock, /tmp when it is one, or one that holds a folder anyone may write in that is not a mount of its own) at most 1 GiB and
# 64k files (an empty file pins about 1.25 KiB of kernel memory); each member's /run/user/UID 512 MiB and 16k files (logind). The
# arbiter lends nothing while any of these does not hold (frostline_arbiter.unbounded), so a tmpfs the kernel will not bound now is
# said on the terminal, with what does bound it (team_left). The boot unit also puts every member's ceiling back to its share before
# any account starts: a lease's or a borrower's raised one is a persistent systemd property. Security, so not
# gated on the Self-test, and before setup: its shared-cache build is a lease, which the arbiter refuses while these do not hold, so
# setup and the Self-test would fail on the first install of a team box (lab 8, 12-09). A box that is no longer a team box loses the
# files (the values in force stay until its next boot).
TEAM_TMPFS_UNIT=/etc/systemd/system/frostline-team-tmpfs.service
TEAM_SYSCTL=/etc/sysctl.d/60-frostline-team.conf
TEAM_LOGIND=/etc/systemd/logind.conf.d/60-frostline-team.conf
TEAM_SEM="32000 65536 500 1024"; TEAM_MSGMNI=64; TEAM_MSGMNB=16384
TEAM_NFT=/usr/sbin/nft   # the namespace service guards the device range with it: no team box without it
TEAM_LEFT=""   # team_tmpfs writes here "PATH<tab>WHY" for each tmpfs it could not bound now; team_left says them on the terminal
# writable_inside TMPFS: it holds a folder anyone may write in, one or two levels down, that is not a mount of its own (/run/lock)
writable_inside() {
  local d
  while IFS= read -r d; do mountpoint -q -- "$d" || return 0; done < <(find "$1" -xdev -mindepth 1 -maxdepth 2 -type d -perm -0002 2>/dev/null)
  return 1
}
team_tmpfs() {
  local t size files why opts lines=""
  [ -x "$TEAM_NFT" ] || { echo "install.sh: a team box needs nftables ($TEAM_NFT): without it one member could receive another's device connections; sudo apt install nftables, then run this installer again" >&2; return 1; }
  printf '%s\n' "# Frostline (install.sh): a team box: SysV segments end with their last process, few semaphores and message queues" \
    "kernel.shm_rmid_forced = 1" "kernel.sem = $TEAM_SEM" "kernel.msgmni = $TEAM_MSGMNI" "kernel.msgmnb = $TEAM_MSGMNB" > "$TEAM_SYSCTL" \
    && sysctl -q -w kernel.shm_rmid_forced=1 "kernel.sem=$TEAM_SEM" "kernel.msgmni=$TEAM_MSGMNI" "kernel.msgmnb=$TEAM_MSGMNB" || return 1
  mkdir -p "${TEAM_LOGIND%/*}" && printf '# Frostline (install.sh): a team box\n[Login]\nRuntimeDirectorySize=512M\nRuntimeDirectoryInodesMax=16384\n' \
    > "$TEAM_LOGIND" || return 1
  while IFS= read -r t; do
    [ -d "$t" ] || continue
    [ $(( 8#$(stat -c %a -- "$t") & 8#002 )) -ne 0 ] || writable_inside "$t" || continue
    read -r size files < <(df -B1 --output=size,itotal -- "$t" | tail -1)
    # 0: mounted with no size or file limit, which the kernel will not add to a mounted tmpfs (EINVAL, SEC-2425-r4 LOW-1)
    why=full; { [ "$size" = 0 ] || [ "$files" = 0 ]; } && why=unlimited
    [ "$size" -gt 0 ] && [ "$size" -lt $((1 << 30)) ] || size=$((1 << 30))
    opts="remount,size=$size,nr_inodes=65536"
    lines+="${lines:+$'\n'}ExecStart=-/usr/bin/mount -o $opts ${t//%/%%}"
    mount -o "$opts" -- "$t" || printf '%s\t%s\n' "$t" "$why" >> "$TEAM_LEFT"
  done < <(findmnt -rn -t tmpfs -o TARGET | grep -v '^/run/user/')
  while IFS= read -r t; do   # a ramfs has no size limit to set: the arbiter lends nothing while one anyone may write in is mounted
    [ -d "$t" ] && [ $(( 8#$(stat -c %a -- "$t") & 8#002 )) -ne 0 ] && printf '%s\tramfs\n' "$t" >> "$TEAM_LEFT"
  done < <(findmnt -rn -t ramfs -o TARGET)
  for t in /run/user/*; do
    mountpoint -q -- "$t" && { mount -o remount,size=512M,nr_inodes=16384 -- "$t" || printf '%s\truntime\n' "$t" >> "$TEAM_LEFT"; }
  done
  # the forward guard over the device range, before any account can listen there (the namespace service asserts it again when it starts,
  # and makes no member's namespace without it)
  lines+="${lines:+$'\n'}ExecStart=-/usr/bin/python3 -IB ${PREFIX//%/%%}/stack/tools/frostline_nsd.py forward-guard"
  # last, without "-": its failure shows in the unit's state, and neither logind nor user sessions require the unit (they only wait)
  lines+="${lines:+$'\n'}ExecStart=/usr/bin/python3 -IB ${PREFIX//%/%%}/stack/tools/frostline_nsd.py fair-shares"
  printf '%s\n' "# Frostline (install.sh): a team box's shared tmpfs bounded before any account's manager starts" "[Unit]" \
    "Description=Frostline team box: bounded shared tmpfs" "DefaultDependencies=no" "After=local-fs.target" \
    "Before=systemd-logind.service systemd-user-sessions.service cron.service atd.service" "[Service]" "Type=oneshot" "RemainAfterExit=yes" \
    "$lines" "[Install]" "WantedBy=sysinit.target" > "$TEAM_TMPFS_UNIT" || return 1
  systemctl daemon-reload && systemctl enable -q frostline-team-tmpfs.service
}
# team_left: what team_tmpfs could not bound, on the terminal, with what does bound it
team_left() {
  local t why
  while IFS=$'\t' read -r t why; do
    case "$why" in
      unlimited) warn "team tmpfs" "$t was mounted with no size or file limit, and the kernel adds none to a mounted tmpfs: give its mount size=1G,nr_inodes=65536 where it is made (its /etc/fstab line, its .mount unit, or tmp.mount for /tmp), then reboot" ;;
      ramfs) warn "team tmpfs" "$t is a ramfs anyone may write in, and a ramfs takes no bound: unmount it, and stop what mounts it at boot" ;;
      runtime) warn "team tmpfs" "$t holds more than 512 MiB or 16,384 files now: it gets its bound at the next boot" ;;
      *) warn "team tmpfs" "$t holds more than its bound (1 GiB, 65,536 files) now: the boot unit bounds it at the next boot, before anyone writes in it" ;;
    esac
  done < "$TEAM_LEFT"
  [ ! -s "$TEAM_LEFT" ] || warn "team tmpfs" "until then the box lends no memory past a share and each shared-cache build stays within its member's share (frostline doctor, limits and team ls say why)"
}
team_tmpfs_off() {
  systemctl disable -q --now frostline-team-tmpfs.service 2>/dev/null
  rm -f -- "$TEAM_TMPFS_UNIT" "$TEAM_SYSCTL" "$TEAM_LOGIND" && systemctl daemon-reload
}
if [ "$PHASE" = apply ] && { [ -f /etc/frostline/team.json ] || [ "$TEAM" = 1 ]; }; then
  TEAM_LEFT=$(mktemp) || TEAM_LEFT=/dev/null
  doit "Team box: shared memory an account can leave behind is bounded" team_tmpfs
  team_left
  [ "$TEAM_LEFT" = /dev/null ] || rm -f -- "$TEAM_LEFT"
elif [ "$PHASE" = apply ] && { [ -e "$TEAM_TMPFS_UNIT" ] || [ -e "$TEAM_SYSCTL" ] || [ -e "$TEAM_LOGIND" ]; }; then
  doit "Not a team box: its shared memory bounds removed (in force until the next boot)" team_tmpfs_off
fi
# ---- 8. runtime: setup prints its own progress (one line per stage) ----------------------------------------------------
if [ "$RUN_SETUP" = 1 ] && [ "$PHASE" = apply ]; then
  # A shared stable view outlives its devices, and the mount helper never lets a launch replace a view others may use: an update
  # whose view differs under the same key would have its first launch refused while the old one holds the path. Release the
  # ones no launch uses (best effort: the tool always exits 0; a launch that still finds the path held keeps its private view).
  # Never fatal: a rollback runs this with the OLDER kit's tool (PREFIX already points at the target), which does not know the flag
  # (or stable roots at all), and the release is best effort in any case.
  release_stable_views(){ as_account python3 -B "$PREFIX/stack/tools/frostline_views.py" --release-stable || true; }
  doit "Release unused shared stable views" release_stable_views
  # what an older kit left of launches that have ended; a kit from before this (a rollback) does not know the word
  if grep -q '^def cleanup_ended' "$PREFIX/stack/tools/frostline_unit.py" 2>/dev/null && [ -d "$STATE/controller-runs" ]; then
    clean_ended(){ as_account python3 -B "$PREFIX/stack/tools/frostline_unit.py" ended "$STATE" || true; }
    doit "Files that ended launches left" clean_ended
  fi
  # A rollback on a full disk: the cache of the kit just left goes when that lets a phone start (its kit stays, to go forward again).
  if [ "$KIT_DIR" = 1 ] && [ -n "${LAUNCH_BYTES:-}" ]; then prune_shared_caches "$SELF_KIT" --active-only --want-free "$LAUNCH_BYTES"; fi
  echo
  log "RUN frostline setup"
  setup_since=$(date +%s)
  # inside the account's namespace: the state path every cache key holds is /var/lib/frostline
  setup_ok(){ as_account env FROSTLINE_OUTPUT=human "$WRAP" setup $([ "$PREWARM" = 1 ] || echo --no-prewarm) $([ "$VERBOSE" = 1 ] && echo -v) | hints_to_log; }
  pkg_steps_beside
  if ! setup_ok; then
    held_next; [ -n "$PKG_PID" ] && wait "$PKG_PID"
    [ -z "$PKG_STEPS_PID" ] || { : > "$WORK/setup.done"; wait "$PKG_STEPS_PID"; }
    printf '\n  %sNext:%s fix the problem above, then run the same install command again (it resumes)\n' "$D" "$N"; exit 1
  fi
  if [ -n "$PKG_PID" ]; then DOIT_EST="started before the runtime download" tick_start "Packages (${late[*]})"; wait "$PKG_PID"; tick_stop; prc=$(cat "$PKG_RC" 2>/dev/null || echo 1); cat "$WORK/packages" >&"$LOGFD" 2>/dev/null; rm -f "$WORK/packages" "$PKG_MARK"
    [ "$prc" = 0 ] || { printf '  %s%s%s Packages (%s) failed (apt-get rc %s)\n    %sLog:%s %s\n    %sNext:%s %s\n' "$R" "$BADM" "$N" "${late[*]}" "$prc" "$D" "$N" "$LOG" "$D" "$N" "$(pkg_next "${late[*]}")"; exit 1; }; fi
  pkg_steps_join   # first-run-metal 12-14: started beside setup once its runtime is in the store; waited for before the self-test
  # A failing check is reported at once (doit's own lines, in a subshell so its exit ends only itself) and fails the install at the
  # END. It is still a gate: the members' running cores and serves are not moved onto the failing kit, no new team box is made, and
  # the previous kit is kept for a rollback. The installing account's own steps (its views below, the page-merging and Code
  # Mode files) run, and so does a 4.38 team move's last step: the old layout is gone by now, and without it no member has a core.
  # The rollback is offered only to a kit with per-user cores (its namespace service, #1889): a 4.38 kit's units need the service
  # user this install removed, so a box moved from that layout here, or on an earlier run, goes forward only.
  SELFTEST_FAILED=0
  DOIT_SAID="$WORK/selftest" DOIT_NEXT="this install goes on; its last lines say what to do" \
    doit_soft "Self-test" selftest
  # the views and shared caches the account's first launches built move into the store (root's, read-only to it)
  # `publish` moves a key only when nothing uses it (a mount would follow the rename and show root's 0700 files). This install's
  # own users end first, in order: the background pass setup started (by the pid in its holder file; it must go before its
  # session, or it launches the next one), then its warm-up session on bgcache (`down`: the cgroup empties and the launch's
  # mounts go), then the stable simulator roots no launch uses, which are in the account's namespace (through the launcher, as
  # the account, no sudo identity). Then publish, once: what a person's own device still uses stays in the account's state
  # (publish reports it as kept; no device is ever ended for this). The pass that was stopped is started again.
  # 12-16 onboarding-2 (MEASURED, fresh D8ps_v6): with the packages beside the first launch, the shared-cache build that launch
  # started is seconds old here. Stopping it took 20 s and threw its work away, so the first `frostline up` ran uncached (2m 20s).
  # This kit's own build goes on: its view stays in the account's state, published by the next install. An order or
  # LaunchServices pass is stopped and started again as before.
  publish_views() {
    local rc agent="$STATE/frostline-agent" app='' kind=''
    # A rollback publishes with the older kit's tool. One from before linked keys would refuse a carried shared cache, delete it
    # and fail: nothing is published then. What stays in the account's state works as it is.
    if ! grep -q '^def left_behind' "$PREFIX/stack/tools/frostline_store.py" 2>/dev/null; then
      echo "note: this kit's publish predates linked shared caches: the account's views and caches stay in its own state"
      return 0
    fi
    # the app of the pass that is running or about to (it records its pid before it holds its lock); empty: none to restart
    read -r kind app < <(as_account python3 -I -c "$BG_PASS_APP_PY" "$agent" "$(readlink -f "$PREFIX")" 2>/dev/null || true)
    if [ "$kind" = build ]; then
      echo "the shared-cache build goes on; the view it uses stays in the account's state until the next install"; app=''
    else
      if [ -e "$agent/bgcache.holder" ] || [ -L "$agent/bgcache.holder" ]; then
        python3 -I -c "$STOP_BG_PY" "$agent/bgcache.holder" "$ACCOUNT" "" || return 1
      fi
      OLD_STATE='' stop_old_cache_session "$agent" "$ACCOUNT" ""   # this kit's state, whatever layout was moved from
    fi
    as_account "$PREFIX/stack/tools/frostline_launch.py" enter -- /usr/bin/python3 -B "$PREFIX/stack/tools/frostline_views.py" --release-stable || true
    python3 -B "$PREFIX/stack/tools/frostline_store.py" publish --account "$ACCOUNT"; rc=$?
    if [ "$rc" = 0 ]; then python3 -B "$PREFIX/stack/tools/frostline_store.py" attach --account "$ACCOUNT"; rc=$?; fi
    [ -z "$app" ] || as_account env FROSTLINE_OUTPUT=json "$WRAP" _cache-kick --app "$app" \
      || echo "warning: the shared-cache pass was not started again: the first launch starts it"
    return "$rc"
  }
  DOIT_EST="usually about 5 s" doit "The account's own views in the store" publish_views
elif [ "$RUN_SETUP" = 1 ]; then would "runtime" "frostline setup (Apple iOS 26.5${IMPORT_FROM:+ from $IMPORT_FROM}${IMPORT:+ from $IMPORT}) + doctor"
else
  say INFO "runtime" "skipped (--no-setup); to add it, run this installer again without --no-setup"
  if [ "$PHASE" = apply ] && [ -f "$STATE/machine.json" ] && [ -f "$PREFIX/stack/tools/frostline_setup.py" ]; then
    doit "Base-layer custody" as_account env FROSTLINE_HOME="$(readlink -f "$PREFIX")" FROSTLINE_STATE="$STATE" /usr/bin/nice -n 19 /usr/bin/python3 -B "$(readlink -f "$PREFIX")/stack/tools/frostline_setup.py" --refresh-custody --json
  fi
fi
[ "$RUN_SETUP" = 1 ] && [ "$PHASE" = apply ] || pkg_steps   # with setup they ran right after it, above

# A failed Self-test moves no running member onto the new kit and makes no new team box; both wait for an install that passes it.
# The shared user units and the wrapper already name the new kit, so a member's next login or a reboot starts it there.
MEMBERS_MOVE=1; OTHERS=''
if [ "$PHASE" = apply ] && [ ! -f /etc/frostline/team.json ]; then
  OTHERS=$(others_here "$ACCOUNT_UID" | cut -f1) || warn "other accounts" "who else has Frostline here could not be read: their cores keep the old kit until they start again"
fi
if [ "${SELFTEST_FAILED:-0}" != 0 ] && [ "$PHASE" = apply ]; then
  MEMBERS_MOVE=0
  [ -z "$OTHERS" ] || warn "other accounts" "the running cores of ${OTHERS//$'\n'/, } are not restarted on this kit (the self-test failed); a reboot or a core restart moves them"
  if [ -f /etc/frostline/team.json ]; then
    warn "team members" "their running cores and serves are not restarted on this kit (the self-test failed); a reboot moves them"
  elif [ "$TEAM" = 1 ] && [ ! -f /etc/frostline/team.json ]; then
    warn "team box" "not made: the self-test failed; run this installer again with --team once it passes"
  fi
fi
# A team box that is one already: every member's own core, serve and brokers pick up the new kit, and each member's account builds the
# new kit's views and shared cache in the background. After setup: the installing account's own `frostline setup` holds the cache lock.
if [ "$MEMBERS_MOVE" = 1 ] && [ "$PHASE" = apply ] && [ -f /etc/frostline/team.json ]; then
  doit "The members' cores and serves" team_sync
elif [ "$MEMBERS_MOVE" = 1 ] && [ -n "$OTHERS" ]; then
  mapfile -t others <<< "$OTHERS"
  doit "The cores of ${OTHERS//$'\n'/, }" team_sync "${others[@]}"
fi
[ ! -s "$WORK/silent" ] || warn "team members" "the systemd of $(cat -- "$WORK/silent") did not answer: Frostline tries again for 30 minutes, a reboot helps too"
[ ! -s "$WORK/asleep" ] || warn "other accounts" "the systemd of $(paste -sd, -- "$WORK/asleep") did not answer: a reboot moves their service to this kit"
# A team box: the installing account is its first member and administrator (the arbiter writes /etc/frostline/team.json); the others
# are added with `sudo frostline team add NAME`. A box that already is a team box is left as it is.
if [ "$MEMBERS_MOVE" = 1 ] && [ "$TEAM" = 1 ] && [ "$PHASE" = apply ] && [ ! -f /etc/frostline/team.json ]; then
  doit "Team box: $ACCOUNT is the first administrator ($BOX_SLOTS device slots)" "$WRAP" team box --slots "$BOX_SLOTS" --admin "$ACCOUNT"
fi
# #2133: the host's /var/lib/frostline is a mount point (each account's namespace binds its own state over it) or, on a box moved from
# the 4.38 service-user layout, that layout's old state: every app, run and app data of the old team, which any account could read.
# Root's alone from here on: 0700 on the top folder, nothing inside changed or deleted. It runs on every install, so a box moved by an
# older kit is closed by the next one.
close_old_state() {  # close_old_state DIR...: each one that is a folder below root's own folders becomes root's, 0700
  local d
  for d in "$@"; do
    case "$d" in /*) ;; *) continue ;; esac
    [ -d "$d" ] && [ ! -L "$d" ] || continue
    state_parents_ok "$d" >/dev/null || { echo "$d: a folder above it is not root's alone, left as it is" >&2; continue; }
    chown root:root -- "$d" && chmod 0700 -- "$d" || return 1   # the folder itself only; nothing inside is changed
  done
}
if [ "$PHASE" = apply ]; then
  # where the old state is: /var/lib/frostline, the folder this run moved from, the one a finished team move (by an older kit) recorded
  DONE_STATE=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["where"]["state"])' /etc/frostline/team-migration.done.json 2>/dev/null) || DONE_STATE=""
  doit "The old state closed to every account but root" close_old_state /var/lib/frostline ${OLD_STATE:+"$OLD_STATE"} ${DONE_STATE:+"$DONE_STATE"}
fi

echo
if [ "$MODE" = check ]; then
  echo "  ${D}$WOULD change$([ $WOULD = 1 ] || echo s) would be made. Nothing was changed.${N}"; [ "$FAIL" -eq 0 ]; exit $?
fi
# Once versioned, the legacy rollback directory must not survive a restore.
if [ -L "$PREFIX" ] && [ -d "$KITS" ]; then
  doit "Remove the unversioned rollback directory" rm -rf -- "$PREFIX.prev"
fi
if [ "$RUN_SETUP" = 1 ] && [ -d "$KITS" ]; then
  # the previous kit stays for a rollback until a phone has started on this one: a first start that failed, ran out of time, found no place
  # or was not asked for (--no-prewarm) proves nothing
  keep=$(( KEEP_PREV || ${SELFTEST_FAILED:-0} )); [ -n "$(first_start worked)" ] || keep=1
  [ "${RESUME:-0}" = 0 ] || keep=1   # the same kit once more, as to add Xcode's test files: that is no reason to lose the way back (MEASURED 2027-01-01)
  prune_retired_kits "$keep"
  prune_shared_caches "$(readlink -f -- "$PREFIX")"
  if [ "${PREWARM:-1}" = 0 ] && [ -n "$(first_start failed)" ]; then
    warn "first start" "the first start of this kit failed last time, and this install made none: frostline up settings   (it shows whether a phone starts)"
  fi
fi
[ "$PHASE" != apply ] || rm -f -- "$KITS/.unfinished"   # it came to its end; what the self-test found is said here and by doctor
[ "${SELFTEST_FAILED:-0}" = 0 ] || { selftest_end; exit 4; }
older_tools() {  # an update leaves the build tools (buildkit/) as they are, and those of before 0.6.0 cannot say so. Looked at, never read: the folder is the person's
  [ ! -f "$ACCOUNT_HOME/buildkit-tc/READY" ] || echo "  Your build tools in ~/buildkit-tc stay as they were: run buildkit/toolchain/setup.sh again, out of this release's files, for the new ones."
}
ELAPSED=$(( $(date +%s) - T0 ))
newver=$(python3 -I -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d.get("release") or "")' "$PREFIX/stack/KIT-FILES.json" 2>/dev/null || true)
if [ "$UPGRADE" = 1 ] && [ "$KIT_DIR" = 1 ]; then echo "${G}${OKM}${N} ${B}Went back to ${newver:-the previous kit}${N}  ${D}(from ${curver:-the kit before}; your apps and their data are kept)${N}"
elif [ "$UPGRADE" = 1 ]; then echo "${G}${OKM}${N} ${B}Upgraded from ${curver:-the previous kit}${newver:+ to $newver}${N}  ${D}(your apps and their data are kept)${N}"; older_tools; fi
echo "${G}${OKM}${N} ${B}Frostline is installed${N}  ${D}($((ELAPSED/60))m $(printf %02d $((ELAPSED%60)))s)${N}"
echo "  ${D}$ACCOUNT runs frostline directly; the core is $ACCOUNT's own user service (systemctl --user status frostline-core).${N}"
[ "$RUN_SETUP" = 1 ] || echo "  ${D}No iOS runtime yet (--no-setup): nothing runs until you run this installer again without it.${N}"
warn_summary
cat <<EOF

  Next:
    frostline up ./MyApp.app     ${D}install your iOS simulator build and launch it${N}
    frostline up settings        ${D}no app handy? open iOS Settings${N}
    frostline mcp install        ${D}give your agents here (Claude Code, Codex, Cursor) the tools${N}

  Agents on another machine, over ssh (put this box's name or tailnet address after the @):
             claude mcp add frostline -- ssh $ACCOUNT@BOX frostline mcp
EOF
