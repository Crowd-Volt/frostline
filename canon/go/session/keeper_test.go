//go:build linux

package session

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"testing"
	"time"
)

const fakeFront = `#!/bin/sh
printf '%s\n' "$*" >> "$FAKE_LOG"
printf 'session=%s\n' "$FROSTLINE_SESSION" >> "$FAKE_LOG.env"
printf 'scope=%s\n' "$FROSTLINE_SESSION_SCOPE" >> "$FAKE_LOG.scope"
if [ -n "$FAKE_NOT_CURRENT" ] && [ "$2" = "$FAKE_NOT_CURRENT" ] && [ "$3" = "down" ]; then echo '{"ok": true, "cmd": "down", "already": true, "not_current": true, "current": "person-1"}'; exit 0; fi
if [ -n "$FAKE_ANSWER" ]; then printf '%s\n' "$FAKE_ANSWER"; else echo '{"ok": true, "cmd": "down"}'; fi
`

func testStore(t *testing.T) *Store {
	t.Helper()
	store, err := Open(func(key string) string {
		if key == "FROSTLINE_STATE" {
			return t.TempDir()
		}
		return ""
	})
	if err != nil {
		t.Fatal(err)
	}
	return store
}

func fakeTeardown(t *testing.T) (Teardown, string) {
	t.Helper()
	dir := t.TempDir()
	front := filepath.Join(dir, "frostline")
	err := os.WriteFile(front, []byte(fakeFront), 0o700) // #nosec G306 -- a test executable
	if err != nil {
		t.Fatal(err)
	}
	log := filepath.Join(dir, "calls.log")
	t.Setenv("FAKE_LOG", log)
	return Teardown{Client: front}, log
}

// fakeClock advances only when the keeper waits: to the deadline it was given, or by a second when it had none.
type fakeClock struct{ now time.Time }

func (c *fakeClock) Now() time.Time { return c.now }
func (c *fakeClock) Await(_ context.Context, _ *Record, _ bool, deadline time.Time) error {
	if deadline.After(c.now) {
		c.now = deadline
	} else {
		c.now = c.now.Add(time.Second)
	}
	return nil
}

func TestKeeperTearsDownAfterTheGrace(t *testing.T) {
	store := testStore(t)
	teardown, log := fakeTeardown(t)
	child := exec.CommandContext(t.Context(), "sleep", "30")
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	grace := 5
	record, err := store.StartAnonymous(StartOptions{Kind: KindMCP, PID: child.Process.Pid, Grace: &grace})
	if err != nil {
		t.Fatal(err)
	}
	if live, watched := Connected(record); !live || !watched {
		t.Fatalf("live connection not seen: %+v", record)
	}
	_ = child.Process.Kill()
	_ = child.Wait()
	if err = store.MarkLeft(record.ID, child.Process.Pid); err != nil {
		t.Fatal(err)
	}
	clock := &fakeClock{now: time.Unix(1_800_000_000, 0)}
	keeper := Keeper{Store: store, Teardown: teardown, Clock: clock.Now, Await: clock.Await}
	stop, err := keeper.Run(context.Background(), record.ID)
	if err != nil || stop != StopLeft {
		t.Fatalf("keeper stopped with %q, %v", stop, err)
	}
	if store.Read(record.ID) != nil {
		t.Fatal("the session outlived its keeper's teardown")
	}
	if _, found, _ := store.binding(record.ID); found {
		t.Error("the anonymous id stayed bound after its data was cleared") // REVIEW-2008b L5: nothing of it is left to inherit
	}
	calls, _ := os.ReadFile(log) // #nosec G304 -- test file
	lines := strings.Split(strings.TrimSpace(string(calls)), "\n")
	if len(lines) != 2 || !strings.Contains(lines[0], "--device "+record.Device+" down --json --why session keeper: agent session "+string(record.ID)+" left") ||
		!strings.Contains(lines[0], "--started-before ") || !strings.Contains(lines[1], "state clear --all --json") {
		t.Fatalf("teardown calls %q", lines)
	}
}

