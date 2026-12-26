package team

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/netip"
	"slices"
	"strings"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/remote"
	"frostline/cli/serve"
	"frostline/cli/servebox"
	"frostline/domain/nextstep"
	"frostline/render"
)

// ConnectUsage is the box's side of `frostline connect`, which the laptop's client runs over ssh.
const ConnectUsage = "frostline _connect where | grant | client TARGET"

// Connect is `frostline _connect ...` on the box, run over ssh by `frostline connect` on a laptop. ssh is the trust: it
// proved the box to the laptop and the account to the box, so a direct shell of the account answers.
//
//	where          switches the account's serve on and answers where it listens and its key pin
//	grant          the same, and a one-use invite the laptop redeems at once through ssh (the code never leaves the pipe)
//	client TARGET  the kit's client build for TARGET, raw, on stdout (the installer connect prints checks its digest)
//
// It refuses another origin than a direct shell, root, a team box (an administrator makes a member's invites), and an account
// Frostline was not installed for.
func Connect(ctx context.Context, env *Env, words []string) int {
	fail := env.Fail
	switch {
	case env.Origin != wire.OriginCLI:
		return fail(render.ClientPermission, "connect requires a direct shell as your Unix account (an ssh login with a plain key)", connectHelp(), 2)
	case env.Euid == 0:
		return fail(render.ClientPermission, "serve runs as your own account, not as root", nextstep.Words("ssh as your own account, not root"), 2)
	case len(words) == 2 && words[0] == "client":
		return connectClient(env, words[1])
	case len(words) != 1 || (words[0] != "where" && words[0] != "grant"):
		return fail(render.ClientUsage, "unexpected words", connectHelp(), 2)
	}
	account, err := env.accountName()
	if err != nil {
		return fail(render.ClientPermission, "cannot name this account: "+err.Error(), connectHelp(), 1)
	}
	if problem, next, code := teamBox(env, account); problem != "" {
		return fail(render.ClientPermission, problem, next, code)
	}
	owner := env.owner()
	listen, pin, code := serveUp(ctx, env, owner)
	if code != 0 {
		return code
	}
	answer := remote.ConnectAnswer{Addr: listen.String(), Pin: pin.String()}
	if words[0] == "grant" {
		got, merr := mintedInvite(ctx, owner, account)
		if merr != nil {
			return fail(render.ClientPermission, merr.Error(), nextstep.Frostline("doctor"), 1)
		}
		inv := remote.Invite{Host: listen.Addr().String(), Port: int(listen.Port()), Pin: pin, Code: got.Code, Core: got.Core, PinSet: got.PinSet, Seq: got.Seq}
		if back, perr := remote.ParseInvite(inv.String()); perr != nil || back != inv {
			return fail(render.ClientPermission, "the core answered an invite that cannot be written", nextstep.Frostline("doctor"), 1)
		}
		answer.Invite = inv.String()
	}
	line, err := json.Marshal(answer)
	if err != nil {
		return fail(render.ClientPermission, err.Error(), nextstep.Frostline("doctor"), 1)
	}
	_, _ = fmt.Fprintf(env.Out, "%s%s\n", remote.ConnectMarker, line)
	return 0
}

// teamBox is the refusal for a team box, or "".
func teamBox(env *Env, account string) (problem string, next nextstep.Step, code int) {
	switch _, err := servebox.ReadTeam(env.Admin.TeamPath(), env.Admin.Owner); {
	case err == nil:
		return "this is a team box: an administrator makes the invites", nextstep.Words("ask an administrator of the box for an invite for " + account), 2
	case !errors.Is(err, fs.ErrNotExist):
		return err.Error(), nextstep.Words("ask an administrator to look at " + env.Admin.TeamPath()), 1
	}
	return "", nextstep.Step{}, 0
}

// connectHelp is the next step of a call of the box's side that its laptop did not make: a person types connect.
func connectHelp() nextstep.Step { return nextstep.Help("connect") }

func readJournal() nextstep.Step {
	return nextstep.Program("journalctl", "--user", "-u", "frostline-serve", "-n", "30")
}

