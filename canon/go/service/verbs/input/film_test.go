package inputverbs_test

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"image"
	"image/color"
	"image/png"
	"slices"
	"strings"
	"testing"

	"frostline/domain/nextstep"
	"frostline/ports"
	inputverbs "frostline/service/verbs/input"
)

// stepper is a device's clock with a runner that answers at once: frame k changed the screen when changes says so.
type stepper struct {
	ports.ClockControl // what a film does not ask for
	changes            func(k int) bool
	off                *ports.ClockUnavailable
	freezeFault        *ports.ClockFault
	did                []string
	breaks             int // the step that holds this frame fails, 0: none does
	at                 int
	size               image.Point // of its pictures, 40 by 80 without
	junk               int         // bytes behind each picture
	frozen             bool
}

func (s *stepper) Unavailable(context.Context) *ports.ClockUnavailable { return s.off }
func (s *stepper) Close()                                              { s.did = append(s.did, "close") }
func (s *stepper) Freeze(context.Context, int, int) (string, *ports.ClockDoc, *ports.ClockFault) {
	s.did = append(s.did, "freeze")
	if s.freezeFault != nil {
		return "", nil, s.freezeFault
	}
	s.frozen = true
	return "frz1", ports.ParseClockDoc([]byte(`{"id":"frz1"}`)), nil
}

func (s *stepper) Hold() (*ports.ClockDoc, bool) {
	return ports.ParseClockDoc([]byte(`{"id":"frz1"}`)), s.frozen
}

func (s *stepper) Step(_ context.Context, _ *ports.ClockDoc, n, _ int) (got, final *ports.ClockDoc, err *ports.ClockFault) {
	if s.breaks > 0 && s.at+n > s.breaks {
		return nil, nil, &ports.ClockFault{Kind: "device-failed", Message: "the runner is gone"}
	}
	rows := []map[string]any{}
	for range n {
		rows = append(rows, map[string]any{"index": s.at, "changed": s.changes(s.at), "saved": true, "exact": true})
		s.at++
	}
	body, _ := json.Marshal(map[string]any{"ok": true, "frames": rows})
	return ports.ParseClockDoc(body), nil, nil
}

func (s *stepper) Resume(context.Context, *ports.ClockDoc) (*ports.ClockDoc, *ports.ClockFault) {
	s.did, s.frozen = append(s.did, "resume"), false
	return nil, nil
}

func (s *stepper) PNG(_ string, k int) []byte {
	size := s.size
	if size == (image.Point{}) {
		size = image.Pt(40, 80)
	}
	m := image.NewRGBA(image.Rectangle{Max: size})
	m.SetRGBA(0, 0, color.RGBA{R: uint8(k), A: 255}) //nolint:gosec // a small frame number
	var out bytes.Buffer
	_ = png.Encode(&out, m)
	return append(out.Bytes(), make([]byte, s.junk)...)
}

func between(first, last int) func(int) bool {
	return func(k int) bool { return k >= first && k <= last }
}

func filmBox(t *testing.T, s *stepper) *box {
	t.Helper()
	b := newBox(t)
	b.stepper = s
	return b
}

func framesOf(t *testing.T, got *answer) (film inputverbs.Filmed) {
	t.Helper()
	var reply struct {
		Frames *inputverbs.Filmed `json:"frames"`
	}
	if err := json.Unmarshal([]byte(got.raw), &reply); err != nil || reply.Frames == nil {
		t.Fatalf("no frames in %s (%v)", got.raw, err)
	}
	return *reply.Frames
}

func TestATapWithFramesIsPlayedOnAFrozenClockUntilTheScreenIsStill(t *testing.T) {
	s := &stepper{changes: between(5, 32)}
	b := filmBox(t, s)
	got := b.run("p", "tap", "200", "400", "--frames", "8", "--out", "tap.png")
	film := framesOf(t, got)
	if got.outcome.Code != 0 || b.awaits[0] != 0 || !strings.Contains(got.raw, `"injector":"done"`) {
		t.Fatalf("the plan must wait for the steps and count as played: %+v, %s", got.outcome, got.raw)
	}
	// from the last frame before the change (4) to its last one (32), evenly
	if want := []int64{67, 133, 200, 267, 333, 400, 467, 533}; !slices.Equal(film.AtMS, want) {
		t.Errorf("frames at %v, want %v", film.AtMS, want)
	}
	if film.StillMS == nil || *film.StillMS != 533 || film.Stepped != 50 || film.Note != "" {
		t.Errorf("film %+v", film)
	}
	if want := []string{"freeze", "resume", "close"}; !slices.Equal(s.did, want) {
		t.Errorf("the clock was asked to %v, want %v", s.did, want)
	}
	if film.Sheet != "tap.png" || len(b.pictures) != 1 {
		t.Fatalf("%d pictures, sheet %q", len(b.pictures), film.Sheet)
	}
	if _, err := png.Decode(bytes.NewReader(b.pictures[0])); err != nil {
		t.Errorf("the caller's file is no picture: %v", err)
	}
}

