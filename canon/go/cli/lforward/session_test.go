package lforward

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func once(f *fakeChan) func(int) (*fakeChan, error) {
	return func(int) (*fakeChan, error) { return f, nil }
}

// The box opens a connection, the laptop carries it to the target, and bytes and the end of stream go both ways.
func TestBytesAndEndOfStreamGoBothWays(t *testing.T) {
	target := echoTarget(t)
	f := newFakeChan("")
	h := startDaemon(t, target, fastTiming(), once(f))
	f.hello(t, "s1")
	if err := f.box.Send(FrameOpen, 1, []byte(`{"id":"8081"}`)); err != nil {
		t.Fatal(err)
	}
	f.next(t, FrameOpened)
	payload := bytes.Repeat([]byte("frostline"), 20000) // several frames' worth
	if err := f.box.Send(FrameData, 1, payload); err != nil {
		t.Fatal(err)
	}
	got := 0
	for got < len(payload) {
		got += len(f.next(t, FrameData).Payload)
	}
	if err := f.box.Send(FrameEOF, 1, nil); err != nil {
		t.Fatal(err)
	}
	f.next(t, FrameEOF)
	st := h.state(t, func(s *State) bool { return s.Connections == 1 && s.BytesToDevice >= int64(len(payload)) })
	if st.Address != "10.0.0.2" || st.Session != "s1" || Health(&st) != "listening" {
		t.Fatalf("state %+v", st)
	}
}

// The box names a forward, never a target: an OPEN for another id is refused.
func TestTheBoxNamesAForwardNeverATarget(t *testing.T) {
	target := echoTarget(t)
	f := newFakeChan("")
	startDaemon(t, target, fastTiming(), once(f))
	f.hello(t, "s1")
	_ = f.box.Send(FrameOpen, 1, []byte(`{"id":"9999"}`))
	if got := string(f.next(t, FrameFail).Payload); got != "unknown forward" {
		t.Fatalf("refusal %q", got)
	}
	_ = f.box.Send(FrameOpen, 2, []byte(`not json`))
	f.next(t, FrameFail)
}

// A target that is not on this machine's loopback is never dialled, whatever the box asks for.
func TestATargetOffTheLoopbackIsNeverDialled(t *testing.T) {
	f := newFakeChan("")
	h := startDaemon(t, "metro.example.test:8081", fastTiming(), once(f))
	f.hello(t, "s1")
	_ = f.box.Send(FrameOpen, 3, []byte(`{"id":"8081"}`))
	if got := string(f.next(t, FrameFail).Payload); got != "not allowed" {
		t.Fatalf("refusal %q", got)
	}
	if st := h.state(t, func(s *State) bool { return s.Failed == 1 }); st.Connections != 0 {
		t.Fatalf("a connection was made: %+v", st)
	}
}

// One forward holds at most MaxOpen connections, however fast the box opens them; the refusal names the limit.
func TestTheOpenConnectionLimitHolds(t *testing.T) {
	f := newFakeChan("")
	h := startDaemon(t, holdTarget(t), fastTiming(), once(f))
	f.hello(t, "s1")
	for id := uint32(1); id <= MaxOpen; id++ {
		for { // the rate limit lets 100 through at once and refills at 50 a second: wait out a rate refusal
			_ = f.box.Send(FrameOpen, id, []byte(`{"id":"8081"}`))
			frame := f.next2(t, FrameOpened, FrameFail)
			if frame.Type == FrameOpened {
				break
			}
			if !strings.Contains(string(frame.Payload), "per second") {
				t.Fatalf("connection %d refused: %q", id, frame.Payload)
			}
			time.Sleep(25 * time.Millisecond)
		}
	}
	_ = f.box.Send(FrameOpen, MaxOpen+1, []byte(`{"id":"8081"}`))
	frame := f.next2(t, FrameOpened, FrameFail)
	if frame.Type != FrameFail || !strings.Contains(string(frame.Payload), "too many open connections") {
		t.Fatalf("the %dth connection: frame %d %q", MaxOpen+1, frame.Type, frame.Payload)
	}
	h.state(t, func(s *State) bool { return s.Open == MaxOpen && s.Limited >= 1 })
}

