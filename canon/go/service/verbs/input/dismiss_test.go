package inputverbs_test

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/domain/locator"
	"frostline/ports"
)

// Ask answers the observer's keyboard-dismiss with the screen's dismissed answer, or fails as the screen's fail.
func (a *appScreen) Ask(_ context.Context, verb, argument string, _ time.Duration, _ bool) (json.RawMessage, error) {
	a.commands = append(a.commands, verb+" "+argument)
	if a.fail != nil {
		return nil, a.fail
	}
	return json.RawMessage(a.dismissed), nil
}

func TestKeyDismissHidesTheKeyboardThroughTheObserverAndSendsNoKey(t *testing.T) {
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{aboutScreen()},
		dismissed: `{"status":"ok","first_responder":true,"keyboard_before":true,"keyboard_after":false,"still_first_responder":false}`}
	got := b.run("one", "key", "dismiss")
	if got.outcome.Code != 0 || len(b.sent) != 0 || len(b.app.commands) != 1 || b.app.commands[0] != "keyboard-dismiss " {
		t.Fatalf("%+v %s, %d plans, asked %q", got.outcome, got.raw, len(b.sent), b.app.commands)
	}
	has(t, got, `"ok":true,"key":"dismiss","keyboard":"hidden","first_responder":true`)
	has(t, got, `"cmd":"key"`)

	b.app.dismissed = `{"status":"ok","first_responder":false,"keyboard_before":false,"keyboard_after":false,"still_first_responder":false}`
	if got := b.run("two", "key", "DISMISS"); got.outcome.Code != 0 || !strings.Contains(got.raw, `"keyboard":"none"`) {
		t.Fatalf("nothing to dismiss is done: %+v %s", got.outcome, got.raw)
	}
	b.app.dismissed = `{"status":"ok","first_responder":true,"keyboard_before":null,"keyboard_after":null,"still_first_responder":false}`
	if got := b.run("three", "key", "dismiss"); got.outcome.Code != 0 || !strings.Contains(got.raw, `"keyboard":"unknown"`) {
		t.Fatalf("a UIKit that cannot say: %+v %s", got.outcome, got.raw)
	}
}

func TestKeyDismissFailsWhenTheKeyboardStaysOrTheObserverCannot(t *testing.T) {
	for name, tc := range map[string]struct{ answer, class string }{
		"still focused": {`{"status":"ok","first_responder":true,"keyboard_before":true,"keyboard_after":true,"still_first_responder":true}`, "no-effect"},
		"still shown":   {`{"status":"ok","first_responder":true,"keyboard_before":true,"keyboard_after":true,"still_first_responder":false}`, "no-effect"},
		"an old kit":    {`{"status":"no responder"}`, "unsupported"},
		"not json":      {`nope`, "unsupported"},
	} {
		b := newBox(t)
		b.app = &appScreen{screens: [][]locator.Node{aboutScreen()}, dismissed: tc.answer}
		got := b.run("one", "key", "dismiss")
		if got.outcome.Code == 0 || !strings.Contains(got.raw, `"error":"`+tc.class+`"`) || len(b.sent) != 0 {
			t.Errorf("%s: %+v %s", name, got.outcome, got.raw)
		}
	}
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{aboutScreen()}, fail: &ports.ReadError{Kind: ports.ReadStalled}}
	if got := b.run("one", "key", "dismiss"); !strings.Contains(got.raw, `"error":"timeout"`) {
		t.Fatalf("an observer that does not answer: %+v %s", got.outcome, got.raw)
	}
}

func TestKeyDismissTakesNoKeyOptionsAndWaitsForAHeldClock(t *testing.T) {
	b := newBox(t)
	b.app = &appScreen{screens: [][]locator.Node{aboutScreen()}, dismissed: `{"status":"ok"}`}
	for _, extra := range [][]string{{"--count", "2"}, {"--hold-ms", "100"}, {"--down"}} {
		if got := b.run("one", append([]string{"key", "dismiss"}, extra...)...); got.outcome.Code != 2 || b.opened != 0 {
			t.Fatalf("%v: %+v %s", extra, got.outcome, got.raw)
		}
	}
	b.held = heldClock()
	if got := b.run("two", "key", "dismiss"); got.outcome.Code != 2 || len(b.app.commands) != 0 {
		t.Fatalf("a held clock: %+v %s", got.outcome, got.raw)
	}
}
