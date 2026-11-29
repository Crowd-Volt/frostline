package legacy

import (
	"context"
	"encoding/json"
	"fmt"
	"io"

	"frostline/ports"
)

// StdinCapturer runs one internal step of the Python CLI with its standard input and returns what it printed
// (Runner.CaptureStdin).
type StdinCapturer interface {
	CaptureStdin(ctx context.Context, argv []string, env map[string]string, account string, stdin io.Reader) ([]byte, error)
}

// Launcher is ports.DeviceLauncher over the Python CLI's `_up-step` and `_relaunch-step`: each call one process, as the
// caller, JSON on its last line. It holds no policy: the verb decides what is asked and in which order.
type Launcher struct{ CLI StdinCapturer }

var _ ports.DeviceLauncher = Launcher{}

func (l Launcher) run(ctx context.Context, t ports.StopTarget, step, phase string, in *ports.LaunchIn, flags ...string) (map[string]json.RawMessage, error) {
	argv, err := json.Marshal(nonNil(in.Argv))
	if err != nil {
		return nil, fmt.Errorf("the %s step: %w", phase, err)
	}
	flags = append([]string{"--argv", string(argv)}, flags...)
	if in.AppPath != "" {
		flags = append(flags, "--app-path", in.AppPath)
	}
	out, runErr := l.CLI.CaptureStdin(ctx, stepArgv(t, step, phase, flags, false), t.Env, t.Account, in.Secrets)
	return decodeStep(out, runErr, step+" "+phase)
}

// Check implements ports.DeviceLauncher.
func (l Launcher) Check(ctx context.Context, t ports.StopTarget, in *ports.LaunchIn) error {
	_, err := l.run(ctx, t, "_up-step", "check", in)
	return err
}

// Launch implements ports.DeviceLauncher.
func (l Launcher) Launch(ctx context.Context, t ports.StopTarget, in *ports.LaunchIn) (ports.LaunchStarted, error) {
	obj, err := l.run(ctx, t, "_up-step", "launch", in)
	if err != nil {
		return ports.LaunchStarted{}, err
	}
	if raw, ok := obj["reply"]; ok {
		var reply ports.StopAnswer
		if json.Unmarshal(raw, &reply) != nil {
			return ports.LaunchStarted{}, fmt.Errorf("the launch step answered a reply that is not an object")
		}
		return ports.LaunchStarted{Reply: reply}, nil
	}
	carry, ok := obj["launched"]
	if !ok {
		return ports.LaunchStarted{}, fmt.Errorf("the launch step answered neither a reply nor a launch")
	}
	var c struct {
		Session string  `json:"session"`
		WaitS   float64 `json:"wait_s"`
		Pid     int     `json:"pid"`
		Standby bool    `json:"standby"`
	}
	if err := json.Unmarshal(carry, &c); err != nil || c.Session == "" {
		return ports.LaunchStarted{}, fmt.Errorf("the launch step answered a launch with no session")
	}
	return ports.LaunchStarted{Carry: carry, Session: c.Session, WaitS: c.WaitS, Pid: c.Pid, Standby: c.Standby}, nil
}

// Finish implements ports.DeviceLauncher.
func (l Launcher) Finish(ctx context.Context, t ports.StopTarget, in *ports.LaunchIn, carry json.RawMessage, running bool, transient map[string]int) (ports.StopAnswer, error) {
	counts, err := json.Marshal(transient)
	if err != nil {
		return nil, fmt.Errorf("the finish step: %w", err)
	}
	flags := []string{"--carry", string(carry), "--transient", string(counts)}
	if t.Device == "auto" { // the launch took a device of its own: its record is the answer's, `auto` names none (REVIEW-1799 N1)
		var took struct {
			Device string `json:"device"`
		}
		if json.Unmarshal(carry, &took) == nil && took.Device != "" {
			t.Device = took.Device
		}
	}
	if running {
		flags = append(flags, "--running")
	}
	return l.run(ctx, t, "_up-step", "finish", in, flags...)
}

// Relaunch implements ports.DeviceLauncher.
func (l Launcher) Relaunch(ctx context.Context, t ports.StopTarget, in *ports.LaunchIn) (ports.StopAnswer, error) {
	return l.run(ctx, t, "_relaunch-step", "", in)
}
