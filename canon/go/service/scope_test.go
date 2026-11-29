package service

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"os"
	"regexp"
	"slices"
	"testing"

	"frostline/api/local"
	"frostline/api/wire"
	"frostline/domain/model"
	"frostline/schema"
	"frostline/service/authz"
)

// scopeFacts is a team box with the members alice and bob.
type scopeFacts struct{ owners map[string]string }

func (f scopeFacts) Owner(device string) (string, bool, error) {
	owner, found := f.owners[device]
	return owner, found, nil
}
func (scopeFacts) InGroup(string, string) (bool, error) { return false, nil }
func (scopeFacts) MemberList() ([]string, error)        { return []string{"alice", "bob"}, nil }
func (scopeFacts) UID(account string) (uint32, bool, error) {
	return map[string]uint32{"alice": 1001, "bob": 1002}[account], account == "alice" || account == "bob", nil
}

// scopeSessions is the live state: who has what up, and whose run each device's session is.
type scopeSessions struct {
	err     error
	live    map[string][]string
	runs    map[string]string
	started []string // devices with a session record
}

func (s *scopeSessions) OwnLive(_ context.Context, account string) ([]string, error) {
	return s.live[account], s.err
}

func (s *scopeSessions) Started(_ context.Context, device string) (bool, error) {
	return slices.Contains(s.started, device), s.err
}

func (s *scopeSessions) TimeScale(context.Context, string) (model.TimeScale, error) { return 1, s.err }

func (s *scopeSessions) RunOwned(_ context.Context, device, account string) (bool, error) {
	return s.runs[device] == account, s.err
}

// noArgs are the arguments of a call with no subcommand, flag or --force.
type noArgs struct{ Args }

func (noArgs) Sub() string     { return "" }
func (noArgs) Force() bool     { return false }
func (noArgs) Flags() []string { return nil }

func TestScopeGivesAMemberTheSameGrantAndTheDeviceTheyMean(t *testing.T) {
	t.Parallel()
	owners := map[string]string{"alice": "alice", "alice-2": "alice", "bob": "bob"}
	ownRun := map[string]string{"alice": "alice", "alice-2": "alice"}
	for _, tc := range []struct { //nolint:govet // the fields read in the order of the case
		name, verb, device string
		live               []string
		runs               map[string]string
		sessionsErr        error
		codeMode, python   bool // python: the route sends this call to Python whatever the grant
		wantDevice         string
		want               string // allowed, deferred, denied or several
		wantImpl           Impl
	}{
		{name: "code mode on the member's own run", verb: "tap", device: "alice", codeMode: true, runs: ownRun, wantDevice: "alice", want: "allowed", wantImpl: ImplGo},
		{name: "code mode on a run another member owns", verb: "tap", device: "alice", codeMode: true, runs: map[string]string{"alice": "bob"}, wantDevice: "alice", want: "deferred", wantImpl: ImplLegacy},
		{name: "code mode with no session", verb: "tap", device: "alice", codeMode: true, wantDevice: "alice", want: "deferred", wantImpl: ImplLegacy},
		{name: "code mode, records unreadable", verb: "tap", device: "alice", codeMode: true, runs: ownRun, sessionsErr: errors.New("store"), wantDevice: "alice", want: "deferred", wantImpl: ImplLegacy},
		{name: "code mode on another member's device", verb: "tap", device: "bob", codeMode: true, runs: map[string]string{"bob": "alice"}, wantDevice: "bob", want: "denied"},
		{name: "code mode with no device stays refused", verb: "tap", codeMode: true, live: []string{"alice"}, runs: ownRun, want: "denied"},
		{name: "code mode on an unowned free device", verb: "tap", device: "alice-3", codeMode: true, runs: map[string]string{"alice-3": "alice"}, wantDevice: "alice-3", want: "denied"},
		{name: "code mode on an internal verb gains nothing", verb: "_blob", device: "alice", codeMode: true, runs: ownRun, wantDevice: "alice", want: "deferred", wantImpl: ImplGo},
		{name: "a plain call on the own device", verb: "tap", device: "alice-2", wantDevice: "alice-2", want: "allowed", wantImpl: ImplGo},
		{name: "no device, none up: the default device", verb: "tap", wantDevice: "alice", want: "allowed", wantImpl: ImplGo},
		{name: "no device, one up: that one", verb: "tap", live: []string{"alice-2"}, wantDevice: "alice-2", want: "allowed", wantImpl: ImplGo},
		{name: "no device, two up", verb: "tap", live: []string{"alice", "alice-2"}, want: "several"},
		{name: "no device, records unreadable", verb: "tap", sessionsErr: errors.New("store"), want: "deferred", wantImpl: ImplLegacy},
		{name: "a read with no device, records unreadable: refused, not the default device", verb: "look", sessionsErr: errors.New("store"), want: "unread"},
		{name: "a screenshot with no device, records unreadable", verb: "screenshot", sessionsErr: errors.New("store"), want: "unread"},
		{name: "a ui-tree with no device, records unreadable", verb: "ui-tree", sessionsErr: errors.New("store"), want: "unread"},
		{name: "a read naming its device does not need the records", verb: "look", device: "alice", sessionsErr: errors.New("store"), wantDevice: "alice", want: "allowed", wantImpl: ImplGo},
		{name: "no device, but Python serves it: the call goes as it came", verb: "tap", live: []string{"alice-2"}, python: true, want: "deferred", wantImpl: ImplLegacy},
		{name: "no device, the one up is not grantable", verb: "tap", live: []string{"alice-9"}, want: "deferred", wantImpl: ImplLegacy},
		{name: "a late read takes the one live device", verb: "look", live: []string{"alice-2"}, wantDevice: "alice-2", want: "allowed", wantImpl: ImplGo},
		{name: "a verb Python serves is not scoped", verb: "swipe", live: []string{"alice-2"}, want: "deferred", wantImpl: ImplLegacy},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			server := &Server{cfg: Config{Facts: scopeFacts{owners}, Log: slog.New(slog.NewTextHandler(io.Discard, nil)),
				Sessions: &scopeSessions{live: map[string][]string{"alice": tc.live}, runs: tc.runs, err: tc.sessionsErr},
				Routes: map[string]func(Args, bool, map[string]string) (Impl, error){
					"tap": func(_ Args, granted bool, _ map[string]string) (Impl, error) { //nolint:unparam // the route signature
						if !granted || tc.python {
							return ImplLegacy, nil
						}
						return ImplGo, nil
					}}}}
			verb := &Verb{Name: tc.verb, Impl: ImplGo}
			if tc.verb == "swipe" {
				verb.Impl = ImplLegacy
			}
			call := &wire.Call{Verb: wire.VerbName(tc.verb), Device: wire.DeviceID(tc.device), RunOwnerOnly: tc.codeMode}
			grant, deferred, denial, refusal := server.permit(authz.Caller{Account: "alice", Team: true}, verb, call, noArgs{})
			got := "none"
			switch {
			case denial != nil:
				got = "denied"
			case refusal != nil:
				got = "several"
				want := "you have 2 devices up (alice, alice-2) and this call names none: no call lands on a device by guessing"
				if tc.want == "unread" {
					got = "unread"
					want = "could not read which devices you have up, so this " + tc.verb + " names no device by guessing: name the device"
				}
				if refusal.Message != want {
					t.Errorf("refusal %q", refusal.Message)
				}
			case grant.Valid():
				got = "allowed"
			case deferred.Valid():
				got = "deferred"
			}
			if got != tc.want {
				t.Fatalf("verdict %s (denial %v), want %s", got, denial, tc.want)
			}
			if tc.want == "denied" || tc.want == "several" || tc.want == "unread" {
				return
			}
			if string(call.Device) != tc.wantDevice || verb.Impl != tc.wantImpl {
				t.Fatalf("device %q impl %q, want %q %q", call.Device, verb.Impl, tc.wantDevice, tc.wantImpl)
			}
		})
	}
}

