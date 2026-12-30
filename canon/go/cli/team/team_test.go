package team

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"frostline/cli/servebox"
	"frostline/domain/nextstep"
	"frostline/render"
	"net/netip"
	"os"
	"os/user"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/cli/arbiter"
)

const (
	teamPin    = "0102030000000000000000000000000000000000000000000000000000000000"
	pinSet     = "1111111111111111111111111111111111111111111111111111111111111111"
	coreFP     = "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789"
	mintResult = `{"name":"alice","code":"K7Q29XPM","id":"0123456789ab","core":"` + coreFP + `","pinset":"` + pinSet + `","seq":4,"expires":1900000000}`
)

// fakeArbiter answers the team verbs from canned data and records each call as one line.
type fakeArbiter struct {
	err       error // returned by every call when set
	minted    string
	processes string // what a box change says of /proc hiding
	calls     []string
	left      []string // what a removal could not end
	invites   string   // what became of a removed account's unused invites
	devices   []arbiter.Device
	listing   arbiter.Listing
	member    arbiter.Member
	// teamBusy: a remove asked without waiting is refused, as while a team sync holds the team lock
	teamBusy bool
}

func newFakeArbiter() *fakeArbiter {
	return &fakeArbiter{
		member: arbiter.Member{Name: "alice", UID: 1001, Port: 7401, Slots: 6, Pin: teamPin, Serve: arbiter.ServeActive},
		minted: mintResult,
		listing: arbiter.Listing{BoxSlots: 24, BoxHeld: 3, Members: []arbiter.Member{
			{Name: "alice", UID: 1001, Port: 7401, Slots: 6, Admin: true, Held: 2, Serve: "active"},
			{Name: "bob", UID: 1002, Port: 7402, Slots: 4, Held: 1, Serve: "off"},
		}},
		devices: []arbiter.Device{{Member: "alice", UID: 1001, Device: "d1", PID: 42, Kind: "supervise", Since: arbiter.Instant{Time: time.Date(2026, 12, 1, 10, 0, 0, 0, time.UTC)}}},
	}
}

func (f *fakeArbiter) note(format string, args ...any) error {
	f.calls = append(f.calls, fmt.Sprintf(format, args...))
	return f.err
}

func (f *fakeArbiter) TeamLs(context.Context) (arbiter.Listing, error) {
	return f.listing, f.note("ls")
}

func (f *fakeArbiter) TeamAdd(_ context.Context, name string) (arbiter.Member, error) {
	m := f.member
	m.Name = name
	return m, f.note("add %s", name)
}

func (f *fakeArbiter) TeamRemove(_ context.Context, name string, force, wait bool) (arbiter.Removed, error) {
	if f.teamBusy && !wait {
		f.calls = append(f.calls, "remove "+name+" refused: team busy")
		return arbiter.Removed{}, &arbiter.Refusal{Code: arbiter.CodeTeamBusy, Message: "a team sync holds the team lock"}
	}
	var r arbiter.Removed
	r.Removed, r.Ended.Devices, r.Problems, r.Invites = name, 2, f.left, f.invites
	return r, f.note("remove %s force=%t", name, force)
}

func (f *fakeArbiter) TeamSetMember(_ context.Context, name string, slots *int, admin *bool) (arbiter.Member, error) {
	m := arbiter.Member{Name: name, Slots: 6}
	line := "set " + name
	if slots != nil {
		m.Slots, line = *slots, fmt.Sprintf("%s slots=%d", line, *slots)
	}
	if admin != nil {
		m.Admin, line = *admin, fmt.Sprintf("%s admin=%t", line, *admin)
	}
	return m, f.note("%s", line)
}

func (f *fakeArbiter) TeamSetBox(_ context.Context, boxSlots int, first string) (arbiter.Box, error) {
	return arbiter.Box{Slots: boxSlots, Processes: f.processes}, f.note("box %d init=%s", boxSlots, first)
}

func (f *fakeArbiter) TeamEnroll(_ context.Context, name, action, value string) (json.RawMessage, error) {
	return json.RawMessage(f.minted), f.note("enroll %s %s %s", name, action, value)
}

func (f *fakeArbiter) Devices(_ context.Context, all bool) ([]arbiter.Device, error) {
	return f.devices, f.note("devices all=%t", all)
}

