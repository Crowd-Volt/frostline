#!/usr/bin/env bash
# Frostline kit build (canon4.12): a reproducible linux-arm64 kit from the canon trees and pinned inputs.
#
#   build.sh --inputs FILE --out DIR [--release X.Y.Z] [--zstd] [--include-ipsw] [--check-reproducible] [--bootstrap]
#   build.sh --record-prebuilt APP.app --record DIR [--record-xct PRODUCTS[:TARGET] ...] [--record-ui PRODUCTS[:TARGET] ...]
#                                                     (on a box with this tree's --bootstrap kit installed and the compiler lane
#                                                      /etc/frostline/native-build names: record the prebuilt store into DIR for
#                                                      every variant in kit/variants.txt, one installed pbrec launch each; lab 3 0232:
#                                                      each --record-xct is one `frostline test xctest --variant pbrec` launch, the
#                                                      xct.logic / xct.hosted entries of variants.txt, and --record-ui the
#                                                      xct.ui entry. xct-fixtures/build.py builds a test of each kind)
#
# The tree is the checkout this script sits in (stack/kit/build.sh). FILE is the build's one inputs file (kit_inputs.py,
# format frostline-kit-inputs-1); nothing else outside the tree is read by default. Inputs (all pinned; the build refuses on
# any difference):
#   - the inputs' core folder -> core/artifacts: libsystem_kernel, darlingserver, libsystem_pthread + mldr, dyld,
#     libsystem_platform, libsystem_kernel_firstpass, each pinned by sha256 in its core.json
#   - the provider checkout (git, clean) -> frostline/runtime (git archive HEAD) and the runner: for a tree build (no `infra`)
#     the checkout this script sits in, at its root, sealed from the inputs into WORK/recipe/core.json first (the committed
#     stack/core.json is a lab's and is not read); for a lab, its tree's frostline/ and darling/ checkouts and the recipe it
#     sealed (seal.py verify)
#     A tree build's core is a public one (core_public.py record), so its seal is one of two: --release X.Y.Z (the release
#     train: seal.py seal --release, refused unless the core's series is that release's) or, without it, a contributor
#     seal (seal.py seal --not-a-release: the kit says not a release). A lab build seals nothing here and takes no --release.
#   - the prebuilt tool-step store: every clang/ld step a launch runs, recorded on a build host that has the pinned Swift
#     6.3.3 toolchain, cctools and the iPhoneSimulator SDK of ours.lock.json (run.py --prebuilt-record; variant pbrec). It is the
#     inputs' `record` (the folder the recording wrote, build.sh --record-prebuilt --record DIR), needed by every kit but a
#     --bootstrap one
#   - the vendored launch infrastructure (seal.py: the provider's runtime/, or a lab's under the inputs' `infra`) and the
#     arm-hello harness from the same root (the provider's runtime/, or the inputs' `harness` with `infra`)
#   - the inputs' derived folder: every derive/ layout, the runtime closure receipt and manifest, the XCTest helper (made by
#     derive_inputs.py from the builder's own runtime and SDK); the inputs' cache: the pinned upstream archives and rnskia/
#   - the inputs' download folder (layouts/, manifests/) for a kit with the download route; without it, the import-only kit
# Output: DIR/frostline-kit-canon4.12.tar (+ .sha256, KIT-MANIFEST.sha256 with paths relative to the kit root) and
# install.sh next to it. --zstd writes .tar.zst and its checksum instead. Deterministic: sorted members, owner 0:0, modes a+rX, mtime = the provider HEAD commit time.
# --check-reproducible builds twice from scratch and compares the tar digests.
set -euo pipefail
OUT=""; INPUTS=""; RELEASE=""; SUFFIX=.tar; TAR_COMPRESS=(); KIT_FLAGS=(); TWICE=0; BOOTSTRAP=0; RECAPP=""; RECORD=""; RECXCT=(); RECUI=()
while [ $# -gt 0 ]; do
  case "$1" in
    --out) OUT="$2"; shift ;;
    --zstd) SUFFIX=.tar.zst; TAR_COMPRESS=(-I "zstd -10") ;;
    --include-ipsw) KIT_FLAGS+=(--include-ipsw) ;;
    --inputs) INPUTS="$2"; shift ;;
    --release) RELEASE="$2"; shift ;;   # a tree build's release seal (seal.py seal --release X.Y.Z)
    --check-reproducible) TWICE=1 ;;
    --record-prebuilt) RECAPP="$2"; shift ;;
    --record) RECORD="$2"; shift ;;   # the account's record folder the pbrec launches write: the kit build's record
    --record-ui) RECUI+=("$2"); shift ;;   # C150: record the actual UI launch configuration
    --bootstrap) BOOTSTRAP=1; KIT_FLAGS+=(--bootstrap) ;;   # a kit with no recorded launches: the canary build installs it as the core its own recording runs against, and never ships it
    --record-xct) RECXCT+=("$2"); shift ;;   # lab 3 0232
    -h|--help) sed -n '2,36p' "$0"; exit 0 ;;
    *) echo "unknown option $1"; exit 2 ;;
  esac
  shift
