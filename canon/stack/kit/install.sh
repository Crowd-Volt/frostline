#!/usr/bin/env bash
# Frostline installer. Target: a fresh Ubuntu 24.04 LTS arm64 machine (VM or bare metal).
#
#   sudo ./install.sh                      show what it will do, ask once, install (finds the kit next to this script)
#   sudo ./install.sh --yes                the same without the question (CI, scripts, agents)
#   ./install.sh --check                   report only; changes nothing (no sudo needed)
#
# Options:
#   --kit FILE        the kit tarball (default: the newest frostline-kit-*.tar next to this script)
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
#   -v, --verbose     every check and every command's output (the log always has them)
#   --force           continue although a platform check failed (unsupported; for experiments)
#   --lab-validation  Frostline developers only: install beside a Frostline lab tree
#
# Upgrade: run the new kit's installer the same way. When PREFIX holds another Frostline kit it upgrades in place: stops
# the service user's devices and background jobs, moves the old kit to PREFIX.prev, unpacks the new one, and keeps the state
# (the iOS runtime, your apps, their data); setup then reuses the runtime and rebuilds only what the new kit changed.
#
# What it does: checks the machine (arm64, Ubuntu 24.04, kernel >= 6.8, 4 KiB pages, >= 2 CPUs, >= 15 GiB RAM,
# >= 80 GB free), installs packages (python3, git, xz-utils, zstd, curl, ca-certificates, iproute2, util-linux,
# binutils; in the background, optional: mesa-vulkan-drivers libllvm19 for Metal; after the install: clang-19/llvm-19 for
# Metal shaders, ffmpeg for record --video, build-essential for the DNS-SD fallback build), raises fs.inotify.max_user_watches, creates the service user (lingering on), adds one sudo
# drop-in (PID-scoped teardown helpers for the service user; `frostline` for the admin), unpacks the kit, adds the
# `frostline` command and the daily cleanup timer, then runs `frostline setup` and `frostline selftest`.
set -euo pipefail

LABVAL=0; MODE=""; PREFIX=/opt/frostline; STATE=/var/lib/frostline; SVC_USER=frostline; KIT=""; RUN_SETUP=1; FORCE=0
VERBOSE=0; ADMIN_RULE=1; ASK=0; IMAGE=""; PREWARM=1; KEEP_PREV=0
while [ $# -gt 0 ]; do
  case "$1" in
    --check) MODE=check ;;
    --yes|-y) MODE=install ;;
    --prefix) PREFIX="$2"; shift ;;
    --state) STATE="$2"; shift ;;
    --user) SVC_USER="$2"; shift ;;
    --kit) KIT="$2"; shift ;;
    --no-setup) RUN_SETUP=0 ;;
    --image) IMAGE="$2"; shift ;;
    --no-prewarm) PREWARM=0 ;;
    --keep-prev) KEEP_PREV=1 ;;   # canon4.34: frostline update keeps the previous kit for --rollback
    --no-admin-rule) ADMIN_RULE=0 ;;
    --force) FORCE=1 ;;
    -v|--verbose) VERBOSE=1 ;;
    --lab-validation) LABVAL=1 ;;
    -h|--help) sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "install.sh: unknown option $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done
# canon4.26: --image - keeps the streamed image on fd 3; nothing else in the installer may read it
if [ "$IMAGE" = - ]; then exec 3<&0 0</dev/null; fi
if [ -z "$MODE" ]; then
  if [ -t 0 ] && [ -t 1 ]; then MODE=install; ASK=1
  else echo "install.sh: pass --yes to install without a terminal (or --check to only report)" >&2; exit 2; fi