func TestKeeperStopsForEndedAndUnwatchedSessions(t *testing.T) {
	store := testStore(t)
	teardown, _ := fakeTeardown(t)
	keeper := Keeper{Store: store, Teardown: teardown, Await: func(context.Context, *Record, bool, time.Time) error { return nil }}
	if stop, _ := keeper.Run(context.Background(), "gone1"); stop != StopEnded {
		t.Fatalf("missing session: %q", stop)
	}
	if _, err := store.Start("cli1", StartOptions{Kind: KindMCP}); err != nil {
		t.Fatal(err)
	}
	if stop, _ := keeper.Run(context.Background(), "cli1"); stop != StopCLI {
		t.Fatalf("cli session: %q", stop)
	}
	// REVIEW-2017 K3: a record the keeper cannot read is reported and kept, never taken for an ended session
	if err := os.WriteFile(store.path("bad1"), []byte("{not json"), 0o600); err != nil {
		t.Fatal(err)
	}
	if stop, _ := keeper.Run(context.Background(), "bad1"); stop != StopUnreadable || !store.Has("bad1") {
		t.Fatalf("unreadable session: %q", stop)
	}
}

func TestKeeperClearsGoneWhenTheConnectionIsBack(t *testing.T) {
	store := testStore(t)
	teardown, _ := fakeTeardown(t)
	record, err := store.Start("back1", StartOptions{Kind: KindMCP, PID: os.Getpid()})
	if err != nil {
		t.Fatal(err)
	}
	gone := 1.0
	if _, err := store.Update(record.ID, func(r *Record) { r.GoneAt = &gone }); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	keeper := Keeper{Store: store, Teardown: teardown, Await: func(context.Context, *Record, bool, time.Time) error { cancel(); return nil }}
	if _, err := keeper.Run(ctx, record.ID); err == nil {
		t.Fatal("the keeper did not stop on cancellation")
	}
	if again := store.Read(record.ID); again == nil || again.GoneAt != nil {
		t.Fatalf("gone_at not cleared for a live connection: %+v", again)
	}
}

func TestStoreRefusesOtherOwnersAndBadInput(t *testing.T) {
	store := testStore(t)
	if _, err := store.Start("bad_name", StartOptions{}); err == nil {
		t.Fatal("bad session name accepted")
	}
	low := 2
	if _, err := store.Start("", StartOptions{Grace: &low}); err == nil {
		t.Fatal("grace below the minimum accepted")
	}
	if store.Read("../x") != nil {
		t.Fatal("path-like id read")
	}
	if err := os.MkdirAll(store.Root(), 0o700); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(store.Root(), "ln1.json")
	if err := os.Symlink("/etc/hostname", link); err != nil {
		t.Fatal(err)
	}
	if store.Read("ln1") != nil {
		t.Fatal("a symlinked record was read")
	}
}

// goneRecord makes a session whose connection has been gone since goneAt, past any grace.
func goneRecord(t *testing.T, store *Store, anonymous bool, goneAt float64) *Record {
	t.Helper()
	child := exec.CommandContext(t.Context(), "true")
	if err := child.Run(); err != nil {
		t.Fatal(err)
	}
	options := StartOptions{Kind: KindMCP, PID: child.Process.Pid}
	var record *Record
	var err error
	if anonymous {
		record, err = store.StartAnonymous(options)
	} else {
		record, err = store.Start("named1", options)
	}
	if err != nil {
		t.Fatal(err)
	}
	if _, err = store.Update(record.ID, func(r *Record) { r.GoneAt, r.Unused = &goneAt, false }); err != nil {
		t.Fatal(err)
	}
	return record
}

func runKeeperOnce(t *testing.T, store *Store, teardown Teardown, id ID, await func(context.Context, *Record, bool, time.Time) error) (Stop, error) {
	t.Helper()
	clock := &fakeClock{now: time.Unix(1_800_000_000, 0)}
	if await == nil {
		await = clock.Await
	}
	keeper := Keeper{Store: store, Teardown: teardown, Clock: clock.Now, Await: await}
	return keeper.Run(context.Background(), id)
}

func readCalls(t *testing.T, log string) []string {
	t.Helper()
	data, err := os.ReadFile(log) // #nosec G304 -- test file
	if err != nil {
		return nil
	}
	return strings.Split(strings.TrimSpace(string(data)), "\n")
}

