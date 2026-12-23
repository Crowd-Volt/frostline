package hostfacts

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/internal/statelayout"
	"frostline/ports"
	"frostline/ports/fake"
)

// A recording that is due is started by the core's own minute tick, and only then: the pass left no process and no lock behind.
func TestARecordingStartsWhenItsNotedTimeHasCome(t *testing.T) {
	for _, c := range []struct {
		name, body string
		want       bool
	}{
		{name: "nothing noted"},
		{name: "a note that does not read", body: "{"},
		{name: "no time in it", body: `{"why": "x"}`},
		{name: "due in 200 s", body: `{"at": 1000200.5, "why": "x"}`},
		{name: "due a second ago", body: `{"at": 999999, "why": "x"}`, want: true},
		{name: "noted before the clock went back", body: `{"at": 1090000, "why": "x"}`, want: true},
	} {
		t.Run(c.name, func(t *testing.T) {
			state := t.TempDir()
			if err := os.MkdirAll(statelayout.AgentRoot(state), 0o700); err != nil {
				t.Fatal(err)
			}
			if c.body != "" {
				if err := os.WriteFile(filepath.Join(statelayout.AgentRoot(state), "bgcache.due"), []byte(c.body), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			var jobs []ports.Job
			s := &Stopper{State: state, Background: func(f func()) bool { f(); return true }, Now: func() time.Time { return time.Unix(1_000_000, 0) }}
			s.StartDue(context.Background()) // the lab route starts no jobs
			s.Jobs = &fake.Runtime{StartFn: func(_ ports.RunAs, job ports.Job) (ports.Started, error) {
				jobs = append(jobs, job)
				return ports.Started{}, nil
			}}
			s.StartDue(context.Background())
			if (len(jobs) == 1 && jobs[0] == ports.JobOrderDue) != c.want || len(jobs) > 1 {
				t.Fatalf("jobs %v, want started %v", jobs, c.want)
			}
		})
	}
}

func TestTheCostTickAlsoLooksForWhatIsDue(t *testing.T) {
	looked := make(chan struct{}, 1)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	tr := &CostTracker{Sessions: func(context.Context) (map[string]json.RawMessage, error) { return map[string]json.RawMessage{}, nil }, every: time.Millisecond}
	l := &Lifecycle{Costs: tr}
	l.Start(ctx, func(context.Context) {
		select {
		case looked <- struct{}{}:
		default:
		}
	})
	select {
	case <-looked:
	case <-time.After(10 * time.Second):
		t.Fatal("the tick did not look")
	}
}
