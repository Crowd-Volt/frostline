package serve

import (
	"errors"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func portsFile(t *testing.T, content string, mode os.FileMode) string {
	t.Helper()
	p := filepath.Join(t.TempDir(), "serve-ports")
	if err := os.WriteFile(p, []byte(content), mode); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(p, mode); err != nil {
		t.Fatal(err)
	}
	return p
}

func TestMemberPortReadsTheAdminMap(t *testing.T) {
	me := uint32(os.Getuid()) //nolint:gosec // a uid
	p := portsFile(t, `{"alice":7401,"bob":7402}`, 0o644)
	if got, err := MemberPort(p, me, "bob"); err != nil || got != 7402 {
		t.Fatalf("bob: %d %v", got, err)
	}
	for name, tc := range map[string]struct {
		content string
		account string
		owner   uint32
		mode    os.FileMode
	}{
		"no entry":        {`{"alice":7401}`, "mallory", me, 0o644},
		"below the range": {`{"alice":7400}`, "alice", me, 0o644},
		"above the range": {`{"alice":7500}`, "alice", me, 0o644},
		"a shared port":   {`{"alice":7401,"bob":7401}`, "alice", me, 0o644},
		"group writable":  {`{"alice":7401}`, "alice", me, 0o664},
		"world writable":  {`{"alice":7401}`, "alice", me, 0o666},
		"not root's":      {`{"alice":7401}`, "alice", me + 1, 0o644},
		"not json":        {`alice=7401`, "alice", me, 0o644},
		"a string port":   {`{"alice":"7401"}`, "alice", me, 0o644},
		"a duplicate key": {`{"alice":7401,"alice":7402}`, "alice", me, 0o644},
	} {
		if got, err := MemberPort(portsFile(t, tc.content, tc.mode), tc.owner, tc.account); err == nil || !errors.Is(err, ErrPorts) {
			t.Errorf("%s: %d %v", name, got, err)
		}
	}
	if _, err := MemberPort(filepath.Join(t.TempDir(), "absent"), me, "alice"); !errors.Is(err, ErrPorts) {
		t.Fatalf("a missing file: %v", err)
	}
	link := filepath.Join(t.TempDir(), "link")
	if err := os.Symlink(p, link); err != nil {
		t.Fatal(err)
	}
	if _, err := MemberPort(link, me, "alice"); err == nil {
		t.Fatal("a symlink was followed")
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

func TestReadPortsRefusesANameThatIsNotAnAccount(t *testing.T) {
	for _, name := range []string{"../etc", "a/b", "Alice", "-x", "a b", ""} {
		path := filepath.Join(t.TempDir(), "serve-ports")
		if err := os.WriteFile(path, []byte(`{"`+name+`": 7401}`), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := ReadPorts(path, uint32(os.Getuid())); err == nil || !strings.Contains(err.Error(), "not an account name") { //nolint:gosec // G115: a uid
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
