// REVIEW-1799 probe. Goes in canon/go/adapters/legacy/.
// Run: go test -race -count=1 -run TestProbe1799 -v ./adapters/legacy/
package legacy

import (
	"context"
	"encoding/json"
	"io"
	"strings"
	"testing"

	"frostline/ports"
)

type recCapturer struct{ argv [][]string }

func (r *recCapturer) CaptureStdin(_ context.Context, argv []string, _ map[string]string, _ string, _ io.Reader) ([]byte, error) {
	r.argv = append(r.argv, argv)
	return []byte(`{"launched":{"session":"s1","device":"u1002-d1","wait_s":1}}` + "\n"), nil
}

func TestProbe1799StepArgvOfDevicelessAndAutoLaunches(t *testing.T) {
	t.Parallel()
	r := &recCapturer{}
	l := Launcher{CLI: r}
	in := &ports.LaunchIn{Argv: []string{"Demo"}}
	if _, err := l.Launch(t.Context(), ports.StopTarget{Account: "alice"}, in); err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(r.argv[0][:2], " "); got == "--solo _up-step" {
		t.Errorf("BUG: a device-less up asks the step for the solo session: %q", strings.Join(r.argv[0], " "))
	}
	_, _ = l.Finish(t.Context(), ports.StopTarget{Account: "alice", Device: "auto"}, in, json.RawMessage(`{"session":"s1","device":"u1002-d1"}`), true, nil)
	if got := strings.Join(r.argv[1][:4], " "); got == "--device auto _up-step finish" {
		t.Errorf("BUG: finish of an auto launch is asked on --device auto: %q", strings.Join(r.argv[1], " "))
	}
}

// A step's command line names the solo session only for the verb whose scope decided that (`down`): a launch step with no
// device gets no flag, so the CLI means the caller's own default device (REVIEW-1799 B1).
func TestSoloIsNamedOnlyForDown(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		name, device, want string
		solo               bool
	}{
		{name: "down with no device is the solo session", solo: true, want: "--solo _down-step ask"},
		{name: "a launch step with no device names none", want: "_up-step launch"},
		{name: "a launch step on a device", device: "alice", want: "--device alice _up-step launch"},
		{name: "down on a device", solo: true, device: "alice", want: "--device alice _down-step ask"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			step, phase := "_up-step", "launch"
			if tc.solo {
				step, phase = "_down-step", "ask"
			}
			got := strings.Join(stepArgv(ports.StopTarget{Device: tc.device}, step, phase, nil, tc.solo), " ")
			if got != tc.want {
				t.Fatalf("argv %q, want %q", got, tc.want)
			}
		})
	}
}
