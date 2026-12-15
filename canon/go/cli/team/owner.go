package team

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"net/netip"
	"os/user"
	"strconv"
	"strings"
	"time"

	"frostline/api/https"
	"frostline/api/invitecode"
	"frostline/api/wire"
	"frostline/cli/arbiter"
	"frostline/cli/remote"
	"frostline/cli/serve"
	"frostline/cli/servebox"
	"frostline/internal/sampler"
	"frostline/render"
)

// OwnerUsage is the one line of the owner's forms.
const OwnerUsage = "frostline serve invite [--host HOST] | frostline serve invite --revoke ID"

// The units of an account's own serve (the installer writes them; `team add` switches on the same three for a member). The
// core socket is the one the installer enables for the account Frostline was installed for.
const (
	serveUnit    = "frostline-serve.service"
	forwardUnit  = "frostline-forward-broker.socket"
	mcpUnit      = "frostline-mcp-broker.socket"
	coreSocket   = "frostline-core.socket"
	serveJournal = "journalctl --user -u frostline-serve -n 30"
	// serveWait bounds the wait for the account's serve to answer on its address: a first start makes the stores and listens.
	serveWait  = 15 * time.Second
	serveProbe = 200 * time.Millisecond
)

// Owner is what `frostline serve invite` takes from the front and from this machine. A zero Units, Mint, Identity or Answers
// takes the production one.
type Owner struct {
	Units interface {
		Enabled(ctx context.Context, unit string) bool
		Start(ctx context.Context, units ...string) error
	}
	// Mint asks the account's own core `_enroll ACTION VALUE` and returns its JSON answer.
	Mint func(ctx context.Context, action, value string) (json.RawMessage, error)
	// Identity makes (or reads) the serve's TLS identity and returns its pin.
	Identity func(ctx context.Context) (https.Pin, error)
	// Answers waits until the serve holding the key with pin answers on addr.
	Answers func(ctx context.Context, addr netip.AddrPort, pin https.Pin) error
	Socket  string // the account's core socket
	Home    string
}

// TeamEnroll is the owner's side of Asker.TeamEnroll: the account's own core, no arbiter in between.
func (o *Owner) TeamEnroll(ctx context.Context, _, action, value string) (json.RawMessage, error) {
	return o.Mint(ctx, action, value)
}

// ownerCall is one parsed `frostline serve invite ...`.
type ownerCall struct {
	host   string
	revoke string
}

func parseOwner(args []string) (ownerCall, string) {
	var c ownerCall
	for i := 0; i < len(args); i++ {
		key, value, inline := strings.Cut(args[i], "=")
		var target *string
		switch key {
		case "--host":
			target = &c.host
		case "--revoke":
			target = &c.revoke
		default:
			return c, fmt.Sprintf("unexpected %q: %s", clipWord(args[i]), OwnerUsage)
		}
		if !inline && i+1 < len(args) {
			i++
			value = args[i]
		}
		if value == "" || *target != "" {
			return c, key + " takes one value"
		}
		*target = value
	}
	switch {
	case c.revoke != "" && c.host != "":
		return c, "--revoke takes no --host"
	case c.revoke != "" && !idShape.MatchString(c.revoke):
		return c, "--revoke takes the id an invite was printed with"
	}
	return c, ""
}

