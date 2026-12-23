package lifecycleverbs

import (
	"context"
	"encoding/json"
	"io"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/internal/events"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

// lineOf is `device list`'s waiting rows by device, and its plain lines, as c's caller reads them.
func lineOf(t *testing.T, line *Line, now time.Time, scope func(*service.Request)) (map[string]map[string]any, string) {
	t.Helper()
	reads := psReads(t, map[string]string{})
	reads.Now = func() time.Time { return now }
	reads.HostCPUs = func() []int { return []int{0} }
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	rows, text := map[string]map[string]any{}, ""
	for _, mode := range []wire.OutputMode{wire.OutputJSON, wire.OutputHuman} {
		var out statusOut
		c := memberCall(t, "device list", `{}`, "alice", &out, mode)
		if scope != nil {
			scope(c)
		}
		if _, err := (&Devices{Line: line, Reads: reads}).Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		if mode != wire.OutputJSON {
			text = out.String()
			continue
		}
		reply := jsonOut(t, &out)
		if devices, _ := reply["devices"].([]any); len(devices) != 0 || reply["live"] != 0.0 {
			t.Fatalf("an up in line is no device yet: %v", reply)
		}
		list, _ := reply["waiting"].([]any)
		for _, r := range list {
			row, _ := r.(map[string]any)
			rows[str(row, "device")] = row
		}
	}
	return rows, text
}

// sayingBoot is a runtime that says a line while it starts the launch, as an up in line does.
type sayingBoot struct{ launcherStub }

func (b *sayingBoot) Boot(_ context.Context, _ ports.RunAs, spec *ports.BootSpec) (ports.Launch, error) {
	if spec.Say != nil {
		spec.Say("frostline up: waiting in line (starting), 2 s so far")
	}
	return b.started, b.err
}

// The caller of an up hears that it waits in line, on standard error only, unless it asked for no progress.
func TestAnUpInLineIsHeardByItsCaller(t *testing.T) {
	done := ports.Report{"ok": json.RawMessage(`true`), "already": json.RawMessage(`true`), "state": json.RawMessage(`"ready"`)}
	for name, tc := range map[string]struct {
		env  map[string]string
		want string
	}{
		"heard":       {nil, "frostline up: waiting in line (starting), 2 s so far\n"},
		"no progress": {map[string]string{"FROSTLINE_NO_PROGRESS": "1"}, ""},
	} {
		var out, errOut strings.Builder
		h := &Up{Runtime: &sayingBoot{launcherStub{Runtime: &fake.Runtime{}, started: ports.Launch{Done: done}}}}
		c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &errOut, Args: upArgs(t), Env: tc.env}
		if r, err := h.Handle(t.Context(), c); err != nil || r.Code != 0 || errOut.String() != tc.want || !json.Valid([]byte(out.String())) {
			t.Errorf("%s: %+v %v, stderr %q, want %q, stdout %q", name, r, err, errOut.String(), tc.want, out.String())
		}
	}
}

// slowBoot is a runtime whose launch step reads a cold disk: it ends once the caller's screen shows what the test waits for.
type slowBoot struct {
	screen *screen
	want   string
	launcherStub
}

func (b *slowBoot) Boot(ctx context.Context, _ ports.RunAs, _ *ports.BootSpec) (ports.Launch, error) {
	for !strings.Contains(b.screen.String(), b.want) {
		select {
		case <-ctx.Done():
			return ports.Launch{}, ctx.Err()
		case <-time.After(5 * time.Millisecond):
		}
	}
	return b.started, b.err
}

// screen is a stderr that the progress line's ticker and the test share.
type screen struct {
	text strings.Builder
	mu   sync.Mutex
}

func (s *screen) Write(b []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.text.Write(b)
}

func (s *screen) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.text.String()
}

// After a machine was off, the steps before the launch's record took over ten seconds and `up` showed nothing. Its line is there
// from the call on, its clock begins with the call, and a refusal is printed on a clear line.
func TestAnUpShowsItsLineBeforeTheLaunchHasARecord(t *testing.T) {
	t.Parallel()
	ctx, cancel := context.WithTimeout(t.Context(), 20*time.Second)
	defer cancel()
	seen, t0 := &screen{}, time.Unix(1_800_000_000, 0)
	var calls atomic.Int64
	h := &Up{Runtime: &slowBoot{seen, "Preparing the device · 12 s",
		launcherStub{Runtime: &fake.Runtime{}, err: stepErr("busy", "Demo is already running on this device.", nil)}}}
	h.Now = func() time.Time { // the call's own time, then twelve seconds on
		if calls.Add(1) == 1 {
			return t0
		}
		return t0.Add(12 * time.Second)
	}
	c := &service.Request{Output: wire.OutputHuman, TTY: wire.TTY{Stderr: true}, Stdout: io.Discard, Stderr: seen, Args: upArgs(t)}
	if r, err := h.Handle(ctx, c); err != nil || r.Code != 4 {
		t.Fatalf("reply %+v, %v", r, err)
	}
	line, refusal, cleared := strings.Cut(seen.String(), " s\r\x1b[K")
	for strings.Contains(refusal, " s\r\x1b[K") {
		_, refusal, cleared = strings.Cut(refusal, " s\r\x1b[K")
	}
	if !strings.HasPrefix(line, "\r\x1b[K  ⠙ Launching Demo  Preparing the device · 12") || !cleared ||
		!strings.Contains(refusal, "already running") || strings.Contains(refusal, "Launching") {
		t.Fatalf("on the screen: %q", seen.String())
	}
}

