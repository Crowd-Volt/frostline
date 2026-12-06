package session

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// KeeperCommand is the front's hidden entry that runs one session's keeper.
const KeeperCommand = "_session-keep"

// teardownTimeout bounds one device command of a teardown.
const teardownTimeout = 300 * time.Second

// Answer holds the fields of a device command's JSON reply that session teardown reads.
type Answer struct {
	NotCurrent   json.RawMessage `json:"not_current"`
	SupersededBy json.RawMessage `json:"superseded_by"`
	Current      json.RawMessage `json:"current"`
	Already      json.RawMessage `json:"already"`
	Error        json.RawMessage `json:"error"`
	Message      json.RawMessage `json:"message"`
}

// text is a field's string value, or "".
func text(raw json.RawMessage) string {
	var value string
	if json.Unmarshal(raw, &value) != nil {
		return ""
	}
	return value
}

// truthy is Python truthiness of a JSON field.
func truthy(raw json.RawMessage) bool {
	switch trimmed := strings.TrimSpace(string(raw)); trimmed {
	case "", "null", "false", "0", "0.0", `""`, "[]", "{}":
		return false
	default:
		return true
	}
}

// ErrorKind is the reply's error code, or "".
func (a *Answer) ErrorKind() string { return text(a.Error) }

// Reason is the reply's message, else its error, else "no answer".
func (a *Answer) Reason() string {
	for _, raw := range []json.RawMessage{a.Message, a.Error} {
		if truthy(raw) {
			if value := text(raw); value != "" {
				return value
			}
			return string(raw)
		}
	}
	return "no answer"
}

// LeftAlone reports that the device's down stopped nothing of this session: another session runs there.
func (a *Answer) LeftAlone() bool { return truthy(a.NotCurrent) || truthy(a.SupersededBy) }

// Teardown ends a session's device session with the front itself (client), preserving a newer session that began
// after startedBefore. An anonymous session's saved data is cleared too, unless a newer caller already runs there.
type Teardown struct {
	Say    func(string)
	Client string
	// Scope is the session's scope folder when the caller is not that scope's own process (Expire); "" leaves the
	// environment's.
	Scope string
}

// Down stops the session's device. It returns the down's exit code and its JSON answer, and whether the down ran to
// its end (false when it could not start, timed out, was cancelled, or failed without answering: then nothing is known
// about the device, so the session and its saved data are kept). Cleared says the device's saved data was cleared.
func (t Teardown) Down(ctx context.Context, record *Record, startedBefore *float64, why string) (code int, answer Answer, finished, cleared bool) {
	device := record.DeviceName()
	if why == "" {
		why = "session end: agent session " + string(record.ID)
	}
	argv := []string{"--device", device, "down", "--json", "--why", why}
	if startedBefore != nil {
		argv = append(argv, "--started-before", strconv.FormatFloat(*startedBefore, 'f', -1, 64))
	}
	code, answer, finished = t.run(ctx, record.ID, argv)
	if !finished {
		t.say(fmt.Sprintf("session %s: the down of device %s did not finish; the session is kept", record.ID, device))
		return code, answer, false, false
	}
	if answer.LeftAlone() {
		current := text(answer.Current)
		if current == "" {
			current = text(answer.SupersededBy)
		}
		t.say(fmt.Sprintf("session %s left: device %s runs session %s, which began after the connection left: left alone", record.ID, device, current))
		return code, answer, true, false
	}
	newerCaller := startedBefore != nil && (truthy(answer.Already) || answer.ErrorKind() == "no-session")
	if record.Anon && !newerCaller {
		clearCode, _, clearFinished := t.run(ctx, record.ID, []string{"--device", device, "state", "clear", "--all", "--json"})
		cleared = clearFinished && clearCode == 0
	}
	suffix := ""
	if cleared {
		suffix = ", saved data cleared"
	}
	t.say(fmt.Sprintf("session %s left: device %s down (exit %d)%s", record.ID, device, code, suffix))
	return code, answer, true, cleared
}

