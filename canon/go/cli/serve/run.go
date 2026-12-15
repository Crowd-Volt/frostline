package serve

import (
	"context"
	"fmt"
	"io"
	"log/slog"
	"net"
	"os"
	"path/filepath"
	"time"

	"frostline/api/https"
	"frostline/cli/servebox"
)

// Dirs are the two private directories of a member's serve: its secrets and its records. The token store and the TLS key
// live in Config; the audit log and the upload journal live in State.
type Dirs struct {
	Config string
	State  string
}

// DefaultDirs places both under home: ~/.config/frostline/serve and ~/.local/state/frostline/serve (design §6).
func DefaultDirs(home string) Dirs {
	return Dirs{Config: filepath.Join(home, ".config", "frostline", "serve"), State: filepath.Join(home, ".local", "state", "frostline", "serve")}
}

// MCP is the state home of the member's MCP broker (frostline-mcp-broker.service): the sessions and Code Mode's files of a served
// `frostline mcp` live there, apart from serve's own audit and journal. The broker sets XDG_STATE_HOME to it.
func (d Dirs) MCP() string { return filepath.Join(d.State, "mcp") }

// tlsDir is where the TLS key pair lives, under Config.
func (d Dirs) tlsDir() string { return filepath.Join(d.Config, "tls") }

// Ensure creates the directories (and the TLS directory) private to this account when they are missing and refuses one that
// is not private. A parent that serve creates is made 0700 too; an existing parent is the account's own business.
func (d Dirs) Ensure() error {
	for _, dir := range []string{d.Config, d.tlsDir(), d.State, d.MCP()} {
		if err := os.MkdirAll(dir, 0o700); err != nil {
			return fmt.Errorf("serve: %w", err)
		}
		if err := privateDir(dir); err != nil {
			return err
		}
	}
	return nil
}

// Identity creates the directories and the TLS identity the way a start would, and returns the identity's pin. It is what
// `team.add` runs AS the member (`frostline _serve-identity`, through the arbiter), so the invite can carry the pin before the
// serve has ever started, and the serve's first start finds exactly this identity.
func (d Dirs) Identity(ctx context.Context, now time.Time) (https.Pin, error) {
	if err := d.Ensure(); err != nil {
		return https.Pin{}, err
	}
	identity, err := https.LoadIdentity(ctx, d.tlsDir(), now)
	if err != nil {
		return https.Pin{}, fmt.Errorf("serve: %w", err)
	}
	return identity.Pin, nil
}

// Options are everything Run needs. Zero fields take the production default.
type Options struct {
	Log        *slog.Logger
	Now        func() time.Time
	Ready      func(addr net.Addr, pin https.Pin) // called once the listener is up (tests, the announce line)
	Tokens     TokenBackend                       // opens the member's token database (adapters/sqlite, wired by cmd)
	Dirs       Dirs
	CoreSocket string
	Kit        string // the kit that pins the client builds
	Runtime    string // the account's runtime directory, where its brokers' sockets are (RuntimeDir when empty)
	Listen     servebox.Listen
	Limits     https.Limits
}

// Discard is a log that drops everything, for tests and for callers that want none.
func Discard() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }
