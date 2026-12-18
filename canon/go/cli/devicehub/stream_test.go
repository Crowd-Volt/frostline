package devicehub

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestAvccMessageFraming(t *testing.T) {
	got := avccMessage(kindSeed, []byte("abc"))
	want := []byte{0, 0, 0, 4, 4, 'a', 'b', 'c'}
	if !bytes.Equal(got, want) {
		t.Fatalf("%v, want %v", got, want)
	}
	if end := avccMessage(kindEnd, nil); !bytes.Equal(end, []byte{0, 0, 0, 1, 7}) {
		t.Fatalf("end %v", end)
	}
}

// slowPeer blocks each write until the test lets it go.
type slowPeer struct {
	gate   chan struct{}
	writes [][]byte
	mu     sync.Mutex
}

func (p *slowPeer) write(b []byte) error {
	<-p.gate
	p.mu.Lock()
	p.writes = append(p.writes, append([]byte(nil), b...))
	p.mu.Unlock()
	return nil
}

func TestASlowViewerSkipsFramesAndGetsTheNewest(t *testing.T) {
	s := &session{changed: make(chan struct{}), ended: make(chan struct{}), trace: t.Logf}
	defer s.stop()
	s.cancel = func() {}
	_, s.stdin = io.Pipe()
	peer := &slowPeer{gate: make(chan struct{})}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	s.publish(&frame{jpeg: []byte("f0"), seq: 0}, time.Now())
	done := make(chan error, 1)
	go func() { done <- pictures(ctx, s, peer, func(b []byte) []byte { return b }, nil) }()
	for i := uint64(1); i <= 50; i++ { // the viewer is stuck writing f0 meanwhile
		s.publish(&frame{jpeg: []byte("f" + string(rune('0'+i%10))), seq: i}, time.Now())
	}
	s.publish(&frame{jpeg: []byte("last"), seq: 51}, time.Now())
	peer.gate <- struct{}{} // f0
	peer.gate <- struct{}{} // the newest, skipping the 50 between
	deadline := time.After(5 * time.Second)
	for {
		peer.mu.Lock()
		n := len(peer.writes)
		peer.mu.Unlock()
		if n == 2 {
			break
		}
		select {
		case <-deadline:
			t.Fatal("the viewer wrote no second frame")
		case <-time.After(time.Millisecond):
		}
	}
	peer.mu.Lock()
	got := string(peer.writes[1])
	peer.mu.Unlock()
	if got != "last" {
		t.Fatalf("second write %q, want the newest", got)
	}
	cancel()
	close(peer.gate)
	<-done
}

func TestASessionEndsAfterItsLastViewerLingers(t *testing.T) {
	box := newFakeBox(t)
	m := newSessions(box.start, t.Logf)
	defer m.stopAll() // waits for the session's last trace, which logs to t
	m.linger = 20 * time.Millisecond
	_, leave := m.join(context.Background(), "alpha")
	live := box.nextLive(t)
	leave()
	leave() // a second leave of one viewer changes nothing
	select {
	case <-live.done: // the hub closed live's stdin
	case <-time.After(5 * time.Second):
		t.Fatal("the session went on without viewers")
	}
	m.mu.Lock()
	n := len(m.running)
	m.mu.Unlock()
	if n != 0 {
		t.Fatalf("%d sessions still listed", n)
	}
}

func TestAViewerWhoComesBackInTimeKeepsTheSession(t *testing.T) {
	box := newFakeBox(t)
	m := newSessions(box.start, t.Logf)
	m.linger = 100 * time.Millisecond
	first, leave := m.join(context.Background(), "alpha")
	live := box.nextLive(t)
	leave()
	second, leave2 := m.join(context.Background(), "alpha")
	defer leave2()
	if first != second {
		t.Fatal("a second session started")
	}
	select {
	case <-live.done:
		t.Fatal("the session ended with a viewer on it")
	case <-time.After(300 * time.Millisecond):
	}
	m.stopAll()
}

func TestAFullInputQueueRefusesInsteadOfBlocking(t *testing.T) {
	s := &session{inputs: make(chan []byte, maxQueuedInputs), ended: make(chan struct{}), changed: make(chan struct{})}
	for i := range maxQueuedInputs {
		if !s.send([]byte("x\n"), true, time.Now()) {
			t.Fatalf("line %d refused", i)
		}
	}
	if s.send([]byte("x\n"), false, time.Now()) {
		t.Fatal("a line past the queue was taken")
	}
	s.finish("gone")
	<-s.inputs
	if s.send([]byte("x\n"), false, time.Now()) {
		t.Fatal("a line after the end was taken")
	}
}

func TestALingerTimerThatFiresUnderAViewerKeepsTheSession(t *testing.T) {
	box := newFakeBox(t)
	m := newSessions(box.start, t.Logf)
	m.linger = time.Hour
	s, leave := m.join(context.Background(), "alpha")
	defer leave()
	live := box.nextLive(t)
	m.endIdle(s) // a timer that fired just as a viewer came back
	select {
	case <-live.done:
		t.Fatal("the session ended with a viewer on it")
	case <-time.After(100 * time.Millisecond):
	}
	m.mu.Lock()
	listed := m.running["alpha"] == s
	m.mu.Unlock()
	if !listed {
		t.Fatal("the watched session was taken off the list")
	}
	m.stopAll()
}