fi
case "$STATE" in (/run/*|/tmp/*|/dev/shm/*) echo "install.sh: --state $STATE is a tmpfs here and empties on reboot; use a disk path (default /var/lib/frostline)" >&2; exit 2;; esac
if [ -z "$KIT" ]; then   # the newest kit next to this script, then in the current directory
  KIT=$(ls -t "$(dirname "$0")"/frostline-kit-*.tar ./frostline-kit-*.tar 2>/dev/null | head -1 || true)
fi

# ---- output: one line per step; details in the log ----------------------------------------------------------------
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-}" != dumb ]; then G=$'\e[32m'; R=$'\e[31m'; Y=$'\e[33m'; D=$'\e[2m'; B=$'\e[1m'; N=$'\e[0m'; else G=; R=; Y=; D=; B=; N=; fi
case "${LANG:-}${LC_ALL:-}" in (*UTF-8*|*utf8*) OKM='✓'; BADM='✗'; WARNM='!';; (*) OKM='+'; BADM='x'; WARNM='!';; esac
LOG=/var/log/frostline-install.log
if [ "$MODE" = install ] && [ "$(id -u)" -ne 0 ]; then echo "install.sh: run it with sudo: sudo $0 $*" >&2; exit 2; fi
if [ "$MODE" = install ]; then : > "$LOG" 2>/dev/null || LOG=/tmp/frostline-install.log; else LOG=/dev/null; fi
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
       printf '    %sLog:%s %s\n    %sNext:%s fix the error above, then run this installer again (it resumes)\n' "$D" "$N" "$LOG" "$D" "$N"; exit 1; fi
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
    members=$(tar -tf "$KIT" 2>/dev/null) || { bad "kit" "$KIT is not a readable tar"; members=""; }
    missing_k=()
    for m in ./bin/frostline ./stack/tools/frostline.py ./stack/tools/kit_verify.py ./stack/tools/frostline_derive.py \
             ./stack/KIT-FILES.json ./stack/core.json ./install/systemd/frostline-gc.service ./install/systemd/frostline-gc.timer; do
      grep -qxF -- "$m" <<< "$members" || missing_k+=("$m")
    done
    grep -q '^\./stack/setup/manifests/' <<< "$members" || missing_k+=("./stack/setup/manifests/*")
    if [ ${#missing_k[@]} -eq 0 ]; then
      KIT_SHA=$(tar -xOf "$KIT" ./stack/KIT-FILES.json | python3 -c 'import json,sys;print(json.load(sys.stdin)["content_sha256"])')
      KIT_VER=$(tar -xOf "$KIT" ./stack/KIT-FILES.json | python3 -c 'import json,sys;print(json.load(sys.stdin).get("version",""))')
      # lab 4 L4-0189 (dogfood 4.34 #9): the release name (KIT-FILES.json "release"; older kits: the source-offer tarball name)
      KIT_REL=$(tar -xOf "$KIT" ./stack/KIT-FILES.json | python3 -c 'import json,re,sys;m=re.search(r"canon(\d+\.\d+(?:\.\d+)?)",str(json.load(sys.stdin).get("release") or ""));print("canon "+m.group(1) if m else "")')
      [ -n "$KIT_REL" ] || KIT_REL=$(tar -xOf "$KIT" ./stack/SOURCE-OFFER.json 2>/dev/null | python3 -c 'import json,re,sys;m=re.search(r"canon(\d+\.\d+(?:\.\d+)?)",str(json.load(sys.stdin).get("tarball") or ""));print("canon "+m.group(1) if m else "")' 2>/dev/null || true)
      [ -n "$KIT_REL" ] && KIT_VER="$KIT_REL"
      ok "kit" "$(basename "$KIT") ($(du -h "$KIT" | cut -f1), $KIT_VER, content ${KIT_SHA:0:12})"
    else bad "kit" "$KIT lacks: ${missing_k[*]}"; fi
  else bad "kit" "$KIT not found"; fi
else
  [ "$MODE" = install ] && bad "kit" "no frostline-kit-*.tar next to install.sh: pass --kit FILE" || warn "kit" "no kit found: kit checks skipped (pass --kit FILE)"
fi
RESUME=0; UPGRADE=0
if [ -e "$PREFIX" ]; then
  cur=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["content_sha256"])' "$PREFIX/stack/KIT-FILES.json" 2>/dev/null || true)
  if [ -n "$cur" ] && [ "$cur" = "$KIT_SHA" ]; then RESUME=1; ok "prefix" "$PREFIX holds this kit: resuming"
  elif [ -n "$cur" ] && [ -n "$KIT_SHA" ] && [ -x "$PREFIX/bin/frostline" ]; then   # canon4.23: upgrade in place
    UPGRADE=1; curver=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("version",""))' "$PREFIX/stack/KIT-FILES.json" 2>/dev/null || true)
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
ps=$(getconf PAGESIZE); [ "$ps" = 4096 ] && ok "page size" "$ps" || bad "page size" "$ps (needs 4 KiB pages; 16K/64K kernels can't run Darling arm64)"
ncpu=$(nproc --all)
if [ "$ncpu" -ge 4 ]; then ok "cpus" "$ncpu"
elif [ "$ncpu" -ge 2 ]; then warn "cpus" "$ncpu (works; launches are faster with 4+)"
else bad "cpus" "$ncpu (needs 2 or more)"; fi
mem=$(awk '/MemTotal/{print int($2/1048576)}' /proc/meminfo); [ "$mem" -ge 15 ] && ok "memory" "${mem} GiB" || bad "memory" "${mem} GiB (needs 15 GiB)"
dfp="$STATE"; while [ ! -e "$dfp" ] && [ "$dfp" != / ]; do dfp=$(dirname "$dfp"); done   # canon4.26: STATE may be its own disk
free_gb=$(df --output=avail -BG "$dfp" 2>/dev/null | tail -1 | tr -dc 0-9); free_gb=${free_gb:-0}
if [ -n "$IMAGE" ] && [ "$IMAGE" != - ] && [ ! -r "$IMAGE" ]; then bad "image" "$IMAGE is not a readable file"; fi
if [ -d "$STATE/cache/runtimes/ios-26.5-23F77-arm64" ]; then need_gb=20; why_gb="the runtime is already here; launches need about 5 GB each"
elif [ -n "$IMAGE" ]; then need_gb=13; why_gb="the 8.7 GB runtime image, 3.2 GB derived inputs, plus a launch"
else need_gb=80; why_gb="17 GB runtime, about 30 GB while setting up, plus launches"; fi
[ "$free_gb" -ge "$need_gb" ] && ok "disk" "${free_gb} GB free for $STATE" || bad "disk" "${free_gb} GB free for $STATE (needs $need_gb: $why_gb)"
command -v systemctl >/dev/null && [ -d /run/systemd/system ] && ok "systemd" "$(systemctl --version | head -1)" || bad "systemd" "systemd must be PID 1 (launches are systemd --user units)"

# ---- 2. packages -----------------------------------------------------------------------------------------------------
# canon4.15 (lab 3 v34 0223): the kit carries prebuilt DNS-SD and LZFSE helpers, so a C compiler is optional (local fallbacks only)
PKGS=(python3 git xz-utils zstd curl ca-certificates iproute2 util-linux binutils)
OPT=(gdb strace bpftrace)   # canon4.35.1: build-essential installs after the install (below)
missing=(); for p in "${PKGS[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p"); done
pyv=$(python3 -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null || echo 0); python3 -c 'import sys;sys.exit(sys.version_info<(3,10))' 2>/dev/null && ok "python" "$pyv" || bad "python" "$pyv (needs 3.10+)"
mo=(); for p in "${OPT[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || mo+=("$p"); done
[ ${#mo[@]} -eq 0 ] && ok "diagnostics (optional)" "${OPT[*]}" || say INFO "diagnostics (optional)" "not installed: ${mo[*]} (frostline snapshot / doctor --sigtrace)"

# ---- 3. kernel settings ----------------------------------------------------------------------------------------------
SYSCTL_FILE=/etc/sysctl.d/60-frostline.conf; want=()
chk(){ local k=$1 min=$2 cur; cur=$(sysctl -n "$k" 2>/dev/null || echo 0)
  if [ "$cur" -ge "$min" ]; then ok "sysctl $k" "$cur"; else want+=("$k = $min"); fi; }
chk fs.inotify.max_user_watches 262144
chk vm.max_map_count 1048576
chk kernel.pid_max 4194304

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
LATE=(binutils); early=(); late=()
for p in "${missing[@]}"; do case " ${LATE[*]} " in (*" $p "*) late+=("$p");; (*) early+=("$p");; esac; done
PKG_MARK=/run/frostline-install-packages.pending; PKG_RC=/run/frostline-install-packages.rc; PKG_PID=""
[ ${#early[@]} -eq 0 ] || doit "Packages (${early[*]})" apt-get install -y -qq --no-install-recommends "${early[@]}"
if [ ${#late[@]} -gt 0 ] && [ "$PHASE" = apply ] && [ "$RUN_SETUP" = 1 ]; then
  rm -f "$PKG_RC"; : > "$PKG_MARK"; log "RUN Packages (${late[*]}), in the background: apt-get install ${late[*]}"
  ( apt-get install -y -qq --no-install-recommends "${late[@]}" >> "$LOG.packages" 2>&1; echo $? > "$PKG_RC"; rm -f "$PKG_MARK" ) &
  PKG_PID=$!; PKG_T0=$(date +%s)
  printf '  %s%s%s %-30s %sin the background%s\n' "$G" "$OKM" "$N" "Packages (${late[*]})" "$D" "$N"
elif [ ${#late[@]} -gt 0 ]; then doit "Packages (${late[*]})" apt-get install -y -qq --no-install-recommends "${late[@]}"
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
if [ ${#want[@]} -gt 0 ]; then
  doit "Kernel setting (inotify watches)" sh -c "printf '%s\n' '# Frostline (install.sh)' $(printf "'%s' " "${want[@]}") > $SYSCTL_FILE && sysctl --system >/dev/null"
fi

# ---- 4. user and lingering --------------------------------------------------------------------------------------------
if id "$SVC_USER" >/dev/null 2>&1; then ok "user" "$SVC_USER exists ($(id -u "$SVC_USER"))"
else doit "Service user $SVC_USER" useradd --system --home-dir "$STATE/home" --shell /usr/sbin/nologin "$SVC_USER"; fi
lg=$(loginctl show-user "$SVC_USER" -p Linger --value 2>/dev/null || echo no)
[ "$lg" = yes ] && ok "lingering" "$SVC_USER" || doit "Lingering for $SVC_USER (systemd --user)" loginctl enable-linger "$SVC_USER"

# ---- 5. sudo drop-in --------------------------------------------------------------------------------------------------
ADMIN="${SUDO_USER:-}"; [ "$ADMIN" = root ] && ADMIN=""
SUDOERS=/etc/sudoers.d/frostline
{
  printf '%s\n' "# Frostline (install.sh). The service user's PID-scoped teardown and diagnostics helpers:"
  printf '%s\n' "$SVC_USER ALL=(root) NOPASSWD: /usr/bin/python3 -B $PREFIX/stack/tools/killrun.py *, /usr/bin/python3 -B $PREFIX/stack/tools/frostline_mount.py *, /usr/bin/python3 -B $PREFIX/stack/tools/stallsnap.py *, /usr/bin/bash $PREFIX/stack/tools/sigtrace.sh *"
  printf '%s\n' "# The frostline command keeps these when it hands a command to the service user:"
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_OUTPUT FROSTLINE_CALLER NO_COLOR COLUMNS\""
  # canon4.33: and the UI-test overrides and app-child variables (sudoers env_keep '*' wildcards; MEASURED build stream: without
  # them `frostline test` from the admin's client lost FROSTLINE_UITEST_* and FROSTLINE_CHILD_ENV_* on the way to the service user)
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_UITEST_* FROSTLINE_CHILD_ENV_*\""
  # canon4.35.1 (build stream, team box: several frostline-users): the variables the docs tell callers to set; without them
  # FROSTLINE_DEVICE silently did nothing for anyone but the service user (--device worked)
  printf '%s\n' "Defaults>$SVC_USER env_keep += \"FROSTLINE_DEVICE FROSTLINE_DEVICE_SLOTS FROSTLINE_EXEC_SLOTS\""
  if [ "$ADMIN_RULE" = 1 ] && [ -n "$ADMIN" ]; then
    printf '%s\n' "# The admin who installed Frostline runs it without a password (only this command, only as $SVC_USER):"
    printf '%s\n' "$ADMIN ALL=($SVC_USER) NOPASSWD: $PREFIX/bin/frostline"
  fi
} > /tmp/frostline-sudoers.$$
if [ -e "$SUDOERS" ] && cmp -s "$SUDOERS" /tmp/frostline-sudoers.$$; then ok "sudoers" "$SUDOERS"; rm -f /tmp/frostline-sudoers.$$
else doit "Sudo rules${ADMIN:+ (incl. $ADMIN runs frostline)}" sh -c "chmod 0440 /tmp/frostline-sudoers.$$ && visudo -cf /tmp/frostline-sudoers.$$ >/dev/null && mv /tmp/frostline-sudoers.$$ $SUDOERS"; fi

# ---- 6. files ---------------------------------------------------------------------------------------------------------
if [ "$UPGRADE" = 1 ]; then   # canon4.23: the old kit's devices and background jobs run in the service user's own systemd manager
  SVC_UID=$(id -u "$SVC_USER")
  # canon4.34: the background shared-cache job setup starts runs outside that manager and outlived it: after an update it kept the
  # background lock (reorder passes, ~30 min), so the new kit's cache never built and every launch ran uncached beside its launches
  # (MEASURED fresh VM, 65-75 s per app). Stop it by the PID in its own holder file, after checking that PID is that job.
  BGH="$STATE/frostline-agent/bgcache.holder"; BGP=0
  [ -f "$BGH" ] && BGP=$(python3 -c 'import json,sys;print(int(json.load(open(sys.argv[1])).get("pid") or 0))' "$BGH" 2>/dev/null || echo 0)
  if [ "${BGP:-0}" -gt 1 ] && tr '\000' ' ' < "/proc/$BGP/cmdline" 2>/dev/null | grep -q "frostline.py _cache-build" && [ "$(stat -c %U "/proc/$BGP" 2>/dev/null)" = "$SVC_USER" ]; then
    doit "Stop the background shared-cache job" kill "$BGP"
  fi
  doit "Stop the running Frostline" systemctl stop "user@$SVC_UID.service"
  doit "Old kit to $PREFIX.prev" sh -c "rm -rf '$PREFIX.prev' && mv '$PREFIX' '$PREFIX.prev'"
  doit "Start the service user's manager" systemctl start "user@$SVC_UID.service"
fi
if [ "$RESUME" = 0 ]; then
  doit "Files in $PREFIX" sh -c "mkdir -p '$PREFIX' && tar -xf '$KIT' -C '$PREFIX' --no-same-owner && chown -R root:root '$PREFIX' && chmod -R a+rX,go-w '$PREFIX'"
fi
doit "State in $STATE" sh -c "mkdir -p /etc/frostline && printf '%s\n' '$STATE' > /etc/frostline/state && printf '%s\n' '$PREFIX' > /etc/frostline/home && printf '%s\n' '$SVC_USER' > /etc/frostline/user && chmod 0644 /etc/frostline/state /etc/frostline/home /etc/frostline/user && install -d -o '$SVC_USER' -g '$SVC_USER' -m 0700 '$STATE' '$STATE/home' '$STATE/cache' '$STATE/apps' '$STATE/logs'"
WRAPPER="#!/bin/sh
# frostline (install.sh): the CLI runs as the service user; from any other account it is handed over with sudo
export FROSTLINE_HOME=$PREFIX FROSTLINE_STATE=$STATE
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

# ---- 8. runtime: setup prints its own progress (one line per stage) ----------------------------------------------------
if [ "$RUN_SETUP" = 1 ] && [ "$PHASE" = apply ]; then
  echo
  log "RUN frostline setup"
  if [ -n "$IMAGE" ]; then   # canon4.26: root reads the image; setup hands it to the mount helper, which checks the kit pin
    sud=(sudo -u "$SVC_USER" -H env FROSTLINE_OUTPUT=human "$WRAP" setup --cache-dir "$STATE/cache" --import-image - --min-free-gb 1)
    [ "$PREWARM" = 1 ] || sud+=(--no-prewarm); [ "$VERBOSE" = 1 ] && sud+=(-v)
    if [ "$IMAGE" = - ]; then setup_ok(){ "${sud[@]}" <&3; }; else setup_ok(){ "${sud[@]}" < "$IMAGE"; }; fi   # - : streamed in (CI)
  else
    setup_ok(){ sudo -u "$SVC_USER" -H env FROSTLINE_OUTPUT=human "$WRAP" setup --cache-dir "$STATE/cache" --min-free-gb 30 $([ "$PREWARM" = 1 ] || echo --no-prewarm) $([ "$VERBOSE" = 1 ] && echo -v); }
  fi
  if ! setup_ok; then
    [ -n "$PKG_PID" ] && wait "$PKG_PID"
    printf '\n  %sNext:%s fix the problem above, then: sudo %s   (it resumes)\n' "$D" "$N" "$0"; exit 1
  fi
  if [ -n "$PKG_PID" ]; then wait "$PKG_PID"; prc=$(cat "$PKG_RC" 2>/dev/null || echo 1); cat "$LOG.packages" >> "$LOG" 2>/dev/null; rm -f "$LOG.packages" "$PKG_MARK"
    [ "$prc" = 0 ] || { printf '  %s%s%s Packages (%s) failed (apt-get rc %s)\n    %sLog:%s %s\n' "$R" "$BADM" "$N" "${late[*]}" "$prc" "$D" "$N" "$LOG"; exit 1; }; fi
  if [ -n "${METAL_PID:-}" ]; then wait "$METAL_PID"; cat "$LOG.metal" >> "$LOG" 2>/dev/null; rm -f "$LOG.metal"   # canon4.22 (optional)
    [ "$(cat "$LOG.metal.rc" 2>/dev/null)" = ok ] && ok "Metal libraries" "${mm[*]}" || warn "Metal libraries" "not installed (Flutter apps launch without Metal): sudo apt install ${mm[*]}"; rm -f "$LOG.metal.rc"; fi
  doit "Self-test" sudo -u "$SVC_USER" -H "$WRAP" selftest --json
  if [ $(( ${#sm[@]} + ${#vm[@]} + ${#bm[@]} )) -gt 0 ]; then optional_after_install   # canon4.35 r8: detached, after everything above
    printf '  %s%s%s %-30s %sstarted (%s); log: %s%s\n' "$G" "$OKM" "$N" "Shader compiler, video, gcc" "$D" "${sm[*]} ${vm[*]} ${bm[*]}" "$LOG.optional" "$N"; fi
elif [ "$RUN_SETUP" = 1 ]; then would "runtime" "frostline setup (Apple iOS 26.5, about 12 min) + selftest"
else say INFO "runtime" "skipped (--no-setup); later: frostline setup"; fi

echo
if [ "$MODE" = check ]; then
  echo "  ${D}$WOULD change$([ $WOULD = 1 ] || echo s) would be made. Nothing was changed.${N}"; [ "$FAIL" -eq 0 ]; exit $?
fi
if [ "$UPGRADE" = 1 ] && [ "$RUN_SETUP" = 1 ] && [ "$KEEP_PREV" = 0 ]; then rm -rf "$PREFIX.prev"; log "upgrade: removed $PREFIX.prev"; fi   # canon4.23 (canon4.34: unless --keep-prev)
ELAPSED=$(( $(date +%s) - T0 ))
HOSTIP=$(hostname -I 2>/dev/null | awk '{print $1}')
[ "$UPGRADE" = 1 ] && echo "${G}${OKM}${N} ${B}Upgraded from ${curver:-the previous kit}${N}  ${D}(your apps and their data are kept)${N}"
echo "${G}${OKM}${N} ${B}Frostline is installed${N}  ${D}($((ELAPSED/60))m $(printf %02d $((ELAPSED%60)))s)${N}"
[ -n "$ADMIN" ] && [ "$ADMIN_RULE" = 1 ] && echo "  ${D}$ADMIN can run frostline directly; it runs as the $SVC_USER user.${N}"
cat <<EOF

  Next:
    frostline add MyApp.app      ${D}install your iOS simulator build (.app, .zip or .tar.gz)${N}
    frostline up MyApp           ${D}launch it and wait for its first screen${N}
    frostline up settings        ${D}no app handy? open iOS Settings${N}

  Agents:  claude mcp add frostline -- ssh ${ADMIN:-you}@${HOSTIP:-this-host} frostline mcp
EOF
