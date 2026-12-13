package pyruntime

import (
	"context"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/adapters/ctrlchan"
	"frostline/ports"
)

// A stop the core finishes itself starts its refill as the core's own step, which outlives the stop's call.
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