// DownStarted stops the run each started device's launch made (Started.Run), for the devices that end with the session or with
// one of its script runs (a fork that outlived its run's end): `down
// --session RUN` stops nothing when the device runs another run now, so a device a person or another session started on that
// name since is left alone (REVIEW-2017 K1). Then it clears that device's saved app data, which was the session's while its run
// was the device's newest (REVIEW-2008b L2), unless the down left a newer run alone. A claim with no run (a launch that never
// answered) stops nothing. It reports whether every down and clear ran to its end.
func (t Teardown) DownStarted(ctx context.Context, record *Record, why string) bool {
	finished := true
	for _, started := range record.Devices {
		if started.Ends != EndsSession && started.Ends != EndsRun { // a run's fork ends with the session too, if its run's end left it
			continue
		}
		if started.Run == "" { // REVIEW-2008b L8: its launch never settled; whatever runs on the name is not known to be this session's
			t.say(fmt.Sprintf("session %s left: started device %s never settled its launch: not stopped", record.ID, started.Name))
			continue
		}
		argv := []string{"--device", started.Name, "down", "--json", "--why", why, "--session", started.Run}
		code, answer, done := t.run(ctx, record.ID, argv)
		if !done {
			t.say(fmt.Sprintf("session %s: the down of its started device %s did not finish; the session is kept", record.ID, started.Name))
			finished = false
			continue
		}
		if answer.LeftAlone() {
			t.say(fmt.Sprintf("session %s left: started device %s runs a newer run: left alone", record.ID, started.Name))
			continue
		}
		if started.Found { // REVIEW-2008c N1: the data was there before the claim (a person's): it stays
			t.say(fmt.Sprintf("session %s left: started device %s down (exit %d), the saved data it found kept", record.ID, started.Name, code))
			continue
		}
		clearCode, _, cleared := t.run(ctx, record.ID, []string{"--device", started.Name, "state", "clear", "--all", "--json"})
		if !cleared || clearCode != 0 {
			t.say(fmt.Sprintf("session %s: the saved data of its started device %s was not cleared (exit %d); the session is kept", record.ID, started.Name, clearCode))
			finished = false
			continue
		}
		t.say(fmt.Sprintf("session %s left: started device %s down (exit %d), saved data cleared", record.ID, started.Name, code))
	}
	return finished
}

func (t Teardown) say(line string) {
	if t.Say != nil {
		t.Say(line)
	}
}

func (t Teardown) run(ctx context.Context, id ID, argv []string) (int, Answer, bool) {
	ctx, cancel := context.WithTimeout(ctx, teardownTimeout)
	defer cancel()
	command := exec.CommandContext(ctx, t.Client, argv...) // #nosec G204 -- the front runs itself with a fixed verb
	// The teardown is the session's own: under an MCP marker the core checks custody, and the session's device is its own.
	command.Env = append(withoutSession(os.Environ()), Env+"="+string(id))
	if t.Scope != "" {
		command.Env = append(command.Env, ScopeEnv+"="+t.Scope) // the last value of a name wins
	}
	var stdout bytes.Buffer
	command.Stdout = &stdout
	err := command.Run()
	if ctx.Err() != nil {
		return -1, Answer{}, false
	}
	var exit *exec.ExitError
	switch {
	case err == nil:
		return 0, lastAnswer(stdout.Bytes()), true
	case errors.As(err, &exit) && exit.Exited():
		// A failure that says nothing (a front that died before it reached the box) is no answer about the device.
		answer := lastAnswer(stdout.Bytes())
		return exit.ExitCode(), answer, json.Valid(lastLine(stdout.Bytes()))
	default:
		return -1, Answer{}, false
	}
}

func withoutSession(env []string) []string {
	kept := env[:0:0]
	for _, entry := range env {
		if !strings.HasPrefix(entry, Env+"=") {
			kept = append(kept, entry)
		}
	}
	return kept
}

// lastLine is the line a --json command answers on.
func lastLine(stdout []byte) []byte {
	lines := strings.Split(strings.TrimSpace(string(stdout)), "\n")
	return []byte(lines[len(lines)-1])
}

func lastAnswer(stdout []byte) Answer {
	var answer Answer
	if json.Unmarshal(lastLine(stdout), &answer) != nil {
		return Answer{}
	}
	return answer
}

// keeperEnv is the keeper's environment. It never names a pipe's audit descriptor: in a keeper that number is the
// session's lock. A keeper started from a pipe keeps the pipe's mark under PipeKeeper's value, not the pipe's id.
func keeperEnv(base []string) []string {
	piped := false
	kept := slices.DeleteFunc(slices.Clone(base), func(entry string) bool {
		name, value, _ := strings.Cut(entry, "=")
		piped = piped || (name == PipeEnv && value != "")
		return name == PipeEnv || name == PipeAuditEnv
	})
	if piped {
		kept = append(kept, PipeEnv+"="+PipeKeeper)
	}
	return kept
}

// systemdRun is systemd's own client; a variable so a test can stand in for it.
var systemdRun = "/usr/bin/systemd-run" //nolint:gochecknoglobals // replaced in tests only

