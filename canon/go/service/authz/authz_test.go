package authz

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

type fixture struct {
	UIDs         map[string]uint32 `json:"uids"`
	Admins       []string          `json:"admins"`
	MembersField []string          `json:"members"`
	Owners       map[string]string `json:"owners"`
	Cases        []struct {
		Denial     any       `json:"denial"`
		Idle       *[]string `json:"idle"`
		Live       *[]string `json:"live"`
		Kind       string    `json:"kind"`
		Caller     string    `json:"caller"`
		Verb       string    `json:"verb"`
		Sub        string    `json:"sub"`
		Device     string    `json:"device"`
		DeviceName string    `json:"device_name"`
		Flags      []string  `json:"flags"`
		Force      bool      `json:"force"`
	} `json:"cases"`
}

func (x *fixture) InGroup(a, g string) (bool, error) {
	for _, m := range x.Admins {
		if g == AdminGroup && m == a {
			return true, nil
		}
	}
	return false, nil
}
func (x *fixture) MemberList() ([]string, error) {
	return append([]string(nil), x.MembersField...), nil
}
func (x *fixture) UID(a string) (uint32, bool, error) {
	u, ok := x.UIDs[a]
	return u, ok, nil
}
func (x *fixture) Owner(d string) (string, bool, error) {
	o, ok := x.Owners[d]
	return o, ok, nil
}

func load(t *testing.T) *fixture {
	raw, err := os.ReadFile(filepath.Join("testdata", "users_cases.json"))
	if err != nil {
		t.Fatal(err)
	}
	var f fixture
	if err := json.Unmarshal(raw, &f); err != nil {
		t.Fatal(err)
	}
	return &f
}

// TestParityWithFrostlineUsers replays frostline_users.py's answers (testdata/gen_users_cases.py) through Decide. Allowed
// and Denied must match Python's answer for both an idle and a live device, with the same words. LegacyOnly is allowed only
// where Python's answer differs between an idle and a live device: everything decidable statically is decided.
func TestParityWithFrostlineUsers(t *testing.T) {
	fx := load(t)
	counts := map[string]int{}
	for _, c := range fx.Cases {
		caller := Caller{Account: c.Caller, Team: true}
		switch c.Kind {
		case "device":
			if c.Verb == "devices" || c.Verb == "look" || c.Verb == "screenshot" || c.Verb == "logs" {
				continue // reads take the read gate in main(), not device_check; covered by the "read" cases
			}
			if strings.HasPrefix(c.Verb, "_") && !IsAdmin(caller, fx) {
				continue // the hidden check refuses first; covered by the "hidden" cases
			}
			v := Decide(caller, &Request{Verb: c.Verb, Sub: c.Sub, Device: c.Device, Force: c.Force}, fx)
			static := (c.Idle == nil) == (c.Live == nil) && (c.Idle == nil || (*c.Idle)[0] == (*c.Live)[0] && (*c.Idle)[1] == (*c.Live)[1])
			switch d := v.(type) {
			case LegacyOnly:
				counts["legacy"]++
				if static {
					t.Errorf("%+v: Python answers the same idle and live (%v), Go defers", c, c.Idle)
				}
			case Allowed:
				counts["allow"]++
				if c.Idle != nil || c.Live != nil {
					t.Errorf("%+v: Go allows, Python refuses (idle %v live %v)", c, c.Idle, c.Live)
				}
			case Denied:
				counts["deny"]++
				if !static || c.Idle == nil {
					t.Errorf("%+v: Go denies (%s), Python idle %v live %v", c, d.Denial.Message, c.Idle, c.Live)
				} else if d.Denial.Message != (*c.Idle)[0] || d.Denial.Next != (*c.Idle)[1] {
					t.Errorf("%+v: words differ\n go %q %q\n py %q", c, d.Denial.Message, d.Denial.Next, *c.Idle)
				}
			}
		case "read":
			v := Decide(caller, &Request{Verb: "look", Device: c.Device, Read: true}, fx)
			want, _ := c.Denial.(string)
			d, denied := v.(Denied)
			_, deferred := v.(LegacyOnly)
			switch {
			case denied && (want == "" || d.Denial.Message != want):
				t.Errorf("read %s %s: go denies %q, python %q", c.Caller, c.Device, d.Denial.Message, want)
			case !denied && !deferred && want != "":
				t.Errorf("read %s %s: go allows, python %q", c.Caller, c.Device, want)
			}
			counts["read"]++
		case "setup":
			v := Decide(caller, &Request{Verb: c.Verb, Flags: c.Flags}, fx)
			want, _ := c.Denial.([]any)
			d, denied := v.(Denied)
			if denied != (want != nil) || (denied && (d.Denial.Message != want[0] || d.Denial.Next != want[1])) {
				t.Errorf("setup %s %s %v: go %T, python %v", c.Caller, c.Verb, c.Flags, v, want)
			}
			counts["setup"]++
		case "hidden":
			v := Decide(caller, &Request{Verb: c.Verb, Device: "x", Read: true}, fx)
			want, _ := c.Denial.([]any)
			d, denied := v.(Denied)
			if denied != (want != nil) || (denied && (d.Denial.Message != want[0] || d.Denial.Next != want[1])) {
				t.Errorf("hidden %s %s: go %T, python %v", c.Caller, c.Verb, v, want)
			}
			counts["hidden"]++
		case "default":
			if got := DefaultDevice(c.Caller, fx); got != c.DeviceName {
				t.Errorf("default_device(%s) = %s, python %s", c.Caller, got, c.DeviceName)
			}
		case "fold":
			if got := Fold(c.Caller); got != c.DeviceName {
				t.Errorf("fold(%q) = %q, python %q", c.Caller, got, c.DeviceName)
			}
		}
	}
	t.Logf("%v", counts)
	if counts["deny"] < 600 || counts["allow"] < 500 {
		t.Fatalf("fixture too thin: %v", counts)
	}
}

