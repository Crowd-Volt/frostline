package kithome

import (
	"os"
	"path/filepath"
	"testing"
)

func TestTheFrontsOwnPathWins(t *testing.T) {
	file := filepath.Join(t.TempDir(), "home")
	if err := os.WriteFile(file, []byte("/srv/kits/frostline\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := Dir("/k/x"+frontSuffix, file); got != "/k/x" {
		t.Fatalf("kit = %q, want /k/x", got)
	}
}

func TestTheRecordedPrefixIsFollowedWhenAbsoluteAndClean(t *testing.T) {
	file := filepath.Join(t.TempDir(), "home")
	for _, tc := range []struct{ content, want string }{
		{"/srv/kits/frostline\n", "/srv/kits/frostline"},
		{"relative/kit\n", defaultPrefix},
		{"/srv/../x\n", defaultPrefix},
	} {
		if err := os.WriteFile(file, []byte(tc.content), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := Dir("/usr/bin/frostline", file); got != tc.want {
			t.Fatalf("%q: kit = %q, want %q", tc.content, got, tc.want)
		}
	}
	if got := Dir("/usr/bin/frostline", filepath.Join(t.TempDir(), "absent")); got != defaultPrefix {
		t.Fatalf("no record: kit = %q", got)
	}
}
