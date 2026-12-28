package pyruntime

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/ports"
)

// standing is a runner whose steps say in a file that they started (their pid and whether they stand ahead) and then answer their
// request with their pid.
func standing(t *testing.T) (r *Runner, starts func() []string) {
	t.Helper()
	log := filepath.Join(t.TempDir(), "starts")
	r = wrapper(t, `echo "$$ ${FROSTLINE_STEP_AHEAD:-0}" >> `+log+`
request=$(cat); [ -n "$request" ] || exit 0
echo "$$ $request"`)
	return r, func() []string {
		b, _ := os.ReadFile(log) //nolint:gosec // the test's file
		return strings.Fields(strings.ReplaceAll(strings.TrimSpace(string(b)), " ", "/"))
	}
}

func eventually(t *testing.T, what string, is func() bool) {
	t.Helper()
	for deadline := time.Now().Add(20 * time.Second); !is(); time.Sleep(5 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("never: " + what)
		}
	}
}

var up = []string{"--device", "a", "_runtime", "up"} //nolint:gochecknoglobals // a constant

func ask(t *testing.T, r *Runner, argv []string, env map[string]string, request string) string {
	t.Helper()
	out, err := r.CaptureStdin(t.Context(), argv, env, strings.NewReader(request), nil)
	if err != nil {
		t.Fatal(err)
	}
	return strings.TrimSpace(string(out))
}

func TestAStepThatStandsReadyServesTheOneCallItIsFor(t *testing.T) {
	r, starts := standing(t)
	env := map[string]string{"FROSTLINE_X": "1"}
	r.Prepare(up, env, 1)
	r.Prepare(up, env, 1) // it is there already
	eventually(t, "it started", func() bool { return len(starts()) == 1 })
	ready := starts()[0]
	pid, ahead, _ := strings.Cut(ready, "/")
	if ahead != "1" {
		t.Fatalf("it does not know that it stands ready: %q", ready)
	}
	if got := ask(t, r, up, env, "one"); got != pid+" one" {
		t.Errorf("answered by %q, ready was %s", got, pid)
	}
	if got := ask(t, r, up, env, "two"); strings.HasPrefix(got, pid+" ") || !strings.HasSuffix(got, " two") {
		t.Errorf("the second call: %q", got)
	}
	if got := starts(); len(got) != 2 || !strings.HasSuffix(got[1], "/0") {
		t.Errorf("started %v", got)
	}
}

func TestAnyOtherCallStartsItsOwnStep(t *testing.T) {
	env := map[string]string{"FROSTLINE_X": "1"}
	for name, call := range map[string]struct {
		env  map[string]string
		argv []string
		ends bool // the ready one was for this call's words, and is no use to a later one
	}{
		"another environment": {map[string]string{"FROSTLINE_X": "2"}, up, true},
		"one name more":       {map[string]string{"FROSTLINE_X": "1", "FROSTLINE_Y": ""}, up, true},
		"another device":      {env, []string{"--device", "b", "_runtime", "up"}, false},
		"another step":        {env, []string{"--device", "a", "_runtime", "relaunch"}, false},
		"an agent's mark":     {env, []string{"--run-owner-only", "--device", "a", "_runtime", "up"}, false},
	} {
		t.Run(name, func(t *testing.T) {
			r, starts := standing(t)
			r.Prepare(up, env, 1)
			eventually(t, "it started", func() bool { return len(starts()) == 1 })
			pid, _, _ := strings.Cut(starts()[0], "/")
			if got := ask(t, r, call.argv, call.env, "x"); strings.HasPrefix(got, pid+" ") {
				t.Errorf("answered by the ready one: %q", got)
			}
			if call.ends {
				eventually(t, "the ready one ended", func() bool { return gone(pid) })
			} else if gone(pid) {
				t.Error("the ready one ended")
			}
			r.Dismiss(up)
			eventually(t, "a dismissed one ended", func() bool { return gone(pid) })
		})
	}
}

func gone(pid string) bool {
	_, err := os.Stat("/proc/" + pid)
	return err != nil
}

func TestAReadyStepThatEndedIsNotAsked(t *testing.T) {
	r, starts := standing(t)
	r.Prepare(up, nil, 1)
	eventually(t, "it started", func() bool { return len(starts()) == 1 })
	r.ahead.mu.Lock()
	step := r.ahead.steps[0]
	r.ahead.mu.Unlock()
	pid, _, _ := strings.Cut(starts()[0], "/")
	_ = syscall.Kill(-step.cmd.Process.Pid, syscall.SIGKILL)
	eventually(t, "it is seen to have ended", func() bool { return !step.runs() })
	if got := ask(t, r, up, nil, "x"); strings.HasPrefix(got, pid+" ") || !strings.HasSuffix(got, " x") {
		t.Errorf("%q", got)
	}
}

func TestACancelledCallEndsTheReadyStepItTook(t *testing.T) {
	log := filepath.Join(t.TempDir(), "asked")
	r := wrapper(t, `read request; echo $$ > `+log+`; sleep 60`)
	r.Prepare(up, nil, 1)
	ctx, cancel := context.WithCancel(t.Context())
	go func() { _, _ = r.CaptureStdin(ctx, up, nil, strings.NewReader("x\n"), nil) }()
	eventually(t, "it has its request", func() bool { b, _ := os.ReadFile(log); return len(b) > 0 }) //nolint:gosec // the test's file
	b, _ := os.ReadFile(log)                                                                         //nolint:gosec // the test's file
	cancel()
	eventually(t, "it ended", func() bool { return gone(strings.TrimSpace(string(b))) })
}

func TestOnlySoManyStepsStandReady(t *testing.T) {
	r, starts := standing(t)
	for _, d := range []string{"a", "b", "c", "d", "e"} {
		r.Prepare([]string{"--device", d, "_runtime", "up"}, nil, 1)
	}
	eventually(t, "all started", func() bool { return len(starts()) == 5 })
	left := func() (n int) {
		for _, s := range starts() {
			pid, _, _ := strings.Cut(s, "/")
			if !gone(pid) {
				n++
			}
		}
		return n
	}
	eventually(t, "the oldest ended", func() bool { return left() == aheadMax })
	for _, d := range []string{"a", "b", "c", "d", "e"} {
		r.Dismiss([]string{"--device", d, "_runtime", "up"})
	}
	eventually(t, "none is left", func() bool { return left() == 0 })
}

func TestTheRuntimeNamesTheStepOfItsOwnLaunch(t *testing.T) {
	r, starts := standing(t)
	as := ports.RunAs{Device: "a", RunOwnerOnly: true, Env: map[string]string{"FROSTLINE_X": "1"}}
	rt := Runtime{CLI: r}
	rt.Prepare(as, 2)
	eventually(t, "both started", func() bool { return len(starts()) == 2 })
	for range 2 {
		_ = rt.Admit(t.Context(), as, &ports.BootSpec{}) // the script's answer is no JSON: only who served it counts here
	}
	if got := starts(); len(got) != 2 {
		t.Errorf("a step of its own was started: %v", got)
	}
}

func TestWhatAWaitingStepSaysBeforeItsCallIsKept(t *testing.T) {
	var kept later
	var got bytes.Buffer
	_, _ = kept.Write([]byte("a warning\n"))
	kept.give(&got)
	_, _ = kept.Write([]byte("the answer\n"))
	if want := "a warning\nthe answer\n"; got.String() != want {
		t.Fatalf("the call heard %q, want %q", got.String(), want)
	}
}