func TestSingleUserBoxAndServiceAllowEverything(t *testing.T) {
	fx := load(t)
	if _, ok := Decide(Caller{Team: true}, &Request{Verb: "down", Device: "alice"}, fx).(Allowed); !ok {
		t.Fatal("service user refused")
	}
	if _, ok := Decide(Caller{Account: "bob"}, &Request{Verb: "down", Device: "alice"}, fx).(Allowed); !ok {
		t.Fatal("single-user box refused")
	}
}

func TestAnotherMembersDeviceIsRefusedAndAdminForceAllowed(t *testing.T) {
	fx := load(t)
	bob, carol := Caller{Account: "bob", Team: true}, Caller{Account: "carol", Team: true}
	d, ok := Decide(bob, &Request{Verb: "tap", Device: "alice"}, fx).(Denied)
	if !ok || d.Denial.Owner != "alice" {
		t.Fatal("bob tapped alice's device")
	}
	if _, ok := Decide(bob, &Request{Verb: "tap", Device: "alice", Force: true}, fx).(Denied); !ok {
		t.Fatal("a member's --force passed")
	}
	if a, ok := Decide(carol, &Request{Verb: "tap", Device: "alice", Force: true}, fx).(Allowed); !ok || !a.Valid() {
		t.Fatal("an admin's --force refused")
	}
	if _, ok := Decide(bob, &Request{Verb: "look", Device: "alice", Read: true}, fx).(Denied); !ok {
		t.Fatal("a member read another member's screen")
	}
	if (Allowed{}).Valid() || (LegacyOnly{}).Valid() {
		t.Fatal("a verdict made outside Decide is valid")
	}
}

// brokenFacts fails one kind of read.
type brokenFacts struct {
	*fixture
	which string
}

var errRead = errors.New("unreadable")

func (b brokenFacts) InGroup(a, g string) (bool, error) {
	if b.which == "group" {
		return false, errRead
	}
	return b.fixture.InGroup(a, g)
}
func (b brokenFacts) Owner(d string) (string, bool, error) {
	if b.which == "owner" {
		return "", false, errRead
	}
	return b.fixture.Owner(d)
}

func TestAnUnreadableFactDenies(t *testing.T) {
	fx := load(t)
	for _, which := range []string{"group", "owner"} {
		f := brokenFacts{fixture: fx, which: which}
		for _, r := range []*Request{{Verb: "tap", Device: "bob"}, {Verb: "look", Device: "bob", Read: true}} {
			if d, ok := Decide(Caller{Account: "bob", Team: true}, r, f).(Denied); !ok || d.Denial.Message != FactErrorMessage {
				t.Errorf("%s unreadable, %s: %T", which, r.Verb, Decide(Caller{Account: "bob", Team: true}, r, f))
			}
		}
	}
}

func TestRunOwnerOnly(t *testing.T) {
	fx := load(t)
	alice := Caller{Account: "alice", Team: true}
	cases := []struct {
		want string
		r    Request
	}{
		{r: Request{Verb: "tap", RunOwnerOnly: true}, want: "Denied"},                      // no device selected
		{r: Request{Verb: "tap", Device: "auto", RunOwnerOnly: true}, want: "Denied"},      // auto
		{r: Request{Verb: "tap", Device: "shared1", RunOwnerOnly: true}, want: "Denied"},   // carol's
		{r: Request{Verb: "tap", Device: "free1", RunOwnerOnly: true}, want: "Denied"},     // unowned: a run never claims it
		{r: Request{Verb: "tap", Device: "alice", RunOwnerOnly: true}, want: "LegacyOnly"}, // hers; the session record decides
		{r: Request{Verb: "up", Device: "a-new", RunOwnerOnly: true}, want: "LegacyOnly"},  // may start while no session runs
		{r: Request{Verb: "look", Device: "shared1", Read: true, RunOwnerOnly: true}, want: "Denied"},
	}
	for _, c := range cases {
		got := Decide(alice, &c.r, fx)
		if name := strings.TrimPrefix(fmt.Sprintf("%T", got), "authz."); name != c.want {
			t.Errorf("%+v: %s, want %s", c.r, name, c.want)
		}
	}
}

