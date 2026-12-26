// Package waitfile is `frostline wait --for file PATH` as the person who typed it: the path is looked at by the front, as that
// account, because the service user cannot see their home folder. Every other wait is the core's.
package waitfile

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"os/user"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"frostline/domain/nextstep"
)

const defaultTimeoutS = 300.0

// Arm starts watching a path and returns what waits for it to change: wait blocks until the path (or the nearest folder that
// exists above it) changes, within passes, or ctx ends, and reports false only when ctx ended; done ends the watch. The watch is
// made before the path is looked at, so a change between the look and the wait is not lost.
type Arm func(ctx context.Context, path string) (wait func(ctx context.Context, within time.Duration) bool, done func())

// Run answers the call when it is a wait for a file and reports false for any other wait or verb. jsonMode is the caller's
// --json. arm starts a watch (nil: inotify). The service user never takes a file wait.
func Run(ctx context.Context, tokens []string, jsonMode bool, stdout, stderr io.Writer, arm Arm, asService bool) (int, bool) {
	arg, timeout, ok := parse(tokens)
	if !ok || asService { // the service user sees every path of the box: its wait for a file is the core's, which confines a member
		return 0, false
	}
	if arm == nil {
		arm = armInotify
	}
	started := time.Now()
	var seen map[string]any
	for {
		wait, endWatch := arm(ctx, expand(arg))
		done, now, stop := check(arg)
		seen = now
		waited := time.Since(started).Seconds()
		switch {
		case stop != nil:
			endWatch()
			stop["ok"], stop["error"], stop["for"], stop["arg"], stop["cmd"], stop["waited_s"] = false, "stopped", "file", arg, "wait", round(waited, 2)
			return finish(stop, jsonMode, stdout, stderr, 1), true
		case done:
			endWatch()
			out := map[string]any{"ok": true, "for": "file", "waited_s": round(waited, 2), "seen": seen, "arg": arg, "cmd": "wait"}
			return finish(out, jsonMode, stdout, stderr, 0), true
		case waited >= timeout:
			endWatch()
			out := map[string]any{"ok": false, "error": "timeout", "for": "file", "waited_s": round(waited, 2), "timeout_s": timeout, "seen": seen,
				"message": "file " + arg + " did not happen within " + g(timeout) + " s (wall time); last seen: " + brief(seen),
				"arg":     arg, "cmd": "wait"}
			sayNext(out, nextstep.Program("ls", "-la", expand(arg)).Hint("is it there, and who writes it?"))
			return finish(out, jsonMode, stdout, stderr, 5), true
		}
		ran := wait(ctx, time.Duration((timeout-waited)*float64(time.Second)))
		endWatch()
		if !ran {
			return 130, true
		}
	}
}

// parse is the client's own reading of `wait --for file PATH [--timeout S]`: the first two words after --for that are not flags,
// and the last --timeout. Anything it does not take for a file wait is the core's to answer (a usage error included).
func parse(tokens []string) (arg string, timeout float64, ok bool) {
	if len(tokens) == 0 || tokens[0] != "wait" {
		return "", 0, false
	}
	at := -1
	for i, t := range tokens {
		if t == "--for" {
			at = i
			break
		}
	}
	if at < 0 {
		return "", 0, false
	}
	var words []string
	for _, t := range tokens[at+1 : min(len(tokens), at+3)] {
		if !strings.HasPrefix(t, "-") {
			words = append(words, t)
		}
	}
	if len(words) == 0 {
		return "", 0, false
	}
	cond := words[0]
	if len(words) > 1 {
		arg = words[1]
	} else if before, after, found := strings.Cut(cond, ":"); found {
		cond, arg = before, after
	}
	if cond != "file" || arg == "" || len(words) > 2 {
		return "", 0, false
	}
	timeout = defaultTimeoutS
	for i, t := range tokens {
		var text string
		switch {
		case t == "--timeout" && i+1 < len(tokens):
			text = tokens[i+1]
		case strings.HasPrefix(t, "--timeout="):
			text = strings.TrimPrefix(t, "--timeout=")
		default:
			continue
		}
		if v, err := strconv.ParseFloat(text, 64); err == nil {
			timeout = v
		}
	}
	timeout = min(timeout, 86400)
	if math.IsNaN(timeout) || math.IsInf(timeout, 0) || timeout < 0 {
		return "", 0, false
	}
	return arg, timeout, true
}