// A burst of new connections past the rate is refused, and the refusal says so.
func TestNewConnectionsAreRateLimited(t *testing.T) {
	f := newFakeChan("")
	startDaemon(t, holdTarget(t), fastTiming(), once(f))
	f.hello(t, "s1")
	refused := 0
	for id := uint32(1); id <= OpenBurst+30; id++ {
		_ = f.box.Send(FrameOpen, id, []byte(`{"id":"8081"}`))
		if f.next2(t, FrameOpened, FrameFail).Type == FrameFail {
			refused++
		}
	}
	if refused == 0 {
		t.Fatal("no connection was refused past the burst")
	}
}

// next2 is the next frame of either type.
func (f *fakeChan) next2(t *testing.T, a, b byte) Frame {
	t.Helper()
	deadline := time.After(wait)
	for {
		select {
		case frame, ok := <-f.frames:
			if !ok {
				t.Fatal("the channel ended")
			}
			if frame.Type == a || frame.Type == b {
				return frame
			}
		case <-deadline:
			t.Fatalf("no frame %d or %d", a, b)
		}
	}
}

// A channel that drops is replaced: the daemon dials again, keeps the same forward, counts the reconnect and clears the note.
func TestADroppedChannelIsBroughtBack(t *testing.T) {
	var first, second *fakeChan
	h := startDaemon(t, echoTarget(t), fastTiming(), func(n int) (*fakeChan, error) {
		switch n {
		case 1:
			first = newFakeChan("")
			return first, nil
		case 2:
			return nil, errNoBox // the first retry finds the box unreachable
		}
		second = newFakeChan("")
		return second, nil
	})
	f := h.serve.channel(t)
	f.hello(t, "s1")
	h.state(t, func(s *State) bool { return s.Address != "" })
	f.hangup()
	h.state(t, func(s *State) bool { return s.ReconnectingFrom != 0 && Health(s) == "reconnecting" })
	second = h.serve.channel(t)
	second.hello(t, "s1")
	st := h.state(t, func(s *State) bool { return s.Reconnects == 1 && s.ReconnectingFrom == 0 })
	if st.LastError != "" || Health(&st) != "listening" {
		t.Fatalf("state after the reconnect %+v", st)
	}
	if h.serve.dials.Load() != 3 {
		t.Fatalf("%d dials", h.serve.dials.Load())
	}
	// and it still carries traffic
	_ = second.box.Send(FrameOpen, 7, []byte(`{"id":"8081"}`))
	second.next(t, FrameOpened)
}

// A box that moved to another session ends the forward: it belonged to the old one.
func TestANewBoxSessionEndsTheForward(t *testing.T) {
	h := startDaemon(t, echoTarget(t), fastTiming(), func(int) (*fakeChan, error) { return newFakeChan(""), nil })
	f := h.serve.channel(t)
	f.hello(t, "s1")
	h.state(t, func(s *State) bool { return s.Address != "" })
	f.hangup()
	g := h.serve.channel(t)
	g.hello(t, "s2")
	if code := h.exit(t); code != 0 {
		t.Fatalf("exit %d", code)
	}
	if len(h.store.List("c", "d")) != 0 {
		t.Fatal("the state file stayed")
	}
}

// Revoke: the first call that finds the token refused stops the forward for good (no endless retries), leaves a note for
// `forward status`, and takes its files away.
//
// The refused dial ends the daemon: a third dial fails at once (every later one would be refused the same way, 5 ms apart). Each
// wait only bounds a hang, as in TestRevokeIsToldByTheExitCodeNotTheWording: the state writes between the drop and the end are
// what a loaded runner stalls (12-09: 7 s; 12-10 this test: "the daemon did not stop" at the old 5 s whole-run bound).
func TestARevokedTokenStopsTheForward(t *testing.T) {
	dialed := make(chan struct{}, 64)
	h := startDaemon(t, echoTarget(t), fastTiming(), func(n int) (*fakeChan, error) {
		dialed <- struct{}{}
		if n == 1 {
			return newFakeChan(""), nil
		}
		f := newFakeChanExit("frostline: The box refused the token (revoked)", ExitTokenRefused)
		f.hangup() // serve answered, and hung up
		return f, nil
	})
	f := h.serve.channelWithin(t, time.Minute)
	f.hello(t, "s1")
	h.stateWithin(t, time.Minute, func(s *State) bool { return s.Address != "" })
	f.hangup()
	if code := h.exitWhileDialingWithin(t, dialed, 2, time.Minute); code != 0 {
		t.Fatalf("exit %d", code)
	}
	if n := h.serve.dials.Load(); n != 2 {
		t.Fatalf("%d dials: the daemon kept trying after the token was refused", n)
	}
	if len(h.store.List("c", "d")) != 0 {
		t.Fatal("the live state file stayed")
	}
	recent := h.store.Recent("c", "d")
	if len(recent) != 1 || recent[0].Health != "ended" || !strings.Contains(recent[0].LastError, "no longer accepts") && recent[0].EndedAt == 0 {
		t.Fatalf("ended note %+v", recent)
	}
	for _, name := range listNames(h.store.Dir()) {
		if strings.HasSuffix(name, ".lock") {
			t.Fatalf("lock left: %s", name)
		}
	}
}

