package suite

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/signal"
	"strings"
	"sync"
	"syscall"
	"time"

	"frostline/cli/selfcall"
	"frostline/domain/nextstep"
)

// Front is what a suite needs from the frostline front that routes it.
type Front struct {
	Stdout, Stderr io.Writer
	Call           Caller
	// Refuse writes a command error (kind, message, next) and is the exit code; Failure writes an unexpected error.
	Refuse  func(kind, message string, next nextstep.Step, code int) int
	Failure func(error) int
	JSON    bool
	Root    bool // the front runs as root
}

// Route runs `frostline test flow DIR ...` and reports whether the words were a suite; a flow file is not, and goes to the box. The
// suite names its own devices (suite-1 .. suite-N), whatever device the call was given.
func Route(ctx context.Context, tokens []string, f Front) (int, bool) {
	if len(tokens) < 2 || tokens[0] != "test" || tokens[1] != "flow" {
		return 0, false
	}
	cwd, err := os.Getwd()
	if err != nil {
		return 0, false
	}
	options, isSuite, problem := Parse(tokens[2:], cwd)
	switch {
	case !isSuite:
		return 0, false
	case problem != nil:
		return f.Refuse(problem.Kind, problem.Message, problem.Next, problem.Code), true
	case f.Root:
		return f.Refuse("usage", "run the suite as your own account without sudo", nextstep.Step{}, 2), true
	}
	if options.Output == "" {
		options.Output = fmt.Sprintf("%s/frostline-flows-%s", cwd, time.Now().UTC().Format("20060102-150405"))
	}
	flows, err := Select(&options)
	if err == nil && len(flows) == 0 {
		err = fmt.Errorf("no flows in %s (Maestro's choice: the config's flows: globs and tags, else the folder's top-level .yaml files)", options.Dir)
	}
	if err != nil {
		return f.Refuse("usage", err.Error(), nextstep.Help("test flow"), 2), true
	}
	// Ctrl-C, a CI job's cancel (SIGTERM: docker stop, timeout(1)) and a closed terminal all stop the flows and take the devices down;
	// a suite started under nohup keeps running when its terminal closes.
	stopOn := []os.Signal{os.Interrupt, syscall.SIGTERM}
	if !signal.Ignored(syscall.SIGHUP) {
		stopOn = append(stopOn, syscall.SIGHUP)
	}
	// A run gets nothing back of the app's scene from the run before it on the same devices (appdata.py, begins_a_test).
	ctx, stop := signal.NotifyContext(selfcall.WithEnv(ctx, "FROSTLINE_KEPT_SCENE=0"), stopOn...)
	defer stop()
	var sayMu sync.Mutex // devices tell their flows at once
	say := func(line string) { sayMu.Lock(); defer sayMu.Unlock(); _, _ = fmt.Fprintln(f.Stderr, line) }
	say(fmt.Sprintf("suite %s: %d flows, %d device(s) asked for, output %s", options.Dir, len(flows), options.Devices, options.Output))
	for _, note := range options.Notes {
		say("note: " + note)
	}
	code, summary, err := Run(ctx, &options, flows, Env{Call: f.Call, Say: say, Now: time.Now})
	if err != nil {
		return f.Failure(err), true
	}
	if w := summary.Warning(); w != "" {
		say(w)
	}
	if !f.JSON {
		_, _ = io.WriteString(f.Stdout, strings.Join(Lines(summary), "\n")+"\n")
		return code, true
	}
	var buf bytes.Buffer
	encoder := json.NewEncoder(&buf)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(summary); err != nil {
		return f.Failure(err), true
	}
	_, _ = f.Stdout.Write(buf.Bytes())
	return code, true
}