// TestKeeperProtectsANewerSession covers the guards for a session that began after the connection left: the exact
// --started-before bound, no data clear when a newer caller already runs there, and nothing more when another session
// runs on the device.
func TestKeeperProtectsANewerSession(t *testing.T) {
	for _, c := range []struct {
		answer    string
		said      string
		clears    bool
		anonymous bool
	}{
		{answer: `{"ok": true}`, clears: true, anonymous: true},
		{answer: `{"ok": true}`, clears: false, anonymous: false},
		{answer: `{"ok": true, "already": true}`, clears: false, anonymous: true},
		{answer: `{"ok": false, "error": "no-session"}`, clears: false, anonymous: true},
		{answer: `{"ok": true, "not_current": true, "current": "newer9"}`, clears: false, anonymous: true, said: "runs session newer9"},
		{answer: `{"ok": true, "superseded_by": "newer8"}`, clears: false, anonymous: true, said: "runs session newer8"},
	} {
		store := testStore(t)
		teardown, log := fakeTeardown(t)
		t.Setenv("FAKE_ANSWER", c.answer)
		var said []string
		teardown.Say = func(line string) { said = append(said, line) }
		record := goneRecord(t, store, c.anonymous, 1_799_999_000.123)
		if stop, err := runKeeperOnce(t, store, teardown, record.ID, nil); err != nil || stop != StopLeft {
			t.Fatalf("%s: keeper %q %v", c.answer, stop, err)
		}
		calls := readCalls(t, log)
		if len(calls) == 0 || !strings.HasSuffix(calls[0], " --started-before 1799999000.123") {
			t.Fatalf("%s: down call %q", c.answer, calls)
		}
		if cleared := len(calls) == 2 && strings.Contains(calls[1], "state clear --all"); cleared != c.clears || len(calls) > 2 {
			t.Errorf("%s: calls %q, want state clear %t", c.answer, calls, c.clears)
		}
		if c.said != "" && (len(said) != 1 || !strings.Contains(said[0], c.said)) {
			t.Errorf("%s: said %q", c.answer, said)
		}
	}
}

// TestKeeperYieldsToAReconnect: a reconnect that wins the record lock keeps the session; no down runs.
func TestKeeperYieldsToAReconnect(t *testing.T) {
	store := testStore(t)
	teardown, log := fakeTeardown(t)
	record := goneRecord(t, store, true, 1_799_999_000)
	stop := errors.New("the test's last wait")
	keeper := Keeper{Store: store, Teardown: teardown, Clock: func() time.Time { return time.Unix(1_800_000_000, 0) },
		Await: func(context.Context, *Record, bool, time.Time) error { return stop }}
	// The keeper sees the connection gone past the grace and waits for the record lock; the reconnect writes a live
	// connection under that lock first. The keeper must re-read and leave the session alone.
	unlock, err := store.Lock(record.ID)
	if err != nil {
		t.Fatal(err)
	}
	go func() {
		time.Sleep(50 * time.Millisecond)
		again := store.Read(record.ID)
		again.PID = os.Getpid()
		if _, started, ok := processStat(os.Getpid()); ok {
			again.PIDStart = &started
		}
		if _, writeErr := store.write(again); writeErr != nil {
			t.Error(writeErr)
		}
		unlock()
	}()
	if got, err := keeper.Run(context.Background(), record.ID); !errors.Is(err, stop) {
		t.Fatalf("keeper %q %v: it did not wait on the reconnected session", got, err)
	}
	if calls := readCalls(t, log); len(calls) != 0 {
		t.Fatalf("a reconnected session was torn down: %q", calls)
	}
	if store.Read(record.ID) == nil {
		t.Fatal("a reconnected session was ended")
	}
}

// TestKeeperKeepsTheSessionWhenTheDownDoesNotFinish: a down that cannot run leaves the record for a retry.
func TestKeeperKeepsTheSessionWhenTheDownDoesNotFinish(t *testing.T) {
	store := testStore(t)
	record := goneRecord(t, store, true, 1_799_999_000)
	teardown := Teardown{Client: filepath.Join(t.TempDir(), "missing-front")}
	if _, err := runKeeperOnce(t, store, teardown, record.ID, nil); err == nil {
		t.Fatal("an unfinished down was reported as left")
	}
	if store.Read(record.ID) == nil {
		t.Fatal("the session was ended although its down never ran")
	}
}

