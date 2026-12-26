package lforward

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"frostline/domain/nextstep"
)

// notAllowed is the kind of a Failure that a rule gave: the front calls it a permission.
const notAllowed = "not-allowed"

// Failure is a typed refusal the front prints: the error kind, what to do next, and the exit code.
type Failure struct {
	Kind    string
	Message string
	Next    nextstep.Step
	said    nextstep.Said // the next step as the forward's own process wrote it
	Code    int
}

func (f *Failure) Error() string { return f.Message }

// Said is the next step in the answer to a call that named device.
func (f *Failure) Said(device string) nextstep.Said {
	if !f.said.IsZero() {
		return f.said
	}
	return f.Next.Said(device)
}

// OnBox stands where a context's name does, in a forward's files and its daemon's spec, for a forward started on the box itself. No context
// can have it: a name begins with a letter or a digit.
const OnBox = "_box"

// boxCall is a call of Frostline on the box of a context, or on this one.
func boxCall(contextName string, words ...string) nextstep.Step {
	if contextName == OnBox {
		return nextstep.Frostline(words...)
	}
	return nextstep.Frostline(append([]string{"--context", contextName}, words...)...)
}

// ownServer is the next step for a target that a forward may not reach.
func ownServer() nextstep.Step {
	return nextstep.Help("net forward").Hint("--to localhost:PORT names a server that you run on this machine")
}

// Row is a forward as this machine records it: its state file and a health word.
type Row struct {
	State
}

// Health is one word for where a forward is: reconnecting, armed (no device is up yet), listening, or ended.
func Health(s *State) string {
	switch {
	case s.Health != "":
		return s.Health
	case s.ReconnectingFrom != 0:
		return "reconnecting"
	case s.Armed:
		return "armed"
	}
	return "listening"
}

// Rows are this context's live forwards, then the ones that ended within the last hour.
func (s Store) Rows(contextName, device string) []Row {
	live := s.List(contextName, device)
	rows := make([]Row, 0, len(live))
	active := map[string]bool{}
	for i := range live {
		live[i].Health = Health(&live[i])
		active[live[i].ID] = true
		rows = append(rows, Row{live[i]})
	}
	recent := s.Recent(contextName, device)
	for i := range recent {
		if !active[recent[i].ID] {
			rows = append(rows, Row{recent[i]})
		}
	}
	return rows
}

// Child is the detached daemon a start launched.
type Child struct {
	Exited <-chan struct{} // closed when the process is gone
	Stop   func()          // ends it (a start that was interrupted or never answered)
}

// Launch starts the daemon with the given file as its standard output and error.
type Launch func(log *os.File) (*Child, error)

// StartTimeout is how long a start waits for the box end to answer.
const StartTimeout = 30 * time.Second

