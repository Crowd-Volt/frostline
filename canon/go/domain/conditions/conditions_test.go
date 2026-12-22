package conditions

import (
	"errors"
	"slices"
	"strings"
	"testing"
	"time"
)

func TestThePublishedNamesCarryChromesNumbers(t *testing.T) {
	// ChromeDevTools/devtools-frontend front_end/core/sdk/NetworkManager.ts: targetLatency, and download and upload after its factor.
	for _, want := range []struct {
		name            string
		delay, down, up int
	}{{"Fast 4G", 60, 8100, 1350}, {"Slow 4G", 150, 1440, 675}, {"3G", 400, 400, 400}} {
		p, ok := Find(BuiltIn(), want.name)
		if !ok || p.Network == nil {
			t.Fatalf("%s: no network preset", want.name)
		}
		if n := *p.Network; n.DelayMS != want.delay || n.DownKbps != want.down || n.UpKbps != want.up || n.LossPct != 0 {
			t.Errorf("%s: %+v, want %+v", want.name, n, want)
		}
	}
	if p, ok := Find(BuiltIn(), "offline"); !ok || p.Network == nil || !p.Network.Offline {
		t.Errorf("offline: %+v %v", p, ok)
	}
}

func TestANameIsFoundAsAPersonTypesIt(t *testing.T) {
	for _, typed := range []string{"Slow 4G", "slow-4g", "slow4g", " SLOW_4G "} {
		if p, ok := Find(BuiltIn(), typed); !ok || p.Name != "Slow 4G" {
			t.Errorf("%q: %q %v", typed, p.Name, ok)
		}
	}
	if p, ok := Find(BuiltIn(), "slow 3g"); !ok || p.Name != "3G" { // Chrome's older name for it
		t.Errorf("slow 3g: %q %v", p.Name, ok)
	}
	if _, ok := Find(BuiltIn(), "5G"); ok {
		t.Error("5G is no preset")
	}
}

func TestNoPresetNamesAnIPhoneModel(t *testing.T) {
	for _, p := range BuiltIn() {
		if text := strings.ToLower(p.Name + " " + p.What); strings.Contains(text, "iphone") {
			t.Errorf("%s names an iPhone; a CPU cap is not calibrated against one: %s", p.Name, p.What)
		}
		if err := p.Check(); err != nil {
			t.Errorf("%s: %v", p.Name, err)
		}
	}
	bad := Preset{Name: "iPhone SE", Slower: 4}
	if err := bad.Check(); err == nil {
		t.Error("a person's own preset may not name a CPU cap after an iPhone")
	}
	if err := (&Preset{Name: "iPhone on 3G", Network: &Network{DelayMS: 400}}).Check(); err != nil {
		t.Errorf("a network preset may: %v", err)
	}
}

func TestABadPresetIsRefusedInWords(t *testing.T) {
	for name, p := range map[string]Preset{
		"no name":     {Slower: 2},
		"nothing":     {Name: "x"},
		"slower":      {Name: "x", Slower: 0.5},
		"too slow":    {Name: "x", Slower: 9},
		"loss":        {Name: "x", Network: &Network{LossPct: 60}},
		"jitter":      {Name: "x", Network: &Network{DelayMS: 10, JitterMS: 50}},
		"drops":       {Name: "x", Network: &Network{DropEveryS: 3, DropForS: 5}},
		"half a drop": {Name: "x", Network: &Network{DropEveryS: 30}},
		"off":         {Name: "Off", Slower: 2},
		"no port":     {Name: "x", Network: &Network{DelayMS: 10}, Ports: []int{0}},
		"five ports":  {Name: "x", Network: &Network{DelayMS: 10}, Ports: []int{1, 2, 3, 4, 5}},
		"only a port": {Name: "x", Slower: 2, Ports: []int{8443}},
	} {
		if err := p.Check(); err == nil {
			t.Errorf("%s: accepted %+v", name, p)
		}
	}
}

func TestALinkGivesTheRateAndTheDelayItPromises(t *testing.T) {
	n := Network{DelayMS: 150, DownKbps: 1440, UpKbps: 675}
	down := NewLine(n, 1, 1).Down
	var at, last time.Duration
	const chunk, total = 1460, 1_440_000 / 8 * 10 // ten seconds of the link
	for sent := 0; sent < total; sent += chunk {
		pass := down.Send(at, chunk)
		at, last = pass.Free, pass.Arrives
	}
	if got := last.Seconds(); got < 10 || got > 10.2 { // ten seconds of bytes and half a round trip
		t.Errorf("ten seconds of bytes arrived after %.2f s", got)
	}
	if first := NewLine(n, 1, 1).Down.Send(0, 10).Arrives; first < 75*time.Millisecond || first > 80*time.Millisecond {
		t.Errorf("ten bytes took %v, want half of 150 ms", first)
	}
}

