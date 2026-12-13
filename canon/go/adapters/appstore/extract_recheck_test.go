//go:build linux

package appstore

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/domain/domaintest"
	"frostline/ports"
)

// The second review of #1783 (REVIEW-1783b): more escape shapes, folders an archive makes without naming them, the zip's names
// and sizes, and the registry folder's mode on a fresh box.

func TestMoreEscapeShapesAreRefusedOrHarmless(t *testing.T) {
	domaintest.NoneStarted(t)
	app := []entry{{name: "Demo.app/Info.plist", body: plistXML}, {name: "Demo.app/Demo", body: "binary", mode: 0o755}}
	link := func(name, to string) entry { return entry{name: name, typeflag: tar.TypeSymlink, link: to} }
	const out = "../../../apps/bob/Victim.app"
	with := func(more ...entry) []entry { return append(append([]entry{}, app...), more...) }
	cases := map[string]struct {
		entries  []entry
		accepted bool // harmless: nothing it makes leaves staging
	}{
		"link inside work leaving the app":  {entries: with(entry{name: "x", typeflag: tar.TypeDir, mode: 0o755}, link("Demo.app/l", "../x"))},
		"link via dot chain":                {entries: with(link("Demo.app/a", "."), link("Demo.app/b", "a/a/a/../../../../"))},
		"case variant link then file":       {entries: with(link("ESC", out), entry{name: "esc/Victim", body: "evil"})},
		"trailing slash link name":          {entries: with(link("esc/", out), entry{name: "esc/Victim", body: "evil"})},
		"dot slash link then file":          {entries: with(link("./esc", out), entry{name: "esc/Victim", body: "evil"})},
		"double slash name":                 {entries: with(link("esc", out), entry{name: "esc//Victim", body: "evil"})},
		"dotted name under link":            {entries: with(link("esc", out), entry{name: "./esc/./Victim", body: "evil"})},
		"skip-named file under link":        {entries: with(link("esc", out), entry{name: "esc/._Victim", body: "evil"})},
		"skip-named link":                   {entries: with(link("._esc", out), entry{name: "._esc/Victim", body: "evil"}), accepted: true},
		"hard link to a symlink":            {entries: with(link("esc", out+"/Victim"), entry{name: "h", typeflag: tar.TypeLink, link: "esc"})},
		"hard link then write into it":      {entries: with(entry{name: "f", body: "x"}, entry{name: "h", typeflag: tar.TypeLink, link: "f"}, entry{name: "h", body: "evil"})},
		"long component":                    {entries: with(entry{name: strings.Repeat("a", 300) + "/x", body: "x"})},
		"link target with backslash":        {entries: with(link("esc", "..\\..\\x"))},
		"link to parent of root via folder": {entries: with(entry{name: "d", typeflag: tar.TypeDir, mode: 0o755}, link("d/up", "../.."))},
		"file then dir then link same name": {entries: with(entry{name: "z", body: "x"}, entry{name: "z", typeflag: tar.TypeDir}, link("z", out))},
		"setuid file":                       {entries: with(entry{name: "Demo.app/s", body: "x", mode: 0o4777}), accepted: true},
	}
	for name, c := range cases {
		raw := tarBytes(t, c.entries)
		for shown, body := range map[string][]byte{"p.tar": raw, "p.tgz": gzipped(t, raw)} {
			t.Run(name+" "+shown, func(t *testing.T) {
				s, victim := bobState(t)
				before := outsideStaging(stateTree(t, s.State))
				st, err := s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, body)), Shown: shown})
				if got := victimBytes(t, victim); got != victimBody {
					t.Fatalf("victim written: %q", got)
				}
				if after := outsideStaging(stateTree(t, s.State)); strings.Join(before, "\n") != strings.Join(after, "\n") {
					t.Fatalf("state changed outside staging:\n%q\n%q", before, after)
				}
				if c.accepted != (err == nil) {
					t.Fatalf("accepted = %v, err = %v", c.accepted, err)
				}
				if st == nil {
					return
				}
				defer func() { _ = st.Close() }()
				_ = filepath.WalkDir(s.State, func(p string, _ fs.DirEntry, _ error) error {
					if info, e := os.Lstat(p); e == nil && info.Mode()&(os.ModeSetuid|os.ModeSetgid) != 0 {
						t.Errorf("setuid survived: %s", p)
					}
					return nil
				})
			})
		}
	}
}

