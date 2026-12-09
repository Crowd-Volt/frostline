package lforward

import (
	"io"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// A box end that stops reading must not make the daemon unstoppable (REVIEW-1709 S1): the silence check fires even while a ping
// write is stuck, and a stop reaches the cut without waiting for the BYE to be written.
func blockedWriteChan() *fakeChan {
	toBoxR, toBoxW := io.Pipe() // nobody reads toBoxR: every write blocks
	fromBoxR, fromBoxW := io.Pipe()
	var once sync.Once
	kill := func() { once.Do(func() { _ = toBoxW.Close(); _ = fromBoxW.Close(); _ = toBoxR.Close() }) }
	go func() {
		_ = NewMux(nil, fromBoxW).Send(FrameHello, 0, []byte(`{"address":"10.0.0.2","session":"s1"}`))
	}()
	return &fakeChan{ch: &Channel{In: toBoxW, Out: fromBoxR, Kill: kill}, hangup: kill}
}

func TestSilenceIsNoticedWhenWritesBlock(t *testing.T) {
	timing := fastTiming()
	timing.Ping, timing.Silence = 10*time.Millisecond, 100*time.Millisecond
	var dials atomic.Int32
	_ = startDaemon(t, echoTarget(t), timing, func(int) (*fakeChan, error) {
		dials.Add(1)
		return blockedWriteChan(), nil
	})
	deadline := time.Now().Add(wait)
	for time.Now().Before(deadline) && dials.Load() < 2 {
		time.Sleep(10 * time.Millisecond)
	}
	if dials.Load() < 2 {
		t.Fatal("a box that stopped reading was never replaced")
	}
}

func TestAStopReachesABoxThatStoppedReading(t *testing.T) {
	timing := fastTiming()
	timing.Grace = 50 * time.Millisecond
	h := startDaemon(t, echoTarget(t), timing, func(int) (*fakeChan, error) { return blockedWriteChan(), nil })
	h.state(t, func(s *State) bool { return s.Address != "" })
	h.cancel()
	if code := h.exit(t); code != 0 {
		t.Fatalf("exit %d", code)
	}
}

// Two writers of one state file never collide on a temp name (REVIEW-1709 S2).
func TestConcurrentWritesOfOneFileAllLand(t *testing.T) {
	path := filepath.Join(privateRoot(t), "x.json")
	var fails atomic.Int32
	var wg sync.WaitGroup
	for range 200 {
		wg.Go(func() {
			if writePrivate(path, []byte("{}")) != nil {
				fails.Add(1)
			}
		})
	}
	wg.Wait()
	if fails.Load() > 0 {
		t.Fatalf("%d of 200 concurrent writes failed", fails.Load())
	}
	if entries := listNames(filepath.Dir(path)); len(entries) != 1 {
		t.Fatalf("temp files left: %v", entries)
	}
}

// Text from the box never reaches the state with terminal control bytes (REVIEW-1709 S3), and an address that is not an IP ends
// the start.
func TestBoxTextIsCleanedAndTheAddressIsAnIP(t *testing.T) {
	f := newFakeChan("")
	h := startDaemon(t, echoTarget(t), fastTiming(), once(f))
	_ = f.box.Send(FrameHello, 0, []byte(`{"address":"10.0.0.2","session":"s1","note":"\u001b[2Jhi\u001b]52;c;aGk=\u0007","localhost_why":"a\nb"}`))
	st := h.state(t, func(s *State) bool { return s.Address != "" })
	if strings.ContainsAny(st.BoxNote+st.LocalhostWhy, "\x1b\x07\n") || st.BoxNote != "[2Jhi]52;c;aGk=" {
		t.Fatalf("note %q, localhost why %q", st.BoxNote, st.LocalhostWhy)
	}
	_ = f.box.Send(FrameEvent, 0, []byte(`{"event":"refused","why":"\u001b]52;c;aGk=\u0007bad","uid":1}`))
	st = h.state(t, func(s *State) bool { return s.LastRefused != nil })
	if strings.ContainsRune(st.LastRefused.Why, 0x1b) {
		t.Fatalf("refusal %q", st.LastRefused.Why)
	}

	g := newFakeChan("")
	h2 := startDaemon(t, echoTarget(t), fastTiming(), once(g))
	_ = g.box.Send(FrameHello, 0, []byte("{\"address\":\"10.0.0.2\\u001b]52;c;aGk=\\u0007\",\"session\":\"s1\"}"))
	if code := h2.exit(t); code != 1 {
		t.Fatalf("a bad address: exit %d", code)
	}
}

func TestCleanKeepsTabsAndDropsEverythingElseThatControls(t *testing.T) {
	if got := Clean("a\tb\x1b[31mc\u009bd\r\ne\u202ef"); got != "a\tb[31mcd  e\u202ef" && got != "a\tb[31mcd  ef" {
		t.Fatalf("%q", got)
	}
}

// File names made of a context or device name stay inside the forward folder (REVIEW-1709 nit 4).
func TestNamesCannotLeaveTheForwardFolder(t *testing.T) {
	s := Store{Root: "/home/u/.config/frostline"}
	for _, device := range []string{"/../../../../tmp/evil", "..", "a/b", "a\x00b", "x\ny"} {
		if p := s.StatePath("ctx", device, "8081"); filepath.Dir(p) != s.Dir() {
			t.Errorf("device %q: state path %s is outside %s", device, p, s.Dir())
		}
		if NameRE.MatchString(device) {
			t.Errorf("device %q passes NameRE", device)
		}
	}
}

// A box that accepts HELLO and drops at once is one long outage, not a new one each time: it backs off and gives up (nit 8).
// The outage is timed on a clock that moves 100 ms with each dial and not otherwise, so the daemon gives up on the fifth dial
// (400 ms after the first drop, over the 300 ms budget) however slowly a loaded box runs it. On the wall clock a stalled first
// drop used the whole budget ("1 dials", 12-07). The hang check is the time between dials, not the whole run: the five
// sessions write the state file about ten times in line, and a loaded check runner stalled them past the harness's 5 s wait
// ("the daemon did not stop", 12-08).
func TestABoxThatDropsRightAfterHelloIsGivenUpOn(t *testing.T) {
	timing := fastTiming()
	timing.ReconnectMax, timing.Stable = 300*time.Millisecond, time.Hour
	var dials atomic.Int32
	dialed := make(chan struct{}, 16)
	clock := func() time.Time { return time.Unix(0, 0).Add(time.Duration(dials.Load()) * 100 * time.Millisecond) }
	h := startDaemonOnClock(t, echoTarget(t), timing, clock, func(int) (*fakeChan, error) {
		dials.Add(1)
		select {
		case dialed <- struct{}{}:
		default: // more dials than the buffer: the counts fail the test
		}
		f := newFakeChan("")
		go func() { f.hello(t, "s1"); f.hangup() }()
		return f, nil
	})
	if code := h.exitWhileDialing(t, dialed, 5); code != 0 {
		t.Fatalf("exit %d", code)
	}
	// dial 1 drops at 100 ms and starts the outage; dials 2-4 are within 300 ms of it; dial 5 is 400 ms on: it gives up
	if n := dials.Load(); n != 5 {
		t.Fatalf("%d dials", n)
	}
	recent := h.store.Recent("c", "d")
	if len(recent) != 1 || !strings.Contains(recent[0].LastError, "gave up reconnecting") {
		t.Fatalf("ended note %+v", recent)
	}
}

// A refused token is told by the front's exit code, whatever words it printed (nit 9); and a port the box end still holds is
// taken text is still retried (below).
func TestRevokeIsToldByTheExitCodeNotTheWording(t *testing.T) {
	dialed := make(chan struct{}, 64)
	h := startDaemon(t, echoTarget(t), fastTiming(), func(n int) (*fakeChan, error) {
		dialed <- struct{}{}
		if n == 1 {
			return newFakeChan(""), nil
		}
		f := newFakeChanExit("x", ExitTokenRefused) // nothing in the words says "token" or "revoked"
		f.hangup()
		return f, nil
	})
	f := h.serve.channelWithin(t, time.Minute) // each wait of this test only bounds a hang
	f.hello(t, "s1")
	h.stateWithin(t, time.Minute, func(s *State) bool { return s.Address != "" })
	f.hangup()
	// The refused dial ends the daemon: a third dial fails at once (every later one would be refused the same way, 5 ms apart).
	// The wait only bounds a hang; how soon a loaded runner gets through the state writes decides nothing (12-09: 7 s on a check
	// runner).
	if code := h.exitWhileDialingWithin(t, dialed, 2, time.Minute); code != 0 {
		t.Fatalf("exit %d", code)
	}
	if recent := h.store.Recent("c", "d"); len(recent) != 1 || !strings.Contains(recent[0].LastError, "no longer accepts") {
		t.Fatalf("ended note %+v", recent)
	}
}

func TestAnUnknownRefusalOnReconnectEndsTheDaemonInsteadOfTenMinutesOfRetries(t *testing.T) {
	var dials atomic.Int32
	h := startDaemon(t, echoTarget(t), fastTiming(), func(n int) (*fakeChan, error) {
		dials.Add(1)
		switch n {
		case 1:
			return newFakeChan(""), nil
		case 2: // "exists"-like words that are not the port being held
			f := newFakeChan("this token does not exist")
			f.hangup()
			return f, nil
		}
		return newFakeChan(""), nil
	})
	f := h.serve.channel(t)
	f.hello(t, "s1")
	h.state(t, func(s *State) bool { return s.Address != "" })
	f.hangup()
	if code := h.exit(t); code != 0 { // an unknown refusal ends the daemon at once; it is not retried for ten minutes
		t.Fatalf("exit %d", code)
	}
	if n := dials.Load(); n != 2 {
		t.Fatalf("%d dials", n)
	}
	_ = h
}
