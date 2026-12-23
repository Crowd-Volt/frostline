package hostfacts

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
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

// tidyBox is a core with one job at a time, a clock that is moved by hand and a phone that may be starting.
type tidyBox struct {
	now time.Time
	StopRecords
	err      error
	exited   chan struct{}
	s        *Stopper
	jobs     []ports.Job
	as       []ports.RunAs
	starting bool
}

func (b *tidyBox) Starting(context.Context) (bool, error) { return b.starting, b.err }

// newTidyBox is a box whose last pass ran an hour ago.
func newTidyBox(t *testing.T) *tidyBox {
	t.Helper()
	b := &tidyBox{now: time.Unix(1_000_000, 0), exited: make(chan struct{})}
	b.s = &Stopper{State: t.TempDir(), Records: b, Background: func(f func()) bool { f(); return true }, Now: func() time.Time { return b.now }}
	b.s.Jobs = &fake.Runtime{StartFn: func(a ports.RunAs, job ports.Job) (ports.Started, error) {
		b.jobs, b.as = append(b.jobs, job), append(b.as, a)
		return ports.Started{PID: 7, Exited: b.exited}, nil
	}}
	b.ran(t, b.now.Add(-time.Hour), false)
	return b
}

// ran writes the stamp of a pass that began at the time at, and whether it left work.
func (b *tidyBox) ran(t *testing.T, at time.Time, more bool) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(b.s.State, retentionStamp), fmt.Appendf(nil, `{"t": %d, "more": %v}`, at.Unix(), more), 0o600); err != nil {
		t.Fatal(err)
	}
}

// after moves the clock on and lets the core's minute tick pass; it answers how many jobs were started so far.
func (b *tidyBox) after(t *testing.T, d time.Duration) int {
	t.Helper()
	b.now = b.now.Add(d)
	b.s.StartDue(t.Context())
	return len(b.jobs)
}

// A `down` followed at once by an `up` is what scripts do all day: the pass over the records reads too much to run beside that start.
func TestTheRetentionPassWaitsUntilNobodyStartsAPhone(t *testing.T) {
	b := newTidyBox(t)
	launch := ports.RunAs{Device: "auto", Env: map[string]string{"HOME": "/home/u"}}
	if n := b.after(t, time.Hour); n != 0 {
		t.Fatal("a machine nobody used starts a pass")
	}
	b.s.AfterUp(t.Context(), launch)
	if len(b.jobs) != 0 || b.after(t, 50*time.Second) != 0 {
		t.Fatalf("jobs %v within a minute of a start", b.jobs)
	}
	b.s.askTidy(launch) // a stop, 50 s later: the pause begins again
	if n := b.after(t, 50*time.Second); n != 0 {
		t.Fatalf("jobs %v within a minute of a stop", b.jobs)
	}
	b.starting = true
	if n := b.after(t, time.Minute); n != 0 {
		t.Fatalf("jobs %v beside a phone that starts", b.jobs)
	}
	b.starting, b.err = false, os.ErrDeadlineExceeded
	if n := b.after(t, time.Minute); n != 0 {
		t.Fatalf("jobs %v without an answer from the store", b.jobs)
	}
	b.err = nil
	if n := b.after(t, time.Minute); n != 1 || b.jobs[0] != ports.JobRetention {
		t.Fatalf("jobs %v, want one retention pass", b.jobs)
	}
	if b.as[0].Device != "" || b.as[0].Env["HOME"] != "/home/u" {
		t.Fatalf("the pass runs as %+v: no device, the caller's environment", b.as)
	}
	close(b.exited)
	waitForJob(t, b.s)
	if n := b.after(t, time.Hour); n != 1 {
		t.Fatalf("%d passes for one start", n)
	}
}

func TestWithPhonesComingAndGoingTheRetentionPassRunsAllTheSame(t *testing.T) {
	b := newTidyBox(t)
	b.starting = true
	for m := range 15 {
		b.s.AfterUp(t.Context(), ports.RunAs{})
		if n := b.after(t, 50*time.Second); n != 0 {
			t.Fatalf("a pass %d starts after the first was asked for", m+1)
		}
	}
	if n := b.after(t, 150*time.Second); n != 1 {
		t.Fatalf("%d passes after 15 minutes, want one", n)
	}
}

