package hostfacts

import (
	"errors"
	"fmt"
	"io"
	"testing"

	"frostline/adapters/ctrl"
	"frostline/domain/model"
)

func TestOnlyADisplayThatNeverDrewCountsAsNeverDrawn(t *testing.T) {
	never := &ctrl.RemoteError{Code: "not-found", Data: []byte(`{"why":"no-activity-record"}`)}
	for name, c := range map[string]struct {
		err  error
		want bool
	}{
		"never drew, wrapped":  {fmt.Errorf("capture: %w", never), true},
		"stopped answering":    {&ctrl.RemoteError{Code: "timeout"}, false},
		"not found, no reason": {&ctrl.RemoteError{Code: "not-found"}, false},
		"another error":        {errors.New("no"), false},
		"no error":             {nil, false},
	} {
		if got := neverDrawn(c.err); got != c.want {
			t.Errorf("%s: %v, want %v", name, got, c.want)
		}
	}
}

func TestTheScreenOfAnAppWithoutAWindowIsBlackAtTheAskedSize(t *testing.T) {
	s := &ObservationSession{session: ControlSession{ID: "one", AppScale: 3, NoWindow: true, Geometry: model.Geometry{Width: 4, Height: 6, Orientation: model.Portrait}}}
	for _, c := range []struct {
		opts ctrl.CaptureOptions
		w, h int
	}{{ctrl.CaptureOptions{}, 4, 6}, {ctrl.CaptureOptions{Native: true}, 12, 18}, {ctrl.CaptureOptions{Native: true, Scale: 2}, 8, 12}} {
		got, err := s.blackScreen(t.Context(), c.opts)
		if err != nil {
			t.Fatal(err)
		}
		pixels, ok := got.Pixels.Value()
		if !ok || pixels.Size().X != c.w || pixels.Size().Y != c.h {
			t.Fatalf("%+v: size %v, want %d x %d", c.opts, pixels.Size(), c.w, c.h)
		}
		raw, err := io.ReadAll(pixels.Reader())
		if err != nil || len(raw) != c.w*c.h*4 {
			t.Fatalf("%d bytes, %v", len(raw), err)
		}
		for i, b := range raw {
			if want := byte(0xff) * byte(i%4/3); b != want {
				t.Fatalf("byte %d is %d, want %d", i, b, want)
			}
		}
	}
}
