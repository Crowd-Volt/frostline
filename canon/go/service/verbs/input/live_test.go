package inputverbs

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/ports"
	"frostline/service"
	tapservice "frostline/service/tap"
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
	for _, bad := range []liveInput{{Kind: "tap", X: ptr(1)}, {Kind: "swipe"}, {Kind: "touch"}, {Kind: "type"}, {Kind: "key", Name: "return"}} {
		if _, err := bad.paths(); err == nil {
			t.Errorf("%+v was taken", bad)
		}
	}
}

// A page shows the frames, and a finger on it is on the panel: while the app stands sideways, that is another point than the app's own.
func TestALiveTouchOnTheGlassStaysWhereTheFramesShowIt(t *testing.T) {
	sideways := model.Geometry{Width: 669, Height: 951, Orientation: model.LandscapeLeft}
	for line, want := range map[string][2]float64{
		`{"kind":"tap","x":100,"y":200}`:               {200, 851},
		`{"kind":"tap","x":100,"y":200,"glass":false}`: {200, 851},
		`{"kind":"tap","x":100,"y":200,"glass":true}`:  {100, 200},
	} {
		var in liveInput
		if err := json.Unmarshal([]byte(line), &in); err != nil {
			t.Fatal(err)
		}
		paths, err := in.paths()
		if err != nil {
			t.Fatal(err)
		}
		landed := in.onPanel(sideways, paths)
		if len(landed) != 1 || len(landed[0]) == 0 {
			t.Fatalf("%s: %v", line, landed)
		}
		if at := landed[0][0]; at.X != want[0] || at.Y != want[1] {
			t.Errorf("%s lands on %v, %v, want %v", line, at.X, at.Y, want)
		}
	}
}

func TestLiveTypingIsKeysAndItsErrorsNeverRepeatTheText(t *testing.T) {
	in := liveInput{Kind: "type", Text: "Hi 5"}
	steps, typed, err := in.keys()
	if err != nil || !typed || len(steps) != 10 { // four keys down and up, and shift around the H
		t.Fatalf("type = %d steps, %v, %v", len(steps), typed, err)
	}
	enter := liveInput{Kind: "key", Name: "return"}
	if steps, typed, err = enter.keys(); err != nil || !typed || len(steps) != 2 {
		t.Fatalf("key = %v, %v, %v", steps, typed, err)
	}
	tap := liveInput{Kind: "tap", X: ptr(1), Y: ptr(2)}
	if _, typed, err = tap.keys(); err != nil || typed {
		t.Fatalf("a tap is keys: %v, %v", typed, err)
	}
	for _, text := range []string{"", "pa\u00dfword", strings.Repeat("secret", 40)} {
		bad := liveInput{Kind: "type", Text: text}
		_, _, err := bad.keys()
		if err == nil || text != "" && (strings.Contains(err.Error(), "\u00df") || strings.Contains(err.Error(), "secret")) {
			t.Errorf("a text that cannot be typed: %v", err)
		}
	}
	if none := (&liveInput{Kind: "key", Name: "nokey"}); func() bool { _, _, err := none.keys(); return err == nil }() {
		t.Error("an unknown key was taken")
	}
}

// A held backspace is one line with a number: the page sends what piled up while the last line played.
func TestALiveKeyIsPressedAsOftenAsItsLineSays(t *testing.T) {
	read := func(line string) ([]gesture.Step, error) {
		var in liveInput
		if err := json.Unmarshal([]byte(line), &in); err != nil {
			return nil, err
		}
		steps, typed, err := in.keys()
		if !typed && err == nil {
			t.Fatalf("%s is no key", line)
		}
		return steps, err
	}
	for line, want := range map[string]int{
		`{"kind":"key","name":"backspace"}`:              1,
		`{"kind":"key","name":"backspace","times":1}`:    1,
		`{"kind":"key","name":"backspace","times":2}`:    2,
		`{"kind":"key","name":"left","times":200}`:       liveMaxTimes,
		`{"kind":"key","name":"backspace","times":null}`: 1,
	} {
		steps, err := read(line)
		if err != nil || len(steps) != 2*want {
			t.Fatalf("%s: %d steps, %v", line, len(steps), err)
		}
		for i, s := range steps { // each press ends before the next begins: a key that stays down repeats by itself
			if s.Kind != []gesture.Kind{gesture.KeyDown, gesture.KeyUp}[i%2] || s.Reserved != steps[0].Reserved {
				t.Fatalf("%s: step %d is %+v", line, i, s)
			}
		}
	}
	// twenty presses a second go, with half of each second left for what a line costs beside its keys
	if steps, _ := read(`{"kind":"key","name":"backspace","times":10}`); gesture.Duration(steps) > 250 {
		t.Errorf("ten presses take %d ms", gesture.Duration(steps))
	}
	if steps, _ := read(`{"kind":"key","name":"left","times":200}`); gesture.Duration(steps) > livePlayMax.Milliseconds() {
		t.Errorf("the most presses take %d ms: no line of them would go", gesture.Duration(steps))
	}
	for _, bad := range []string{`{"kind":"key","name":"backspace","times":0}`, `{"kind":"key","name":"backspace","times":-3}`,
		`{"kind":"key","name":"backspace","times":201}`, `{"kind":"key","name":"backspace","times":2.5}`,
		`{"kind":"type","text":"a","times":2}`, `{"kind":"tap","x":1,"y":1,"times":2}`} {
		if steps, err := read(bad); err == nil { // never fewer presses than were asked for, without a word
			t.Errorf("%s was taken as %d steps", bad, len(steps))
		}
	}
}

