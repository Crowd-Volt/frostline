package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

// bootRuntime is a launch step that the test holds open, then lets publish its record.
type bootRuntime struct {
	*fake.Runtime
	h       *downHarness
	entered chan struct{}
	release chan struct{}
	record  string // what the step published for d1 by its return ("" for nothing)
	boots   int
}

func (b *bootRuntime) Boot(context.Context, ports.RunAs, *ports.BootSpec) (ports.Launch, error) {
	b.boots++
	close(b.entered)
	<-b.release
	if b.record == "" {
		return ports.Launch{Done: ports.Report{"ok": json.RawMessage(`true`)}}, nil
	}
	b.h.mu.Lock()
	b.h.docs["d1"] = b.record
	b.h.mu.Unlock()
	return ports.Launch{Session: "s1", WaitS: 0.2}, nil
}

func (b *bootRuntime) Settle(context.Context, ports.RunAs, *ports.BootSpec, *ports.Launch, ports.Observed) (ports.Report, error) {
	return ports.Report{"ok": json.RawMessage(`false`), "error": json.RawMessage(`"launch-failed"`)}, nil
}

// heldGate holds an up before it asks the runtime for anything, where an upload or the team box's precheck takes its time.
type heldGate struct{ entered, release chan struct{} }

func (g heldGate) Room(context.Context) (*ports.SlotRefusal, error) {
	close(g.entered)
	<-g.release
	return nil, nil //nolint:nilnil // room
}

type upCall struct {
	done chan struct{}
	out  bytes.Buffer
}

func startUp(t *testing.T, up *Up) *upCall {
	t.Helper()
	u := &upCall{done: make(chan struct{})}
	c := &service.Request{Output: wire.OutputJSON, Stdout: &u.out, Stderr: &strings.Builder{}, Args: upArgs(t), Device: "d1"}
	go func() {
		defer close(u.done)
		_, _ = up.Handle(t.Context(), c)
	}()
	return u
}

type downCall struct {
	done chan struct{}
	obj  map[string]any
	code int
}

func startDown(t *testing.T, down *Down, raw string) *downCall {
	t.Helper()
	d := &downCall{done: make(chan struct{})}
	var out bytes.Buffer
	c := &service.Request{Caller: service.Caller{Principal: member}, Stdout: &out, Output: wire.OutputJSON, Args: downArgs(t, raw), Device: "d1"}
	go func() {
		defer close(d.done)
		reply, err := down.Handle(t.Context(), c)
		if err == nil {
			d.code = reply.Code
			_ = json.Unmarshal(bytes.TrimSpace(out.Bytes()), &d.obj)
		}
	}()
	return d
}

func finished(t *testing.T, what string, done <-chan struct{}) {
	t.Helper()
	select {
	case <-done:
	case <-time.After(10 * time.Second):
		t.Fatalf("the %s did not return", what)
	}
}

// waitCancelled waits until the down has marked the up that is in flight.
func waitCancelled(t *testing.T, l *launches) {
	t.Helper()
	for end := time.Now().Add(5 * time.Second); time.Now().Before(end); time.Sleep(time.Millisecond) {
		l.mu.Lock()
		marked := len(l.pending) == 1 && l.pending[0].cancelled
		l.mu.Unlock()
		if marked {
			return
		}
	}
	t.Fatal("the down never cancelled the up in flight")
}

func bootPair(h *downHarness, rt *bootRuntime, gate ports.SlotGate) (*Up, *Down, *launches) {
	l := &launches{}
	down := h.down()
	down.ups = l
	return &Up{Runtime: rt, Sessions: h, Slots: gate, ups: l, Reads: down.Reads}, down, l
}

// A down at any point of an up answers ok, and nothing of the launch goes on. These are the points in the order an up passes them.
func TestADownBeforeTheUpAsksTheRuntimeCancelsIt(t *testing.T) {
	h := newDown(t, map[string]string{})
	rt := &bootRuntime{Runtime: &fake.Runtime{}, h: h, entered: make(chan struct{}), release: make(chan struct{}), record: bootDoc}
	gate := heldGate{entered: make(chan struct{}), release: make(chan struct{})}
	up, down, l := bootPair(h, rt, gate)
	u := startUp(t, up)
	<-gate.entered
	d := startDown(t, down, `{}`)
	waitCancelled(t, l)
	close(gate.release)
	finished(t, "down", d.done)
	finished(t, "up", u.done)
	if d.code != 0 || d.obj["ok"] != true || d.obj["cancelled_launch"] != true || rt.boots != 0 {
		t.Fatalf("down: %d %v (boots %d)", d.code, d.obj, rt.boots)
	}
	if !strings.Contains(u.out.String(), "down stopped the launch before it started") {
		t.Fatalf("up: %s", u.out.String())
	}
}