func TestDeviceNameError(t *testing.T) {
	for name, ok := range map[string]bool{"": true, "alice": true, "a-1": true, "auto": true, "abcdefghijklmnop": true,
		"abcdefghijklmnopq": false, "-x": false, "../x": false, "a_b": false, "a.b": false} {
		if (DeviceNameError(name, true) == "") != ok {
			t.Errorf("%q", name)
		}
	}
	if DeviceNameError("auto", false) == "" {
		t.Fatal("auto allowed where it is not")
	}
}

// _blob (the member's own blob store, served by a Go handler) gets a positive grant for a member and names no device or
// owner; hiding it from members again would make every remote upload a refusal.
func TestBlobIsAMemberVerbWithAPositiveGrant(t *testing.T) {
	fx := load(t)
	bob := Caller{Account: "bob", Team: true}
	if d := Hidden(bob, "_blob", fx); d != nil {
		t.Fatalf("_blob hidden from a member: %+v", d)
	}
	if a, ok := Decide(bob, &Request{Verb: "_blob", Sub: "put"}, fx).(Allowed); !ok || !a.Valid() {
		t.Fatalf("_blob put for a member: %#v", Decide(bob, &Request{Verb: "_blob", Sub: "put"}, fx))
	}
}

// claim (an agent claims its own session device, served by a Go handler) is a member's own verb: a positive grant, with or
// without the device it names (the handler decides whose it is), and it is nobody's device gate to pass or fail.
func TestClaimIsAMemberVerbWithAPositiveGrant(t *testing.T) {
	fx := load(t)
	for _, caller := range []Caller{{Account: "alice", Team: true}, {Account: "bob", Team: true}} {
		if d := Hidden(caller, "claim", fx); d != nil {
			t.Fatalf("claim hidden from %s: %+v", caller.Account, d)
		}
		for _, device := range []string{"", "a-s1"} {
			if a, ok := Decide(caller, &Request{Verb: "claim", Device: device}, fx).(Allowed); !ok || !a.Valid() {
				t.Fatalf("claim on %q for %s: %#v", device, caller.Account, Decide(caller, &Request{Verb: "claim", Device: device}, fx))
			}
		}
	}
	if !NoDevice("claim") {
		t.Fatal("claim is gated by a device's owner, which a fresh session device has none of")
	}
}

// look and screenshot: Decide settles what the device records settle (another member's device is refused, the caller's own is
// allowed) and defers the rest to the handler's ReadDenial: no device named, and the caller's own unowned default device.
// The handler is registered as a late read handler, so the server runs it on a deferral (review of #1447, B1).
func TestLookAndScreenshotDeferOnlyWhatNeedsTheSession(t *testing.T) {
	fx := load(t)
	alice, bob := Caller{Account: "alice", Team: true}, Caller{Account: "bob", Team: true}
	for _, verb := range []string{"look", "screenshot"} {
		if !LateReadGate(verb) {
			t.Errorf("%s is not a late-gated read", verb)
		}
		defer1, defer2 := Decide(alice, &Request{Verb: verb, Device: "", Read: true}, fx), Decide(bob, &Request{Verb: verb, Device: "", Read: true}, fx)
		if _, ok := defer1.(LegacyOnly); !ok {
			t.Errorf("%s with no device: %T", verb, defer1)
		}
		if _, ok := defer2.(LegacyOnly); !ok {
			t.Errorf("%s with no device: %T", verb, defer2)
		}
		if _, ok := Decide(alice, &Request{Verb: verb, Device: "alice", Read: true}, fx).(Allowed); !ok {
			t.Errorf("%s on her own device is not allowed", verb)
		}
		if _, ok := Decide(bob, &Request{Verb: verb, Device: "alice", Read: true}, fx).(Denied); !ok {
			t.Errorf("%s on another member's device is not refused", verb)
		}
	}
}

