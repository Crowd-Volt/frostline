package ctrl

import (
	"encoding/json"
	"errors"
	"testing"

	"frostline/domain/model"
)

// "nothing took the input" is the device's own word: the caller hears it, and the outcome stays unknown. Any other lost end of a plan
// keeps the general words.
func TestTheReasonWhyNothingTookTheInputIsHandedOn(t *testing.T) {
	const why = "nothing took the input: the window it was for is not on the screen"
	remote := func(code, data string) error {
		return classifyTapError(&RemoteError{Code: code, Message: why, Data: json.RawMessage(data)})
	}
	var got model.CommandError
	if err := remote("outcome-unknown", `{"plan":1,"guest_status":"no-window","not_taken":true}`); !errors.As(err, &got) ||
		got != model.Fail(model.CodeOutcomeUnknown, model.StageInject, model.EffectUnknown, why) {
		t.Fatalf("not taken: %v", err)
	}
	for _, data := range []string{`{"plan":1,"guest_status":"abort"}`, `{"sent":true,"not_taken":true}`} {
		if err := remote("outcome-unknown", data); errors.As(err, &got) {
			t.Fatalf("%s: %v", data, err)
		}
	}
	if err := remote("device-failed", `{"not_taken":true}`); errors.As(err, &got) {
		t.Fatalf("another code: %v", err)
	}
}
