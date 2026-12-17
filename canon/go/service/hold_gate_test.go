package service

import (
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
)

// While a person holds a device, an agent's call that would change it fails fast with person-driving; its reads and its ask
// still run, a person's own calls run, and the hold's end lets the agent back.
func TestAPersonsHoldRefusesTheAgentsCallsThatChangeTheDevice(t *testing.T) {
	m, err := ManifestFromSchema(catalog(t))
	if err != nil {
		t.Fatal(err)
	}
	s := &Server{}
	s.people.Hold("b", "L1", time.Minute)
	call := func(verb, device string, agent bool) *Failure {
		v, ok := m.Lookup(verb)
		if !ok {
			t.Fatalf("%s is not in the catalog", verb)
		}
		return s.heldRefusal(&v, &wire.Call{Verb: wire.VerbName(verb), Device: wire.DeviceID(device), RunOwnerOnly: agent})
	}
	for _, verb := range []string{"tap", "type", "swipe", "key", "up", "relaunch", "down", "device home", "device rotate", "test", "state restore"} {
		f := call(verb, "b", true)
		if f == nil || f.Name != PersonDriving || f.Class != ClassBusy || f.Next == "" {
			t.Fatalf("an agent's %s on a held device: %+v", verb, f)
		}
	}
	for _, verb := range []string{"look", "device list", "logs", "device ask", "status", "app list"} {
		if f := call(verb, "b", true); f != nil {
			t.Fatalf("an agent's %s on a held device was refused: %+v", verb, f)
		}
	}
	if f := call("tap", "b", false); f != nil {
		t.Fatalf("the person's own tap was refused: %+v", f)
	}
	if f := call("tap", "c", true); f != nil {
		t.Fatalf("another device was refused: %+v", f)
	}
	s.people.Release("b", "L1", "", nil)
	if f := call("tap", "b", true); f != nil {
		t.Fatalf("a released device still refuses: %+v", f)
	}
}

// The gate over the real catalog refuses by default: the verbs an agent may still call on a held device are pinned here, so a
// verb added to the catalog is refused, or fails this test until someone classifies it.
func TestTheHoldGateOverTheCatalogRefusesByDefault(t *testing.T) {
	m, err := ManifestFromSchema(catalog(t))
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range holdPasses() {
		if _, ok := m.Lookup(name); !ok {
			t.Errorf("holdPasses names %q, which the catalog does not have", name)
		}
	}
	passing := []string{}
	for name, v := range m.verbs {
		if !HoldApplies(&v) && !strings.HasPrefix(name, "_") && !DeviceFree(name) {
			passing = append(passing, name)
		}
	}
	slices.Sort(passing)
	want := slices.Sorted(slices.Values(slices.DeleteFunc(holdPasses(), DeviceFree)))
	if !slices.Equal(passing, want) {
		t.Fatalf("an agent's calls that run on a held device: %v, want %v", passing, want)
	}
}