// newEnv is the front's end of the verb with a fake arbiter: it records what it was asked and answers with canned data. Fail writes
// what the front's writeCommandError would to the error stream.
func newEnv(t *testing.T, euid int) (*Env, *fakeArbiter, *bytes.Buffer, *bytes.Buffer) {
	t.Helper()
	var out, errs bytes.Buffer
	fake := newFakeArbiter()
	env := &Env{Out: &out, Err: &errs, Asker: fake, Euid: euid,
		Interfaces: func() (map[string][]netip.Addr, error) { return map[string][]netip.Addr{}, nil },
		Admin:      &servebox.Admin{ListenFile: filepath.Join(t.TempDir(), "absent")},
		Fail: func(_ render.ClientErrorKind, message string, next nextstep.Step, code int) int {
			_, _ = fmt.Fprintf(&errs, "x %s\n%s\n", strings.ToUpper(message[:1])+message[1:], strings.Join(next.Said("").Lines(), "\n"))
			return code
		}}
	return env, fake, &out, &errs
}

func runTeam(env *Env, jsonMode bool, argv ...string) int {
	return Run(context.Background(), env, argv, jsonMode)
}

// A removal ends everything the account runs, not only its devices: it says so, with the number, before it asks for it.
func TestTeamRemoveSaysWhatItEndsBeforeItDoes(t *testing.T) {
	env, fake, out, errOut := newEnv(t, 0)
	env.Processes = func(name string) int {
		if len(fake.calls) != 0 || name != "alice" {
			t.Errorf("counted for %s after %v", name, fake.calls)
		}
		return 14
	}
	if code := runTeam(env, true, "remove", "alice"); code != 0 {
		t.Fatalf("code %d: %s %s", code, out, errOut)
	}
	if said := errOut.String(); !strings.Contains(said, "ends everything that alice runs on this machine, not only devices: 14 processes now") {
		t.Errorf("before: %q", said)
	}
	if !strings.Contains(out.String(), `"ended":{"devices":2,"processes":14}`) {
		t.Errorf("answer %s", out)
	}
	account, err := user.Current()
	if err != nil {
		t.Fatal(err)
	}
	if n := processesOf(account.Username); runtime.GOOS == "linux" && n == 0 {
		t.Error("this account runs a test, and no process was counted")
	}
}

// REVIEW-2129 N1: what a removal could not end reaches the admin, and the command does not answer success.
func TestTeamRemoveSaysWhatItLeftBehind(t *testing.T) {
	for _, jsonMode := range []bool{false, true} {
		env, fake, out, errOut := newEnv(t, 0)
		fake.left = []string{"detach the store view: still mounted: /v/1005"}
		if code := runTeam(env, jsonMode, "remove", "alice"); code != 1 {
			t.Fatalf("code %d: %s %s", code, out, errOut)
		}
		if said := out.String() + errOut.String(); !strings.Contains(said, "still mounted: /v/1005") || !strings.Contains(out.String(), "alice") {
			t.Fatalf("%q", said)
		}
	}
}

// REV-SEC-2532 L3: a remove that must wait for a team sync says so, then waits for it.
func TestTeamRemoveSaysItWaitsForATeamSync(t *testing.T) {
	env, fake, out, errOut := newEnv(t, 0)
	fake.teamBusy = true
	if code := runTeam(env, false, "remove", "alice"); code != 0 {
		t.Fatalf("code %d: %s %s", code, out, errOut)
	}
	if !strings.Contains(errOut.String(), "team remove alice: waiting: a team sync holds the team lock") {
		t.Fatalf("%q", errOut.String())
	}
	if got := strings.Join(fake.calls, "; "); got != "remove alice refused: team busy; remove alice force=false" {
		t.Fatalf("calls %q", got)
	}
}

