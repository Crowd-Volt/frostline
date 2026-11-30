//go:build linux

package main

import (
	"bytes"
	"context"
	"errors"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/local"
	clientlocal "frostline/cli/local"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// actingBox is a team box: alice and bob are members, carol the admin, and the test process is the service account. The members'
// own devices carry their names.
type actingBox struct{}

func (actingBox) Name(uid uint32) (string, error) {
	for name, id := range actingUIDs() {
		if id == uid {
			return name, nil
		}
	}
	return "", errors.New("no such user")
}

func (actingBox) UID(name string) (uint32, error) {
	if id, ok := actingUIDs()[name]; ok {
		return id, nil
	}
	return 0, errors.New("no such user")
}

func (actingBox) GroupIDs(uid uint32) ([]uint32, error) {
	if uid == 41001 || uid == 41002 {
		return []uint32{uid, 45000}, nil
	}
	return []uint32{uid}, nil
}

func actingUIDs() map[string]uint32 {
	return map[string]uint32{"frostline": uint32(os.Getuid()), "alice": 41001, "bob": 41002, "carol": 41003} //nolint:gosec // a uid
}

// actingFacts is the box as authz.Facts: who owns which device, who is the admin, who is a member.
type actingFacts struct{}

func (actingFacts) Owner(device string) (string, bool, error) {
	owner, found := map[string]string{"alice": "alice", "bob": "bob", "carol": "carol"}[device]
	return owner, found, nil
}

func (actingFacts) InGroup(account, group string) (bool, error) {
	return account == "carol" && group == authz.AdminGroup, nil
}

func (actingFacts) MemberList() ([]string, error) { return []string{"alice", "bob", "carol"}, nil }

func (actingFacts) UID(account string) (uint32, bool, error) {
	id, ok := actingUIDs()[account]
	return id, ok, nil
}

// REVIEW-1807 (named by the team box's 4.38.8 smoke, which never reached the core's refusal): the service-side CLI relays a
// member's verb through the installed front, and the core decides it under that member's rules. This runs the real front as the
// service account against the real service, with `down` standing in for any verb that has a device gate. A call made for alice on
// her own device is hers and runs as alice; the same call for alice on bob's device is refused before the verb runs; a kit job
// that names nobody keeps the service's authority; and a front run by anyone else never says whom it is for.
func TestAServiceUserCallNamesTheMemberItServesThroughTheRealFront(t *testing.T) {
	var (
		mu   sync.Mutex
		seen []string
	)
	handler := func(_ context.Context, c *service.Request) (service.Reply, error) {
		mu.Lock()
		defer mu.Unlock()
		seen = append(seen, c.Principal.Account+":"+string(c.Principal.Role)+"@"+string(c.Device))
		return service.Reply{}, nil
	}
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	natives, err := service.NewNatives(service.Native{Name: "down", Handle: handler, Repeat: service.Converges, Gate: service.GrantRequired})
	if err != nil {
		t.Fatal(err)
	}
	admin, users := uint32(41003), uint32(45000)
	srv, err := service.NewServer(&service.Config{
		Facts: actingFacts{},
		Admission: local.NewAdmission(local.StaticPolicy(local.Policy{SvcUID: uint32(os.Getuid()), AdminUID: &admin, UsersGID: &users}), actingBox{}), //nolint:gosec // a uid
		Verbs:    service.NewManifest([]service.Verb{{Name: "down", Impl: service.ImplGo, Guard: service.Guard{DeviceGate: "owner", SharedBox: "member"}}}, nil),
		Decoders: map[string]service.ArgsDecoder{"down": service.SchemaDecoder(&cat, "down")}, Natives: natives,
	})
	if err != nil {
		t.Fatal(err)
	}
	dir, err := os.MkdirTemp("/tmp", "fl-acting-") // a unix socket path must stay short
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	sock := filepath.Join(dir, "core.sock")
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: sock, Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	for _, step := range []error{local.PassSenders(listener), srv.Step(service.EvOpened), srv.Step(service.EvProbed)} {
		if step != nil {
			t.Fatal(step)
		}
	}
	go func() { _ = srv.Serve(listener) }()
	t.Cleanup(func() {
		srv.Stop()
		_ = listener.Close()
	})

	for _, name := range []string{"LANG", "LC_ALL", "LC_CTYPE"} { // the front passes the caller's environment on, and refuses what the box does not keep
		t.Setenv(name, "")
		_ = os.Unsetenv(name)
	}
	front := func(asService bool, env map[string]string, argv ...string) (int, string) {
		ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
		defer cancel()
		var stdout, stderr bytes.Buffer
		app := frontend{legacy: func(string, []string) int { t.Error("unexpected legacy fallback"); return 125 }, stdout: &stdout, stderr: &stderr,
			getenv:    func(key string) string { return env[key] },
			isService: func() bool { return asService }, isTeam: func() bool { return true },
			lookupEnv: func(key string) (string, bool) { v, ok := env[key]; return v, ok }, uid: os.Getuid, client: clientlocal.Client{Socket: sock}}
		return app.run(ctx, argv), stdout.String() + stderr.String()
	}
	reset := func() []string {
		mu.Lock()
		defer mu.Unlock()
		got := seen
		seen = nil
		return got
	}

	for _, tc := range []struct {
		env     map[string]string
		name    string
		device  string
		ran     string // what the verb saw, "" when it never ran
		refusal string // the core's words when it did not
		service bool
	}{
		{map[string]string{"SUDO_USER": "alice"}, "made for alice, on her own device", "alice", "alice:member@alice", "", true},
		{map[string]string{"SUDO_USER": "alice"}, "made for alice, on bob's device", "bob", "", "device bob (it belongs to bob) is not yours", true},
		{map[string]string{"SUDO_USER": "bob"}, "made for bob, on alice's device", "alice", "", "device alice (it belongs to alice) is not yours", true},
		{map[string]string{"SUDO_USER": "carol"}, "made for the admin, on a member's device (no --force)", "bob", "", "device bob (it belongs to bob) is not yours", true},
		{map[string]string{"SUDO_USER": "mallory"}, "made for a name the box does not know", "alice", "", "may not use Frostline on this box", true},
		{map[string]string{}, "a kit job that names nobody keeps the service's authority", "bob", "frostline:service@bob", "", true},
		{map[string]string{"SUDO_USER": "alice"}, "a front that is not the service's names nobody, whatever SUDO_USER says", "bob", "frostline:service@bob", "", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			code, out := front(tc.service, tc.env, "--device", tc.device, "down")
			got := reset()
			switch {
			case tc.ran == "" && (len(got) != 0 || code == 0 || !strings.Contains(out, tc.refusal)):
				t.Fatalf("the verb ran %v (exit %d: %s), want the core's refusal %q before it", got, code, out, tc.refusal)
			case tc.ran != "" && (len(got) != 1 || got[0] != tc.ran || code != 0):
				t.Fatalf("the verb saw %v (exit %d: %s), want %q", got, code, out, tc.ran)
			}
		})
	}
}
