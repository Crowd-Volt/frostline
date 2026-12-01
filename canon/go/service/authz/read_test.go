package authz

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

type readFixture struct {
	fixture
	Cases []struct {
		Denial    *string `json:"denial"`
		Caller    string  `json:"caller"`
		Device    string  `json:"device"`
		RunOwner  string  `json:"run_owner"`
		OwnerOnly bool    `json:"owner_only"`
		Session   bool    `json:"session"`
	} `json:"cases"`
}

// ReadDenial gives every member the answer the real read gate of `frostline look` and `frostline screenshot` gives
// (testdata/gen_read_cases.py): no denial, or the same words, with and without a session and from a Code Mode run.
func TestReadDenialMatchesThePythonGate(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("testdata", "read_cases.json"))
	if err != nil {
		t.Fatal(err)
	}
	var fx readFixture
	if err := json.Unmarshal(raw, &fx); err != nil {
		t.Fatal(err)
	}
	if len(fx.Cases) < 700 {
		t.Fatalf("%d cases", len(fx.Cases))
	}
	var allowed, denied, owned int
	for _, c := range fx.Cases {
		d := ReadDenial(Caller{Account: c.Caller, Team: true},
			StatusSubject{Device: c.Device, RunOwner: c.RunOwner, HasSession: c.Session}, c.OwnerOnly, &fx.fixture)
		switch {
		case c.Denial == nil && d != nil:
			t.Errorf("%+v: Go refuses with %q, Python allows", c, d.Message)
		case c.Denial != nil && (d == nil || d.Message != *c.Denial):
			t.Errorf("%+v: Go %+v, Python %q", c, d, *c.Denial)
		}
		if c.Denial == nil {
			allowed++
			if c.Session {
				owned++
			}
		} else {
			denied++
		}
	}
	if allowed == 0 || denied == 0 || owned == 0 {
		t.Errorf("the cases must cover allowed (%d), denied (%d) and a session's own run (%d)", allowed, denied, owned)
	}
}

// A member on her own unowned default device is allowed with no session (look then reports no session), but not on a
// free device that is not her default, and not on a default device a live session's run says is someone else's.
func TestReadDenialDefaultDeviceRules(t *testing.T) {
	fx := &fixture{MembersField: []string{"alice", "bob"}, UIDs: map[string]uint32{"alice": 1001, "bob": 1002}, Owners: map[string]string{"bobdev": "bob"}}
	alice := Caller{Account: "alice", Team: true}
	if d := ReadDenial(alice, StatusSubject{Device: "alice"}, false, fx); d != nil {
		t.Errorf("her own unowned default device: %+v", d)
	}
	if d := ReadDenial(alice, StatusSubject{Device: "free1"}, false, fx); d == nil {
		t.Error("a free device that is not her default must be refused")
	}
	if d := ReadDenial(alice, StatusSubject{Device: "alice", HasSession: true, RunOwner: "bob"}, false, fx); d == nil {
		t.Error("a live session's run owned by someone else must be refused")
	}
	if d := ReadDenial(alice, StatusSubject{Device: "alice", HasSession: true}, false, fx); d == nil {
		t.Error("a live session whose run has no owner is refused for a member")
	}
	if d := ReadDenial(alice, StatusSubject{Device: "bobdev"}, false, fx); d == nil {
		t.Error("another member's device must be refused")
	}
}

func TestReadDenialOutsideATeamAndForRootAndTheService(t *testing.T) {
	fx := &fixture{Owners: map[string]string{"d1": "bob"}}
	// Outside a team, every caller reads everything, in a Code Mode run too.
	for _, c := range []Caller{{Account: "alice"}, {}} {
		if d := ReadDenial(c, StatusSubject{Device: "d1", RunOwner: "bob", HasSession: true}, true, fx); d != nil {
			t.Errorf("%+v: %+v", c, d)
		}
	}
	// On a team box, root and the service read every device...
	if d := ReadDenial(Caller{Team: true}, StatusSubject{Device: "d1", RunOwner: "bob", HasSession: true}, false, fx); d != nil {
		t.Errorf("root or the service on a device: %+v", d)
	}
	// ...but not from a Code Mode run, as Python refuses them: no run is owned by the service or root.
	for _, run := range []StatusSubject{{Device: "d1", RunOwner: "bob", HasSession: true}, {Device: "solo", HasSession: true}, {Device: "solo"}} {
		d := ReadDenial(Caller{Team: true}, run, true, fx)
		if d == nil || d.Message != "A code-mode run reads only the selected device and its own run records." {
			t.Errorf("root or the service in a Code Mode run on %+v: %+v", run, d)
		}
	}
}

func TestReadDenialFailsClosedOnUnreadableFacts(t *testing.T) {
	d := ReadDenial(Caller{Account: "alice", Team: true}, StatusSubject{Device: "free1"}, false, failingFacts{&fixture{}})
	if d == nil {
		t.Fatal("unreadable facts must refuse the read")
	}
}

// A device nobody has started is not a missing right: the refusal is the no-session class (exit 3) so an agent starts one,
// while a device that is someone else's stays a permission (exit 2).
func TestAFreeDeviceIsNoSessionAndAnotherMembersIsPermission(t *testing.T) {
	fx := &fixture{MembersField: []string{"alice", "bob"}, UIDs: map[string]uint32{"alice": 1001, "bob": 1002}, Owners: map[string]string{"bobdev": "bob"}}
	alice := Caller{Account: "alice", Team: true}
	for _, c := range []struct {
		device, class string
		exit          int
	}{{"a-new", "no-session", 3}, {"bobdev", "permission", 2}} {
		d := ReadDenial(alice, StatusSubject{Device: c.device}, false, fx)
		if d == nil || d.Class() != c.class || d.ExitCode() != c.exit {
			t.Errorf("%s: %+v, want class %s exit %d", c.device, d, c.class, c.exit)
		}
	}
	if d := notUp("a-1"); d.Class() != "no-session" || d.Next == "" {
		t.Errorf("the verb gate's refusal: %+v", d)
	}
}

func TestAMemberMayNameAPathOnlyInsideADeviceTheyOwn(t *testing.T) {
	t.Parallel()
	trees := map[string]string{"alice": "/s/devices/alice", "bob": "/s/devices/bob"}
	owners := map[string]string{"alice": "alice", "bob": "bob"}
	member := Caller{Account: "alice", Team: true}
	for path, want := range map[string]bool{
		"/s/devices/alice/frames/x": true,
		"/s/devices/bob/frames/x":   false,
		"/s/devices/alice":          false, // the folder itself is no file inside it
		"/s/devices/alicex/y":       false,
		"/etc/passwd":               false,
	} {
		if got := MayLookInside(member, false, path, trees, owners); got != want {
			t.Errorf("%s: %v", path, got)
		}
	}
	if !MayLookInside(member, true, "/etc/passwd", trees, owners) || !MayLookInside(Caller{Account: "alice"}, false, "/etc/passwd", trees, owners) ||
		!MayLookInside(Caller{Team: true}, false, "/etc/passwd", trees, owners) {
		t.Error("an admin, a box with no accounts and the service look anywhere")
	}
}
