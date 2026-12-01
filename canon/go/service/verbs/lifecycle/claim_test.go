package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"maps"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// claimBook is the ownership store as claim asks of it: one statement that records an owner only where there is none.
type claimBook struct {
	fail    error
	owners  map[string]string
	running map[string]bool // device -> a session record exists (true: its supervisor is alive)
	proc    string          // a /proc with the live supervisors of running
	mu      sync.Mutex
}

func (b *claimBook) claim(_ context.Context, device, account string) (bool, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.fail != nil {
		return false, b.fail
	}
	if owner, found := b.owners[device]; found {
		return owner == account, nil
	}
	b.owners[device] = account
	return true, nil
}

func claimArgs(t *testing.T, raw string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["claim"](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

type claimed struct {
	err   error
	out   string
	reply service.Reply
}

// claimReads is the box _claim reads: the book's owners, the members of a team box, and the session records of devices that are up
// (a record is alive when its supervisor is: here the one named "live" in book.running).
func claimReads(book *claimBook) Reads {
	return Reads{
		ClaimDevice: book.claim, Facts: claimFacts{},
		Owners: func(context.Context) (map[string]string, error) {
			book.mu.Lock()
			defer book.mu.Unlock()
			return maps.Clone(book.owners), nil
		},
		Sessions: func(context.Context) (map[string]json.RawMessage, error) {
			docs := map[string]json.RawMessage{}
			for device, alive := range book.running {
				doc := `{"id":"s-` + device + `","device":"` + device + `","state":"ready","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`
				if alive {
					dir := filepath.Join(book.proc, "4242")
					_ = os.MkdirAll(dir, 0o700)
					_ = os.WriteFile(filepath.Join(dir, "cmdline"), []byte("python3\x00/kit/frostline.py\x00_supervise\x00s-"+device+"\x00"), 0o600)
				}
				if !alive {
					doc = `{"id":"s-` + device + `","device":"` + device + `","state":"ended"}`
				}
				if device == "a-launching" { // root's `up` before its supervisor wrote its pid: fresh, no supervisor yet
					doc = `{"id":"s-` + device + `","device":"` + device + `","state":"launching","t_up":1095}`
				}
				docs[device] = json.RawMessage(doc)
			}
			return docs, nil
		},
		Judge: func() service.Judge { return service.Judge{Procfs: book.proc, Now: time.Unix(1100, 0)} },
		Now:   func() time.Time { return time.Unix(1100, 0) },
	}
}

// claimFacts is a team box with the members alice, bob, carol (the admin) and an account that is named a-bob.
type claimFacts struct{}

func (claimFacts) InGroup(user, group string) (bool, error) {
	return user == "carol" && group == authz.AdminGroup, nil
}
func (claimFacts) MemberList() ([]string, error) {
	return []string{"a-bob", "alice", "bob", "carol"}, nil
}
func (claimFacts) UID(account string) (uint32, bool, error) {
	ids := map[string]uint32{"a-bob": 1004, "alice": 1001, "bob": 1002, "carol": 1003}
	id, ok := ids[account]
	return id, ok, nil
}
func (claimFacts) Owner(string) (string, bool, error) { return "", false, nil }

func runClaim(t *testing.T, book *claimBook, p *principal.Principal, device wire.DeviceID, raw string) *claimed {
	t.Helper()
	var out bytes.Buffer
	h := &Claim{Reads: claimReads(book)}
	reply, err := h.Handle(t.Context(), &service.Request{Caller: service.Caller{Principal: *p, Team: true}, Stdout: &out, Output: wire.OutputJSON, Args: claimArgs(t, raw), Device: device})
	return &claimed{err: err, out: out.String(), reply: reply}
}

func (c *claimed) code() wire.Code {
	var wireErr *service.Failure
	if errors.As(c.err, &wireErr) {
		return wireErr.Code
	}
	return ""
}

var (
	aliceP = &principal.Principal{Role: principal.RoleMember, Account: "alice"} //nolint:gochecknoglobals // fixed test principals
	carolP = &principal.Principal{Role: principal.RoleAdmin, Account: "carol"}  //nolint:gochecknoglobals // the operator
)

// An agent claims its own fresh session device: the record an `up` makes, and a repeat leaves it as it is.
func TestAMemberClaimsItsOwnSessionDevice(t *testing.T) {
	book := &claimBook{owners: map[string]string{}}
	for _, device := range []wire.DeviceID{"a-9f48225f", ""} { // the call may name the device, or leave it to the session id
		got := runClaim(t, book, aliceP, device, `{"session":"9f48225f"}`)
		if got.err != nil || got.reply.Err != nil || !strings.Contains(got.out, `"owner":"alice"`) || !strings.Contains(got.out, `"device":"a-9f48225f"`) {
			t.Fatalf("device %q: %v %v %s", device, got.err, got.reply.Err, got.out)
		}
	}
	if book.owners["a-9f48225f"] != "alice" || len(book.owners) != 1 {
		t.Fatalf("records %v", book.owners)
	}
}

// The refusals. Each leaves the records as they were.
func TestAClaimRefusesEveryDeviceButTheCallersOwnFreshOne(t *testing.T) {
	for _, tc := range []struct {
		p      *principal.Principal
		owners map[string]string
		name   string
		device wire.DeviceID
		raw    string
		code   wire.Code
	}{
		{aliceP, nil, "another session's device named on the call", "a-other", `{"session":"mine"}`, wire.CodeDenied},
		{aliceP, nil, "a device that is no session's", "alice", `{"session":"mine"}`, wire.CodeDenied},
		{aliceP, map[string]string{"a-theirs": "bob"}, "another member's session device", "", `{"session":"theirs"}`, wire.CodeDenied},
		{aliceP, map[string]string{"a-theirs": "bob"}, "another member's session device, named", "a-theirs", `{"session":"theirs"}`, wire.CodeDenied},
		{aliceP, map[string]string{"a-ops": "carol"}, "a device the operator owns", "", `{"session":"ops"}`, wire.CodeDenied},
		{carolP, map[string]string{"a-theirs": "bob"}, "the operator, on a member's device", "", `{"session":"theirs"}`, wire.CodeDenied},
		{&principal.Principal{Role: principal.RoleService, Account: "frostline"}, nil, "the service itself", "", `{"session":"mine"}`, wire.CodeDenied},
		{&principal.Principal{Role: principal.RoleRoot}, nil, "root, who has no account to own it", "", `{"session":"mine"}`, wire.CodeDenied},
		{aliceP, nil, "an id that is no session id", "", `{"session":"../x"}`, wire.CodeUsage},
		{aliceP, nil, "an id too long for a device name", "", `{"session":"0123456789abcdef"}`, wire.CodeUsage},
		{aliceP, nil, "no id", "", `{}`, wire.CodeUsage},
	} {
		t.Run(tc.name, func(t *testing.T) {
			owners := map[string]string{}
			for k, v := range tc.owners {
				owners[k] = v
			}
			book := &claimBook{owners: owners}
			got := runClaim(t, book, tc.p, tc.device, tc.raw)
			if got.code() != tc.code || got.reply.Code != 0 {
				t.Fatalf("answered %v (%v), want %s", got.err, got.reply.Code, tc.code)
			}
			if len(book.owners) != len(tc.owners) {
				t.Fatalf("records changed: %v from %v", book.owners, tc.owners)
			}
			for k, v := range tc.owners {
				if book.owners[k] != v {
					t.Fatalf("%s was %s, now %s", k, v, book.owners[k])
				}
			}
		})
	}
}

// A member's agent claims for the member: the service-side CLI made the call for her, and the record is hers, not the service's.
func TestAClaimMadeForAMemberIsTheMembers(t *testing.T) {
	book := &claimBook{owners: map[string]string{}}
	viaService := &principal.Principal{Role: principal.RoleMember, Account: "alice", UID: 990, Delegated: true}
	if got := runClaim(t, book, viaService, "", `{"session":"s1"}`); got.err != nil || book.owners["a-s1"] != "alice" {
		t.Fatalf("%v %v", got.err, book.owners)
	}
}

// A store that cannot answer is a failure, never an answer that the device is free or taken.
func TestAClaimThatTheStoreCannotRecordSaysSo(t *testing.T) {
	book := &claimBook{owners: map[string]string{}, fail: errors.New("disk full")}
	got := runClaim(t, book, aliceP, "", `{"session":"s1"}`)
	if got.code() != wire.CodeDeviceFailure || !strings.Contains(got.err.Error(), "nothing was done") || strings.Contains(got.err.Error(), "disk full") {
		t.Fatalf("%v", got.err)
	}
}

// A box without a users group records no owners: nothing to claim, and nothing is written.
func TestAClaimOnASingleOwnerBoxChangesNothing(t *testing.T) {
	book := &claimBook{owners: map[string]string{}}
	var out bytes.Buffer
	h := &Claim{Reads: claimReads(book)}
	reply, err := h.Handle(t.Context(), &service.Request{Caller: service.Caller{Principal: *carolP}, Stdout: &out, Output: wire.OutputJSON, Args: claimArgs(t, `{"session":"s1"}`)})
	if err != nil || reply.Err != nil || len(book.owners) != 0 || !strings.Contains(out.String(), `"ok":true`) {
		t.Fatalf("%v %v %v %s", err, reply.Err, book.owners, out.String())
	}
}

// What `up` refuses on a device nobody owns, `claim` refuses too (REVIEW of r8): a device that is running was started outside a
// member's account (root or the service), and another member's default device is reserved to them. Neither record is written.
func TestAClaimDoesNotTakeWhatUpRefusesOnAnUnownedDevice(t *testing.T) {
	for _, tc := range []struct {
		p       *principal.Principal
		running map[string]bool
		name    string
		raw     string
		wantOK  bool
	}{
		{aliceP, map[string]bool{"a-s1": true}, "a running device nobody owns", `{"session":"s1"}`, false},
		{aliceP, map[string]bool{"a-s1": false}, "an ended session's device", `{"session":"s1"}`, true},
		{aliceP, map[string]bool{"a-s2": true}, "another device is running", `{"session":"s1"}`, true},
		{aliceP, nil, "another member's default device (an account named a-bob)", `{"session":"bob"}`, false},
		{&principal.Principal{Role: principal.RoleMember, Account: "a-bob"}, nil, "the member's own default device", `{"session":"bob"}`, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			book := &claimBook{owners: map[string]string{}, running: tc.running, proc: t.TempDir()}
			got := runClaim(t, book, tc.p, "", tc.raw)
			if (got.err == nil) != tc.wantOK || (tc.wantOK != (len(book.owners) == 1)) {
				t.Fatalf("answered %v, records %v, want ok=%v", got.err, book.owners, tc.wantOK)
			}
			if !tc.wantOK && got.code() != wire.CodeDenied {
				t.Fatalf("%v", got.err)
			}
		})
	}
	// The owner of a running device is answered as owned, never refused for running: a member's own session is up when it claims.
	book := &claimBook{owners: map[string]string{"a-s1": "alice"}, running: map[string]bool{"a-s1": true}, proc: t.TempDir()}
	if got := runClaim(t, book, aliceP, "", `{"session":"s1"}`); got.err != nil {
		t.Fatalf("%v", got.err)
	}
}