// A token without the permission is a typed refusal at the start, with the next step, and no daemon is left.
func TestAStartWithoutThePermissionIsRefused(t *testing.T) {
	h := startDaemon(t, echoTarget(t), fastTiming(), func(int) (*fakeChan, error) {
		f := newFakeChanExit("frostline: this token is outside the token's scope: requires the forward permission", ExitOutsideScope)
		f.hangup()
		return f, nil
	})
	if code := h.exit(t); code != 1 {
		t.Fatalf("exit %d", code)
	}
	data, err := readPrivate(strings.TrimSuffix(h.store.StatePath("c", "d", "8081"), ".json") + ".err")
	if err != nil || !strings.Contains(string(data), `"unauthorized"`) || !strings.Contains(string(data), "forward permission") {
		t.Fatalf("error note %q, %v", data, err)
	}
}

// Ctrl-C: the daemon says BYE to the box and stops; a box that does not hang up is cut after the grace.
func TestCtrlCSaysByeAndStops(t *testing.T) {
	for _, polite := range []bool{true, false} {
		t.Run(fmt.Sprintf("box hangs up %v", polite), func(t *testing.T) {
			f := newFakeChan("")
			h := startDaemon(t, echoTarget(t), fastTiming(), once(f))
			f.hello(t, "s1")
			h.state(t, func(s *State) bool { return s.Address != "" })
			start := time.Now()
			h.cancel()
			f.next(t, FrameBye)
			if polite {
				f.hangup()
			}
			if code := h.exit(t); code != 0 {
				t.Fatalf("exit %d", code)
			}
			if time.Since(start) > 3*time.Second {
				t.Fatalf("stopping took %s", time.Since(start))
			}
			if n := h.serve.dials.Load(); n != 1 {
				t.Fatalf("%d dials: the daemon reconnected after Ctrl-C", n)
			}
			if len(h.store.List("c", "d")) != 0 {
				t.Fatal("the state file stayed")
			}
		})
	}
}

// A box that goes quiet is declared dead after Silence and replaced; a live one that answers pings is left alone.
func TestASilentBoxIsReplaced(t *testing.T) {
	timing := fastTiming()
	timing.Ping, timing.Silence = 10*time.Millisecond, 60*time.Millisecond
	h := startDaemon(t, echoTarget(t), timing, func(int) (*fakeChan, error) { return newFakeChan(""), nil })
	f := h.serve.channel(t)
	f.hello(t, "s1") // and then nothing, not even pongs
	g := h.serve.channel(t)
	g.hello(t, "s1")
	h.state(t, func(s *State) bool { return s.Reconnects >= 1 })
}

// A box that sends a frame larger than the format allows is dropped like a dead channel, and nothing that size is allocated.
func TestABoxThatBreaksTheFrameFormatIsDropped(t *testing.T) {
	h := startDaemon(t, echoTarget(t), fastTiming(), func(int) (*fakeChan, error) { return newFakeChan(""), nil })
	f := h.serve.channel(t)
	f.hello(t, "s1")
	h.state(t, func(s *State) bool { return s.Address != "" })
	if _, err := f.rawOut.Write([]byte{FrameData, 0, 0, 0, 1, 0xff, 0xff, 0xff, 0xff}); err != nil { // a header claiming 4 GiB
		t.Fatal(err)
	}
	g := h.serve.channel(t)
	g.hello(t, "s1")
	h.state(t, func(s *State) bool { return s.Reconnects == 1 })
}

