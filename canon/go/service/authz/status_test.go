package authz

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

type statusFixture struct {
	fixture
	Cases []struct {
		Caller    string    `json:"caller"`
		Device    string    `json:"device"`
		RunOwner  string    `json:"run_owner"`
		Answer    [2]string `json:"answer"`
		OwnerOnly bool      `json:"owner_only"`
		Session   bool      `json:"session"`
	} `json:"cases"`
}

// StatusRead gives every member the answer the real `frostline status` gives (testdata/gen_status_cases.py): the full
// status, the unclaimed-device answer, or the same refusal words, with and without a session and from a Code Mode run.
func TestStatusReadMatchesThePythonGate(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("testdata", "status_cases.json"))
	if err != nil {
		t.Fatal(err)
	}
	var fx statusFixture
	if err := json.Unmarshal(raw, &fx); err != nil {
		t.Fatal(err)
	}
	if len(fx.Cases) < 700 {
		t.Fatalf("%d cases", len(fx.Cases))
	}
	counts := map[string]int{}
	for _, c := range fx.Cases {
		got, d := StatusRead(Caller{Account: c.Caller, Team: true},
			StatusSubject{Device: c.Device, RunOwner: c.RunOwner, HasSession: c.Session}, c.OwnerOnly, &fx.fixture)
		want := map[string]StatusAnswer{"full": StatusFull, "unclaimed": StatusUnclaimed, "denied": StatusDenied}[c.Answer[0]]
		counts[c.Answer[0]]++
		switch {
		case got != want:
			t.Errorf("%+v: Go %d, Python %v", c, got, c.Answer)
		case got == StatusDenied && (d == nil || d.Message != c.Answer[1]):
			t.Errorf("%+v: Go words %+v, Python %q", c, d, c.Answer[1])
		case got != StatusDenied && d != nil:
			t.Errorf("%+v: an answer with a denial %+v", c, d)
		}
	}
	for _, k := range []string{"full", "unclaimed", "denied"} {
		if counts[k] == 0 {
			t.Errorf("no %s case", k)
		}
	}
}

// Outside a team box, and for root or the service, status reads every device.
func TestStatusReadOutsideATeam(t *testing.T) {
	fx := &fixture{Owners: map[string]string{"d1": "bob"}}
	for _, c := range []Caller{{Account: "alice"}, {Team: true}} {
		if got, d := StatusRead(c, StatusSubject{Device: "d1", RunOwner: "bob", HasSession: true}, true, fx); got != StatusFull || d != nil {
			t.Errorf("%+v: %d %+v", c, got, d)
		}
	}
}

type failingFacts struct{ *fixture }

func (failingFacts) MemberList() ([]string, error) { return nil, os.ErrPermission }

// A host record that cannot be read refuses the read.
func TestStatusReadFailsClosedOnUnreadableFacts(t *testing.T) {
	got, d := StatusRead(Caller{Account: "alice", Team: true}, StatusSubject{Device: "free1"}, false, failingFacts{&fixture{}})
	if got != StatusDenied || d == nil || d.Message != FactErrorMessage {
		t.Fatalf("%d %+v", got, d)
	}
}
