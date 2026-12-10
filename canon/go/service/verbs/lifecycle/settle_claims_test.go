package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"sync"
	"testing"
	"time"

	agentsession "frostline/session"
)

// settleRecords is the devices' session records for settleClaims: an id and a launch token each, and a channel closed at each write.
type settleRecords struct {
	docs    map[string]string
	changed map[string]chan struct{}
	asked   map[string]int // Changed calls per key
	mu      sync.Mutex
}

func (r *settleRecords) Get(_ context.Context, key string) ([]byte, bool, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	doc, ok := r.docs[key]
	return []byte(doc), ok, nil
}

func (*settleRecords) Merge(context.Context, string, []byte, []string, map[string]json.RawMessage) (bool, error) {
	return false, nil
}

func (r *settleRecords) Changed(key string) <-chan struct{} {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.asked[key]++
	if r.changed[key] == nil {
		r.changed[key] = make(chan struct{})
	}
	return r.changed[key]
}

func (r *settleRecords) write(key, doc string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.docs[key] = doc
	if ch := r.changed[key]; ch != nil {
		close(ch)
		delete(r.changed, key)
	}
}

// REVIEW-2028b N1, #2089, the core's side: the lifecycle family's start reads each device's newest run and the launch token its
// record carries. It binds a claim an ended core left to that core's own launch (the record carries the claim's token), drops one
// whose device another launch's run holds, and waits while the device has no record or only the one it had as this core started
// (whatever token that one carries: no later up can have begun before this core did): when the launch's own record comes, the
// claim is bound to it; when a person's run or another launch's replaces the earlier one, it is dropped. Time plays no part: every
// record here says it began long before the claim.
func TestTheLifecycleStartSettlesClaimsByTheLaunchToken(t *testing.T) {
	state := t.TempDir()
	book, err := agentsession.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	if _, err = book.Start("sx1", agentsession.StartOptions{Kind: agentsession.KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	core := book.WithCurrent(func(string) (string, bool) { return "", false })
	token := map[string]string{}
	for _, name := range []string{"own", "late", "earlier", "replaced", "taken"} {
		started := agentsession.Started{Name: name, Ends: agentsession.EndsSession}
		if err = core.ClaimStarted("sx1", &started); err != nil {
			t.Fatal(err)
		}
		token[name] = started.Launch
	}
	record := func(id, launch string) string {
		return fmt.Sprintf(`{"id":%q,"state":"ready","t_up":1000.5,"launch":%q}`, id, launch)
	}
	records := &settleRecords{docs: map[string]string{
		"own":      record("agent-own", token["own"]),
		"earlier":  record("agent-earlier", ""),
		"replaced": record("agent-replaced", token["own"]),
		"taken":    record("agent-taken", ""),
	}, changed: map[string]chan struct{}{}, asked: map[string]int{}}
	runs := func() map[string]string {
		r := book.Read("sx1")
		if r == nil {
			t.Fatal("the session's record is gone")
		}
		got := map[string]string{}
		for _, d := range r.Devices {
			got[d.Name] = d.Run
		}
		return got
	}
	settleClaims(t.Context(), book, records)
	waited := func() bool {
		records.mu.Lock()
		defer records.mu.Unlock()
		return records.asked["late"] > 0 && records.asked["earlier"] > 0 && records.asked["replaced"] > 0 && records.asked["taken"] > 0
	}
	for deadline := time.Now().Add(5 * time.Second); !waited() && time.Now().Before(deadline); {
		time.Sleep(time.Millisecond)
	}
	time.Sleep(50 * time.Millisecond) // each waiter's own pass over the unchanged records
	if got, want := runs(), map[string]string{"own": "agent-own", "late": "", "earlier": "", "replaced": "", "taken": ""}; !maps.Equal(got, want) {
		t.Fatalf("claims after the start: %v, want %v", got, want)
	}
	records.write("late", record("agent-late", token["late"]))         // the ended core's launch writes its record now
	records.write("earlier", record("agent-launch", token["earlier"])) // ...in place of the device's earlier run
	records.write("replaced", record("agent-person", ""))              // a person's up since this core started
	records.write("taken", record("agent-other", token["own"]))        // another claim's launch since this core started
	// Each waiter settles its claim at its record's change, one pass at a time under the claims lock. The minute only guards
	// against a claim never settled; a claim settled wrong fails at once, since neither a drop nor a bind is undone. On the loaded
	// check runner (12-10, main d54891cb7, load 37 on 16 CPUs) those passes came seconds apart and "earlier" was bound 2 s after
	// the 5 s this waited before: its log reads "device=earlier bound=1 dropped=0 err=<nil>" after the test had failed.
	want := map[string]string{"own": "agent-own", "late": "agent-late", "earlier": "agent-launch"}
	for deadline := time.Now().Add(time.Minute); ; time.Sleep(10 * time.Millisecond) {
		got := runs()
		if maps.Equal(got, want) {
			break
		}
		for name, run := range got {
			if run != "" && run != want[name] {
				t.Fatalf("claim %s bound to %s: claims %v, want %v", name, run, got, want)
			}
		}
		for name := range want {
			if _, kept := got[name]; !kept {
				t.Fatalf("claim %s dropped: claims %v, want %v", name, got, want)
			}
		}
		if time.Now().After(deadline) {
			t.Fatalf("claims once the records changed: %v, want %v", got, want)
		}
	}
}