func outsideStaging(tree []string) []string {
	var out []string
	for _, l := range tree {
		if !strings.HasPrefix(l, "tmp/add-") {
			out = append(out, l)
		}
	}
	return out
}

// folderCount is every folder below root.
func folderCount(t *testing.T, root string) int {
	t.Helper()
	n := 0
	if err := filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err == nil && d.IsDir() && p != root {
			n++
		}
		return err
	}); err != nil {
		t.Fatal(err)
	}
	return n
}

// deepNames is count names of depth parts (the last a file), each in a folder chain of its own: entry i makes depth-2 folders
// that no other entry made (Demo.app is common).
func deepNames(count, depth int) []string {
	chain := strings.TrimSuffix(strings.Repeat("d/", depth-3), "/")
	names := make([]string, count)
	for i := range names {
		names[i] = fmt.Sprintf("Demo.app/%d/%s/f", i, chain)
	}
	return names
}

func zipOfNames(t *testing.T, names []string) []byte {
	t.Helper()
	var b bytes.Buffer
	zw := zip.NewWriter(&b)
	zipFile(t, zw, "Demo.app/Info.plist", plistXML)
	for _, name := range names {
		if _, err := zw.CreateHeader(&zip.FileHeader{Name: name, Method: zip.Store}); err != nil {
			t.Fatal(err)
		}
	}
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}
	return b.Bytes()
}

func tarOfNames(t *testing.T, names []string) []byte {
	t.Helper()
	entries := []entry{{name: "Demo.app/Info.plist", body: plistXML}}
	for _, name := range names {
		entries = append(entries, entry{name: name})
	}
	return tarBytes(t, entries)
}

// The folders an archive makes without listing them are charged: every one is a block and an inode.
func TestTheFoldersAnArchiveMakesAreCharged(t *testing.T) {
	names := deepNames(120, 40) // 38 folders each, none shared, and Demo.app: 4,561 folders, 120 files
	for shown, raw := range map[string][]byte{"deep.zip": zipOfNames(t, names), "deep.tar": tarOfNames(t, names)} {
		t.Run(shown, func(t *testing.T) {
			work := t.TempDir()
			l := &ledger{cap: 1 << 40}
			if _, err := unpackFile(fileOf(t, raw), int64(len(raw)), work, &room{grow: l.grow, shown: shown}); err != nil && !strings.Contains(err.Error(), "No .app") {
				t.Fatal(err)
			}
			made := folderCount(t, work)
			if made < 4561 || int64(made) > l.asked/entryBlock {
				t.Fatalf("made %d folders, the budget was asked for %d bytes (%d blocks)", made, l.asked, l.asked/entryBlock)
			}
		})
	}
}

// A folder a name needs is charged once, and a folder listed twice costs nothing the second time.
func TestAFolderIsChargedOnce(t *testing.T) {
	entries := []entry{
		{name: "Demo.app/Info.plist", body: plistXML}, {name: "Demo.app/a/b/c/f", body: "x"}, {name: "Demo.app/a/b/c/g", body: "x"},
		{name: "Demo.app/a/b", typeflag: tar.TypeDir}, {name: "Demo.app/a/b/", typeflag: tar.TypeDir}, {name: "Demo.app/a/b/c/", typeflag: tar.TypeDir},
	}
	l := &ledger{cap: 1 << 40}
	raw := tarBytes(t, entries)
	if _, err := unpackFile(fileOf(t, raw), int64(len(raw)), t.TempDir(), &room{grow: l.grow, shown: "once.tar"}); err != nil {
		t.Fatal(err)
	}
	// Demo.app, a, b, c: four folders, and three files, each a block. The grant runs ahead of the count by a quarter and a step.
	const want = (4 + 3) * entryBlock
	if l.asked < want || l.asked > want+want/4+roomStep+entryBlock {
		t.Fatalf("asked for %d bytes, the archive takes %d", l.asked, want)
	}
}