// iOS corrects a person's text and leaves a script's as it was sent; both are keys, so the line and then the plan say whose
// they are. A script from before the word must not find its text corrected.
func TestALineSaysThatAPersonPressedItsKeys(t *testing.T) {
	const page, person = 0x07, 0x10007
	for _, line := range []string{`{"kind":"type","text":"Hi"%s}`, `{"kind":"key","name":"backspace","times":3%s}`, `{"kind":"key","name":"return"%s}`} {
		for word, want := range map[string]uint32{``: page, `,"person":false`: page, `,"person":true`: person} {
			var in liveInput
			if err := json.Unmarshal([]byte(strings.Replace(line, "%s", word, 1)), &in); err != nil {
				t.Fatal(err)
			}
			steps, _, err := in.keys()
			if err != nil || len(steps) == 0 {
				t.Fatalf("%s with %s: %v", line, word, err)
			}
			for _, s := range steps {
				if s.Arg != want {
					t.Errorf("%s with %s: a key's page is %#x", line, word, s.Arg)
				}
			}
		}
	}
}

// liveScreen is a display that presents the frames it is given, one per present.
type liveScreen struct {
	ports.Observer
	// fail answers each capture while it is set, as the display host does a request made while the app is out of sight
	fail     error
	presents chan struct{}
	// changes are applied by AwaitPresent as a present: only while the pump waits, so each lands after its last capture
	changes chan func()
	ended   chan struct{} // closed when runPump's pump returns
	frames  [][]byte
	mu      sync.Mutex
	count   uint64
	checks  int
	hold    ports.SceneHold
	media   float64 // each frame's render time: this, plus a millisecond a present (0: none said)
	stands  model.Orientation
	gone    bool
	// homeOnCapture sends the app home during a capture that fails: Home landing after the pump looked at the scene
	homeOnCapture bool
}

func (s *liveScreen) Scene(context.Context) ports.SceneHold {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.hold
}

// set changes what the screen is and presents once (the count moves, as `device home` moves it), when the pump next waits.
func (s *liveScreen) set(hold ports.SceneHold, fail error) {
	s.change(func() { s.hold, s.fail = hold, fail })
}

// settle returns once the pump waits again: what it made of the last change is written.
func (s *liveScreen) settle() { s.change(func() {}) }

// change hands f to the pump's next wait; a pump that ended takes none (the test then says how it ended).
func (s *liveScreen) change(f func()) {
	select {
	case s.changes <- f:
	case <-s.ended:
	}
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
	case change := <-s.changes:
		s.mu.Lock()
		change()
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
	if s.fail != nil {
		if s.homeOnCapture {
			s.hold = ports.SceneHome
		}
		return ports.Pixels{}, s.fail
	}
	i := min(int(s.count), len(s.frames)-1) //nolint:gosec // a test's small count
	at := s.media
	if at > 0 {
		at += float64(s.count) / 1000
	}
	return ports.Pixels{RGBA: s.frames[i], Width: 2, Height: 2, Media: at, Orientation: s.stands}, nil
}

