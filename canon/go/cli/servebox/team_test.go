package servebox

import (
	"errors"
	"io/fs"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func portsFile(t *testing.T, content string, mode os.FileMode) string {
	t.Helper()
	p := filepath.Join(t.TempDir(), "team.json")
	if err := os.WriteFile(p, []byte(content), mode); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(p, mode); err != nil {
		t.Fatal(err)
	}
	return p
}

func teamJSON(members string) string {
	return `{"v":1,"box_slots":24,"members":{` + members + `}}`
}

const (
	alice = `"alice":{"uid":1001,"port":7401,"net":0,"slots":6,"admin":true}`
	bob   = `"bob":{"uid":1002,"port":7402,"net":1,"slots":4,"admin":false}`
)

func TestMemberPortReadsTheTeamRecord(t *testing.T) {
	me := uint32(os.Getuid()) //nolint:gosec // a uid
	p := portsFile(t, teamJSON(alice+","+bob), 0o644)
	if got, err := MemberPort(p, me, "bob", 1002); err != nil || got != 7402 {
		t.Fatalf("bob: %d %v", got, err)
	}
	team, err := ReadTeam(p, me)
	if err != nil || team.BoxSlots != 24 || len(team.Members) != 2 || team.Members["alice"] != (TeamMember{UID: 1001, Port: 7401, Slots: 6, Admin: true}) {
		t.Fatalf("team %+v %v", team, err)
	}
	if team, err = ReadTeam(portsFile(t, `{"v":1,"box_slots":0,"members":null}`, 0o644), me); err != nil || len(team.Members) != 0 {
		t.Fatalf("an empty team: %+v %v", team, err)
	}
}

// No team.json is a personal box: port 0 means serve keeps DefaultPort.
func TestAPersonalBoxHasNoPortToLookUp(t *testing.T) {
	if got, err := MemberPort(filepath.Join(t.TempDir(), "absent"), 0, "alice", 1001); err != nil || got != 0 {
		t.Fatalf("a personal box: %d %v", got, err)
	}
	if _, err := ReadTeam(filepath.Join(t.TempDir(), "absent"), 0); !errors.Is(err, fs.ErrNotExist) || errors.Is(err, ErrTeam) {
		t.Fatalf("a missing file is not a damaged record: %v", err)
	}
}

func TestMemberPortRefusesWhatItCannotTrust(t *testing.T) {
	me := uint32(os.Getuid()) //nolint:gosec // a uid
	for name, tc := range map[string]struct {
		content string
		account string
		uid     int
		owner   uint32
		mode    os.FileMode
	}{
		"not on the team":    {teamJSON(alice), "mallory", 1003, me, 0o644},
		"another uid":        {teamJSON(alice), "alice", 1999, me, 0o644},
		"below the range":    {teamJSON(`"alice":{"uid":1001,"port":7400,"slots":1}`), "alice", 1001, me, 0o644},
		"above the range":    {teamJSON(`"alice":{"uid":1001,"port":7500,"slots":1}`), "alice", 1001, me, 0o644},
		"a shared port":      {teamJSON(alice + `,"bob":{"uid":1002,"port":7401,"net":1,"slots":1}`), "alice", 1001, me, 0o644},
		"a shared net":       {teamJSON(alice + `,"bob":{"uid":1002,"port":7402,"net":0,"slots":1}`), "alice", 1001, me, 0o644},
		"net out of range":   {teamJSON(`"alice":{"uid":1001,"port":7401,"net":99,"slots":1}`), "alice", 1001, me, 0o644},
		"negative slots":     {teamJSON(`"alice":{"uid":1001,"port":7401,"slots":-1}`), "alice", 1001, me, 0o644},
		"root's uid":         {teamJSON(`"alice":{"uid":0,"port":7401,"slots":1}`), "alice", 0, me, 0o644},
		"a future version":   {`{"v":2,"box_slots":1,"members":{}}`, "alice", 1001, me, 0o644},
		"no version":         {`{"box_slots":1,"members":{}}`, "alice", 1001, me, 0o644},
		"negative box slots": {`{"v":1,"box_slots":-1,"members":{}}`, "alice", 1001, me, 0o644},
		"group writable":     {teamJSON(alice), "alice", 1001, me, 0o664},
		"world writable":     {teamJSON(alice), "alice", 1001, me, 0o666},
		"not root's":         {teamJSON(alice), "alice", 1001, me + 1, 0o644},
		"not json":           {`alice=7401`, "alice", 1001, me, 0o644},
		"the old port map":   {`{"alice":7401}`, "alice", 1001, me, 0o644},
		"a string port":      {teamJSON(`"alice":{"uid":1001,"port":"7401","slots":1}`), "alice", 1001, me, 0o644},
		"a duplicate key":    {`{"v":1,"v":1,"box_slots":1,"members":{}}`, "alice", 1001, me, 0o644},
		"a duplicate member": {teamJSON(alice + "," + alice), "alice", 1001, me, 0o644},
		"trailing text":      {teamJSON(alice) + " x", "alice", 1001, me, 0o644},
		"larger than 64 KiB": {teamJSON(alice) + strings.Repeat(" ", 65<<10), "alice", 1001, me, 0o644},
	} {
		if got, err := MemberPort(portsFile(t, tc.content, tc.mode), tc.owner, tc.account, tc.uid); err == nil || !errors.Is(err, ErrTeam) {
			t.Errorf("%s: %d %v", name, got, err)
		}
	}
	link := filepath.Join(t.TempDir(), "link")
	if err := os.Symlink(portsFile(t, teamJSON(alice), 0o644), link); err != nil {
		t.Fatal(err)
	}
	if _, err := MemberPort(link, me, "alice", 1001); err == nil || !errors.Is(err, ErrTeam) {
		t.Fatalf("a symlink was followed: %v", err)
	}
}

func TestUnlistedAccountIsToldWhatToAskFor(t *testing.T) {
	me := uint32(os.Getuid()) //nolint:gosec // a uid
	_, err := MemberPort(portsFile(t, teamJSON(alice), 0o644), me, "mallory", 1003)
	if err == nil || !strings.Contains(err.Error(), "sudo frostline team add mallory") {
		t.Fatalf("err %v", err)
	}
}

// On a team box the assigned port is the default and the only one --listen may name; a solo box keeps 7400 and any port.
func TestResolveListenWithAnAssignedPort(t *testing.T) {
	lo := func() (map[string][]netip.Addr, error) { return map[string][]netip.Addr{}, nil }
	if l, err := ResolveListen(ListenInput{Interfaces: lo, Port: 7403}); err != nil || l.Addr.String() != "127.0.0.1:7403" {
		t.Fatalf("default: %v %v", l, err)
	}
	if l, err := ResolveListen(ListenInput{Interfaces: lo, Port: 7403, Spec: "127.0.0.1"}); err != nil || l.Addr.Port() != 7403 {
		t.Fatalf("an address alone: %v %v", l, err)
	}
	if _, err := ResolveListen(ListenInput{Interfaces: lo, Port: 7403, Spec: "127.0.0.1:7404"}); !errors.Is(err, ErrListen) {
		t.Fatalf("another member's port: %v", err)
	}
	if _, err := ResolveListen(ListenInput{Interfaces: lo, Port: 7403, Spec: "127.0.0.1:7403"}); err != nil {
		t.Fatalf("the assigned port: %v", err)
	}
	if l, err := ResolveListen(ListenInput{Interfaces: lo, Spec: "127.0.0.1:7411"}); err != nil || l.Addr.Port() != 7411 {
		t.Fatalf("a solo box names its port: %v %v", l, err)
	}
	if l, err := ResolveListen(ListenInput{Interfaces: lo}); err != nil || l.Addr.Port() != DefaultPort {
		t.Fatalf("a solo default: %v %v", l, err)
	}
}

func TestReadTeamRefusesANameThatIsNotAnAccount(t *testing.T) {
	for _, name := range []string{"../etc", "a/b", "Alice", "-x", "a b", ""} {
		path := filepath.Join(t.TempDir(), "team.json")
		if err := os.WriteFile(path, []byte(teamJSON(`"`+name+`":{"uid":1001,"port":7401,"slots":1}`)), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := ReadTeam(path, uint32(os.Getuid())); err == nil || !strings.Contains(err.Error(), "not an account name") { //nolint:gosec // G115: a uid
			t.Errorf("%q: err = %v", name, err)
		}
	}
}

func TestReadListenHoldsTheFileToTheAdmin(t *testing.T) {
	me := uint32(os.Getuid()) //nolint:gosec // a uid
	if spec, err := ReadListen(portsFile(t, " 192.0.2.4\n", 0o644), me); err != nil || spec != "192.0.2.4" {
		t.Fatalf("%q %v", spec, err)
	}
	if spec, err := ReadListen(filepath.Join(t.TempDir(), "absent"), me); err != nil || spec != "" {
		t.Fatalf("no file: %q %v", spec, err)
	}
	for name, tc := range map[string]struct {
		content string
		owner   uint32
		mode    os.FileMode
	}{
		"group writable": {"192.0.2.4", me, 0o664},
		"not root's":     {"192.0.2.4", me + 1, 0o644},
		"empty":          {"", me, 0o644},
		"two lines":      {"192.0.2.4\n192.0.2.5\n", me, 0o644},
		"a zone":         {"fe80::1%eth0", me, 0o644},
		"unspecified":    {"::", me, 0o644},
		"too large":      {strings.Repeat(" ", 200) + "192.0.2.4", me, 0o644},
	} {
		if spec, err := ReadListen(portsFile(t, tc.content, tc.mode), tc.owner); !errors.Is(err, ErrListenFile) {
			t.Errorf("%s: %q %v", name, spec, err)
		}
	}
	link := filepath.Join(t.TempDir(), "link")
	if err := os.Symlink(portsFile(t, "192.0.2.4", 0o644), link); err != nil {
		t.Fatal(err)
	}
	if _, err := ReadListen(link, me); !errors.Is(err, ErrListenFile) {
		t.Fatalf("a symlink: %v", err)
	}
}

// doctor's answer for an account's serve: on a team box the admin's serve-listen address on the member's own port; a personal
// box (the tailnet or loopback), an account the box does not list and a refused address say nothing.
func TestServeWarningIsForTheAddressTheUnitListensOn(t *testing.T) {
	me := uint32(os.Getuid()) //nolint:gosec // a uid
	team := portsFile(t, teamJSON(alice+","+bob), 0o644)
	listenFile := func(addr string) string {
		p := filepath.Join(t.TempDir(), "serve-listen")
		if err := os.WriteFile(p, []byte(addr), 0o644); err != nil { //nolint:gosec // an admin file is world-readable
			t.Fatal(err)
		}
		return p
	}
	names := func(uid int) (string, error) { return map[int]string{1001: "alice", 1002: "bob"}[uid], nil }
	none := ifaces(nil)
	for name, c := range map[string]struct {
		want  string
		admin Admin
		uid   int
	}{
		"a team box's private address":     {"keep port 7402 closed", Admin{Account: names, TeamFile: team, ListenFile: listenFile("10.1.2.3"), Owner: me}, 1002},
		"a team box on loopback":           {"", Admin{Account: names, TeamFile: team, ListenFile: listenFile("127.0.0.1"), Owner: me}, 1002},
		"a team box with no serve-listen":  {"", Admin{Account: names, TeamFile: team, ListenFile: filepath.Join(t.TempDir(), "absent"), Owner: me}, 1001},
		"an account the box does not list": {"", Admin{Account: func(int) (string, error) { return "carol", nil }, TeamFile: team, ListenFile: listenFile("10.1.2.3"), Owner: me}, 1003},
		"a refused public address":         {"", Admin{Account: names, TeamFile: team, ListenFile: listenFile("203.0.113.9"), Owner: me}, 1001},
		"a personal box":                   {"", Admin{Account: names, TeamFile: filepath.Join(t.TempDir(), "absent"), ListenFile: listenFile("10.1.2.3"), Owner: me}, 1001},
	} {
		got := c.admin.ServeWarning(c.uid, none)
		if (c.want == "") != (got == "") || !strings.Contains(got, c.want) {
			t.Errorf("%s: %q, want %q", name, got, c.want)
		}
	}
}
