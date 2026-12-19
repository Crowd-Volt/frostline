//go:build !linux

package coderun

import (
	"context"
	"fmt"
)

// Runner is `frostline run` where no run can start: Code Mode runs on the Frostline machine.
type Runner struct{}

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
	_, _ = fmt.Fprintln(c.Stderr, "x frostline run runs on the Frostline machine\n  Next:  frostline --context NAME run FILE")
	return 2
}
