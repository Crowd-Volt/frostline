package lifecycleverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"sync"
	"testing"
	"time"

	agentsession "frostline/session"
)

// settleRecords is the devices' session records for settleClaims: an id and a t_up each, and a channel closed at each write.
type settleRecords struct {
	docs    map[string]string
	changed map[string]chan struct{}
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

// REVIEW-2028b N1, the core's side: the lifecycle family's start reads each device's newest run and when its launch began (the
// record's t_up). It binds a claim an ended core left to that core's own launch, drops one whose device a person started since,
// and waits for a launch whose record is not written yet: when the record comes, the claim is bound to it.
func TestTheLifecycleStartSettlesClaimsByTheRecordsLaunchTime(t *testing.T) {
	state := t.TempDir()
	book, err := agentsession.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
	if err != nil {
		t.Fatal(err)
	}
	if _, err = book.Start("sx1", agentsession.StartOptions{Kind: agentsession.KindMCP, Keep: true}); err != nil {
		t.Fatal(err)
	}
	core := book.WithCurrent(func(string) (string, bool) { return "", false })
	for _, name := range []string{"own", "persons", "late"} {
		if err = core.ClaimStarted("sx1", &agentsession.Started{Name: name, Ends: agentsession.EndsSession}); err != nil {
			t.Fatal(err)
		}
	}
	born := time.Now().Add(time.Minute)
	record := func(id string, began time.Time) string {
		return fmt.Sprintf(`{"id":%q,"state":"ready","t_up":%f}`, id, float64(began.UnixNano())/1e9)
	}
	records := &settleRecords{docs: map[string]string{
		"own":     record("agent-own", time.Now().Add(2*time.Second)),
		"persons": record("agent-person", born.Add(time.Second)),
	}, changed: map[string]chan struct{}{}}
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
	settleClaims(t.Context(), book, records, born)
	if got := runs(); len(got) != 2 || got["own"] != "agent-own" || got["late"] != "" {
		t.Fatalf("claims after the start: %v", got)
	}
	records.write("late", record("agent-late", time.Now().Add(3*time.Second))) // the ended core's launch writes its record now
	deadline := time.Now().Add(5 * time.Second)
	for runs()["late"] != "agent-late" && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if got := runs(); got["late"] != "agent-late" {
		t.Fatalf("a launch whose record came after the start: %v", got)
	}
}