// keeperArgv is what starts the keeper. A pipe's keeper (keeperEnv marked it) is started from the member's MCP broker
// unit, which ends everything in its cgroup when it stops or restarts, so it goes into a scope of the member's own systemd
// manager. A scope keeps the process, its environment and its descriptors (the keeper lock); only the cgroup changes.
func keeperArgv(env []string, client string, id ID) []string {
	argv := []string{client, KeeperCommand, string(id)}
	if !slices.Contains(env, PipeEnv+"="+PipeKeeper) {
		return argv
	}
	return append([]string{systemdRun, "--user", "--scope", "--quiet", "--collect", "--description=frostline session keeper", "--"}, argv...)
}

// StartKeeper starts one keeper per session: the front's own executable running KeeperCommand in its own session,
// holding the keeper lock so a second start does nothing. It reports whether it started one.
func (s *Store) StartKeeper(ctx context.Context, id ID, client string) (bool, error) {
	return s.startKeeper(ctx, id, client, nil)
}

// keeperLock takes session id's keeper lock, which a running keeper holds; nil when one does.
func (s *Store) keeperLock(id ID) (*os.File, error) {
	if !Valid(string(id)) {
		return nil, refuse("invalid session id")
	}
	if err := s.ensureRoot(); err != nil {
		return nil, err
	}
	lock, err := os.OpenFile(filepath.Join(s.root, string(id)+".keeper.lock"), os.O_CREATE|os.O_RDWR|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return nil, fmt.Errorf("open the keeper lock: %w", err)
	}
	if err := syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil { // #nosec G115 -- a descriptor fits in int
		_ = lock.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, nil //nolint:nilnil // a keeper runs
		}
		return nil, fmt.Errorf("lock the keeper: %w", err)
	}
	return lock, nil
}

// startKeeper is StartKeeper with what runs under the keeper lock before the keeper starts.
func (s *Store) startKeeper(ctx context.Context, id ID, client string, first func() error) (bool, error) {
	lock, err := s.keeperLock(id)
	if err != nil || lock == nil {
		return false, err
	}
	defer func() { _ = lock.Close() }()
	if first != nil {
		if err := first(); err != nil {
			return false, err
		}
	}
	// The keeper outlives this process: it is released, never waited for or cancelled with the caller.
	env := keeperEnv(os.Environ())
	argv := keeperArgv(env, client, id)
	command := exec.CommandContext(context.WithoutCancel(ctx), argv[0], argv[1:]...) // #nosec G204 -- the front starts its own keeper entry
	command.ExtraFiles = []*os.File{lock}
	command.Env = env
	command.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	// The keeper and its teardown run from "/": the folder it was started in may be gone by the time it acts (the MCP
	// broker removes a session's folder when the session ends), and a front in a deleted folder fails before it calls the
	// box, which left a served session's device up for good.
	command.Dir = "/"
	if err := command.Start(); err != nil {
		return false, fmt.Errorf("start the session keeper: %w", err)
	}
	// Reap the keeper if it ends while this process lives; it keeps running after this process exits.
	go func() { _ = command.Wait() }()
	return true, nil
}

// StartKeepers starts session id's keeper (StartKeeper) and puts back the keepers of the store's other sessions (ReviveKeepers):
// what a connection's start runs. The error is id's own keeper's.
func (s *Store) StartKeepers(ctx context.Context, id ID, client string) error {
	started, err := s.StartKeeper(ctx, id, client)
	if err == nil && !started {
		go s.retryKeeper(ctx, id, client)
	}
	s.ReviveKeepers(ctx, client, id)
	return err
}

// keeperRetry is how long after a start that found the keeper lock taken it is tried once more.
const keeperRetry = time.Second

// retryKeeper starts session id's keeper once more while its connection lives. The lock is usually held by the keeper that
// runs, and then nothing happens; but the daily pass (Expire) holds it while it looks at or ends a session, and a
// reconnect at that moment would be left with no keeper.
func (s *Store) retryKeeper(ctx context.Context, id ID, client string) {
	select {
	case <-ctx.Done():
		return
	case <-time.After(keeperRetry):
	}
	if record := s.Read(id); record != nil {
		if live, _ := Connected(record); live {
			_, _ = s.StartKeeper(ctx, id, client) // as the first try: the next start of the account puts a missing one back
		}
	}
}

