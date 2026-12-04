package rn

import (
	"io"
	"os/exec"
	"strings"
	"testing"
	"time"
)

// lateReader hands over its line only after a pause, as a pipe does whose reader has not been scheduled yet.
type lateReader struct {
	rest  io.Reader
	pause time.Duration
}

func (r *lateReader) Read(p []byte) (int, error) {
	time.Sleep(r.pause)
	r.pause = 0
	return r.rest.Read(p) //nolint:wrapcheck // the test's own reader
}

// The box's refusal on the frame channel is read after the process is gone: the answer waits for the reading, not only for the
// exit. It answered "ended with exit status 1" without the reason when the exit was seen first.
func TestTheForwardsLastLineIsReadBeforeTheAnswer(t *testing.T) {
	f := &Forward{said: &agentSaid{}, waited: make(chan struct{}), process: &exec.Cmd{}}
	line := `{"ok": false, "error": "unsupported", "message": "forward is switched off on a shared box"}` + "\n"
	f.tee = io.TeeReader(&lateReader{pause: 200 * time.Millisecond, rest: strings.NewReader(line)}, f.said.stdout())
	close(f.waited)
	answer := f.closedBeforeStartup()
	if message, _ := answer["message"].(string); !strings.Contains(message, "unsupported: forward is switched off on a shared box") {
		t.Fatalf("answer %v", answer)
	}
}
