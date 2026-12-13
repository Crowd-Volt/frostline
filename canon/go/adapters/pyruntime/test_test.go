package pyruntime

import (
	"strings"
	"testing"

	"frostline/domain/model"
	"frostline/ports"
)

// Each phase of `test` is one process of the core's own `_test-step`, on the target's device, and the verb's
// words ride in one JSON argument.
func TestTheTestStepsAreAskedPerPhaseOnTheTargetsDevice(t *testing.T) {
	r := wrapper(t, `printf '{"argv":%s,"step":"%s","user":"%s"}\n' "$(printf '%s\n' "$@" | python3 -c 'import json,sys;print(json.dumps(sys.stdin.read().split()))')" "$FROSTLINE_CORE_STEP" "${SUDO_USER:-nobody}"`)
	tester := Tester{CLI: r}
	in := &ports.TestIn{Argv: []string{"--minutes=5", "/p/Demo.xctestrun"}}
	target := ports.RunAs{Device: "d1"}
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
	if got := string(answer["step"]); got != `"1"` || string(answer["user"]) != `"nobody"` {
		t.Fatalf("the step ran as %s for %s", answer["step"], answer["user"])
	}
	if got := string(answer["argv"]); !strings.Contains(got, "--device") || !strings.Contains(got, "d1") || !strings.Contains(got, "_test-step") ||
		!strings.Contains(got, "run") || !strings.Contains(got, "--argv") {
		t.Fatalf("step words %s", got)
	}
}

func errOrNil(ports.StopAnswer, error) error { return nil }

// A refusal the step printed as JSON (its class, its message and its own fields) is the step's answer, not a plain failure.
func TestARefusedTestStepKeepsItsClassAndFields(t *testing.T) {
	r := wrapper(t, `echo '{"ok":false,"cmd":"_test-step","error":"launch-failed","message":"boom","test_dir":"/runs/x.test","ms":1}'; exit 8`)
	_, err := (Tester{CLI: r}).Run(t.Context(), ports.RunAs{Device: "d1"}, &ports.TestIn{Argv: []string{"x"}})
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

// Tree is the call's own step asked with --tree and the call's words (headless with a headless test's, spawn with none): it
// answers the device's prefix, or, with no device, what the step said and its exit; an answer that is neither is an error.
func TestTheTreeIsTheCallsStepAskedForTheDevice(t *testing.T) {
	asked := wrapper(t, `case "$*" in *'_test-step headless --argv ["--tree","--headless","--up=settings"]') echo '{"ok":true,"prefix":"/s/dn-0123abcd/p"}';; *) echo "$*" >&2; exit 3;; esac`)
	tree, err := (Tester{CLI: asked}).Tree(t.Context(), ports.RunAs{Device: "d1"}, &ports.TestIn{Argv: []string{"--headless", "--up=settings"}})
	if err != nil || tree != (ports.Tree{Prefix: model.NewGuestPath("/s/dn-0123abcd/p")}) {
		t.Fatalf("tree %+v, %v", tree, err)
	}
	none := wrapper(t, `case "$*" in *'_test-step spawn --argv ["--tree"]') printf '%s\n' '{"ok":true,"exit":125,"said":"frostline device spawn: no device is up\n"}';; esac`)
	tree, err = (Tester{CLI: none}).Tree(t.Context(), ports.RunAs{}, &ports.TestIn{})
	if err != nil || tree != (ports.Tree{Exit: 125, Said: "frostline device spawn: no device is up\n"}) {
		t.Fatalf("tree %+v, %v", tree, err)
	}
	for _, body := range []string{`echo '{"ok":true}'`, `echo '{"ok":true,"prefix":""}'`, `echo '{"ok":true,"exit":0,"said":""}'`} {
		if tree, err = (Tester{CLI: wrapper(t, body)}).Tree(t.Context(), ports.RunAs{}, &ports.TestIn{}); err == nil {
			t.Errorf("%s: tree %+v", body, tree)
		}
	}
}
