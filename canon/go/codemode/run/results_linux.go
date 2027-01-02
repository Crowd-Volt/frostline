//go:build linux

package run

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"

	"golang.org/x/sys/unix"

	"frostline/codemode"
	"frostline/codemode/runjson"
	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
)

// EndsRun is THE classification of a failed call: does it end the run (frostline_run.ends_run)? fromVerb: the reply is the
// verb's own (it carries cmd), not the broker's or the transport's.
func EndsRun(op string, res runjson.Object, fromVerb bool) bool {
	kind, _ := res["error"].(string)
	switch kind {
	case "call-limit", "run-stopped":
		return true
	case "timeout", "cli", "budget", "protocol-error", "outcome-unknown":
		if !fromVerb {
			return true
		}
	case "internal", "tool-failed", "device-failed", "cleanup-failed":
		return true
	}
	return op == "down" && has(res, "teardown")
}

// DeviceNameProblem is why name cannot be a device's (frostline_names.device_name_error, allow_auto=False), "" when it can.
func DeviceNameProblem(name string) string { return codemode.DeviceNameProblem(name) }

// timeoutAdviceS names a run's timeout and how to give a longer one (frostline_run.timeout_advice).
func timeoutAdviceS(seconds float64) string {
	return fmt.Sprintf("%s s timeout (raise it with --timeout N for frostline run, or timeout for MCP execute; default %s s, up to %s s)",
		runjson.G(seconds), runjson.G(DefaultTimeoutS), runjson.G(MaxTimeoutS))
}

// JournalPath is the caller's usage journal: FROSTLINE_JOURNAL, else the run state's journal.jsonl.
func JournalPath(state string) string {
	if p := os.Getenv("FROSTLINE_JOURNAL"); p != "" {
		if strings.HasPrefix(p, "~/") {
			if home, err := os.UserHomeDir(); err == nil {
				p = filepath.Join(home, p[2:])
			}
		}
		return p
	}
	return filepath.Join(state, "journal.jsonl")
}

// AppendJournal appends one JSONL row to the caller's usage journal (mode 0600); a failure is dropped.
func AppendJournal(state string, row runjson.Object) {
	path := JournalPath(state)
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return
	}
	fd, err := unix.Open(path, unix.O_WRONLY|unix.O_CREAT|unix.O_APPEND|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return
	}
	_, _ = unix.Write(fd, append(runjson.Encode(row), '\n'))
	_ = unix.Close(fd)
}

// sandboxNext is a sandbox-unavailable answer's next step when it names none (onboarding 12-16: it named none): doctor's Code Mode
// row starts the same contained worker and names the fix.
func sandboxNext() nextstep.Step {
	return nextstep.Frostline("doctor").Hint("its Code Mode row starts the same sandbox and names the fix")
}

// withSandboxNext is answer with sandboxNext when it is a sandbox-unavailable failure without a next step of its own.
func withSandboxNext(answer map[string]any) map[string]any {
	if answer["error"] == "sandbox-unavailable" && !hasWay(answer) {
		way(answer, sandboxNext())
	}
	return answer
}

// BusyResult is the busy answer of a run that could not take its locks (frostline_run.busy_result).
func BusyResult(device string, busy *Busy, session string) runjson.Object {
	fail := func(message string, fields map[string]any) map[string]any {
		return merged(map[string]any{"ok": false, "cmd": "run", "error": "busy", "message": message}, fields)
	}
	if busy == nil { // no reason given: the device's lock was held
		busy = &Busy{}
	}
	if busy.Holder == nil && busy.Ceiling > 0 {
		return fail(fmt.Sprintf("run limit: %d concurrent runs (your device slots on a team box, else your devices up, plus one); wait for one", busy.Ceiling),
			way(map[string]any{"limit": map[string]any{"name": "runs", "scope": "account", "value": busy.Ceiling, "used": busy.Ceiling},
				"raise": "start another device: each adds one run"}, nextstep.Words("repeat the call when one of your runs ends")))
	}
	if busy.Holder == nil {
		return fail("device busy: another script is starting here", map[string]any{"device": nullable(device)})
	}
	started := time.Unix(0, int64(busy.Holder.Started*1e9)).UTC()
	since := started.Format("15:04:05Z")
	mine := busy.Holder.Session == session
	who := "another agent session runs a script here"
	running := map[string]any{"since": since, "elapsed_s": max(0, int(time.Since(started).Seconds()))}
	if mine {
		who = "script " + busy.Holder.RunID + " running"
		running["run_id"] = busy.Holder.RunID
	}
	return fail(fmt.Sprintf("device busy: %s since %s", who, since), map[string]any{"device": nullable(device), "running": running})
}

