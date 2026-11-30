package legacy

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"strconv"

	"frostline/ports"
)

// Capturer runs one internal step of the Python CLI and returns what it printed (Runner.Capture).
type Capturer interface {
	Capture(ctx context.Context, argv []string, env map[string]string, account string) ([]byte, error)
}

// Stopper is ports.DeviceStopper over the Python CLI's `_down-step`: each call one process, as the caller, JSON on its last
// line. It holds no policy: the verb decides what is asked and in which order.
type Stopper struct{ CLI Capturer }

var _ ports.DeviceStopper = Stopper{}

// nonNil is v, or an empty slice for none: encoding/json writes a nil slice as null.
func nonNil[T any](v []T) []T {
	if v == nil {
		return []T{}
	}
	return v
}

func floatArg(v float64) string { return strconv.FormatFloat(v, 'g', -1, 64) }

// words are the flags every phase takes for the words of the `down`.
func words(w ports.StopWords) []string {
	argv := []string{"--timeout", floatArg(w.Timeout)}
	if w.Session != "" {
		argv = append(argv, "--session="+w.Session) // `=`: a value that starts with `-` is still a value
	}
	if w.StartedBefore != nil {
		argv = append(argv, "--started-before", floatArg(*w.StartedBefore))
	}
	if w.Unclaimed {
		argv = append(argv, "--only-unclaimed")
	}
	if w.NoRefill {
		argv = append(argv, "--no-refill")
	}
	if w.Wait {
		argv = append(argv, "--wait")
	}
	if w.Why != "" {
		argv = append(argv, "--why="+w.Why)
	}
	return argv
}

// run runs one phase and decodes the object on its last line. A phase the CLI failed (it exits non-zero with its refusal as
// JSON) is a *ports.StopFailure.
func (s Stopper) run(ctx context.Context, t ports.StopTarget, phase string, flags ...string) (map[string]json.RawMessage, error) {
	out, err := s.CLI.Capture(ctx, stepArgv(t, "_down-step", phase, flags, true), t.Env, t.Account)
	return decodeStep(out, err, phase)
}

