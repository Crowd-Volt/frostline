package load

import (
	"strings"
	"testing"
)

// The count follows the memory: what a box sold as 32 GB is known to hold, from there in proportion, never fewer than every box had and
// never more than one core keeps. The administrator's setting leaves the core's own limit alone.
func TestTheCountOfDevicesFollowsTheMemory(t *testing.T) {
	for _, c := range []struct {
		mib  int64
		want int
	}{{0, 47}, {7885, 47}, {15900, 47}, {32012, 47}, {48 << 10, 72}, {64 << 10, 96}, {128 << 10, 192}, {256 << 10, 248}} {
		if got := MostDevices(c.mib<<20, false); got != c.want {
			t.Errorf("a box of %d MiB: %d devices, want %d", c.mib, got, c.want)
		}
		if got := MostDevices(c.mib<<20, true); got != CoreDevices {
			t.Errorf("a box of %d MiB, opened: %d devices, want %d", c.mib, got, CoreDevices)
		}
	}
}

// One more than the count is refused at once, and told how many are up, that more can be opened, what it risks and the command; those that
// were let in and have no session yet count. Memory that is short as well does not hide it.
func TestOneMoreThanTheCountIsToldWhatOpensIt(t *testing.T) {
	if want := "echo " + DevicesWord + " | sudo tee " + DevicesFile; OpenDevices != want {
		t.Errorf("the command writes another word or file than the one that is read: %q, want %q", OpenDevices, want)
	}
	s := box(0, 0)
	w := want(0.1)
	w.Most, w.Devices, w.Pending = Most{N: 47}, 45, 1
	if d := Admit(&s, w); !d.Admit {
		t.Fatalf("46 of 47: want admit, got %+v", d)
	}
	w.Pending = 2
	d := Admit(&s, w)
	if d.Admit || d.Reason != ReasonCount {
		t.Fatalf("47 of 47: want the count, got %+v", d)
	}
	for _, words := range []string{"47 of your devices are up or starting, and the count for this machine's memory is 47", "more can be opened until the memory refuses", "some devices end",
		"stand still for seconds", "echo memory | sudo tee /etc/frostline/pool/devices"} {
		if !strings.Contains(d.Why, words) {
			t.Errorf("the refusal does not say %q: %s", words, d.Why)
		}
	}
	w.Devices, w.Pending = 91, 0 // the administrator took the setting away again
	if d := Admit(&s, w); !strings.Contains(d.Why, "91 of your devices are up, and the count for this machine's memory is 47") {
		t.Errorf("more than the count, none starting: %s", d.Why)
	}
	w.Most.Ignored = "the file holds another word"
	if d := Admit(&s, w); !strings.Contains(d.Why, "does not count: the file holds another word") {
		t.Errorf("a setting that is ignored is not named: %s", d.Why)
	}
}

// Opened: the memory refuses, in its own words, and at the core's own limit nothing is offered that would not help.
func TestAnOpenedCountLeavesItToTheMemory(t *testing.T) {
	s := box(0, 0)
	w := want(0.1)
	w.Most, w.Devices = Most{N: CoreDevices, Opened: true}, 100
	if d := Admit(&s, w); !d.Admit {
		t.Fatalf("100 devices, opened: want admit, got %+v", d)
	}
	s.Host.MemAvailable = MemReserve(s.Host.MemTotal) + gib/2
	if d := Admit(&s, w); d.Reason != ReasonMemory {
		t.Fatalf("opened, no memory: want memory, got %+v", d)
	}
	w.Devices = CoreDevices
	if d := Admit(&s, w); d.Reason != ReasonCount || strings.Contains(d.Why, "sudo") || !strings.Contains(d.Why, "248") {
		t.Fatalf("the core's own limit: %+v", d)
	}
}