func (s *liveScreen) Search(ctx context.Context, _ uint32) (ports.Screen, error) {
	return s.Read(ctx, false)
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

// A frame says how the app stands on its panel, and an app that turned is told even when its picture is the same.
func TestALiveFrameSaysHowTheAppStands(t *testing.T) {
	t.Parallel()
	screen := &liveScreen{presents: make(chan struct{}), changes: make(chan func()), ended: make(chan struct{}), frames: [][]byte{make([]byte, 16)}, stands: model.Portrait}
	var buf bytes.Buffer
	ctx, cancel := context.WithCancel(t.Context())
	go func() {
		defer close(screen.ended)
		if _, err := pump(ctx, screen, &liveOut{w: &buf}); err != nil {
			t.Errorf("pump: %v", err)
		}
	}()
	screen.change(func() {})
	screen.change(func() { screen.stands = model.LandscapeRight })
	screen.change(func() {})
	screen.change(func() {})
	cancel()
	<-screen.ended
	heads, _ := records(t, buf.Bytes())
	if len(heads) != 2 || heads[0].Orientation != model.Portrait || heads[1].Orientation != model.LandscapeRight {
		t.Errorf("the frames said %+v", heads)
	}
	if !bytes.Contains(buf.Bytes(), []byte(`"orientation":3`)) {
		t.Errorf("the record does not name it: %q", buf.Bytes())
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
	if heads[0].Media != nil || heads[1].Media != nil { // a frame with no render time says none
		t.Fatalf("media without a capture time: %+v", heads)
	}
}

func TestEachLiveFrameSaysWhenItWasRenderedOnTheScenesClock(t *testing.T) {
	black, white := make([]byte, 16), bytes.Repeat([]byte{255}, 16)
	screen := &liveScreen{presents: make(chan struct{}), frames: [][]byte{black, white}, media: 700}
	var buf bytes.Buffer
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { _, _ = pump(ctx, screen, &liveOut{w: &buf}); close(done) }()
	screen.presents <- struct{}{} // the white frame, one present later
	screen.presents <- struct{}{} // the same pixels: nothing is sent
	cancel()
	<-done
	heads, _ := records(t, buf.Bytes())
	if len(heads) != 2 || heads[0].Media == nil || heads[1].Media == nil || *heads[0].Media != 700 || *heads[1].Media != 700.001 {
		t.Fatalf("records = %+v", heads)
	}
}

// timedOut is the capture DisplayHost did not answer (MEASURED 4.38.47: a request made while `device home` holds the app out of
// sight is served only once it is back).
func timedOut() error {
	return &ports.ReadError{Kind: ports.ReadTimedOut,
		Cause: errors.New(`resident control "timeout": "DisplayHost did not draw the requested frame in time; no older frame is returned"`)}
}

// runPump runs pump on screen until stop is called, and returns what it sent and how it ended.
func runPump(t *testing.T, screen *liveScreen) (stop func() (int, []liveRecord, error)) {
	t.Helper()
	var buf bytes.Buffer
	out := &liveOut{w: &buf}
	ctx, cancel := context.WithCancel(context.Background())
	type result struct {
		err error
		n   int
	}
	done := make(chan result, 1)
	screen.ended = make(chan struct{})
	go func() {
		n, err := pump(ctx, screen, out)
		done <- result{err: err, n: n}
		close(screen.ended)
	}()
	return func() (int, []liveRecord, error) {
		cancel()
		r := <-done
		heads, _ := records(t, buf.Bytes())
		return r.n, heads, r.err
	}
}

// screens is the stream's frames and screen records, in order: "frame" for a frame, else the screen word.
func screens(heads []liveRecord) []string {
	var got []string
	for i := range heads {
		switch {
		case heads[i].Frame != nil:
			got = append(got, "frame")
		case heads[i].Screen != "":
			got = append(got, heads[i].Screen)
		}
	}
	return got
}

// The bug: `device home` moved the count, the pump's capture went unanswered and the session ended, so
// `device foreground` brought back a screen nobody streamed. Now the pump holds the last frame through Home, says so, and sends
// the screen again when the app is back, even when its pixels are the ones it left with.
func TestTheLivePumpHoldsTheLastFrameThroughHomeAndGoesOnAfterForeground(t *testing.T) {
	black := make([]byte, 16)
	screen := &liveScreen{presents: make(chan struct{}), changes: make(chan func()), frames: [][]byte{black}}
	stop := runPump(t, screen)
	screen.set(ports.SceneHome, timedOut()) // device home: out of sight, and a request is not served
	screen.settle()                         // presents while away capture nothing
	screen.set(ports.SceneShown, nil)       // device foreground
	screen.settle()                         // the same pixels again: nothing more is sent
	n, heads, err := stop()
	if err != nil {
		t.Fatalf("the pump ended: %v", err)
	}
	if got := strings.Join(screens(heads), " "); got != "frame home shown frame" || n != 2 {
		t.Fatalf("stream = %q (%d frames), want %q", got, n, "frame home shown frame")
	}
	if len(heads) < 2 || heads[1].Error != "" {
		t.Fatalf("a home record carries no error: %+v", heads)
	}
}

// Home can land between the pump's look at the scene and its capture: the capture then goes unanswered while the scene says
// shown, and the pump looks again before it calls the display stalled.
func TestALiveCaptureThatHomeCutsOffIsAHoldNotAnEnd(t *testing.T) {
	screen := &liveScreen{presents: make(chan struct{}), changes: make(chan func()), frames: [][]byte{make([]byte, 16)}}
	stop := runPump(t, screen)
	screen.change(func() { screen.fail, screen.homeOnCapture = timedOut(), true }) // Home lands while the request is out
	screen.set(ports.SceneShown, nil)
	screen.settle()
	_, heads, err := stop()
	if err != nil {
		t.Fatalf("the pump ended: %v", err)
	}
	if got := strings.Join(screens(heads), " "); got != "frame home shown frame" {
		t.Fatalf("stream = %q, want %q", got, "frame home shown frame")
	}
}

// A display that does not answer while the app is shown is a stall, not an end: the session says so with the read's error,
// tries again, and goes on when the display answers.
func TestALiveCaptureTheDisplayDoesNotAnswerIsAStallItRecoversFrom(t *testing.T) {
	black, white := make([]byte, 16), bytes.Repeat([]byte{255}, 16)
	screen := &liveScreen{presents: make(chan struct{}), changes: make(chan func()), frames: [][]byte{black, white}}
	stop := runPump(t, screen)
	screen.set(ports.SceneShown, timedOut())
	screen.set(ports.SceneShown, nil)
	screen.settle()
	n, heads, err := stop()
	if err != nil {
		t.Fatalf("the pump ended: %v", err)
	}
	if got := strings.Join(screens(heads), " "); got != "frame stalled shown frame" || n != 2 {
		t.Fatalf("stream = %q (%d frames)", got, n)
	}
	if len(heads) < 2 || heads[1].Error != "the display did not draw a frame in time" {
		t.Fatalf("the stall does not say why: %+v", heads)
	}
}

// Any other failed read still ends the session: only an unanswered capture is waited out.
func TestALiveCaptureThatFailsOtherwiseEndsTheSession(t *testing.T) {
	screen := &liveScreen{presents: make(chan struct{}), frames: [][]byte{make([]byte, 16)},
		fail: &ports.ReadError{Kind: ports.ReadRelaunching, Cause: errors.New("relaunching")}}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if _, err := pump(ctx, screen, &liveOut{w: io.Discard}); err == nil || !strings.Contains(err.Error(), "relaunching") {
		t.Fatalf("pump on a relaunching device: %v", err)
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

// SEC-3290 F2: a line goes only while its owner holds the device, and only to the device session the live session began on.
// A refused line opens nothing.
func TestALiveLineGoesOnlyUnderItsOwnersHoldToItsFirstSession(t *testing.T) {
	people := &service.Holds{}
	opened, gen := 0, model.Generation(1)
	target := func(context.Context, *service.Request) (Device, error) {
		opened++
		// Outdated stops the line after the checks, before anything is sent
		return Device{Outdated: true, Call: tapservice.Call{Snapshot: model.Snapshot{Session: model.SessionKey{DeviceID: "b", Generation: gen}}}}, nil
	}
	h := &Live{verbs: New(nil, target, nil, nil)}
	request := Request{Call: &service.Request{Device: "b", People: people}}
	var pin model.SessionKey
	send := func(owner string) error {
		return h.send(context.Background(), request, &liveInput{Kind: "type", Text: "secret", Owner: owner}, 1, &pin)
	}
	people.Hold("b", "L2", time.Minute)
	for _, owner := range []string{"L1", ""} {
		if err := send(owner); !errors.Is(err, errNotDriving) || opened != 0 {
			t.Fatalf("a line of %q under L2's hold: %v (opened %d)", owner, err, opened)
		}
	}
	people.Hold("b", "L1", time.Minute)
	if err := send("L1"); errors.Is(err, errNotDriving) || errors.Is(err, errSessionMoved) || opened != 1 {
		t.Fatalf("the holder's line: %v", err)
	}
	gen = 2 // the name's next device
	if err := send("L1"); !errors.Is(err, errSessionMoved) {
		t.Fatalf("a line after the session changed: %v", err)
	}
	people.Release("b", "L1")
	if err := send("L1"); !errors.Is(err, errNotDriving) {
		t.Fatalf("a line after the give-back: %v", err)
	}
	if !people.Landed(context.Background(), "b", "") {
		t.Fatal("a line that ended is still in flight")
	}
	if strings.Contains(errNotDriving.Error()+errSessionMoved.Error(), "secret") {
		t.Fatal("an error repeats the text")
	}
}

// forgetTypist records the plan whose files it was asked to remove.
type forgetTypist struct {
	ports.Typist
	forgot []model.PlanID
}

func (f *forgetTypist) ForgetPlan(_ context.Context, plan model.PlanID) {
	f.forgot = append(f.forgot, plan)
}
func (f *forgetTypist) Close() {}

// SEC-3290 F3: a typed plan's files leave the guest's folder when the line's call was cancelled or timed out too.
func TestATypedPlanIsForgottenWhenItsCallWasCancelled(t *testing.T) {
	typist := &forgetTypist{}
	open := func(ctx context.Context, _ model.DeviceID) (ports.Typist, error) {
		if err := ctx.Err(); err != nil {
			return nil, err // as the control session's opener does
		}
		return typist, nil
	}
	h := &Live{verbs: New(nil, nil, nil, nil).WithTyping(Typing{Open: open})}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	h.forget(ctx, "b", 7)
	if len(typist.forgot) != 1 || typist.forgot[0] != 7 {
		t.Fatalf("forgot %v, want plan 7", typist.forgot)
	}
}

// SEC-3290 L1/L2: a line that would play longer than livePlayMax at its device's time scale is refused before anything is
// sent, so the line a take or give-back waits for always ends inside service.LandMax.
func TestALiveLineThatWouldOutlastTheWaitIsRefused(t *testing.T) {
	// a line's flight: its device opened, its play waited for, then (its plan not known) every plan's files removed; with
	// room for the steps between
	flight := liveInputWait + liveInputWait + injectorMargin + livePlayMax + liveForgetWait
	if room := 5 * time.Second; flight+room > service.LandMax {
		t.Fatalf("a line may be in flight %s: a take waits only %s for it", flight, service.LandMax)
	}
	target := func(context.Context, *service.Request) (Device, error) {
		// no Send: a line that got past the check would panic here
		return Device{Call: tapservice.Call{Snapshot: model.Snapshot{Session: model.SessionKey{DeviceID: "b", Generation: 1}, TimeScale: 4}}}, nil
	}
	h := &Live{verbs: New(nil, target, nil, nil)}
	var pin model.SessionKey
	err := h.send(context.Background(), Request{Call: &service.Request{Device: "b"}},
		&liveInput{Kind: "type", Text: strings.Repeat("a", liveMaxText)}, 1, &pin)
	if err == nil || !strings.Contains(err.Error(), "time scale (4)") || strings.Contains(err.Error(), "aaa") {
		t.Fatalf("200 characters at time scale 4: %v", err)
	}
}

// SEC-3347 N1: a touch's times are bounded before its fingers are planned, and a long line at a high time scale is refused
// without its length times the scale overflowing.
func TestALiveTouchsTimesAreBoundedBeforeItIsPlanned(t *testing.T) {
	for _, ms := range []float64{-1, 1e12, float64(livePlayMax.Milliseconds()) + 1} {
		in := &liveInput{Kind: "touch", Fingers: [][][3]float64{{{0, 1, 1}, {ms, 2, 2}}}}
		if _, err := in.paths(); err == nil {
			t.Fatalf("a touch at %v ms was planned", ms)
		}
	}
	if _, err := (&liveInput{Kind: "touch", Fingers: [][][3]float64{{{0, 1, 1}, {500, 2, 2}}}}).paths(); err != nil {
		t.Fatalf("a half-second touch: %v", err)
	}
	target := func(context.Context, *service.Request) (Device, error) {
		return Device{Call: tapservice.Call{Snapshot: model.Snapshot{Session: model.SessionKey{DeviceID: "b", Generation: 1}, TimeScale: 1000}}}, nil
	}
	h := &Live{verbs: New(nil, target, nil, nil)}
	var pin model.SessionKey
	err := h.send(context.Background(), Request{Call: &service.Request{Device: "b"}}, &liveInput{Kind: "key", Name: "return"}, 1, &pin)
	if err == nil || !strings.Contains(err.Error(), "time scale (1000)") {
		t.Fatalf("a key at time scale 1000: %v", err)
	}
}