// A member's names live in their own namespace (frostline_users.member_device): two members' "a" are two devices, a
// member's own names stay, admins keep plain names, and a name too long once prefixed is a usage refusal.
func TestMemberDeviceNamespacesAMembersNames(t *testing.T) {
	fx := load(t) // alice 1001, bob 1002, carol (admin) 1003
	alice, bob, carol := Caller{Account: "alice", Team: true}, Caller{Account: "bob", Team: true}, Caller{Account: "carol", Team: true}
	for _, test := range []struct {
		device, want  string
		problemPrefix string
		caller        Caller
	}{
		{"a", "u1001-a", "", alice},
		{"a", "u1002-a", "", bob},
		{"alice", "alice", "", bob},     // another member's own device stays theirs, and is refused
		{"shared1", "shared1", "", bob}, // a device with an owner stays as it is
		{"zz", "u1002-zz", "", bob},
		{"d15", "d15", "", bob},         // a numbered slot is the box's
		{"bgcache", "bgcache", "", bob}, // so is a runtime device
		{"u1001-a", "u1002-u1001-a", "", bob},
		{"bob-2", "bob-2", "", bob},
		{"flb-u1002", "flb-u1002", "", bob},
		{"a-xyz", "a-xyz", "", bob},
		{"u1002-a", "u1002-a", "", bob},
		{"d1", "d1", "", bob}, // a device bob already owns
		{"", "", "", bob},
		{"auto", "auto", "", bob},
		{"a", "a", "", carol},
		{"a", "a", "", Caller{Account: "bob"}}, // single-owner box
		{"abcdefghijk", "abcdefghijk", "device abcdefghijk is too long: on a shared box your device names are at most 10", bob},
	} {
		got, problem, err := MemberDevice(test.caller, test.device, fx)
		if err != nil || got != test.want || !strings.HasPrefix(problem, test.problemPrefix) || (test.problemPrefix == "") != (problem == "") {
			t.Errorf("MemberDevice(%s, %q) = %q, %q, %v; want %q, %q", test.caller.Account, test.device, got, problem, err, test.want, test.problemPrefix)
		}
	}
	if Fold("u1001") != "u-u1001" || Fold("u10a") != "u10a" {
		t.Fatalf("Fold(u1001) = %q, Fold(u10a) = %q", Fold("u1001"), Fold("u10a"))
	}
	if !mayStart(bob, false, "u1002-x", "", &view{f: fx}) || mayStart(bob, false, "u1001-x", "", &view{f: fx}) {
		t.Fatal("a member may start only their own namespace")
	}
}

// ps, devices and apps are answered by the core's lifecycle handlers, which read the session store and skip every row
// ReadDenial refuses; Decide leaves the verdict to them, so the server runs them as late read handlers on a team box.
func TestPsDevicesAndAppsAreLateGatedReads(t *testing.T) {
	fx := load(t)
	alice := Caller{Account: "alice", Team: true}
	for _, verb := range []string{"ps", "devices", "apps"} {
		if !LateReadGate(verb) {
			t.Errorf("%s is not a late-gated read", verb)
		}
		if _, ok := Decide(alice, &Request{Verb: verb, Read: true}, fx).(LegacyOnly); !ok {
			t.Errorf("%s with no device: want a deferral to the handler", verb)
		}
	}
}

// open-url and net probe act on a device the caller owns: another member's device is refused, a member's --force does not lift it,
// and an admin's --force is the only way across (as for tap).
func TestOpenURLAndNetProbeActOnTheCallersOwnDeviceOnly(t *testing.T) {
	fx := load(t)
	bob, carol := Caller{Account: "bob", Team: true}, Caller{Account: "carol", Team: true}
	for _, verb := range []string{"open-url", "net"} {
		d, ok := Decide(bob, &Request{Verb: verb, Device: "alice"}, fx).(Denied)
		if !ok || d.Denial.Owner != "alice" {
			t.Errorf("bob ran %s on alice's device", verb)
		}
		if _, ok := Decide(bob, &Request{Verb: verb, Device: "alice", Force: true}, fx).(Denied); !ok {
			t.Errorf("a member's --force passed for %s", verb)
		}
		if a, ok := Decide(carol, &Request{Verb: verb, Device: "alice", Force: true}, fx).(Allowed); !ok || !a.Valid() {
			t.Errorf("an admin's --force refused for %s", verb)
		}
	}
}

// forward acts on a device the caller owns, whatever its action: another member's device is refused (a member's --force too), and the
// supervisor-owned forward of an admin's --force is the only way across.
func TestForwardActsOnTheCallersOwnDeviceOnly(t *testing.T) {
	fx := load(t)
	bob, carol := Caller{Account: "bob", Team: true}, Caller{Account: "carol", Team: true}
	d, ok := Decide(bob, &Request{Verb: "forward", Device: "alice"}, fx).(Denied)
	if !ok || d.Denial.Owner != "alice" {
		t.Errorf("bob listed alice's forwards")
	}
	if _, ok := Decide(bob, &Request{Verb: "forward", Device: "alice", Force: true}, fx).(Denied); !ok {
		t.Error("a member's --force passed for forward")
	}
	if a, ok := Decide(carol, &Request{Verb: "forward", Device: "alice", Force: true}, fx).(Allowed); !ok || !a.Valid() {
		t.Error("an admin's --force refused for forward")
	}
}