// serveUp switches the account's serve and brokers on, and returns where it answers with its key. A serve that does not answer
// where its settings say (it was started before they changed: an install over it, #3318) is restarted once.
func serveUp(ctx context.Context, env *Env, owner *Owner) (netip.AddrPort, https.Pin, int) {
	fail := env.Fail
	_, spec, err := env.Admin.ForAccount(env.Euid, "")
	if err != nil {
		return netip.AddrPort{}, https.Pin{}, fail(render.ClientPermission, err.Error(), nextstep.Frostline("doctor"), 1)
	}
	listen, err := servebox.ResolveListen(servebox.ListenInput{Interfaces: env.Interfaces, Spec: spec})
	if err != nil {
		return netip.AddrPort{}, https.Pin{}, fail(render.ClientPermission, "find the address this box's serve listens on: "+err.Error(), nextstep.Frostline("doctor"), 1)
	}
	addr := listen.Addr
	if addr.Addr().IsUnspecified() { // every address: the box's own loopback reaches it
		loop := netip.IPv6Loopback()
		if addr.Addr().Is4() {
			loop = netip.AddrFrom4([4]byte{127, 0, 0, 1})
		}
		addr = netip.AddrPortFrom(loop, addr.Port())
	}
	if !owner.Units.Enabled(ctx, coreSocket) {
		return addr, https.Pin{}, fail(render.ClientPermission, "this account has no Frostline of its own: the box was installed for another account",
			nextstep.Words("ssh to the box as the account Frostline was installed for"), 2)
	}
	pin, err := owner.Identity(ctx) // before the serve first starts, so the serve finds this identity and no other
	if err != nil {
		return addr, pin, fail(render.ClientPermission, err.Error(), nextstep.Frostline("doctor"), 1)
	}
	if err = owner.Units.Start(ctx, serveUnit, forwardUnit, mcpUnit); err != nil {
		return addr, pin, fail(render.ClientPermission, "could not switch on your serve: "+err.Error(), readJournal(), 1)
	}
	err = owner.Answers(ctx, addr, pin)
	if err != nil && !errors.Is(err, https.ErrPin) {
		if rerr := owner.Units.Restart(ctx, serveUnit); rerr == nil {
			err = owner.Answers(ctx, addr, pin)
		}
	}
	if err != nil {
		message := fmt.Sprintf("your serve does not answer on %s: %v", addr, err)
		if errors.Is(err, https.ErrPin) {
			message = fmt.Sprintf("another program holds %s (it does not show your serve's key)", addr)
		}
		return addr, pin, fail(render.ClientPermission, message, readJournal(), 1)
	}
	return addr, pin, 0
}

// connectClient writes the kit's client build for target. Only a target the kit pins is opened.
func connectClient(env *Env, target string) int {
	fail := env.Fail
	builds, err := serve.LoadBuilds(env.Kit)
	if err != nil {
		return fail(render.ClientPermission, err.Error(), nextstep.Frostline("doctor"), 1)
	}
	if _, ok := builds[https.Target(target)]; !ok {
		return fail(render.ClientUsage, fmt.Sprintf("this box's kit has no client build for %q", clipWord(target)), connectHelp(), 2)
	}
	kit, err := serve.LoadKit(env.Kit)
	if err != nil {
		return fail(render.ClientPermission, err.Error(), nextstep.Frostline("doctor"), 1)
	}
	f, err := kit.Open(https.Target(target))
	if err != nil {
		return fail(render.ClientPermission, err.Error(), nextstep.Frostline("doctor"), 1)
	}
	defer func() { _ = f.Close() }()
	if _, err = io.Copy(env.Out, f); err != nil {
		return 1 // the laptop went away: nothing to tell it
	}
	return 0
}

// installerTargets are the systems the installer knows by uname; a kit's builds are a subset.
var installerTargets = []string{"darwin-amd64", "darwin-arm64", "linux-amd64", "linux-arm64"}