// What the runtime says itself (a place in line) is not drawn over by the line of the steps before the launch.
func TestTheRuntimesWordsStandAlone(t *testing.T) {
	t.Parallel()
	seen, t0 := &screen{}, time.Unix(1_800_000_000, 0)
	p := &launchProgress{w: seen, tty: true, app: "Demo", begun: t0}
	p.stepLook(t0.Add(time.Second))
	p.say("frostline up: waiting in line (starting), 2 s so far")
	p.stepLook(t0.Add(3 * time.Second))
	p.look(t0.Add(4*time.Second), "launching", "")
	p.done()
	p.done()
	want := "\r\x1b[K  ⠙ Launching Demo  Preparing the device · 1 s\r\x1b[Kfrostline up: waiting in line (starting), 2 s so far\n" +
		"\r\x1b[K  ⠹ Launching Demo  Starting iOS · 4 s\r\x1b[K"
	if seen.String() != want {
		t.Fatalf("on the screen: %q\nwant %q", seen.String(), want)
	}
	var none *launchProgress
	none.busy(t.Context(), time.Now)() // a call with nowhere to say it
}

// An up that waits in line has no session record, and a page took 89 s of it for a hang: `device list` says that it waits, for
// how long and why, until it is let in or ends.
func TestAnUpInLineIsListedWithItsReason(t *testing.T) {
	pid := os.Getpid()
	ino, known := events.Inode(pid)
	if !known {
		t.Skip("no pidfs here")
	}
	now, line := time.Unix(1100, 0), &Line{}
	h := &Admit{Line: line, Inode: func(p int) (uint64, bool) { return ino, p == pid }, Runs: func(int, uint64) bool { return true }}
	burstBox(t, h, map[string]string{}, 4, 0.8, &now)
	askAs := func(args string, as int) map[string]any {
		t.Helper()
		var out statusOut
		c := memberCall(t, "_admit", args, "alice", &out, wire.OutputJSON)
		c.Principal.PID = int32(as) //nolint:gosec // a pid
		if _, err := h.Handle(t.Context(), c); err != nil {
			t.Fatal(err)
		}
		return jsonOut(t, &out)
	}
	askAs(`{"for_device":"w1","hold":true}`, pid)
	askAs(`{"for_device":"w2","hold":true}`, pid)
	if rows, _ := lineOf(t, line, now, nil); len(rows) != 0 {
		t.Fatalf("both were let in: %v", rows)
	}
	askAs(`{"for_device":"w4"}`, pid) // only looks
	for range 5 {
		if obj := askAs(`{"for_device":"w3","hold":true}`, pid); obj["admit"] != false {
			t.Fatalf("the start pace on 4 vCPUs is 2: %v", obj)
		}
		now = now.Add(2 * time.Second)
	}
	rows, text := lineOf(t, line, now, nil)
	w := rows["w3"]
	if len(rows) != 1 || w["state"] != "waiting" || w["reason"] != "starting" || w["waited_s"] != 10.0 || w["since"] != 1100.0 ||
		!strings.Contains(str(w, "why"), "devices are starting") {
		t.Fatalf("waiting = %v", rows)
	}
	if !strings.Contains(text, "w3 waits in line to start, 10 s so far (starting): 2 devices are starting") {
		t.Fatalf("plain: %s", text)
	}
	// an agent reads the waits of its own devices only
	mine := func(device string) func(*service.Request) {
		return func(c *service.Request) {
			c.SetCustody(func(d, _ string) (string, string, bool) { return "", "", d == device }, nil, nil, nil)
			c.RunOwnerOnly = true
		}
	}
	if theirs, _ := lineOf(t, line, now, mine("other")); len(theirs) != 0 {
		t.Fatalf("another agent's list names w3: %v", theirs)
	}
	if own, _ := lineOf(t, line, now, mine("w3")); len(own) != 1 {
		t.Fatalf("its own agent does not see w3: %v", own)
	}
	h.granted = nil
	if obj := askAs(`{"for_device":"w3","hold":true}`, pid); obj["admit"] != true {
		t.Fatalf("nothing starts now: %v", obj)
	}
	if left, _ := lineOf(t, line, now, nil); len(left) != 0 {
		t.Fatalf("w3 was let in: %v", left)
	}
}

func TestAWaitEndsWithItsUp(t *testing.T) {
	now, line := time.Unix(1100, 0), &Line{}
	line.wait("gone", &inLine{asked: now, reason: "cpu", why: "x", pid: os.Getpid(), ino: 1}) // the pid is another process's now
	line.wait("quiet", &inLine{asked: now, reason: "cpu", why: "x"})                          // not known by its pid
	if rows, _ := lineOf(t, line, now, nil); len(rows) != 1 || rows["quiet"] == nil {
		t.Fatalf("waiting = %v", rows)
	}
	if rows, _ := lineOf(t, line, now.Add(lineQuiet+time.Second), nil); len(rows) != 0 {
		t.Fatalf("an up that no longer asks still waits: %v", rows)
	}
}
