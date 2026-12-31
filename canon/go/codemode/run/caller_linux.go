//go:build linux

package run

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"maps"
	"slices"
	"strings"
	"sync"
	"time"

	"frostline/codemode/runjson"
)

// Front runs the kit's front in this process for one inner call: argv after the program name, the whole environment it reads
// (and gives a child it starts), stdin, and where it prints; it answers the exit code. The front's own routing serves each verb:
// the core's in process, a verb the core does not serve by its kit client. It must return when ctx ends.
type Front func(ctx context.Context, argv, environ []string, stdin []byte, stdout io.Writer) int

// Exec is the run's Caller: every inner call as the run's account, within a wall budget (the run's deadline, at most
// MaxCallS) and a byte budget on its reply (frostline_client_main._exec_cli and code_mode_command).
type Exec struct {
	Front    Front
	Env      map[string]string // set on every call: FROSTLINE_OUTPUT, FROSTLINE_CALLER, FROSTLINE_PINNED
	deadline time.Time
	runID    string
	Base     []string // the caller's environment
	Hidden   []string // unset for every call: the run's own delegated authority
	Timeout  float64  // the run's timeout, for the messages
	mu       sync.Mutex
}

// Start sets the run's deadline (the inner calls' wall budget ends there) and the run every call is made for.
func (e *Exec) Start(deadline time.Time, runID string) {
	e.mu.Lock()
	e.deadline, e.runID = deadline, runID
	e.mu.Unlock()
}

// Environ is the environment of one inner call: the caller's, with the run's own values over it (FROSTLINE_RUN_ID when runID
// is given), then what the call itself says, and its authority taken out. Of two entries of one name a child reads the first, so a replaced name is dropped.
func (e *Exec) Environ(runID string, says ...string) []string {
	set := maps.Clone(e.Env)
	if set == nil {
		set = map[string]string{}
	}
	if runID != "" {
		set["FROSTLINE_RUN_ID"] = runID
	}
	for _, entry := range says {
		key, value, _ := strings.Cut(entry, "=")
		set[key] = value
	}
	out := make([]string, 0, len(e.Base)+len(set))
	for _, entry := range e.Base {
		key, _, _ := strings.Cut(entry, "=")
		if _, replaced := set[key]; !replaced && !slices.Contains(e.Hidden, key) {
			out = append(out, entry)
		}
	}
	for _, key := range slices.Sorted(maps.Keys(set)) {
		out = append(out, key+"="+set[key])
	}
	return out
}

// Inherited is the caller's environment without the run's own authority (Hidden): what a process the run starts (`_each`) begins
// with, as a child of the run's own `frostline run` began with its environment.
func (e *Exec) Inherited() []string {
	return slices.DeleteFunc(slices.Clone(e.Base), func(entry string) bool {
		key, _, _ := strings.Cut(entry, "=")
		return slices.Contains(e.Hidden, key)
	})
}

// errTooLarge stops a call whose reply passed its byte budget.
var errTooLarge = errors.New("inner call reply exceeds its budget")

// cappedReply keeps a call's stdout up to MaxCallReplyBytes; past it the call is cut.
type cappedReply struct {
	cut  context.CancelCauseFunc
	data bytes.Buffer
	over bool
}

func (c *cappedReply) Write(p []byte) (int, error) {
	if c.over {
		return 0, errTooLarge
	}
	if c.data.Len()+len(p) > MaxCallReplyBytes {
		c.over = true
		c.cut(errTooLarge)
		return 0, errTooLarge
	}
	return c.data.Write(p)
}

// Call runs one inner call and answers its JSON reply, or a failure object (never an error).
func (e *Exec) Call(ctx context.Context, argv []string, opts CallOptions) jsonValue {
	e.mu.Lock()
	deadline, runID := e.deadline, e.runID
	e.mu.Unlock()
	remaining := float64(CleanupBudgetS)
	if !opts.Cleanup {
		remaining = min(MaxCallS, time.Until(deadline).Seconds())
	}
	ctx = context.WithoutCancel(ctx) // the call's own budget bounds it: a run that ends cuts it by its deadline
	callLimited := opts.MaxSeconds > 0 && opts.MaxSeconds < remaining
	if callLimited {
		remaining = opts.MaxSeconds
	}
	if remaining <= 0 {
		return map[string]any{"ok": false, "error": "timeout", "message": "the run reached its " + timeoutAdviceS(e.Timeout) + " before the inner call"}
	}
	bounded, cancel := context.WithTimeout(ctx, time.Duration(remaining*float64(time.Second)))
	defer cancel()
	bounded, cut := context.WithCancelCause(bounded)
	defer cut(nil)
	out := &cappedReply{cut: cut}
	code := e.Front(bounded, frontWords(argv), e.Environ(runID, opts.Env...), opts.Input, out)
	switch {
	case out.over:
		return map[string]any{"ok": false, "error": "budget", "message": fmt.Sprintf("inner call reply exceeds %d bytes", MaxCallReplyBytes)}
	case errors.Is(bounded.Err(), context.DeadlineExceeded):
		if callLimited {
			return map[string]any{"ok": false, "error": "timeout", "message": "inner call reached its wait limit"}
		}
		return map[string]any{"ok": false, "error": "timeout", "message": "inner call reached the end of the run's " + timeoutAdviceS(e.Timeout)}
	}
	lines := strings.Split(strings.TrimSpace(out.data.String()), "\n")
	if reply, err := runjson.Decode([]byte(lines[len(lines)-1])); err == nil && lines[len(lines)-1] != "" {
		return reply
	}
	return map[string]any{"ok": false, "error": "cli", "message": fmt.Sprintf("inner call returned no JSON (exit %d)", code)}
}

// frontWords are the front's words for one inner call: `_dispatch -- ARGV`, so a call never reaches a context or a front-only
// route; `look --out` alone takes the front's public route, which writes the PNG as the caller (code_mode_command).
func frontWords(argv []string) []string {
	verb, outFile := "", false
	for i := 0; i < len(argv); i++ {
		word := argv[i]
		switch {
		case word == "--device":
			i++
		case strings.HasPrefix(word, "--device="), word == "--json":
		case verb == "":
			verb = word
		case word == "--out" || strings.HasPrefix(word, "--out="):
			outFile = true
		}
	}
	if verb == "look" && outFile {
		return slices.Clone(argv)
	}
	return append([]string{"_dispatch", "--"}, argv...)
}
