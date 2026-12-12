package lifecycleverbs

import (
	"context"
	"encoding/json"
	"errors"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/ports"
	"frostline/service"
)

// The check `down --all` runs after its stops (the deleted lifecycle._down_all_end and _wait_gone), driven through the host's
// fake processes and records: what it waits on, when it stops waiting, and what it answers.

const ownPrefix = "/s/dn-aaaaaa/p" // liveDoc's launch

func checkIn(wait bool, timeout float64, meant ...[2]string) allEndIn {
	in := allEndIn{prefixes: map[string]bool{ownPrefix: true}, meant: map[[2]string]bool{}, timeout: timeout, wait: wait}
	for _, m := range meant {
		in.meant[m] = true
	}
	return in
}

func (h *downHarness) check(c *service.Request, in allEndIn) allEnded {
	h.t.Helper()
	if c == nil {
		c = &service.Request{Caller: service.Caller{Principal: member}}
	}
	got, err := h.down().hostEnd(h.t.Context(), c, ports.RunAs{}, in)
	if err != nil {
		h.t.Fatal(err)
	}
	return got
}

func pidsOf(rows []map[string]any) []int {
	var out []int
	for _, r := range rows {
		pid, _ := r["pid"].(int)
		out = append(out, pid)
	}
	return out
}

func TestTheCheckSettlesOnceTheLaunchesProcessesExit(t *testing.T) {
	h := newDown(t, map[string]string{}).withProcs(proc(77, ownPrefix), proc(78, ownPrefix))
	got := h.check(nil, checkIn(true, 30))
	if !got.settled || len(got.left) != 0 || len(got.live) != 0 {
		t.Fatalf("check %+v", got)
	}
	// no timer: each process's exit was waited on, then the query ran once more
	if ex := h.exits(); !slices.Equal(ex, []string{"exit:77", "exit:78"}) || len(h.procsErr) != 2 {
		t.Fatalf("exits %q, %d reads", ex, len(h.procsErr))
	}
	if h.log[len(h.log)-1] != "release-stable" {
		t.Fatalf("the stable roots were not released after the check: %q", h.log)
	}
}

func TestTheCheckWakesWhenAMeantRecordEnds(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc})
	var subs []chan struct{}
	h.changed = func(string) <-chan struct{} {
		ch := make(chan struct{})
		subs = append(subs, ch)
		return ch
	}
	var once sync.Once
	h.exitHook = func(ctx context.Context, _ int, _ time.Duration) (bool, error) { // the supervisor outlasts the check
		once.Do(func() { // the record ends while the check waits on it: after its read, on the watch taken before it
			h.mu.Lock()
			h.docs["d1"] = endedDoc
			h.mu.Unlock()
			close(subs[0])
		})
		<-ctx.Done()
		return false, nil
	}
	t0 := time.Now()
	got := h.check(nil, checkIn(true, 3, [2]string{"d1", "s1"}))
	if !got.settled || len(got.live) != 0 || time.Since(t0) > 2*time.Second {
		t.Fatalf("check %+v after %s", got, time.Since(t0))
	}
}

// The watch on a record is taken before the read: a record that ends right after the read copied it still wakes the wait
// 
func TestTheCheckWakesOnARecordThatEndsRightAfterItsRead(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc})
	var subs []chan struct{}
	h.changed = func(string) <-chan struct{} {
		ch := make(chan struct{})
		subs = append(subs, ch)
		return ch
	}
	h.exitHook = func(ctx context.Context, _ int, _ time.Duration) (bool, error) { <-ctx.Done(); return false, nil }
	h.clock = time.Now
	d := h.down()
	inner, first := d.Reads.Sessions, true
	d.Reads.Sessions = func(ctx context.Context) (map[string]json.RawMessage, error) {
		out, err := inner(ctx)
		if first { // the record ends right after this read copied it: the store closes the watches handed out so far
			first = false
			h.mu.Lock()
			h.docs["d1"] = endedDoc
			h.mu.Unlock()
			for _, ch := range subs {
				close(ch)
			}
			subs = nil
		}
		return out, err
	}
	t0 := time.Now()
	got, err := d.hostEnd(t.Context(), &service.Request{Caller: service.Caller{Principal: member}}, ports.RunAs{}, checkIn(true, 3, [2]string{"d1", "s1"}))
	if err != nil || !got.settled || time.Since(t0) > 2*time.Second {
		t.Fatalf("check %+v, %v after %s", got, err, time.Since(t0))
	}
}

func TestTheCheckWakesWhenASupervisorExits(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc}) // the supervisor's exit wait ends with it gone
	t0 := time.Now()
	got := h.check(nil, checkIn(true, 3, [2]string{"d1", "s1"}))
	if !got.settled || len(got.live) != 0 || !slices.Equal(h.exits(), []string{"exit:4242"}) || time.Since(t0) > 2*time.Second {
		t.Fatalf("check %+v, exits %q after %s", got, h.exits(), time.Since(t0))
	}
}

func TestTheCheckAnswersWhatIsLeftAtItsTimeout(t *testing.T) {
	t.Run("processes", func(t *testing.T) {
		h := newDown(t, map[string]string{}).withProcs(proc(77, ownPrefix))
		h.exitHook = func(context.Context, int, time.Duration) (bool, error) { return false, nil }
		t0 := time.Unix(1100, 0)
		h.clock = func() time.Time { t0 = t0.Add(time.Second); return t0 }
		got := h.check(nil, checkIn(true, 5))
		if got.settled || !slices.Equal(pidsOf(got.left), []int{77}) || got.waited < 5 {
			t.Fatalf("check %+v", got)
		}
		if got.left[0]["prefix"] != ownPrefix || got.left[0]["comm"] != "mldr" {
			t.Fatalf("left %v", got.left)
		}
	})
	t.Run("a live device", func(t *testing.T) {
		h := newDown(t, map[string]string{"d1": liveDoc})
		h.exitHook = func(ctx context.Context, _ int, _ time.Duration) (bool, error) { <-ctx.Done(); return false, nil }
		h.clock = time.Now
		got := h.check(nil, checkIn(true, 0.3, [2]string{"d1", "s1"}))
		if got.settled || !slices.Equal(got.live, []string{"d1"}) || got.waited < 0.3 || got.waited > 5 {
			t.Fatalf("check %+v", got)
		}
	})
}

