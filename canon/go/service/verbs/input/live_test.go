package inputverbs

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"sync"
	"testing"
	"time"

	"frostline/ports"
)

func ptr(v float64) *float64 { return &v }

func TestALiveTouchIsOneFingerPlanInInterfacePoints(t *testing.T) {
	tap := liveInput{Kind: "tap", X: ptr(60), Y: ptr(140)}
	paths, err := tap.paths()
	if err != nil || len(paths) != 1 || len(paths[0]) != 2 || paths[0][1].TMS != liveHoldMS || paths[0][0].X != 60 || paths[0][1].Y != 140 {
		t.Fatalf("tap = %v, %v", paths, err)
	}
	swipe := liveInput{Kind: "swipe", X1: ptr(10), Y1: ptr(400), X2: ptr(300), Y2: ptr(400), MS: ptr(5)}
	paths, err = swipe.paths()
	if err != nil || paths[0][1].TMS != 16 || paths[0][1].X != 300 { // a duration is held to 16 ms .. 10 s
		t.Fatalf("swipe = %v, %v", paths, err)
	}
	touch := liveInput{Kind: "touch", Fingers: [][][3]float64{{{0, 1, 2}, {50, 3, 4}}, {{0, 5, 6}, {50, 7, 8}}}}
	if paths, err = touch.paths(); err != nil || len(paths) != 2 || paths[1][1].X != 7 {
		t.Fatalf("touch = %v, %v", paths, err)
	}
	for _, bad := range []liveInput{{Kind: "tap", X: ptr(1)}, {Kind: "swipe"}, {Kind: "touch"}, {Kind: "type"}} {
		if _, err := bad.paths(); err == nil {
			t.Errorf("%+v was taken", bad)
		}
	}
}

// liveScreen is a display that presents the frames it is given, one per present.
type liveScreen struct {
	ports.Observer
	presents chan struct{}
	frames   [][]byte
	mu       sync.Mutex
	count    uint64
	checks   int
	gone     bool
}

func (s *liveScreen) Activity(context.Context) (uint64, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.count, true
}

func (s *liveScreen) AwaitPresent(ctx context.Context, after uint64, wait time.Duration) error {
	select {
	case <-s.presents:
		s.mu.Lock()
		s.count++
		s.mu.Unlock()
	case <-ctx.Done():
	case <-time.After(wait):
	}
	return nil
}

func (s *liveScreen) Frame(context.Context) (ports.Pixels, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	i := min(int(s.count), len(s.frames)-1) //nolint:gosec // a test's small count
	return ports.Pixels{RGBA: s.frames[i], Width: 2, Height: 2}, nil
}

func (s *liveScreen) LastChangeAge(context.Context) (time.Duration, bool) {
	return 5 * time.Millisecond, true
}

func (s *liveScreen) Check(context.Context) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.checks++
	if s.gone {
		return errors.New("stale")
	}
	return nil
}

// records reads a live stream: each header, and its body when it has one.
func records(t *testing.T, raw []byte) ([]liveRecord, [][]byte) {
	t.Helper()
	r := bufio.NewReader(bytes.NewReader(raw))
	var heads []liveRecord
	var bodies [][]byte
	for {
		line, err := r.ReadBytes('\n')
		if errors.Is(err, io.EOF) {
			return heads, bodies
		}
		var h liveRecord
		if json.Unmarshal(line, &h) != nil {
			t.Fatalf("not a record: %q", line)
		}
		body := make([]byte, h.Bytes)
		if _, err := io.ReadFull(r, body); err != nil {
			t.Fatalf("short body: %v", err)
		}
		heads, bodies = append(heads, h), append(bodies, body)
	}
}

func TestTheLivePumpSendsEachChangedFrameOnceWithItsSeq(t *testing.T) {
	black, white := make([]byte, 16), bytes.Repeat([]byte{255}, 16)
	screen := &liveScreen{presents: make(chan struct{}), frames: [][]byte{black, black, white}}
	var buf bytes.Buffer
	out := &liveOut{w: &buf}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan int)
	go func() {
		n, err := pump(ctx, screen, out)
		if err != nil {
			t.Errorf("pump: %v", err)
		}
		done <- n
	}()
	screen.presents <- struct{}{} // the same pixels again: nothing is sent
	screen.presents <- struct{}{} // new pixels
	screen.presents <- struct{}{} // the white frame again
	cancel()
	if n := <-done; n != 2 {
		t.Fatalf("sent %d frames, want 2", n)
	}
	heads, bodies := records(t, buf.Bytes())
	if len(heads) != 2 || len(bodies) != 2 || *heads[0].Frame != 0 || *heads[1].Frame != 2 || heads[1].Type != "image/jpeg" || heads[1].Presented == nil {
		t.Fatalf("records = %+v", heads)
	}
	if !bytes.HasPrefix(bodies[0], []byte{0xff, 0xd8}) || heads[0].W != 2 || heads[0].H != 2 {
		t.Fatalf("frame 0 is not a 2x2 JPEG: %+v % x", heads[0], bodies[0][:4])
	}
}

func TestTheLivePumpEndsWhenTheSessionChanges(t *testing.T) {
	screen := &liveScreen{presents: make(chan struct{}), frames: [][]byte{make([]byte, 16)}, gone: true}
	out := &liveOut{w: io.Discard}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if _, err := pump(ctx, screen, out); err == nil || ctx.Err() != nil {
		t.Fatalf("pump on a changed session: %v (ctx %v)", err, ctx.Err())
	}
}

func TestAClosedLiveStreamTakesNoMoreRecords(t *testing.T) {
	var buf bytes.Buffer
	out := &liveOut{w: &buf}
	one := 1
	if err := out.write(&liveRecord{Live: &one}, nil); err != nil {
		t.Fatal(err)
	}
	out.close()
	if err := out.write(&liveRecord{Live: &one}, nil); !errors.Is(err, errLiveClosed) {
		t.Fatalf("write after close: %v", err)
	}
	if bytes.Count(buf.Bytes(), []byte("\n")) != 1 {
		t.Fatalf("stream = %q", buf.String())
	}
}

// Each call row of the device is one record, in the order it was written, until the session ends.
func TestTheLiveSessionRelaysTheDevicesCalls(t *testing.T) {
	var buf bytes.Buffer
	out := &liveOut{w: &buf}
	rows := make(chan []byte, 4)
	rows <- []byte(`{"t":1,"argv":["look"],"result":{"ok":true}}`)
	rows <- []byte(`{"t":2,"argv":["tap","Save"],"result":{"ok":true}}`)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { relayCalls(ctx, rows, out); close(done) }()
	deadline := time.Now().Add(5 * time.Second)
	for {
		out.mu.Lock()
		n := bytes.Count(buf.Bytes(), []byte("\n"))
		out.mu.Unlock()
		if n == 2 || time.Now().After(deadline) {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	cancel()
	<-done
	want := `{"call":1,"row":{"t":1,"argv":["look"],"result":{"ok":true}}}` + "\n" +
		`{"call":2,"row":{"t":2,"argv":["tap","Save"],"result":{"ok":true}}}` + "\n"
	if buf.String() != want {
		t.Fatalf("records %q, want %q", buf.String(), want)
	}
}
