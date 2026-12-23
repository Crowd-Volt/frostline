package inputverbs

import (
	"bytes"
	"context"
	"errors"
	"io"
	"strings"
	"testing"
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

func TestTheReasonOfALiveSessionThatEndedIsInWords(t *testing.T) {
	for _, c := range []struct {
		want string
		kind ports.ReadKind
	}{
		{"the device is relaunching", ports.ReadRelaunching}, {"the device has ended", ports.ReadNoSession}, {"read the screen: resident", ports.ReadFailed},
	} {
		if why := endWhy(&ports.ReadError{Kind: c.kind, Cause: errors.New("resident")}); !strings.HasPrefix(why, c.want) {
			t.Errorf("%d: %q", c.kind, why)
		}
	}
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
