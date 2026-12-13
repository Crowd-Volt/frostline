package serve

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"fmt"
	"io"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/cli/local"
)

// RunEnroll is the hidden front verb `_team-enroll ACTION VALUE` (action mint or revoke), which `team.enroll` of the arbiter runs AS the
// member in the member's own user manager: the member's own core mints (or withdraws) an invite for the member, which keeps its
// own token store; root only carries the answer to the administrator's terminal. It prints the core's JSON answer and returns the
// exit code. origin is the caller's, as the front reads it (the arbiter's run has no marker, so it is cli): the core refuses mint and
// revoke to any other, so a forced-command key, an MCP, Code Mode or serve child gets no invite through this verb either.
func RunEnroll(ctx context.Context, stdout, stderr io.Writer, socket string, origin wire.Origin, action, value string) int {
	if action != "mint" && action != "revoke" {
		_, _ = fmt.Fprintln(stderr, "frostline: _team-enroll takes mint or revoke")
		return 2
	}
	args, err := json.Marshal(map[string]string{"action": action, "value": value})
	if err != nil {
		_, _ = fmt.Fprintln(stderr, "frostline:", err)
		return 1
	}
	call := &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: "_enroll", Args: args, Reply: wire.ReplyText,
		Output: wire.OutputJSON, Origin: origin, Cwd: "/", Env: map[string]string{}, FDs: []wire.FDSpec{}}
	var out, errs bytes.Buffer
	callCtx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	exit, err := (&local.Client{Socket: socket}).Call(callCtx, call, nil, local.Streams{Stdin: strings.NewReader(""), Stdout: &out, Stderr: &errs}, nil, nil)
	if err != nil {
		_, _ = fmt.Fprintln(stderr, "frostline: ask the core for the invite:", err)
		return 1
	}
	if exit.Error != nil || exit.Code != 0 {
		msg := strings.TrimSpace(errs.String())
		if exit.Error != nil {
			msg = exit.Error.Message
		}
		if msg == "" {
			msg = fmt.Sprintf("_enroll %s exited %d", action, exit.Code)
		}
		_, _ = fmt.Fprintln(stderr, "frostline:", msg)
		return 1
	}
	answer := []byte(exit.Result)
	if len(answer) == 0 {
		answer, _ = io.ReadAll(io.LimitReader(&out, 4<<10))
	}
	_, _ = stdout.Write(bytes.TrimSpace(answer))
	_, _ = stdout.Write([]byte("\n"))
	return 0
}
