#!/usr/bin/env bash
# Frostline kit build (canon4.12): a reproducible linux-arm64 kit from the canon trees and pinned inputs.
#
#   build.sh --out DIR [--zstd] [--include-ipsw] [--check-reproducible] [--canon /run/ios-linux-lab-1000/frostline-canon3]
#   build.sh --record-prebuilt APP.app [--cli PATH] [--record-xct PRODUCTS[:TARGET] ...] [--record-ui PRODUCTS[:TARGET] ...]
#                                                     (on a build host with /opt/frostline-toolchain (toolchain.py), through
#                                                      the installed command (--cli, default /usr/local/bin/frostline): record the prebuilt store for
#                                                      every variant in kit/variants.txt, one pbrec launch each; lab 3 0232:
#                                                      each --record-xct is one `frostline test xctest --variant pbrec` launch, the
#                                                      xct.logic / xct.hosted entries of variants.txt; canon's inputs:
#                                                      inputs/xct-products/icecubes (logic) and
#                                                      inputs/xct-products/kickstarter:Library-Keychain-iOSTests (hosted))
#
# Inputs (all pinned; the build refuses on any difference):
#   - the canon Darling tree (git, clean) -> core/artifacts: libsystem_kernel, darlingserver, libsystem_pthread (built by
#     build_canon3.py from darling_series.py D01-D56) + mldr, dyld, libsystem_platform, libsystem_kernel_firstpass (the o2
#     build, pinned by sha256 in core/core.json)
#   - the canon provider tree (git, clean) -> frostline/runtime (git archive HEAD) and the runner
#   - the prebuilt tool-step store: every clang/ld step a launch runs, recorded on a build host that has the pinned Swift
#     6.3.3 toolchain, cctools and the iPhoneSimulator 26.5 SDK (run.py --prebuilt-record; variant pbrec)
#   - the vendored launch infrastructure (runtime-verdict10 helpers, frozen arm-hello, closure receipt+manifest)
#   - the derive layouts: built from the main lab's pinned input trees and the runtime layer inventory (52e92045...)
# Output: DIR/frostline-kit-canon4.12.tar (+ .sha256, KIT-MANIFEST.sha256 with paths relative to the kit root) and
# install.sh next to it. --zstd writes .tar.zst and its checksum instead. Deterministic: sorted members, owner 0:0, modes a+rX, mtime = the provider HEAD commit time.
# --check-reproducible builds twice from scratch and compares the tar digests.
set -euo pipefail
OUT=""; SUFFIX=.tar; TAR_COMPRESS=(); KIT_FLAGS=(); CANON=/run/ios-linux-lab-1000/frostline-canon3; TWICE=0; BOOTSTRAP=0; RECAPP=""; RECXCT=(); RECUI=(); CLI=/usr/local/bin/frostline
export FROSTLINE_PREBUILT_RECORD="${FROSTLINE_PREBUILT_RECORD:-$HOME/.local/state/frostline/tmp/frostline-prebuilt-record}"
while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT="$2"; shift ;;
    --zstd) SUFFIX=.tar.zst; TAR_COMPRESS=(-I "zstd -10") ;;
    --include-ipsw) KIT_FLAGS+=(--include-ipsw) ;;
    --canon) CANON="$2"; shift ;;
    --check-reproducible) TWICE=1 ;;
    --record-prebuilt) RECAPP="$2"; shift ;;
    --cli) CLI="$2"; shift ;;   # the installed command the recording launches through
    --record-ui) RECUI+=("$2"); shift ;;   # C150: record the actual UI launch configuration
    --bootstrap) BOOTSTRAP=1; KIT_FLAGS+=(--bootstrap) ;;   # a kit with no recorded launches: the canary build installs it as the core its own recording runs against, and never ships it
    --record-xct) RECXCT+=("$2"); shift ;;   # lab 3 0232
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown option $1"; exit 2 ;;
  esac
  shift