func TestTheCheckWithoutWaitReadsOnce(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc}).withProcs(proc(77, ownPrefix))
	t0 := time.Unix(1100, 0)
	h.clock = func() time.Time { t0 = t0.Add(time.Second); return t0 } // time passes, but nothing waited
	got := h.check(nil, checkIn(false, 30, [2]string{"d1", "s1"}))
	if got.settled || !slices.Equal(pidsOf(got.left), []int{77}) || !slices.Equal(got.live, []string{"d1"}) || got.waited != 0 {
		t.Fatalf("check %+v", got)
	}
	if len(h.exits()) != 0 || len(h.procsErr) != 1 {
		t.Fatalf("exits %q, %d reads", h.exits(), len(h.procsErr))
	}
}

// An exit wait that answers at once without the process gone, or cannot be had at all (no pidfd: EMFILE), ends the wait after one
// more read: the check answers what is left, and the stable roots are still released.
func TestTheCheckEndsAWaitThatSawNothing(t *testing.T) {
	for name, exit := range map[string]func(context.Context, int, time.Duration) (bool, error){
		"not gone": func(context.Context, int, time.Duration) (bool, error) { return false, nil },
		"no pidfd": func(context.Context, int, time.Duration) (bool, error) {
			return false, errors.New("pidfd_open: EMFILE")
		},
	} {
		h := newDown(t, map[string]string{}).withProcs(proc(77, ownPrefix))
		h.exitHook = exit // the fixed clock never reaches the timeout
		got := h.check(nil, checkIn(true, 30))
		if got.settled || !slices.Equal(pidsOf(got.left), []int{77}) || len(h.procsErr) != 2 || h.log[len(h.log)-1] != "release-stable" {
			t.Fatalf("%s: check %+v, %d reads, log %q", name, got, len(h.procsErr), h.log)
		}
	}
}

// A pid listed again after its exit was seen (a reused pid, or a process the query still lists) ends the wait: it answers what
// is there instead of waiting on the same pid until the timeout.
func TestTheCheckEndsWhenAnExitedPidIsListedAgain(t *testing.T) {
	h := newDown(t, map[string]string{}).withProcs(proc(77, ownPrefix))
	h.stays = map[int]bool{77: true}
	got := h.check(nil, checkIn(true, 30))
	if got.settled || !slices.Equal(pidsOf(got.left), []int{77}) || !slices.Equal(h.exits(), []string{"exit:77"}) {
		t.Fatalf("check %+v, exits %q", got, h.exits())
	}
}

// others is `_ps`'s leftover: the processes of prefixes no live record names, the call's own among them (the verb leaves those
// out). A caller limited to its own runs (Code Mode) is shown no one else's, as `_ps` and `device list` answer it.
func TestTheCheckNamesWhatOthersLeftButNotToARunOwnerOnlyCaller(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc}).withProcs(proc(77, ownPrefix), proc(90, "/s/other/p"))
	got := h.check(nil, checkIn(false, 0)) // d1 is live, but not a device the call meant
	if len(got.live) != 0 {
		t.Fatalf("still live %v: the call did not mean it", got.live)
	}
	var prefixes []string
	for _, o := range got.others {
		prefix, _ := o["prefix"].(string)
		prefixes = append(prefixes, prefix)
	}
	// d1 is live and its record names ownPrefix: only the other launch is left over
	if !slices.Equal(prefixes, []string{"/s/other/p"}) {
		t.Fatalf("others %v", got.others)
	}
	c := &service.Request{Caller: service.Caller{Principal: member, RunOwnerOnly: true}}
	if got := h.check(c, checkIn(false, 0)); len(got.others) != 0 || got.others == nil {
		t.Fatalf("a run-owner-only caller saw %v", got.others)
	}
}

// The solo device has no name: still_live names it as Python's str() did. The runtime's own background devices (the shared-cache
// build and its LaunchServices device) are never ones the call meant, and a record that ended is not live even while its
// supervisor still runs.
func TestTheCheckNamesTheSoloDeviceNoneAndLeavesOutTheBackgroundDevices(t *testing.T) {
	solo := strings.Replace(liveDoc, `"device":"d1",`, "", 1)
	bg := strings.NewReplacer(`"device":"d1"`, `"device":"bgcache"`, `"id":"s1"`, `"id":"s2"`, `4242`, `4343`).Replace(liveDoc)
	ls := strings.Replace(liveDoc, `"device":"d1"`, `"device":"bgls"`, 1)                                                // its supervisor 4242 runs
	over := strings.NewReplacer(`"device":"d1"`, `"device":"d3"`, `"state":"ready"`, `"state":"ended"`).Replace(liveDoc) // 4242 runs
	h := newDown(t, map[string]string{soloKey: solo, "bgcache": bg, "bgls": ls, "d3": over})
	got := h.check(nil, checkIn(false, 0, [2]string{"", "s1"}, [2]string{"bgcache", "s2"}, [2]string{"bgls", "s1"}, [2]string{"d3", "s1"}))
	if !slices.Equal(got.live, []string{"None"}) {
		t.Fatalf("still live %v", got.live)
	}
}
