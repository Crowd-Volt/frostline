package hostfacts

import (
	"os"
	"path/filepath"
	"reflect"
	"testing"
)

func host(t *testing.T) Host {
	t.Helper()
	dir := t.TempDir()
	w := func(name, body string) {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	w("group", "frostline-users:x:500:alice,bob\nfrostline-admin:x:501:carol\nother:x:7:\n")
	w("passwd", "alice:x:1001:1001::/:/bin/sh\nbob:x:1002:1002::/:/bin/sh\ncarol:x:1003:500::/:/bin/sh\ndan:x:1004:1004::/:/bin/sh\n")
	state := filepath.Join(dir, "state")
	for dev, body := range map[string]string{"alice": `{"owner":"alice"}`, "bad": `{"owner":"../x"}`, "big": `{"owner":"` + string(make([]byte, 5000)) + `"}`} {
		if err := os.MkdirAll(filepath.Join(state, "frostline-agent", "devices", dev), 0o700); err != nil {
			t.Fatal(err)
		}
		w(filepath.Join("state", "frostline-agent", "devices", dev, "owner.json"), body)
	}
	if err := os.MkdirAll(filepath.Join(state, "frostline-agent", "devices", "link"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(state, "frostline-agent", "devices", "alice", "owner.json"), filepath.Join(state, "frostline-agent", "devices", "link", "owner.json")); err != nil {
		t.Fatal(err)
	}
	return Host{State: state, GroupFile: filepath.Join(dir, "group"), PasswdFile: filepath.Join(dir, "passwd")}
}

func TestGroupsAndMembers(t *testing.T) {
	h := host(t)
	if got, err := h.MemberList(); err != nil || !reflect.DeepEqual(got, []string{"alice", "bob", "carol"}) {
		t.Fatal(got, err)
	}
	in := func(a, g string) bool {
		ok, err := h.InGroup(a, g)
		if err != nil {
			t.Fatal(err)
		}
		return ok
	}
	if !in("carol", AdminGroup) || in("alice", AdminGroup) || !in("carol", UsersGroup) {
		t.Fatal("membership")
	}
	if uid, ok, err := h.UID("bob"); !ok || uid != 1002 || err != nil {
		t.Fatal(uid, ok, err)
	}
	if _, ok, err := h.UID("eve"); ok || err != nil {
		t.Fatal("eve")
	}
}

func TestOwnerRecords(t *testing.T) {
	h := host(t)
	if o, ok, err := h.Owner("alice"); !ok || o != "alice" || err != nil {
		t.Fatal(o, ok, err)
	}
	if _, ok, err := h.Owner("none"); ok || err != nil {
		t.Fatal("a device without a record is not an error")
	}
	for _, dev := range []string{"bad", "big", "link", "../alice", ""} {
		if o, ok, err := h.Owner(dev); ok || err == nil {
			t.Errorf("%q: owner %q, no error", dev, o)
		}
	}
}

func TestAnUnreadableDatabaseIsAnError(t *testing.T) {
	h := host(t)
	h.GroupFile = filepath.Join(t.TempDir(), "missing")
	if _, err := h.MemberList(); err == nil {
		t.Fatal("no error")
	}
	if _, err := h.InGroup("carol", AdminGroup); err == nil {
		t.Fatal("no error")
	}
}