// ConnectScript writes the installer `ssh BOX frostline connect BOX | sh` runs on a laptop: it fetches this kit's client for
// the laptop's system over ssh, checks its sha256 against the digest written here, puts it at ~/.local/bin/frostline and runs
// `frostline connect` there with the same words. Nothing secret is in it. Every word written into it passed
// remote.ParseSSH (and the names nameRE) and is single-quoted: none holds a quote, a space or a shell character.
func ConnectScript(env *Env, args []string) int {
	fail := env.Fail
	link, rest, err := remote.ParseSSH(args)
	if err != nil {
		return fail(render.ClientUsage, err.Error(), nextstep.Help("connect"), 2)
	}
	for i := 0; i+1 < len(rest); i += 2 {
		if !remote.ValidName(rest[i+1]) {
			return fail(render.ClientUsage, rest[i]+" takes letters, digits and . _ -", nextstep.Help("connect"), 2)
		}
	}
	builds, err := serve.LoadBuilds(env.Kit)
	if err != nil {
		return fail(render.ClientPermission, err.Error(), nextstep.Frostline("doctor"), 1)
	}
	kit, err := serve.LoadKit(env.Kit)
	if err != nil {
		return fail(render.ClientPermission, err.Error(), nextstep.Frostline("doctor"), 1)
	}
	var table strings.Builder
	for _, t := range installerTargets {
		d, ok := builds[https.Target(t)]
		if !ok {
			continue
		}
		size, serr := buildSize(kit, https.Target(t))
		if serr != nil {
			return fail(render.ClientPermission, serr.Error(), nextstep.Frostline("doctor"), 1)
		}
		fmt.Fprintf(&table, "%s %s %d\n", t, d, size)
	}
	words := append(link.Words(), rest...)
	quoted := make([]string, 0, len(words))
	for _, w := range words {
		q, ok := shellQuote(w)
		if !ok {
			return fail(render.ClientUsage, "a word cannot be written into the installer", nextstep.Help("connect"), 2)
		}
		quoted = append(quoted, q)
	}
	opts := make([]string, 0, 6)
	for i, w := range link.Words() {
		if i == len(link.Words())-1 {
			break // the destination
		}
		q, _ := shellQuote(w)
		opts = append(opts, q)
	}
	dest, _ := shellQuote(link.Dest)
	script := strings.NewReplacer("@CONNECT_WORDS@", strings.Join(quoted, " "), "@SSH_OPTIONS@", strings.Join(opts, " "), "@DEST@", dest,
		"@BUILDS@", strings.TrimSuffix(table.String(), "\n"), "@REMOTE@", remote.RemoteFrostline).Replace(connectScript)
	_, _ = io.WriteString(env.Out, script)
	return 0
}

func buildSize(kit *serve.Kit, t https.Target) (int64, error) {
	f, err := kit.Open(t)
	if err != nil {
		return 0, fmt.Errorf("the kit's client build for %s: %w", t, err)
	}
	defer func() { _ = f.Close() }()
	n, err := f.Seek(0, io.SeekEnd)
	if err != nil {
		return 0, fmt.Errorf("the kit's client build for %s: %w", t, err)
	}
	return n, nil
}

// shellQuote single-quotes a word that holds no quote and no control character.
func shellQuote(w string) (string, bool) {
	if w == "" || strings.ContainsAny(w, "'\\\n\r\x00") || slices.ContainsFunc([]rune(w), func(r rune) bool { return r < ' ' || r == 0x7f }) {
		return "", false
	}
	return "'" + w + "'", true
}

