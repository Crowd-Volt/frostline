package ax

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"path"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/adapters/guest"
	"frostline/internal/strictjson"
)

// The in-app observer reads one command file from the device's frames folder at a time and answers in a numbered result
// file: frostline-text-cmd-N.txt ("verb\nargument") is claimed (N.taken), run on the app's main queue (N.started), and
// answered as frostline-text-result-N.json. A hosted view-service process has its own channel with the same shape
// (frostline-hosted-PID-text-cmd-N.txt). The counter N, and the lock that makes choosing it safe, are shared with every
// other writer of the mailbox (the CLI, the resident worker), so a command is numbered once.

const (
	// TextTimeout is how long a command to the app's observer waits for its answer when the caller sets no other limit.
	TextTimeout = 10 * time.Second

	maxResult      = 4 << 20
	maxMarkerBytes = 256
	probeLimit     = 4096
)

// hostedTimeout is how long a hosted process, or a placement or occlusion question, is waited for when the mailbox names no other.
const hostedTimeout = 4 * time.Second

// Sequence is the device's text command numbering, shared with the other writers of the mailbox.
type Sequence interface {
	// Hold takes the device's text lock; release gives it back. It waits, but not past ctx.
	Hold(ctx context.Context) (release func(), err error)
	// Counter is the number the next command should try first.
	Counter() (int, error)
	// SetCounter records that numbers below n are used.
	SetCounter(n int) error
}

// Mailbox sends commands to the app's observer and to hosted view-service processes through the pinned frames folder.
type Mailbox struct {
	Dir *guest.Directory
	Seq Sequence
	// Alive says whether a process is still running (a hosted process that exited leaves its announcement behind).
	Alive func(pid int) bool
	// Hosted is how long a hosted process, or a placement or occlusion question, is waited for; 0 is 4 s. Only a test whose
	// observer is a goroutine of its own process (stalled with it on a loaded runner) sets another.
	Hosted time.Duration
}

// HostedWait is how long this mailbox waits for a hosted process, or a placement or occlusion question.
func (m *Mailbox) HostedWait() time.Duration {
	if m.Hosted > 0 {
		return m.Hosted
	}
	return hostedTimeout
}

// StallError says an observer command went unanswered, and which side stopped: the words and fields the legacy
// reader gave, so a caller can print the same advice.
type StallError struct {
	QueuedMS *int64
	Verb     string
	State    string
	Why      string
	Next     string
	N        int
	WaitedMS int64
	Taken    bool
	Started  bool
}

func (e *StallError) Error() string {
	return fmt.Sprintf("no observer result for text command %d (%s): %s", e.N, e.Verb, e.Why)
}

// ErrNoAnswer means a hosted process did not answer in time (its command is left for it: the process claims commands
// strictly in order, so removing an unclaimed one would stall its channel).
var ErrNoAnswer = errors.New("the hosted process did not answer")

// sayWait adds to a tree command how long its reader waits for the answer. The observer ends the look well before that and says what
// it had no time for (text_input.m, ax_budget); a look that came too late would be lost whole.
func sayWait(ctx context.Context, verb, argument string, wait time.Duration) string {
	if verb != "tree" {
		return argument
	}
	if end, ok := ctx.Deadline(); ok {
		wait = min(wait, time.Until(end))
	}
	return strings.TrimSpace(argument + " wait=" + strconv.FormatInt(max(1, wait.Milliseconds()), 10))
}

// Command sends one command to the app's observer and returns its answer (a JSON document). A wait that ends with no
// answer is a *StallError.
func (m *Mailbox) Command(ctx context.Context, verb, argument string, wait time.Duration) (json.RawMessage, error) {
	return m.Exchange(ctx, verb, argument, wait, false)
}

