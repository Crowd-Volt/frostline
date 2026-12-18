package devicehub

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestABoxIsSharedWhenItIsATeamBoxOrMorePeopleLogIn(t *testing.T) {
	dir := t.TempDir()
	record, team := filepath.Join(dir, "userns.json"), filepath.Join(dir, "team.json")
	passwd := filepath.Join(dir, "passwd")
	write := func(name, body string) {
		t.Helper()
		if err := os.WriteFile(name, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	one := "root:x:0:0:root:/root:/bin/bash\n" +
		"daemon:x:1:1::/usr/sbin:/usr/sbin/nologin\n" +
		"me:x:1001:1001::/home/me:/bin/bash\n" +
		"svc:x:1002:1002::/var/lib/svc:/usr/sbin/nologin\n" +
		"off:x:1003:1003::/home/off:/bin/false\n" +
		"nobody:x:65534:65534::/nonexistent:/bin/sh\n" +
		"broken line\n"
	write(passwd, one)
	if why := SharedBox(passwd, record, team); why != "" {
		t.Fatalf("one person's box: %q", why)
	}
	write(passwd, one+"you:x:1004:1004::/home/you:/usr/bin/zsh\n")
	if why := SharedBox(passwd, record, team); !strings.Contains(why, "2 accounts") {
		t.Fatalf("two people: %q", why)
	}
	write(passwd, one)
	write(team, "{}")
	if why := SharedBox(passwd, record, team); why != "this is a team box" {
		t.Fatalf("a team box: %q", why)
	}
	if err := os.Remove(team); err != nil {
		t.Fatal(err)
	}
	if why := SharedBox(filepath.Join(dir, "missing"), record, team); why == "" {
		t.Fatal("unreadable accounts were taken as one person's box")
	}
}