// The review's 14 MB zip of 49,999 entries that make 2.35 million folders is refused early, before one folder exists.
func TestAZipOfMillionsOfFoldersIsRefusedEarly(t *testing.T) {
	domaintest.NoneStarted(t)
	raw := zipOfNames(t, deepNames(49999, 48))
	if len(raw) > 15<<20 {
		t.Fatalf("the zip is %d bytes: it should be small", len(raw))
	}
	for name, test := range map[string]struct {
		what string
		cap  int64
	}{
		"short of room": {cap: 64 << 20, what: "unpacks to more than this box has room for"},
		"all the room":  {cap: 1 << 40, what: "has more entries than an app may"},
	} {
		t.Run(name, func(t *testing.T) {
			work := t.TempDir()
			l := &ledger{cap: test.cap}
			_, err := unpackFile(fileOf(t, raw), int64(len(raw)), work, &room{grow: l.grow, shown: "folders.zip"})
			if e := refusal(t, err); e.Class != "usage" || !strings.Contains(e.What, test.what) {
				t.Fatalf("got %+v", e)
			}
			if made := folderCount(t, work); made != 0 {
				t.Fatalf("a refused zip made %d folders", made)
			}
			if l.asked > 400<<20 {
				t.Fatalf("the budget was asked for %d bytes", l.asked)
			}
		})
	}
}

// A zip's names are held to a tar's: duplicates, names that differ only in case, a file with children, names no app uses, a
// path deeper than the depth limit.
func TestAZipsNamesAreHeldToATarsRules(t *testing.T) {
	cases := map[string][]string{
		"duplicate file":         {"Demo.app/f", "Demo.app/f"},
		"duplicate by dot parts": {"Demo.app/f", "Demo.app/./f"},
		"case collision":         {"Demo.app/File", "Demo.app/file"},
		"file with children":     {"Demo.app/f", "Demo.app/f/g"},
		"children then a file":   {"Demo.app/f/g", "Demo.app/f"},
		"file then folder":       {"Demo.app/f", "Demo.app/f/"},
		"backslash":              {"Demo.app\\evil"},
		"control character":      {"Demo.app/a\x01b"},
		"long component":         {"Demo.app/" + strings.Repeat("a", 300)},
		"too deep":               {"Demo.app/" + strings.Repeat("d/", 48) + "f"},
	}
	for name, names := range cases {
		t.Run(name, func(t *testing.T) {
			raw := zipOfNames(t, names)
			work := t.TempDir()
			_, err := unpackFile(fileOf(t, raw), int64(len(raw)), work, &room{grow: (&ledger{cap: 1 << 40}).grow, shown: "names.zip"})
			if e := refusal(t, err); e.Class != "usage" {
				t.Fatalf("got %+v", e)
			}
			if made := folderCount(t, work); made != 0 {
				t.Fatalf("a refused zip made %d folders", made)
			}
		})
	}
	t.Run("a folder listed twice", func(t *testing.T) {
		raw := zipOfNames(t, []string{"Demo.app/r/", "Demo.app/r/", "Demo.app/r/f"})
		if _, err := unpackFile(fileOf(t, raw), int64(len(raw)), t.TempDir(), &room{grow: (&ledger{cap: 1 << 40}).grow, shown: "twice.zip"}); err != nil {
			t.Fatal(err)
		}
	})
}