func TestACallThatEndsWithNobodyWatchingEndsTheSession(t *testing.T) {
	box := newFakeBox(t)
	m := newSessions(box.start, t.Logf)
	m.linger = time.Hour
	m.retry = time.Millisecond
	s, leave := m.join(context.Background(), "alpha")
	live := box.nextLive(t)
	live.frame(1, "JPEG", time.Now())
	leave()
	live.end()
	select {
	case <-s.ended:
	case <-time.After(5 * time.Second):
		t.Fatal("the session went on with nobody watching")
	}
	select {
	case again := <-box.lives:
		t.Fatalf("live on %s was started again with nobody watching", again.name)
	case <-time.After(50 * time.Millisecond):
	}
	m.stopAll()
}

func TestTheTraceSaysWhyLiveEnded(t *testing.T) {
	var mu sync.Mutex
	var lines []string
	trace := func(format string, args ...any) {
		mu.Lock()
		lines = append(lines, fmt.Sprintf(format, args...))
		mu.Unlock()
	}
	calls := 0
	start := func(_ context.Context, name string, _ io.Reader, stdout io.Writer) error {
		calls++
		_, _ = fmt.Fprintf(stdout, `{"live":1,"device":%q,"w":402,"h":874}`+"\n", name)
		_, _ = fmt.Fprintln(stdout, `{"ok":false,"frames":0,"ended":"the screen could not be read","cmd":"live"}`)
		return nil
	}
	m := newSessions(start, trace)
	m.retry = time.Millisecond
	s, leave := m.join(context.Background(), "alpha")
	defer leave()
	select {
	case <-s.ended:
	case <-time.After(5 * time.Second):
		t.Fatal("barren calls did not end the session")
	}
	m.stopAll()
	mu.Lock()
	defer mu.Unlock()
	if calls != maxBarren {
		t.Fatalf("%d calls, want %d", calls, maxBarren)
	}
	want := "live ended: the screen could not be read on alpha; starting it again"
	if len(lines) == 0 || lines[0] != want {
		t.Fatalf("trace %q", lines)
	}
	if last := lines[len(lines)-1]; !strings.Contains(last, "the session on alpha ended (live ended: the screen could not be read)") {
		t.Fatalf("last trace %q", last)
	}
}

// scriptedLive plays one live call per entry of frames: that many frames, then the call ends at once. It records when
// each call started.
type scriptedLive struct {
	starts []time.Time
	frames []int
	mu     sync.Mutex
}

func (l *scriptedLive) start(_ context.Context, name string, _ io.Reader, stdout io.Writer) error {
	l.mu.Lock()
	n := 0
	if i := len(l.starts); i < len(l.frames) {
		n = l.frames[i]
	}
	l.starts = append(l.starts, time.Now())
	l.mu.Unlock()
	_, _ = fmt.Fprintf(stdout, `{"live":1,"device":%q,"w":402,"h":874}`+"\n", name)
	for i := range n {
		_, _ = fmt.Fprintf(stdout, `{"frame":%d,"w":402,"h":874,"type":"image/jpeg","bytes":4}`+"\nJPEG", i+1)
	}
	_, _ = fmt.Fprintln(stdout, `{"ok":false,"frames":0,"ended":"the app went to the background","cmd":"live"}`)
	return nil
}

func (l *scriptedLive) calls() []time.Time {
	l.mu.Lock()
	defer l.mu.Unlock()
	return append([]time.Time(nil), l.starts...)
}

func TestALiveCallWithAFrameIsStartedAgainOnlyAfterThePause(t *testing.T) {
	live := &scriptedLive{frames: []int{1, 1, 1, 1, 1, 1}} // each call shows a frame and ends at once
	m := newSessions(live.start, t.Logf)
	m.retry = 40 * time.Millisecond
	s, leave := m.join(context.Background(), "alpha")
	defer leave()
	deadline := time.Now().Add(5 * time.Second)
	for len(live.calls()) < 4 && time.Now().Before(deadline) {
		<-time.After(time.Millisecond)
	}
	m.stopAll()
	<-s.ended
	starts := live.calls()
	if len(starts) < 4 {
		t.Fatalf("%d calls", len(starts))
	}
	for i := 1; i < 4; i++ { // a frame resets the pause to its first step, never to none
		if gap := starts[i].Sub(starts[i-1]); gap < m.retry {
			t.Fatalf("call %d started %s after the one before, under the %s pause", i+1, gap, m.retry)
		}
	}
}

func TestAFrameStartsTheCountOfBarrenCallsAgain(t *testing.T) {
	live := &scriptedLive{frames: []int{0, 0, 0, 1}} // three barren calls, one with a frame, then barren ones
	m := newSessions(live.start, t.Logf)
	m.retry = time.Millisecond
	s, leave := m.join(context.Background(), "alpha")
	defer leave()
	select {
	case <-s.ended:
	case <-time.After(5 * time.Second):
		t.Fatal("barren calls did not end the session")
	}
	m.stopAll()
	if n := len(live.calls()); n != 4+maxBarren {
		t.Fatalf("%d calls, want %d: the frame should start the count again", n, 4+maxBarren)
	}
}
