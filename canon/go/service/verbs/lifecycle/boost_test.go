package lifecycleverbs

import (
	"strings"
	"sync"
	"testing"

	"frostline/api/wire"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/service"
)

type boostStub struct {
	devices []string
	mu      sync.Mutex
}

func (b *boostStub) Begin(device string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.devices = append(b.devices, device)
}

// A launch that started tells the share launch boost which device it took (the boost decides the rest); a refused one tells it
// nothing.
func TestAStartedLaunchTellsTheBoostItsDevice(t *testing.T) {
	t.Parallel()
	boot := &recLauncher{Runtime: &fake.Runtime{}, device: "d7"}
	boost := &boostStub{}
	h := &Up{Runtime: boot, Sessions: emptySessions{}, Boost: boost}
	h.Judge = func() service.Judge { return service.Judge{Procfs: "/proc"} }
	c := &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: upArgs(t)}
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if len(boost.devices) != 1 || boost.devices[0] != "d7" {
		t.Fatalf("boost told %v, want [d7]", boost.devices)
	}

	refused := &boostStub{}
	h = &Up{Runtime: &recLauncher{Runtime: &fake.Runtime{}}, Sessions: emptySessions{}, Boost: refused,
		Slots: &gateStub{refusal: &ports.SlotRefusal{Scope: "box", Message: "this box already runs 24 devices, its limit"}}}
	c = &service.Request{Output: wire.OutputJSON, Stdout: &strings.Builder{}, Stderr: &strings.Builder{}, Args: upArgs(t)}
	if _, err := h.Handle(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if len(refused.devices) != 0 {
		t.Fatalf("a refused launch told the boost %v", refused.devices)
	}
}