done
HERE=$(cd "$(dirname "$0")" && pwd)
CANON=$(cd "$HERE/../.." && pwd)   # the tree: stack/kit/build.sh sits in it
[ "$BOOTSTRAP" = 0 ] || [ "$TWICE" = 0 ] || { echo "--bootstrap is built once: it is never shipped, so there is nothing to compare"; exit 2; }
if [ -n "$RECAPP" ]; then   # canon4.11 (fresh-VM K3): one pbrec launch per documented variant
  [ -n "$RECORD" ] || { echo "--record DIR required: the folder the recording writes, the kit build's record"; exit 2; }
  # A3 (12-14): the recording runs on the installed route, as a user's launch does: this box's installed kit (the --bootstrap kit
  # of this tree) and its core, `frostline up/test --variant pbrec` and `frostline down`. Each launch records into the account's
  # record folder (launch.py: the state folder's tmp/frostline-prebuilt-record), which is DIR: the caller names it, empty, and
  # the kit build then reads it as the inputs' record. The steps compile with the compiler lane the box's administrator names
  # in /etc/frostline/native-build (run.py, native_root.py).
  F=$(command -v frostline) || { echo "RECORDING REFUSED: no installed frostline (install this tree's --bootstrap kit first)"; exit 3; }
  [ ! -e "$RECORD" ] || [ -z "$(ls -A "$RECORD")" ] || { echo "RECORDING REFUSED: $RECORD is not empty: an earlier recording's entries are not this kit's"; exit 2; }
  # A recording launch is a way to make the build compile and record its launch configuration, not a check of the app: the app of a
  # variant can die on a race of the runtime (canary 12-01 r16: Ice Cubes, `diagverbs`, SIGSEGV in libdispatch's worker thread 10 s
  # after its first screen, one launch in some forty) after the entries were compiled. A launch that fails is stopped and made again,
  # up to REC_TRIES times, and each failure is said in the log; a launch that fails every time still fails the build.
  REC_TRIES=${FROSTLINE_REC_TRIES:-3}
  # Every recording runs in one state: without the prepared iOS cache. The box makes that cache in the background, so a recording
  # would otherwise run partly with it and partly without, by the hour. The steps are the same either way (MEASURED 12-23: 68 of
  # 68 commands in six pairs of starts), but a variant that only starts without the cache once went through by luck (nol3v25).
  export FROSTLINE_DYLD_CACHE=off
  # A test run writes its results into the folder it is started in, which is the checkout here, and a release is then refused: it
  # builds from a clean one. So each run gets a folder of its own elsewhere. They stay when a recording fails.
  RESULTS=$(mktemp -d "${TMPDIR:-/tmp}/frostline-recording-tests.XXXXXX")
  rec_try() {   # rec_try NAME COMMAND...: the command, again after a failure (a stop in between), its last status when out of tries
    local what=$1 n=1 rc stop said; shift
    while :; do
      rc=0; "$@" || rc=$?
      stop=0; said=$("$F" down --all < /dev/null 2>&1) || stop=$?   # the recording box runs only these launches
      printf '%s\n' "$said" | cut -c1-200
      # a stop that failed may leave the launch up beside the next one: the recording ends there
      [ "$stop" = 0 ] ||
        { echo "RECORDING STOP FAILED $what: frostline down exited $stop, its launch may still be up"; return 1; }
      [ "$rc" != 0 ] || return 0
      echo "RECORDING FLAKE $what: attempt $n of $REC_TRIES failed (status $rc)"
      [ "$n" -lt "$REC_TRIES" ] || return "$rc"
      n=$((n + 1))
    done
  }
  rec_up() {   # rec_up VARIANT-ID VARIANT: one `up` of a variant
    "$F" up --ephemeral --name "kitrec-${1//_/-}-$(date +%s)" --minutes 10 --app "$RECAPP" --ui-timeout 240 --timeout 380 --variant "$2" < /dev/null | cut -c1-120   # canon4.12: stdin closed (a launch read the variant list)
  }
  grep -v "^#" "$HERE/variants.txt" | sed "s/#.*//" | while read -r v; do [ -n "$v" ] || continue
    case "$v" in xct.*) continue ;; esac   # lab 3 0232: recorded by --record-xct below
    t=pbrec; [ "$v" = default ] || t="pbrec+$v"
    rec_try "variant $v" rec_up "$v" "$t"
  done
  rec_xct() {   # rec_xct PRODUCTS-DIR [TARGET]
    "$F" test xctest "$1" ${2:+--target "$2"} --variant pbrec --max-iterations 1 --minutes 10 \
      --evidence-dir "$(mktemp -d "$RESULTS/XXXXXX")" < /dev/null | cut -c1-160
  }
  # lab 3 0232: XCTest launches run without the hosted services (launch.py: no services/share sheet for xct), so their observer
  # link differs from every `up` variant; an installed kit without these entries refuses every `frostline test xctest` at observer-link
  # (MEASURED lab 3 v37 on canon4.15, logic and hosted bundles alike). launch.py labels the entries xct.logic / xct.hosted.
  for x in ${RECXCT[@]+"${RECXCT[@]}"}; do
    d=${x%%:*}; tg=""; [ "$d" = "$x" ] || tg=${x#*:}
    rec_try "xct $d" rec_xct "$d" "$tg"
  done
  rec_ui() {   # rec_ui PRODUCTS-DIR [TARGET]: a UI test turns on its target job, app scene and hosted tree itself (launch.py)
    "$F" test xctest "$1" ${2:+--target "$2"} --variant pbrec --max-iterations 1 --minutes 10 --test-hang 600 --stall 700 \
      --evidence-dir "$(mktemp -d "$RESULTS/XXXXXX")" < /dev/null | cut -c1-160
  }
  for x in ${RECUI[@]+"${RECUI[@]}"}; do
    d=${x%%:*}; tg=""; [ "$d" = "$x" ] || tg=${x#*:}
    rc=0
    rec_try "ui $d" rec_ui "$d" "$tg" || rc=$?
    [ "$rc" = 0 ] || { echo "UI prebuilt recording failed (test exit $rc)"; exit "$rc"; }
  done
  [ -n "$(ls -A "$RECORD" 2>/dev/null)" ] || { echo "RECORDING EMPTY: no launch wrote $RECORD: --record names the account's record folder"; exit 3; }
  rm -rf "$RESULTS"
  echo "RECORDED $(find "$RECORD" -mindepth 1 -maxdepth 1 -type d | wc -l) entries into $RECORD"
  exit 0
fi
[ -n "$OUT" ] || { echo "--out DIR required"; exit 2; }
[ -n "$INPUTS" ] || { echo "--inputs FILE required: the build's one inputs file (stack/kit/kit_inputs.py)"; exit 2; }
python3 -B "$HERE/kit_inputs.py" check "$INPUTS" || exit 2
# before the Go builds below: a kit with recorded launches cannot be made without the recorded store
[ "$BOOTSTRAP" = 1 ] || python3 -B "$HERE/kit_inputs.py" get "$INPUTS" record > /dev/null ||
    { echo "the inputs file names no 'record' (the folder build.sh --record-prebuilt --record DIR wrote): every kit but a --bootstrap one needs it"; exit 2; }
INPUTS=$(cd "$(dirname "$INPUTS")" && pwd)/$(basename "$INPUTS")
[ "$(uname -m)" = aarch64 ] || { echo "build host must be linux-arm64"; exit 2; }
[ "$SUFFIX" = .tar ] || command -v zstd >/dev/null || { echo "missing zstd"; exit 2; }
for t in git python3 tar sha256sum; do command -v $t >/dev/null || { echo "missing $t"; exit 2; }; done
clean() {   # clean NAME DIR: DIR is a git checkout with nothing uncommitted (a git failure is fatal too)
  local out; out=$(git -C "$2" status --porcelain) || { echo "$1 $2 is no git checkout"; exit 3; }
  [ -z "$out" ] || { echo "$1 $2 has uncommitted changes"; exit 3; }
}
release_tree_same() {   # release_tree_same STEP: after STEP, the release checkout is still clean at the commit it was found clean at
  local now; now=$(git -C "$PROVIDER" status --porcelain --untracked-files=all) || { echo "after $1: $PROVIDER is no git checkout"; exit 3; }
  [ -z "$now" ] || { echo "after $1: $PROVIDER has changed or untracked files: a release kit builds from a clean checkout"; exit 3; }
  [ "$(git -C "$PROVIDER" rev-parse --verify 'HEAD^{commit}')" = "$FROSTLINE_KIT_TREE_CLEAN" ] ||
    { echo "after $1: $PROVIDER is no longer at $FROSTLINE_KIT_TREE_CLEAN"; exit 3; }
}
if python3 -B "$HERE/kit_inputs.py" get "$INPUTS" infra > /dev/null 2>&1; then
  # a lab (the inputs' infra): its tree holds the Darling and provider checkouts and the recipe it sealed
  [ -z "$RELEASE" ] || { echo "--release seals a tree build: a lab build reads the recipe its lab sealed (seal.py seal)"; exit 2; }
  PROVIDER="$CANON/frostline"
  clean "the Darling tree" "$CANON/darling"
  clean "the provider tree" "$PROVIDER"
  ( cd "$CANON/stack" && python3 -B seal.py verify | tail -1 ) | grep -q 'verify: OK' || { echo "canon recipe does not verify (seal.py verify)"; exit 3; }
else
  # a tree build: the provider is this checkout, and the recipe is sealed from the inputs into their work folder
  # (seal.py: WORK/recipe/core.json); the committed stack/core.json is a lab's and is not read
  PROVIDER=$(cd "$CANON/.." && pwd)
  clean "the checkout" "$PROVIDER"
  if [ -n "$RELEASE" ]; then
    # a release builds from a checkout with nothing changed or untracked, and the kit records the commit it found clean
    # (stack/KIT-RELEASE.json build_commit, build_tree_clean: release_cut.py refuses a kit without them)
    dirty=$(git -C "$PROVIDER" status --porcelain --untracked-files=all) || { echo "the checkout $PROVIDER is no git checkout"; exit 3; }
    [ -z "$dirty" ] || { echo "--release builds from a clean checkout: $PROVIDER has changed or untracked files (git status --untracked-files=all)"; exit 3; }
    FROSTLINE_KIT_TREE_CLEAN=$(git -C "$PROVIDER" rev-parse --verify 'HEAD^{commit}') || exit 3
    export FROSTLINE_KIT_TREE_CLEAN
    claim=(--release "$RELEASE")
  else
    unset FROSTLINE_KIT_TREE_CLEAN
    claim=(--not-a-release)
  fi
  python3 -B "$CANON/stack/seal.py" seal --inputs "$INPUTS" "${claim[@]}" || exit 3
  [ -z "$RELEASE" ] || release_tree_same "the seal"
fi
EPOCH=$(git -C "$PROVIDER" log -1 --format=%ct)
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
  ( umask "$um"; ${cpus:+taskset -c "$cpus"} python3 -B "$HERE/make_kit412.py" "$stage" --inputs "$INPUTS" --go-pins "$go_pins" "${KIT_FLAGS[@]}" > "$stage.log" 2>&1 ) || { tail -5 "$stage.log"; exit 4; }
  ( cd "$stage" && find . -type f ! -name KIT-MANIFEST.sha256 -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > KIT-MANIFEST.sha256 )
  ( cd "$stage" && tar "${TAR_COMPRESS[@]}" --sort=name --owner=0 --group=0 --numeric-owner --mode=a+rX,go-w,ug-s --mtime=@"$EPOCH" --format=gnu -cf "$tar" . )
}

# --check-reproducible builds twice on DIFFERENT CPU counts and umasks: all the CPUs this shell may use under its umask, then
# the first half of them under another umask (077, or 022 when the shell's is 077). A kit whose bytes depend on the build
# machine's CPU count or umask (the DNS-SD record did both until 2026-11-20) fails here, on one box.
CPUS_ALL=$(python3 -c 'import os; print(",".join(map(str, sorted(os.sched_getaffinity(0)))))')
CPUS_HALF=$(python3 -c 'import os; c = sorted(os.sched_getaffinity(0)); print(",".join(map(str, c[:max(1, len(c) // 2)])))')
build_once "$OUT/stage" "$KIT" "$CPUS_ALL"
[ -z "$RELEASE" ] || release_tree_same "the kit build"
# what release_cut.py would refuse hours later: a file that comes neither from the commit nor from where the check knows it comes from
[ -z "$RELEASE" ] || python3 -B "$CANON/ci/release_kit_files.py" "$PROVIDER" "$FROSTLINE_KIT_TREE_CLEAN" "$OUT/stage" || exit 4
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