// Exchange is Command; with forget the command and its result are removed once the wait ends, however it ends. An answer the
// observer writes after that stays in the guest's folder, unless the command is one the observer writes through its claim
// check (a clipboard command); the command's own text never stays, since the observer empties the claim once it has read it.
func (m *Mailbox) Exchange(ctx context.Context, verb, argument string, wait time.Duration, forget bool) (json.RawMessage, error) {
	watch, err := m.Dir.Watch()
	if err != nil {
		return nil, fmt.Errorf("observer command: %w", err)
	}
	defer func() { _ = watch.Close() }()
	n, err := m.publish(ctx, verb, sayWait(ctx, verb, argument, wait), true, func(n int) (string, []string) {
		return textName("cmd", n, ".txt"), []string{textName("cmd", n, ".txt"), textName("cmd", n, ".taken"), textName("cmd", n, ".started"),
			textName("result", n, ".json")}
	})
	if err != nil {
		return nil, err
	}
	began := time.Now()
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	if forget {
		defer m.forget(ctx, n)
	}
	reply, err := m.await(waitCtx, watch, textName("result", n, ".json"))
	if err == nil {
		m.prune(ctx, n)
		return reply, nil
	}
	if ctx.Err() != nil || !errors.Is(err, context.DeadlineExceeded) {
		return nil, err
	}
	return nil, m.stall(ctx, n, verb, time.Since(began), wait)
}

// HostedCommand sends one command to hosted process pid. A process that does not answer in time is ErrNoAnswer.
func (m *Mailbox) HostedCommand(ctx context.Context, pid int, verb, argument string, wait time.Duration) (json.RawMessage, error) {
	base := "frostline-hosted-" + strconv.Itoa(pid) + "-text-"
	watch, err := m.Dir.Watch()
	if err != nil {
		return nil, fmt.Errorf("hosted command: %w", err)
	}
	defer func() { _ = watch.Close() }()
	n, err := m.publish(ctx, verb, sayWait(ctx, verb, argument, wait), false, func(n int) (string, []string) {
		cmd := base + "cmd-" + strconv.Itoa(n)
		return cmd + ".txt", []string{cmd + ".txt", cmd + ".taken", base + "result-" + strconv.Itoa(n) + ".json"}
	})
	if err != nil {
		return nil, err
	}
	waitCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	reply, err := m.await(waitCtx, watch, base+"result-"+strconv.Itoa(n)+".json")
	if errors.Is(err, context.DeadlineExceeded) && ctx.Err() == nil {
		return nil, ErrNoAnswer
	}
	return reply, err
}

// forget removes command n and its result. An unclaimed command is not removed but made inert: the observer claims commands
// strictly in order, so a missing number would stall its channel, and the command's text (a clipboard's, a field's) must not
// stay behind or be run once the caller has given up. It is swapped for "expired" in one step, which the observer drops
// unanswered; a command the observer claims meanwhile is not made again. A claimed command's files go. What the observer
// does with a claimed command depends on the command: a clipboard command is dropped once its claim is gone or its deadline
// has passed, but any other (typing among them) runs once it has been picked up.
func (m *Mailbox) forget(ctx context.Context, n int) {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 2*time.Second)
	defer cancel()
	if swapped, _ := m.Dir.Swap(ctx, textName("cmd", n, ".txt"), []byte(ExpiredVerb+"\n")); swapped {
		return
	}
	// The claim goes before the answer: the observer removes an answer it renamed in once its claim is gone, so an answer
	// written after the claim's removal is taken back, and one written before it is removed here.
	for _, name := range []string{textName("cmd", n, ".taken"), textName("cmd", n, ".started"), textName("result", n, ".json")} {
		_ = m.Dir.Remove(ctx, name)
	}
}

// The mailbox keeps the files of its newest mailboxKeep commands, and every mailboxPruneEvery-th answered command removes the
// consumed names of the mailboxReach numbers below that: frostline_core.prune_mailbox and the resident worker's pruneMailbox,
// with the same numbers and names (density-6: every guest lookup of a name not there yet lists the whole frames folder, which
// only grew). The names come from the counter, never a listing, so a guest that floods its folder cannot stop the prune
const (
	mailboxKeep       = 64
	mailboxPruneEvery = 32
	mailboxReach      = 128
)

// prune runs after command n was answered and read. Only names a reader is done with go: never a command the observer has
// not claimed (.txt: it claims in order, so a missing number would stall it), never a hosted channel's (it numbers from the
// files present). Names are removed through the pinned descriptor the command went through, never through a link.
func (m *Mailbox) prune(ctx context.Context, n int) {
	if n%mailboxPruneEvery != 0 || n <= mailboxKeep {
		return
	}
	for k := max(1, n-mailboxKeep-mailboxReach); k < n-mailboxKeep && ctx.Err() == nil; k++ {
		for _, name := range []string{textName("cmd", k, ".taken"), textName("cmd", k, ".started"), textName("result", k, ".json")} {
			_ = m.Dir.Remove(ctx, name)
		}
	}
}