// check is frostline_wait.check_file: whether the file exists and is not empty, what was seen, and a refusal when the person's own
// account may not look.
func check(arg string) (done bool, seen map[string]any, stop map[string]any) {
	path := expand(arg)
	info, err := os.Stat(path)
	switch {
	case err == nil:
		return info.Size() > 0, map[string]any{"exists": true, "bytes": info.Size()}, nil
	case errors.Is(err, os.ErrNotExist):
		return false, map[string]any{"exists": false}, nil
	case errors.Is(err, os.ErrPermission):
		dir := filepath.Dir(arg)
		if dir == "" {
			dir = "."
		}
		stop = map[string]any{"message": "cannot look at " + arg + " as " + me() + " (permission denied)", "why": "permission"}
		sayNext(stop, nextstep.Program("ls", "-ld", expand(dir)).Hint("whose folder is it? Pick a path you can read, or have the folder opened to your account"))
		return false, nil, stop
	}
	var errno syscall.Errno
	if errors.As(err, &errno) {
		return false, map[string]any{"exists": false, "errno": int(errno)}, nil
	}
	return false, map[string]any{"exists": false}, nil
}

func expand(path string) string {
	if path == "~" || strings.HasPrefix(path, "~/") {
		if home, err := os.UserHomeDir(); err == nil {
			return filepath.Join(home, strings.TrimPrefix(path, "~"))
		}
	}
	return path
}

func me() string {
	if u, err := user.Current(); err == nil && u.Username != "" {
		return u.Username
	}
	return strconv.Itoa(os.Geteuid())
}

// sayNext writes a next step into an answer. A wait for a file is about no device.
func sayNext(out map[string]any, step nextstep.Step) {
	said := step.Said("")
	out["next"], out["hint"] = said.Next, said.Hint
}

func finish(out map[string]any, jsonMode bool, stdout, stderr io.Writer, code int) int {
	if jsonMode {
		line, err := json.Marshal(out)
		if err == nil {
			_, _ = fmt.Fprintln(stdout, string(line))
		}
		return code
	}
	if out["ok"] == true {
		seen, _ := out["seen"].(map[string]any)
		bytes, _ := seen["bytes"].(int64)
		_, _ = fmt.Fprintf(stdout, "+ %s is there (%d bytes) after %.1f s\n", out["arg"], bytes, out["waited_s"])
		return code
	}
	_, _ = fmt.Fprintf(stderr, "x %v\n", out["message"])
	next, _ := out["next"].(string)
	hint, _ := out["hint"].(string)
	for _, line := range (nextstep.Said{Next: next, Hint: hint}).Lines() {
		_, _ = fmt.Fprintln(stderr, line)
	}
	return code
}

func round(x float64, digits int) float64 {
	p := math.Pow(10, float64(digits))
	return math.Round(x*p) / p
}

// g is Python's %g for a timeout.
func g(v float64) string { return strconv.FormatFloat(v, 'g', 6, 64) }

func brief(seen map[string]any) string {
	if len(seen) == 0 {
		return "nothing"
	}
	var parts []string
	for _, k := range []string{"exists", "bytes", "errno"} {
		if v, ok := seen[k]; ok {
			s := fmt.Sprint(v)
			if b, isBool := v.(bool); isBool {
				s = map[bool]string{true: "True", false: "False"}[b]
			}
			parts = append(parts, k+"="+s)
		}
	}
	return strings.Join(parts, ", ")
}