// A keeper started from a pipe keeps the pipe's mark, under its own value, and never the audit descriptor's name. It also
// goes through systemd-run into a scope of the member's own manager, with its lock still open: the MCP broker's unit ends
// everything in its cgroup when it stops.
func TestStartedKeeperGetsACleanEnvironment(t *testing.T) {
	for name, c := range map[string]struct{ mark, want string }{
		"from a pipe":  {"pipe-id", PipeEnv + "=" + PipeKeeper + "\n"},
		"from a shell": {"", ""},
	} {
		t.Run(name, func(t *testing.T) {
			dir := t.TempDir()
			front, seen := filepath.Join(dir, "frostline"), filepath.Join(dir, "env")
			script := "#!/bin/sh\npwd -P > " + filepath.Join(dir, "cwd") + "\nenv | grep -E '^(FROSTLINE_SERVE_PIPE|KEPT)' | sort > " + seen + ".new\nmv " + seen + ".new " + seen + "\n"
			if err := os.WriteFile(front, []byte(script), 0o700); err != nil { //nolint:gosec // a test executable
				t.Fatal(err)
			}
			scoped := filepath.Join(dir, "scoped")
			stand := filepath.Join(dir, "systemd-run")
			standScript := "#!/bin/sh\n[ -e /proc/self/fd/3 ] && echo lock-held >> " + scoped + "\necho \"$*\" >> " + scoped + "\nwhile [ \"$1\" != -- ]; do shift; done\nshift\nexec \"$@\"\n"
			if err := os.WriteFile(stand, []byte(standScript), 0o700); err != nil { //nolint:gosec // a test executable
				t.Fatal(err)
			}
			before := systemdRun
			systemdRun = stand
			t.Cleanup(func() { systemdRun = before })
			if c.mark != "" {
				t.Setenv(PipeEnv, c.mark)
			} else {
				t.Setenv(PipeEnv, "")
			}
			t.Setenv(PipeAuditEnv, "3")
			t.Setenv("KEPT", "yes")
			if started, err := testStore(t).StartKeeper(t.Context(), "agent1", front); err != nil || !started {
				t.Fatalf("start: %v %v", started, err)
			}
			var data []byte
			for deadline := time.Now().Add(10 * time.Second); ; time.Sleep(10 * time.Millisecond) {
				var err error
				if data, err = os.ReadFile(seen); err == nil { //nolint:gosec // the test's own file
					break
				}
				if time.Now().After(deadline) {
					t.Fatal("the keeper did not run")
				}
			}
			// it outlives the folder it was started in, which the MCP broker removes when the session ends
			if cwd, err := os.ReadFile(filepath.Join(dir, "cwd")); err != nil || string(cwd) != "/\n" { //nolint:gosec // the test's own file
				t.Fatalf("the keeper runs in %q: %v", cwd, err)
			}
			if want := c.want + "KEPT=yes\n"; string(data) != want {
				t.Fatalf("the keeper's environment:\n%s", data)
			}
			through, err := os.ReadFile(scoped) //nolint:gosec // the test's own file
			if c.mark == "" {
				if err == nil {
					t.Fatalf("a shell's keeper went through systemd-run: %s", through)
				}
				return
			}
			want := "lock-held\n--user --scope --quiet --collect --description=frostline session keeper -- " + front + " " + KeeperCommand + " agent1\n"
			if err != nil || string(through) != want {
				t.Fatalf("a pipe's keeper was started as %q: %v", through, err)
			}
		})
	}
}

// A down that fails without answering (the front died before it reached the box) says nothing about the device: the
// session is kept and its saved data is not cleared under a device that may still be running.
func TestKeeperKeepsTheSessionWhenTheDownFailsWithoutAnAnswer(t *testing.T) {
	store := testStore(t)
	record := goneRecord(t, store, true, 1_799_999_000)
	dir := t.TempDir()
	front, log := filepath.Join(dir, "frostline"), filepath.Join(dir, "calls.log")
	script := "#!/bin/sh\nprintf '%s\\n' \"$*\" >> " + log + "\necho 'frostline: getwd: no such file or directory' >&2\nexit 1\n"
	if err := os.WriteFile(front, []byte(script), 0o700); err != nil { //nolint:gosec // a test executable
		t.Fatal(err)
	}
	if _, err := runKeeperOnce(t, store, Teardown{Client: front}, record.ID, nil); err == nil {
		t.Fatal("a down that answered nothing was reported as left")
	}
	calls, err := os.ReadFile(log) //nolint:gosec // the test's own file
	if err != nil || strings.Count(string(calls), "\n") != 1 || strings.Contains(string(calls), "data clear") {
		t.Fatalf("calls %q: %v", calls, err)
	}
	if store.Read(record.ID) == nil {
		t.Fatal("the session was ended although nothing is known about its device")
	}
}