// The review's N4: a size with the top bit set under a name that is skipped lowered the running total. Every entry's declared
// size counts, skipped or not, and one over the limit is refused alone.
func TestAZipsDeclaredSizesAllCount(t *testing.T) {
	big := func(name string, size uint64) zip.FileHeader {
		return zip.FileHeader{Name: name, Method: zip.Store, CompressedSize64: 0, UncompressedSize64: size}
	}
	cases := map[string][]zip.FileHeader{
		"top bit set under a skipped name": {big("__MACOSX/x", 1<<64-6<<30), big("Demo.app/Big", 5<<30)},
		"top bit set alone":                {big("__MACOSX/x", 1<<64-1)},
		"skipped names add up":             {big("__MACOSX/x", 3<<30), big("Demo.app/._y", 3<<30)},
		"skipped and written add up":       {big("__MACOSX/x", 3<<30), big("Demo.app/Big", 2<<30)},
		"one over the limit":               {big("Demo.app/Big", 4<<30+1)},
	}
	for name, headers := range cases {
		t.Run(name, func(t *testing.T) {
			var b bytes.Buffer
			zw := zip.NewWriter(&b)
			zipFile(t, zw, "Demo.app/Info.plist", plistXML)
			for _, h := range headers {
				if _, err := zw.CreateRaw(&h); err != nil {
					t.Fatal(err)
				}
			}
			if err := zw.Close(); err != nil {
				t.Fatal(err)
			}
			l := &ledger{cap: 1 << 40}
			_, err := unpackFile(fileOf(t, b.Bytes()), int64(b.Len()), t.TempDir(), &room{grow: l.grow, shown: "sizes.zip"})
			if e := refusal(t, err); !strings.Contains(e.What, "exceeds the expanded byte limit") {
				t.Fatalf("got %+v", e)
			}
			if l.asked != 0 {
				t.Fatalf("the budget was asked for %d bytes of an archive that is over the limit", l.asked)
			}
		})
	}
	t.Run("a skipped entry within the limit is not written or charged", func(t *testing.T) {
		var b bytes.Buffer
		zw := zip.NewWriter(&b)
		zipFile(t, zw, "Demo.app/Info.plist", plistXML)
		zipFile(t, zw, "__MACOSX/x", "meta")
		_ = zw.Close()
		work := t.TempDir()
		if _, err := unpackFile(fileOf(t, b.Bytes()), int64(b.Len()), work, &room{grow: (&ledger{cap: 1 << 40}).grow, shown: "ok.zip"}); err != nil {
			t.Fatal(err)
		}
		if _, err := os.Stat(filepath.Join(work, "__MACOSX")); err == nil {
			t.Fatal("a skipped entry was written")
		}
	})
}

// The review's N5: a tar that lists a folder twice (as `tar -r` and some tools write) is accepted, as Python's tarfile does.
// A repeated file, or a name that is a file in one entry and a folder in another, is still refused.
func TestATarThatListsAFolderTwiceIsAccepted(t *testing.T) {
	app := []entry{{name: "Demo.app/Info.plist", body: plistXML}, {name: "Demo.app/Demo", body: "binary", mode: 0o755}}
	dirs := func(more ...entry) []entry { return append(append([]entry{}, app...), more...) }
	dir := func(name string) entry { return entry{name: name, typeflag: tar.TypeDir, mode: 0o755} }
	for name, c := range map[string]struct {
		entries []entry
		ok      bool
	}{
		"a folder twice":                {dirs(dir("Demo.app/r"), dir("Demo.app/r/")), true},
		"a folder twice, files between": {dirs(dir("Demo.app/r"), entry{name: "Demo.app/r/f", body: "x"}, dir("Demo.app/r/")), true},
		"a folder named by its child":   {dirs(entry{name: "Demo.app/r/f", body: "x"}, dir("Demo.app/r")), true},
		"a file twice":                  {dirs(entry{name: "Demo.app/f", body: "x"}, entry{name: "Demo.app/f", body: "y"}), false},
		"a file then a folder":          {dirs(entry{name: "Demo.app/f", body: "x"}, dir("Demo.app/f")), false},
		"a folder then a file":          {dirs(dir("Demo.app/f"), entry{name: "Demo.app/f", body: "x"}), false},
		"a folder then a link":          {dirs(dir("Demo.app/f"), entry{name: "Demo.app/f", typeflag: tar.TypeSymlink, link: "Demo"}), false},
	} {
		t.Run(name, func(t *testing.T) {
			raw := tarBytes(t, c.entries)
			_, err := unpackFile(fileOf(t, raw), int64(len(raw)), t.TempDir(), &room{shown: "p.tar"})
			if c.ok != (err == nil) {
				t.Fatalf("accepted = %v, err = %v", c.ok, err)
			}
		})
	}
}

// The review's N1: on a fresh box the first add makes the registry folder 0700 at once, shared or a member's.
func TestAFreshBoxRegistryFolderIsMadePrivate(t *testing.T) {
	for _, plan := range []*ports.AppPlan{{Shared: true, AddedBy: "alice"}, {Owner: "alice"}} {
		s := testStore(t)
		st, err := stage(t, s, tarOf(t, goodApp()), "Demo.app")
		if err != nil {
			t.Fatal(err)
		}
		if _, err = s.Install(st, plan); err != nil {
			t.Fatal(err)
		}
		_ = st.Close()
		if info, statErr := os.Stat(filepath.Join(s.State, "apps")); statErr != nil || info.Mode().Perm() != 0o700 {
			t.Fatalf("shared=%v: the registry folder is %v %v", plan.Shared, info, statErr)
		}
	}
}