// connectScript is the installer. Like the kit's own (client-install.sh) it is one brace group closed on its last line, run
// by one call on that line: sh reads all of it before it runs any of it, so a download cut short runs nothing. main's stdin
// is /dev/null, not the pipe: ssh asks for a passphrase or a new host key on the terminal (/dev/tty), as it always does. A
// box whose shell prints text on stdout as it starts puts that text before this script; sh runs those lines first (most are
// "not found"), and nothing of theirs can reach a line of this one. The client is taken from the end of what ssh brought
// (tail -c SIZE), so such text never reaches the binary, whose digest is checked either way.
const connectScript = `#!/bin/sh
# Frostline connect: what ` + "`frostline connect`" + ` on a box prints for the line a laptop runs:
#   ssh BOX frostline connect BOX | sh
# It fetches the box's client for this machine over ssh (the ssh login is the trust: no code, no key pin to paste), checks its
# sha256, puts it at ~/.local/bin/frostline and runs ` + "`frostline connect`" + ` with the same words, which logs in through ssh.
{
set -eu
umask 077
die() { printf 'frostline connect: %s\n' "$*" >&2; exit 1; }
main() {
builds='@BUILDS@'
case $(uname -s) in Linux) os=linux ;; Darwin) os=darwin ;; *) die "unsupported system $(uname -s): frostline runs on Linux and macOS" ;; esac
case $(uname -m) in x86_64 | amd64) arch=amd64 ;; arm64 | aarch64) arch=arm64 ;; *) die "unsupported CPU $(uname -m)" ;; esac
# a shell under Rosetta says x86_64 on an Apple silicon Mac: install the native build
if [ "$os-$arch" = darwin-amd64 ] && [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = 1 ]; then arch=arm64; fi
target=$os-$arch
[ "$(id -u)" -ne 0 ] || die "run this as your own user, not root: the client and its login are yours"
command -v ssh >/dev/null 2>&1 || die "ssh is required"
if command -v sha256sum >/dev/null 2>&1; then sum() { sha256sum "$1" | cut -d' ' -f1; }
elif command -v shasum >/dev/null 2>&1; then sum() { shasum -a 256 "$1" | cut -d' ' -f1; }
else die "sha256sum or shasum is required"; fi
line=$(printf '%s\n' "$builds" | grep "^$target " || true)
[ -n "$line" ] || die "the box has no client build for this system, $target"
want=$(printf '%s\n' "$line" | cut -d' ' -f2)
size=$(printf '%s\n' "$line" | cut -d' ' -f3)
work=$(mktemp -d "${TMPDIR:-/tmp}/frostline-connect.XXXXXX") || die "cannot make a temporary directory"
trap 'rm -rf "$work"' EXIT HUP INT TERM
printf 'frostline connect: fetching the client for %s from the box over ssh\n' "$target" >&2
ssh -C -T -o RemoteCommand=none -o RequestTTY=no -o LogLevel=ERROR @SSH_OPTIONS@ -- @DEST@ @REMOTE@ _connect client "$target" >"$work/raw" ||
	die "the download over ssh failed (ssh says why above)"
tail -c "$size" "$work/raw" >"$work/frostline"
[ "$(sum "$work/frostline")" = "$want" ] || die "the download does not match the build the box pins; nothing was installed"
chmod 755 "$work/frostline"
dir=${FROSTLINE_BIN_DIR:-$HOME/.local/bin}
mkdir -p "$dir" || die "cannot create $dir"
new=$(mktemp "$dir/.frostline.XXXXXX") || die "cannot write in $dir"
cp "$work/frostline" "$new" && chmod 755 "$new" || { rm -f "$new"; die "cannot write in $dir"; }
FROSTLINE_CONFIG="$work/config" "$new" context ls >/dev/null || { rm -f "$new"; die "the downloaded client does not run on this machine ($target)"; }
mv -f "$new" "$dir/frostline" || { rm -f "$new"; die "cannot write $dir/frostline"; }
fl=frostline
case ":$PATH:" in *":$dir:"*) ;; *) fl=$dir/frostline ;; esac
FROSTLINE_CONNECT_INSTALLER=1 FROSTLINE_SHOWN_AS="$fl" "$dir/frostline" connect @CONNECT_WORDS@ || exit 1
[ "$fl" = frostline ] && exit 0
case ${SHELL:-}/$os in
*/zsh/*) rc="$HOME/.zshrc" ;; */bash/darwin) rc="$HOME/.bash_profile" ;; */bash/*) rc="$HOME/.bashrc" ;;
*) rc="your shell's startup file" ;;
esac
add="add this line to $rc: export PATH=\"$dir:\$PATH\""
case ${SHELL:-} in */fish) add="run: fish_add_path \"$dir\"" ;; esac
printf 'note: %s is not on your PATH; %s\n' "$dir" "$add" >&2
}
main </dev/null
exit
}
`
