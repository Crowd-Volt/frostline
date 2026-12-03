package waitfile

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// A file made in a folder that does not exist yet ends the wait through its own events: the fallback look is an hour here, so a
// wait that missed them would only see the file at its timeout. (Telling the event from the 2 s look by the clock failed on a
// loaded box, 2026-12-03.) The writer moves only once the wait is armed.
func TestARealWaitIsWokenByTheFileItself(t *testing.T) {
	t.Parallel()
	path := filepath.Join(t.TempDir(), "build", "out", "done.json")
	waiting := make(chan struct{}, 1)
	arm := func(_ context.Context, target string) (func(context.Context, time.Duration) bool, func()) {
		wait, end := armLooking(target, time.Hour)
		return func(ctx context.Context, within time.Duration) bool {
			select {
			case waiting <- struct{}{}:
			default:
			}
			return wait(ctx, within)
		}, end
	}
	go func() {
		<-waiting
		_ = os.MkdirAll(filepath.Dir(path), 0o700)
		<-waiting
		_ = os.WriteFile(path, []byte("{}"), 0o600)
	}()
	var out bytes.Buffer
	began := time.Now()
	code, ok := Run(t.Context(), []string{"wait", "--for", "file", path, "--timeout", "60"}, true, &out, &bytes.Buffer{}, arm, false)
	if took := time.Since(began); !ok || code != 0 || took > 30*time.Second {
		t.Fatalf("code %d ok %v after %v: %s", code, ok, took, out.String())
	}
}