// holdDevice is Locks over a device lock just taken and the run's slot, with the holder record other runs' busy answers read.
// deviceFD -1 is a lent lock (fl.each): it stays its holder's record.
func holdDevice(deviceFD, slotFD int, info, runID, session string) *Locks {
	if deviceFD >= 0 {
		record, _ := json.Marshal(Holder{RunID: runID, PID: os.Getpid(), Started: float64(time.Now().UnixNano()) / 1e9, Session: session})
		_ = writeRecord(info, record)
	}
	var fds []int
	for _, fd := range []int{slotFD, deviceFD} {
		if fd >= 0 {
			fds = append(fds, fd)
		}
	}
	return &Locks{info: info, runID: runID, fds: fds}
}

func inode(info os.FileInfo) uint64 {
	if st, ok := info.Sys().(*syscall.Stat_t); ok {
		return st.Ino
	}
	return 0
}

// OutputBudget is out_tokens as the run's output byte cap, false when it is out of range (frostline_run.output_budget).
func OutputBudget(value int) (int, bool) {
	return value, value >= MinOutTokens && value <= MaxOutTokens
}

// keptLabels is how many labels of the screen an answer keeps that is over its limit.
const keptLabels = 12

// CapResult keeps the compact JSON result within cap bytes (frostline_run.cap_result).
func CapResult(result runjson.Object, limit int) runjson.Object {
	trace, _ := result["trace"].([]any)
	omitted := max(0, len(trace)-maxTraceRows)
	if omitted > 0 {
		result["trace"] = slices.Clone(trace[len(trace)-maxTraceRows:])
		result["trace_omitted"], result["truncated"] = omitted, true
	}
	size := func() int { return runjson.Size(result) }
	if size() <= limit {
		return result
	}
	result["truncated"] = true
	for _, cut := range []struct {
		key  string
		keep int
	}{{"warnings", 0}, {"diagnostics", 1}} {
		for list, _ := result[cut.key].([]any); len(list) > cut.keep && size() > limit; list, _ = result[cut.key].([]any) {
			result[cut.key] = list[:len(list)-1]
		}
	}
	switch rows := result["rows"].(type) {
	case []any:
		if len(rows) > 0 {
			kept := slices.Clone(rows[:min(12, len(rows))])
			result["rows"] = kept
			for len(kept) > 0 && size() > limit {
				kept = kept[:len(kept)-1]
				result["rows"] = kept
			}
			if len(kept) == 0 {
				delete(result, "rows")
			}
		}
	case nil:
		delete(result, "rows")
	default:
		delete(result, "rows")
	}
	source, _ := result["stdout"].(string)
	if has(result, "stdout") {
		result["stdout"] = ""
	}
	// The screen gets shorter before the calls go: the message and the hint speak of it.
	screen, _ := result["screen"].(map[string]any)
	labels, _ := screen["labels"].([]any)
	total, counted := runjson.Int(screen["labels_total"])
	if !counted {
		total = int64(len(labels))
	}
	for len(labels) > keptLabels && size() > limit {
		labels = labels[:len(labels)-1]
		result["screen"] = merged(screen, map[string]any{"labels": labels, "labels_total": total})
	}
	for list, _ := result["trace"].([]any); len(list) > 0 && size() > limit; list, _ = result["trace"].([]any) {
		result["trace"] = list[1:]
		omitted++
		result["trace_omitted"] = omitted
	}
	for _, key := range []string{"screen", "first_unmet", "failed_call", "unsure_js_error", "js_error", "remaining_resources"} {
		if size() > limit {
			delete(result, key)
		}
	}
	if size() > limit {
		delete(result, "line")
		result["message"] = "Details truncated."
	}
	for _, key := range []string{"or", "hint", "next", "message"} {
		if size() > limit {
			delete(result, key)
		}
	}
	runes := []rune(source)
	low, high := 0, len(runes)
	for low < high {
		middle := (low + high + 1) / 2
		result["stdout"] = string(runes[:middle])
		if size() <= limit {
			low = middle
		} else {
			high = middle - 1
		}
	}
	if has(result, "stdout") || source != "" {
		result["stdout"] = string(runes[:low])
	}
	return result
}