// TestKeeperWaitsOnEventsNotOnATimer: the keeper's own watcher returns for the connection's exit (a pidfd) and for the end of
// the grace (a deadline), and never for a look on a timer.
func TestKeeperWaitsOnEventsNotOnATimer(t *testing.T) {
	store := testStore(t)
	child := exec.CommandContext(t.Context(), "sleep", "600")
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = child.Wait() })
	record, err := store.StartAnonymous(StartOptions{Kind: KindMCP, PID: child.Process.Pid})
	if err != nil {
		t.Fatal(err)
	}
	watcher := newWatcher(store.Root())
	t.Cleanup(watcher.close)
	if watcher.waiter == nil {
		t.Skip("no inotify instance is left to this user: the keeper looks on a timer then, by design")
	}
	// Neither wait is bounded from above: a loaded runner ended a 1.3 s keeper after 5.96 s (12-04). A look on a timer
	// shows as a wait that returns with nothing to tell, and load cannot make a correct one do that.
	const quiet = watchLook + watchLook/2
	returned := make(chan error, 1)
	go func() { returned <- watcher.await(t.Context(), record, true, time.Time{}) }()
	select {
	case err = <-returned:
		t.Fatalf("the wait on a live connection returned with nothing happening: %v", err)
	case <-time.After(quiet):
	}
	if err = child.Process.Kill(); err != nil {
		t.Fatal(err)
	}
	if err = <-returned; err != nil { // the exit ends it: it has no deadline
		t.Fatal(err)
	}
	deadline := time.Now().Add(quiet)
	if err = watcher.await(t.Context(), record, false, deadline); err != nil {
		t.Fatal(err)
	}
	if early := time.Until(deadline); early > 0 {
		t.Fatalf("the wait for the end of the grace returned %v before it", early)
	}
}

// TestKeeperEndsASessionWhoseConnectionLeft: the real watcher, from a live connection through its grace to the teardown.
func TestKeeperEndsASessionWhoseConnectionLeft(t *testing.T) {
	store := testStore(t)
	teardown, _ := fakeTeardown(t)
	child := exec.CommandContext(t.Context(), "sleep", "0.3")
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	record, err := store.StartAnonymous(StartOptions{Kind: KindMCP, PID: child.Process.Pid})
	if err != nil {
		t.Fatal(err)
	}
	grace := 1 // below the front's own minimum, to keep the test short
	if _, err = store.Update(record.ID, func(r *Record) { r.GraceS = &grace }); err != nil {
		t.Fatal(err)
	}
	go func() { _ = child.Wait() }()
	began := time.Now()
	stop, err := (&Keeper{Store: store, Teardown: teardown}).Run(t.Context(), record.ID)
	if err != nil || stop != StopLeft {
		t.Fatalf("keeper stopped with %q, %v", stop, err)
	}
	if took := time.Since(began); took < time.Duration(grace)*time.Second {
		t.Fatalf("the keeper took %v: the connection has to be gone for the whole grace", took)
	}
}

// TestKeeperSeesAReconnectAtOnce: the connection is back during the grace; the keeper notices when the record is written.
func TestKeeperSeesAReconnectAtOnce(t *testing.T) {
	store := testStore(t)
	teardown, log := fakeTeardown(t)
	record := goneRecord(t, store, true, float64(time.Now().UnixNano())/1e9) // gone just now: well inside the default grace
	go func() {
		time.Sleep(100 * time.Millisecond)
		again := store.Read(record.ID)
		again.PID = os.Getpid()
		if _, started, ok := processStat(os.Getpid()); ok {
			again.PIDStart = &started
		}
		again.GoneAt = nil
		_, _ = store.write(again)
	}()
	ctx, cancel := context.WithTimeout(t.Context(), 600*time.Millisecond)
	defer cancel()
	_, err := (&Keeper{Store: store, Teardown: teardown}).Run(ctx, record.ID)
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("the keeper should still be watching the live connection: %v", err)
	}
	if calls := readCalls(t, log); len(calls) > 0 && calls[0] != "" {
		t.Fatalf("a device went down for a connection that came back: %q", calls)
	}
}

