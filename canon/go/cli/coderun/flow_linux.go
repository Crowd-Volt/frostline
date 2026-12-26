//go:build linux

package coderun

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"os/user"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"frostline/cli/arbiter"
	"frostline/codemode/run"
	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/domain/nextstep"
)

// flowCheck is a Maestro flow check to run: its text, the file name it came from, and the run's limits.
type flowCheck struct {
	source    *string
	device    *string
	token     runjson.Object
	text      string
	seconds   float64
	outTokens int
}

// flow runs a Maestro flow check (a .yaml file, or `--lang flow` text from MCP execute or the laptop client): the text is written
// as the caller into a fresh folder of theirs and run by `frostline test flow` as one call, with the run's deadline. The result
// keeps the run envelope (cmd run, kind flow, source) and names the caller's file, never the copy (flow_text_as_caller).
func (r *Runner) flow(ctx context.Context, c *Call, exec *run.Exec, check *flowCheck, fail func(kind, message string, next nextstep.Step) int) int {
	help := nextstep.Help("run")
	name := "check.yaml"
	if check.source != nil && (strings.HasSuffix(*check.source, ".yaml") || strings.HasSuffix(*check.source, ".yml")) {
		name = *check.source
	}
	if len(check.text) > run.MaxScriptBytes {
		return fail("file-too-large", fmt.Sprintf("the flow is larger than %d KiB", run.MaxScriptBytes>>10), help)
	}
	if piped, _ := r.Lookup(runpolicy.PipeEnv); piped != "" {
		if why, refused := runpolicy.PipedFlowRefusal(check.text); refused {
			return fail("usage", why, help)
		}
	}
	if check.token != nil {
		if err := runpolicy.AuthorizeCodeCall(check.token, check.device, []string{"test", "flow", name}); err != nil {
			next := help
			var refused *runpolicy.Refused
			if errors.As(err, &refused) && !refused.Step.IsZero() {
				next = refused.Step
			}
			return fail("scope", refusalText(err), next)
		}
	}
	if !(check.seconds > 0 && check.seconds <= run.MaxTimeoutS) {
		return fail("usage", "timeout must be between 0.5 and "+runjson.G(run.MaxTimeoutS)+" s", help)
	}
	folder, err := os.MkdirTemp("", "frostline-check-")
	if err != nil {
		return fail("cli", "the flow could not start: "+err.Error(), help)
	}
	defer func() { _ = os.RemoveAll(folder) }()
	path := filepath.Join(folder, name)
	if err = os.WriteFile(path, []byte(check.text), 0o644); err != nil { //nolint:gosec // a flow holds no secrets; the front stages its own copy
		return fail("cli", "the flow could not start: "+err.Error(), help)
	}
	started := time.Now()
	argv := []string{}
	if check.device != nil {
		argv = append(argv, "--device", *check.device)
	}
	argv = append(argv, "test", "flow", path, "--json")
	bounded, cancel := context.WithTimeout(ctx, time.Duration(check.seconds*float64(time.Second)))
	defer cancel()
	var stdout bytes.Buffer
	code := r.Front(bounded, argv, exec.Environ(""), nil, &stdout)
	if errors.Is(bounded.Err(), context.DeadlineExceeded) {
		return fail("timeout", "the flow ran past the run deadline ("+runjson.G(check.seconds)+" s); pass --timeout for a longer check", help)
	}
	lines := strings.Split(strings.TrimSpace(stdout.String()), "\n")
	flow, decoded := runjson.DecodeObject([]byte(lines[len(lines)-1]))
	if !decoded || flow == nil {
		return fail("cli", fmt.Sprintf("frostline test flow returned no JSON (exit %d)", code), help)
	}
	shown := "the flow"
	if check.source != nil && *check.source != "" {
		shown = *check.source
	}
	// the flow names its file by the path it ran from: this folder, or the stage the front copied it to
	copied := regexp.MustCompile(`[^"\s]*` + regexp.QuoteMeta(filepath.Base(folder)) + `/` + regexp.QuoteMeta(name))
	named := copied.ReplaceAllLiteral(runjson.Encode(flow), mustJSONString(shown))
	if flow, decoded = runjson.DecodeObject(named); !decoded {
		return fail("cli", "frostline test flow returned no JSON", help)
	}
	delete(flow, "cmd")
	flow["ok"] = runjson.Truthy(flow["ok"]) && code == 0
	flow["cmd"], flow["kind"] = "run", "flow"
	if check.source != nil && *check.source != "" {
		flow["source"] = *check.source
	}
	flow["wall_ms"] = math.Round(float64(time.Since(started).Microseconds())/100) / 10
	limit, ok := run.OutputBudget(check.outTokens)
	if !ok {
		limit = run.DefaultOutTokens
	}
	out := run.CapResult(flow, limit)
	printer{c}.result(out)
	if runjson.Truthy(out["ok"]) {
		return 0
	}
	return max(code, 1)
}

// mustJSONString is text as the inside of a JSON string (what json.dumps puts between the quotes).
func mustJSONString(text string) []byte {
	quoted, _ := json.Marshal(text)
	if len(quoted) < 2 { // a string always encodes, quotes and all
		return []byte(text)
	}
	return quoted[1 : len(quoted)-1]
}

var rowEnded = map[string]bool{"ended": true, "failed": true, "orphaned": true} //nolint:gochecknoglobals // a constant set

// slotsOf is the device slots a slot.status answer names. A personal box names none (null).
func slotsOf(fields arbiter.Fields) (slots int, named bool) {
	var n *int
	if raw, given := fields["slots"]; given && json.Unmarshal(raw, &n) == nil && n != nil {
		return *n, true
	}
	return 0, false
}

// DevicesUp is the base of the account's run ceiling: a team member's device slots, else the devices the account has up; at least
// one. An agent's list shows its own session's devices only, and the account's agents share the ceiling, so the reply's count of
// them all is read (account_live). A reply without it (a token pinned to a device) counts its rows. It is asked only past the
// account's first run.
func DevicesUp(ctx context.Context, exec *run.Exec) int {
	asked, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	if reply, err := (&arbiter.Client{}).Call(asked, "slot.status", nil); err == nil {
		if slots, named := slotsOf(reply.Fields); named {
			return slots
		}
	}
	account := ""
	if me, err := user.Current(); err == nil {
		account = me.Username
	}
	listing, _ := exec.Call(ctx, []string{"--json", "device", "list"}, run.CallOptions{MaxSeconds: 10}).(map[string]any)
	if up, given := runjson.Number(listing["account_live"]); given {
		return max(1, int(up))
	}
	count := 0
	rows, _ := listing["devices"].([]any)
	for _, raw := range rows {
		row, ok := raw.(map[string]any)
		if !ok || runjson.Truthy(row["internal"]) || rowEnded[runjson.Text(row["state"])] {
			continue
		}
		if owner, given := row["owner"]; given && owner != nil && owner != account {
			continue
		}
		count++
	}
	return max(1, count)
}
