// Package conditions is what a device can be made to run under: a slower or broken network and a slower phone, by name. It holds
// the table of presets, the rules of a person's own, and the model of the network link. It does no I/O and reads no clock.
package conditions

import (
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"slices"
	"strconv"
	"strings"
	"unicode"
)

//go:embed presets.json
var table []byte

// Network is what happens to the device's connections. A zero field changes nothing.
type Network struct {
	Offline bool `json:"offline,omitempty"`
	// DelayMS is one round trip added to every exchange, JitterMS how much each may differ from it.
	DelayMS  int `json:"delay_ms,omitempty"`
	JitterMS int `json:"jitter_ms,omitempty"`
	// DownKbps and UpKbps are thousands of bits a second, for the whole device.
	DownKbps int `json:"down_kbps,omitempty"`
	UpKbps   int `json:"up_kbps,omitempty"`
	// LossPct is the share of packets lost and sent again.
	LossPct float64 `json:"loss_pct,omitempty"`
	// The link is gone for about DropForS seconds about every DropEveryS seconds.
	DropEveryS int `json:"drop_every_s,omitempty"`
	DropForS   int `json:"drop_for_s,omitempty"`
}

// Preset is a named set of conditions.
type Preset struct {
	Network *Network `json:"network,omitempty"`
	Name    string   `json:"name"`
	What    string   `json:"what,omitempty"`
	Also    []string `json:"also,omitempty"`
	// Ports are what the network carries beside 80 and 443.
	Ports []int `json:"ports,omitempty"`
	// Slower is how many times less work the device gets done than normal on this machine (0 and 1: as normal). It names no phone.
	Slower float64 `json:"slower,omitempty"`
	// Own says a person added it.
	Own bool `json:"own,omitempty"`
}

// Refused is a server a device could not reach under its conditions, and why. Host is "" when the connection did not say it.
type Refused struct {
	Host  string `json:"host,omitempty"`
	Why   string `json:"why"`
	Port  int    `json:"port"`
	Times int    `json:"times"`
}

// The bounds of a preset.
const (
	maxDelayMS   = 10_000
	maxKbps      = 10_000_000
	minKbps      = 8
	maxLossPct   = 50
	maxDropS     = 3600
	MaxSlower    = 8 // past it the device's own upkeep takes the share: MEASURED 2026-12-22, a cap for 10 gave 13
	maxNameRunes = 40
	// MaxPorts is how many ports a preset carries beside 80 and 443: each takes one of the account's eight forwards.
	MaxPorts = 4
)

// changed marks the name of a preset a caller changed.
const changed = ", changed"

// Custom is the name of conditions given by numbers alone.
const Custom = "Custom"

// BuiltIn is the table every device can be given, in the order it is shown.
func BuiltIn() []Preset {
	var out []Preset
	if err := json.Unmarshal(table, &out); err != nil {
		return nil // the table is part of the program and a test reads it
	}
	return out
}

// key is a name as it is compared: letters and digits, lower case.
func key(name string) string {
	return strings.Map(func(r rune) rune {
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			return unicode.ToLower(r)
		}
		return -1
	}, name)
}

// Find is the preset of a name as a person types it: case, spaces and dashes do not matter.
func Find(presets []Preset, name string) (Preset, bool) {
	want := key(name)
	if want == "" {
		return Preset{}, false
	}
	for _, p := range presets {
		if key(p.Name) == want {
			return p, true
		}
		for _, also := range p.Also {
			if key(also) == want {
				return p, true
			}
		}
	}
	return Preset{}, false
}

// reserved are the words the command itself uses.
var reserved = map[string]bool{"off": true, "status": true, "list": true, "save": true, "remove": true, "normal": true, "none": true}

// Reserved says a name is one of the command's own words.
func Reserved(name string) bool { return reserved[key(name)] }

// Check says what is wrong with a preset, in words for the person who wrote it.
func (p *Preset) Check() error {
	name := strings.TrimSpace(p.Name)
	switch {
	case key(name) == "" || len([]rune(strings.TrimSuffix(name, changed))) > maxNameRunes || strings.ContainsFunc(name, unicode.IsControl):
		return fmt.Errorf("a preset needs a name of 1 to %d characters", maxNameRunes)
	case Reserved(name):
		return fmt.Errorf("%q is a word of the command; name the preset something else", name)
	case p.Network == nil && !p.CPU():
		return errors.New("a preset changes the network, the CPU or both; this one changes nothing")
	case p.Slower != 0 && (math.IsNaN(p.Slower) || p.Slower < 1 || p.Slower > MaxSlower):
		return fmt.Errorf("slower is how many times slower than normal here, from 1 to %d", MaxSlower)
	case p.CPU() && strings.Contains(key(p.Name+p.What), "iphone"):
		return errors.New("a slower CPU is so many times slower than normal on this machine; it is not measured against an iPhone, so do not name one")
	}
	switch {
	case len(p.Ports) > MaxPorts || slices.ContainsFunc(p.Ports, func(port int) bool { return port < 1 || port > 65535 }):
		return fmt.Errorf("ports are 1 to 65535, and at most %d beside 80 and 443", MaxPorts)
	case p.Network != nil:
		return p.Network.check()
	case len(p.Ports) > 0:
		return errors.New("a port goes with a slower network; this preset has none")
	}
	return nil
}

