package pyruntime

import (
	"errors"
	"testing"

	"frostline/ports"
)

// onboarding audit 12-16: `up` printed "schema" twice, its own and the runtime step's (frostline._runtime/1), because the reply
// is built from the step's fields. A step's answer never carries its own schema, name or clock into the verb's.
func TestDecodeStepDropsTheStepsOwnSchema(t *testing.T) {
	t.Parallel()
	obj, err := decodeStep([]byte("noise\n"+`{"schema":"frostline._runtime/1","ok":true,"session":"s1"}`+"\n"), nil, "boot.launch")
	if err != nil || obj["schema"] != nil || string(obj["session"]) != `"s1"` {
		t.Fatalf("answer: %v %v", obj, err)
	}
	_, err = decodeStep([]byte(`{"schema":"frostline._runtime/1","ok":false,"error":"busy","message":"m","why":"w"}`), errors.New("exit 4"), "boot.launch")
	var f *ports.StopFailure
	if !errors.As(err, &f) || f.Class != "busy" || f.Fields["schema"] != nil || string(f.Fields["why"]) != `"w"` {
		t.Fatalf("refusal: %#v", err)
	}
}
