#!/usr/bin/env bash
# Install Frostline with one line, on an arm64 Ubuntu 24.04 box:
#
#   curl -fsSL https://raw.githubusercontent.com/crowd-volt/frostline/main/get.sh | bash
#
# It downloads the newest release (the installer and the kit, about 250 MB) into ~/frostline, checks SHA256SUMS against
# the release key below and each file against its own SHA256SUMS line, and runs the checked installer with sudo. The
# installer then downloads Apple's iOS 26.5 simulator runtime (about 8.5 GB) from Apple and checks every file. Options
# after `bash -s --` go to the installer, e.g. `| bash -s -- --team`; `--allow-downgrade` (get.sh's own) installs a release
# older than the installed one. A kit carries this script for `frostline update`, which runs that copy with one of two more options
# of its own and installs by itself: `--look` says which release would come and downloads nothing of it, `--fetch` downloads and
# checks its kit. Settings, all optional:
#   FROSTLINE_VERSION=TAG        a release tag instead of the newest release
#   FROSTLINE_RELEASE_URL=URL    an https:// (or file://) folder that holds a release's files (a mirror), instead of GitHub
#   FROSTLINE_DIR=DIR            where the files are kept (default ~/frostline, yours only); a second run reuses them
# The whole script is one function, called on its last line: a download cut short runs nothing.
set -euo pipefail

# The release key, as in canon/ci/release-key.pub (canon/ci/tests/test_get_sh.py keeps the two equal and checks that
# nothing else is trusted): SHA256SUMS.sig must verify with it before anything of the release is used.
RELEASE_KEY='-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEEB3iV3ikmrI+OYKMxCvX6Q5Pr2IU
omtwwazmZ8tI7tD9YyBwhVpmT89KgvUX/GgPhX51cDunrJcOFXmzKfD7Eg==
-----END PUBLIC KEY-----'
readonly RELEASE_KEY
readonly REPO=crowd-volt/frostline
# release file names, as release.py writes them (no `+`, no `/`, no space)
readonly NAME='[A-Za-z0-9._-]+'

