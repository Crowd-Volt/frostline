// Package each runs one script per device at once: fl.each in a Code Mode script, and `frostline run FILE --device a --device b`
// (DESIGN-multidev §2a, build plan PR 7). Each device's script is a complete `frostline run` of its own, started as the caller:
// its own sandboxed worker, broker, call budget, custody (the caller's agent session goes with it) and teardown. This package owns
// only the fan-out: who runs where, the budgets each child gets, the JSON in and out, and one row per device in the group's order,
// where one device's failure is that device's row and never the others'.
package each

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os/exec"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"frostline/domain/nextstep"
)

// Command is the hidden front command the Code Mode broker runs for fl.each: the request on stdin, the Result on stdout.
const Command = "_each"

// The environment a child run reads (frostline_run.run_script).
const (
	// ChildEnv marks a run that fl.each started: fl.each inside it is refused (no nesting).
	ChildEnv = "FROSTLINE_EACH_CHILD"
	// CallsEnv is a child's share of the parent run's remaining calls: the child's call limit, never above the run limit.
	CallsEnv = "FROSTLINE_RUN_MAX_CALLS"
	// LentEnv is the nonce of a device run lock the parent run holds and lends to the child for that device: the child runs on it
	// without its own lock while the lock is held and the lock's lend file says that nonce (frostline_run.acquire_run_locks).
	LentEnv = "FROSTLINE_RUN_LENT_LOCK"
)

// Limits.
const (
	MaxDevices   = 16       // a d.all group's limit (frostline_run.GROUP_MAX)
	MaxJSON      = 64 << 10 // args, and each device's returned value
	maxSource    = 64 << 10 // the callback's source, as the run's own script limit
	maxStdout    = 4 << 10  // a device's other console lines kept on its fl.each row
	maxChildRead = 24 << 20 // a child run's reply on stdout: three 3x pictures of 5 MiB each as base64, and its result
	minTimeout   = 0.5      // frostline run's shortest --timeout
	maxTimeout   = 600.0    // and its longest
	// startSlack is held back from the parent's remaining time for a child to start and answer.
	startSlack = time.Second
)

// valueKey is the key the child's script returns its value under, as its last line: the script's own console lines come first.
const valueKey = "fl.each"

// Request is fl.each as the parent run's broker sends it.
type Request struct {
	Args      string          `json:"args"`    // JSON text of the callback's second argument
	Source    string          `json:"source"`  // the callback's own source text (fn.toString() in the guest)
	Saved     string          `json:"check"`   // the name of the parent run's saved check, which each child is a part of; "" for a free script
	Begun     []string        `json:"begun"`   // the devices on which that check has started the app itself: a child's starts there are later ones
	Nonce     string          `json:"nonce"`   // the lend nonce of the devices in Lent
	Timeout   json.RawMessage `json:"timeout"` // fl.each's own timeout option in seconds, or null
	Devices   []string        `json:"devices"`
	Lent      []string        `json:"lent"`       // the devices whose run lock the parent holds and lends to their child
	TimeoutS  float64         `json:"timeout_s"`  // what is left of the parent run
	CallsEach int             `json:"calls_each"` // each child's share of the parent's remaining calls
}

// Child is one device's run as a child process: its argv after the front's own path, its stdin and its extra environment.
type Child struct {
	Stdin   []byte
	Argv    []string
	Env     []string
	Timeout time.Duration // the child's own run limit (0: the run says its own)
}

// Spawn runs one child to its end and answers its stdout.
type Spawn func(ctx context.Context, child *Child) ([]byte, error)

// Image is a picture a child's run attached, tagged with its device.
type Image struct {
	Device string `json:"device"`
	Data   string `json:"data"`
}