// The teardown's down is the session's own call: it names the session, so the core's custody check (which reads the session on
// every call under an MCP marker) lets it stop the session's own device.
func TestTheTeardownSendsItsOwnSession(t *testing.T) {
	teardown, log := fakeTeardown(t)
	record := &Record{ID: "sessk"}
	if _, _, finished, _ := teardown.Down(t.Context(), record, nil, ""); !finished {
		t.Fatal("the down did not finish")
	}
	seen, err := os.ReadFile(log + ".env") // #nosec G304 -- the test's own file
	if err != nil || strings.TrimSpace(string(seen)) != "session=sessk" {
		t.Fatalf("the teardown's environment: %q %v", seen, err)
	}
}

// The session's end stops the devices its runs started (Record.Devices), as it stops its own, and only then ends the record.
func TestKeeperStopsTheDevicesTheSessionStarted(t *testing.T) {
	store := testStore(t)
	teardown, log := fakeTeardown(t)
	child := exec.CommandContext(t.Context(), "sleep", "30")
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	grace := 5
	record, err := store.Start("sessk", StartOptions{Kind: KindMCP, PID: child.Process.Pid, Grace: &grace})
	if err != nil {
		t.Fatal(err)
	}
	if _, err = store.Update(record.ID, func(r *Record) {
		r.Devices = []Started{{Name: "started-1", Ends: EndsSession, Run: "agent-1-started-1"}, {Name: "started-2", Ends: EndsSession, Run: "agent-2-started-2"},
			{Name: "pending-3", Ends: EndsSession}, {Name: "persons-4", Ends: EndsSession, Run: "agent-4-persons-4", Found: true},
			{Name: "fork-4", Ends: EndsRun, Script: "r-1", Parent: "a-sessk", Run: "agent-4-fork-4"}}
	}); err != nil {
		t.Fatal(err)
	}
	_ = child.Process.Kill()
	_ = child.Wait()
	if err = store.MarkLeft(record.ID, child.Process.Pid); err != nil {
		t.Fatal(err)
	}
	t.Setenv("FAKE_NOT_CURRENT", "started-2") // a person started started-2 again since
	clock := &fakeClock{now: time.Unix(1_800_000_000, 0)}
	keeper := Keeper{Store: store, Teardown: teardown, Clock: clock.Now, Await: clock.Await}
	if stop, err := keeper.Run(context.Background(), record.ID); err != nil || stop != StopLeft {
		t.Fatalf("keeper stopped with %q, %v", stop, err)
	}
	calls, _ := os.ReadFile(log) // #nosec G304 -- test file
	text := string(calls)
	// REVIEW-2008b L2: the saved data of a device the session started goes with the session, never a newer run's
	if !strings.Contains(text, "--device started-1 state clear --all --json") || strings.Contains(text, "--device started-2 state clear") {
		t.Errorf("started devices' data: %q", text)
	}
	// REVIEW-2008c N1: data the device held before the claim (a person's) is never cleared; its run is still downed
	if !strings.Contains(text, "--device persons-4 down") || strings.Contains(text, "--device persons-4 state clear") {
		t.Errorf("a person's data on a device the session started: %q", text)
	}
	if !strings.Contains(text, "--device a-sessk down --json --why session keeper") {
		t.Errorf("no down of a-sessk: %q", text)
	}
	// a run's fork its run's end left up (REVIEW-2028b G6) ends with the session, its run alone
	for device, run := range map[string]string{"started-1": "agent-1-started-1", "started-2": "agent-2-started-2", "fork-4": "agent-4-fork-4"} {
		// REVIEW-2017 K1: only the run the claim's launch made is stopped, never whatever runs on the name now
		if !regexp.MustCompile(`--device ` + device + ` down --json --why session keeper[^\n]*--session ` + run).MatchString(text) {
			t.Errorf("no down of %s's run %s: %q", device, run, text)
		}
	}
	if strings.Contains(text, "pending-3") {
		t.Errorf("a claim with no run was downed: %q", text)
	}
	if store.Read(record.ID) != nil {
		t.Error("the session outlived its teardown")
	}
}