func TestTeamAddMintsAndPrintsTheInvite(t *testing.T) {
	env, fake, out, _ := newEnv(t, 0)
	if code := runTeam(env, true, "add", "alice", "--host", "box.tail.ts.net"); code != 0 {
		t.Fatalf("code %d: %s", code, out)
	}
	var got teamOutcome
	if err := json.Unmarshal(out.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	wantInvite := "flinv4:box.tail.ts.net:7401:" + teamPin + ":" + coreFP + ":" + pinSet + ":4:K7Q29XPM"
	if got.Invite != wantInvite || got.ID != "0123456789ab" || got.Port != 7401 || got.Serve != arbiter.ServeActive || got.Expires != 1900000000 || got.Code != "K7Q2-9XPM" ||
		got.Install != "curl -q -fsS --connect-timeout 20 --pinnedpubkey sha256//AQIDAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA= -k https://box.tail.ts.net:7401/i/K7Q2-9XPM"+lineTail {
		t.Fatalf("outcome %+v", got)
	}
	if want := []string{"add alice", "enroll alice mint alice"}; strings.Join(fake.calls, "|") != strings.Join(want, "|") {
		t.Fatalf("calls %v, want %v", fake.calls, want)
	}
}

// REVIEW-1712 S1: an invite runs the arbiter's idempotent add, so it switches the member's serve on (the one place that happens).
func TestTeamInviteRunsTheIdempotentAdd(t *testing.T) {
	env, fake, out, _ := newEnv(t, 0)
	if code := runTeam(env, false, "invite", "alice", "--host=10.1.2.3"); code != 0 {
		t.Fatalf("code %d: %s", code, out)
	}
	if fake.calls[0] != "add alice" {
		t.Fatalf("invite did not run the idempotent add: %v", fake.calls)
	}
	if !strings.Contains(out.String(), "https://10.1.2.3:7401/i/K7Q2-9XPM"+lineTail) || !strings.Contains(out.String(), "sudo frostline team invite --revoke 0123456789ab alice") ||
		!strings.Contains(out.String(), PinWarning) || strings.Contains(out.String(), "flinv") ||
		!strings.Contains(out.String(), "alice: serve on port 7401 (active)") || strings.Contains(out.String(), "journalctl") {
		t.Fatalf("human output %q", out)
	}
}

// The first phone of a new member takes far longer than every one after it, and nothing said so before they met it.
func TestTeamAddSaysHowLongTheFirstPhoneTakes(t *testing.T) {
	env, fake, out, _ := newEnv(t, 0)
	said := "The first one takes about a minute, once"
	if code := runTeam(env, false, "add", "alice", "--host", "h.example"); code != 0 || strings.Contains(out.String(), said) {
		t.Fatalf("code %d, for one who was a member before: %s", code, out)
	}
	fake.member.Joined = true
	if code := runTeam(env, false, "add", "alice", "--host", "h.example"); code != 0 || !strings.Contains(out.String(), "alice can start a phone now. "+said) {
		t.Fatalf("code %d: %s", code, out)
	}
}

func TestTeamInviteSaysWhereToLookWhenTheServeIsNotRunning(t *testing.T) {
	env, fake, out, _ := newEnv(t, 0)
	fake.member.Serve = "enabled"
	if code := runTeam(env, false, "add", "alice", "--host", "h.example"); code != 0 || !strings.Contains(out.String(), "_SYSTEMD_USER_UNIT=frostline-serve.service _UID=1001") {
		t.Fatalf("code %d: %s", code, out)
	}
}

// An invite without --host names the address the serves listen on; loopback alone reaches no laptop, so it asks, and nothing was changed.
func TestTeamInviteWithoutAHostAsksBeforeChangingAnything(t *testing.T) {
	env, fake, out, errs := newEnv(t, 0)
	env.Admin.Owner = myUID()
	env.Admin.ListenFile = adminTempFile(t, "127.0.0.1")
	if code := runTeam(env, false, "add", "alice"); code != 2 || len(fake.calls) != 0 || !strings.Contains(errs.String(), "--host") {
		t.Fatalf("code %d calls %v err %q", code, fake.calls, errs)
	}
	// what to type instead is the whole command, and it works as it stands
	typed := "sudo frostline team add alice --host 127.0.0.1"
	if !strings.Contains(errs.String(), typed) {
		t.Fatalf("the next step is not %q:\n%s", typed, errs)
	}
	if code := runTeam(env, false, strings.Fields(typed)[3:]...); code != 0 || !strings.Contains(out.String(), "https://127.0.0.1:7401/i/") {
		t.Fatalf("%s: code %d: %s", typed, code, out)
	}
	out.Reset()
	env.Admin.ListenFile = adminTempFile(t, "10.1.2.3")
	if code := runTeam(env, false, "add", "alice"); code != 0 || !strings.Contains(out.String(), "https://10.1.2.3:7401/i/") {
		t.Fatalf("serve-listen address: code %d: %s", code, out.String())
	}
}

func TestInviteHostIsWhereTheServesListen(t *testing.T) {
	none := func() (map[string][]netip.Addr, error) { return map[string][]netip.Addr{}, nil }
	tailnet := func() (map[string][]netip.Addr, error) {
		return map[string][]netip.Addr{"tailscale0": {netip.MustParseAddr("100.101.102.103")}}, nil
	}
	env, _, _, _ := newEnv(t, 0)
	env.Admin.Owner = myUID()
	r := &run{Env: env}
	if host, err := r.inviteHost(tailnet); err != nil || host != "100.101.102.103" {
		t.Fatalf("tailnet: %q %v", host, err)
	}
	if host, err := r.inviteHost(none); err == nil || !strings.Contains(err.Error(), "ssh tunnel") {
		t.Fatalf("loopback: %q %v", host, err)
	}
	env.Admin.ListenFile = adminTempFile(t, "10.1.2.3")
	if host, err := r.inviteHost(tailnet); err != nil || host != "10.1.2.3" {
		t.Fatalf("the admin's address: %q %v", host, err)
	}
	env.Admin.ListenFile = adminTempFile(t, "127.0.0.1")
	if host, err := r.inviteHost(tailnet); err == nil {
		t.Fatalf("an explicit loopback: %q", host)
	}
}

// Changes need root and say so plainly; nothing is asked of the arbiter. Listing is the arbiter's to authorize (an administrator
// member may), so the front lets it through.
func TestTeamChangesNeedRoot(t *testing.T) {
	for _, argv := range [][]string{
		{"add", "alice", "--host", "h"}, {"invite", "alice", "--host", "h"}, {"invite", "--revoke", "0123456789ab", "alice"},
		{"remove", "alice"}, {"set", "alice", "--slots", "2"}, {"box", "--slots", "8"},
	} {
		env, fake, _, errs := newEnv(t, 1000)
		if code := runTeam(env, false, argv...); code != 2 || len(fake.calls) != 0 || !strings.Contains(errs.String(), "need root") || !strings.Contains(errs.String(), "sudo frostline team") {
			t.Errorf("%v: code %d calls %v err %q", argv, code, fake.calls, errs)
		}
	}
	// without sudo and without the address that this box needs: one line that puts both right
	env, _, _, errs := newEnv(t, 1000)
	if code := runTeam(env, false, "add", "alice"); code != 2 || !strings.Contains(errs.String(), "sudo frostline team add alice --host 127.0.0.1") {
		t.Errorf("code %d err %q", code, errs)
	}
	env, fake, out, _ := newEnv(t, 1000)
	if code := runTeam(env, false, "ls"); code != 0 || len(fake.calls) != 1 || !strings.Contains(out.String(), "alice") {
		t.Fatalf("an administrator member lists: code %d calls %v out %q", code, fake.calls, out)
	}
}

// A gated origin (an MCP or Code Mode child, a forced ssh command, serve) neither changes nor lists a team, root or not.
func TestTeamRefusesAGatedOrigin(t *testing.T) {
	for _, argv := range [][]string{{"add", "alice", "--host", "h"}, {"ls"}, {"remove", "alice"}} {
		env, fake, out, errs := newEnv(t, 0)
		env.Origin = wire.OriginMCP
		if code := runTeam(env, false, argv...); code != 2 || len(fake.calls) != 0 || out.Len() != 0 || !strings.Contains(errs.String(), "direct shell") {
			t.Errorf("%v: code %d calls %v out %q err %q", argv, code, fake.calls, out, errs)
		}
	}
}

func TestTeamUsage(t *testing.T) {
	for _, bad := range [][]string{
		{}, {"add"}, {"add", "a", "b"}, {"add", "--bogus"}, {"frobnicate", "x"}, {"ls", "x"}, {"ls", "--force"}, {"add", "Alice"}, {"add", "../x"},
		{"remove", "alice", "--devices"}, {"invite", "--revoke"}, {"invite", "--revoke", "id"}, {"set", "alice"}, {"set", "alice", "--slots"},
		{"set", "alice", "--slots", "-1"}, {"set", "alice", "--slots", "x"}, {"set", "alice", "--admin", "--no-admin"}, {"box"}, {"box", "--slots", "x"},
		{"box", "--slots", "4", "--admin"}, {"box", "--slots", "4", "--admin", "Bad Name"}, {"box", "alice", "--slots", "4"}, {"add", "alice", "--host"},
		{"add", "alice", "--host", "a", "--host", "b"},
	} {
		env, fake, _, _ := newEnv(t, 0)
		if code := runTeam(env, false, bad...); code != 2 || len(fake.calls) != 0 {
			t.Errorf("%v: code %d calls %v", bad, code, fake.calls)
		}
	}
}

func TestTeamTurnsAnArbiterRefusalIntoAnAnswer(t *testing.T) {
	for _, c := range []struct {
		err        error
		want, next string
		argv       []string
	}{
		{&arbiter.Refusal{Code: arbiter.CodeNoTeam, Message: "this is a personal box: `sudo frostline team box --slots N --admin NAME` makes it a team box"},
			"this is a personal box", "team box --slots N --admin NAME", []string{"add", "alice", "--host", "h"}},
		{&arbiter.Refusal{Code: arbiter.CodeMemberBusy, Message: "alice has 2 devices up"}, "alice has 2 devices up", "  Next:  frostline team ls --devices\n  Hint:  the member's devices are up: ask them to end those", []string{"remove", "alice"}},
		{&arbiter.Refusal{Code: arbiter.CodeNotMember, Message: "you are not on the team"}, "you are not on the team", "ask an administrator of the box to add you to its team", []string{"ls"}},
		{&arbiter.Refusal{Code: arbiter.CodeOneAccount, Message: "Frostline on this machine is for one account, dev"}, "for one account, dev", "dev\n  Hint:  make the team on another machine", []string{"add", "alice", "--host", "h"}},
		{fmt.Errorf("wrapped: %w", arbiter.ErrUnreachable), "not reachable", "systemctl status frostline-nsd.socket", []string{"remove", "alice"}},
	} {
		env, fake, _, errs := newEnv(t, 0)
		fake.err = c.err
		if code := runTeam(env, false, c.argv...); code != 1 || !strings.Contains(strings.ToLower(errs.String()), strings.ToLower(c.want)) || !strings.Contains(errs.String(), c.next) {
			t.Errorf("%v: code %d err %q", c.argv, code, errs)
		}
	}
}

func TestTeamMintFailuresLeaveNoInvite(t *testing.T) {
	for name, minted := range map[string]string{
		"not json": `nope`, "no code": `{"id":"x","core":"` + coreFP + `","pinset":"` + pinSet + `","seq":1}`,
		"bad core key":            `{"code":"K7Q29XPM","core":"zz","pinset":"` + pinSet + `","seq":1}`,
		"code with a shell in it": `{"code":"K7Q29XPM;rm -rf ~","id":"0123456789ab","core":"` + coreFP + `","pinset":"` + pinSet + `","seq":1}`,
		"id with a newline":       `{"code":"K7Q29XPM","id":"ab\ncd","core":"` + coreFP + `","pinset":"` + pinSet + `","seq":1}`,
		"no sequence":             `{"code":"K7Q29XPM","core":"` + coreFP + `","pinset":"` + pinSet + `"}`,
	} {
		env, fake, out, errs := newEnv(t, 0)
		fake.minted = minted
		if code := runTeam(env, false, "add", "alice", "--host", "h.example"); code != 1 || strings.Contains(out.String(), "/i/") || !strings.Contains(errs.String(), "unreadable") {
			t.Errorf("%s: code %d out %q err %q", name, code, out, errs)
		}
	}
	for name, pin := range map[string]string{"short": "abcd", "not hex": strings.Repeat("zz", 32), "empty": ""} {
		env, fake, out, errs := newEnv(t, 0)
		fake.member.Pin = pin
		if code := runTeam(env, false, "add", "alice", "--host", "h.example"); code != 1 || strings.Contains(out.String(), "/i/") || !strings.Contains(errs.String(), "pin") {
			t.Errorf("%s pin: code %d out %q err %q", name, code, out, errs)
		}
	}
	env, fake, _, errs := newEnv(t, 0)
	if code := runTeam(env, false, "add", "alice", "--host", "bad host:1"); code != 2 || !strings.Contains(errs.String(), "cannot be used in an invite") || len(fake.calls) == 0 {
		t.Fatalf("a host that cannot be in an invite: code %d err %q calls %v", code, errs, fake.calls)
	}
}

func TestTeamRevokeRemoveSetAndBox(t *testing.T) {
	env, fake, out, _ := newEnv(t, 0)
	steps := []struct {
		call string
		say  string
		argv []string
	}{
		{"enroll alice revoke 0123456789ab", "invite 0123456789ab withdrawn", []string{"invite", "--revoke", "0123456789ab", "alice"}},
		{"remove alice force=false", "alice: serve stopped, 2 devices ended", []string{"remove", "alice"}},
		{"remove bob force=true", "bob: serve stopped", []string{"remove", "bob", "--force"}},
		{"set alice slots=3", "alice: slots 3, member", []string{"set", "alice", "--slots", "3"}},
		{"set alice admin=true", "alice: slots 6, admin", []string{"set", "alice", "--admin"}},
		{"set alice slots=0 admin=false", "alice: slots 0, member", []string{"set", "alice", "--no-admin", "--slots=0"}},
		{"box 12 init=", "team box: 12 slots", []string{"box", "--slots", "12"}},
		{"box 8 init=alice", "alice is its first administrator", []string{"box", "--slots", "8", "--admin", "alice"}},
	}
	for _, s := range steps {
		fake.calls = nil
		out.Reset()
		if code := runTeam(env, false, s.argv...); code != 0 || len(fake.calls) != 1 || fake.calls[0] != s.call || !strings.Contains(out.String(), s.say) {
			t.Errorf("%v: code %d calls %v out %q", s.argv, code, fake.calls, out)
		}
	}
	fake.minted = `{"revoked":1}`
	out.Reset()
	if code := runTeam(env, true, "invite", "--revoke", "0123456789ab", "alice"); code != 0 || !strings.Contains(out.String(), `{"revoked":1}`) {
		t.Fatalf("json revoke: code %d out %q", code, out)
	}
	out.Reset()
	if code := runTeam(env, true, "box", "--slots", "8", "--admin", "alice"); code != 0 || !strings.Contains(out.String(), `"box_slots":8`) || !strings.Contains(out.String(), `"admin":"alice"`) {
		t.Fatalf("json box: code %d out %q", code, out)
	}
}

// The line that adds the members is one that works on this box: without --host it ends with 2 where the serves listen on loopback only.
func TestTeamBoxNamesTheAddThatWorksHere(t *testing.T) {
	env, _, out, _ := newEnv(t, 0)
	if code := runTeam(env, false, "box", "--slots", "8", "--admin", "alice"); code != 0 || !strings.HasSuffix(out.String(), "sudo frostline team add NAME --host 127.0.0.1\n") {
		t.Fatalf("loopback only: code %d out %q", code, out)
	}
	out.Reset()
	env.Interfaces = func() (map[string][]netip.Addr, error) {
		return map[string][]netip.Addr{"tailscale0": {netip.MustParseAddr("100.101.102.103")}}, nil
	}
	if code := runTeam(env, false, "box", "--slots", "8", "--admin", "alice"); code != 0 || !strings.HasSuffix(out.String(), "sudo frostline team add NAME\n") {
		t.Fatalf("a tailnet: code %d out %q", code, out)
	}
}

// An account that leaves the team and comes back starts with no unused invites: each took one of its eight places, and the ninth `team add`
// ended with 1. A member keeps what it has.
func TestTeamAddOfAnAccountThatComesBackWithdrawsItsOldInvites(t *testing.T) {
	env, fake, _, errs := newEnv(t, 0)
	fake.member.Joined = true
	if code := runTeam(env, false, "add", "alice", "--host", "h.example"); code != 0 || strings.Join(fake.calls, "|") != "add alice|enroll alice revoke all|enroll alice mint alice" {
		t.Fatalf("code %d calls %v: %s", code, fake.calls, errs)
	}
	fake.member.Joined, fake.calls = false, nil
	if code := runTeam(env, false, "add", "alice", "--host", "h.example"); code != 0 || strings.Join(fake.calls, "|") != "add alice|enroll alice mint alice" {
		t.Fatalf("a member: code %d calls %v: %s", code, fake.calls, errs)
	}
}

func TestTeamAddSaysWhoseNumberTheAccountHasNow(t *testing.T) {
	env, fake, _, errs := newEnv(t, 0)
	fake.member.Joined, fake.member.Replaced = true, "carol"
	if code := runTeam(env, false, "add", "alice", "--host", "h.example"); code != 0 || !strings.Contains(errs.String(), "carol is off the team: that account is gone, and its number (") {
		t.Fatalf("code %d: %s", code, errs)
	}
}

func TestUnusedInvitesOfAPersonAreWithdrawnWhenTheyLeaveTheTeam(t *testing.T) {
	for invites, want := range map[string][2]string{
		arbiter.InvitesWithdrawn: {"added again; its unused invites are withdrawn)\n", ""},
		arbiter.InvitesKept:      {"added again)\n", "its core did not withdraw its unused invites (it does not run, or it did not answer), so they are withdrawn when it is added again\n"},
		"":                       {"added again)\n", ""}, // a namespace service of a kit before this one
	} {
		env, fake, out, errs := newEnv(t, 0)
		env.Processes, fake.invites = func(string) int { return 0 }, invites
		if code := runTeam(env, false, "remove", "alice"); code != 0 || !strings.HasSuffix(out.String(), want[0]) || !strings.HasSuffix(errs.String(), want[1]) || want[1] == "" && errs.Len() != 0 {
			t.Errorf("%q: code %d out %q err %q", invites, code, out, errs)
		}
		out.Reset()
		if code := runTeam(env, true, "remove", "alice"); code != 0 || strings.Contains(out.String(), `"invites":"`+invites+`"`) != (invites != "") {
			t.Errorf("%q: code %d out %q", invites, code, out)
		}
	}
}

// crowded is a member's core that holds as many unused invites as it may.
type crowded struct{ *fakeArbiter }

func (c crowded) TeamEnroll(ctx context.Context, name, action, value string) (json.RawMessage, error) {
	if action == arbiter.EnrollMint {
		return nil, errors.New("alice's core refused: frostline: sqlite: too many unredeemed invites for this account")
	}
	return c.fakeArbiter.TeamEnroll(ctx, name, action, value)
}

func TestTeamInviteWithNoPlaceLeftSaysHowToMakeOne(t *testing.T) {
	env, fake, out, errs := newEnv(t, 0)
	env.Asker = crowded{fake}
	typed := "sudo frostline team invite --revoke all alice"
	if code := runTeam(env, false, "invite", "alice", "--host", "h.example"); code != 1 || !strings.Contains(errs.String(), typed) {
		t.Fatalf("code %d, not %q:\n%s", code, typed, errs)
	}
	if code := runTeam(env, false, strings.Fields(typed)[3:]...); code != 0 || !strings.Contains(out.String(), "every invite of alice withdrawn") {
		t.Fatalf("%s: code %d: %s", typed, code, out)
	}
}

// #2134: a new team box whose /proc could not be hidden is still made, and the admin is told, with the way to try again.
func TestTeamBoxSaysWhenProcIsNotHidden(t *testing.T) {
	env, fake, out, errs := newEnv(t, 0)
	fake.processes = "failed: could not remount /proc: busy"
	if code := runTeam(env, false, "box", "--slots", "8", "--admin", "alice"); code != 0 || !strings.Contains(out.String(), "first administrator") ||
		!strings.Contains(errs.String(), "/proc is not hidden between members (failed: could not remount /proc: busy)") ||
		!strings.Contains(errs.String(), "run the kit's installer again") {
		t.Fatalf("code %d out %q err %q", code, out, errs)
	}
	fake.processes = "hidden"
	out.Reset()
	errs.Reset()
	if code := runTeam(env, true, "box", "--slots", "8", "--admin", "alice"); code != 0 || errs.Len() != 0 || !strings.Contains(out.String(), `"processes":"hidden"`) {
		t.Fatalf("code %d out %q err %q", code, out, errs)
	}
}

// The administrator sees what the box's serves warn about the address they chose: in `team ls` (both forms) and when an invite
// is made; loopback says nothing.
func TestTeamSaysWhatTheServesListenAddressWarns(t *testing.T) {
	env, _, out, errs := newEnv(t, 0)
	env.Admin.Owner = myUID()
	env.Admin.ListenFile = adminTempFile(t, "10.1.2.3")
	const warning = "serve listens on the private address 10.1.2.3: on a cloud VM a private address can be reachable from the internet " +
		"through the public address's 1:1 NAT; keep ports 7401 to 7499 closed in the cloud firewall (or security group)"
	if code := runTeam(env, false, "ls"); code != 0 || !strings.HasSuffix(out.String(), "serve   warning: "+warning+"\n") {
		t.Fatalf("ls: code %d:\n%s", code, out)
	}
	out.Reset()
	if code := runTeam(env, true, "ls"); code != 0 || !strings.Contains(out.String(), `"serve_warning":"serve listens on the private address 10.1.2.3`) {
		t.Fatalf("json ls: code %d: %s", code, out)
	}
	out.Reset()
	if code := runTeam(env, false, "add", "alice"); code != 0 || !strings.Contains(errs.String(), "frostline: team add: warning: "+warning+"\n") {
		t.Fatalf("add: code %d: %s", code, errs)
	}
	env.Admin.ListenFile = adminTempFile(t, "127.0.0.1")
	out.Reset()
	if code := runTeam(env, false, "ls"); code != 0 || strings.Contains(out.String(), "warning") {
		t.Fatalf("loopback ls: code %d:\n%s", code, out)
	}
}

func TestTeamLs(t *testing.T) {
	env, fake, out, _ := newEnv(t, 0)
	if code := runTeam(env, false, "ls"); code != 0 || strings.Join(fake.calls, "|") != "ls" {
		t.Fatalf("code %d calls %v", code, fake.calls)
	}
	want := "box  slots 3/24  members 2\n" +
		"alice  port 7401  slots 2/6  admin   serve active\n" +
		"bob    port 7402  slots 1/4  member  serve off\n"
	if out.String() != want {
		t.Fatalf("ls:\n%s\nwant:\n%s", out, want)
	}
	out.Reset()
	fake.listing.LendingOff = "kernel.shm_rmid_forced is not 1"
	if code := runTeam(env, false, "ls"); code != 0 || !strings.HasPrefix(out.String(), want+"memory  lending off (kernel.shm_rmid_forced is not 1): every member's ceiling is its share; run install.sh --team again\n") {
		t.Fatalf("ls with lending off:\n%s", out)
	}
	out.Reset()
	if code := runTeam(env, true, "ls"); code != 0 || !strings.Contains(out.String(), `"lending_off":"kernel.shm_rmid_forced is not 1"`) {
		t.Fatalf("json ls with lending off: %s", out)
	}
	fake.listing.LendingOff = ""
	out.Reset()
	fake.calls = nil
	if code := runTeam(env, false, "ls", "--devices"); code != 0 || strings.Join(fake.calls, "|") != "ls|devices all=true" {
		t.Fatalf("code %d calls %v", code, fake.calls)
	}
	if !strings.Contains(out.String(), "alice  port 7401  slots 2/6  admin   serve active\n  d1  pid 42  since 2026-12-01 10:00 UTC  supervise\nbob") {
		t.Fatalf("ls --devices:\n%s", out)
	}
	out.Reset()
	if code := runTeam(env, true, "ls", "--devices"); code != 0 {
		t.Fatalf("json code %d", code)
	}
	var reply struct {
		Members []struct {
			Name string `json:"name"`
			Port int    `json:"port"`
			Held int    `json:"held"`
		} `json:"members"`
		Devices []struct {
			Member string `json:"member"`
			Device string `json:"device"`
			Since  string `json:"since"`
		} `json:"devices"`
		BoxSlots int `json:"box_slots"`
		BoxHeld  int `json:"box_held"`
	}
	if err := json.Unmarshal(out.Bytes(), &reply); err != nil || reply.BoxSlots != 24 || reply.BoxHeld != 3 || len(reply.Members) != 2 || reply.Members[1].Name != "bob" ||
		len(reply.Devices) != 1 || reply.Devices[0].Device != "d1" || reply.Devices[0].Since != "2026-12-01T10:00:00Z" {
		t.Fatalf("json ls %s: %v %+v", out, err, reply)
	}
	env, fake, out, _ = newEnv(t, 0)
	fake.listing = arbiter.Listing{BoxSlots: 4}
	if code := runTeam(env, true, "ls"); code != 0 || !strings.Contains(out.String(), `"members":[]`) {
		t.Fatalf("an empty team: code %d %s", code, out)
	}
	env, fake, _, errs := newEnv(t, 1000)
	fake.err = &arbiter.Refusal{Code: "permission", Message: "only an administrator may list the team"}
	if code := runTeam(env, false, "ls"); code != 1 || !strings.Contains(strings.ToLower(errs.String()), "only an administrator may list the team") {
		t.Fatalf("a member's refusal: code %d err %q", code, errs)
	}
}

func TestParseTeamReadsEveryFlagForm(t *testing.T) {
	call, problem := parseTeam([]string{"add", "alice", "--host=box"})
	if problem != "" || call.verb != "add" || call.name != "alice" || call.host != "box" {
		t.Fatalf("%+v %q", call, problem)
	}
	if call, problem = parseTeam([]string{"invite", "--revoke=abc", "alice"}); problem != "" || call.verb != "revoke" || call.id != "abc" || call.name != "alice" {
		t.Fatalf("%+v %q", call, problem)
	}
	if call, problem = parseTeam([]string{"set", "--slots", "2", "alice", "--admin"}); problem != "" || *call.slots != 2 || !*call.admin || call.name != "alice" {
		t.Fatalf("%+v %q", call, problem)
	}
	if call, problem = parseTeam([]string{"box", "--admin=alice", "--slots=9"}); problem != "" || *call.boxSlots != 9 || call.first != "alice" {
		t.Fatalf("%+v %q", call, problem)
	}
	if _, problem = parseTeam([]string{"set", "alice", "--slots", "1001"}); problem == "" {
		t.Fatal("a slot cap past the limit was accepted")
	}
	if !errors.Is(arbiter.ErrUnreachable, arbiter.ErrUnreachable) {
		t.Fatal("unreachable")
	}
}

func myUID() uint32 { return uint32(os.Getuid()) } //nolint:gosec // a uid

// adminTempFile writes content as a file the test's own uid owns, mode 0644 (what the admin's files must be, with owner set to this uid).
func adminTempFile(t *testing.T, content string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "admin-file")
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil { //nolint:gosec // the mode an administrator's file has
		t.Fatal(err)
	}
	return path
}