done
HERE=$(cd "$(dirname "$0")" && pwd)
if [ -n "$RECAPP" ]; then   # canon4.11 (fresh-VM K3): one pbrec launch per documented variant
  # The recording goes through the installed command, as the account, like every other launch: the kit it records with (the
  # canary build installs a bootstrap kit from this tree) runs each tool step with the build host's compiler lane, which a device
  # namespace sees at /opt/frostline-toolchain (toolchain.py), and keeps it in the account's record folder
  # (FROSTLINE_PREBUILT_RECORD's default). The installed core stops what it started.
  F() {
    env -u SUDO_USER -u SUDO_UID -u SUDO_GID -u SUDO_COMMAND -u FROSTLINE_CALLER -u FROSTLINE_STATE -u FROSTLINE_HOME \
      OS_ACTIVITY_MODE=disable FROSTLINE_OUTPUT=json "$CLI" "$@" < /dev/null
  }
  rec_down() { F down --all --wait; }
  # A recording launch is a way to make the build compile and record its launch configuration, not a check of the app: the app of a
  # variant can die on a race of the runtime (canary 12-01 r16: Ice Cubes, `diagverbs`, SIGSEGV in libdispatch's worker thread 10 s
  # after its first screen, one launch in some forty) after the entries were compiled. A launch that fails is stopped and made again,
  # up to REC_TRIES times, and each failure is said in the log; a launch that fails every time still fails the build.
  REC_TRIES=${FROSTLINE_REC_TRIES:-3}
  rec_try() {   # rec_try NAME COMMAND...: the command, again after a failure (a `down` in between), its last status when out of tries
    local what=$1 n=1 rc stop said; shift
    while :; do
      rc=0; "$@" || rc=$?
      stop=0; said=$(rec_down) || stop=$?
      printf '%s\n' "$said" | cut -c1-200
      # a stop that failed may leave the launch up beside the next one: the recording ends there
      [ "$stop" = 0 ] || { echo "RECORDING STOP FAILED $what: down exited $stop, its launch may still be up"; return 1; }
      [ "$rc" != 0 ] || return 0
      echo "RECORDING FLAKE $what: attempt $n of $REC_TRIES failed (status $rc)"
      [ "$n" -lt "$REC_TRIES" ] || return "$rc"
      n=$((n + 1))
    done
  }
  rec_up() {   # rec_up VARIANT-ID TARGET: one `up` of a variant; every attempt has its own session name
    F up --ephemeral --name "kitrec-${1//_/-}-$(date +%s)" --minutes 10 --app "$RECAPP" --ui-timeout 240 --timeout 380 --variant "$2" | cut -c1-120
  }
  grep -v "^#" "$HERE/variants.txt" | sed "s/#.*//" | while read -r v; do [ -n "$v" ] || continue
    case "$v" in xct.*) continue ;; esac   # lab 3 0232: recorded by --record-xct below
    t=pbrec; [ "$v" = default ] || t="pbrec+$v"
    rec_try "variant $v" rec_up "$v" "$t"
  done
  rec_xct() {   # rec_xct PRODUCTS-DIR [TARGET]
    F test xctest "$1" ${2:+--target "$2"} --name "kitrec-xct-$(date +%s)" --variant pbrec --max-iterations 1 --minutes 10 | cut -c1-160
  }
  # lab 3 0232: XCTest launches run without the hosted services (launch.py: no services/share sheet for xct), so their observer
  # link differs from every `up` variant; an installed kit without these entries refuses every `frostline test xctest` at observer-link
  # (MEASURED lab 3 v37 on canon4.15, logic and hosted bundles alike). launch.py labels the entries xct.logic / xct.hosted.
  for x in ${RECXCT[@]+"${RECXCT[@]}"}; do
    d=${x%%:*}; tg=""; [ "$d" = "$x" ] || tg=${x#*:}
    rec_try "xct $d" rec_xct "$d" "$tg"
  done
  rec_ui() {   # rec_ui PRODUCTS-DIR [TARGET]
    FROSTLINE_UITEST_TARGET_JOB=1 FROSTLINE_UITEST_APP_SCENE=1 FROSTLINE_CHILD_ENV_FROSTLINE_HOSTED_TREE=1 \
      F test xctest "$1" ${2:+--target "$2"} --name "kitrec-ui-$(date +%s)" --variant pbrec \
        --max-iterations 1 --minutes 10 --test-hang 600 --stall 700 | cut -c1-160
  }
  for x in ${RECUI[@]+"${RECUI[@]}"}; do
    d=${x%%:*}; tg=""; [ "$d" = "$x" ] || tg=${x#*:}
    rc=0
    rec_try "ui $d" rec_ui "$d" "$tg" || rc=$?
    [ "$rc" = 0 ] || { echo "UI prebuilt recording failed (test exit $rc)"; exit "$rc"; }
  done
  exit 0
fi
[ -n "$OUT" ] || { echo "--out DIR required"; exit 2; }
[ "$BOOTSTRAP" = 0 ] || [ "$TWICE" = 0 ] || { echo "--bootstrap is built once: it is never shipped, so there is nothing to compare"; exit 2; }
[ "$(uname -m)" = aarch64 ] || { echo "build host must be linux-arm64"; exit 2; }
[ "$SUFFIX" = .tar ] || command -v zstd >/dev/null || { echo "missing zstd"; exit 2; }
for t in git python3 tar sha256sum; do command -v $t >/dev/null || { echo "missing $t"; exit 2; }; done
[ -z "$(git -C "$CANON/darling" status --porcelain)" ] || { echo "darling tree dirty"; exit 3; }
[ -z "$(git -C "$CANON/frostline" status --porcelain)" ] || { echo "provider tree dirty"; exit 3; }
( cd "$CANON/stack" && python3 -B seal.py verify | tail -1 ) | grep -q 'verify: OK' || { echo "canon recipe does not verify (seal.py verify)"; exit 3; }
EPOCH=$(git -C "$CANON/frostline" log -1 --format=%ct)
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
KIT="$OUT/frostline-kit-canon4.12$SUFFIX"
AGAIN="$OUT/frostline-kit-canon4.12.again$SUFFIX"

# Every kit build proves the Go binaries reproducible and hands this run's digests to make_kit412.py.
go_pins=$(mktemp -d "${TMPDIR:-/tmp}/fl-kit-pins.XXXXXXXX")
trap 'rm -rf -- "$go_pins"' EXIT
bash "$HERE/go-pins.sh" "$go_pins" "$CANON"

build_once() {   # build_once STAGE TAR [CPUS [UMASK]]: CPUS = a taskset list the whole build runs on (default: what this shell
  local stage=$1 tar=$2 cpus=${3:-} um=${4:-$(umask)}   # may use); UMASK = the umask it runs under (default: this shell's)
  ( umask "$um"; ${cpus:+taskset -c "$cpus"} python3 -B "$HERE/make_kit412.py" "$stage" --canon "$CANON" --go-pins "$go_pins" "${KIT_FLAGS[@]}" > "$stage.log" 2>&1 ) || { tail -5 "$stage.log"; exit 4; }
  ( cd "$stage" && find . -type f ! -name KIT-MANIFEST.sha256 -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > KIT-MANIFEST.sha256 )
  ( cd "$stage" && tar "${TAR_COMPRESS[@]}" --sort=name --owner=0 --group=0 --numeric-owner --mode=a+rX,go-w --mtime=@"$EPOCH" --format=gnu -cf "$tar" . )
}

# --check-reproducible builds twice on DIFFERENT CPU counts and umasks: all the CPUs this shell may use under its umask, then
# the first half of them under another umask (077, or 022 when the shell's is 077). A kit whose bytes depend on the build
# machine's CPU count or umask (the DNS-SD record did both until 2026-11-20) fails here, on one box.
CPUS_ALL=$(python3 -c 'import os; print(",".join(map(str, sorted(os.sched_getaffinity(0)))))')
CPUS_HALF=$(python3 -c 'import os; c = sorted(os.sched_getaffinity(0)); print(",".join(map(str, c[:max(1, len(c) // 2)])))')
build_once "$OUT/stage" "$KIT" "$CPUS_ALL"
sha256sum "$KIT" | tee "$KIT.sha256"
cp "$HERE/install.sh" "$OUT/install.sh"; chmod 0755 "$OUT/install.sh"
if [ "$TWICE" = 1 ]; then
  [ "$CPUS_ALL" != "$CPUS_HALF" ] || echo "reproducible: note: one CPU here, the CPU-count check cannot vary it"
  UM1=$(umask); UM2=0077; [ "$UM1" != 0077 ] || UM2=0022
  build_once "$OUT/stage2" "$AGAIN" "$CPUS_HALF" "$UM2"
  a=$(sha256sum < "$KIT"); b=$(sha256sum < "$AGAIN")
  n1=$(echo "$CPUS_ALL" | tr ',' '\n' | wc -l); n2=$(echo "$CPUS_HALF" | tr ',' '\n' | wc -l)
  if [ "$a" = "$b" ]; then echo "reproducible: yes (${a:0:16}) on $n1 and on $n2 CPUs, umask $UM1 and $UM2"; rm -f "$AGAIN"
  else echo "reproducible: NO (built on $n1 CPUs, umask $UM1: ${a:0:16}; on $n2 CPUs, umask $UM2: ${b:0:16}; the second kit is kept: $AGAIN)"; exit 5; fi
fi
echo "kit: $KIT"