// Row is one device's answer: fn's value where its run succeeded, the run's failure where it did not.
type Row struct {
	Device  string `json:"device"`
	Error   string `json:"error,omitempty"`
	Message string `json:"message,omitempty"`
	nextstep.Said
	Stdout     string          `json:"stdout,omitempty"`
	Value      json.RawMessage `json:"value,omitempty"`
	FailedCall json.RawMessage `json:"failed_call,omitempty"`
	Screen     json.RawMessage `json:"screen,omitempty"`
	MS         float64         `json:"ms,omitempty"`
	Calls      int             `json:"calls"`
	OK         bool            `json:"ok"`
	Stopped    bool            `json:"stopped,omitempty"`
	begun      bool            // the child, a part of a saved check, has started the app
}

// Result is the reply: one row per device in the group's order, the calls the children made (charged to the parent run), and
// their images.
type Result struct {
	Failed  []string `json:"failed"`
	Devices []Row    `json:"devices"`
	Images  []Image  `json:"images,omitempty"`
	Begun   []string `json:"begun,omitempty"` // the devices on which a child has started the app as the first of its saved check
	OK      bool     `json:"ok"`
	Calls   int      `json:"calls"`
	MS      int64    `json:"call_ms"`
}

// runReply is the part of a child's `frostline run --json` reply a row is made of.
type runReply struct {
	FailedCall json.RawMessage `json:"failed_call"`
	Screen     json.RawMessage `json:"screen"`
	Error      string          `json:"error"`
	Message    string          `json:"message"`
	nextstep.Said
	Stdout string `json:"stdout"`
	Images []struct {
		Data string `json:"data"`
	} `json:"_images"`
	WallMS  float64 `json:"wall_ms"`
	Calls   int     `json:"calls"`
	OK      bool    `json:"ok"`
	Stopped bool    `json:"stopped"`
	Begun   bool    `json:"check_begun"`
}

// Usage is a request refused as a whole: the broker answers it as the script's usage error.
type Usage string

func (u Usage) Error() string { return string(u) }

// Check reads a request as the broker sent it: devices, the callback's source, JSON args, lends and budgets. A timeout option
// only ever shortens what the parent run has left.
func (r *Request) Check() error {
	switch {
	case len(r.Devices) == 0 || len(r.Devices) > MaxDevices:
		return Usage(fmt.Sprintf("fl.each takes 1 to %d devices", MaxDevices))
	case strings.TrimSpace(r.Source) == "" || len(r.Source) > maxSource || strings.Contains(r.Source, "[native code]"):
		return Usage("fl.each takes a function written in the script (its source is what each device runs)")
	case len(r.Args) > MaxJSON || !json.Valid([]byte(r.Args)):
		return Usage("fl.each's args are one JSON value of at most 64 KiB")
	case math.IsNaN(r.TimeoutS) || r.TimeoutS <= 0:
		return Usage("the run has no time left for fl.each")
	case len(r.Lent) > 0 && !hex20(r.Nonce):
		return Usage("fl.each lends locks only with a nonce")
	}
	if err := distinct(r.Devices); err != nil {
		return err
	}
	for _, device := range r.Lent {
		if !slices.Contains(r.Devices, device) {
			return Usage("fl.each lends a lock of a device it does not run on")
		}
	}
	if len(r.Timeout) > 0 && string(r.Timeout) != "null" {
		var limit float64
		if json.Unmarshal(r.Timeout, &limit) != nil || math.IsNaN(limit) || limit < minTimeout || limit > maxTimeout {
			return Usage("fl.each's timeout is a number of seconds from 0.5 to 600")
		}
		r.TimeoutS = min(r.TimeoutS, limit)
	}
	return nil
}

// distinct refuses a device list that names one device twice or a device by no valid name.
func distinct(devices []string) error {
	for i, device := range devices {
		if !deviceName(device) || slices.Contains(devices[:i], device) {
			return Usage("each device once, by name: " + strconv.Quote(device))
		}
	}
	return nil
}

func hex20(text string) bool {
	return len(text) == 20 && strings.Trim(text, "0123456789abcdef") == ""
}

func deviceName(name string) bool {
	return name != "" && len(name) <= 16 && name[0] != '-' &&
		strings.Trim(name, "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ-") == ""
}