// REVIEW-2008d N4: when a session's connection goes, the data of the devices its runs started stays its own (another agent
// session's state.save or up of them is refused) until its keeper ends it after the grace and clears that data. A `--keep`
// session's keeper never ends it, so its ended runs stay its own while it is away, until it reconnects or a person frees them:
// a person's write of the saved data (Release) or a person's own run of the device.
func TestALeavingSessionsStartedDataStaysItsUntilItsKeeperEndsIt(t *testing.T) {
	store := testStore(t)
	teardown, log := fakeTeardown(t)
	runs := map[string]string{}
	core := store.WithCurrent(func(device string) (string, bool) { return runs[device], false }) // every run ended
	child := exec.CommandContext(t.Context(), "sleep", "30")
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	grace := 40
	for _, start := range []struct {
		id     ID
		device string
		keep   bool
	}{{"sessv", "gw7", false}, {"sessk", "kl7", true}} {
		if _, err := store.Start(start.id, StartOptions{Kind: KindMCP, PID: child.Process.Pid, Grace: &grace, Keep: start.keep}); err != nil {
			t.Fatal(err)
		}
		if err := core.Claim(start.id, start.device, false); err != nil {
			t.Fatal(err)
		}
		runs[start.device] = "agent-1-" + start.device
		if err := core.Launched(start.id, start.device, runs[start.device]); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := store.Start("sessa", StartOptions{Kind: KindMCP, Keep: true, PID: os.Getpid()}); err != nil {
		t.Fatal(err)
	}
	other := core.ForeignTo("sessa")
	if !other("gw7") || !other("kl7") {
		t.Fatal("a connected session's downed devices are not its own")
	}
	_ = child.Process.Kill()
	_ = child.Wait()
	if !other("kl7") || !errors.Is(core.Claim("sessa", "kl7", false), ErrOwned) {
		t.Error("a --keep session disconnected, and another agent session reaches its ended kl7")
	}
	clock := &fakeClock{now: time.Unix(1_800_000_000, 0)}
	waits := 0
	keeper := Keeper{Store: store, Teardown: teardown, Clock: clock.Now, Await: func(ctx context.Context, r *Record, live bool, deadline time.Time) error {
		waits++
		if r.GoneAt == nil || !other("gw7") || !errors.Is(core.Claim("sessa", "gw7", false), ErrOwned) {
			t.Errorf("inside sessv's grace (gone_at %v), another session reaches its gw7", r.GoneAt)
		}
		return clock.Await(ctx, r, live, deadline)
	}}
	if stop, err := keeper.Run(context.Background(), "sessv"); err != nil || stop != StopLeft || waits == 0 {
		t.Fatalf("keeper stopped with %q, %v after %d waits", stop, err, waits)
	}
	calls, _ := os.ReadFile(log) // #nosec G304 -- test file
	if !strings.Contains(string(calls), "--device gw7 state clear") {
		t.Errorf("the keeper did not clear gw7's data: %s", calls)
	}
	if other("gw7") || core.Claim("sessa", "gw7", false) != nil {
		t.Error("gw7 is still held after sessv's keeper ended it")
	}
	if !other("kl7") || !errors.Is(core.Claim("sessa", "kl7", false), ErrOwned) {
		t.Error("kept sessk's kl7 went free while sessk is away: nothing ends a kept session by time")
	}
	if err := core.Release("kl7"); err != nil { // a person cleared or restored kl7's saved data from a shell
		t.Fatal(err)
	}
	if other("kl7") || core.Claim("sessa", "kl7", false) != nil {
		t.Error("a person's write of kl7's data did not free it from kept sessk")
	}
	if _, err := store.Update("sessk", func(r *Record) { // sessk's earlier run of kl8, downed before it left
		r.Devices = []Started{{Name: "kl8", Ends: EndsSession, Run: "agent-1-kl8", Created: r.Created}}
	}); err != nil {
		t.Fatal(err)
	}
	runs["kl8"] = "agent-1-kl8"
	if !other("kl8") {
		t.Fatal("kept sessk's ended kl8 is not its own")
	}
	runs["kl8"] = "agent-2-kl8" // a person ran kl8 from a shell: the person's run, not sessk's
	if other("kl8") {
		t.Error("a person's run of kl8 did not free it from kept sessk")
	}
}

// A `--keep` session's keeper ends it KeepHoldSeconds after its connection went, whatever --grace said: until then its devices
// and the data its runs made stay its own; then it downs them, clears that data and ends the record, as any keeper does. A
// reconnect before the hold ends keeps it.
func TestAKeptSessionsKeeperEndsItAfterItsHold(t *testing.T) {
	store := testStore(t)
	teardown, log := fakeTeardown(t)
	gone := exec.CommandContext(t.Context(), "true")
	if err := gone.Run(); err != nil {
		t.Fatal(err)
	}
	grace := 5
	if _, err := store.Start("kept1", StartOptions{Kind: KindMCP, Keep: true, Grace: &grace, PID: gone.Process.Pid}); err != nil {
		t.Fatal(err)
	}
	runs := map[string]string{"kd1": "agent-1-kd1"}
	core := store.WithCurrent(func(device string) (string, bool) { return runs[device], false })
	if _, err := store.Update("kept1", func(r *Record) {
		r.Devices = []Started{{Name: "kd1", Ends: EndsSession, Run: "agent-1-kd1", Created: r.Created}}
	}); err != nil {
		t.Fatal(err)
	}
	clock := &fakeClock{now: time.Unix(1_800_000_000, 0)}
	var deadlines []time.Time
	keeper := Keeper{Store: store, Teardown: teardown, Clock: clock.Now, Await: func(ctx context.Context, r *Record, live bool, deadline time.Time) error {
		deadlines = append(deadlines, deadline)
		if r.GoneAt != nil && clock.now.Before(deadline) && !core.ForeignTo("other")("kd1") {
			t.Errorf("inside kept1's hold (gone at %v), another session reaches its kd1", *r.GoneAt)
		}
		return clock.Await(ctx, r, live, deadline)
	}}
	stop, err := keeper.Run(context.Background(), "kept1")
	if err != nil || stop != StopLeft {
		t.Fatalf("keeper stopped with %q, %v", stop, err)
	}
	if len(deadlines) == 0 || deadlines[len(deadlines)-1] != time.Unix(1_800_000_000+KeepHoldSeconds, 0) {
		t.Errorf("the hold did not end %d s after the connection went: deadlines %v", KeepHoldSeconds, deadlines)
	}
	calls := strings.Join(readCalls(t, log), "\n")
	if !strings.Contains(calls, "--device kd1 state clear --all --json") || !strings.Contains(calls, "--device a-kept1 down") {
		t.Errorf("the hold's end did not down and clear what kept1 started: %q", calls)
	}
	if store.Read("kept1") != nil {
		t.Error("kept1 outlived its hold")
	}
}

// ReviveKeepers starts a keeper for each watched session whose keeper is gone, never a second one, nor one for the caller's own
// session or a session with no connection to watch.
func TestReviveKeepersStartsTheMissingOnes(t *testing.T) {
	store := testStore(t)
	dir := t.TempDir()
	front, started := filepath.Join(dir, "frostline"), filepath.Join(dir, "started")
	if err := os.WriteFile(front, []byte("#!/bin/sh\necho \"$2\" >> "+started+"\n"), 0o700); err != nil { //nolint:gosec // a test executable
		t.Fatal(err)
	}
	t.Setenv(PipeEnv, "")
	for _, id := range []ID{"own1", "away1", "held1"} {
		if _, err := store.Start(id, StartOptions{Kind: KindMCP, Keep: true, PID: os.Getpid()}); err != nil {
			t.Fatal(err)
		}
		used(t, store, id)
	}
	if _, err := store.Start("cli1", StartOptions{Kind: KindMCP}); err != nil {
		t.Fatal(err)
	}
	lock, err := os.OpenFile(filepath.Join(store.Root(), "held1.keeper.lock"), os.O_CREATE|os.O_RDWR, 0o600) //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = lock.Close() }()
	if err = syscall.Flock(int(lock.Fd()), syscall.LOCK_EX); err != nil { // #nosec G115 -- a descriptor fits in int
		t.Fatal(err)
	}
	if n := store.ReviveKeepers(t.Context(), front, "own1"); n != 1 {
		t.Fatalf("revived %d keepers, want 1 (away1)", n)
	}
	for deadline := time.Now().Add(10 * time.Second); ; time.Sleep(10 * time.Millisecond) {
		if data, readErr := os.ReadFile(started); readErr == nil && string(data) == "away1\n" { //nolint:gosec // the test's own file
			break
		} else if time.Now().After(deadline) {
			t.Fatalf("started keepers: %q", data)
		}
	}
}