func TestAFilmSaysWhenNothingChangedAndWhenTheScreenNeverStandsStill(t *testing.T) {
	b := filmBox(t, &stepper{changes: func(int) bool { return false }})
	film := framesOf(t, b.run("p", "tap", "200", "400", "--frames", "4", "--out", "tap.png"))
	if !strings.Contains(film.Note, "nothing on the screen changed") || len(film.AtMS) != 1 || film.StillMS != nil {
		t.Errorf("film %+v", film)
	}
	b = filmBox(t, &stepper{changes: func(int) bool { return true }})
	film = framesOf(t, b.run("p", "tap", "200", "400", "--frames", "4", "--out", "tap.png"))
	if !strings.Contains(film.Note, "still moved") || len(film.AtMS) != 4 || film.StillMS != nil || film.Stepped > 140 {
		t.Errorf("film %+v", film)
	}
}

// What goes wrong after the input is out does not make the input fail, and the app never stays frozen.
func TestAFilmThatBreaksOffLeavesTheTapDoneAndTheClockRunning(t *testing.T) {
	s := &stepper{changes: between(5, 90), breaks: 15}
	b := filmBox(t, s)
	got := b.run("p", "tap", "200", "400", "--frames", "4", "--out", "tap.png")
	film := framesOf(t, got)
	if got.outcome.Code != 0 || !strings.Contains(film.Note, "the runner is gone") || film.Stepped != 10 || s.frozen {
		t.Errorf("outcome %+v, film %+v, frozen %v", got.outcome, film, s.frozen)
	}
}

func TestAFilmThatCannotBeginSendsNothing(t *testing.T) {
	for name, tc := range map[string]struct {
		s    *stepper
		held *inputverbs.HeldClock
		want string
		argv []string
	}{
		"no stepping here": {s: &stepper{off: &ports.ClockUnavailable{Why: "the device was started without it", Step: nextstep.StartAgain("")}}, want: "started without it"},
		"frozen already":   {s: &stepper{}, held: &inputverbs.HeldClock{ID: "f", State: "frozen"}, want: "already held"},
		"no file named":    {s: &stepper{}, argv: []string{"--frames", "8"}, want: "--out FILE"},
		"a file alone":     {s: &stepper{}, argv: []string{"--out", "x.png"}, want: "--frames 8 --out FILE"},
		"one picture":      {s: &stepper{}, argv: []string{"--frames", "1", "--out", "tap.png"}, want: "2..24"},
		"too many":         {s: &stepper{}, argv: []string{"--frames", "25", "--out", "tap.png"}, want: "2..24"},
		"a long press":     {s: &stepper{}, argv: []string{"--frames", "8", "--out", "tap.png", "--hold-ms", "4000"}, want: "3000 ms"},
		"a double tap":     {s: &stepper{}, argv: []string{"--frames", "8", "--out", "tap.png", "--count", "2"}, want: "no --count"},
	} {
		t.Run(name, func(t *testing.T) {
			b := filmBox(t, tc.s)
			b.held = tc.held
			argv := tc.argv
			if argv == nil {
				argv = []string{"--frames", "8", "--out", "tap.png"}
			}
			got := b.run("p", append([]string{"tap", "200", "400"}, argv...)...)
			if got.outcome.Code == 0 || !strings.Contains(got.raw+fmt.Sprint(got.outcome.Err), tc.want) || slices.Contains(tc.s.did, "freeze") {
				t.Fatalf("outcome %+v %s, clock %v", got.outcome, got.raw, tc.s.did)
			}
		})
	}
	s := &stepper{freezeFault: &ports.ClockFault{Kind: "busy", Message: "a take runs"}}
	b := filmBox(t, s)
	got := b.run("p", "tap", "200", "400", "--frames", "8", "--out", "tap.png")
	if got.outcome.Code == 0 || !strings.Contains(got.raw+fmt.Sprint(got.outcome.Err), "a take runs") || got.outcome.Started {
		t.Fatalf("a freeze that did not come about: %+v %s", got.outcome, got.raw)
	}
}

// The frames' files come from the device. One larger than its screen is not decoded: the tap is done and says why it has no sheet.
func TestAFilmWithPicturesLargerThanTheScreenHasNoSheet(t *testing.T) {
	b := filmBox(t, &stepper{changes: between(6, 32), size: image.Pt(403, 874)})
	got := b.run("p", "tap", "200", "400", "--frames", "4", "--out", "tap.png")
	film := framesOf(t, got)
	if got.outcome.Code != 0 || film.Sheet != "" || len(b.pictures) != 0 || !strings.Contains(film.Note, "says it is 403 by 874, and the screen is 402 by 874") {
		t.Errorf("outcome %+v, film %+v, %d pictures", got.outcome, film, len(b.pictures))
	}
	b = filmBox(t, &stepper{changes: between(6, 32), junk: 2 << 20})
	film = framesOf(t, b.run("p", "tap", "200", "400", "--frames", "4", "--out", "tap.png"))
	if film.Sheet != "" || len(film.AtMS) != 0 || !strings.Contains(film.Note, "more than a screen of 402 by 874 can take") {
		t.Errorf("pictures of 2 MB: %+v", film)
	}
}
