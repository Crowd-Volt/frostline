package observeverbs

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/service"
)

// fullDisk keeps no evidence.
type fullDisk struct{ *fakeObserver }

func (fullDisk) KeepEvidence(string, []byte) (string, error) {
	return "", errors.New("no space left on device")
}

// An expectation that fails says where its screenshot is: in the JSON, and in the words for a terminal, for the verb itself and for the --expect
// of an input alike.
func TestAFailedExpectationNamesItsScreenshot(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		words, field, holds string
		lost, agent         bool
	}{
		"a kept picture":      {words: "  Screenshot:  /run/expect/001641-step.png\n", field: "screenshot", holds: "/run/expect/001641-step.png"},
		"a full disk":         {words: "  Evidence not saved: no space left on device\n", field: "evidence_error", holds: "evidence not saved: no space left on device", lost: true},
		"an agent's own runs": {words: "  Screenshot:  no file is kept for an agent's session", field: "png_b64", agent: true},
	} {
		for _, verb := range []string{"expect", "tap"} {
			said := func(output wire.OutputMode) string {
				o := &fakeObserver{screens: []ports.Screen{screenOf(on(1, "Settings", 200, 100))}}
				a := newAround(o, verb)
				a.call.Output, a.call.RunOwnerOnly = output, tc.agent
				if tc.lost {
					a.verbs.Open = func(context.Context, model.DeviceID) (ports.Observer, error) { return fullDisk{o}, nil }
				}
				expecting, refused := a.verbs.Arm(t.Context(), &a.call, o.clock.now, &service.Conditions{Visible: []string{"Total"}, Timeout: seconds(1)})
				if refused != nil {
					t.Fatalf("%s, %s: %s", name, verb, a.stdout.String())
				}
				if found := expecting.Check(t.Context(), &service.InputDone{}); found.Failed == nil {
					t.Fatalf("%s, %s: the label is not there", name, verb)
				}
				return a.stdout.String()
			}
			human := said(wire.OutputHuman)
			if !strings.Contains(human, tc.words) || !strings.Contains(human, "\n  Next:  frostline look\n") {
				t.Errorf("%s, %s: a terminal reads %q", name, verb, human)
			}
			var answer map[string]json.RawMessage
			if err := json.Unmarshal([]byte(said(wire.OutputJSON)), &answer); err != nil {
				t.Fatal(err)
			}
			var value string
			_ = json.Unmarshal(answer[tc.field], &value)
			if value == "" || tc.holds != "" && value != tc.holds {
				t.Errorf("%s, %s: %s is %s", name, verb, tc.field, answer[tc.field])
			}
		}
	}
}

// A command that a next step names again keeps the caller's label one word, whatever it begins with.
func TestALabelLikeAnOptionStaysALabel(t *testing.T) {
	t.Parallel()
	cut := &observe.TreeCut{Slow: true}
	for label, want := range map[string]string{
		"Sum": "frostline expect --gone Sum --contains --timeout 40",
		"-5":  "frostline expect --gone=-5 --contains --timeout 40",
	} {
		if got := cut.GoneStep(goneAgain(label, true)).Said("").Next; got != want {
			t.Errorf("%q: %s", label, got)
		}
	}
	if !tapDrawn("-5").IsZero() || tapDrawn("Sum").Said("d1").Next != "frostline --device d1 tap --text Sum" {
		t.Error("tap --text takes no label that reads as an option")
	}
}