// ReviveKeepers starts the keeper of every session in this store's folder that has a connection to watch and no keeper
// running (its keeper lock is free), but id's, which the caller starts itself: a keeper ends after a day (the front's
// lifetime for it) and with the box, while a kept session's hold lasts KeepHoldSeconds, so every `frostline mcp` start of
// the account puts each session's keeper back and a session that left is still ended when its grace or hold is over. It
// says how many it started; a keeper that cannot start is left for the next start.
func (s *Store) ReviveKeepers(ctx context.Context, client string, id ID) int {
	started := 0
	for _, other := range s.watchable() {
		if other == id {
			continue
		}
		if ok, startErr := s.startKeeper(ctx, other, client, func() error { return s.markUnseen(other) }); ok && startErr == nil {
			started++
		}
	}
	return started
}

// watchable are the sessions of the store's folder with a connection to watch from this PID namespace. A CLI session (no
// connection) ends only by its end, and a record that cannot be read is kept.
func (s *Store) watchable() []ID {
	entries, err := os.ReadDir(s.root)
	if err != nil {
		return nil
	}
	own := pidNamespace(os.Getpid())
	var ids []ID
	for _, entry := range entries {
		name, isRecord := strings.CutSuffix(entry.Name(), ".json")
		if !isRecord || !Valid(name) {
			continue
		}
		if record := s.Read(ID(name)); record != nil && record.PID > 0 && (record.PIDNS == "" || record.PIDNS == own) {
			ids = append(ids, ID(name))
		}
	}
	return ids
}

// markUnseen records a departure no keeper saw: the connection is gone and nobody wrote when. The caller holds the keeper
// lock, so the session's own keeper is not running; when it left is what the connection said, else now, and the session is
// held as long as a kept one (Record.Unseen): its client may only be late, after a restart of the box.
func (s *Store) markUnseen(id ID) error {
	unlock, err := s.Lock(id)
	if err != nil {
		return err
	}
	defer unlock()
	record := s.Read(id)
	if record == nil || record.GoneAt != nil {
		return nil
	}
	if live, watched := Connected(record); live || !watched {
		return nil
	}
	gone := goneSince(record, roundSeconds(s.now()))
	record.GoneAt, record.Unseen = &gone, true
	_, err = s.write(record)
	return err
}

// Expire ends, in the account's every folder (the base and each scope), the sessions whose connection is gone, whose
// grace is over and that no keeper watches: a keeper ends after a day and with the box, and only a `frostline mcp` start of
// the same scope revives it. It runs the keeper's own end under the keeper lock, starts no process that outlives it, and
// waits for no session; one not yet due is marked (markUnseen) and left. It says how many it ended.
func (s *Store) Expire(ctx context.Context, teardown Teardown) (ended int, err error) {
	var failed []error
	for _, dir := range s.folders() {
		folder := s.in(dir)
		down := teardown
		if dir != s.base {
			down.Scope = filepath.Base(dir)
		}
		for _, id := range folder.watchable() {
			if ctx.Err() != nil {
				return ended, ctx.Err()
			}
			done, expireErr := folder.expire(ctx, id, down)
			if done {
				ended++
			}
			if expireErr != nil {
				failed = append(failed, fmt.Errorf("session %s: %w", id, expireErr))
			}
		}
	}
	return ended, errors.Join(failed...)
}

// expire ends session id if no keeper watches it and its grace is over.
func (s *Store) expire(ctx context.Context, id ID, teardown Teardown) (bool, error) {
	if record := s.Read(id); record == nil {
		return false, nil
	} else if live, _ := Connected(record); live {
		return false, nil // its lock is not touched: the connection may be taking it for its keeper right now
	}
	lock, err := s.keeperLock(id)
	if err != nil || lock == nil {
		return false, err
	}
	defer func() { _ = lock.Close() }()
	if err := s.markUnseen(id); err != nil {
		return false, err
	}
	record := s.Read(id)
	if record == nil || record.GoneAt == nil || roundSeconds(s.now())-*record.GoneAt < record.Grace() {
		return false, nil
	}
	keeper := Keeper{Store: s, Teardown: teardown, Clock: s.now}
	return keeper.leave(ctx, id)
}

// errDownUnfinished keeps a session whose device's down did not finish, so it can be retried.
var errDownUnfinished = errors.New("the device's down did not finish; the session is kept")

// Stop says why a keeper stopped.
type Stop string

// Keeper outcomes.
const (
	StopLeft  Stop = "left"  // the connection was gone for the grace (a kept session's: KeepHoldSeconds): the session ended
	StopEnded Stop = "ended" // the record went (session end)
	StopCLI   Stop = "cli"   // no connection to watch: only session end ends it
	// StopUnreadable is a record the keeper cannot read: it is kept, never taken for an ended session (REVIEW-2017 K3).
	StopUnreadable Stop = "unreadable"
)