func TestADownInsideTheLaunchStepWaitsForItAndStopsWhatItStarted(t *testing.T) {
	h := newDown(t, map[string]string{})
	rt := &bootRuntime{Runtime: &fake.Runtime{}, h: h, entered: make(chan struct{}), release: make(chan struct{}), record: bootDoc}
	up, down, l := bootPair(h, rt, nil)
	u := startUp(t, up)
	<-rt.entered
	d := startDown(t, down, `{}`)
	waitCancelled(t, l)
	select {
	case <-d.done:
		t.Fatalf("the down answered while the launch step ran: %v", d.obj)
	case <-time.After(100 * time.Millisecond):
	}
	close(rt.release)
	finished(t, "down", d.done)
	finished(t, "up", u.done)
	if d.code != 0 || d.obj["ok"] != true || h.state("d1") != "ended" {
		t.Fatalf("down: %d %v, record %q", d.code, d.obj, h.state("d1"))
	}
	h.wantLog("begin", "ask", "merge:stop_by", "exit:4242", "finish", "merge:state,ended", "end")
}

func TestADownWhoseUpStartsNothingIsOk(t *testing.T) {
	h := newDown(t, map[string]string{})
	rt := &bootRuntime{Runtime: &fake.Runtime{}, h: h, entered: make(chan struct{}), release: make(chan struct{})}
	up, down, l := bootPair(h, rt, nil)
	u := startUp(t, up)
	<-rt.entered
	d := startDown(t, down, `{}`)
	waitCancelled(t, l)
	close(rt.release)
	finished(t, "down", d.done)
	finished(t, "up", u.done)
	if d.code != 0 || d.obj["ok"] != true || d.obj["cancelled_launch"] != true {
		t.Fatalf("down: %d %v", d.code, d.obj)
	}
}

// An up ends sessions of its own (a background recording, an idle exec host) with `down --session`: waiting for the up in flight
// there would be waiting for itself.
func TestADownThatNamesASessionDoesNotWaitForAnUp(t *testing.T) {
	h := newDown(t, map[string]string{"d1": liveDoc})
	_, down, l := bootPair(h, nil, nil)
	l.begin("d1", time.Unix(1099, 0))
	d := startDown(t, down, `{"session":"s1"}`)
	finished(t, "down", d.done)
	if d.code != 0 || d.obj["ok"] != true || l.pending[0].cancelled {
		t.Fatalf("down: %d %v", d.code, d.obj)
	}
}

func TestADownGivesUpOnAnUpThatNeverLeavesItsLaunchStep(t *testing.T) {
	h := newDown(t, map[string]string{})
	_, down, l := bootPair(h, nil, nil)
	l.begin("d1", time.Unix(1099, 0))
	d := startDown(t, down, `{"timeout":0.1}`)
	finished(t, "down", d.done)
	if d.code == 0 || d.obj["error"] != "timeout" || d.obj["stopping"] != true {
		t.Fatalf("down: %d %v", d.code, d.obj)
	}
}

func TestADownStartedBeforeLeavesALaterUpAlone(t *testing.T) {
	l := &launches{}
	l.begin("d1", time.Unix(1000, 0))
	l.begin("d1", time.Unix(2000, 0))
	l.begin("d2", time.Unix(1000, 0))
	before := 1500.0
	got := l.cancel(coveredBy("d1", lifecycle.DownAsk{StartedBefore: &before}))
	if len(got) != 1 || got[0].began.Unix() != 1000 {
		t.Fatalf("covered %d", len(got))
	}
	if n := len(l.cancel(coveredBy("d1", lifecycle.DownAsk{Unclaimed: true}))); n != 0 {
		t.Fatalf("--only-unclaimed covered %d launches", n)
	}
}

// The record is published before the supervisor starts: a down there gives it a moment to name itself, and ends a launch whose
// client was killed in between.
func TestADownOfALaunchThatNeverNamesASupervisorEndsIt(t *testing.T) {
	h := newDown(t, map[string]string{"d1": `{"id":"s1","device":"d1","state":"booting","t_up":1099}`})
	reply, obj := h.call(member, "d1", `{}`)
	if reply.Err != nil || obj["ok"] != true || h.state("d1") != "ended" {
		t.Fatalf("down: %+v %v, record %q", reply.Err, obj, h.state("d1"))
	}
	h.wantLog("begin", "ask", "merge:stop_by", "finish", "merge:state,ended", "end")
}

// namingSessions has the supervisor name itself at the third read of the record.
type namingSessions struct {
	*downHarness
	reads int
}

func (n *namingSessions) Get(ctx context.Context, key string) ([]byte, bool, error) {
	if n.reads++; n.reads == 3 {
		n.docs[key] = bootDoc
	}
	return n.downHarness.Get(ctx, key)
}

func TestADownWaitsForTheSupervisorThatIsAboutToNameItself(t *testing.T) {
	h := newDown(t, map[string]string{"d1": `{"id":"s1","device":"d1","state":"booting","t_up":1099}`})
	down := h.down()
	down.Sessions, down.Appear = &namingSessions{downHarness: h}, 5*time.Second
	d := startDown(t, down, `{}`)
	finished(t, "down", d.done)
	if d.code != 0 || d.obj["ok"] != true {
		t.Fatalf("down: %d %v", d.code, d.obj)
	}
	h.wantLog("begin", "ask", "merge:stop_by", "exit:4242", "finish", "merge:state,ended", "end")
}
