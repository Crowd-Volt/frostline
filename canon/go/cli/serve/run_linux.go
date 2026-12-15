//go:build linux

package serve

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/schema"
)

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
	tokens := NewTokens(opts.Dirs.Config, now, opts.Tokens)
	defer func() { _ = tokens.Close() }()
	runtime := orDefaultString(opts.Runtime, RuntimeDir())
	forward := &ForwardPipe{Log: opts.Log, Audit: audit, Socket: ForwardSocket(runtime)}
	defer forward.Wait()
	// Serve execs nothing: a laptop's `frostline mcp` runs in this member's MCP broker (frostline-mcp-broker.service).
	mcp := &MCPPipe{Log: opts.Log, Audit: audit, Socket: MCPSocket(runtime)}
	defer mcp.Wait()
	server, err := https.NewServer(frontConfig(&https.Config{Pipes: map[wire.VerbName]https.Pipe{"_forward-agent": forward, "mcp": mcp},
		Auth: tokens, Enroller: NewEnroller(opts.CoreSocket, tokens, now), Policy: policy, Blobs: NewBlobs(opts.CoreSocket),
		Core: Core{Socket: opts.CoreSocket}, Builds: builds, ClientKit: kit, Pin: identity.Pin, Log: opts.Log, Audit: audit,
		Journal: journal, Limits: opts.Limits}))
	if err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	if warning := opts.Listen.Warning(); warning != "" { // before the listen: the terminal in the foreground, the journal under the unit
		opts.Log.Warn(warning)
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

// frontConfig completes the configuration Run serves with: what the front asks the kernel about a peer (loopbackOwn).
func frontConfig(c *https.Config) *https.Config {
	c.LoopbackOwn = loopbackOwn
	return c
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
