package team

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"fmt"
	"net/netip"
	"os/user"
	"strconv"
	"time"

	"frostline/api/https"
	"frostline/cli/serve"
	"frostline/internal/sampler"
)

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

// Owner is what `frostline _connect` (connect.go) takes from the front and from this machine. A zero Units, Mint, Identity or Answers
// takes the production one.
type Owner struct {
	Units interface {
		Enabled(ctx context.Context, unit string) bool
		Start(ctx context.Context, units ...string) error
		Restart(ctx context.Context, unit string) error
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