// Script is the run one device makes of the callback: the callback's own source, called with that run's device and the args, its
// value returned as one JSON line. The source starts on the first line, so a line number in an error is the callback's own.
func Script(source, args string) string {
	return "const __flEach = (" + source + "\n);\n" +
		"return JSON.stringify({\"" + valueKey + "\": (await __flEach(d, " + args + ")) ?? null});"
}

// Each runs req: one child per device, all at once, and one row per device.
func Each(ctx context.Context, req *Request, spawn Spawn) Result {
	timeout := min(maxTimeout, req.TimeoutS-startSlack.Seconds())
	script := []byte(Script(req.Source, req.Args))
	result := fan(ctx, req.Devices, spawn, func(device string) (*Child, *Row) {
		switch {
		case timeout < minTimeout:
			return nil, &Row{Error: "timeout", Message: "the run had too little time left to start fl.each on " + device}
		case req.CallsEach < 1:
			return nil, &Row{Error: "call-limit", Message: "the run has no calls left for " + device}
		}
		child := &Child{
			Stdin:   script,
			Argv:    []string{"--device", device, "run", "-", "--lang", "js", "--timeout", strconv.FormatFloat(timeout, 'f', 3, 64), "--mcp-images"},
			Env:     []string{"FROSTLINE_OUTPUT=json", ChildEnv + "=1", CallsEnv + "=" + strconv.Itoa(req.CallsEach)},
			Timeout: time.Duration(timeout * float64(time.Second)),
		}
		if req.Saved != "" && !slices.Contains(req.Begun, device) {
			child.Argv = append(child.Argv, "--source="+req.Saved)
		}
		if slices.Contains(req.Lent, device) {
			child.Env = append(child.Env, LentEnv+"="+req.Nonce)
		}
		return child, nil
	}, valueRow)
	for i := range result.Devices {
		if result.Devices[i].begun {
			result.Begun = append(result.Begun, result.Devices[i].Device)
		}
	}
	return result
}

// Fan runs one `frostline run` as the caller wrote it (ARGV, without --device) on each device at once: the CLI's `frostline run
// FILE --device a --device b`. Each row is that device's run reply. Each child is a fan-out child: fl.each inside it is refused.
func Fan(ctx context.Context, devices, argv []string, spawn Spawn) Result {
	return fan(ctx, devices, spawn, func(device string) (*Child, *Row) {
		return &Child{Argv: append([]string{"--device", device}, argv...), Env: []string{"FROSTLINE_OUTPUT=json", ChildEnv + "=1"}}, nil
	}, func(reply *runReply, row *Row) { row.Stdout = reply.Stdout })
}

// fan starts the child plan makes for each device (or takes the row it answers instead), all at once, and reads each child's
// run reply into its row: the run's own failure as it said it, and success as finish makes it.
func fan(ctx context.Context, devices []string, spawn Spawn, plan func(string) (*Child, *Row), finish func(*runReply, *Row)) Result {
	started := time.Now()
	rows := make([]Row, len(devices))
	images := make([][]Image, len(devices))
	var wg sync.WaitGroup
	for i, device := range devices {
		child, early := plan(device)
		if early != nil {
			rows[i] = *early
			continue
		}
		wg.Go(func() {
			out, err := spawn(ctx, child)
			rows[i], images[i] = read(device, out, err, finish)
		})
	}
	wg.Wait()
	result := Result{OK: true, Failed: []string{}, Devices: rows, MS: time.Since(started).Milliseconds()}
	for i, device := range devices {
		rows[i].Device = device
		if !rows[i].OK {
			result.OK = false
			result.Failed = append(result.Failed, device)
		}
		result.Calls += rows[i].Calls
		result.Images = append(result.Images, images[i]...)
	}
	return result
}

