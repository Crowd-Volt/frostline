package pyruntime

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"

	"frostline/ports"
)

// Capturer runs one internal step of the Python CLI and returns what it printed (Runner.Capture).
type Capturer interface {
	Capture(ctx context.Context, argv []string, env map[string]string, account string) ([]byte, error)
}

// StdinCapturer runs one internal step of the Python CLI with its standard input and returns what it printed
// (Runner.CaptureStdin).
type StdinCapturer interface {
	CaptureStdin(ctx context.Context, argv []string, env map[string]string, account string, stdin io.Reader) ([]byte, error)
}

// nonNil is v, or an empty slice for none: encoding/json writes a nil slice as null.
func nonNil[T any](v []T) []T {
	if v == nil {
		return []T{}
	}
	return v
}

// stepArgv is the command line of one hidden step on the target's device. An admin's --force (the owner gate) goes last: the CLI
// reads it before the verb. No device is the solo session by name (--solo: a caller of a shared box would else get their own
// default device's) only when solo says the verb's scope decided that (`down`'s). A launch step with no device gets no flag: the CLI
// then means the caller's own default device on a team box, and the one session of a box with no accounts (REVIEW-1799 B1); it
// never means the whole box because the caller named nothing.
func stepArgv(t ports.RunAs, step, phase string, flags []string, solo bool) []string {
	var argv []string
	if t.RunOwnerOnly {
		argv = append(argv, "--run-owner-only")
	}
	switch {
	case t.Device != "":
		argv = append(argv, "--device", t.Device)
	case solo:
		argv = append(argv, "--solo")
	}
	argv = append(argv, step)
	if phase != "" {
		argv = append(argv, phase)
	}
	argv = append(argv, flags...)
	if t.Force {
		argv = append(argv, "--force")
	}
	return argv
}

// decodeStep is the answer of one step: the object on its last line, or the refusal the step printed as JSON when it failed.
func decodeStep(out []byte, err error, phase string) (map[string]json.RawMessage, error) {
	obj, decoded := lastObject(out)
	if err != nil {
		var class, message string
		if decoded && json.Unmarshal(obj["error"], &class) == nil && class != "" {
			_ = json.Unmarshal(obj["message"], &message)
			for _, key := range []string{"error", "message", "ok", "cmd", "ms"} { // the step's own name and clock are not the verb's
				delete(obj, key)
			}
			return nil, &ports.StopFailure{Class: class, Message: message, Fields: obj}
		}
		return nil, fmt.Errorf("the %s step failed: %w", phase, err)
	}
	if !decoded {
		return nil, fmt.Errorf("the %s step printed no answer", phase)
	}
	return obj, nil
}

// lastObject is the JSON object on the last line of out.
func lastObject(out []byte) (map[string]json.RawMessage, bool) {
	lines := bytes.Split(bytes.TrimSpace(out), []byte("\n"))
	var obj map[string]json.RawMessage
	if len(lines) == 0 || json.Unmarshal(lines[len(lines)-1], &obj) != nil || obj == nil {
		return nil, false
	}
	return obj, true
}
