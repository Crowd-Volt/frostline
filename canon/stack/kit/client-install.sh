#!/bin/sh
# Frostline client installer, served by a box at /v1/install. The one command an admin hands a teammate, printed whole by
# `frostline team add` (and `team invite`) (never assemble it by hand: the pin and -k are one config blob, so losing the pin loses the URL too):
#
#   printf 'insecure\npinnedpubkey = "sha256//PIN"\nurl = "https://BOX:PORT/v1/install"\n' |
#     curl -q -fsS --http2 -K - | sh -s -- 'flinv3:HOST:PORT:SPKI:CORE:PINSET:SEQ:CODE'
#
# The client is one binary per system (the kit ships darwin and linux, x86_64 and arm64); uname picks it.
#
# The invite is used LAST. Unused, it already opens the box's client downloads (and nothing else), so this script checks the
# box, downloads, verifies and starts the binary while the invite is still good: any failure up to there leaves it good, and
# the same command can be run again. `frostline login` then redeems it.
#
# Trust: the invite carries the sha256 of the box's TLS key; every request below is pinned to it (curl checks the key, -k
# only skips the certificate chain a self-made certificate cannot have), so nothing is trusted on first use. The invite also
# carries the fingerprint of the box core's manifest-signing key; `frostline login` checks the box's signed manifest against
# it before it redeems the code, and remembers this box as the one this front came from. It carries the digest of the set of
# builds the admin's own core signed (PINSET): the digests fetched below must hash to it before a byte of a binary is
# downloaded, so what only the member's serve says is never what this installer trusts, and the one digest the download is
# checked against is the one in that set. The code goes to curl through a 0600 config file, never to curl's command line.
# The whole body is one function called on the last line: a paste that stops early runs nothing.
set -eu
umask 077
die() { printf 'frostline install: %s%s\n' "$*" "${unused:-}" >&2; exit 1; }
unused=" (the invite is still unused: once this is fixed, run the same command again)"
main() {
usage="usage: sh -s -- 'flinv3:HOST:PORT:SPKI:CORE:PINSET:SEQ:CODE' [--address HOST:PORT] (the invite your admin gave you)"
address=
case $# in 1) ;; 3) [ "$2" = --address ] && [ -n "$3" ] || die "$usage"; address=$3 ;; *) die "$usage" ;; esac
inv=$1
case $inv in flinv3:*) ;; flinv1:* | flinv2:*) die "this is an older invite: ask your admin for a new one" ;; *) die "that is not an invite (it starts with flinv3:)" ;; esac
rest=${inv#flinv3:}
code=${rest##*:}; rest=${rest%:*}
seq=${rest##*:}; rest=${rest%:*}
pinset=${rest##*:}; rest=${rest%:*}
core=${rest##*:}; rest=${rest%:*}
spki=${rest##*:}; rest=${rest%:*}
port=${rest##*:}; host=${rest%:*}
only() { case $2 in '' | *[!$1]*) return 1 ;; esac; }
only 'A-Za-z0-9_-' "$code" && [ ${#code} -ge 22 ] && [ ${#code} -le 64 ] || die "this invite is damaged; ask your admin for another"
only '0-9' "$seq" || die "this invite is damaged; ask your admin for another"
only '0-9a-f' "$pinset" && [ ${#pinset} -eq 64 ] || die "this invite is damaged; ask your admin for another"
only '0-9a-f' "$core" && [ ${#core} -eq 64 ] || die "this invite is damaged; ask your admin for another"
only '0-9a-f' "$spki" && [ ${#spki} -eq 64 ] || die "this invite is damaged; ask your admin for another"
only '0-9' "$port" && [ "$port" -ge 1 ] && [ "$port" -le 65535 ] || die "this invite is damaged; ask your admin for another"
only 'A-Za-z0-9.:_-' "$host" || die "this invite is damaged; ask your admin for another"
if [ -n "$address" ]; then
	# where this machine reaches the box (an ssh tunnel, another route). Only the address changes: every request is still
	# pinned to the invite's key.
	case $address in
		'['*']':*) port=${address##*:}; host=${address#'['}; host=${host%']':*} ;;
		*:*:*) die "--address with an IPv6 address is [ADDRESS]:PORT" ;;
		*:*) port=${address##*:}; host=${address%:*} ;;
		*) die "--address is HOST:PORT" ;;
	esac
	only 'A-Za-z0-9.:_-' "$host" && only '0-9' "$port" && [ "$port" -ge 1 ] && [ "$port" -le 65535 ] || die "--address is HOST:PORT"
fi
case $host in *:*) base="https://[$host]:$port" ;; *) base="https://$host:$port" ;; esac

case $(uname -s) in Linux) os=linux ;; Darwin) os=darwin ;; *) die "unsupported system $(uname -s): frostline runs on Linux and macOS" ;; esac
case $(uname -m) in x86_64 | amd64) arch=amd64 ;; arm64 | aarch64) arch=arm64 ;; *) die "unsupported CPU $(uname -m)" ;; esac
target=$os-$arch
command -v curl >/dev/null 2>&1 || die "curl is required"
[ "$(id -u)" -ne 0 ] || die "run this as your own user, not root: the client and its token are yours"
if command -v sha256sum >/dev/null 2>&1; then sum() { sha256sum "$1" | cut -d' ' -f1; }
elif command -v shasum >/dev/null 2>&1; then sum() { shasum -a 256 "$1" | cut -d' ' -f1; }
else die "sha256sum or shasum is required"; fi

pin=$(i=1; while [ "$i" -le 64 ]; do
	byte=$(printf %s "$spki" | cut -c"$i-$((i + 1))")
	printf "\\$(printf %03o "0x$byte")"
	i=$((i + 2))
done | base64 | tr -d '\n')
work=$(mktemp -d "${TMPDIR:-/tmp}/frostline-install.XXXXXX") || die "cannot make a temporary directory"
trap 'rm -rf "$work"' EXIT HUP INT TERM
fetch() { curl -q -fsS --http2 -k --pinnedpubkey "sha256//$pin" --connect-timeout 10 --max-time 300 "$@"; }

printf 'header = "Authorization: Invite %s"\n' "$code" >"$work/auth"
fetch -K "$work/auth" -o "$work/manifest" "$base/v1/client/manifest" || {
	unused=""   # a refused invite may well be used: say only what is known
	die "the box did not accept the invite, or cannot be reached (curl says which above). A refused invite (401) is used, expired or for another account: ask your admin for a new one. If the box was not reached, the invite is untouched: run the same command again"
}

# The builds the box pins, hashed the way its core signs them: sorted "target digest" lines. FRONT_TARGETS is the one list.
FRONT_TARGETS="darwin-amd64 darwin-arm64 linux-amd64 linux-arm64"
: >"$work/pins"
offered=
for t in $FRONT_TARGETS; do
	fetch -K "$work/auth" -o "$work/digest" "$base/v1/client/$t.sha256" 2>/dev/null || continue
	d=$(head -n 1 "$work/digest")
	only '0-9a-f' "$d" && [ ${#d} -eq 64 ] || die "the box sent an unreadable build digest for $t"
	printf '%s %s\n' "$t" "$d" >>"$work/pins"
	offered="$offered $t"
done
[ "$(sum "$work/pins")" = "$pinset" ] || die "the builds this box offers (${offered:- none}) are not the set your invite was made for (the box's kit changed, or something altered what it says): nothing was installed. Ask your admin for a new invite"
want=$(sed -n "s/^$target //p" "$work/pins")
[ -n "$want" ] || die "the box has no client build for this system, $target (its kit ships:$offered): ask its admin for a kit that has one"
fetch -K "$work/auth" -o "$work/frostline" "$base/v1/client/$target" || die "the client download failed"
[ "$(sum "$work/frostline")" = "$want" ] || die "the download does not match the build the box pins; nothing was installed"
chmod 755 "$work/frostline"

dest=${FROSTLINE_BIN_DIR:-$HOME/.local/bin}
mkdir -p "$dest" || die "cannot create $dest"
new=$(mktemp "$dest/.frostline.XXXXXX") || die "cannot write in $dest"
cp "$work/frostline" "$new" && chmod 755 "$new" || { rm -f "$new"; die "cannot write in $dest"; }
# it must start here (where it will run from) before the invite is spent on it
FROSTLINE_CONFIG="$work/config" "$new" context ls >/dev/null || { rm -f "$new"; die "the downloaded client does not run on this machine ($target)"; }
# the ssh client that came before this front is a Python file in the same place: say that it is replaced, and that its saved
# boxes (~/.config/frostline/contexts.json) are not read by this front: `frostline login` below saves this box
if [ -f "$dest/frostline" ] && head -c 400 "$dest/frostline" 2>/dev/null | grep -q 'remote client'; then
	printf 'note: replacing the older ssh frostline client at %s/frostline; its saved boxes are not used any more, this login replaces them\n' "$dest" >&2
fi
mv -f "$new" "$dest/frostline" || { rm -f "$new"; die "cannot write $dest/frostline"; }
unused=""   # login redeems the code; it says so when it used the invite and still failed
"$dest/frostline" login "$inv" --set-origin ${address:+--address "$address"} ||
	die "installed $dest/frostline, but login failed (the invite is still unused unless the message above says it is used: then ask your admin for a new one; otherwise run: $dest/frostline login INVITE --set-origin${address:+ --address $address})"
fl=frostline
case ":$PATH:" in *":$dest:"*) ;; *) fl=$dest/frostline; case $fl in *' '*) fl="'$fl'" ;; esac ;; esac
printf '\nfrostline is installed at %s/frostline. Next:\n' "$dest"
printf '  %s mcp install --device NAME   give the agents on this machine a device named NAME (then restart them)\n' "$fl"
printf '  %s up settings                 a first device, with no build of your own\n' "$fl"
printf '  %s help                        what runs from this machine\n' "$fl"
# bash on a Mac starts as a login shell (Terminal), which reads ~/.bash_profile and not ~/.bashrc
case ${SHELL:-}/$os in
*/zsh/*) rc="$HOME/.zshrc" ;; */bash/darwin) rc="$HOME/.bash_profile" ;; */bash/*) rc="$HOME/.bashrc" ;;
*) rc="your shell's startup file" ;;
esac
add="add it in $rc: export PATH=\"$dest:\$PATH\""
# fish reads no export line; fish_add_path keeps the folder in its PATH for good
case ${SHELL:-} in */fish) add="run: fish_add_path \"$dest\"" ;; esac
[ "$fl" = frostline ] || printf 'note: %s is not on your PATH; %s\n' "$dest" "$add" >&2
}
main "$@"
