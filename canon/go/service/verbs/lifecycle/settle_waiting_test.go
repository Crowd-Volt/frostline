package lifecycleverbs

import (
	"context"
	"fmt"
	"runtime"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	agentsession "frostline/session"
)

// parkedWatcher says whether device's settle watcher is waiting for its record to change: its pass done, nothing yet to wake it.
func parkedWatcher() bool {
	buf := make([]byte, 1<<22)
	for _, g := range strings.Split(string(buf[:runtime.Stack(buf, true)]), "\n\n") {
		if strings.Contains(g, "verbs/lifecycle.settleWhenWritten(") && strings.Contains(g, "[select") && !strings.Contains(g, "SettleUnbound") {
			return true
		}
	}
	return false
}

// SEC-3424-delta2 F-D: as a core starts, the ended core's launch of a waiting device can write its record, and its run go live,
// before the device's watcher is woken to settle it (the delay is injected here: the record changes and the watcher is not told).
// In that gap the device is unreadable, never free: another session can neither take it nor see it as no one's. Told, the watcher
// binds it to the ended launch's session.
func TestAWaitingDeviceIsNeverFreeBeforeItsWatcherSettlesIt(t *testing.T) {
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
	started := agentsession.Started{Name: "late", Ends: agentsession.EndsSession}
	if err = ended.ClaimStarted("sx1", &started); err != nil { // the ended core's launch: its token, no record yet
		t.Fatal(err)
	}
	var live struct {
		run string
		mu  sync.Mutex
	}
	core := book.WithCurrent(func(device string) (string, bool) {
		live.mu.Lock()
		defer live.mu.Unlock()
		return live.run, device == "late" && live.run != ""
	})
	records := &settleRecords{docs: map[string]string{}, changed: map[string]chan struct{}{}, asked: map[string]int{}}
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	settleClaims(ctx, book, records)
	for deadline := time.Now().Add(time.Minute); !parkedWatcher(); time.Sleep(time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("late's watcher never waited for its record")
		}
	}
	doc := fmt.Sprintf(`{"id":"agent-late","state":"ready","t_up":1000.5,"launch":%q}`, started.Launch)
	records.mu.Lock()
	records.docs["late"] = doc // written, and its watcher not told yet: the delay
	records.mu.Unlock()
	live.mu.Lock()
	live.run = "agent-late"
	live.mu.Unlock()
	if got := core.Owners("late"); len(got) != 1 || !agentsession.IsUnreadable(got[0]) {
		t.Errorf("before late's watcher passes: Owners(late) = %v, want the unread owner", got)
	}
	if err = core.ClaimStarted("sx2", &agentsession.Started{Name: "late", Ends: agentsession.EndsSession}); err == nil {
		t.Error("another session took late before its watcher passed")
	}
	records.write("late", doc) // the watcher told
	for deadline := time.Now().Add(time.Minute); ; time.Sleep(5 * time.Millisecond) {
		r := book.Read("sx1")
		if r != nil && slices.ContainsFunc(r.Devices, func(d agentsession.Started) bool { return d.Name == "late" && d.Run == "agent-late" }) &&
			slices.Equal(core.Owners("late"), []agentsession.ID{"sx1"}) {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("late was not bound to sx1 once its watcher was told: %+v, Owners %v", r, core.Owners("late"))
		}
	}
}
