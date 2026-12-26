package local

import (
	"bytes"
	"context"
	"encoding/json"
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
	"frostline/domain/observe"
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

// coreSocket is the unit that starts the core for a call. systemd gives it up with a core that failed too often: then no call starts one,
// however long ago that was.
const coreSocket = "frostline-core.socket"

// CoreEnded is why the account's core is not there: "" unless systemd says that it failed just now, or failed and is not started again.
func CoreEnded(ctx context.Context) string {
	out, err := exec.CommandContext(ctx, "systemctl", "--user", "show", //nolint:gosec // a fixed command
		"--property=ActiveState,Result,ExecMainStatus,InvocationID,InactiveEnterTimestampMonotonic", CoreUnit, coreSocket).Output()
	if err != nil {
		return ""
	}
	return whyEnded(string(out), monotonic(), func(start string) string {
		if own := lastwords.Of(StateDir(), start); own != "" || start == "" {
			return own
		}
		log, err := exec.CommandContext(ctx, "journalctl", "--user", "--unit="+CoreUnit, "--lines=80", "--no-pager", "--output=json").Output() //nolint:gosec // a fixed command
		if err != nil {
			return "" // no journal this account may read
		}
		return lastLine(log, start)
	})
}

// lastLine is the last thing that a start's own programs printed, from the journal (journalctl's JSON, one entry a line). The step before the core
// refuses there (another kit is installed than the one that its unit names), and a core that breaks before it can keep its words says it there.
func lastLine(log []byte, start string) string {
	last := ""
	for line := range bytes.Lines(log) {
		var entry struct {
			Message   any    `json:"MESSAGE"` // a list of bytes where it is no text
			Transport string `json:"_TRANSPORT"`
			Start     string `json:"_SYSTEMD_INVOCATION_ID"`
		}
		if json.Unmarshal(line, &entry) != nil || entry.Transport != "stdout" || entry.Start != start {
			continue
		}
		if said, isText := entry.Message.(string); isText && strings.TrimSpace(said) != "" && !strings.HasPrefix(said, "time=") { // the core's running log
			last = strings.TrimSpace(observe.TerminalText(said))
			if strings.HasPrefix(last, "panic: ") || strings.HasPrefix(last, "fatal error: ") {
				return last // what follows is the stack
			}
		}
	}
	return last
}

func whyEnded(show string, now time.Duration, words func(start string) string) string {
	core, socket, _ := strings.Cut(show, "\n\n") // systemctl leaves a line free between two units
	said, givenUp := map[string]string{}, false
	for line := range strings.Lines(core) {
		name, value, _ := strings.Cut(strings.TrimSpace(line), "=")
		said[name] = value
	}
	for line := range strings.Lines(socket) {
		givenUp = givenUp || strings.TrimSpace(line) == "ActiveState=failed"
	}
	at, err := strconv.ParseInt(said["InactiveEnterTimestampMonotonic"], 10, 64)
	if said["ActiveState"] != "failed" || err != nil || !givenUp && now-time.Duration(at)*time.Microsecond > lately {
		return ""
	}
	if why := words(said["InvocationID"]); why != "" {
		return why
	}
	status, _ := strconv.Atoi(said["ExecMainStatus"])
	if why := notStarted[status]; why != "" { // systemd never got as far as the core's own words
		return fmt.Sprintf("it cannot be started: %s (status %d)", why, status)
	}
	return fmt.Sprintf("it ended before it could say why (%s, status %s)", said["Result"], said["ExecMainStatus"])
}

// notStarted are systemd's own exit statuses (systemd.exec(5)) for a program it could not start, in words.
var notStarted = map[int]string{ //nolint:gochecknoglobals // a fixed table
	200: "its working folder is not there",
	203: "its program is not there or does not run on this machine, as after an install that did not finish",
	217: "its account is not there",
	226: "the kernel refused the folders it runs with",
}