// ExpiredVerb is the command a forgotten, unclaimed command becomes: the observer claims it and drops it, with no answer.
const ExpiredVerb = "expired"

func textName(kind string, n int, suffix string) string {
	return "frostline-text-" + kind + "-" + strconv.Itoa(n) + suffix
}

// publish writes the command under the text lock and returns its number. names gives the command's file and the names a
// number needs free. counted says the number comes from the shared counter (the app's observer); a hosted channel counts
// from 1.
func (m *Mailbox) publish(ctx context.Context, verb, argument string, counted bool, names func(n int) (string, []string)) (int, error) {
	release, err := m.Seq.Hold(ctx)
	if err != nil {
		return 0, fmt.Errorf("take the text lock: %w", err)
	}
	defer release()
	n := 1
	if counted {
		if n, err = m.Seq.Counter(); err != nil {
			return 0, fmt.Errorf("read the text counter: %w", err)
		}
	}
	start := n
	for {
		_, taken := names(n)
		used, err := m.anyExists(ctx, taken)
		if err != nil {
			return 0, err
		}
		if !used {
			break
		}
		if n++; n-start > probeLimit {
			return 0, errors.New("the device mailbox has too many occupied names; nothing was sent")
		}
	}
	name, _ := names(n)
	if err := m.Dir.Publish(ctx, name, []byte(verb+"\n"+argument)); err != nil {
		return 0, fmt.Errorf("send observer command: %w", err)
	}
	if counted {
		if err := m.Seq.SetCounter(n + 1); err != nil {
			return 0, fmt.Errorf("the observer command was sent, but its counter could not be advanced: %w", err)
		}
	}
	return n, nil
}

func (m *Mailbox) anyExists(ctx context.Context, names []string) (bool, error) {
	for _, name := range names {
		exists, err := m.Dir.Exists(ctx, name)
		if err != nil {
			return false, fmt.Errorf("probe mailbox name: %w", err)
		}
		if exists {
			return true, nil
		}
	}
	return false, nil
}

// await returns the result file's document once it is there and whole. Only a regular file the host user owns counts; a
// file that is not yet valid JSON (a write in progress) is waited on again.
func (m *Mailbox) await(ctx context.Context, watch *guest.Watch, name string) (json.RawMessage, error) {
	for {
		snapshot, err := m.Dir.ReadFile(ctx, name, maxResult)
		switch {
		case err == nil:
			raw, readErr := io.ReadAll(snapshot.Reader())
			if readErr != nil {
				return nil, fmt.Errorf("copy observer reply: %w", readErr)
			}
			if json.Valid(raw) && strictjson.Validate(raw) == nil {
				return raw, nil
			}
		case guest.IsMissing(err), errors.Is(err, guest.ErrChanged), errors.Is(err, guest.ErrBusy):
		case ctx.Err() != nil:
			return nil, fmt.Errorf("read observer reply: %w", ctx.Err())
		default:
			return nil, fmt.Errorf("read observer reply: %w", err)
		}
		if err := watch.Wait(ctx); err != nil {
			return nil, fmt.Errorf("wait for observer reply: %w", err)
		}
	}
}

// stall says why command n has no answer after waited (soak 11-25): the observer claims a command (.taken), runs it on
// the app's main queue and marks the moment it starts (.started, with queued_ms), then answers.
//
//	no-pickup  no .taken: the observer is not polling
//	walking    .started: the app's main thread started the read and has not finished it
//	blocked    .taken, no .started, and the command before it is in the same state: two reads not started in a row
//	queued     .taken, no .started: the main thread has not started it (busy or blocked)
//
// Nothing here measures the host's load.
func (m *Mailbox) stall(ctx context.Context, n int, verb string, waited, timeout time.Duration) *StallError {
	const relaunch = "if reads keep timing out, frostline relaunch restarts the app and keeps its data"
	taken, _ := m.Dir.Exists(ctx, textName("cmd", n, ".taken"))
	started, queued := m.marker(ctx, textName("cmd", n, ".started"))
	out := &StallError{N: n, Verb: verb, Taken: taken, Started: started, WaitedMS: max(0, waited.Milliseconds())}
	if queued >= 0 {
		out.QueuedMS = &queued
	}
	switch {
	case !taken && !started:
		out.State = "no-pickup"
		out.Why = "the in-app observer did not pick it up in " + strconv.FormatFloat(timeout.Seconds(), 'g', -1, 64) + "s (it is not running)"
		out.Next = "frostline look --out PATH (to see the screen), then frostline relaunch (restarts the app, keeps its data)"
	case started:
		out.State = "walking"
		lead := ""
		if queued >= 0 {
			lead = fmt.Sprintf("started after %.1f s in the main-thread queue and ", float64(queued)/1000)
		}
		out.Why = fmt.Sprintf("read %shas not finished walking the tree after %.1f s (the app's main thread is busy or blocked)", lead, waited.Seconds())
		out.Next = "retry with a longer timeout (frostline wait LABEL --timeout 20), or look to read less; " + relaunch
	case n > 1 && m.stuckBefore(ctx, n):
		out.State = "blocked"
		out.Why = "the app's main thread has not started this read or the one before it (blocked)"
		out.Next = "frostline relaunch (restarts the app, keeps its data); a longer wait (frostline wait LABEL --timeout 20) only helps if the app is busy rather than blocked"
	default:
		out.State = "queued"
		out.Why = fmt.Sprintf("the app's main thread has not started the read after %.1f s (busy or blocked)", waited.Seconds())
		out.Next = "retry with a longer timeout (frostline wait LABEL --timeout 20); frostline status shows how busy the host is; " + relaunch
	}
	return out
}

