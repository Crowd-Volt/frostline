package lifecycle

import (
	"strings"
	"testing"
)

func link(s string) *string { return &s }

// The digests are what frostline_human._digest and source_sig printed for the same rows, so a record an older kit wrote
// still matches the copy it describes.
func TestTreeDigestsMatchPython(t *testing.T) {
	rows := []TreeRow{
		{Path: "Info.plist", Size: 120, MtimeNS: 1700000000123456789, Mode: 420},
		{Path: "Frameworks"},
		{Path: "Frameworks/Lib.dylib", Size: 5, MtimeNS: 1700000000000000001, Mode: 493},
		{Path: "lnk", Size: 4, MtimeNS: 1, Link: link("Info.plist")},
		{Path: "é/ü \"q\" \\ \t.txt", Size: 1, MtimeNS: 2, Mode: 384},
		{Path: "emoji😀", Size: 1, MtimeNS: 2, Mode: 384},
		{Path: "del\x7fchar", Size: 1, MtimeNS: 2, Mode: 384},
	}
	if got, want := TreeDigest(rows), "23a3ce56be04e23c2fe647c672081611"; got != want {
		t.Errorf("TreeDigest = %s, want %s", got, want)
	}
	if got, want := SourceTreeSig("My App.app", rows), "tree:2af114db42a2ebf134516841a4cbc4b0"; got != want {
		t.Errorf("SourceTreeSig = %s, want %s", got, want)
	}
	if got, want := TreeDigest([]TreeRow{{Path: "bad\xffname", Size: 1, MtimeNS: 2, Mode: 384}}), "f29cca62e5f52390f148dea77680cbf6"; got != want {
		t.Errorf("a name that is not UTF-8: %s, want %s", got, want)
	}
}

func TestAppNameError(t *testing.T) {
	long := strings.Repeat("x", 201)
	for name, want := range map[string]string{
		"Demo":                   "",
		"alice/Demo":             "",
		".hidden":                "app alias must be nonempty and cannot start with a dot or contain a NUL",
		"":                       "app alias must be nonempty and cannot start with a dot or contain a NUL",
		"a/b/c":                  "--name takes an app alias or MEMBER/ALIAS",
		long:                     "app alias allows at most 200 characters (got 201)",
		strings.Repeat("é", 150): "app alias allows at most 232 filename bytes (got 300)",
		"bad name/Demo":          "member name must match [A-Za-z0-9_][A-Za-z0-9._-]{0,63}",
		"a\x00b":                 "app alias must be nonempty and cannot start with a dot or contain a NUL",
		"-":                      "app alias cannot start with - (it would read as a flag)",
		"--force":                "app alias cannot start with - (it would read as a flag)",
		"alice/-x":               "app alias cannot start with - (it would read as a flag)",
		"x\ny":                   "app alias cannot hold a control character (a newline, a tab)",
		"a\tb":                   "app alias cannot hold a control character (a newline, a tab)",
		"a\u0085b":               "app alias cannot hold a control character (a newline, a tab)",
		"a b":                    "",
		"-x/Demo":                "member name must match [A-Za-z0-9_][A-Za-z0-9._-]{0,63}",
	} {
		if got := AppNameError(name); got != want {
			t.Errorf("AppNameError(%q) = %q, want %q", name, got, want)
		}
	}
}

func TestNamespacedApp(t *testing.T) {
	for _, c := range []struct { //nolint:govet // a test table
		name, user string
		shared     bool
		want       string
	}{{"Demo", "alice", false, "alice/Demo"}, {"Demo", "alice", true, "Demo"}, {"bob/Demo", "alice", false, "bob/Demo"}, {"Demo", "", false, "Demo"}} {
		if got := NamespacedApp(c.name, c.user, c.shared); got != c.want {
			t.Errorf("NamespacedApp(%q, %q, %v) = %q, want %q", c.name, c.user, c.shared, got, c.want)
		}
	}
}

func TestArchiveEntryError(t *testing.T) {
	for _, c := range []struct { //nolint:govet // a test table
		name    string
		entries int
		size    int64
		want    string
	}{
		{"App.app/Info.plist", 1, 1, ""},
		{"/etc/passwd", 1, 1, "The archive has an unsafe path: /etc/passwd"},
		{"a/../b", 1, 1, "The archive has an unsafe path: a/../b"},
		{strings.Repeat("a/", 49) + "b", 1, 1, "The archive has an unsafe path: " + strings.Repeat("a/", 49) + "b"},
		{"a", AppArchiveEntries + 1, 1, "The app exceeds the archive entry limit (50000)"},
		{"a", 1, AppArchiveBytes + 1, "The app exceeds the expanded byte limit (4294967296 bytes)"},
	} {
		if got := ArchiveEntryError(c.name, c.entries, c.size); got != c.want {
			t.Errorf("ArchiveEntryError(%q, %d, %d) = %q, want %q", c.name, c.entries, c.size, got, c.want)
		}
	}
}
