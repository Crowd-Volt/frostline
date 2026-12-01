// REVIEW-1799 probe. Goes in canon/go/service/verbs/lifecycle/.
// Run: go test -race -count=1 -run TestProbe1799 -v ./service/verbs/lifecycle/
package lifecycleverbs

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

type recLauncher struct {
	*fake.Runtime
	device         string
	launch, finish []ports.RunAs
}

func (l *recLauncher) Boot(_ context.Context, t ports.RunAs, _ *ports.BootSpec) (ports.Launch, error) {
	l.launch = append(l.launch, t)
	return ports.Launch{Token: json.RawMessage(`{}`), Device: l.device, Session: "s1", WaitS: 0}, nil
}
func (l *recLauncher) Settle(_ context.Context, t ports.RunAs, _ *ports.BootSpec, _ *ports.Launch, _ ports.Observed) (ports.Report, error) {
	l.finish = append(l.finish, t)
	return ports.Report{"ok": json.RawMessage(`true`)}, nil
}

func probeUp(t *testing.T, device, took string) *recLauncher {
	t.Helper()
	l := &recLauncher{Runtime: &fake.Runtime{}, device: took}
	h := &Up{Runtime: l, Sessions: emptySessions{}}
	h.Judge = func() service.Judge { return service.Judge{Procfs: "/proc"} }
	var out strings.Builder
	c := &service.Request{
		Caller: service.Caller{Team: true, Principal: principal.Principal{Account: "alice", Role: principal.RoleMember, UID: 1002}},
		Output: wire.OutputJSON,
		Stdout: &out,
		Stderr: &strings.Builder{},
		Args:   upArgs(t),
		Device: wire.DeviceID(device),
	}
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	return l
}

// `up --device auto`: the launch step picks the device (carry.device = u1002-d1) and the Go wait follows it, but Finish runs a
// new process with --device auto again, which reads the solo record (Python never set_device()s 'auto').
func TestProbe1799AutoFinishIsNotAskedOnTheDeviceTheLaunchTook(t *testing.T) {
	t.Parallel()
	l := probeUp(t, "auto", "u1002-d1")
	if len(l.finish) != 1 {
		t.Fatalf("finish %+v", l.finish)
	}
	if l.finish[0].Device != "u1002-d1" {
		t.Errorf("BUG: finish of an auto launch is asked on device %q, the launch took u1002-d1", l.finish[0].Device)
	}
}
