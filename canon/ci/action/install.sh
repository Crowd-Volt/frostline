#!/usr/bin/env bash
# The action's set-up half. `install.sh preflight` checks the runner and names the release; `install.sh install` downloads
# that release into FL_KIT_DIR (unless the kit cache already filled it), checks SHA256SUMS.sig against the release key this
# action's own checkout carries (canon/ci/release-key.pub, never one from the release) and the installer and kit against
# SHA256SUMS, and runs the installer with sudo.
set -euo pipefail
# the trust anchor: the release key of this action's own checkout, found before any cd; nothing in the environment replaces it
RELEASE_KEY=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/release-key.pub

fail() { echo "::error::$1" >&2; exit 1; }
out() { [[ -z ${GITHUB_OUTPUT:-} ]] || echo "$1=$2" >> "$GITHUB_OUTPUT"; }
step=${1:-}

preflight() {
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

  # with install off (Frostline already on a self-hosted runner) there is no release to name
  if [[ ${FL_INSTALL:-true} == true ]]; then
    # the action's own ref names the release when version is unset. github.action_ref can be empty in a composite action;
    # the runner still checks the action out at _actions/OWNER/REPO/REF, so that folder's name is the ref. Releases are
    # tagged alpha-X.Y.Z or alpha-X.Y.Z.W (vX.Y.Z also accepted)
    local ref=${FL_ACTION_REF:-}
    if [[ -z $ref && ${GITHUB_ACTION_PATH:-} == */_actions/*/*/* ]]; then
      ref=${GITHUB_ACTION_PATH##*/}
    fi
    if [[ -z ${FL_TAG:-} && $ref =~ ^(alpha-|v)?[0-9]+(\.[0-9]+){2,3}(-[A-Za-z0-9.-]+)?$ ]]; then
      FL_TAG=$ref
    fi
    [[ ${FL_TAG:-} =~ ^[a-zA-Z0-9][a-zA-Z0-9._+-]*$ ]] || fail "Set version to an exact release tag."
    echo "release: $FL_TAG"
    out tag "$FL_TAG"
  fi

  # A hosted runner ships with about 34 GB free and the install needs about 23 GB: drop SDKs this job does not use.
  # The installer also refuses a group- or world-writable /opt.
  if [[ ${FL_MAKE_ROOM:-false} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]]; then
    local t=$SECONDS
    sudo rm -rf /usr/share/dotnet /usr/share/swift /usr/lib/jvm /opt/hostedtoolcache /opt/az /usr/local/aws-cli \
      /usr/local/lib/android /usr/local/.ghcup /opt/ghc /usr/share/miniconda /usr/local/share/powershell \
      /usr/local/share/chromium /opt/microsoft /opt/google /usr/local/julia* /usr/share/kotlinc /usr/local/share/boost
    ! command -v docker > /dev/null || sudo docker system prune -af > /dev/null
    sudo chmod go-w /opt
    echo "made room in $((SECONDS - t)) s: $(df -h --output=avail / | tail -1 | tr -d ' ') free"
  fi
}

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
  t=$SECONDS
  # the kit that was checked, by its path: the installer would otherwise pick the newest kit it finds itself
  sudo bash "${installers[0]}" --kit "$PWD/${kits[0]}" "${args[@]}"
  echo "installed in $((SECONDS - t)) s"
  frostline --version
}

case $step in
  preflight) preflight ;;
  install) install ;;
  *) fail "usage: install.sh preflight|install" ;;
esac
