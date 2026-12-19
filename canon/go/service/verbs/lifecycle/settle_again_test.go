package lifecycleverbs

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	agentsession "frostline/session"
)

// SEC-3418 L1: a start's settle pass that could not read every record is tried again, with a growing wait, until a pass reads
// them all; the devices each pass leaves waiting are watched.
func TestASettlePassThatCannotReadIsTriedAgainUntilItReadsEverything(t *testing.T) {
	passes, watched := 0, []string{}
	pass := func() ([]string, error) {
		passes++
		if passes < 3 {
			return []string{"dev-a"}, errors.New("unreadable")
		}
		return []string{"dev-b"}, nil
	}
	done := make(chan struct{})
	go func() {
		settleAgain(context.Background(), pass, func(waiting []string) { watched = append(watched, waiting...) }, time.Millisecond)
		close(done)
	}()
	select {
	case <-done:
	case <-time.After(10 * time.Second):
		t.Fatal("settleAgain did not stop after a pass that read everything")
	}
	if passes != 3 || !slices.Equal(watched, []string{"dev-a", "dev-a", "dev-b"}) {
		t.Errorf("passes %d, watched %v", passes, watched)
	}

	ctx, cancel := context.WithCancel(context.Background())
	stopped := make(chan struct{})
	go func() {
		settleAgain(ctx, func() ([]string, error) { return nil, errors.New("unreadable") }, func([]string) {}, time.Millisecond)
		close(stopped)
	}()
	cancel()
	select {
	case <-stopped:
	case <-time.After(10 * time.Second):
		t.Fatal("settleAgain did not stop when the core's context ended")
	}
}

// The start's settle (settleClaims) of a claim in a scope it cannot list (mode 000): the claim holds while unsettled, the pass is
// tried again, and once the scope reads the claim is bound to the ended core's launch by its token.
func TestTheStartSettlesAgainAClaimItCouldNotRead(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root reads a folder of mode 000") // the session package injects EMFILE itself
	}
	retry := settleRetry
	settleRetry = time.Millisecond
	t.Cleanup(func() { settleRetry = retry })
	state := t.TempDir()
	open := func(scope string) *agentsession.Store {
		store, err := agentsession.Open(func(key string) string {
			return map[string]string{"FROSTLINE_STATE": state, agentsession.ScopeEnv: scope}[key]
		})
		if err != nil {
			t.Fatal(err)
		}
		return store
	}
	if _, err := open("tok").Start("sx1", agentsession.StartOptions{Kind: agentsession.KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	ended := open("").WithCurrent(func(string) (string, bool) { return "", false })
	started := agentsession.Started{Name: "own", Ends: agentsession.EndsSession}
	if err := ended.ClaimStarted("sx1", &started); err != nil {
		t.Fatal(err)
	}
	records := &settleRecords{docs: map[string]string{
		"own": fmt.Sprintf(`{"id":"agent-own","state":"ready","t_up":1000.5,"launch":%q}`, started.Launch),
	}, changed: map[string]chan struct{}{}, asked: map[string]int{}}
	core := open("").WithCurrent(func(device string) (string, bool) { return "agent-own", device == "own" })
	if got := core.Owners("own"); len(got) != 0 {
		t.Fatalf("before the start's settle the live device reads as %v", got)
	}
	scopes := filepath.Join(state, "sessions", "scopes")
	if err := os.Chmod(scopes, 0); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(scopes, 0o700) }) //nolint:gosec // gives the test's own folder back its mode so its cleanup can remove it
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	settleClaims(ctx, open(""), records)
	if got := core.Owners("own"); len(got) != 1 || !agentsession.IsUnreadable(got[0]) {
		t.Errorf("while the scope cannot be read, the live device reads as %v, want the unread owner", got)
	}
	if err := os.Chmod(scopes, 0o700); err != nil { //nolint:gosec // the test's own folder, as the store makes it
		t.Fatal(err)
	}
	// readable again, before or after the next pass: the ended core's claim is unknown (unsettled), then sx1's (bound), never
	// no session's
	if got := core.Owners("own"); len(got) != 1 || (got[0] != "sx1" && !agentsession.IsUnreadable(got[0])) {
		t.Errorf("once the scope reads, the live device reads as %v, want the unread owner or sx1's", got)
	}
	for deadline := time.Now().Add(time.Minute); ; time.Sleep(5 * time.Millisecond) {
		r := open("tok").Read("sx1")
		if r != nil && len(r.Devices) == 1 && r.Devices[0].Run == "agent-own" && slices.Equal(core.Owners("own"), []agentsession.ID{"sx1"}) {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("the claim was not settled again once the scope read: %+v", r)
		}
	}
}