main() {
  local bold='' plain=''
  if [ -t 1 ]; then bold=$'\033[1m'; plain=$'\033[0m'; fi
  say() { printf '%s==>%s %s\n' "$bold" "$plain" "$*"; }
  die() { printf 'frostline get.sh: %s\n' "$*" >&2; exit 1; }

  local allow_downgrade=0 only='' arg pass=()
  for arg in "$@"; do
    case $arg in
      --allow-downgrade) allow_downgrade=1 ;;
      --look | --fetch) only=$arg ;;
      *) pass+=("$arg") ;;
    esac
  done
  if [ -n "$only" ]; then   # the answer alone goes out: `release ...`, `kit ...`, or `no` and the reason
    exec 3>&1 1>&2
    die() { printf 'no %s\n' "$*" >&3; exit 1; }
  fi

  [ "$(uname -s)" = Linux ] && [ "$(uname -m)" = aarch64 ] ||
    die "Frostline runs on arm64 (aarch64) Linux, and this is $(uname -s) $(uname -m). Use an arm64 VM: see docs/install.md"
  local tool
  for tool in curl sha256sum openssl sudo; do command -v "$tool" > /dev/null || die "needs $tool: sudo apt-get install -y $tool"; done
  [ "$(id -u)" != 0 ] || die "run this as the account that will use Frostline, not as root: it asks for sudo itself"

  local from=${FROSTLINE_RELEASE_URL:-} version=${FROSTLINE_VERSION:-}
  if [ -z "$from" ]; then
    if [ -z "$version" ]; then
      # the whole answer is read: a grep that stops at its first match closes the pipe, and curl calls that a failed write
      version=$(curl -fsSL --connect-timeout 30 --max-time 60 --proto '=https' --proto-redir '=https' --tlsv1.2 \
        "https://api.github.com/repos/$REPO/releases?per_page=5" | grep -o '"tag_name": *"[^"]*"' | sed -n '1s/.*"\([^"]*\)"$/\1/p') || true
      [ -n "$version" ] || die "could not find a release of $REPO (set FROSTLINE_VERSION to a tag)"
    fi
    [[ $version =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || die "FROSTLINE_VERSION is not a release tag: $version"
    from=https://github.com/$REPO/releases/download/$version
  fi
  from=${from%/}
  # https only (also on a redirect); file:// for a folder on this machine. One that stands still for a minute ends (curl's 28)
  local get=(curl -fL --connect-timeout 30 --speed-limit 1 --speed-time 60 --proto '=https' --proto-redir '=https' --tlsv1.2)
  case $from in
    https://*) ;;
    file://*) get=(curl -fL --proto '=file') ;;
    *) die "FROSTLINE_RELEASE_URL must start with https:// or file://: $from" ;;
  esac

  # load FILE OUT OPTIONS...: one file of the release
  load() {
    local rc=0 name=$1 out=$2
    shift 2
    "${get[@]}" "$@" -o "$out" "$from/$name" || rc=$?
    [ "$rc" != 28 ] || die "could not download $from/$name: nothing came for a minute. Check the network, then run this again"
    return "$rc"
  }

  # the folder keeps the downloads for a second run; it must be this account's own, since root runs what is checked in it
  local dir=${FROSTLINE_DIR:-$HOME/frostline}
  [ -e "$dir" ] || mkdir -m 0755 -p -- "$dir"
  cd -P -- "$dir"   # from here the folder is the one checked below, whatever its path is renamed to
  dir=$(pwd -P)
  local owner mode group up=$dir
  while [ "$up" != / ]; do   # no parent where another account could swap the folder
    up=$(dirname -- "$up")
    mode=$(stat -c '%a' -- "$up")
    (( (8#$mode & 8#1002) != 8#0002 )) || die "anyone can write to $up, which holds $dir: use a folder of your own (FROSTLINE_DIR)"
  done
  read -r owner mode group < <(stat -c '%u %a %G' -- .)
  [ "$owner" = "$(id -u)" ] || die "$dir belongs to another account: use a folder of your own (FROSTLINE_DIR)"
  (( (8#$mode & 8#002) == 0 )) || die "anyone can write to $dir: chmod o-w $dir, or use another folder (FROSTLINE_DIR)"
  if (( (8#$mode & 8#020) != 0 )); then   # a group-writable folder is fine only in a group of one: this account's own
    [ "$group" = "$(id -un)" ] && [ -z "$(getent group "$group" | cut -d: -f4)" ] ||
      die "group $group can write to $dir: chmod g-w $dir, or use another folder (FROSTLINE_DIR)"
  fi

  # what is checked is a private copy: the release's SHA256SUMS, its signature and the installer root runs
  local tmp
  tmp=$(mktemp -d -p /tmp)   # sticky /tmp, whatever TMPDIR says
  chmod 0700 "$tmp"
  trap "rm -rf -- '$tmp'" EXIT   # expanded now: the trap runs after main, when tmp is out of scope
  [ -n "$only" ] || say "Release: ${version:-$from}"
  load SHA256SUMS "$tmp/SHA256SUMS" -sS || die "could not download $from/SHA256SUMS"
  load SHA256SUMS.sig "$tmp/SHA256SUMS.sig" -sS ||
    die "could not download $from/SHA256SUMS.sig: releases before the release key have none"
  printf '%s\n' "$RELEASE_KEY" > "$tmp/release-key.pub"
  openssl dgst -sha256 -verify "$tmp/release-key.pub" -signature "$tmp/SHA256SUMS.sig" "$tmp/SHA256SUMS" > /dev/null 2>&1 ||
    die "SHA256SUMS is not signed by the Frostline release key: nothing was installed"

  # from here on SHA256SUMS is the release's own
  local installer kit sample
  installer=$(grep -m1 -oE "  install-$NAME\.sh\$" "$tmp/SHA256SUMS" | tr -d ' ') || true
  kit=$(grep -m1 -oE "  frostline-kit-$NAME\.tar\$" "$tmp/SHA256SUMS" | tr -d ' ') || true
  [ -n "$installer" ] && [ -n "$kit" ] || die "$from/SHA256SUMS names no installer and kit"
  # our sample app (no Apple file in it), when the release has one: unpacked to DIR/frostline-sample-paritylab
  sample=$(grep -m1 -oE "  frostline-sample-paritylab-$NAME\.tar\.gz\$" "$tmp/SHA256SUMS" | tr -d ' ') || true

  # the release's version is in its signed installer name (install-canon4.38.41.sh: 4.38.41); an older one than the
  # installed kit needs --allow-downgrade
  local new old
  new=$(sed -E 's/^install-[A-Za-z-]*//; s/\.sh$//' <<< "$installer")
  [[ $new =~ ^[0-9]+(\.[0-9]+){2,3}$ ]] || die "$installer names no release version (N.N.N): nothing was installed"
  if [ "$only" = --look ]; then   # one line for frostline_update.py: the version, the release's tag, the kit's bytes (0: not said)
    local bytes
    bytes=$("${get[@]}" -sS -I "$from/$kit" | tr -d '\r' | awk 'tolower($1) == "content-length:" { n = $2 } END { print n + 0 }') || bytes=0
    printf 'release %s %s %s\n' "$new" "${version:--}" "$bytes" >&3
    return
  fi
  old=$(FROSTLINE_OUTPUT=json timeout 30 frostline version 2> /dev/null < /dev/null |
    grep -m1 -oE '"version": *"[0-9][0-9.]*"' | grep -oE '[0-9][0-9.]*') || true
  if [ -z "$old" ] && [ -z "$only" ] && command -v frostline > /dev/null; then
    say "warning: could not read the installed Frostline's version, so this does not check for a downgrade"
  fi
  if [ -n "$old" ] && [ "$new" != "$old" ] && [ "$(printf '%s\n%s\n' "$new" "$old" | sort -V | head -1)" = "$new" ] &&
    [ "$allow_downgrade" = 0 ]; then
    [ -z "$only" ] || die "the installed Frostline ($old) is newer than the newest release ($new)"
    die "this release ($new) is older than the installed one ($old); to install it anyway, pass --allow-downgrade"
  fi

  # sums FILE: the one SHA256SUMS line for FILE, by exact name; none or two refuse
  sums() {
    local lines
    lines=$(awk -v f="$1" '$2 == f' "$tmp/SHA256SUMS")
    [ -n "$lines" ] && [ "$(wc -l <<< "$lines")" = 1 ] || die "SHA256SUMS has $(grep -c . <<< "$lines") lines for $1, not one"
    printf '%s\n' "$lines"
  }
  # matches PATH NAME: PATH's hash is NAME's line, exactly
  matches() { [ "$(sha256sum -- "$1" | cut -d' ' -f1)  $2" = "$(sums "$2")" ]; }

  # said before the first large download, once: a person without a build found out after 9 GB
  if ! command -v frostline > /dev/null; then
    say "Your own app: an Expo project may need no build (Expo Go). Any other app needs its arm64 iOS simulator build, which"
    say "Xcode makes, on a Mac or a macOS CI runner. Without one, Settings and our sample app still run."
    say "How to: https://github.com/$REPO/blob/main/docs/getting-started.md#4-your-app"
  fi

  # the folder holds this release's files only
  local stale
  for stale in install-*.sh frostline-kit-*.tar frostline-sample-paritylab-*.tar.gz; do
    [ ! -e "$stale" ] || [ "$stale" = "$installer" ] || [ "$stale" = "$kit" ] || [ "$stale" = "$sample" ] || rm -f -- "$stale"
  done
  local file files=("$installer" "$kit" $sample)
  [ "$only" != --fetch ] || files=("$kit")   # the installer is in the kit too, and `frostline update` runs that one
  for file in "${files[@]}"; do
    sums "$file" > /dev/null
    if [ -f "$file" ] && [ ! -L "$file" ] && matches "$file" "$file"; then
      say "$file: already here"
      continue
    fi
    say "Downloading $file"
    rm -f -- "$file.part"
    load "$file" "$file.part" --progress-bar || die "could not download $from/$file"
    mv -f -- "$file.part" "$file"
    matches "$file" "$file" || die "$file does not match SHA256SUMS: nothing was installed"
  done
  if [ "$only" = --fetch ]; then
    say "Checked against SHA256SUMS and its signature"
    printf 'kit %s %s\n' "$(sums "$kit" | cut -d' ' -f1)" "$PWD/$kit" >&3
    return
  fi
  # root runs the private copy, checked again there; the installer checks the kit against its own pin
  cp -- "$installer" "$tmp/$installer"
  matches "$tmp/$installer" "$installer" || die "$installer changed after its check: nothing was installed"
  say "Checked against SHA256SUMS and its signature"

  say "Installing (asks for sudo). Next it downloads Apple's iOS runtime, about 8.5 GB: 4 to 12 minutes, by disk and network"
  sudo bash "$tmp/$installer" --kit "$PWD/$kit" --yes --keep-prev ${pass[@]+"${pass[@]}"} < /dev/null
  # a copy already unpacked (and perhaps edited) is kept
  if [ -n "$sample" ] && [ ! -e frostline-sample-paritylab ]; then
    matches "$sample" "$sample" || die "$sample changed after its check"
    tar xzf "$sample" || die "could not unpack $sample"
  fi
  local sample_line=
  [ ! -d frostline-sample-paritylab ] || sample_line="Our sample app:                           frostline up $dir/frostline-sample-paritylab/ParityLab.app"

  cat <<NEXT

Frostline is installed. Try it:

  frostline up settings                              # a device with the built-in Settings app
  frostline tap "General" --expect-visible "About"   # tap, and check that it worked
  frostline down --all                               # done

Your app (an arm64 iOS simulator build):  frostline up ./MyApp.app
${sample_line}
Your agent (Claude Code, Codex, Cursor):  frostline mcp install
Something wrong:                          frostline doctor
NEXT
}

{ main "$@"; }   # in braces: a download cut inside this line runs nothing
