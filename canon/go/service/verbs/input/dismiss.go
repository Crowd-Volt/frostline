package inputverbs

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
)

// `key dismiss` hides the software keyboard: the app's observer resigns the first responder (as a tap outside the field does)
// and answers once UIKit says the keyboard is gone. Unlike `key return` it submits nothing.

// dismissWait is how long the observer may take: its own wait for the keyboard to hide is 1.5 s, on a main queue that may be busy.
const dismissWait = 8 * time.Second

const (
	keyboardHidden  = "hidden"
	keyboardNone    = "none"
	keyboardUnknown = "unknown"
)

// dismissReply keeps the reply's key order.
type dismissReply struct { //nolint:govet // wire key order
	OK             bool   `json:"ok"`
	Key            string `json:"key"`
	Keyboard       string `json:"keyboard"`
	FirstResponder bool   `json:"first_responder"`
	footer
}

// dismissAnswer is the observer's `keyboard-dismiss` answer. A keyboard flag is null when the app's UIKit cannot say.
type dismissAnswer struct {
	Before         *bool  `json:"keyboard_before"`
	After          *bool  `json:"keyboard_after"`
	Status         string `json:"status"`
	FirstResponder bool   `json:"first_responder"`
	Still          bool   `json:"still_first_responder"`
}

// dismiss serves `key dismiss`.
func (v *Verbs) dismiss(ctx context.Context, request Request, options common) (Reply, error) {
	ctx, cancel := deadline(ctx, options)
	defer cancel()
	o, early, err := v.open(ctx, request, options)
	if err != nil || early != nil {
		return Reply{Early: early}, err
	}
	if o.device.Held != nil {
		return Reply{}, refusal(nextstep.Frostline("frame", "resume"), "key dismiss waits for the app to hide its keyboard, and frame step holds the device clock: resume the clock first")
	}
	if v.screens == nil {
		return Reply{}, errors.New("this service cannot reach the app's observer for key dismiss")
	}
	obs, err := v.screens(ctx, model.DeviceID(request.Call.Device))
	if err != nil {
		return unanswered(ctx, &o, err)
	}
	raw, err := obs.Ask(ctx, "keyboard-dismiss", "", dismissWait, true)
	if err != nil {
		return unanswered(ctx, &o, err)
	}
	var answer dismissAnswer
	if json.Unmarshal(raw, &answer) != nil || answer.Status != "ok" {
		return Reply{}, &backFailure{kind: "unsupported", class: service.ClassUnsupported, next: nextstep.Frostline("version"),
			message: "the app's observer did not dismiss the keyboard (a kit without key dismiss)"}
	}
	if answer.Still || answer.After != nil && *answer.After {
		return Reply{}, &backFailure{kind: "no-effect", class: service.ClassNoEffect,
			next:    nextstep.Frostline("look").Hint("the field may take the focus back: tap outside it, or use the screen's own Done control"),
			message: "the keyboard is still up: the app kept a field focused"}
	}
	keyboard := keyboardUnknown // first_responder still says whether a field gave up its focus
	if answer.Before != nil && *answer.Before {
		keyboard = keyboardHidden
	} else if answer.Before != nil {
		keyboard = keyboardNone
	}
	body := &dismissReply{OK: true, Key: "dismiss", Keyboard: keyboard, FirstResponder: answer.FirstResponder}
	body.end(o.footer(&sent{}))
	text := "✓ keyboard dismissed"
	if keyboard == keyboardNone {
		text = "✓ no keyboard was up"
	}
	return Reply{Body: body, Text: text}, nil
}

// unanswered is an observer that did not answer: an app that exited says so, and a session that ended or changed says that.
func unanswered(ctx context.Context, o *opened, err error) (Reply, error) {
	if gone := tapAppExited(ctx, o.request.Call, o.request.Start, &o.device.Call); gone != nil {
		return Reply{Early: gone}, nil
	}
	out := &backFailure{kind: "device-failed", class: service.ClassDeviceFailed, message: "the app's observer did not answer: " + err.Error(),
		next: nextstep.OfKind("device-failed", "")}
	var read *ports.ReadError
	if errors.As(err, &read) {
		switch read.Kind {
		case ports.ReadRelaunching:
			out.kind, out.class, out.message, out.next = "no-session", service.ClassNoSession, observe.RelaunchingText, observe.RelaunchingStep()
		case ports.ReadRelaunchLeft:
			out.kind, out.class, out.message, out.next = "no-session", service.ClassNoSession, observe.RelaunchLeftText, observe.RelaunchLeftStep()
		case ports.ReadNoSession:
			out.kind, out.class, out.message = "no-session", service.ClassNoSession, "no current device session"
			out.next = nextstep.OfKind("no-session", "")
		case ports.ReadStale:
			out.kind, out.class, out.message = "stale-session", service.ClassStaleSession, "the device session changed during key dismiss"
			out.next = nextstep.OfKind("session", "")
		case ports.ReadStalled, ports.ReadTimedOut:
			out.kind, out.class, out.next = "timeout", service.ClassTimeout, nextstep.Frostline("look").Hint("then repeat the call")
			out.message = "the app's observer did not answer in time (its main thread is busy)"
		case ports.ReadNoSocket, ports.ReadFailed, ports.ReadNoTarget, ports.ReadAppEnded: // no key goes to the app under a UI test; only a fold ends with its app
		}
	}
	return Reply{}, out
}
