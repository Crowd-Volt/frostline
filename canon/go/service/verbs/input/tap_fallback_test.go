package inputverbs

import (
	"bytes"
	"context"
	"errors"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/ports/fake"
	"frostline/service"
	"frostline/service/journal"
	"frostline/service/tap"
)

type legacyStub struct{ calls int }

func (l *legacyStub) Run(context.Context, *service.Request) service.Reply {
	l.calls++
	return service.Reply{Code: 0, Result: []byte(`{"ok":true}`)}
}

func TestTapFallsBackToPythonBeforeAnyInput(t *testing.T) {
	t.Parallel()
	catalog := catalog(t)
	args, err := service.SchemaDecoder(catalog, "tap")([]byte(`{"text":"Nowhere"}`))
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		name   string
		target error
		why    string
	}{
		{"no control socket", &TapNoSession{Device: "d1"}, "no-control-socket"},
		{"stale identity", journal.Stale(), "stale-identity"},
		{"text miss", &TapFallbackError{Why: "text-miss", Err: errors.New("visible tap text unavailable")}, "text-miss"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			store := fake.NewStore(0)
			clock := fake.NewClock(100)
			legacy := &legacyStub{}
			handler := TapHandler(tap.New(journal.New(store, clock), clock), func(context.Context, *service.Request) (tap.Call, error) { return tap.Call{}, tc.target },
				TapFallback(legacy))
			var stdout bytes.Buffer
			out, _ := handler(t.Context(), &service.Request{Args: args, Stdout: &stdout, Reply: wire.ReplyText, Output: wire.OutputJSON, Device: "d1"})
			if legacy.calls != 1 || out.Code != 0 || stdout.Len() != 0 || out.Fallback != tc.why {
				t.Fatalf("legacy ran %d times, Go wrote %q, outcome %+v", legacy.calls, stdout.String(), out)
			}
			plain := TapHandler(tap.New(journal.New(store, clock), clock), func(context.Context, *service.Request) (tap.Call, error) { return tap.Call{}, tc.target })
			if out, _ := plain(t.Context(), &service.Request{Args: args, Stdout: &stdout, Reply: wire.ReplyText, Output: wire.OutputJSON, Device: "d1"}); out.Code == 0 {
				t.Fatalf("without a fallback the failure must stay a failure: %+v", out)
			}
		})
	}
}

// A frozen device that still holds an input refuses a tap in Go: the Python tap, which queues behind a held clock, is not run.
func TestATapBehindAHeldInputIsRefused(t *testing.T) {
	t.Parallel()
	catalog := catalog(t)
	args, err := service.SchemaDecoder(catalog, "tap")([]byte(`{"x":10,"y":20}`))
	if err != nil {
		t.Fatal(err)
	}
	store := fake.NewStore(0)
	clock := fake.NewClock(100)
	legacy := &legacyStub{}
	handler := TapHandler(tap.New(journal.New(store, clock), clock), func(context.Context, *service.Request) (tap.Call, error) {
		return tap.Call{}, TapHeld("d1", true)
	}, TapFallback(legacy))
	var stdout bytes.Buffer
	out, _ := handler(t.Context(), &service.Request{Args: args, Stdout: &stdout, Reply: wire.ReplyText, Output: wire.OutputJSON, Device: "d1", Verb: "tap"})
	if legacy.calls != 0 || out.Code != 4 {
		t.Fatalf("legacy ran %d times, outcome %+v", legacy.calls, out)
	}
	for _, want := range []string{`"error":"busy"`, `"why":"frozen"`, "frostline --device d1 frame step 60", "frame resume", "nothing was sent"} {
		if !strings.Contains(stdout.String(), want) {
			t.Fatalf("reply lacks %s: %s", want, stdout.String())
		}
	}
}