func TestConditionsAreInTheAppsTime(t *testing.T) {
	n := Network{DelayMS: 100, DownKbps: 800, DropEveryS: 30, DropForS: 5}
	one, eight := NewLine(n, 1, 1), NewLine(n, 1, 8)
	a, b := one.Down.Send(0, 1000).Arrives, eight.Down.Send(0, 1000).Arrives
	if b < 8*a-time.Microsecond || b > 8*a+time.Microsecond {
		t.Errorf("at an eighth of the speed %v, want 8 x %v", b, a)
	}
	x, _ := one.Out(0)
	y, _ := eight.Out(0)
	if d := y.Start - 8*x.Start; d < -time.Microsecond || d > time.Microsecond {
		t.Errorf("the first outage starts at %v, want 8 x %v", y.Start, x.Start)
	}
}

func TestLossHoldsBytesBackAndIsAsOftenAsPromised(t *testing.T) {
	line := NewLine(Network{DelayMS: 100, LossPct: 5}, 7, 1)
	lost, late := 0, 0
	const packets = 20000
	for i := range packets {
		at := time.Duration(i) * time.Second
		pass := line.Down.Send(at, 1000)
		lost += pass.Lost
		if pass.Arrives-at > 200*time.Millisecond {
			late++
		}
	}
	if share := float64(late) / packets; share < 0.045 || share > 0.055 {
		t.Errorf("%.3f of the packets came late, want about 0.05", share)
	}
	if lost < late {
		t.Errorf("%d lost, %d late", lost, late)
	}
}

func TestTheLinkDropsOutAndComesBackAtTheSameTimesForASeed(t *testing.T) {
	n := Network{DelayMS: 100, DropEveryS: 30, DropForS: 5}
	windows := func(seed uint64) []Outage {
		line := NewLine(n, seed, 1)
		var out []Outage
		for s := range 3600 {
			if o, down := line.Out(time.Duration(s) * time.Second); down && !slices.Contains(out, o) {
				out = append(out, o)
			}
		}
		return out
	}
	a, b := windows(3), windows(3)
	if !slices.Equal(a, b) || slices.Equal(a, windows(4)) {
		t.Error("a seed must give the same outages, another seed others")
	}
	if len(a) < 80 || len(a) > 130 { // an hour, about one each 35 s
		t.Errorf("%d outages in an hour", len(a))
	}
	var gone time.Duration
	for _, o := range a {
		gone += o.End - o.Start
	}
	if mean := gone.Seconds() / float64(len(a)); mean < 4.3 || mean > 5.7 {
		t.Errorf("an outage lasts %.1f s on average, want about 5", mean)
	}
	line := NewLine(n, 3, 1)
	o := a[0]
	if pass := line.Up.Send(o.Start+time.Millisecond, 100); pass.Arrives < o.End {
		t.Errorf("bytes got through an outage: %v, it ends %v", pass.Arrives, o.End)
	}
}

func TestAnOverrideChangesOneThing(t *testing.T) {
	p, _ := Find(BuiltIn(), "Slow 4G")
	loss := 2.0
	got := p.With(Change{LossPct: &loss})
	if got.Network.LossPct != 2 || got.Network.DownKbps != 1440 || got.Name != "Slow 4G, changed" {
		t.Errorf("%+v %+v", got, got.Network)
	}
	if p.Network.LossPct != 0 {
		t.Error("the table was changed")
	}
	slower := 3.0
	if own := (&Preset{}).With(Change{Slower: &slower}); own.Name != "Custom" || own.Slower != 3 {
		t.Errorf("%+v", own)
	}
}

func TestAPresetSaysItselfInOneLine(t *testing.T) {
	p := Preset{Name: "x", Slower: 4, Network: &Network{DelayMS: 600, JitterMS: 300, DownKbps: 256, UpKbps: 96, LossPct: 3, DropEveryS: 30, DropForS: 5}}
	want := "600 ms round trip (± 300 ms), 256 kbps down, 96 kbps up, 3% of packets lost, gone for about 5 s about every 30 s, CPU 4x slower than normal here"
	if got := p.Line(); got != want {
		t.Errorf("%s\nwant %s", got, want)
	}
	if got := (&Preset{Name: "Offline", Network: &Network{Offline: true}}).Line(); got != "no network" {
		t.Error(got)
	}
}

func TestALongNameTakesAChange(t *testing.T) {
	own := Preset{Name: strings.Repeat("n", maxNameRunes), Network: &Network{DelayMS: 300}}
	loss := 2.0
	changed := own.With(Change{LossPct: &loss})
	if err := errors.Join(own.Check(), changed.Check()); err != nil {
		t.Error(err)
	}
	if own.Name += "n"; own.Check() == nil {
		t.Error("a name may be any length")
	}
}

func TestAPresetCarriesThePortsAPersonNames(t *testing.T) {
	p, _ := Find(BuiltIn(), "Slow 4G")
	p.Carry([]int{9000, 443, 8443})
	p.Carry([]int{8443, 80})
	if !slices.Equal(p.Ports, []int{8443, 9000}) || p.Check() != nil || p.Name != "Slow 4G" {
		t.Errorf("%+v: %v", p, p.Check())
	}
	if want := "150 ms round trip, 1.44 Mbps down, 675 kbps up, port 8443, 9000 carried too"; p.Line() != want {
		t.Errorf("%q", p.Line())
	}
}