func TestARetentionPassThatCannotStartIsAskedForAgain(t *testing.T) {
	b := newTidyBox(t)
	b.s.AfterUp(t.Context(), ports.RunAs{})
	b.s.StartJob(t.Context(), ports.RunAs{}, ports.JobAfterDown)
	if n := b.after(t, 2*time.Minute); n != 1 {
		t.Fatalf("jobs %v: one at a time", b.jobs)
	}
	close(b.exited)
	waitForJob(t, b.s)
	if n := b.after(t, time.Minute); n != 2 || b.jobs[1] != ports.JobRetention {
		t.Fatalf("jobs %v, want the pass once the other job has ended", b.jobs)
	}
}

func TestARetentionPassThatRanAMomentAgoIsNotDue(t *testing.T) {
	b := newTidyBox(t)
	b.ran(t, b.now, false)
	b.s.AfterUp(t.Context(), ports.RunAs{})
	if n := b.after(t, 9*time.Minute); n != 0 {
		t.Fatalf("jobs %v 9 minutes after the last pass", b.jobs)
	}
	if n := b.after(t, time.Minute); n != 1 {
		t.Fatalf("%d passes 10 minutes after the last one", n)
	}
}

// MEASURED with a day played second by second: jobs of ten minutes with a start or stop every 40 s, the core ends after each: no pass at all.
func TestWithoutAPassForADayItWaitsForNoQuietMinute(t *testing.T) {
	for _, c := range []struct {
		name string
		last time.Duration // before now; 0: no pass ever ran
		want int
		more bool
	}{
		{"none ever", 0, 1, false}, {"a day ago", 24 * time.Hour, 1, false}, {"23 hours ago", 23 * time.Hour, 0, false},
		{"an hour ago, with work left", time.Hour, 1, true}, {"50 minutes ago, with work left", 50 * time.Minute, 0, true},
	} {
		t.Run(c.name, func(t *testing.T) {
			b := newTidyBox(t)
			if b.ran(t, b.now.Add(-c.last), c.more); c.last == 0 {
				if err := os.Remove(filepath.Join(b.s.State, retentionStamp)); err != nil {
					t.Fatal(err)
				}
			}
			b.starting = true
			b.s.AfterUp(t.Context(), ports.RunAs{})
			if n := b.after(t, 10*time.Second); n != c.want {
				t.Fatalf("%d passes, want %d", n, c.want)
			}
		})
	}
}

func TestACallerWhoWantsNoRetentionPassTakesBackNobodyElses(t *testing.T) {
	b := newTidyBox(t)
	off := ports.RunAs{Env: map[string]string{"FROSTLINE_GC_AUTO": "0"}}
	b.s.AfterUp(t.Context(), off)
	if n := b.after(t, time.Hour); n != 0 {
		t.Fatalf("%d passes for a caller who wants none", n)
	}
	b.s.AfterUp(t.Context(), ports.RunAs{Env: map[string]string{"HOME": "/home/u"}})
	b.now = b.now.Add(30 * time.Second)
	b.s.AfterUp(t.Context(), off)
	if n := b.after(t, 30*time.Second); n != 1 || b.as[0].Env["HOME"] != "/home/u" {
		t.Fatalf("%d passes as %+v, want the first caller's, a minute after its start", n, b.as)
	}
}

func TestAStopAsksForTheRetentionPass(t *testing.T) {
	for _, ok := range []bool{true, false} {
		b := newTidyBox(t)
		b.s.tail(t.Context(), ports.RunAs{Device: "d1"}, ports.StopSpec{NoRefill: true}, map[string]any{}, tailIn{OK: ok, Again: true}, map[string]any{})
		if asked := !b.s.tidy.first.IsZero(); asked != ok {
			t.Fatalf("a stop that ended clean=%v asked for the pass: %v", ok, asked)
		}
	}
}

func waitForJob(t *testing.T, s *Stopper) {
	t.Helper()
	for deadline := time.Now().Add(5 * time.Second); s.kicking.Load(); time.Sleep(time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("the ended pass still counts as running")
		}
	}
}