// Keeper watches one session's connection.
type Keeper struct {
	Store *Store
	Clock func() time.Time
	// Await blocks until something the keeper decides on may have changed: the connection's process exits (live), the
	// session's record changes (a reconnect, keep or end), the deadline passes (the end of the grace; the zero time is no
	// deadline) or ctx ends. Nil is the kernel's: a pidfd, an inotify watch of the sessions folder and a deadline.
	Await    func(ctx context.Context, record *Record, live bool, deadline time.Time) error
	Teardown Teardown
}

// Run waits while the connection lives; when it has been gone for the grace, it tears down and ends the session.
func (k *Keeper) Run(ctx context.Context, id ID) (Stop, error) {
	clock, await := k.Clock, k.Await
	if clock == nil {
		clock = time.Now
	}
	if await == nil {
		watcher := newWatcher(k.Store.Root())
		defer watcher.close()
		await = watcher.await
	}
	for {
		if err := ctx.Err(); err != nil {
			return "", err
		}
		record := k.Store.Read(id)
		switch {
		case record == nil && k.Store.Has(id):
			k.Teardown.say(fmt.Sprintf("session %s: its record cannot be read; the keeper keeps it and stops nothing (frostline mcp --session %s, or remove it)", id, id))
			return StopUnreadable, nil
		case record == nil:
			return StopEnded, nil
		}
		live, watched := Connected(record)
		if !watched {
			return StopCLI, nil
		}
		now := roundSeconds(clock())
		switch {
		case live && record.GoneAt != nil:
			if _, err := k.Store.Update(id, func(r *Record) { r.GoneAt = nil }); err != nil {
				return "", err
			}
			continue // the record is changed: decide again on it, do not wait for the change to be told
		case !live && record.GoneAt == nil:
			gone := goneSince(record, now)
			if _, err := k.Store.Update(id, func(r *Record) { r.GoneAt = &gone }); err != nil {
				return "", err
			}
			continue
		case !live && now-*record.GoneAt >= record.Grace():
			left, err := k.leave(ctx, id)
			if err != nil {
				return "", err
			}
			if left {
				return StopLeft, nil
			}
		}
		var deadline time.Time
		if !live && record.GoneAt != nil {
			deadline = graceEnd(record)
		}
		if err := await(ctx, record, live, deadline); err != nil {
			return "", err
		}
	}
}

// graceEnd is the Unix time at which a connection that has been gone since record.GoneAt has been gone for the grace.
func graceEnd(record *Record) time.Time {
	end := *record.GoneAt + record.Grace()
	return time.Unix(int64(end), int64((end-float64(int64(end)))*1e9))
}

// now is the keeper's clock.
func (k *Keeper) now() time.Time {
	if k.Clock != nil {
		return k.Clock()
	}
	return time.Now()
}

// leave tears the session down under its lock, unless a reconnect won in this instant.
func (k *Keeper) leave(ctx context.Context, id ID) (bool, error) {
	unlock, err := k.Store.Lock(id)
	if err != nil {
		return false, err
	}
	defer unlock()
	again := k.Store.Read(id)
	if again == nil || again.GoneAt == nil || roundSeconds(k.now())-*again.GoneAt < again.Grace() {
		return false, nil // ended, reconnected, or made a kept session (a longer grace) since the keeper decided
	}
	if live, _ := Connected(again); live {
		return false, nil
	}
	why := fmt.Sprintf("session keeper: agent session %s left (connection gone since %s)", id, pythonFloat(*again.GoneAt))
	// The keeper's lifetime applies between polls, never in the middle of a down.
	_, _, finished, cleared := k.Teardown.Down(context.WithoutCancel(ctx), again, again.GoneAt, why)
	if !finished {
		return false, errDownUnfinished
	}
	if !k.Teardown.DownStarted(context.WithoutCancel(ctx), again, why) {
		return false, errDownUnfinished
	}
	k.Store.End(id)
	if again.Anon && cleared {
		k.Store.Unbind(id) // nothing keyed by the anonymous id is left
	}
	return true, nil
}

// goneSince is when the connection left: the moment it said so itself, else now.
func goneSince(record *Record, now float64) float64 {
	if record.LeftAt != nil && record.LeftPID == record.PID {
		return roundMillis(min(*record.LeftAt, now))
	}
	return roundMillis(now)
}

func roundMillis(seconds float64) float64 {
	return float64(int64(seconds*1000+0.5)) / 1000
}

// pythonFloat prints a float as Python's str does for the magnitudes of Unix times.
func pythonFloat(f float64) string {
	text := strconv.FormatFloat(f, 'f', -1, 64)
	if !strings.Contains(text, ".") {
		text += ".0"
	}
	return text
}
