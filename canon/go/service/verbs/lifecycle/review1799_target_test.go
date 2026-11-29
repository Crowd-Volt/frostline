// REVIEW-1799 probe. Goes in canon/go/service/verbs/lifecycle/.
// Run: go test -race -count=1 -run TestProbe1799 -v ./service/verbs/lifecycle/
package lifecycleverbs

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"frostline/api/local"
	"frostline/api/wire"
	"frostline/ports"
	"frostline/service"
)

type recLauncher struct {
	launch, finish []ports.StopTarget
	carry          json.RawMessage
}

func (*recLauncher) Check(context.Context, ports.StopTarget, *ports.LaunchIn) error { return nil }
func (l *recLauncher) Launch(_ context.Context, t ports.StopTarget, _ *ports.LaunchIn) (ports.LaunchStarted, error) {
	l.launch = append(l.launch, t)
	return ports.LaunchStarted{Carry: l.carry, Session: "s1", WaitS: 0}, nil
}
func (l *recLauncher) Finish(_ context.Context, t ports.StopTarget, _ *ports.LaunchIn, _ json.RawMessage, _ bool, _ map[string]int) (ports.StopAnswer, error) {
	l.finish = append(l.finish, t)
	return ports.StopAnswer{"ok": json.RawMessage(`true`)}, nil
}
func (*recLauncher) Relaunch(context.Context, ports.StopTarget, *ports.LaunchIn) (ports.StopAnswer, error) {
	return nil, nil //nolint:nilnil // unused
}

func probeUp(t *testing.T, device string, carry string) *recLauncher {
	t.Helper()
	l := &recLauncher{carry: json.RawMessage(carry)}
	h := &Up{Launcher: l, Sessions: emptySessions{}}
	h.Judge = func() service.Judge { return service.Judge{Procfs: "/proc"} }
	var out strings.Builder
	c := &service.Request{Output: wire.OutputJSON, Stdout: &out, Stderr: &strings.Builder{}, Args: upArgs(t), Team: true,
		Device: wire.DeviceID(device), Principal: local.Principal{Account: "alice", Role: local.RoleMember, UID: 1002}}
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	return l
}

// A plain `frostline up Demo` (no --device, no FROSTLINE_DEVICE) reaches the handler with Device "" (up is not OnLiveDevice, so
// the scope stage leaves it), and the Launcher then names the SOLO session (adapters/legacy stepArgv: "" -> --solo).
func TestProbe1799DevicelessUpIsAskedAsTheSoloSession(t *testing.T) {
	t.Parallel()
	if n := (&Up{}).Native(); n.OnLiveDevice || n.OwnDevice {
		t.Skip("up resolves a default device in the scope stage now (service TestScopeMeansTheCallersDefaultDeviceForALaunch)")
	}
	l := probeUp(t, "", `{"session":"s1","device":null}`)
	if len(l.launch) != 1 || l.launch[0].Device != "" {
		t.Fatalf("launch target %+v", l.launch)
	}
	t.Errorf("BUG: a member's device-less up is launched with Device %q (the adapter turns it into --solo)", l.launch[0].Device)
}

// `up --device auto`: the launch step picks the device (carry.device = u1002-d1) and the Go wait follows it, but Finish runs a
// new process with --device auto again, which reads the solo record (Python never set_device()s 'auto').
func TestProbe1799AutoFinishIsNotAskedOnTheDeviceTheLaunchTook(t *testing.T) {
	t.Parallel()
	l := probeUp(t, "auto", `{"session":"s1","device":"u1002-d1"}`)
	if len(l.finish) != 1 {
		t.Fatalf("finish %+v", l.finish)
	}
	if l.finish[0].Device != "u1002-d1" {
		t.Errorf("BUG: finish of an auto launch is asked on device %q, the launch took u1002-d1", l.finish[0].Device)
	}
}
