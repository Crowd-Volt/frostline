package service

import (
	"bytes"
	"context"
	"errors"
	"testing"

	"frostline/api/wire"
	"frostline/ports/fake"
	"frostline/service/journal"
	"frostline/service/tap"
)

type legacyStub struct{ calls int }

func (l *legacyStub) Run(context.Context, *Call) Outcome {
	l.calls++
	return Outcome{Code: 0, Result: []byte(`{"ok":true}`)}
}

func TestTapFallsBackToPythonBeforeAnyInput(t *testing.T) {
	t.Parallel()
	catalog := catalog(t)
	args, err := SchemaDecoder(catalog, "tap")([]byte(`{"text":"Nowhere"}`))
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
			handler := TapHandler(tap.New(journal.New(store, clock), clock), func(context.Context, *Call) (tap.Call, error) { return tap.Call{}, tc.target },
				TapFallback(legacy, nil))
			var stdout bytes.Buffer
			out := handler(t.Context(), &Call{Args: args, Stdout: &stdout, Reply: wire.ReplyText, Output: wire.OutputJSON, Device: "d1"})
			if legacy.calls != 1 || out.Code != 0 || stdout.Len() != 0 {
				t.Fatalf("legacy ran %d times, Go wrote %q, outcome %+v", legacy.calls, stdout.String(), out)
			}
			plain := TapHandler(tap.New(journal.New(store, clock), clock), func(context.Context, *Call) (tap.Call, error) { return tap.Call{}, tc.target })
			if out := plain(t.Context(), &Call{Args: args, Stdout: &stdout, Reply: wire.ReplyText, Output: wire.OutputJSON, Device: "d1"}); out.Code == 0 {
				t.Fatalf("without a fallback the failure must stay a failure: %+v", out)
			}
		})
	}
}
