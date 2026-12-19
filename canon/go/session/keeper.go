package session

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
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
	for i := range record.Devices {
		started := &record.Devices[i]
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
// what a connection's start runs. An unused session (Record.Unused) gets no keeper until its first tool call (Use). The error
// is id's own keeper's.
func (s *Store) StartKeepers(ctx context.Context, id ID, client string) error {
	var err error
	if record := s.Read(id); record == nil || !record.Unused {
		err = s.startOwnKeeper(ctx, id, client)
	}
	s.ReviveKeepers(ctx, client, id)
	return err
}

// startOwnKeeper starts the keeper of the caller's own session, and tries once more later if the lock was taken.
func (s *Store) startOwnKeeper(ctx context.Context, id ID, client string) error {
	started, err := s.StartKeeper(ctx, id, client)
	if err == nil && !started {
		go s.retryKeeper(ctx, id, client)
	}
	return err
}

// Use is what an MCP connection runs before its execute reaches the box (the core marks the rest at each launch: MarkUsed). An
// unused session (Record.Unused) becomes a used
// one and, if it has a connection to watch, gets its keeper, which starts before the call runs so a device it starts is stopped
// when the connection goes. A used session, or one with no record, is left as it is. first says it was unused; err is a record
// that could not be marked used (the call must not run: an unused record is ended without a teardown); keeperErr is a keeper
// that could not start (the call runs, as it does when a keeper cannot start with the session).
func (s *Store) Use(ctx context.Context, id ID, client string) (first bool, keeperErr, err error) {
	if record := s.Read(id); record == nil || !record.Unused { // every call of a used session: a read, no lock, no write
		return false, nil, nil
	}
	unlock, err := s.Lock(id)
	if err != nil {
		return false, nil, err
	}
	record := s.Read(id)
	if record == nil || !record.Unused {
		unlock()
		return false, nil, nil
	}
	record.Unused = false
	_, err = s.write(record)
	unlock()
	if err != nil {
		return false, nil, err
	}
	if record.PID > 0 {
		keeperErr = s.startOwnKeeper(ctx, id, client)
	}
	return true, keeperErr, nil
}

// Resume writes session id's record again for the live connection that started it, when it is gone: another connection of a
// named session that left unused ended it (LeaveUnused) while this one still served.
func (s *Store) Resume(id ID, anonymous bool, options StartOptions) (*Record, error) {
	return s.start(id, !anonymous, options)
}

// LeaveUnused ends session id as its connection PID leaves, when no connection of it ran a tool: nothing of it is up and no
// data of it saved, so it needs no keeper and no teardown. A session a keeper watches, a used one, or one a newer connection
// took over is left to its keeper. It reports whether it ended the session.
func (s *Store) LeaveUnused(id ID, pid int) (bool, error) {
	lock, err := s.keeperLock(id)
	if err != nil || lock == nil {
		return false, err
	}
	defer func() { _ = lock.Close() }()
	return s.endUnused(id, func(record *Record) bool { return record.PID == pid })
}

// settleUnused looks at session id under its keeper lock, which the caller holds: an unused session needs no keeper, and one
// whose connection is gone is ended. It reports whether the session was unused (then no keeper is started for it) and whether
// it ended it.
func (s *Store) settleUnused(id ID) (unused, ended bool, err error) {
	ended, err = s.endUnused(id, func(record *Record) bool { // asked only of an unused record
		unused = true
		live, watched := Connected(record)
		return watched && !live
	})
	return unused, ended, err
}

// endUnused ends session id if it is unused and gone says its connection is gone. The caller holds the keeper lock.
func (s *Store) endUnused(id ID, gone func(*Record) bool) (bool, error) {
	unlock, err := s.Lock(id)
	if err != nil {
		return false, err
	}
	defer unlock()
	record := s.Read(id)
	// A claimed device or a device of another name (up --device auto) says something ran, whatever the mark says.
	if record == nil || !record.Unused || len(record.Devices) > 0 || record.DeviceName() != DeviceOf(id) || !gone(record) {
		return false, nil
	}
	if !record.Anon { // an anonymous id is one no person can name in an up
		s.markEnded(id) // before the record goes: a launch that finds no record finds the mark (MarkUsed)
	}
	if !s.End(id) {
		return false, nil
	}
	if record.Anon {
		s.Unbind(id) // nothing keyed by the anonymous id was ever made
	}
	return true, nil
}

// endedHold is how long an unused end refuses a launch of its session's a-ID (ErrSessionEnded): a launch racing the end (the
// connection leaving as a person's up starts) would start a device nothing stops. Later, an a-ID with no record launches as any
// device of a person's does (a racing up and a deliberate one cannot be told apart; a minute covers the race).
const endedHold = time.Minute

func (s *Store) endedPath(id ID) string { return filepath.Join(s.root, "."+string(id)+".ended") }

// markEnded notes that session id ended unused, now. The mark is written whole to a file of its own (O_EXCL, never one that was
// there: a hard link at the mark is not written through) and renamed into place, so no reader (a launch, the expire pass) ever
// sees one half written.
func (s *Store) markEnded(id ID) {
	temp := s.endedPath(id) + "." + strconv.Itoa(os.Getpid()) + ".tmp"
	_ = os.Remove(temp)                                                                                           // one a killed end of this pid left
	file, err := os.OpenFile(temp, os.O_CREATE|os.O_EXCL|os.O_WRONLY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600) // #nosec G304 -- a valid id in the account's own session folder
	if err != nil {
		return // no mark: the end goes on, and only a launch racing it is not refused
	}
	_, err = file.WriteString(strconv.FormatInt(s.now().Unix(), 10))
	if err == nil {
		err = file.Sync()
	}
	if closeErr := file.Close(); err == nil {
		err = closeErr
	}
	if err != nil || os.Rename(temp, s.endedPath(id)) != nil {
		_ = os.Remove(temp)
	}
}

// openMark opens session id's mark to read, never blocking (a FIFO in its place) and only as a regular file of the account's own.
func (s *Store) openMark(id ID) (*os.File, error) {
	file, err := os.OpenFile(s.endedPath(id), os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, err //nolint:wrapcheck // the caller only asks whether there is one
	}
	if info, statErr := file.Stat(); statErr == nil && info.Mode().IsRegular() {
		if stat, ok := info.Sys().(*syscall.Stat_t); ok && int(stat.Uid) == s.uid {
			return file, nil
		}
	}
	_ = file.Close()
	return nil, os.ErrInvalid
}

// endedAgo says how long ago session id ended unused, and whether that is within endedHold.
func (s *Store) endedAgo(id ID) (time.Duration, bool) {
	file, err := s.openMark(id)
	if err != nil {
		return 0, false
	}
	defer func() { _ = file.Close() }()
	data, err := io.ReadAll(io.LimitReader(file, 32))
	if err != nil {
		return 0, false
	}
	at, err := strconv.ParseInt(strings.TrimSpace(string(data)), 10, 64)
	if err != nil {
		return 0, false
	}
	ago := s.now().Sub(time.Unix(at, 0))
	return ago, ago >= 0 && ago < endedHold
}

// dropEndedMarks removes the marks older than endedHold.
func (s *Store) dropEndedMarks() {
	entries, err := os.ReadDir(s.root)
	if err != nil {
		return
	}
	for _, entry := range entries {
		if strings.HasPrefix(entry.Name(), ".") && strings.HasSuffix(entry.Name(), ".tmp") && strings.Contains(entry.Name(), ".ended.") {
			if info, infoErr := entry.Info(); infoErr == nil && s.now().Sub(info.ModTime()) > endedHold {
				_ = os.Remove(filepath.Join(s.root, entry.Name())) // a mark an end killed mid-write left
			}
			continue
		}
		name, ok := strings.CutSuffix(entry.Name(), ".ended")
		id := ID(strings.TrimPrefix(name, "."))
		if !ok || !strings.HasPrefix(name, ".") || !Valid(string(id)) {
			continue
		}
		if _, fresh := s.endedAgo(id); !fresh {
			_ = os.Remove(s.endedPath(id))
		}
	}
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

// errNoKeeper is a session that needs no keeper: an unused one (settleUnused).
var errNoKeeper = errors.New("an unused session has no keeper")

// ReviveKeepers starts the keeper of every session in this store's folder that has a connection to watch and no keeper
// running (its keeper lock is free), but id's, which the caller starts itself: a keeper ends after a day (the front's
// lifetime for it) and with the box, while a kept session's hold lasts KeepHoldSeconds, so every `frostline mcp` start of
// the account puts each session's keeper back and a session that left is still ended when its grace or hold is over. An unused
// session gets none: it is ended at once if its connection is gone (settleUnused). It says how many it started; a keeper that
// cannot start is left for the next start.
func (s *Store) ReviveKeepers(ctx context.Context, client string, id ID) int {
	started := 0
	for _, other := range s.watchable() {
		if other == id {
			continue
		}
		ok, startErr := s.startKeeper(ctx, other, client, func() error {
			if unused, _, err := s.settleUnused(other); err != nil || unused {
				return cmp.Or(err, errNoKeeper)
			}
			return s.markUnseen(other)
		})
		if ok && startErr == nil {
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
		folder.dropEndedMarks()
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
	if unused, ended, err := s.settleUnused(id); err != nil || unused {
		return ended, err
	}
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
