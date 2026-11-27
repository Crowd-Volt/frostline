package serve

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/user"
	"path/filepath"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/schema"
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

// tlsDir is where the TLS key pair lives, under Config.
func (d Dirs) tlsDir() string { return filepath.Join(d.Config, "tls") }

// Ensure creates the directories (and the TLS directory) private to this account when they are missing and refuses one that
// is not private. A parent that serve creates is made 0700 too; an existing parent is the account's own business.
func (d Dirs) Ensure() error {
	for _, dir := range []string{d.Config, d.tlsDir(), d.State} {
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
// `team add` runs AS the member (the helper drops to the member's uid first), so the invite can carry the pin before the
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
	Dirs       Dirs
	CoreSocket string
	Kit        string // the kit that pins the client builds
	Front      string // the front binary an MCP session runs; empty means this process's own binary (tests name a stand-in)
	Listen     Listen
	Limits     https.Limits
}

// Run serves the member's HTTPS front until ctx ends, then stops accepting, lets running requests finish for a few
// seconds and closes the rest. It returns nil after a clean stop. It never repairs a store: a directory or file that is not
// private to this account is an error that names it.
func Run(ctx context.Context, opts *Options) error {
	if opts == nil || opts.Log == nil {
		return errors.New("serve: Run needs options and a log")
	}
	now := opts.Now
	if now == nil {
		now = time.Now
	}
	if err := opts.Dirs.Ensure(); err != nil {
		return err
	}
	unlock, err := lockState(opts.Dirs.State)
	if err != nil {
		return err
	}
	defer unlock()
	builds, err := LoadBuilds(opts.Kit)
	if err != nil {
		return err
	}
	kit, err := LoadKit(opts.Kit)
	if err != nil {
		return err
	}
	kit.UseCore(opts.CoreSocket)
	cat, err := schema.Commands()
	if err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	policy, err := NewPolicy(&cat)
	if err != nil {
		return err
	}
	identity, err := https.LoadIdentity(ctx, opts.Dirs.tlsDir(), now())
	if err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	audit, err := OpenAudit(opts.Dirs.State, opts.Log)
	if err != nil {
		return err
	}
	defer func() { _ = audit.Close() }()
	journal, err := OpenJournal(opts.Dirs.State, opts.Log, now)
	if err != nil {
		return err
	}
	defer func() { _ = journal.Close() }()
	tokens := NewTokens(opts.Dirs.Config, now)
	account, err := user.Current()
	if err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	forward := &ForwardPipe{Log: opts.Log, Audit: audit, Member: account.Username}
	defer forward.Wait()
	// The front the unit may exec (ExecPaths names the kit's client directory): this very binary, so it is the same build this
	// serve runs, whatever the target (REVIEW-1712 N2). Serve execs only this front, for a token's MCP session.
	front := opts.Front
	if front == "" {
		if front, err = os.Executable(); err != nil {
			return fmt.Errorf("serve: find the front to run for MCP: %w", err)
		}
	}
	// The member's home is a tmpfs with only the two serve directories bound in, so the front's session folder
	// (XDG_STATE_HOME/frostline/sessions) lives under serve's own state directory (lab 5 replay: mkdir ~/.local/state/frostline
	// was refused).
	mcpState := filepath.Join(opts.Dirs.State, "mcp")
	if err = os.MkdirAll(mcpState, 0o700); err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	mcp := &MCPPipe{Log: opts.Log, Audit: audit, Env: append(os.Environ(), "XDG_STATE_HOME="+mcpState), Front: front}
	defer mcp.Wait()
	server, err := https.NewServer(&https.Config{Pipes: map[wire.VerbName]https.Pipe{"forward agent": forward, "mcp": mcp},
		Auth: tokens, Enroller: NewEnroller(opts.CoreSocket, tokens, now), Policy: policy, Blobs: NewBlobs(opts.CoreSocket),
		Core: Core{Socket: opts.CoreSocket}, Builds: builds, ClientKit: kit, Log: opts.Log, Audit: audit, Journal: journal, Limits: opts.Limits})
	if err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	var lc net.ListenConfig
	listener, err := lc.Listen(ctx, "tcp", opts.Listen.Addr.String())
	if err != nil {
		return fmt.Errorf("serve: listen on %s: %w", opts.Listen.Addr, err)
	}
	httpServer := server.HTTPServer(&identity)
	if opts.Ready != nil {
		opts.Ready(listener.Addr(), identity.Pin)
	}
	opts.Log.Info("frostline serve is listening", "addr", listener.Addr().String(), "spki", identity.Pin.String(), "builds", len(builds))
	return serveUntil(ctx, httpServer, server.Listener(listener), opts.Log, audit)
}

// stopGrace is how long a stopping serve lets running requests finish before it closes their connections.
const stopGrace = 10 * time.Second

func serveUntil(ctx context.Context, srv *http.Server, listener net.Listener, log *slog.Logger, audit *Audit) error {
	failed := make(chan error, 1)
	go func() { failed <- srv.ServeTLS(listener, "", "") }()
	select {
	case err := <-failed:
		return fmt.Errorf("serve: %w", err)
	case <-ctx.Done():
	}
	stop, cancel := context.WithTimeout(context.WithoutCancel(ctx), stopGrace)
	defer cancel()
	if err := srv.Shutdown(stop); err != nil {
		_ = srv.Close()
	}
	if err := <-failed; err != nil && !errors.Is(err, http.ErrServerClosed) {
		return fmt.Errorf("serve: %w", err)
	}
	if n := audit.Dropped(); n > 0 {
		log.Warn("audit lines were dropped", "count", n)
	}
	return nil
}

// Discard is a log that drops everything, for tests and for callers that want none.
func Discard() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }
