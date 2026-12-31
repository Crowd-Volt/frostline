package inputverbs

import (
	"bytes"
	"context"
	"errors"
	"io"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"frostline/domain/model"
	"frostline/ports"
	"frostline/service"
)

func (s *liveScreen) Geometry() model.Geometry { return model.Geometry{Width: 2, Height: 2} }

// heldLive runs a whole live call on screen with a stdin the viewer keeps open, and gives its reply.
func heldLive(t *testing.T, screen *liveScreen, target Target) (stdin *io.PipeWriter, reply chan *liveReply) {
	t.Helper()
	args, err := service.SchemaDecoder(catalog(t), "live")([]byte(`{}`))
	if err != nil {
		t.Fatal(err)
	}
	stdinR, stdin := io.Pipe()
	t.Cleanup(func() { _ = stdin.Close() })
	open := func(context.Context, model.DeviceID) (ports.Observer, error) { return screen, nil }
	h := New(nil, target, open, nil).Live()
	reply = make(chan *liveReply, 1)
	go func() {
		out, err := h.Handle(t.Context(), Request{Start: time.Now(),
			Call: &service.Request{Device: "a", Args: args, Stdin: stdinR, Stdout: &bytes.Buffer{}}})
		if err != nil {
			t.Errorf("live: %v", err)
		}
		body, _ := out.Body.(*liveReply)
		reply <- body
	}()
	return stdin, reply
}

// The bug: a relaunch took the screen away and the reply waited 15 s for a line of a viewer who had none to send (MEASURED 16.1 s
// on 4.38.48), a still picture with no reason meanwhile.
func TestALiveSessionAnswersAtOnceWhenItsScreenGoesAndStdinStaysOpen(t *testing.T) {
	relaunching := &ports.ReadError{Kind: ports.ReadRelaunching, Cause: errors.New(`resident control "unavailable"`)}
	_, reply := heldLive(t, &liveScreen{presents: make(chan struct{}), fail: relaunching}, nil)
	select {
	case r := <-reply:
		if r == nil || r.OK || r.Inputs != 0 || !strings.HasPrefix(r.Ended, "the device is relaunching") || strings.Contains(r.Ended, "resident") {
			t.Fatalf("reply = %+v", r)
		}
	case <-time.After(liveInputWait / 3):
		t.Fatal("the reply waits for a line nobody sends")
	}
}

// sizedScreen is a liveScreen of another size than the others: the lit screen of a phone that folds.
type sizedScreen struct {
	*liveScreen
	width, height int64
}

func (s sizedScreen) Geometry() model.Geometry {
	return model.Geometry{Width: s.width, Height: s.height}
}

// A phone was folded while somebody watched it: the session ended with the screen it was opened on, and the page began another one a
// second later. A screen that ends at its own size still ends the session (above).
func TestALiveSessionGoesOnOnTheOtherScreenOfAPhoneThatFolds(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		folded := &ports.ReadError{Kind: ports.ReadStale, Cause: errors.New("the device session changed")}
		still := [][]byte{make([]byte, 16)}
		outer := sizedScreen{&liveScreen{presents: make(chan struct{}), fail: folded}, 466, 678}
		inner := sizedScreen{&liveScreen{presents: make(chan struct{}), frames: still, gone: true}, 669, 951}
		opened := 0
		open := func(context.Context, model.DeviceID) (ports.Observer, error) {
			opened++
			return inner, nil
		}
		var wrote bytes.Buffer
		last, sent, err := New(nil, nil, open, nil).Live().pumpScreens(t.Context(), "a", outer, &liveOut{w: &wrote})
		if last != ports.Observer(inner) || sent != 1 || err == nil || opened != 2 {
			t.Fatalf("sent %d, opened %d screens, err %v", sent, opened, err)
		}
		heads, _ := records(t, wrote.Bytes())
		if len(heads) != 2 || heads[0].Live == nil || heads[0].W != 669 || heads[0].H != 951 || len(heads[0].Inputs) == 0 || heads[1].Frame == nil {
			t.Fatalf("records = %+v", heads)
		}
	})
}

// askedHost answers each question about the device with the next of says, and the last one from then on.
type askedHost struct {
	ports.Observer
	says  []error
	asked int
}

func (h *askedHost) Check(context.Context) error {
	h.asked++
	return h.says[min(h.asked, len(h.says))-1]
}

// The failed read itself has only the resident's words. MEASURED on a phone: at a `down` the reply was "... the supervisor's
// control server is not running", because the server had closed and the record still said ready.
func TestTheReasonOfALiveSessionThatEndedComesFromTheHost(t *testing.T) {
	kind := func(k ports.ReadKind) error { return &ports.ReadError{Kind: k, Cause: errors.New("resident")} }
	closed := kind(ports.ReadFailed)
	for name, c := range map[string]struct {
		read  error
		want  string
		says  []error
		asked int
	}{
		"the read knows":              {read: kind(ports.ReadRelaunching), want: "the device is relaunching"},
		"a relaunch":                  {read: closed, says: []error{kind(ports.ReadRelaunching)}, want: "the device is relaunching", asked: 1},
		"a relaunch nobody finishes":  {read: closed, says: []error{kind(ports.ReadRelaunchLeft)}, want: "the device relaunch was abandoned", asked: 1},
		"a down":                      {read: closed, says: []error{kind(ports.ReadNoSession)}, want: "the device has ended", asked: 1},
		"a down, its record behind":   {read: closed, says: []error{closed, closed, kind(ports.ReadNoSession)}, want: "the device has ended", asked: 3},
		"the device answers":          {read: closed, says: []error{nil}, want: "read the screen: resident", asked: 1},
		"another session of the name": {read: closed, says: []error{kind(ports.ReadStale)}, want: "read the screen: resident", asked: 1},
	} {
		host := &askedHost{says: c.says}
		if why := endWhy(t.Context(), host, c.read); !strings.HasPrefix(why, c.want) || host.asked != c.asked {
			t.Errorf("%s: %q after %d questions", name, why, host.asked)
		}
	}
}

// Nothing answers and the record never changes: the reply comes with the read's own error, within liveReason.
func TestALiveSessionThatNobodyExplainsStillAnswers(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		closed := &ports.ReadError{Kind: ports.ReadFailed, Cause: errors.New("resident")}
		began := time.Now()
		why := endWhy(t.Context(), &askedHost{says: []error{closed}}, closed)
		if took := time.Since(began); !strings.HasPrefix(why, "read the screen: resident") || took < liveReason || took > liveReason+time.Second {
			t.Errorf("%q after %v", why, took)
		}
	})
}

// A line that is being sent when the screen goes away still lands before the reply, which counts it.
func TestALiveSessionWaitsForTheLineBeingSentWhenItsScreenGoes(t *testing.T) {
	sending, land := make(chan struct{}), make(chan struct{})
	asked := 0
	target := func(context.Context, *service.Request) (Device, error) {
		if asked++; asked == 2 { // the first asks which session the call began on, the second sends the line
			close(sending)
			<-land
		}
		return Device{}, errors.New("not sent")
	}
	screen := &liveScreen{presents: make(chan struct{}), changes: make(chan func()), ended: make(chan struct{}), frames: [][]byte{make([]byte, 16)}}
	stdin, reply := heldLive(t, screen, target)
	if _, err := io.WriteString(stdin, `{"kind":"key","name":"return"}`+"\n"); err != nil {
		t.Fatal(err)
	}
	<-sending
	screen.set(ports.SceneShown, errors.New("gone"))
	select {
	case r := <-reply:
		t.Fatalf("answered with a line still being sent: %+v", r)
	case <-time.After(200 * time.Millisecond):
	}
	close(land)
	if r := <-reply; r == nil || r.Inputs != 1 || !strings.Contains(r.Ended, "gone") {
		t.Fatalf("reply = %+v", r)
	}
}
