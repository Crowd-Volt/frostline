#!/usr/bin/env bash
# The action's set-up half. `install.sh preflight` checks the runner and names the release; `install.sh install` downloads
# that release into FL_KIT_DIR (unless the kit cache already filled it), checks SHA256SUMS.sig against the release key this
# action's own checkout carries (canon/ci/release-key.pub, never one from the release) and the installer and kit against
# SHA256SUMS, and runs the installer with sudo.
set -euo pipefail
# the trust anchor: the release key of this action's own checkout, found before any cd; nothing in the environment replaces it
RELEASE_KEY=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/release-key.pub

# a refusal is also kept for the job summary (summary.sh): FL_ERRORS, when the action names one, and never through a link
# or into what is not a plain file
fail() {
  echo "::error::$1" >&2
  if [[ ${FL_ERRORS:-} == /* && ! -L $FL_ERRORS && ( ! -e $FL_ERRORS || -f $FL_ERRORS ) ]]; then
    mkdir -p -- "${FL_ERRORS%/*}" && printf '%s\n' "$1" >> "$FL_ERRORS"
  fi
  exit 1
}
out() { [[ -z ${GITHUB_OUTPUT:-} ]] || echo "$1=$2" >> "$GITHUB_OUTPUT"; }
step=${1:-}

# the phone and the iOS go on frostline's command line and, the phone, into artifact names
phone_words() {
  [[ ${FL_DEVICE_TYPE:-} =~ ^([A-Za-z0-9][A-Za-z0-9\ .()-]{0,60})?$ ]] || fail "device-type must be a name that frostline device types lists, such as iphone-air."
  [[ ${FL_RUNTIME:-} =~ ^([0-9A-Za-z][0-9A-Za-z.-]{0,60})?$ ]] || fail "runtime must be an iOS that frostline setup --list names, such as 27.2."
}

preflight() {
  # a second use of the action in one job starts with no summary and no refusal of the first one
  [[ ${FL_ERRORS:-} != /* ]] || rm -f -- "$FL_ERRORS" 2> /dev/null || true
  [[ ${FL_OUT:-} != /* ]] || rm -f -- "$FL_OUT/summary.md" 2> /dev/null || true
  [[ $(uname -s) == Linux && $(uname -m) == aarch64 ]] ||
    fail "Use a Linux Arm64 runner such as ubuntu-24.04-arm."
  # Frostline runs iOS code natively, so the CPU needs Apple M1's feature level. GitHub's arm64 runners have it (Neoverse
  # N2 and V3); Neoverse N1 machines (AWS Graviton2, Ampere Altra: Oracle A1, Hetzner CAX) stop every app with SIGILL.
  local features part f missing=()
  features=$(grep -m1 '^Features' "${FL_CPUINFO:-/proc/cpuinfo}" 2>/dev/null || true)
  part=$(grep -m1 '^CPU part' "${FL_CPUINFO:-/proc/cpuinfo}" 2>/dev/null | awk '{print $NF}' || true)
  for f in ilrcpc jscvt; do [[ " $features " == *" $f "* ]] || missing+=("$f"); done
  (( ${#missing[@]} == 0 )) ||
    fail "This CPU (part ${part:-unknown}) lacks ${missing[*]}: Frostline needs an Armv8.4 CPU such as Neoverse N2 or V2 (Graviton3 or newer, Azure Cobalt, Google Axion). Neoverse N1 (Graviton2, Ampere Altra) cannot run iOS apps."
  echo "cpu: part ${part:-unknown}, ilrcpc and jscvt present"
  # Recorded, never changed: Frostline's own namespace service needs no unprivileged user namespaces, and its installer
  # keeps the host's restriction on.
  echo "unprivileged user namespaces restricted by AppArmor: $(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null || echo 'n/a')"

  phone_words
  # with install off (Frostline already on a self-hosted runner) there is no release to name
  if [[ ${FL_INSTALL:-true} == true ]]; then
    # the action's own ref names the release when version is unset. github.action_ref can be empty in a composite action;
    # the runner still checks the action out at _actions/OWNER/REPO/REF, so that folder's name is the ref. Releases are
    # tagged alpha-X.Y.Z or alpha-X.Y.Z.W (vX.Y.Z also accepted)
    local ref=${FL_ACTION_REF:-}
    if [[ -z $ref && ${GITHUB_ACTION_PATH:-} == */_actions/*/*/* ]]; then
      # the preview action is the folder preview/ of that checkout
      ref=${GITHUB_ACTION_PATH%/preview}
      ref=${ref##*/}
    fi
    if [[ -z ${FL_TAG:-} && $ref =~ ^(alpha-|v)?[0-9]+(\.[0-9]+){2,3}(-[A-Za-z0-9.-]+)?$ ]]; then
      FL_TAG=$ref
    fi
    [[ ${FL_TAG:-} =~ ^[a-zA-Z0-9][a-zA-Z0-9._+-]*$ ]] || fail "Set version to an exact release tag."
    echo "release: $FL_TAG"
    out tag "$FL_TAG"
  fi
}

# what another iOS takes beside the default one (frostline_setup.py room_beside, which says the number of each and refuses a disk that lacks
# it): the room the installer asks to keep free serves both, one after the other
SECOND_IOS_GB=23
# default_ios INSTALLER: the runtime input names the iOS that every install has (the checked installer says which), so a matrix may name it
default_ios() { [[ " $(sed -n "s/^DEFAULT_IOS='\([^']*\)'.*/\1/p" "$1" | head -1) " == *" $FL_RUNTIME "* ]]; }

# make_room INSTALLER: on a GitHub-hosted runner, delete preinstalled SDKs this job does not use until / has the free space
# the checked installer asks for (its CI floor when it has one, else its first-install floor), the most GB per second first.
# MEASURED 12-18: a 2-vCPU private-repo runner starts with 34 GB free, a 4-vCPU public-repo runner with 106 GB. Deleting
# everything took 59-60 s on both: .NET 25 s for 6 GB, the tool cache 44 s for 4 GB, Azure CLI 16 s for 1 GB, and a docker
# prune 60 s that freed nothing; the first tier below frees about 5 GB in about 8 s. The installer also refuses a group- or
# world-writable /opt.
make_room() {
  [[ ${FL_MAKE_ROOM:-false} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]] || return 0
  sudo chmod go-w /opt
  local need t=$SECONDS tier gone=()
  need=$(sed -n 's/^FLOOR_DISK_NO_PREWARM_GB=\([0-9][0-9]*\).*/\1/p' "$1" | head -1)
  [[ -n $need ]] || need=$(sed -n 's/^FLOOR_DISK_GB=\([0-9][0-9]*\).*/\1/p' "$1" | head -1)
  need=$(( ${need:-45} + 1 ))   # df rounds down to whole GB
  [[ -z ${FL_RUNTIME:-} ]] || need=$(( need + SECOND_IOS_GB ))
  local tiers=(
    '/usr/share/swift /usr/lib/jvm /usr/local/aws-cli /usr/local/share/powershell /opt/microsoft /usr/share/kotlinc
     /usr/local/lib/android /usr/local/.ghcup /opt/ghc /usr/share/miniconda /usr/local/share/chromium /opt/google
     /usr/local/julia* /usr/local/share/boost'
    /usr/share/dotnet /opt/hostedtoolcache /opt/az docker)
  for tier in "${tiers[@]}"; do
    (( $(free_gb) < need )) || break
    if [[ $tier == docker ]]; then
      ! command -v docker > /dev/null || sudo docker system prune -af > /dev/null
    else
      # shellcheck disable=SC2086  # a tier is a list of paths, some of them globs
      sudo rm -rf -- $tier
    fi
    gone+=("${tier%% *}")
  done
  echo "room: $(free_gb) GB free, the installer asks $((need - 1)) GB; ${#gone[@]} of ${#tiers[@]} tiers deleted in $((SECONDS - t)) s"
}

# / : the installer checks the file system that holds its state (/var/lib/frostline), which on a hosted runner is /
free_gb() { df -BG --output=avail / | tail -1 | tr -dc 0-9; }

install() {
  [[ ${FL_TAG:-} =~ ^[a-zA-Z0-9][a-zA-Z0-9._+-]*$ ]] || fail "Set version to an exact release tag."
  [[ ${FL_REPOSITORY:-} =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || fail "kit-repository must be OWNER/REPO."
  [[ ${FL_KIT_DIR:-} == /* ]] || fail "FL_KIT_DIR must be an absolute path."
  # --no-prewarm: on a 2-vCPU, 7.7 GiB hosted runner the prewarm costs the job time it never earns back. MEASURED 12-16
  # (kit .42 with the re-entry KillMode fix, #3208): the install took 478 and 501 s with it, 297 and 314 s without; the
  # shared-cache build it starts cannot finish within the job, and while it runs its memory reserve leaves no room for a
  # device, so the job's first launch was refused ("the box is full") in 2 of 2 runs
  local args=(--yes --single-owner --no-prewarm)
  if [[ -n ${FL_PLATFORM:-} ]]; then
    [[ $FL_PLATFORM == /* && -d $FL_PLATFORM/Library && -d $FL_PLATFORM/usr ]] ||
      fail "xctest-platform must name the absolute Developer directory containing Library and usr."
    args+=(--xctest-platform "$FL_PLATFORM")
  fi
  if [[ -n ${FL_IMPORT_FROM:-} ]]; then
    [[ $FL_IMPORT_FROM == /* && -e $FL_IMPORT_FROM ]] || fail "import-from must name an existing absolute path."
    args+=(--import-from "$FL_IMPORT_FROM")
  fi
  mkdir -p "$FL_KIT_DIR"
  cd "$FL_KIT_DIR"
  shopt -s nullglob
  local installers=(install-*.sh) kits=(frostline-kit-*.tar) t=$SECONDS
  if (( ${#installers[@]} == 1 && ${#kits[@]} == 1 )) && [[ -f SHA256SUMS && -f SHA256SUMS.sig ]]; then
    echo "kit: from the cache"
  else
    # gh's own answer to a missing token is a generic `gh auth login` hint, which names nothing in this action
    [[ -n ${GH_TOKEN:-} ]] || fail "The token input is empty. Leave it unset for the workflow's github.token, or pass a token that can read $FL_REPOSITORY releases."
    command -v gh > /dev/null || fail "This runner has no gh, the GitHub CLI, which downloads the release. Install it (https://cli.github.com), or install Frostline on the runner once and pass install: false."
    rm -f -- install-*.sh frostline-kit-*.tar SHA256SUMS SHA256SUMS.sig
    gh release download "$FL_TAG" --repo "$FL_REPOSITORY" -p 'install-*.sh' -p 'frostline-kit-*.tar' -p SHA256SUMS -p SHA256SUMS.sig
    installers=(install-*.sh) kits=(frostline-kit-*.tar)
    echo "kit: downloaded in $((SECONDS - t)) s"
  fi
  unset GH_TOKEN
  (( ${#installers[@]} == 1 && ${#kits[@]} == 1 )) || fail "Expected one installer and one kit."
  local asset hash
  [[ -f $RELEASE_KEY ]] || fail "This action's checkout has no release key ($RELEASE_KEY): no release of it can be verified."
  [[ -f SHA256SUMS.sig && ! -L SHA256SUMS.sig && -f SHA256SUMS && ! -L SHA256SUMS ]] || fail "Missing SHA256SUMS or SHA256SUMS.sig."
  openssl dgst -sha256 -verify "$RELEASE_KEY" -signature SHA256SUMS.sig SHA256SUMS > /dev/null ||
    fail "SHA256SUMS is not signed by the release key."
  for asset in "${installers[0]}" "${kits[0]}"; do
    [[ -f $asset && ! -L $asset ]] || fail "Missing regular release file."
    hash=$(sha256sum -- "$asset")
    grep -Fqx -- "$hash" SHA256SUMS || fail "Missing or invalid SHA256 checksum for $asset."
  done
  if [[ -n ${FL_RUNTIME:-} ]] && default_ios "${installers[0]}"; then
    echo "iOS $FL_RUNTIME is the one that every install has: nothing more is set up"
    FL_RUNTIME=
  fi
  make_room "${installers[0]}"
  t=$SECONDS
  # the kit that was checked, by its path: the installer would otherwise pick the newest kit it finds itself
  sudo bash "${installers[0]}" --kit "$PWD/${kits[0]}" "${args[@]}"
  echo "installed in $((SECONDS - t)) s"
  if [[ -n ${FL_RUNTIME:-} ]]; then
    t=$SECONDS
    # --no-prewarm: its first start is the tests' own, as for the default iOS above
    sudo bash "${installers[0]}" --runtime "$FL_RUNTIME" --no-prewarm --yes || fail "iOS $FL_RUNTIME was not set up: the lines above say why."
    echo "iOS $FL_RUNTIME set up in $((SECONDS - t)) s"
  fi
  frostline --version
}

case $step in
  preflight) preflight ;;
  install) install ;;
  *) fail "usage: install.sh preflight|install" ;;
esac
