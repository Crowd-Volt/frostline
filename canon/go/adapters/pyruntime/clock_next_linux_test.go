package pyruntime

import (
	"testing"

	"frostline/domain/nextstep"
	"frostline/ports"
)

// A frame command that fails names the phone of its call.
func TestAFrameCommandsNextStepNamesThePhoneOfTheCall(t *testing.T) {
	t.Parallel()
	clock, ok := NewClock(nil, ports.Waiter{}, "d1").(*clockControl)
	if !ok {
		t.Fatal("another clock")
	}
	said := map[string]string{}
	for _, field := range clock.way(nextstep.Frostline("frame", "status").Hint("words").Or(nextstep.Frostline("frame", "resume"))) {
		said[field.Key] = string(field.Value)
	}
	if said["next"] != `"frostline --device d1 frame status"` || said["or"] != `["frostline --device d1 frame resume"]` || said["hint"] != `"words"` {
		t.Errorf("%v", said)
	}
}
