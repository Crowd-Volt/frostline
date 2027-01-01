#!/usr/bin/env bash
# The steps of the build action (action.yml beside this folder), one word each: check, sdk, setup, fetch, build. What they need comes in variables and not as words, because
# every account of a machine can read the words of a command, and a runner writes them into its log. The address of the SDK is never printed.
set -euo pipefail
BUILDKIT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PREFIX=$HOME/buildkit-tc                                            # action.yml names it too, in the list of what is kept
PLACE=${RUNNER_TEMP:?this script is for a runner of GitHub Actions}/frostline-build

fail() { echo "::error::$1" >&2; exit 1; }
out() { echo "$1=$2" >> "$GITHUB_OUTPUT"; }
took() { echo "| $1 | $2 s |" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"; }
command_words() {  # the words of FL_COMMAND, as a shell would read them, but nothing in them is carried out
  mapfile -d '' -t WORDS < <(python3 -I -c 'import os, shlex, sys; sys.stdout.write("".join(one + "\0" for one in shlex.split(os.environ["FL_COMMAND"])))')
  case ${WORDS[0]:-} in xcodebuild|build) ;; *) fail "command begins with xcodebuild or with build, the two words of flb that build an app; this one begins with '${WORDS[0]:-nothing}'";; esac
}

check() {
  [[ $(uname -s)-$(uname -m) == Linux-aarch64 ]] || fail "These tools run on Arm64 Linux. Use a runner such as ubuntu-24.04-arm."
  [[ ${FL_ACCEPT:-} == true ]] || fail "Apple's agreement for Xcode and its SDKs allows them on Apple computers only. Whether you use your copy on this runner is your own decision; when you have decided, write accept-sdk-notice: true."
  [[ -n ${FL_SDK:-} || -n ${FL_SDK_URL:-} ]] || fail "Give your own copy of Apple's simulator SDK: sdk names it on this runner, sdk-url in a private place of yours. Nothing here downloads it from anywhere else."
  [[ -z ${FL_SDK:-} || -z ${FL_SDK_URL:-} ]] || fail "Give sdk or sdk-url, not both."
  [[ -z ${FL_SDK_URL:-} || $FL_SDK_URL == https://* ]] || fail "sdk-url must begin with https://."
  [[ -z ${FL_SDK_URL:-} || ${FL_SDK_SHA256:-} =~ ^[0-9a-f]{64}$ ]] || fail "With sdk-url goes sdk-sha256, the sum of that file: sha256sum FILE prints it."
  [[ -z ${FL_COMMAND:-} ]] || command_words
  out tools "$( (bash "$BUILDKIT/toolchain/setup.sh" --keys; cat "$BUILDKIT/toolchain/versions.env") | sha256sum | cut -c1-24)"
  printf '| Step | Time |\n|---|---|\n' >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
}

sdk() {
  local from=${FL_SDK:-} at=$SECONDS found
  rm -rf -- "$PLACE/sdk"; mkdir -p "$PLACE/sdk"
  if [[ -n ${FL_SDK_URL:-} ]]; then
    from=$PLACE/sdk/packed
    # address and head go in by standard input, and what curl says about them is not shown
    { printf 'url = "%s"\n' "${FL_SDK_URL//\"/%22}"; [[ -z ${FL_SDK_HEADER:-} ]] || printf 'header = "%s"\n' "${FL_SDK_HEADER//\"/\\\"}"; } \
      | curl -q --config - --fail --silent --location --proto '=https' --retry 3 --output "$from" 2>/dev/null || fail "The SDK could not be fetched from sdk-url (curl's status ${PIPESTATUS[1]}; its address is not shown)."
    echo "$FL_SDK_SHA256  $from" | sha256sum --check --status || fail "The file at sdk-url has another sha256 than sdk-sha256 says."
  fi
  [[ -e $from ]] || fail "There is no $from on this runner."
  if [[ $from == *.xip ]]; then out sdk "$(realpath "$from")"; return; fi
  if [[ -f $from ]]; then
    mkdir "$PLACE/sdk/unpacked"
    if [[ $(head -c 2 "$from") == PK ]]; then unzip -q "$from" -d "$PLACE/sdk/unpacked"; else tar -xf "$from" -C "$PLACE/sdk/unpacked"; fi || fail "The packed SDK could not be unpacked. Pack the folder iPhoneSimulator.sdk with tar or zip."
    rm -f -- "$PLACE/sdk/packed"
    from=$PLACE/sdk/unpacked
  fi
  found=$(find "$from" -maxdepth 3 -name SDKSettings.json -print -quit)
  [[ -n $found ]] || fail "There is no iOS simulator SDK in it: the folder iPhoneSimulator.sdk has a file SDKSettings.json."
  out sdk "$(realpath "$(dirname "$found")")"
  took "Your copy of the SDK" $((SECONDS - at))
}

setup() {
  local at=$SECONDS way=--sdk
  [[ $FL_SDK != *.xip ]] || way=--from-xip
  bash "$BUILDKIT/toolchain/setup.sh" "$way" "$FL_SDK" --prefix "$PREFIX" --accept-sdk-notice --no-checks --jobs "$(($(nproc) < 16 ? $(nproc) : 16))"
  rm -rf -- "$PREFIX/.dl"
  # A script of the project that calls xcodebuild gets flb, which does what the line says or refuses it.
  mkdir -p "$PLACE/bin"
  printf '#!/bin/sh\nexec "%s/bin/flb" xcodebuild "$@"\n' "$PREFIX" > "$PLACE/bin/xcodebuild"; chmod 755 "$PLACE/bin/xcodebuild"
  printf '%s\n' "$PLACE/bin" "$PREFIX/bin" >> "$GITHUB_PATH"
  echo "::add-matcher::$BUILDKIT/ci/matcher.json"
  took "The tools" $((SECONDS - at))
}

fetch() {
  local at=$SECONDS
  command_words
  cd "$FL_FOLDER"
  case ${WORDS[0]} in
    xcodebuild) "$PREFIX/bin/flb" "${WORDS[@]}" -resolvePackageDependencies;;
    build) "$PREFIX/bin/flb" fetch "${WORDS[@]:1}";;
  esac
  took "Packages and pods" $((SECONDS - at))
}