// SEC-3424-delta F3 (S13): a device the start's first pass did not reach (the scopes folder could not be read) is taken, when a
// retry first reads it, as it was when the core started: the claim waits for the ended core's launch to write its record and is
// bound to it then, never dropped because the device's record is still the earlier run.
func TestARetryTakesADeviceItFirstReadsAsItWasAtTheStart(t *testing.T) {
	retry := settleRetry
	settleRetry = time.Millisecond
	t.Cleanup(func() { settleRetry = retry })
	state := t.TempDir()
	open := func(scope string) *agentsession.Store {
		store, err := agentsession.Open(func(key string) string {
			return map[string]string{"FROSTLINE_STATE": state, agentsession.ScopeEnv: scope}[key]
		})
		if err != nil {
			t.Fatal(err)
		}
		return store
	}
	if _, err := open("tok").Start("sx1", agentsession.StartOptions{Kind: agentsession.KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	ended := open("").WithCurrent(func(string) (string, bool) { return "", false })
	started := agentsession.Started{Name: "late", Ends: agentsession.EndsSession}
	if err := ended.ClaimStarted("sx1", &started); err != nil {
		t.Fatal(err)
	}
	records := &settleRecords{docs: map[string]string{
		"late": `{"id":"agent-earlier","state":"ready","t_up":1000.5,"launch":""}`, // the device's run before the ended core's launch
	}, changed: map[string]chan struct{}{}, asked: map[string]int{}}
	scopes := filepath.Join(state, "sessions", "scopes")
	if err := os.Chmod(scopes, 0); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(scopes, 0o700) }) //nolint:gosec // gives the test's own folder back its mode so its cleanup can remove it
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	settleClaims(ctx, open(""), records)
	if err := os.Chmod(scopes, 0o700); err != nil { //nolint:gosec // the test's own folder, as the store makes it
		t.Fatal(err)
	}
	claim := func() *agentsession.Started {
		r := open("tok").Read("sx1")
		if r == nil || len(r.Devices) != 1 {
			return nil
		}
		return &r.Devices[0]
	}
	for deadline := time.Now().Add(time.Minute); ; time.Sleep(5 * time.Millisecond) {
		records.mu.Lock()
		asked := records.asked["late"]
		records.mu.Unlock()
		if asked > 0 { // a retry read the device and watches it
			break
		}
		if c := claim(); c == nil {
			t.Fatal("the retry dropped the claim of a device it first read as it was at the start")
		}
		if time.Now().After(deadline) {
			t.Fatal("no retry watched the device")
		}
	}
	records.write("late", fmt.Sprintf(`{"id":"agent-late","state":"ready","t_up":1000.5,"launch":%q}`, started.Launch))
	for deadline := time.Now().Add(time.Minute); ; time.Sleep(5 * time.Millisecond) {
		c := claim()
		if c == nil {
			t.Fatal("the claim was dropped")
		}
		if c.Run == "agent-late" {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("the claim was not bound to the launch's record: %+v", c)
		}
	}
}