// stepArgv is the command line of one phase of the hidden verb step on the target's device. An admin's --force (the owner gate)
// goes last: the CLI reads it before the verb. No device is the solo session by name (--solo: a caller of a shared box would else
// get their own default device's) only when solo says the verb's scope decided that (`down`'s). A launch step with no device
// gets no flag: the CLI then means the caller's own default device on a team box, and the one session of a box with no accounts
// (REVIEW-1799 B1); it never means the whole box because the caller named nothing.
func stepArgv(t ports.StopTarget, step, phase string, flags []string, solo bool) []string {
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

// decodeStep is the answer of one phase: the object on its last line, or the refusal the step printed as JSON when it failed.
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

// Begin implements ports.DeviceStopper.
func (s Stopper) Begin(ctx context.Context, t ports.StopTarget, w ports.StopWords) (ports.StopBegin, error) {
	obj, err := s.run(ctx, t, "begin", words(w)...)
	if err != nil {
		return ports.StopBegin{}, err
	}
	var out ports.StopBegin
	if raw, ok := obj["pool_epoch"]; ok {
		var epoch *int
		if json.Unmarshal(raw, &epoch) == nil {
			out.PoolEpoch = epoch
		}
	}
	var session struct {
		Overlay bool `json:"dev_overlay"`
	}
	if raw, ok := obj["session"]; ok {
		_ = json.Unmarshal(raw, &session)
	}
	out.Overlay = session.Overlay
	return out, nil
}

// Refuse implements ports.DeviceStopper.
func (s Stopper) Refuse(ctx context.Context, t ports.StopTarget, w ports.StopWords, message string) error {
	_, err := s.run(ctx, t, "refuse", append(words(w), "--message="+message)...)
	return err
}

// Ask implements ports.DeviceStopper.
func (s Stopper) Ask(ctx context.Context, t ports.StopTarget, w ports.StopWords, sid string) (ports.StopAsk, error) {
	obj, err := s.run(ctx, t, "ask", append(words(w), "--sid="+sid)...)
	if err != nil {
		return ports.StopAsk{}, err
	}
	var out ports.StopAsk
	if raw, ok := obj["changed"]; ok {
		_ = json.Unmarshal(raw, &out.Changed)
		if cur, ok := obj["current"]; ok {
			_ = json.Unmarshal(cur, &out.Current)
		}
		return out, nil
	}
	out.By, out.ExecsStopped, out.Audio = obj["by"], obj["execs_stopped"], obj["audio"]
	if raw, ok := obj["alive_at_down"]; ok {
		_ = json.Unmarshal(raw, &out.AliveAtDown)
	}
	return out, nil
}

// Reap implements ports.DeviceStopper.
func (s Stopper) Reap(ctx context.Context, t ports.StopTarget, w ports.StopWords, sid string) (ports.StopAnswer, error) {
	obj, err := s.run(ctx, t, "reap", append(words(w), "--sid="+sid)...)
	if err != nil {
		return nil, err
	}
	return obj, nil
}

// Finish implements ports.DeviceStopper.
func (s Stopper) Finish(ctx context.Context, t ports.StopTarget, w ports.StopWords, sid string, in *ports.StopFinish) (ports.StopAnswer, error) {
	argv := append(words(w), "--sid="+sid, "--started", floatArg(in.Started), "--finish-by", floatArg(in.Deadline))
	if len(in.Execs) > 0 && string(in.Execs) != "null" {
		argv = append(argv, "--execs", string(in.Execs))
	}
	if len(in.Audio) > 0 && string(in.Audio) != "null" {
		argv = append(argv, "--audio", string(in.Audio))
	}
	if in.AliveAtDown {
		argv = append(argv, "--alive-at-down")
	}
	if in.PoolEpoch != nil {
		argv = append(argv, "--pool-epoch", strconv.Itoa(*in.PoolEpoch))
	}
	obj, err := s.run(ctx, t, "finish", argv...)
	if err != nil {
		return nil, err
	}
	return obj, nil
}

// End implements ports.DeviceStopper.
func (s Stopper) End(ctx context.Context, t ports.StopTarget) error {
	_, err := s.run(ctx, t, "end")
	return err
}

// AllBegin implements ports.DeviceStopper.
func (s Stopper) AllBegin(ctx context.Context, t ports.StopTarget) (json.RawMessage, error) {
	obj, err := s.run(ctx, t, "all-begin")
	if err != nil {
		return nil, err
	}
	return obj["withdrawn"], nil
}

// AllEnd implements ports.DeviceStopper.
func (s Stopper) AllEnd(ctx context.Context, t ports.StopTarget, in ports.AllEnd) (ports.AllEnded, error) {
	prefixes, err := json.Marshal(nonNil(in.Prefixes)) // a nil slice would be `null`, which the step cannot iterate
	if err != nil {
		return ports.AllEnded{}, fmt.Errorf("the launches to wait for: %w", err)
	}
	meant, err := json.Marshal(nonNil(in.Meant))
	if err != nil {
		return ports.AllEnded{}, fmt.Errorf("the devices meant: %w", err)
	}
	flags := []string{"--prefixes", string(prefixes), "--meant", string(meant), "--timeout", floatArg(in.Timeout)}
	if in.Wait {
		flags = append(flags, "--wait")
	}
	obj, err := s.run(ctx, t, "all-end", flags...)
	if err != nil {
		return ports.AllEnded{}, err
	}
	var out ports.AllEnded
	out.Freed = obj["freed"]
	out.Left, out.Others = obj["left"], obj["others"]
	for key, into := range map[string]any{"live": &out.Live, "waited": &out.Waited, "settled": &out.Settled} {
		if raw, ok := obj[key]; ok {
			if err := json.Unmarshal(raw, into); err != nil {
				return ports.AllEnded{}, fmt.Errorf("the all-end step's %s is not as expected: %w", key, err)
			}
		}
	}
	return out, nil
}
