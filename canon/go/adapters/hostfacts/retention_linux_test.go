package hostfacts

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"frostline/ports"
	"frostline/ports/fake"
)

func TestRetentionDueReadsThePassesStamp(t *testing.T) {
	now := time.Unix(1_000_000, 0)
	stamp := func(t *testing.T, dir, body string) {
		t.Helper()
		if err := os.WriteFile(filepath.Join(dir, retentionStamp), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	for _, c := range []struct {
		env        map[string]string
		name, body string
		want       bool
	}{
		{name: "no pass ran", want: true},
		{name: "a stamp that does not read", body: "{", want: true},
		{name: "ran 30 s ago", body: `{"t": 999970, "more": false}`},
		{name: "ran 601 s ago", body: `{"t": 999399, "more": false}`, want: true},
		{name: "left work 30 s ago", body: `{"t": 999970, "more": true}`},
		{name: "left work 61 s ago", body: `{"t": 999939, "more": true}`, want: true},
		{name: "the clock went back", body: `{"t": 1000500, "more": false}`, want: true},
		{name: "a report of many spills, 30 s ago", body: `{"t": 999970, "more": false, "last": {"spills": ["` + strings.Repeat("x", 200<<10) + `"]}}`},
		{name: "turned off by the caller", env: map[string]string{"FROSTLINE_GC_AUTO": "0"}},
	} {
		t.Run(c.name, func(t *testing.T) {
			dir := t.TempDir()
			if c.body != "" {
				stamp(t, dir, c.body)
			}
			if got := retentionDue(dir, c.env, now); got != c.want {
				t.Fatalf("retentionDue = %v, want %v", got, c.want)
			}
		})
	}
}

func TestAfterUpStartsADueRetentionPassThroughTheOneJobGuard(t *testing.T) {
	dir := t.TempDir()
	exited := make(chan struct{})
	var jobs []ports.Job
	var as []ports.RunAs
	var starts atomic.Int32
	s := &Stopper{State: dir, Background: func(f func()) bool { f(); return true }, Now: func() time.Time { return time.Unix(1_000_000, 0) }}
	s.Jobs = &fake.Runtime{StartFn: func(a ports.RunAs, job ports.Job) (ports.Started, error) {
		starts.Add(1)
		jobs, as = append(jobs, job), append(as, a)
		return ports.Started{PID: 7, Exited: exited}, nil
	}}
	launch := ports.RunAs{Device: "auto", Env: map[string]string{"HOME": "/home/u"}}
	s.AfterUp(context.Background(), launch) // no pass ran: due
	if len(jobs) != 1 || jobs[0] != ports.JobRetention {
		t.Fatalf("jobs %v, want one retention pass", jobs)
	}
	if len(as) != 1 || as[0].Device != "" || as[0].Env["HOME"] != "/home/u" {
		t.Fatalf("the pass runs as %+v: no device, the caller's environment", as)
	}
	s.AfterUp(context.Background(), launch)                      // while it runs: skipped
	s.StartJob(context.Background(), launch, ports.JobAfterDown) // and so is a stop's job
	if got := starts.Load(); got != 1 {
		t.Fatalf("%d starts while the pass runs", got)
	}
	close(exited)
	for deadline := time.Now().Add(5 * time.Second); s.kicking.Load(); time.Sleep(time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("the ended pass still counts as running")
		}
	}
	if err := os.WriteFile(filepath.Join(dir, retentionStamp), []byte(`{"t": 999990, "more": false}`), 0o600); err != nil {
		t.Fatal(err)
	}
	s.AfterUp(context.Background(), launch) // ran 10 s ago: not due
	if got := starts.Load(); got != 1 {
		t.Fatalf("%d starts, want none for a pass that is not due", got)
	}
}
