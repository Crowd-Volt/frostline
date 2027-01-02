//go:build linux

package run

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"strings"

	"frostline/domain/lazyre"
)

// Frame limits (frostline_run.py MAX_REQ_BYTES, MAX_REPLY_BYTES).
const (
	maxRequest = 64 << 10
	maxReply   = 4 << 20
)

// Answerer answers one run's device calls (the Broker). The run's driver owns the worker and its socket; the broker owns what
// the calls do.
type Answerer interface {
	// Handle answers one guest envelope; hangup closes the stream after this reply (a guest that keeps sending after its
	// run failed).
	Handle(ctx context.Context, request json.RawMessage) (reply jsonValue, hangup bool)
	// Teardown stops what the run started on the device (a take still open, a running fl.each); idempotent.
	Teardown(ctx context.Context)
}

// Pumped is how the frame loop ended.
type Pumped struct {
	// Bridge is a failed exchange on the socket: the run ends as a bridge failure (security review finding 6).
	Bridge error
	// Internal is a panic of the broker or of an inner call it made, said in words: the run ends as an internal failure and the
	// process (the whole `frostline mcp` session) lives on.
	Internal string
	// Protocol is set when the guest sent a frame that is not a JSON envelope or past its byte limit.
	Protocol bool
}

// Pump sends the boot frame, then answers the worker's frames one at a time until the worker closes its end, the broker
// hangs up, or ctx ends. It returns when the exchange is over; the worker's exit is the caller's to wait for.
func Pump(ctx context.Context, w *Worker, boot *Boot, broker Answerer) Pumped {
	conn := w.Conn()
	if deadline, ok := ctx.Deadline(); ok {
		_ = conn.SetDeadline(deadline)
	}
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()
	defer func() { _ = conn.Close() }()
	if err := w.Send(boot); err != nil {
		return Pumped{Bridge: fmt.Errorf("broker bridge failed: %w", err)}
	}
	for {
		body, err := readFrame(conn, maxRequest)
		switch {
		case errors.Is(err, io.EOF):
			return Pumped{} // a clean end between frames
		case err != nil && strings.Contains(err.Error(), "exceeds byte limit"):
			return Pumped{Protocol: true}
		case errors.Is(err, io.ErrUnexpectedEOF):
			return Pumped{Protocol: true} // the stream ended inside a frame
		case err != nil:
			if ctx.Err() != nil {
				return Pumped{}
			}
			return Pumped{Bridge: fmt.Errorf("broker bridge failed: %w", err)}
		}
		if !json.Valid(body) {
			return Pumped{Protocol: true}
		}
		reply, hangup, crash := answer(ctx, broker, body)
		if crash != "" {
			return Pumped{Internal: crash}
		}
		if err := writeFrame(conn, orderedReply(reply, replyLevels), maxReply); err != nil {
			if strings.Contains(err.Error(), "exceeds byte limit") {
				return Pumped{Protocol: true}
			}
			return Pumped{Bridge: fmt.Errorf("broker bridge failed: %w", err)}
		}
		if hangup {
			return Pumped{}
		}
	}
}

// answer is broker.Handle, with a panic of the broker or of an inner call it made said in words instead (crash).
func answer(ctx context.Context, broker Answerer, body json.RawMessage) (reply jsonValue, hangup bool, crash string) {
	defer func() {
		if recovered := recover(); recovered != nil {
			crash = panicked(recovered)
		}
	}()
	reply, hangup = broker.Handle(ctx, body)
	return reply, hangup, ""
}

// panicked is a recovered panic in words, for the run's reply.
func panicked(recovered any) string {
	return clipRunes(fmt.Sprint("the run's broker failed: ", recovered), 300)
}

// Wait waits for the worker to end, killing it at the run's deadline. It says whether the deadline ended it.
func Wait(ctx context.Context, w *Worker) (timedOut bool) {
	select {
	case <-w.Exited():
		return false
	case <-ctx.Done():
		w.Kill()
		<-w.Exited()
		return true
	}
}

// scriptError is the JavaScript error the worker printed: its name, message and script line (frostline_run.py SCRIPT_ERROR).
var (
	scriptError = lazyre.New(`(?m)^(?:Possibly unhandled promise rejection: )?((?:[A-Z][A-Za-z]*)?Error: .+)$`) // Python's .{1,2048}: RE2 counts up to 1000, so the message is clipped below
	scriptAt    = lazyre.New(`\(?(<run>:\d+(?::\d+)?)\)?`)
)

// ScriptErrorMessage is frostline_run.script_error_message: the last error the script died of, with its line.
func ScriptErrorMessage(stdout string) string {
	matches := scriptError.FindAllStringSubmatchIndex(stdout, -1)
	if len(matches) == 0 {
		return ""
	}
	found := matches[len(matches)-1]
	for i := len(matches) - 1; i >= 0; i-- {
		if strings.HasPrefix(stdout[matches[i][0]:], "Possibly unhandled promise rejection: ") {
			found = matches[i]
			break
		}
	}
	if found[3]-found[2] > 2048+len("Error: ")+40 { // a line past Python's bound is no match there
		return ""
	}
	message := strings.TrimSpace(stdout[found[2]:found[3]])
	tail := stdout[found[1]:min(len(stdout), found[1]+200)]
	if where := scriptAt.FindStringSubmatch(tail); where != nil {
		message += " at " + where[1]
	}
	return message
}

func firstOf(values ...string) string {
	for _, v := range values {
		if v != "" {
			return v
		}
	}
	return ""
}