func TestFramesAreBounded(t *testing.T) {
	var buf bytes.Buffer
	m := NewMux(&buf, &buf)
	if err := m.Send(FrameData, 1, make([]byte, MaxPayload+1)); !errors.Is(err, ErrFrame) {
		t.Fatalf("an oversized frame was sent: %v", err)
	}
	buf.Reset()
	buf.Write([]byte{FrameData, 0, 0, 0, 1, 0xff, 0xff, 0xff, 0xff})
	if _, err := m.Recv(); !errors.Is(err, ErrFrame) {
		t.Fatalf("an oversized frame was read: %v", err)
	}
	buf.Reset()
	if err := m.Send(FrameData, 9, []byte("abc")); err != nil {
		t.Fatal(err)
	}
	if frame, err := m.Recv(); err != nil || frame.Conn != 9 || string(frame.Payload) != "abc" || frame.Type != FrameData {
		t.Fatalf("round trip %+v %v", frame, err)
	}
	buf.Write([]byte{FrameData, 0, 0}) // cut inside a header
	if _, err := m.Recv(); !errors.Is(err, io.EOF) {
		t.Fatalf("a cut frame: %v", err)
	}
}

// The first start learns that the box has no forward to give and says why.
func TestAStartTheBoxEndsIsReportedWithItsReason(t *testing.T) {
	h := startDaemon(t, echoTarget(t), fastTiming(), func(int) (*fakeChan, error) { return newFakeChan(""), nil })
	f := h.serve.channel(t)
	_ = f.box.Send(FrameBye, 0, []byte(`{"message":"port 8081 is taken by another forward"}`))
	if code := h.exit(t); code != 1 {
		t.Fatalf("exit %d", code)
	}
	data, err := os.ReadFile(strings.TrimSuffix(h.store.StatePath("c", "d", "8081"), ".json") + ".err")
	if err != nil || !strings.Contains(string(data), "taken by another forward") {
		t.Fatalf("%q %v", data, err)
	}
}

// A box end that a rule refuses (a private device without its key) says so and what to do, and the command ends as each other refused one.
func TestAForwardThatARuleRefusesSaysWhyAndWhatToDo(t *testing.T) {
	for _, row := range []struct {
		bye, kind, next string
		code            int
	}{
		{`{"error":"permission","message":"device d is private: only a call with its key reaches it","hint":"give the key's file"}`, notAllowed, "give the key's file", 2},
		{`{"error":"usage","message":"a port is 1-65535"}`, "no-forward", "", 1},
	} {
		store, spec := Store{Root: privateRoot(t)}, Spec{ID: "8081", Port: 8081, To: "localhost:8081"}
		serve := newFakeServe(func(int) (*fakeChan, error) { return newFakeChan(""), nil })
		daemon := NewDaemon(&Config{Dial: serve.Dial, Store: store, Context: "c", Device: "d", Spec: spec, Timing: fastTiming()})
		_, fail := Start(t.Context(), store, "c", "d", spec, launcher(func() {
			go func() { _ = serve.channel(t).box.Send(FrameBye, 0, []byte(row.bye)) }()
			daemon.Run(t.Context())
			time.Sleep(time.Second)
		}), wait)
		if fail == nil || fail.Kind != row.kind || fail.Said("d").Hint != row.next || fail.Said("d").Next != "" || fail.Code != row.code || !strings.Contains(row.bye, fail.Message) {
			t.Fatalf("%s: %+v", row.bye, fail)
		}
	}
}

func TestDialingAnUnreachableTargetFailsOneConnectionNotTheForward(t *testing.T) {
	ln := listen(t)
	dead := ln.Addr().String()
	_ = ln.Close()
	f := newFakeChan("")
	h := startDaemon(t, dead, fastTiming(), once(f))
	f.hello(t, "s1")
	_ = f.box.Send(FrameOpen, 1, []byte(`{"id":"8081"}`))
	if got := string(f.next(t, FrameFail).Payload); got != "target unreachable" { // never the address or the resolver's words
		t.Fatalf("the box was told %q", got)
	}
	st := h.state(t, func(s *State) bool { return s.TargetHealth == "unreachable" })
	if Health(&st) != "listening" {
		t.Fatalf("health %q", Health(&st))
	}
}

// The note of a forward that did not start names the phone of its call.
func TestAStartsErrorNoteNamesThePhoneOfTheCall(t *testing.T) {
	d := NewDaemon(&Config{Store: Store{Root: t.TempDir()}, Context: "c", Device: "d1", Spec: Spec{Port: 8081}})
	if err := os.MkdirAll(filepath.Dir(d.statePath()), 0o700); err != nil {
		t.Fatal(err)
	}
	d.writeErr("exists", "port 8081 is already forwarded", endForward("c", 8081))
	data, err := readPrivate(strings.TrimSuffix(d.statePath(), ".json") + ".err")
	if err != nil || !strings.Contains(string(data), `"next":"frostline --device d1 --context c `) {
		t.Fatalf("error note %q, %v", data, err)
	}
}
