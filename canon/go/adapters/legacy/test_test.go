package legacy

import (
	"strings"
	"testing"

	"frostline/ports"
)

// Each phase of `test` is one process of the core's own `_test-step`, on the target's device and as the caller, and the verb's
// words ride in one JSON argument.
func TestTheTestStepsAreAskedPerPhaseOnTheTargetsDevice(t *testing.T) {
	r := wrapper(t, `printf '{"argv":%s,"step":"%s","user":"%s"}\n' "$(printf '%s\n' "$@" | python3 -c 'import json,sys;print(json.dumps(sys.stdin.read().split()))')" "$FROSTLINE_CORE_STEP" "$SUDO_USER"`)
	tester := Tester{CLI: r}
	in := &ports.TestIn{Argv: []string{"--minutes=5", "/p/Demo.xctestrun"}}
	target := ports.StopTarget{Device: "u1002-d1", Account: "alice"}
	for phase, call := range map[string]func() error{
		"check": func() error { return tester.Check(t.Context(), target, in) },
		"list": func() error {
			a, err := tester.List(t.Context(), target, in)
			return errOrNil(a, err)
		},
	} {
		if err := call(); err != nil {
			t.Errorf("%s: %v", phase, err)
		}
	}
	answer, err := tester.Run(t.Context(), target, in)
	if err != nil {
		t.Fatal(err)
	}
	if got := string(answer["step"]); got != `"1"` || string(answer["user"]) != `"alice"` {
		t.Fatalf("the step ran as %s for %s", answer["step"], answer["user"])
	}
	if got := string(answer["argv"]); !strings.Contains(got, "--device") || !strings.Contains(got, "u1002-d1") || !strings.Contains(got, "_test-step") ||
		!strings.Contains(got, "run") || !strings.Contains(got, "--argv") {
		t.Fatalf("step words %s", got)
	}
}

func errOrNil(ports.StopAnswer, error) error { return nil }

// A refusal the step printed as JSON (its class, its message and its own fields) is the step's answer, not a plain failure.
func TestARefusedTestStepKeepsItsClassAndFields(t *testing.T) {
	r := wrapper(t, `echo '{"ok":false,"cmd":"_test-step","error":"launch-failed","message":"boom","test_dir":"/runs/x.test","ms":1}'; exit 8`)
	_, err := (Tester{CLI: r}).Run(t.Context(), ports.StopTarget{Device: "d1"}, &ports.TestIn{Argv: []string{"x"}})
	failure := new(ports.StopFailure)
	if err == nil || !asFailure(err, &failure) || failure == nil || failure.Class != "launch-failed" || failure.Message != "boom" || string(failure.Fields["test_dir"]) != `"/runs/x.test"` {
		t.Fatalf("failure %v", err)
	}
	if _, kept := failure.Fields["cmd"]; kept {
		t.Errorf("the step's own name stayed in the fields: %v", failure.Fields)
	}
}

func asFailure(err error, target **ports.StopFailure) bool {
	f, ok := err.(*ports.StopFailure) //nolint:errorlint // the step returns it as is
	if ok {
		*target = f
	}
	return ok
}
