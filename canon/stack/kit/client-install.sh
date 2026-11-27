#!/bin/sh
# Frostline client installer, served by a box at /v1/install. The one command an admin hands a teammate, printed whole by
# `frostline team add` (and `team invite`) (never assemble it by hand: the pin and -k are one config blob, so losing the pin loses the URL too):
#
#   printf 'insecure\npinnedpubkey = "sha256//PIN"\nurl = "https://BOX:PORT/v1/install"\n' |
#     curl -q -fsS --http2 -K - | sh -s -- 'flinv2:HOST:PORT:SPKI:CORE:PINSET:CODE'
#
# Trust: the invite carries the sha256 of the box's TLS key; every request below is pinned to it (curl checks the key, -k
# only skips the certificate chain a self-made certificate cannot have), so nothing is trusted on first use. The invite also
# carries the fingerprint of the box core's manifest-signing key; `frostline login` checks the box's signed manifest against
# it and remembers this box as the one this front came from. It carries the digest of the set of builds the admin's own core
# signed (PINSET): the digests fetched below must hash to it before a byte of a binary is downloaded, so what only the
# member's serve says is never what this installer trusts. The invite code is redeemed for a token first, because the box
# shows its client builds only to a token. The binary is installed only if its sha256 is the one the box's kit pins; it is
# then started once by `frostline login`, which the box refuses unless this is the build its kit pins. The token is written
# to a 0600 file and to curl through a config file, never to a command line.
# The whole body is one function called on the last line: a paste that stops early runs nothing.
set -eu
umask 077
die() { printf 'frostline install: %s%s\n' "$*" "${unused:-}" >&2; exit 1; }
unused=" (this invite has not been used: delete this command from your shell history, or ask your admin for a new one)"
main() {
[ $# -eq 1 ] || die "usage: sh -s -- 'flinv2:HOST:PORT:SPKI:CORE:PINSET:CODE' (the invite your admin gave you)"
inv=$1
case $inv in flinv2:*) ;; flinv1:*) die "this is an older invite (flinv1): ask your admin for a new one" ;; *) die "that is not an invite (it starts with flinv2:)" ;; esac
rest=${inv#flinv2:}
code=${rest##*:}; rest=${rest%:*}
pinset=${rest##*:}; rest=${rest%:*}
core=${rest##*:}; rest=${rest%:*}
spki=${rest##*:}; rest=${rest%:*}
port=${rest##*:}; host=${rest%:*}
only() { case $2 in '' | *[!$1]*) return 1 ;; esac; }
only 'A-Za-z0-9_-' "$code" && [ ${#code} -ge 22 ] && [ ${#code} -le 64 ] || die "this invite is damaged; ask your admin for another"
only '0-9a-f' "$pinset" && [ ${#pinset} -eq 64 ] || die "this invite is damaged; ask your admin for another"
only '0-9a-f' "$core" && [ ${#core} -eq 64 ] || die "this invite is damaged; ask your admin for another"
only '0-9a-f' "$spki" && [ ${#spki} -eq 64 ] || die "this invite is damaged; ask your admin for another"
only '0-9' "$port" && [ "$port" -ge 1 ] && [ "$port" -le 65535 ] || die "this invite is damaged; ask your admin for another"
only 'A-Za-z0-9.:_-' "$host" || die "this invite is damaged; ask your admin for another"
case $host in *:*) base="https://[$host]:$port" ;; *) base="https://$host:$port" ;; esac

case $(uname -s) in Linux) os=linux ;; Darwin) os=darwin ;; *) die "unsupported system $(uname -s): frostline runs on Linux and macOS" ;; esac
case $(uname -m) in x86_64 | amd64) arch=amd64 ;; arm64 | aarch64) arch=arm64 ;; *) die "unsupported CPU $(uname -m)" ;; esac
target=$os-$arch
command -v curl >/dev/null 2>&1 || die "curl is required"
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

printf '{"code":"%s"}' "$code" >"$work/body"
fetch -X POST -H 'Content-Type: application/json' --data-binary "@$work/body" -o "$work/enroll.json" "$base/v2/enroll" ||
	die "the box did not accept the invite (it may be used, expired or for another account; ask your admin for a new one)"
token=$(sed -n 's/.*"token":"\([A-Za-z0-9_.~-]*\)".*/\1/p' "$work/enroll.json" | head -n 1)
[ -n "$token" ] || die "the box's answer had no token"
unused=""   # the code is spent from here on
printf '%s\n' "$token" >"$work/token"
printf 'header = "Authorization: Bearer %s"\n' "$token" >"$work/auth"

# The builds the box pins, hashed the way its core signs them: sorted "target digest" lines. FRONT_TARGETS is the one list.
FRONT_TARGETS="darwin-amd64 darwin-arm64 linux-amd64 linux-arm64"
: >"$work/pins"
for t in $FRONT_TARGETS; do
	d=$(fetch -K "$work/auth" "$base/v1/client/$t.sha256" 2>/dev/null | head -n 1) || continue
	only '0-9a-f' "$d" && [ ${#d} -eq 64 ] || continue
	printf '%s %s\n' "$t" "$d" >>"$work/pins"
done
[ "$(sum "$work/pins")" = "$pinset" ] || die "the builds this box offers are not the set your invite was made for (the box's kit changed, or something altered what it says): nothing was installed. Ask your admin for a new invite"
want=$(fetch -K "$work/auth" "$base/v1/client/$target.sha256" | head -n 1) || die "the box has no client build for $target"
only '0-9a-f' "$want" && [ ${#want} -eq 64 ] || die "the box sent an unreadable build digest"
fetch -K "$work/auth" -o "$work/frostline" "$base/v1/client/$target" || die "the client download failed"
[ "$(sum "$work/frostline")" = "$want" ] || die "the download does not match the build the box pins; nothing was installed"
chmod 755 "$work/frostline"

dest=${FROSTLINE_BIN_DIR:-$HOME/.local/bin}
mkdir -p "$dest" || die "cannot create $dest"
new=$(mktemp "$dest/.frostline.XXXXXX") || die "cannot write in $dest"
cp "$work/frostline" "$new" && chmod 755 "$new" && mv -f "$new" "$dest/frostline" || { rm -f "$new"; die "cannot write $dest/frostline"; }
"$dest/frostline" login "$base" --pin "sha256//$pin" --core-key "$core" --set-origin --token-file "$work/token" || die "installed $dest/frostline, but login failed"
case ":$PATH:" in *":$dest:"*) ;; *) printf 'note: add %s to your PATH\n' "$dest" >&2 ;; esac
printf 'frostline is installed at %s/frostline and logged in to %s\n' "$dest" "$base"
}
main "$@"
