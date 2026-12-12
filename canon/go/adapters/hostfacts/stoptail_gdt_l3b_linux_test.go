package hostfacts

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/internal/statelayout"
	"frostline/ports"
	"frostline/ports/fake"
)

// L3b-b (string row): a learned row that is not an object (the core never writes one) is replaced by the row the stop learns. Python
// left it alone on the not-pending branch (and answered an error on the pending one); the PR body lists it as intended difference 6.
func TestGdtL3bALearnedRowThatIsAStringIsReplacedByTheLearnedRow(t *testing.T) {
	b := newTailBox(t)
	learned := filepath.Join(statelayout.AgentRoot(b.state), "services-learned.json")
	mustWrite(t, learned, `{"com.demo": "junk", "com.other": {"state": "on"}}`)
	s, _ := b.stopper(t, "")
	row := s.learnServices(t.Context(), "d1", b.record(), false)
	if row["state"] != "pending" {
		t.Fatalf("answered %v", row)
	}
	raw, err := os.ReadFile(learned) //nolint:gosec // the fixture
	var all map[string]map[string]any
	if err != nil || json.Unmarshal(raw, &all) != nil {
		t.Fatalf("%v: %s", err, raw)
	}
	if all["com.demo"]["state"] != "pending" || all["com.other"]["state"] != "on" {
		t.Errorf("the file is %s", raw)
	}
}

// L3b-d: the pool policy refuses what Python's int() and float() accept beyond plain ASCII digits (underscores, other scripts'
// digits): the pool is off and the answer says why (the PR body's intended difference 4).
func TestGdtL3bAPoolPolicyWithUnderscoresOrUnicodeDigitsIsUnusable(t *testing.T) {
	for _, policy := range []string{"1_0", "2 1_0", "２", "2 ３０", "٣", "2 ٣٠"} {
		t.Run(policy, func(t *testing.T) {
			s, _ := newTailBox(t).stopper(t, "")
			got := s.poolConfig(map[string]string{"FROSTLINE_WARM_POOL": policy})
			why, _ := got["error"].(string)
			if got["size"] != 0 || !strings.Contains(why, "unusable") || got["from"] != "FROSTLINE_WARM_POOL" {
				t.Errorf("%q gave %v", policy, got)
			}
		})
	}
}

// L3b-f: in production (no Background hook) the order kick is started before the refill is requested and before the stop answers,
// so a refill that waits for the kick to have begun finds it. (Python ran the kick inline, before the refill, and put its result in
// the answer; Go's kick is a goroutine and its result is not in the answer.)
func TestGdtL3bTheOrderKickStartsBeforeTheRefillIsRequested(t *testing.T) {
	b := newTailBox(t)
	s, _ := b.stopper(t, "")
	began := make(chan struct{})
	finished := make(chan struct{})
	s.RuntimeStops = &fake.Runtime{KickFn: func(ports.RunAs, ports.StopSpec, string) (map[string]json.RawMessage, error) {
		close(began)
		return map[string]json.RawMessage{}, nil
	}}
	var sawKick bool
	s.Kit = &tdHelpers{start: func(ports.RunAs, string) {
		select {
		case <-began:
			sawKick = true
		case <-time.After(5 * time.Second):
		}
		close(finished)
	}}
	out := map[string]any{}
	epoch := 3
	s.tail(t.Context(), ports.RunAs{Device: "d1", Env: map[string]string{"FROSTLINE_WARM_POOL": "2"}}, ports.StopSpec{}, b.record(),
		tailIn{OK: true, PoolEpoch: &epoch}, out)
	<-finished
	if pool, _ := out["warm_pool"].(map[string]any); pool["requested"] == nil {
		t.Fatalf("no refill: %v", out)
	}
	if !sawKick {
		t.Error("the refill was requested before the kick began")
	}
	select {
	case <-began:
	case <-time.After(5 * time.Second):
		t.Error("the kick never ran")
	}
}