// The commit check decides again: a run that changed hands after admission ends the Go call's positive grant.
func TestCommitRefusesACodeModeCallWhoseRunChangedHands(t *testing.T) {
	t.Parallel()
	sessions := &scopeSessions{runs: map[string]string{"alice": "alice"}}
	server := &Server{cfg: Config{Facts: scopeFacts{map[string]string{"alice": "alice"}}, Sessions: sessions,
		Log: slog.New(slog.NewTextHandler(io.Discard, nil))}}
	verb := &Verb{Name: "tap", Impl: ImplGo}
	call := &wire.Call{Verb: "tap", Device: "alice", RunOwnerOnly: true}
	group := uint32(1)
	policy := local.Policy{UsersGID: &group}
	member := local.Principal{Account: "alice", Role: local.RoleMember}
	if err := server.reauthorize(policy, member, verb, call, noArgs{}); err != nil {
		t.Fatalf("own run refused at commit: %v", err)
	}
	sessions.runs = map[string]string{"alice": "bob"}
	if err := server.reauthorize(policy, member, verb, call, noArgs{}); err == nil {
		t.Fatal("a run another member owns passed the commit check")
	}
}

func TestEveryScopedVerbIsOnPythonsLiveDeviceList(t *testing.T) {
	t.Parallel()
	got := []string{}
	for _, verb := range []string{"_blob", "_enroll", "_owner", "_session", "key", "look", "screenshot", "swipe", "tap", "type", "ui-tree", "up"} {
		if actsOnLiveDevice(verb) {
			got = append(got, verb)
		}
	}
	if !slices.Equal(got, []string{"key", "look", "screenshot", "swipe", "tap", "type", "ui-tree"}) {
		t.Fatalf("scoped verbs %v", got)
	}
}

// A verb Go serves that acts on a live device in Python must be scoped here: a flip that forgets this list leaves its Code
// Mode call, and a member's call that names no device, refused with no Python verb left to take them (MEASURED lab 4,
// `type`: "this call needs a check Frostline cannot make yet"). The observation waits gate their reads themselves.
func TestEveryGoVerbThatActsOnALiveDeviceIsScoped(t *testing.T) {
	t.Parallel()
	source, err := os.ReadFile("../../stack/tools/frostline_core.py")
	if err != nil {
		t.Fatal(err)
	}
	listed := regexp.MustCompile(`(?s)ACTS_ON_LIVE_DEVICE = frozenset\(\((.*?)\)\)`).FindSubmatch(source)
	if listed == nil {
		t.Fatal("ACTS_ON_LIVE_DEVICE not found")
	}
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	checked := 0
	for _, name := range regexp.MustCompile(`'([a-z-]+)'`).FindAllStringSubmatch(string(listed[1]), -1) {
		verb, known := catalog.Verbs[name[1]]
		if !known || verb.Impl != string(ImplGo) || slices.Contains([]string{"expect", "find", "wait-for", "wait-stable"}, name[1]) {
			continue
		}
		checked++
		if !actsOnLiveDevice(name[1]) {
			t.Errorf("%s is served by Go and acts on a live device, and is not scoped", name[1])
		}
	}
	if checked < 8 {
		t.Fatalf("only %d verbs checked", checked)
	}
}