// SEC-3424-delta F2: the start's watcher of a device whose record the ended core's launch wrote late tries its pass again when it
// cannot write the claim, until one writes it: the claim is bound to the launch's run, not left unsettled for good.
func TestAWatcherPassThatCannotWriteIsTriedAgain(t *testing.T) {
	retry := settleRetry
	settleRetry = time.Millisecond
	t.Cleanup(func() { settleRetry = retry })
	state := t.TempDir()
	book, err := agentsession.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	if _, err = book.Start("sx1", agentsession.StartOptions{Kind: agentsession.KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	ended := book.WithCurrent(func(string) (string, bool) { return "", false })
	started := agentsession.Started{Name: "late", Ends: agentsession.EndsSession}
	if err = ended.ClaimStarted("sx1", &started); err != nil {
		t.Fatal(err)
	}
	records := &settleRecords{docs: map[string]string{
		"late": fmt.Sprintf(`{"id":"agent-late","state":"ready","t_up":1000.5,"launch":%q}`, started.Launch),
	}, changed: map[string]chan struct{}{}, asked: map[string]int{}}
	// sx1's record reads and cannot be written: a folder where the write puts its new copy
	blocked := filepath.Join(state, "sessions", ".sx1."+strconv.Itoa(os.Getpid())+".tmp")
	if err = os.Mkdir(blocked, 0o700); err != nil {
		t.Fatal(err)
	}
	newest := func(device string) (agentsession.NewestRun, bool) {
		return agentsession.NewestRun{ID: "agent-late", Launch: started.Launch}, device == "late"
	}
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	done := make(chan struct{})
	go func() {
		settleWhenWritten(ctx, book, records, "late", newest)
		close(done)
	}()
	for deadline := time.Now().Add(time.Minute); ; time.Sleep(5 * time.Millisecond) {
		records.mu.Lock()
		passes := records.asked["late"]
		records.mu.Unlock()
		if passes >= 2 { // a pass failed and the watcher tried again
			break
		}
		select {
		case <-done:
			t.Fatal("the watcher ended after a pass that could not write the claim")
		default:
		}
		if time.Now().After(deadline) {
			t.Fatal("the watcher did not try its pass again")
		}
	}
	if err = os.Remove(blocked); err != nil {
		t.Fatal(err)
	}
	select {
	case <-done:
	case <-time.After(time.Minute):
		t.Fatal("the watcher did not end once a pass could write")
	}
	if r := book.Read("sx1"); r == nil || len(r.Devices) != 1 || r.Devices[0].Run != "agent-late" {
		t.Fatalf("the claim after the watcher: %+v", r)
	}
}

// watchers counts the settle watchers running in this process (settleWhenWritten's goroutines).
func watchers() int {
	buf := make([]byte, 1<<22)
	return strings.Count(string(buf[:runtime.Stack(buf, true)]), "verbs/lifecycle.settleWhenWritten(")
}

// SEC-3424-delta2 F-C (the reviewer's P5): under a store that never recovers (another session's record cannot be read), every pass
// that tries the start again leaves the device waiting; one watcher settles it, past its window too, and ends once a pass writes.
func TestAStoreThatNeverRecoversKeepsOneWatcherPerDevice(t *testing.T) {
	retry, window := settleRetry, settleWindow
	settleRetry, settleWindow = time.Millisecond, 300*time.Millisecond
	t.Cleanup(func() { settleRetry, settleWindow = retry, window })
	state := t.TempDir()
	book, err := agentsession.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	for _, id := range []agentsession.ID{"sx1", "sx2"} {
		if _, err = book.Start(id, agentsession.StartOptions{Kind: agentsession.KindMCP, Keep: true}); err != nil {
			t.Fatal(err)
		}
	}
	ended := book.WithCurrent(func(string) (string, bool) { return "", false })
	if err = ended.ClaimStarted("sx1", &agentsession.Started{Name: "late", Ends: agentsession.EndsSession}); err != nil {
		t.Fatal(err)
	}
	records := &settleRecords{docs: map[string]string{"late": `{"id":"agent-earlier","state":"ready","t_up":1000.5,"launch":""}`},
		changed: map[string]chan struct{}{}, asked: map[string]int{}}
	bad := filepath.Join(state, "sessions", "sx2.json")
	if err = os.Chmod(bad, 0); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(bad, 0o600) })
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	settleClaims(ctx, book, records)
	most := 0
	for deadline := time.Now().Add(2 * time.Second); time.Now().Before(deadline); time.Sleep(10 * time.Millisecond) {
		most = max(most, watchers()) // 2 s: the start tried again some ten times, past the window
	}
	if most != 1 {
		t.Errorf("under a store that never recovers, up to %d watchers of one device ran, want 1", most)
	}
	if err = os.Chmod(bad, 0o600); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(20 * time.Second)
	for watchers() > 0 && time.Now().Before(deadline) {
		time.Sleep(50 * time.Millisecond)
	}
	if n := watchers(); n != 0 {
		t.Fatalf("after the store recovered, %d watchers still run", n)
	}
	if got := book.AllStarted()["sx1"]; slices.ContainsFunc(got, func(d agentsession.Started) bool { return d.Name == "late" }) {
		t.Errorf("past the window, the first pass that wrote kept the claim whose launch wrote no record: %v", got)
	}
	// the start's own retry may be minutes off by now: a pass that reads every record settles the core's state (session's
	// endedUnsettled, which every store of this process reads), so no later test starts from an unsettled core
	if _, _, _, err = book.SettleUnbound("", false, func(string) (agentsession.NewestRun, bool) { return agentsession.NewestRun{}, false }); err != nil {
		t.Fatalf("a pass once the store recovered: %v", err)
	}
}