// Carry adds ports to the ones the preset's network carries.
func (p *Preset) Carry(ports []int) {
	all := slices.Concat(p.Ports, ports)
	slices.Sort(all)
	p.Ports = slices.DeleteFunc(slices.Compact(all), func(port int) bool { return port == 80 || port == 443 })
}

func (n *Network) check() error {
	between := func(v, low, high int) bool { return v == 0 || v >= low && v <= high }
	switch {
	case n.Offline && *n != (Network{Offline: true}):
		return errors.New("offline goes with no other network number")
	case !between(n.DelayMS, 1, maxDelayMS):
		return fmt.Errorf("delay is a round trip of 1 to %d ms", maxDelayMS)
	case n.JitterMS < 0 || n.JitterMS > n.DelayMS:
		return errors.New("jitter is at most the delay")
	case !between(n.DownKbps, minKbps, maxKbps) || !between(n.UpKbps, minKbps, maxKbps):
		return fmt.Errorf("down and up are %d to %d kbps", minKbps, maxKbps)
	case math.IsNaN(n.LossPct) || n.LossPct < 0 || n.LossPct > maxLossPct:
		return fmt.Errorf("loss is 0 to %d percent", maxLossPct)
	case (n.DropEveryS == 0) != (n.DropForS == 0):
		return errors.New("dropping out needs both: how often, and for how long")
	case n.DropEveryS < 0 || n.DropEveryS > maxDropS || n.DropForS < 0 || n.DropForS > n.DropEveryS:
		return errors.New("the link drops out for less time than the time between two drops")
	}
	return nil
}

// CPU says the preset slows the phone.
func (p *Preset) CPU() bool { return p.Slower > 1 }

// Change is what a caller sets on top of a preset; a nil field keeps the preset's.
type Change struct {
	Offline                                                   *bool
	DelayMS, JitterMS, DownKbps, UpKbps, DropEveryS, DropForS *int
	LossPct, Slower                                           *float64
}

// Empty says it changes nothing.
func (c Change) Empty() bool { return c == Change{} }

// With is the preset with a caller's changes. Its name says that it was changed.
func (p *Preset) With(c Change) Preset {
	if c.Empty() {
		return *p
	}
	out := *p
	out.Also, out.Own = nil, false
	if p.Name == "" {
		out.Name = Custom
	} else {
		out.Name = p.Name + changed
	}
	n := Network{}
	if p.Network != nil {
		n = *p.Network
	}
	set := func(to, from *int) {
		if from != nil {
			*to = *from
		}
	}
	set(&n.DelayMS, c.DelayMS)
	set(&n.JitterMS, c.JitterMS)
	set(&n.DownKbps, c.DownKbps)
	set(&n.UpKbps, c.UpKbps)
	set(&n.DropEveryS, c.DropEveryS)
	set(&n.DropForS, c.DropForS)
	if c.LossPct != nil {
		n.LossPct = *c.LossPct
	}
	if c.Offline != nil {
		n.Offline = *c.Offline
	}
	out.Network = nil
	if n != (Network{}) {
		out.Network = &n
	}
	if c.Slower != nil {
		out.Slower = *c.Slower
	}
	return out
}

func number(v float64) string { return strconv.FormatFloat(v, 'f', -1, 64) }

func rate(kbps int) string {
	if kbps >= 1000 {
		return number(float64(kbps)/1000) + " Mbps"
	}
	return strconv.Itoa(kbps) + " kbps"
}

// Line is the preset's numbers in one line of words.
func (p *Preset) Line() string {
	var parts []string
	if n := p.Network; n != nil {
		if n.Offline {
			parts = append(parts, "no network")
		}
		if n.DelayMS > 0 {
			text := strconv.Itoa(n.DelayMS) + " ms round trip"
			if n.JitterMS > 0 {
				text += " (± " + strconv.Itoa(n.JitterMS) + " ms)"
			}
			parts = append(parts, text)
		}
		if n.DownKbps > 0 {
			parts = append(parts, rate(n.DownKbps)+" down")
		}
		if n.UpKbps > 0 {
			parts = append(parts, rate(n.UpKbps)+" up")
		}
		if n.LossPct > 0 {
			parts = append(parts, number(n.LossPct)+"% of packets lost")
		}
		if n.DropEveryS > 0 {
			parts = append(parts, fmt.Sprintf("gone for about %d s about every %d s", n.DropForS, n.DropEveryS))
		}
	}
	if len(p.Ports) > 0 {
		parts = append(parts, "port "+strings.Trim(strings.ReplaceAll(fmt.Sprint(p.Ports), " ", ", "), "[]")+" carried too")
	}
	if p.CPU() {
		parts = append(parts, "CPU "+number(p.Slower)+"x slower than normal here")
	}
	return strings.Join(parts, ", ")
}