// read makes one child's stdout (its run reply on the last line) a row, and tags the run's images with its device.
func read(device string, out []byte, err error, finish func(*runReply, *Row)) (Row, []Image) {
	lines := bytes.Split(bytes.TrimSpace(out), []byte("\n"))
	var reply runReply
	if json.Unmarshal(lines[len(lines)-1], &reply) != nil {
		message := "the run on " + device + " gave no answer"
		if err != nil {
			message += " (" + err.Error() + ")"
		}
		return Row{Error: "each-failed", Message: message}, nil
	}
	images := make([]Image, 0, len(reply.Images))
	for _, image := range reply.Images {
		images = append(images, Image{Device: device, Data: image.Data})
	}
	row := Row{OK: reply.OK, Calls: reply.Calls, MS: reply.WallMS, begun: reply.Begun}
	if !reply.OK {
		row.Error, row.Message, row.Said, row.Stopped = reply.Error, reply.Message, reply.Said, reply.Stopped
		row.FailedCall, row.Screen, row.Stdout = reply.FailedCall, reply.Screen, clip(strings.TrimSpace(reply.Stdout))
		if strings.Contains(row.Message, "ReferenceError") {
			row.Message += ": fl.each runs fn in its own worker, where only d, args and the globals exist; pass outer values in args"
		}
		return row, images
	}
	finish(&reply, &row)
	return row, images
}

// valueRow takes fn's value from the last line of the child's output, and keeps the lines before it.
func valueRow(reply *runReply, row *Row) {
	text := strings.TrimRight(reply.Stdout, "\n")
	logged, last := "", text
	if i := strings.LastIndexByte(text, '\n'); i >= 0 {
		logged, last = strings.TrimSpace(text[:i]), text[i+1:]
	}
	var carried map[string]json.RawMessage
	value, found := json.RawMessage(nil), false
	if json.Unmarshal([]byte(last), &carried) == nil {
		value, found = carried[valueKey]
	}
	switch {
	case !found:
		row.OK, row.Error, row.Message = false, "each-failed", "the run ended without fn's value (its output was cut?)"
	case len(value) > MaxJSON:
		row.OK, row.Error, row.Message = false, "budget", "fn's value is over 64 KiB of JSON"
	default:
		row.Value = value
	}
	row.Stdout = clip(logged)
}

func clip(text string) string {
	if len(text) <= maxStdout {
		return text
	}
	return text[:maxStdout] + "…"
}

// Exec is Spawn by running the front at path as a child, with the caller's environment and the child's own on top. A child
// that has not ended `grace` past its own run limit is killed (it ends at its own deadline first).
func Exec(path string, environ []string, grace time.Duration) Spawn {
	return func(ctx context.Context, child *Child) ([]byte, error) {
		if child.Timeout > 0 {
			var cancel context.CancelFunc
			ctx, cancel = context.WithTimeout(ctx, child.Timeout+grace)
			defer cancel()
		}
		cmd := exec.CommandContext(ctx, path, child.Argv...) // #nosec G204 -- the front itself, with words this package wrote
		cmd.Env = append(withoutKeys(environ, ChildEnv, CallsEnv, LentEnv, "FROSTLINE_OUTPUT"), child.Env...)
		cmd.Stdin = bytes.NewReader(child.Stdin)
		var out capped
		cmd.Stdout = &out
		err := cmd.Run()
		var exit *exec.ExitError
		if errors.As(err, &exit) && out.Len() > 0 {
			err = nil // a run that failed still answers its reply, and exits non-zero
		}
		return out.Bytes(), err
	}
}

func withoutKeys(environ []string, keys ...string) []string {
	return slices.DeleteFunc(slices.Clone(environ), func(entry string) bool {
		name, _, _ := strings.Cut(entry, "=")
		return slices.Contains(keys, name)
	})
}

// capped keeps at most maxChildRead bytes of a child's stdout and drops the rest.
type capped struct{ bytes.Buffer }

func (c *capped) Write(p []byte) (int, error) {
	if room := maxChildRead - c.Len(); room > 0 {
		c.Buffer.Write(p[:min(len(p), room)])
	}
	return len(p), nil
}