// runOwner is `frostline serve invite`: the owner of a one-person box makes an invite for their own laptop, the same invite a
// team member gets (the core's one-time code, the serve's key pin), so the laptop logs in with the same `frostline login`.
// It switches the account's serve and brokers on first. Only a direct shell of the account may: an invite becomes a 30-day
// token that drives devices and opens forwards. Everything that can refuse is asked before a code is minted. "Direct shell"
// is the declared origin, as for every such change: it keeps agents, extensions and gated callers out, and is no boundary
// against a program of the same account that clears its environment (the account is that boundary).
func runOwner(ctx context.Context, env *Env, args []string, jsonMode bool) int {
	fail := env.Fail
	if env.Origin != wire.OriginCLI { // stricter than team: an extension child mints nothing either
		return fail(render.ClientPermission, "an invite requires a direct shell as your Unix account", OwnerUsage, 2)
	}
	if env.Euid == 0 {
		return fail(render.ClientPermission, "serve runs as your own account, not as root", "run frostline serve invite from your own account, without sudo", 2)
	}
	call, problem := parseOwner(args)
	if problem != "" {
		return fail(render.ClientUsage, problem, OwnerUsage, 2)
	}
	account, err := env.accountName()
	if err != nil {
		return fail(render.ClientPermission, "cannot name this account: "+err.Error(), OwnerUsage, 1)
	}
	switch _, err = servebox.ReadTeam(env.Admin.TeamPath(), env.Admin.Owner); {
	case err == nil:
		return fail(render.ClientPermission, "this is a team box: an administrator makes the invites", "sudo frostline team invite "+account+"   (an admin, on the box)", 2)
	case !errors.Is(err, fs.ErrNotExist):
		return fail(render.ClientPermission, err.Error(), "ask an administrator to look at "+env.Admin.TeamPath(), 1)
	}
	owner := env.owner()
	if call.revoke != "" {
		return revokeOwn(ctx, env, owner, call.revoke, jsonMode)
	}
	return inviteOwn(ctx, env, owner, account, call.host, jsonMode)
}

func revokeOwn(ctx context.Context, env *Env, owner *Owner, id string, jsonMode bool) int {
	raw, err := owner.Mint(ctx, arbiter.EnrollRevoke, id)
	if err != nil {
		return env.Fail(render.ClientPermission, err.Error(), "frostline doctor", 1)
	}
	if jsonMode {
		_, _ = fmt.Fprintf(env.Out, "%s\n", raw)
		return 0
	}
	_, _ = fmt.Fprintf(env.Out, "invite %s withdrawn if it was still unused (a laptop that already used one: frostline token ls, frostline token revoke NAME)\n", id)
	return 0
}

func inviteOwn(ctx context.Context, env *Env, owner *Owner, account, host string, jsonMode bool) int {
	fail := env.Fail
	_, spec, err := env.Admin.ForAccount(env.Euid, "")
	if err != nil {
		return fail(render.ClientPermission, err.Error(), "frostline doctor", 1)
	}
	listen, err := servebox.ResolveListen(servebox.ListenInput{Interfaces: env.Interfaces, Spec: spec})
	if err != nil {
		return fail(render.ClientPermission, "find the address this box's serve listens on: "+err.Error(), "frostline doctor", 1)
	}
	if host == "" {
		if listen.Addr.Addr().IsLoopback() {
			return fail(render.ClientUsage, "this box has no tailnet address, so its serve listens on loopback only; pass --host: the address the laptop will use (127.0.0.1 through an ssh tunnel)",
				"frostline serve invite --host 127.0.0.1", 2)
		}
		host = listen.Addr.Addr().String()
	}
	inv := remote.Invite{Host: host, Port: int(listen.Addr.Port()), Code: strings.Repeat("A", invitecode.Len), Core: strings.Repeat("0", 64), PinSet: strings.Repeat("0", 64), Seq: 1}
	if _, err = remote.ParseInvite(inv.String()); err != nil {
		return fail(render.ClientUsage, fmt.Sprintf("--host %q cannot be used in an invite: a name or address only", clipWord(host)), OwnerUsage, 2)
	}
	if !owner.Units.Enabled(ctx, coreSocket) {
		return fail(render.ClientPermission, "this account has no Frostline of its own: the box was installed for another account",
			"run frostline serve invite as the account Frostline was installed for", 2)
	}
	pin, err := owner.Identity(ctx) // before the serve first starts, so the serve finds this identity and no other
	if err != nil {
		return fail(render.ClientPermission, err.Error(), OwnerUsage, 1)
	}
	if err = owner.Units.Start(ctx, serveUnit, forwardUnit, mcpUnit); err != nil {
		return fail(render.ClientPermission, "could not switch on your serve: "+err.Error(), serveJournal, 1)
	}
	if err = owner.Answers(ctx, listen.Addr, pin); err != nil {
		message := fmt.Sprintf("your serve does not answer on %s: %v", listen.Addr, err)
		if errors.Is(err, https.ErrPin) {
			message = fmt.Sprintf("another program holds %s (it does not show your serve's key), so no invite was made", listen.Addr)
		}
		return fail(render.ClientPermission, message, serveJournal, 1)
	}
	got, err := mintedInvite(ctx, owner, account)
	if err != nil {
		return fail(render.ClientPermission, err.Error(), "frostline doctor", 1)
	}
	inv.Code, inv.Core, inv.PinSet, inv.Seq, inv.Pin = got.Code, got.Core, got.PinSet, got.Seq, pin
	out := teamOutcome{Name: account, Port: inv.Port, Serve: arbiter.ServeActive, Invite: inv.String(), ID: got.ID, Expires: got.Expires, Install: inv.InstallLine(),
		Code: invitecode.Display(inv.Code)}
	if jsonMode {
		_ = json.NewEncoder(env.Out).Encode(out)
		return 0
	}
	_, _ = fmt.Fprintf(env.Out, "serve on port %d (switched on; it stays on)\n", out.Port)
	if a, perr := netip.ParseAddr(host); perr == nil && a.IsLoopback() {
		_, _ = fmt.Fprintf(env.Out, "keep a tunnel running on the laptop:  ssh -N -L %d:%s %s@BOX\n", out.Port, listen.Addr, account)
	}
	_, _ = fmt.Fprintf(env.Out, "on your laptop (one use, valid 24 h, shown only now; withdraw with: frostline serve invite --revoke %s):\n  %s\n  %s\n",
		out.ID, out.Install, PinWarning)
	return 0
}

