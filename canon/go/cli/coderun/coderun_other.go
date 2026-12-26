//go:build !linux

package coderun

import (
	"context"
	"fmt"
	"strings"

	"frostline/domain/nextstep"
	"frostline/internal/metrolog"
)

// Runner is `frostline run` where no run can start: Code Mode runs on the Frostline machine.
type Runner struct {
	Console  func(ctx context.Context, device string) metrolog.Source    // no run asks it
	Printed  func(ctx context.Context, device string) []metrolog.Own     // nor this
	Places   func(ctx context.Context, device string, log []byte) []byte // nor this
	Projects *Projects                                                   // nor this
}

// NewRunner is a runner that refuses every run here.
func NewRunner(string, string, Front, []string, int, bool) *Runner { return &Runner{} }

// Warm has nothing to start; it returns Close.
func (r *Runner) Warm(context.Context) (closer func()) { return r.Close }

// Close has nothing to stop.
func (*Runner) Close() {}

// Shell is Run for `frostline run` from a shell.
func (r *Runner) Shell(ctx context.Context, c *Call, _ string) int { return r.Run(ctx, c) }

// Run refuses: a run starts on the Frostline machine, through a context.
func (*Runner) Run(_ context.Context, c *Call) int {
	next := nextstep.Frostline("context", "ls").Hint("the list has the machines you can use: run this again with --context and the name of one")
	_, _ = fmt.Fprintln(c.Stderr, "x frostline run runs on the Frostline machine\n"+strings.Join(next.Said("").Lines(), "\n"))
	return 2
}
