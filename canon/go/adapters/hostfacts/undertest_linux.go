package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"time"

	"frostline/adapters/ax"
	"frostline/ports"
)

// Under a UI test the phone was started with the test's runner, and the runner's observer answers the core's commands. The app under
// test is a process of its own with a channel of its own (ax.Mailbox.HostedCommand). A command that moves what an app feels, its
// sensors, its camera or a shake, is for the app under test: the runner would say ok and nobody would see a thing.
var forTheAppUnderTest = map[string]bool{"sensor-motion": true, "sensor-camera": true, "shake": true} //nolint:gochecknoglobals // a fixed set

// underTest is where the app under test lies in its products, "Target.app/Target", or "" when no UI test runs.
func underTest(appName, executable string) string {
	if appName == "" || executable == "" {
		return ""
	}
	return appName + "/" + executable
}

// askApp sends verb to the app the call is about: the session's own, or, for what an app feels under a UI test, the app under test
// (target, "" without one). The test starts and ends that app by itself: none running is ports.ReadNoTarget.
func askApp(ctx context.Context, mailbox *ax.Mailbox, target, verb, argument string, wait time.Duration, forget bool) (json.RawMessage, error) {
	if target == "" || !forTheAppUnderTest[verb] {
		reply, err := mailbox.Exchange(ctx, verb, argument, wait, forget)
		return reply, stalled(err)
	}
	processes, err := mailbox.HostedProcesses(ctx)
	if err != nil {
		return nil, ClassifyRead(err)
	}
	pid := 0
	for _, p := range processes {
		if strings.HasSuffix(p.Path, "/"+target) {
			pid = max(pid, p.PID) // the last one started, should an earlier one still be ending
		}
	}
	if pid == 0 {
		return nil, &ports.ReadError{Kind: ports.ReadNoTarget, Cause: errors.New("the app under test is not running")}
	}
	reply, err := mailbox.HostedCommand(ctx, pid, verb, argument, wait)
	if errors.Is(err, ax.ErrNoAnswer) {
		return nil, &ports.ReadError{Kind: ports.ReadStalled, State: "queued", WaitedMS: float64(wait.Milliseconds()), Cause: err}
	}
	return reply, ClassifyRead(err)
}