closed() {  # closed COMMAND...: without a network but the machine's own address, which Metro and others need; as the same account, with the same environment
  sudo -n true 2>/dev/null || fail "The build is kept from the internet with sudo, which this runner does not allow. Write network: true to build without that."
  # shellcheck disable=SC2016
  FL_ME="$(id -u):$(id -g)" FL_PATH=$PATH FL_USER=$(id -un) sudo -n --preserve-env unshare --net -- bash -c \
    'ip link set lo up && exec setpriv --reuid="${FL_ME%:*}" --regid="${FL_ME#*:}" --init-groups env -u SUDO_USER -u SUDO_UID -u SUDO_GID -u SUDO_COMMAND HOME="$0" USER="$FL_USER" LOGNAME="$FL_USER" PATH="$FL_PATH" "$@"' "$HOME" "$@"
}

build() {
  local at=$SECONDS status=0 run=(closed) said=$PLACE/said app
  command_words
  [[ ${FL_NETWORK:-} != true ]] || run=(env)
  mkdir -p "$PLACE"
  cd "$FL_FOLDER"
  FL_ONE_BUILD=1 "${run[@]}" "$PREFIX/bin/flb" "${WORDS[@]}" 2>&1 | tee "$said" || status=$?
  took "The build" $((SECONDS - at))
  (( status == 0 )) || exit "$status"
  case ${WORDS[0]} in
    xcodebuild) app=$(sed -n 's/^flb: built in [0-9.]* s: //p' "$said" | tail -1);;
    build) app=$(tail -1 "$said");;
  esac
  [[ -z $app ]] || out app "$app"
  app=$(sed -n 's/^flb: test products: //p' "$said" | tail -1)
  [[ -z $app ]] || { out xctest-products "$(dirname "$app")"; out xctest-platform "$(realpath "$PREFIX/sdk/default/tests")"; }
}

case ${1:-} in check|sdk|setup|fetch|build) "$1";; *) echo "usage: action.sh check|sdk|setup|fetch|build" >&2; exit 2;; esac
