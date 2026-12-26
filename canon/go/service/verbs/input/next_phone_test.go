package inputverbs

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	domaintap "frostline/domain/tap"
	"frostline/service"
)

// Every way in which an input fails names the phone of its call, in what is printed and in the typed error that a script reads.
func TestAFailedInputNamesThePhoneOfTheCall(t *testing.T) {
	t.Parallel()
	start := time.Now()
	look := nextstep.Frostline("look")
	for name, tc := range map[string]struct {
		answer func(*service.Request) service.Reply
		next   string
		typed  bool // the typed error has the step too
	}{
		"a point outside of the screen": {func(c *service.Request) service.Reply {
			return writeTapFailure(c, start, &domaintap.OutsideScreen{Point: model.Point{X: 500, Y: 20}, Width: 402, Height: 874})
		}, "frostline --device d1 tap 167 7", false}, // the point of a 3x picture
		"a refused call": {func(c *service.Request) service.Reply {
			return writeTapFailure(c, start, refusal(nextstep.Frostline("frame", "resume"), "the clock is held"))
		}, "frostline --device d1 frame resume", false},
		"a reference of an older screen": {func(c *service.Request) service.Reply {
			return writeTapFailure(c, start, &locator.StaleReference{Reason: "that ref is from an older screen"})
		}, "frostline --device d1 look --only buttons", false},
		"a label that is not there": {func(c *service.Request) service.Reply {
			return seekFailure(service.Fail(service.ClassNotFound, "no label").WithStep(look), c.Device).outcome(c, start)
		}, "frostline --device d1 look", true},
		"a text that was not typed": {func(c *service.Request) service.Reply {
			return notTyped("not-found", service.ClassNotFound, look, "no field").outcome(c, start)
		}, "frostline --device d1 look", true},
		"back": {func(c *service.Request) service.Reply {
			return (&backFailure{kind: "not-navigated", class: service.ClassNotNavigated, message: "still here", sent: true, known: true, next: look}).outcome(c, start)
		}, "frostline --device d1 look", true},
	} {
		var out strings.Builder
		reply := tc.answer(&service.Request{Verb: "tap", RequestID: "r1", Device: "d1", Stdout: &out, Stderr: &out, Reply: wire.ReplyText, Output: wire.OutputJSON})
		var printed, typed nextstep.Said
		if err := json.Unmarshal([]byte(out.String()), &printed); err != nil {
			t.Fatalf("%s: %q: %v", name, out.String(), err)
		}
		_ = json.Unmarshal(reply.Err.Data, &typed)
		if printed.Next != tc.next || tc.typed && typed.Next != tc.next {
			t.Errorf("%s: printed %+v, typed %+v, want %s", name, printed, typed, tc.next)
		}
	}
}

// The input verbs answered on stdout in every mode since 0.2.0, and a caller that reads one stream still has the failure there. In a terminal it is
// words now, no object.
func TestAFailedInputSpeaksOnStdoutInATerminal(t *testing.T) {
	t.Parallel()
	for name, answer := range map[string]func(*service.Request) service.Reply{
		"tap": func(c *service.Request) service.Reply { return writeTapFailure(c, time.Now(), errTapAim) },
		"type": func(c *service.Request) service.Reply {
			return notTyped("verify", service.ClassVerify, nextstep.Frostline("look"), "the field does not hold the text").outcome(c, time.Now())
		},
	} {
		var out, errs strings.Builder
		reply := answer(&service.Request{Verb: "tap", RequestID: "r1", Device: "d1", Stdout: &out, Stderr: &errs, Reply: wire.ReplyText, Output: wire.OutputHuman})
		if errs.Len() != 0 || !strings.HasPrefix(out.String(), "✗ ") || !strings.Contains(out.String(), "  Next:  frostline ") || strings.Contains(out.String(), "{") || reply.Code == 0 {
			t.Errorf("%s: exit %d, stdout %q, stderr %q", name, reply.Code, out.String(), errs.String())
		}
	}
}
