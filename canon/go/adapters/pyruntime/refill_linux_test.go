package pyruntime

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/ctrlchan"
	"frostline/ports"
)

// A down step asks for its device's warm-pool refill on its return socket; once the step has ended, the core runs the
// refill as its own step (a return socket, the step marker), so the standby it boots gets a control channel like any
// supervisor the core starts. A malformed request runs nothing.
func TestARefillRequestRunsAsTheCoresOwnStep(t *testing.T) {
	seen := filepath.Join(t.TempDir(), "refill")
	r := wrapper(t, `case "$3" in
_runtime) printf '%s' "$REQ" >&3; if [ -n "$REQ2" ]; then printf '%s' "$REQ2" >&3; fi ;;
_pool-refill) { echo "args:$*"; echo "step:$FROSTLINE_CORE_STEP"; echo "return:$FROSTLINE_STEP_RETURN_FD"; } > `+seen+`.tmp && mv `+seen+`.tmp `+seen+` ;;
esac`)
	r.Channels = ctrlchan.New("", nil)
	runOn := func(device, req string) {
		t.Helper()
		ctx, cancel := context.WithCancel(context.Background())
		defer cancel() // the call ends as soon as it answers: the refill must outlive it
		res, err := r.Run(ctx, &Request{Argv: []string{"--device", device, "_runtime", "down"}, Output: "json",
			Step: true, Env: map[string]string{"REQ": req}})
		if err != nil || res.Code != 0 {
			t.Fatal(res, err)
		}
	}
	run := func(req string) { t.Helper(); runOn("a-1", req) }
	for _, bad := range []string{`{"refill":"18c2f-0a1b2c3d","device":"-x"}`, `{"refill":"../x","device":"a-1"}`,
		`{"refill":"18c2f-0a1b2c3d"}`, `{"refill":"18c2f-0a1b2c3d","device":"a-1","x":1}`,
		`{"refill":"18c2f-0a1b2c3d","device":"b-2"}`, `{"refill":"18c2f-0a1b2c3d","device":"auto"}`} {
		run(bad) // malformed, or not the device the step served
	}
	runOn("auto", `{"refill":"18c2f-0a1b2c3d","device":"auto"}`) // the step's own device, but "auto" names none
	time.Sleep(500 * time.Millisecond)
	if _, err := os.Stat(seen); err == nil {
		t.Fatal("a malformed refill request ran a step")
	}
	r.Knobs = map[string]string{"REQ2": `{"refill":"18c2f-0a1b2c3e","device":"a-1"}`} // a second request of one step runs nothing
	run(`{"refill":"18c2f-0a1b2c3d","device":"a-1"}`)
	deadline := time.Now().Add(10 * time.Second)
	for {
		b, err := os.ReadFile(seen) //nolint:gosec // the test's own temporary file
		if err == nil {
			got := string(b)
			for _, want := range []string{"args:--device a-1 _pool-refill 18c2f-0a1b2c3d\n", "step:1\n", "return:3\n"} {
				if !strings.Contains(got, want) {
					t.Errorf("missing %q in\n%s", want, got)
				}
			}
			time.Sleep(500 * time.Millisecond)
			if got2, _ := os.ReadFile(seen); string(got2) != got { //nolint:gosec // the test's own temporary file
				t.Fatalf("a second refill of one step ran:\n%s", got2)
			}
			return
		}
		if time.Now().After(deadline) {
			t.Fatal("the core never ran the refill")
		}
		time.Sleep(50 * time.Millisecond)
	}
}

// A stop the core finishes itself starts its refill on the same route: the core's own step, which outlives the stop's call.
func TestAStopsRefillRunsAsTheCoresOwnStep(t *testing.T) {
	seen := filepath.Join(t.TempDir(), "refill")
	r := wrapper(t, `{ echo "args:$*"; echo "step:$FROSTLINE_CORE_STEP"; echo "return:$FROSTLINE_STEP_RETURN_FD"; } > `+seen+`.tmp && mv `+seen+`.tmp `+seen)
	r.Channels = ctrlchan.New("", nil)
	ctx, cancel := context.WithCancel(context.Background())
	StopKit("", r).StartRefill(ctx, ports.RunAs{Device: "d1"}, "18c2f-0a1b2c3d")
	cancel()
	deadline := time.Now().Add(10 * time.Second)
	for {
		if b, err := os.ReadFile(seen); err == nil { //nolint:gosec // the test's own temporary file
			if got := string(b); got != "args:--device d1 _pool-refill 18c2f-0a1b2c3d\nstep:1\nreturn:3\n" {
				t.Fatalf("the refill ran as:\n%s", got)
			}
			return
		}
		if time.Now().After(deadline) {
			t.Fatal("the core never ran the refill")
		}
		time.Sleep(50 * time.Millisecond)
	}
}