// stuckBefore: the command before n was claimed, never started and never answered.
func (m *Mailbox) stuckBefore(ctx context.Context, n int) bool {
	if taken, _ := m.Dir.Exists(ctx, textName("cmd", n-1, ".taken")); !taken {
		return false
	}
	if started, _ := m.marker(ctx, textName("cmd", n-1, ".started")); started {
		return false
	}
	answered, _ := m.Dir.Exists(ctx, textName("result", n-1, ".json"))
	return !answered
}

// marker reads the observer's .started mark: a lone regular file or nothing. Only a finite non-negative queued_ms
// survives (else -1); a mark that says nothing usable still means the read started.
func (m *Mailbox) marker(ctx context.Context, name string) (present bool, queuedMS int64) {
	snapshot, err := m.Dir.ReadFile(ctx, name, maxMarkerBytes)
	if guest.IsMissing(err) {
		return false, -1
	}
	if err != nil {
		return errors.Is(err, guest.ErrTooLarge) || errors.Is(err, guest.ErrChanged), -1
	}
	raw, err := io.ReadAll(snapshot.Reader())
	if err != nil || strictjson.Validate(raw) != nil {
		return true, -1
	}
	var mark struct {
		QueuedMS *float64 `json:"queued_ms"`
	}
	if json.Unmarshal(bytes.TrimSpace(raw), &mark) != nil || mark.QueuedMS == nil {
		return true, -1
	}
	v := *mark.QueuedMS
	if math.IsNaN(v) || math.IsInf(v, 0) || v < 0 || v > 86_400_000 {
		return true, -1
	}
	return true, int64(math.Round(v))
}

// HostedProcess is a view-service process that announced a tree channel.
type HostedProcess struct {
	Process string
	// Path is the path it announced: the guest's word, good to tell processes apart and for nothing else.
	Path string
	PID  int
}

// HostedProcesses lists the live hosted processes, in the order of their announcement files
// (frostline-hosted-PID.ready, whose text is the process's path).
func (m *Mailbox) HostedProcesses(ctx context.Context) ([]HostedProcess, error) {
	names, err := m.Dir.ListMatching(ctx, "frostline-hosted-", ".ready", 1024)
	if err != nil {
		return nil, fmt.Errorf("list hosted processes: %w", err)
	}
	var out []HostedProcess
	for _, name := range slices.Sorted(slices.Values(names)) {
		pid, parseErr := strconv.Atoi(strings.TrimSuffix(strings.TrimPrefix(name, "frostline-hosted-"), ".ready"))
		if parseErr != nil || pid <= 0 {
			continue
		}
		if m.Alive != nil && !m.Alive(pid) {
			continue
		}
		snapshot, readErr := m.Dir.ReadFile(ctx, name, 4096)
		if readErr != nil {
			continue
		}
		text, _ := io.ReadAll(snapshot.Reader())
		announced := strings.TrimSpace(string(text))
		process := path.Base(announced)
		if process == "." || process == "/" || process == "" {
			process = "pid-" + strconv.Itoa(pid)
		}
		out = append(out, HostedProcess{PID: pid, Process: process, Path: announced})
	}
	return out, nil
}
