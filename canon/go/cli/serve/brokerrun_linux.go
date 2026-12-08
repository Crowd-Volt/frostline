//go:build linux

package serve

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/signal"
	"os/user"
	"slices"
	"strings"
	"syscall"

	"frostline/api/local"
)

// RunMCPBroker is the hidden front command `_mcp-broker` that the member's frostline-mcp-broker.service (a user unit) runs. It serves
// the socket systemd passes (%t/frostline/mcp.sock, the member's, 0600; only the member's own serve unit is let in) and starts one
// program for each session: this front, as `frostline mcp`. protect makes the process non-dumpable (adapters/workspace.ProtectProcess):
// serve is this member's uid, and on a box with ptrace_scope 0 it could otherwise open /proc/PID/mem of the broker and run code in
// it. Its result is the process's exit code.
func RunMCPBroker(ctx context.Context, errs io.Writer, kit string, protect func() error) int {
	account, err := user.Current()
	if err != nil || os.Getuid() == 0 {
		_, _ = fmt.Fprintln(errs, "frostline: the MCP broker runs as the account that serves")
		return 2
	}
	listener, stored, err := local.SystemdListener()
	if err != nil {
		_, _ = fmt.Fprintln(errs, "frostline: the MCP broker is started by its socket unit:", err)
		return 2
	}
	local.CloseStored(stored) // a broker unit stores no descriptors: none is kept
	front, err := os.Executable()
	if err != nil {
		_, _ = fmt.Fprintln(errs, "frostline: the MCP broker cannot find its front:", err)
		return 2
	}
	if err = protect(); err != nil {
		_, _ = fmt.Fprintln(errs, "frostline: the MCP broker could not make itself non-dumpable:", err)
		return 2
	}
	// The sessions' state lives under one directory of the member's own state, a folder for each token. It exists once serve has
	// started (Dirs.Ensure) or `_serve-identity` ran; a broker started first makes it itself, private.
	state := DefaultDirs(account.HomeDir).MCP()
	if err = os.MkdirAll(state, 0o700); err != nil {
		_, _ = fmt.Fprintln(errs, "frostline: the MCP broker cannot make its state folder:", err)
		return 2
	}
	// Code Mode puts its worker in a systemd user scope: this unit runs in that same user manager, so it is reachable (and lingering,
	// which the arbiter turns on, keeps it so). The user manager sets the runtime directory; name it anyway for a unit started by hand.
	env := slices.DeleteFunc(os.Environ(), func(e string) bool {
		return strings.HasPrefix(e, "XDG_RUNTIME_DIR=") || strings.HasPrefix(e, "FROSTLINE_HOME=")
	})
	env = append(env, "XDG_RUNTIME_DIR="+RuntimeDir(), "FROSTLINE_HOME="+kit)
	broker := &MCPBroker{Log: slog.New(slog.NewTextHandler(errs, nil)), Front: front, Dir: state, State: state, Env: env, Cgroup: MemberCgroup(os.Getuid())}
	return runBroker(ctx, errs, func(stop context.Context) error { return broker.Serve(stop, listener) })
}

// RunForwardBroker is the hidden front command `_forward-broker` that the member's frostline-forward-broker.service (a user unit)
// runs. It serves the socket systemd passes (%t/frostline/forward.sock, the member's, 0600; only the member's own serve unit is let
// in) and starts one program for each forward: this account's own `forward agent`, with words it checks itself. No sudo and no root
// helper: the agent asks the root arbiter for its lease as the member. protect is as for RunMCPBroker.
func RunForwardBroker(ctx context.Context, errs io.Writer, kit string, protect func() error) int {
	if os.Getuid() == 0 {
		_, _ = fmt.Fprintln(errs, "frostline: the forward broker runs as the account that serves")
		return 2
	}
	listener, stored, err := local.SystemdListener()
	if err != nil {
		_, _ = fmt.Fprintln(errs, "frostline: the forward broker is started by its socket unit:", err)
		return 2
	}
	local.CloseStored(stored) // a broker unit stores no descriptors: none is kept
	if err = protect(); err != nil {
		_, _ = fmt.Fprintln(errs, "frostline: the forward broker could not make itself non-dumpable:", err)
		return 2
	}
	broker := &Broker{Log: slog.New(slog.NewTextHandler(errs, nil)), Kit: kit, Cgroup: MemberCgroup(os.Getuid()), Env: os.Environ()}
	return runBroker(ctx, errs, func(stop context.Context) error { return broker.Serve(stop, listener) })
}

// runBroker serves until SIGINT or SIGTERM.
func runBroker(ctx context.Context, errs io.Writer, serve func(context.Context) error) int {
	stop, cancel := signal.NotifyContext(ctx, syscall.SIGINT, syscall.SIGTERM)
	defer cancel()
	if err := serve(stop); err != nil && !errors.Is(err, context.Canceled) {
		_, _ = fmt.Fprintln(errs, "frostline:", err)
		return 1
	}
	return 0
}