var controlRE = lazyre.New("[\x00-\x08\x0b-\x1f\x7f-\u009f  ]")

// DisplaySafe shows every terminal control character of text as \xNN, so guest output cannot drive the caller's terminal.
func DisplaySafe(text string) string {
	return controlRE.ReplaceAllStringFunc(text, func(m string) string {
		r, _ := utf8.DecodeRuneInString(m)
		if r < 256 {
			return fmt.Sprintf(`\x%02x`, r)
		}
		return fmt.Sprintf(`\u%04x`, r)
	})
}

// FormatHuman is a run's result for a person's terminal: what the script printed, how the run ended, and the calls it made.
func FormatHuman(out runjson.Object) string {
	var lines []string
	if stdout, _ := out["stdout"].(string); stdout != "" {
		lines = append(lines, DisplaySafe(strings.TrimRight(stdout, "\n")))
	}
	message := runjson.Text(out["message"])
	if runjson.Truthy(out["ok"]) {
		lines = append(lines, DisplaySafe(message))
	} else {
		if message == "" {
			message = runjson.Text(out["error"])
		}
		lines = append(lines, DisplaySafe("x "+message))
	}
	if said, _ := out["js_error"].(map[string]any); said != nil {
		place := ""
		if at := runjson.Text(said["at"]); at != "" {
			place = " (" + at + ")"
		}
		lines = append(lines, DisplaySafe("  JavaScript error:  "+runjson.Text(said["message"])+place))
	}
	if other, _ := out["unsure_js_error"].(map[string]any); other != nil {
		lines = append(lines, DisplaySafe("  JavaScript error, not surely of this step:  "+runjson.Text(other["message"])+" ("+runjson.Text(other["why_unsure"])+")"))
	}
	trace, _ := out["trace"].([]any)
	omitted, _ := runjson.Int(out["trace_omitted"])
	for i, raw := range trace {
		call, _ := raw.(map[string]any)
		state := "FAILED"
		if runjson.Truthy(call["ok"]) {
			state = ""
		}
		ms, _ := runjson.Number(call["ms"])
		name := "d." + scriptPath(runjson.Text(call["verb"]))
		if target := runjson.Text(call["target"]); target != "" && target != call["verb"] { // a look's target is its own name
			name += " " + clipRunes(target, 30)
		}
		lines = append(lines, DisplaySafe(strings.TrimRight(fmt.Sprintf("  %3d  %-34s %7.2f s  %s", int(omitted)+i+1, name, ms/1000, state), " ")))
	}
	unmet, _ := out["fakes_unmet"].([]any)
	for _, line := range unmet {
		lines = append(lines, DisplaySafe(pyStr(line)))
	}
	if runjson.Truthy(out["truncated"]) {
		lines = append(lines, "Output truncated within the run budget.")
	}
	if !runjson.Truthy(out["ok"]) {
		if accepted := runjson.Text(out["accepted"]); accepted != "" && !strings.Contains(message, accepted) {
			lines = append(lines, DisplaySafe("  Accepted:  "+accepted))
		}
		screen, _ := out["screen"].(map[string]any)
		if labels, _ := screen["labels"].([]any); len(labels) != 0 && !strings.Contains(message, screenHeads) {
			shown := make([]string, 0, len(labels))
			for _, label := range labels[:min(20, len(labels))] {
				shown = append(shown, runjson.Text(label))
			}
			lines = append(lines, DisplaySafe("  Screen shows:  "+strings.Join(shown, " | ")))
		}
		paths, _ := out["image_paths"].([]any)
		if len(paths) != 0 {
			lines = append(lines, DisplaySafe("  Picture:  "+runjson.Text(paths[len(paths)-1])))
		}
	}
	return strings.Join(lines, "\n")
}
