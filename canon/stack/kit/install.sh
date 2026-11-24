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
#   --keep-prev       on an upgrade, keep the old kit in PREFIX.prev (frostline update --rollback goes back to it)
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
# Upgrade: run the new kit's installer the same way. When PREFIX holds another Frostline kit it upgrades in place: stops
# the service user's devices and background jobs, moves the old kit to PREFIX.prev, unpacks the new one, and keeps the state
# (the iOS runtime, your apps, their data); setup then reuses the runtime and rebuilds only what the new kit changed.
#
# What it does: checks the machine (arm64 with ARMv8.4 RCPC2 and JSCVT, Ubuntu 24.04, kernel >= 6.8 with PROCMAP_QUERY (6.11+), 4 KiB pages, >= 2 CPUs, an 8 GiB machine or larger,
# >= 45 GB free for a first install: the floors are one block, FLOOR_MEM_MIB .. FLOOR_DISK_GB, below), installs packages (python3, git, xz-utils, zstd, curl, ca-certificates, iproute2, util-linux,
# binutils; in the background, optional: mesa-vulkan-drivers libllvm19 for Metal; after the install: clang-19/llvm-19 for
# Metal shaders, ffmpeg for record --video, build-essential for the DNS-SD fallback build), raises fs.inotify.max_user_watches and max_user_instances, creates the service user (lingering on), adds one sudo
# drop-in (PID-scoped teardown helpers for the service user; `frostline` for the admin), unpacks the kit, adds the
# `frostline` command and the daily cleanup timer, then runs `frostline setup` and `frostline selftest`.
set -euo pipefail

