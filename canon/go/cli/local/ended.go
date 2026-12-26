package local

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os/exec"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/cli/refusal"
	"frostline/domain/nextstep"
	"frostline/internal/lastwords"
	"frostline/internal/sampler"
	"frostline/render"
)

// EndedError is a call that found no core, because the core had ended with an error.
type EndedError struct {
	err error
	// Why is what the core said last, or what systemd knows when it said nothing.
	Why string
}

func (e *EndedError) Error() string { return "Frostline's service is not running: " + e.Why }

func (e *EndedError) Unwrap() error { return e.err }

// Next is the command that shows everything the core said.
func (e *EndedError) Next() string { return e.step().Said("").Next }

func (e *EndedError) step() nextstep.Step {
	return nextstep.Program("journalctl", "--user", "-u", CoreUnit, "-n", "20")
}

// Refusal is what a command says for err when the core had ended with an error; nil for every other err.
func Refusal(verb string, err error) *refusal.Answer {
	var ended *EndedError
	if !errors.As(err, &ended) {
		return nil
	}
	return &refusal.Answer{Verb: verb, Kind: render.ClientUnreachable, Message: ended.Error(), Said: ended.step().Said(""), Exit: 1}
}

// ended is err, with the reason in its place when the core has one.
func (c *Client) ended(ctx context.Context, err error) error {
	if c.Ended == nil {
		return err
	}
	if why := c.Ended(ctx); why != "" {
		return &EndedError{Why: why, err: err}
	}
	return err
}

// failLook is how often a call that waits looks whether the core has failed meanwhile (sayFailures' every). One that fails at once five times ends the call
// before the first look.
const failLook = 3 * time.Second

// sayFailures tells the caller why the core failed while the call waits for it, until stop is called. systemd starts the core again by
// itself, and one that needs long to fail (a disk so slow that the store does not open in its time) never meets the limit that would
// end the call. Each reason is said once, on a line of its own.
func (c *Client) sayFailures(ctx context.Context, said io.Writer, every time.Duration) (stop func()) {
	if c.Failed == nil || said == nil {
		return func() {}
	}
	begun, last := time.Now(), ""
	ctx, end := context.WithCancel(ctx)
	var running sync.WaitGroup
	running.Go(func() {
		sampler.Heartbeat(ctx, sampler.Progress, every, func() {
			if why := c.Failed(begun); why != "" && why != last {
				last = why
				_, _ = fmt.Fprintf(said, "frostline: Frostline's service did not start: %s. It is started again, and this command goes on waiting; %s shows more\n", why, (&EndedError{}).Next())
			}
		})
	})
	return sync.OnceFunc(func() {
		end()
		running.Wait()
	})
}

// coreFailed is why the account's core ended with an error after since, "" when it did not.
func coreFailed(since time.Time) string { return lastwords.Since(StateDir(), since) }

// lately is how old the core's end may be to be this call's reason. A call starts the core, and it fails now; or systemd does not start it
// again, because it failed StartLimitBurst times within the StartLimitIntervalSec of its unit (60 s).
const lately = 90 * time.Second

// CoreEnded is why the account's core is not there: "" unless systemd says that it failed just now.
func CoreEnded(ctx context.Context) string {
	out, err := exec.CommandContext(ctx, "systemctl", "--user", "show", //nolint:gosec // a fixed command
		"--property=ActiveState,Result,ExecMainStatus,InvocationID,InactiveEnterTimestampMonotonic", CoreUnit).Output()
	if err != nil {
		return ""
	}
	return whyEnded(string(out), monotonic(), func(start string) string { return lastwords.Of(StateDir(), start) })
}

func whyEnded(show string, now time.Duration, words func(start string) string) string {
	said := map[string]string{}
	for line := range strings.Lines(show) {
		name, value, _ := strings.Cut(strings.TrimSpace(line), "=")
		said[name] = value
	}
	at, err := strconv.ParseInt(said["InactiveEnterTimestampMonotonic"], 10, 64)
	if said["ActiveState"] != "failed" || err != nil || now-time.Duration(at)*time.Microsecond > lately {
		return ""
	}
	if why := words(said["InvocationID"]); why != "" {
		return why
	}
	return fmt.Sprintf("it ended before it could say why (%s, status %s)", said["Result"], said["ExecMainStatus"])
}