func (e *Env) accountName() (string, error) {
	if e.Admin.Account != nil {
		return e.Admin.Account(e.Euid)
	}
	u, err := user.LookupId(strconv.Itoa(e.Euid))
	if err != nil {
		return "", fmt.Errorf("find this account's name: %w", err)
	}
	return u.Username, nil
}

// owner is env.Owner with this machine's own parts where it names none.
func (e *Env) owner() *Owner {
	o := Owner{}
	if e.Owner != nil {
		o = *e.Owner
	}
	if o.Units == nil {
		o.Units = userUnits{}
	}
	if o.Mint == nil {
		o.Mint = coreEnroll(o.Socket)
	}
	if o.Identity == nil {
		o.Identity = func(ctx context.Context) (https.Pin, error) {
			if o.Home == "" {
				return https.Pin{}, errors.New("cannot find this account's home directory")
			}
			return serve.DefaultDirs(o.Home).Identity(ctx, time.Now()) //nolint:wrapcheck // serve's own message names the path
		}
	}
	if o.Answers == nil {
		o.Answers = answers
	}
	return &o
}

// answers waits for a TLS server that shows the key with pin on addr. Another key there is an error at once.
func answers(ctx context.Context, addr netip.AddrPort, pin https.Pin) error {
	ctx, cancel := context.WithTimeout(ctx, serveWait)
	defer cancel()
	dialer := tls.Dialer{Config: https.ClientTLS(pin)}
	var last error
	err := sampler.Until(ctx, sampler.Retry, serveProbe, func(ctx context.Context) (bool, error) {
		conn, derr := dialer.DialContext(ctx, "tcp", addr.String())
		switch {
		case errors.Is(derr, https.ErrPin):
			return false, derr
		case derr != nil:
			last = derr
			return false, nil //nolint:nilerr // not up yet: look again until the wait ends
		}
		_ = conn.Close()
		return true, nil
	})
	if err != nil && !errors.Is(err, https.ErrPin) && last != nil {
		return fmt.Errorf("nothing answered in %s: %w", serveWait, last)
	}
	if err != nil {
		return fmt.Errorf("probe %s: %w", addr, err)
	}
	return nil
}