LABVAL=0; MODE=""; PREFIX=/opt/frostline; STATE=/var/lib/frostline; SVC_USER=frostline; KIT=""; RUN_SETUP=1; FORCE=0;
VERBOSE=0; ADMIN_RULE=1; ASK=0; IMAGE=""; PREWARM=1; KEEP_PREV=0; TEAM=0; SINGLE_OWNER=""
while [ $# -gt 0 ]; do
  case "$1" in
    --check) MODE=check ;;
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
  echo "install.sh: a full uninstall still removes $PREFIX, $STATE and /etc/sudoers.d/frostline."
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
STOP_BG_PY='
import json, os, pwd, signal, stat, sys
holder, svc = sys.argv[1:3]
try:
    dfd = os.open(os.path.dirname(holder), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fd = os.open(os.path.basename(holder), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        print("holder is not a regular file: left alone"); sys.exit(0)
    pid = int(json.loads(os.read(fd, 65536) or b"{}").get("pid") or 0)
    if not 1 < pid < 1 << 22:
        sys.exit(0)
    pfd = os.pidfd_open(pid)
except SystemExit:
    raise
except Exception as e:
    print("nothing to stop (%s)" % e.__class__.__name__); sys.exit(0)
try:
    uid = os.stat("/proc/%d" % pid).st_uid
    argv = open("/proc/%d/cmdline" % pid, "rb").read().split(b"\0")
except OSError:
    sys.exit(0)
if uid != pwd.getpwnam(svc).pw_uid or b"_cache-build" not in argv or not any(x.endswith(b"frostline.py") for x in argv):
    print("pid %d is not the service user'"'"'s cache job: left alone" % pid); sys.exit(0)
try:
    signal.pidfd_send_signal(pfd, signal.SIGTERM)
    print("stopped pid %d (pidfd)" % pid)
except ProcessLookupError:
    print("pid %d already exited" % pid)
'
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

# ---- 0. kit and machine identity -------------------------------------------------------------------------------------
if [ -e /run/ios-linux-lab-1000/frostline-canon3/CHECKPOINT.md ] || [ -e /etc/frostline/lab ]; then
  if [ "$MODE" = install ] && [ "$LABVAL" = 1 ]; then warn "not a Frostline lab" "lab tree detected; --lab-validation: installing beside it"
  elif [ "$MODE" = install ]; then bad "not a Frostline lab" "lab tree detected: refusing to install here"; exit 1
  else warn "not a Frostline lab" "lab tree detected: an install would refuse"; fi
else ok "not a Frostline lab"; fi
KIT_SHA=""; KIT_VER=""; KIT_REL=""
if [ -n "$KIT" ]; then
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
      KIT_VER=$(tar -xOf "$KIT" ./stack/KIT-FILES.json | python3 -c 'import json,sys;print(json.load(sys.stdin).get("version",""))')
      KIT_REL=$(tar -xOf "$KIT" ./stack/KIT-FILES.json | python3 -c 'import json,re,sys;m=re.search(r"canon(\d+\.\d+(?:\.\d+){0,2})",str(json.load(sys.stdin).get("release") or ""));print("canon "+m.group(1) if m else "")')
      [ -n "$KIT_REL" ] && KIT_VER="$KIT_REL"
      ok "kit" "$(basename "$KIT") ($(du -h "$KIT" | cut -f1), $KIT_VER, content ${KIT_SHA:0:12})"
    else bad "kit" "$KIT lacks: ${missing_k[*]}"; fi
  else bad "kit" "$KIT not found"; fi
else
  [ "$MODE" = install ] && bad "kit" "no frostline-kit-*.tar or .tar.zst next to install.sh: pass --kit FILE" || warn "kit" "no kit found: kit checks skipped (pass --kit FILE)"
fi
RESUME=0; UPGRADE=0
if [ -e "$PREFIX" ]; then
  cur=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["content_sha256"])' "$PREFIX/stack/KIT-FILES.json" 2>/dev/null || true)
  if [ -n "$cur" ] && [ "$cur" = "$KIT_SHA" ]; then RESUME=1; ok "prefix" "$PREFIX holds this kit: resuming"
  elif [ -n "$cur" ] && [ -n "$KIT_SHA" ] && [ -x "$PREFIX/bin/frostline" ]; then   # canon4.23: upgrade in place
    UPGRADE=1; curver=$(python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(d.get("release") or d.get("version",""))' "$PREFIX/stack/KIT-FILES.json" 2>/dev/null || true)   # canon4.37.6 (DOGFOOD-2 N4): the release (canon4.37.5), not the kit format number (4.12.0)
    ok "prefix" "$PREFIX holds Frostline ${curver:-${cur:0:12}}: upgrading in place (runtime, apps and state kept)"
  else bad "prefix" "$PREFIX holds another install (remove it, or pass --prefix DIR)"; fi
else ok "prefix" "$PREFIX (new)"; fi

WRAP=/usr/local/bin/frostline
ours(){ [ -f "$1" ] && [ ! -L "$1" ] && grep -qF "$PREFIX/" "$1" && grep -qF 'frostline (install.sh)' "$1"; }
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
  setsid nohup bash "$job" > /dev/null 2>&1 < /dev/null &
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
# lab 4 L4-0226: a team box (--team, or the users group already there from an earlier --team or by hand)
getent group frostline-users >/dev/null 2>&1 && TEAM=1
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
trap 'rm -f "$SUDOERS_TMP"' EXIT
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
{
  printf '%s\n' "# Frostline (install.sh). The service user's PID-scoped teardown and diagnostics helpers:"
  # review 19/20 (root's ninth and tenth reads): the service account's helper line names the verbs it actually uses. The
  # wildcard `frostline_mount.py *` also covered `forward-guard --uninstall-units`, so the teardown was reachable through
  # the service account's sudo even though the helper refused it; the teardown now lives in an installer-only script
  # (frostline_guard_uninstall.py) and this line cannot name it. `forward-guard --check` is the doctor's inspection.
  # `tmpfs` is the launcher's private prefix mount (runner/run.sh); dropping it silently sends an eligible launch to disk.
  svc_rule="/usr/bin/python3 -B $PREFIX/stack/tools/killrun.py *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py mount *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py umount *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py tmpfs *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py image-install *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py image-mount *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py image-umount *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py image-remove *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py forward-guard --check, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py net-lock *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_nsguard.py *, /usr/bin/python3 -B $PREFIX/stack/tools/stallsnap.py *, /usr/bin/bash $PREFIX/stack/tools/sigtrace.sh *"
  printf '%s\n' "$SVC_USER ALL=(root) NOPASSWD: $svc_rule"
  printf '%s\n' "# The frostline command keeps these when it hands a command to the service user:"
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_OUTPUT FROSTLINE_CALLER NO_COLOR COLUMNS\""
  # canon4.33: and the UI-test overrides and app-child variables (sudoers env_keep '*' wildcards; MEASURED build stream: without
  # them `frostline test` from the admin's client lost FROSTLINE_UITEST_* and FROSTLINE_CHILD_ENV_* on the way to the service user)
  # w3-fixes r6: and FROSTLINE_UITARGET_*, the off switches of the modules a UI test's app under test gets (UITARGET_SHARE_SHEET,
  # UITARGET_STATUS_BAR, ...): MEASURED lab-m1 `FROSTLINE_UITARGET_SHARE_SHEET=0 sudo -n -u frostline env` printed nothing, so the
  # switch set for `frostline test` never reached run.py (FROSTLINE_UITEST_* and FROSTLINE_CHILD_ENV_* crossed)
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_UITEST_* FROSTLINE_UITARGET_* FROSTLINE_CHILD_ENV_*\""
  # canon4.35.1 (build stream, team box: several frostline-users): the variables the docs tell callers to set; without them
  # FROSTLINE_DEVICE silently did nothing for anyone but the service user (--device worked)
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_DEVICE FROSTLINE_DEVICE_SLOTS FROSTLINE_EXEC_SLOTS\""
  # active density r2 review (#1179): the bootstrap evidence layout's off switch (=0 keeps the flat names). Without this the plain spelling
  # was dropped by sudo's env_reset from any account but the service user's; run.py reads only the value `0`, never a path.
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_BOOTSTRAP_EVIDENCE_DIR\""
  # canon4.37.2: the CPU split switch the known-issues page names (4.37.1: ignored from a user account, the name was dropped here)
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_RESERVE_ON_8\""
  # active density r2 review (#1177): the raster pool's wait-mode switch (spin = the 4.37.11 pool). Without this the plain spelling was
  # dropped by sudo's env_reset from any account but the service user's; only the value `spin` means anything to run.py.
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_SW_RASTER_WAIT\""
  # lab 3 v166 (root ruling): the per-call settings the user docs name. sudo's env_reset dropped them, so from any account but the
  # service user's they silently did nothing (MEASURED lab 3 v165: FROSTLINE_APP_DATA_PERIOD never reached the supervisor).
  # Only switches and numbers that change the caller's own launch: no path the service user would run, read or write, and no
  # machine policy. tools/tests/test_sudo_env_keep.py holds each user-documented name that stays out, with its reason.
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_APP_DATA_PERIOD FROSTLINE_DYLD_CACHE FROSTLINE_XCT_DYLD_CACHE FROSTLINE_XCT_DERIVED\""
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_EXEC_TIMEOUT FROSTLINE_FRAMELOGS FROSTLINE_NO_PROGRESS FROSTLINE_READY_ALERT_S FROSTLINE_TREE_WAIT FROSTLINE_FLOW_AX_TREE\""
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_GLASS_NATIVE FROSTLINE_GLASS_GAUSS_ORIGINAL FROSTLINE_HOST_HOME FROSTLINE_INTERFACE_COORDS\""
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_IOHID_INJECTOR FROSTLINE_OCR_FETCH FROSTLINE_PREWARM_KBD FROSTLINE_PLAN_NATIVE FROSTLINE_TAP_SHADOW\""
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_MONITOR_MIN_PERIOD_S\""   # active density r2: its off switch, from any account
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_ADAPTIVE_RATE\""   # active density r3: the adaptive frame rate's switch (FROSTLINE_ADAPTIVE_RATE=1), from any account
  # go-device-worker: the rollback switch for the resident Go worker (FROSTLINE_GO_WORKER=0 keeps the Python residents)
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_GO_WORKER\""
  # Forward setup enters the privileged supervisor directly so sudo still knows the member's uid.
  forward_rule="/usr/bin/python3 -I -B $PREFIX/stack/tools/frostline_mount.py forward-run *"
  # review 13 I1: on a team box a forward must come from the member's own account (request() refuses the service uid
  # there, and device code runs as the service user), so the service user gets no root forward-run at all; the
  # %frostline-users line below is the way in. Single-user boxes keep it: the box has no member to name the caller.
  if [ "$TEAM" != 1 ]; then
    printf '%s\n' "$SVC_USER ALL=(root) NOPASSWD: $forward_rule"
  fi
  if [ "$ADMIN_RULE" = 1 ] && [ -n "$ADMIN" ]; then
    printf '%s\n' "# The admin who installed Frostline runs it without a password (only this command, only as $SVC_USER):"
    printf '%s\n' "$ADMIN ALL=($SVC_USER) NOPASSWD: $PREFIX/bin/frostline"
    printf '%s\n' "$ADMIN ALL=(root) NOPASSWD: $forward_rule"
  fi
  if [ "$TEAM" = 1 ]; then   # lab 4 L4-0226: everyone in frostline-users runs it (as themselves to the CLI: sudo names them)
    printf '%s\n' "# Team box: members of frostline-users run frostline (only this command, only as $SVC_USER):"
    printf '%s\n' "%frostline-users ALL=($SVC_USER) NOPASSWD: $PREFIX/bin/frostline"
    printf '%s\n' "%frostline-users ALL=(root) NOPASSWD: $forward_rule"
  fi
} > "$SUDOERS_TMP"
if [ -e "$SUDOERS" ] && cmp -s "$SUDOERS" "$SUDOERS_TMP"; then ok "sudoers" "$SUDOERS"; rm -f "$SUDOERS_TMP"
else doit "Sudo rules${ADMIN:+ (incl. $ADMIN runs frostline)}" sh -c 'chmod 0440 "$1" && visudo -c -f "$1" >/dev/null && python3 -I -c "$2" "$1" "$3"' _ "$SUDOERS_TMP" "$SUDOERS_APPLY_PY" "$SUDOERS"; fi
rm -f "$SUDOERS_TMP"   # L4-0240: a plan run (or a refused draft) leaves no file behind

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
if [ "$UPGRADE" = 1 ]; then   # canon4.23: the old kit's devices and background jobs run in the service user's own systemd manager
  SVC_UID=$(id -u "$SVC_USER")
  # canon4.34: the background shared-cache job setup starts runs outside that manager and outlived it: after an update it kept the
  # background lock (reorder passes, ~30 min), so the new kit's cache never built and every launch ran uncached beside its launches
  # (MEASURED fresh VM, 65-75 s per app). Stop it by the PID in its own holder file, after checking that PID is that job.
  # canon4.35.2 (review): the holder file is the service user's, so root reads it without following a link and signals a pidfd
  # opened BEFORE the identity check (that job, that user), never a bare PID that could be reused after the check.
  BGH="$STATE/frostline-agent/bgcache.holder"
  if [ -e "$BGH" ] || [ -L "$BGH" ]; then
    doit "Stop the background shared-cache job" python3 -I -c "$STOP_BG_PY" "$BGH" "$SVC_USER"
  fi
  doit "Stop the running Frostline" systemctl stop "user@$SVC_UID.service"
  doit "Old kit to $PREFIX.prev" sh -c "rm -rf '$PREFIX.prev' && mv '$PREFIX' '$PREFIX.prev'"
  doit "Start the service user's manager" systemctl start "user@$SVC_UID.service"
fi
if [ "$RESUME" = 0 ]; then
  doit "Files in $PREFIX" sh -c "mkdir -p '$PREFIX' && tar -xf '$KIT' -C '$PREFIX' --no-same-owner && chown -R root:root '$PREFIX' && chmod -R a+rX,go-w '$PREFIX'"
fi
doit "State in $STATE" sh -c "install -d -o root -g root -m 0755 /etc/frostline && printf '%s\n' '$STATE' > /etc/frostline/state && printf '%s\n' '$PREFIX' > /etc/frostline/home && printf '%s\n' '$SVC_USER' > /etc/frostline/user && chmod 0644 /etc/frostline/state /etc/frostline/home /etc/frostline/user"
doit "State folders in $STATE" state_dirs "$STATE" "$STATE/home" "$STATE/cache" "$STATE/apps" "$STATE/logs"
# lab 4 L4-0243 (review #4 F2): the image store, made by root (root-owned 0755 from the start; mkdir never follows a link and
# an existing entry is left alone: frostline_mount.py checks it on a descriptor before every use)
doit "The image store in $STATE/images" sh -c "mkdir -m 0755 '$STATE/images' 2>/dev/null || true"
WRAPPER="#!/bin/sh
# frostline (install.sh): the CLI runs as the service user; from any other account it is handed over with sudo
export FROSTLINE_HOME=$PREFIX FROSTLINE_STATE=$STATE FROSTLINE_WRAPPER=$WRAP
if [ \"\$(id -un)\" = $SVC_USER ]; then exec $PREFIX/bin/frostline \"\$@\"; fi
if [ \"\${1:-}\" = update ] && [ -f /usr/local/lib/frostline/frostline_update.py ]; then exec python3 -B /usr/local/lib/frostline/frostline_update.py \"\$@\"; fi
exec python3 -B $PREFIX/stack/tools/frostline_client.py \"\$@\"
"
doit "The frostline command" sh -c "printf '%s' '$WRAPPER' > '$WRAP.tmp.$$' && chmod 0755 '$WRAP.tmp.$$' && mv -f '$WRAP.tmp.$$' '$WRAP'"
# canon4.34: `frostline update` (run as the admin) lives outside the kit, so it works from whichever kit is active after a rollback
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
for f in frostline-core.socket frostline-core.service; do
  sed -e "s|@SVC_USER@|$1|g" -e "s|@SVC_UID@|$u|g" -e "s|@PREFIX@|$2|g" "$2/install/systemd/$f" > "/etc/systemd/system/$f"
done
systemctl daemon-reload
rm -f /etc/frostline/core-switch.lock
systemctl enable frostline-core.socket frostline-core.service
systemctl start frostline-core.socket
systemctl restart frostline-core.service'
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

# ---- 8. runtime: setup prints its own progress (one line per stage) ----------------------------------------------------
if [ "$RUN_SETUP" = 1 ] && [ "$PHASE" = apply ]; then
  echo
  log "RUN frostline setup"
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
  doit "Self-test" sudo -u "$SVC_USER" -H "$WRAP" selftest --json
  if [ $(( ${#sm[@]} + ${#vm[@]} + ${#bm[@]} )) -gt 0 ]; then optional_after_install   # canon4.35 r8: detached, after everything above
    printf '  %s%s%s %-30s %sstarted (%s); log: %s%s\n' "$G" "$OKM" "$N" "Shader compiler, video, gcc" "$D" "${sm[*]} ${vm[*]} ${bm[*]}" "$LOG.optional" "$N"; fi
elif [ "$RUN_SETUP" = 1 ]; then would "runtime" "frostline setup (Apple iOS 26.5, about 12 min) + selftest"
else
  say INFO "runtime" "skipped (--no-setup); later: frostline setup"
  if [ "$PHASE" = apply ] && [ -f "$STATE/machine.json" ] && [ -f "$PREFIX/stack/tools/frostline_setup.py" ]; then
    doit "Base-layer custody" sudo -u "$SVC_USER" -H env FROSTLINE_HOME="$PREFIX" FROSTLINE_STATE="$STATE" /usr/bin/nice -n 19 /usr/bin/python3 -B "$PREFIX/stack/tools/frostline_setup.py" --refresh-custody --json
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
if [ "$UPGRADE" = 1 ] && [ "$RUN_SETUP" = 1 ] && [ "$KEEP_PREV" = 0 ]; then rm -rf "$PREFIX.prev"; log "upgrade: removed $PREFIX.prev"; fi   # canon4.23 (canon4.34: unless --keep-prev)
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
