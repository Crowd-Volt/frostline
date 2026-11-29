package legacy

import (
	"context"
	"slices"
	"strings"
	"testing"

	"frostline/ports"
)

type argvCapture struct{ argv []string }

func (c *argvCapture) Capture(_ context.Context, argv []string, _ map[string]string, _ string) ([]byte, error) {
	c.argv = argv
	return []byte(`{"ok":true,"settled":true}` + "\n"), nil
}

// The step reads --prefixes and --meant as JSON lists: a nil slice must reach it as [] (lab 5 r17: `null` was a TypeError
// that failed every `down --all` with nothing to wait for).
func TestAllEndPassesNoLaunchesAndNoDevicesAsEmptyLists(t *testing.T) {
	capture := &argvCapture{}
	if _, err := (Stopper{CLI: capture}).AllEnd(t.Context(), ports.StopTarget{}, ports.AllEnd{Timeout: 240}); err != nil {
		t.Fatal(err)
	}
	for flag, want := range map[string]string{"--prefixes": "[]", "--meant": "[]"} {
		i := slices.Index(capture.argv, flag)
		if i < 0 || i+1 >= len(capture.argv) || capture.argv[i+1] != want {
			t.Errorf("%s in %q, want %s", flag, capture.argv, want)
		}
	}
}

// --finish-by, never --deadline: the guard takes --deadline as the wall limit of the step itself (lab 5 r17: 0.05 s).
func TestTheFinishPhaseNeverPassesTheGuardsDeadline(t *testing.T) {
	capture := &argvCapture{}
	_, _ = (Stopper{CLI: capture}).Finish(t.Context(), ports.StopTarget{}, ports.StopWords{Timeout: 240}, "s1", &ports.StopFinish{Started: 1, Deadline: 2})
	if slices.Contains(capture.argv, "--deadline") || !slices.Contains(capture.argv, "--finish-by") {
		t.Errorf("finish argv %q", capture.argv)
	}
}

// N4: a value that starts with `-` is still the value of its flag (`--why=-x`), never an option of the step.
func TestAWordThatStartsWithADashIsAValueNotAnOption(t *testing.T) {
	capture := &argvCapture{}
	words := ports.StopWords{Why: "--force", Session: "-x", Timeout: 240}
	_, _ = (Stopper{CLI: capture}).Ask(t.Context(), ports.StopTarget{Device: "d1"}, words, "s1")
	for _, bad := range []string{"--why", "--session", "--force", "-x"} {
		if slices.Contains(capture.argv, bad) {
			t.Errorf("%q is a token of its own in %q", bad, capture.argv)
		}
	}
	for _, want := range []string{"--why=--force", "--session=-x", "--sid=s1"} {
		if !slices.Contains(capture.argv, want) {
			t.Errorf("%q missing from %q", want, capture.argv)
		}
	}
	_ = (Stopper{CLI: capture}).Refuse(t.Context(), ports.StopTarget{}, words, "-not an option")
	if !slices.Contains(capture.argv, "--message=-not an option") {
		t.Errorf("message in %q", capture.argv)
	}
}

// B1: what the caller could forge is not sent at all: no session record, no scope. The step reads the record from the store
// and takes member and team from the caller it runs as.
func TestNoStepIsGivenARecordOrAScope(t *testing.T) {
	capture := &argvCapture{}
	s := Stopper{CLI: capture}
	run := func(f func()) string { capture.argv = nil; f(); return strings.Join(capture.argv, " ") }
	all := []string{
		run(func() {
			_, _ = s.Finish(t.Context(), ports.StopTarget{}, ports.StopWords{}, "s1", &ports.StopFinish{Started: 1, Deadline: 2})
		}),
		run(func() { _, _ = s.AllBegin(t.Context(), ports.StopTarget{}) }),
		run(func() { _, _ = s.AllEnd(t.Context(), ports.StopTarget{}, ports.AllEnd{Timeout: 1}) }),
	}
	for _, argv := range all {
		for _, bad := range []string{"--record", "--member", "--team", "--superseded-by"} {
			if strings.Contains(argv, bad) {
				t.Errorf("%s is sent: %s", bad, argv)
			}
		}
	}
}

// Lab 6 (canary-lite): a `down --all` of an admin on a shared box found a solo session (the kit's prewarm), and its step, run with
// no --device, read the admin's own default device instead and stopped nothing. The solo session is named by --solo.
func TestTheSoloSessionIsNamedAndADeviceIsNotAskedForTwice(t *testing.T) {
	capture := &argvCapture{}
	s := Stopper{CLI: capture}
	_ = s.End(t.Context(), ports.StopTarget{Account: "rowan"})
	if !slices.Contains(capture.argv, "--solo") || slices.Contains(capture.argv, "--device") {
		t.Errorf("solo: %q", capture.argv)
	}
	_ = s.End(t.Context(), ports.StopTarget{Account: "rowan", Device: "d1"})
	if slices.Contains(capture.argv, "--solo") || !slices.Contains(capture.argv, "--device") {
		t.Errorf("named: %q", capture.argv)
	}
}
