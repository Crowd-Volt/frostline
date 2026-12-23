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
			s := &Stopper{State: state, Records: dueRecords{}, Background: func(f func()) bool { f(); return true }, Now: func() time.Time { return time.Unix(1_000_000, 0) }}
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

type dueRecords struct {
	StopRecords
	err error
	up  bool
}

func (r dueRecords) DeviceUp(context.Context) (bool, error) { return r.up, r.err }

// With phones up all day the core moves the time itself: a job every five minutes would start Python only to find that out.
func TestWhileADeviceIsUpTheCoreMovesTheTimeItself(t *testing.T) {
	const old = `{"at": 999999, "why": "x", "quiet_s": 300}`
	for _, c := range []struct {
		name, body, want string
		records          dueRecords
		jobs             int
	}{
		{name: "a device is up", body: old, records: dueRecords{up: true}, want: `{"at":1000300,"quiet_s":300,"why":"a device is up"}`},
		{name: "none is up", body: old, want: old, jobs: 1},
		{name: "the store does not answer", body: old, records: dueRecords{err: os.ErrDeadlineExceeded}, want: old},
		{name: "a note without the pause", body: `{"at": 999999}`, records: dueRecords{up: true}, want: `{"at": 999999}`, jobs: 1},
	} {
		t.Run(c.name, func(t *testing.T) {
			state := t.TempDir()
			path := filepath.Join(statelayout.AgentRoot(state), "bgcache.due")
			if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(path, []byte(c.body), 0o600); err != nil {
				t.Fatal(err)
			}
			jobs := 0
			s := &Stopper{State: state, Records: c.records, Background: func(f func()) bool { f(); return true }, Now: func() time.Time { return time.Unix(1_000_000, 0) },
				Jobs: &fake.Runtime{StartFn: func(ports.RunAs, ports.Job) (ports.Started, error) { jobs++; return ports.Started{}, nil }}}
			s.StartDue(context.Background())
			got, err := os.ReadFile(path) //nolint:gosec // the test's own folder
			if err != nil || string(got) != c.want || jobs != c.jobs {
				t.Fatalf("note %s (%v), %d jobs; want %s, %d", got, err, jobs, c.want, c.jobs)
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
