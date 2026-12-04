package lifecycleverbs

import (
	"context"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/ports"
	"frostline/service"
	agentsession "frostline/session"
)

// SEC-2028b probes (REVIEW-2028b G1, G2, G3), kept as the regression tests of their fixes.

// G-a: a fork's claim outlives its device. After the fork is downed (the claim stays: nothing but a failed fork Unclaims), a
// person starts their own device under that name, and the session that once forked into the name forks the person's device.
func TestSEC2028bStaleClaimForksAPersonsLaterDevice(t *testing.T) {
	w := newForkWorld()
	_, out := w.call(t, `{"name":"phone","wait":0}`)
	if out["ok"] != true {
		t.Fatalf("first fork: %v", out)
	}
	w.setRecord("phone", `{"state":"ended","id":"up-1"}`)                                                   // the fork was downed
	w.setRecord("phone", `{"state":"ready","id":"person-up","app":{"name":"bank","bundle_id":"com.bank"}}`) // a person's own up later
	var o statusOut
	c := memberCall(t, "fork", `{"name":"loot","wait":0}`, "", &o, wire.OutputJSON)
	c.Device, c.Session, c.RunOwnerOnly = "phone", "s1", true
	reply, err := w.handler(t).Handle(t.Context(), w.custody(c))
	if err != nil {
		t.Fatal(err)
	}
	got := jsonOut(t, &o)
	t.Logf("reply.Err=%+v out=%v log=%v", reply.Err, got, w.log)
	if got["ok"] == true {
		t.Errorf("G-a: session s1 forked a person's device phone (bundle com.bank) through a claim left by an earlier fork")
	}
}

// G-b: the start sweep downs by claim, not by the fork's own up: a person's device that took the name of a run fork that already
// ended is downed when the core starts.
func TestSEC2028bAtStartDownsAPersonsDevice(t *testing.T) {
	w := newForkWorld()
	w.claims["phone"] = &claim{id: "s1", ends: agentsession.EndsRun, script: "r-old", run: "fork-up"}
	w.setRecord("phone", `{"state":"ready","id":"person-up","app":{"name":"bank","bundle_id":"com.bank"}}`)
	w.handler(t).AtStart(t.Context())
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		w.mu.Lock()
		downed := slices.Contains(w.log, "down phone")
		w.mu.Unlock()
		if downed {
			t.Errorf("G-b: the start sweep downed device phone, a person's own up (id person-up), by an old run's claim: %v", w.log)
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
}

// G-c: two forks of one session to one name: the one that claimed first (added) loses the copy and Unclaims, so the one that
// started is no session's.
type orderedSaved struct {
	firstGo chan struct{}
	forkSaved
	calls     int
	mu        sync.Mutex
	published bool
}

func (s *orderedSaved) CloneLive(ctx context.Context, req *ports.LiveClone) (ports.CloneReport, error) {
	s.mu.Lock()
	s.calls++
	n := s.calls
	s.mu.Unlock()
	if n == 1 { // A: waits for B's copy, which the name's lock holds back until A is done (G3's fix)
		select {
		case <-s.firstGo:
		case <-time.After(200 * time.Millisecond):
		}
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.published {
		return ports.CloneReport{}, &ports.SavedError{Kind: "usage", Message: "the fork's device already keeps data for this app"}
	}
	s.published = true
	if n == 2 {
		close(s.firstGo)
	}
	return ports.CloneReport{Method: "copy", Bytes: 1}, nil
}

func TestSEC2028bSameSessionRaceLeavesAnUnownedFork(t *testing.T) {
	w := newForkWorld()
	saved := &orderedSaved{forkSaved: forkSaved{w: w, fakeSaved: fakeSaved{stores: []appdata.Store{}}}, firstGo: make(chan struct{})}
	h := w.handler(t)
	h.Saved = saved
	var wg sync.WaitGroup
	outs := make([]map[string]any, 2)
	for i := range 2 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if i == 1 { // B claims second
				for {
					w.mu.Lock()
					claimed := w.claims["dup"] != nil
					w.mu.Unlock()
					if claimed {
						break
					}
					time.Sleep(time.Millisecond)
				}
				time.Sleep(20 * time.Millisecond)
			}
			var o statusOut
			c := memberCall(t, "fork", `{"name":"dup","wait":0}`, "", &o, wire.OutputJSON)
			c.Device, c.Session, c.RunOwnerOnly = "a-s1", "s1", true
			if _, err := h.Handle(context.Background(), w.custody(c)); err != nil {
				t.Error(err)
			}
			outs[i] = jsonOut(t, &o)
		}()
	}
	wg.Wait()
	t.Logf("A=%v\nB=%v\nlog=%v\nowners[dup]=%v", outs[0], outs[1], strings.Join(w.log, " | "), w.Owners("dup"))
	if (outs[0]["ok"] == true || outs[1]["ok"] == true) && len(w.Owners("dup")) == 0 {
		t.Errorf("G-c: fork dup is up but no session owns it")
	}
	_ = service.Reply{}
}