// Start runs one new forward: it refuses a target that is not on this machine's loopback, starts the daemon, and returns its state when
// the box end is listening (or why it is not). The device then reaches the address the state names.
func Start(ctx context.Context, store Store, contextName, device string, spec Spec, launch Launch, wait time.Duration) (State, *Failure) {
	if !Loopback(spec.To) {
		return State{}, &Failure{Kind: notAllowed, Code: 3,
			Message: spec.To + " is not on this machine's loopback: a forward carries the device to a backend you run here (localhost:PORT)",
			Next:    ownServer()}
	}
	if err := CheckTarget(ctx, spec.To); err != nil {
		return State{}, &Failure{Kind: notAllowed, Code: 3,
			Message: spec.To + " is another account's or the system's: a forward carries the device only to servers you run yourself " +
				"and the ports Docker publishes",
			Next: ownServer()}
	}
	if slices.ContainsFunc(store.List(contextName, device), func(s State) bool { return s.ID == spec.ID }) {
		return State{}, &Failure{Kind: "exists", Code: 2, Message: fmt.Sprintf("port %d is already forwarded for this device from this machine", spec.Port),
			Next: endForward(contextName, spec.Port)}
	}
	if err := ensurePrivateDir(store.Dir()); err != nil {
		return State{}, &Failure{Kind: "forward", Code: 1, Message: err.Error()}
	}
	statePath := store.StatePath(contextName, device, spec.ID)
	errPath := strings.TrimSuffix(statePath, ".json") + ".err"
	logPath := strings.TrimSuffix(statePath, ".json") + ".log"
	removeAll(errPath)
	logFile, err := OpenLog(logPath)
	if err != nil {
		return State{}, &Failure{Kind: "forward", Code: 1, Message: err.Error()}
	}
	child, err := launch(logFile)
	_ = logFile.Close()
	if err != nil {
		return State{}, &Failure{Kind: "forward", Code: 1, Message: "the forward did not start: " + err.Error()}
	}
	deadline := time.NewTimer(wait)
	defer deadline.Stop()
	changed, endWatch := folderChanges(ctx, store.Dir())
	defer endWatch()
	for {
		if data, rerr := readPrivate(statePath); rerr == nil {
			var st State
			if json.Unmarshal(data, &st) == nil && st.Address != "" {
				return st, nil
			}
		}
		if data, rerr := readPrivate(errPath); rerr == nil && json.Valid(data) { // a file just made and not yet written is not an answer: its close wakes the next look
			removeAll(errPath)
			var info startError
			_ = json.Unmarshal(data, &info)
			code := 1
			if info.Error == notAllowed {
				code = 2 // as each other command that the device's box refuses
			}
			return State{}, &Failure{Kind: Clean(firstNonEmpty(info.Error, "forward")), Message: Clean(firstNonEmpty(info.Message, "the box refused the forward")),
				said: nextstep.Said{Next: Clean(info.Next), Hint: Clean(info.Hint)}, Code: code}
		}
		select {
		case <-changed:
		case <-child.Exited:
			return State{}, startFailure(logPath, "")
		case <-deadline.C:
			child.Stop()
			return State{}, startFailure(logPath, "no answer from the box in "+wait.String())
		case <-ctx.Done():
			child.Stop()
			return State{}, &Failure{Kind: "interrupted", Code: 130, Message: "interrupted before the forward started"}
		}
	}
}

// endForward ends the forward of a port. (A second one takes another port.)
func endForward(contextName string, port int) nextstep.Step {
	return boxCall(contextName, "net", "forward", strconv.Itoa(port), "--end").Hint("it ends that forward; then start this one again")
}

func startFailure(logPath, fallback string) *Failure {
	tail := ""
	if data, err := readPrivate(logPath); err == nil {
		tail = Clean(strings.TrimSpace(string(data[max(0, len(data)-300):])))
	}
	return &Failure{Kind: "forward", Code: 1, Message: "the forward did not start: " + firstNonEmpty(tail, fallback, "the daemon exited")}
}

// RemoveTarget reads the words of `net forward --end`: the id of the forward, and whether it is all of them (--all).
func RemoveTarget(args []string) (id string, all bool) {
	for _, arg := range args {
		if arg == "--all" {
			all = true
		} else {
			id = arg
		}
	}
	return id, all
}

// Remove ends one forward (by id) or all of them: it asks each daemon to stop with SIGTERM (the daemon says BYE to the box and
// exits) and waits up to `wait` for it to let go of its lock. Only a pid whose lock is held is signalled, so a recycled pid is
// never touched.
func Remove(ctx context.Context, store Store, contextName, device, id string, all bool, wait time.Duration) (removed, running []string, fail *Failure) {
	rows := store.List(contextName, device)
	var pick []State
	for i := range rows {
		if all || rows[i].ID == id {
			pick = append(pick, rows[i])
		}
	}
	if len(pick) == 0 && !all {
		name := id
		if name == "" {
			name = "(name one)"
		}
		return nil, nil, &Failure{Kind: "not-found", Code: 2, Message: "no forward " + name + " from this machine", Next: boxCall(contextName, "net", "status")}
	}
	for i := range pick {
		if LockHeld(lockPath(store.StatePath(contextName, device, pick[i].ID))) && pick[i].PID > 1 {
			_ = syscall.Kill(pick[i].PID, syscall.SIGTERM)
		}
		removed = append(removed, pick[i].ID)
	}
	// A daemon holds its lock until it exits: a blocking shared lock is granted the moment it lets go, so nothing looks again.
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	for i := range pick {
		awaitLockFree(waitCtx, lockPath(store.StatePath(contextName, device, pick[i].ID)))
	}
	for i := range pick {
		if LockHeld(lockPath(store.StatePath(contextName, device, pick[i].ID))) {
			running = append(running, pick[i].ID)
		}
	}
	return removed, running, nil
}

// ErrNoBox reports a daemon that could not reach a box end at all.
var ErrNoBox = errors.New("lforward: no box end")
