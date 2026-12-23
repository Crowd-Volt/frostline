package main

import (
	"context"
	"io"
	"testing"
	"time"

	"frostline/service"
)

// The whole way of a call (socket, server, dispatch): a verb writes its answer, and its deadline passes in what follows. The exit code
// is the answer's; a call without a good answer is told that its time ended.
func TestADeadlineAfterTheAnswerKeepsTheAnswersExitCode(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		said string
		good bool
	}{
		"a good answer":            {`{"ok":true,"cmd":"up"}` + "\n", true},
		"an answer that is not ok": {`{"ok":false}` + "\n", false},
		"no answer":                {"", false},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			b := newBoxWith(t, time.Second, map[string]service.Handler{"up": func(ctx context.Context, c *service.Request) (service.Reply, error) {
				_, _ = io.WriteString(c.Stdout, tc.said)
				<-ctx.Done()
				return service.Reply{Started: true}, nil
			}})
			asked := call("up", "d1", `{}`, nil)
			asked.DeadlineMS = 300
			r := roundTrip(t, b.sock, asked)
			if r.exit == nil {
				t.Fatalf("no exit: %+v", r)
			}
			if (r.exit.Code == 0) != tc.good {
				t.Fatalf("exit %d with the answer %q", r.exit.Code, r.out)
			}
		})
	}
}
