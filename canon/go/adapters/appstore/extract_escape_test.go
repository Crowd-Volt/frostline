//go:build linux

package appstore

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"compress/bzip2"
	"compress/gzip"
	"encoding/base64"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"testing"

	"frostline/domain/domaintest"
	"frostline/ports"
)

// The review of #1783 (B1): a tar of a member's own that holds a link and then a file under it was written through the link,
// to wherever the service user could write, while it was unpacked. Every test here builds a state with another member's
// app in it, adds an archive that tries to reach it, and asks that the add is refused and that nothing outside the
// staging folder was touched.

const victimBody = "bob's binary"

// bobState is a state holding bob's app Victim.app.
func bobState(t *testing.T) (Store, string) {
	t.Helper()
	s := testStore(t)
	victim := filepath.Join(s.State, "apps", "bob", "Victim.app")
	for _, dir := range []string{victim, filepath.Join(s.State, "tmp")} {
		if err := os.MkdirAll(dir, 0o755); err != nil { //nolint:gosec // a fixture
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(victim, "Victim"), []byte(victimBody), 0o755); err != nil { //nolint:gosec // a fixture
		t.Fatal(err)
	}
	return s, victim
}

// stateTree lists every path under root with its size and, for a file, its bytes, so a change anywhere shows.
func stateTree(t *testing.T, root string) []string {
	t.Helper()
	var out []string
	err := filepath.WalkDir(root, func(p string, d os.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		rel, _ := filepath.Rel(root, p)
		line := rel
		if st, err := os.Lstat(p); err == nil && st.Mode().IsRegular() {
			raw, _ := os.ReadFile(p) //nolint:gosec // a fixture
			line += " " + st.Mode().String() + " " + string(raw)
		}
		out = append(out, line)
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	sort.Strings(out)
	return out
}

// victimBytes is what bob's binary holds now.
func victimBytes(t *testing.T, victim string) string {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(victim, "Victim")) //nolint:gosec // a fixture path
	if err != nil {
		t.Fatalf("bob's app is gone: %v", err)
	}
	return string(raw)
}

func tarBytes(t *testing.T, entries []entry) []byte {
	t.Helper()
	raw, err := os.ReadFile(tarOf(t, entries).Name())
	if err != nil {
		t.Fatal(err)
	}
	return raw
}

func gzipped(t *testing.T, raw []byte) []byte {
	t.Helper()
	var b bytes.Buffer
	w := gzip.NewWriter(&b)
	if _, err := w.Write(raw); err != nil || w.Close() != nil {
		t.Fatal(err)
	}
	return b.Bytes()
}

// evilBzip is the tar of the first case below, `esc -> ../../../apps/bob/Victim.app`
// and `esc/Victim`, compressed with bzip2 (the standard library cannot write it): the test below reads it back to prove it.
const evilBzip = "QlpoOTFBWSZTWWne76EAAKb/gMuAAEBAAf+FBCABAnsn3wAKCCAAkglE1I0yNGg2kGQZNG2oNpU1DagaPUYQNBoyGY+8Lu9As6saAuiJAqeNN5Ct0IeqSTIghNIaUalUbr5lKXqGHJazmwNg0B48uAFuZdHNPPFpuZ4vLdVIo1jTkot5UgKnKFiRh0Pw9BnEeg9E+AplK+bhlmMqLI2DpxQwHdddqCBoLuSKcKEg073fQg=="

// escapes are the archives that must be refused, as entry lists; every one is tried as .tar, .tar.gz and, where it is a tar
// on its own, as the same bytes under another name.
func escapes() map[string][]entry {
	app := goodApp()
	link := func(name, to string) entry { return entry{name: name, typeflag: tar.TypeSymlink, link: to} }
	const out = "../../../apps/bob/Victim.app"
	with := func(more ...entry) []entry { return append(append([]entry{}, app...), more...) }
	return map[string][]entry{
		"a file under a link that leaves":              with(link("esc", out), entry{name: "esc/Victim", body: "evil", mode: 0o755}),
		"a folder under a link that leaves":            with(link("esc", out), entry{name: "esc/sub", typeflag: tar.TypeDir, mode: 0o755}),
		"a file in a folder under a link":              with(link("esc", out), entry{name: "esc/sub/f", body: "evil"}),
		"a link inside folders":                        with(entry{name: "x", typeflag: tar.TypeDir, mode: 0o755}, entry{name: "x/y", typeflag: tar.TypeDir, mode: 0o755}, link("x/y/esc", "../../../../../apps/bob/Victim.app"), entry{name: "x/y/esc/Victim", body: "evil"}),
		"a chain of links":                             with(link("a", "b"), link("b", out), entry{name: "a/Victim", body: "evil"}),
		"a link that is lexically inside":              with(entry{name: "d1", typeflag: tar.TypeDir, mode: 0o755}, entry{name: "d1/d2", typeflag: tar.TypeDir, mode: 0o755}, link("x", "d1/d2"), link("esc", "x/../../../apps/bob/Victim.app"), entry{name: "esc/Victim", body: "evil"}),
		"an absolute link":                             with(link("esc", "/etc"), entry{name: "esc/Victim", body: "evil"}),
		"a link written after its file":                with(entry{name: "Victim", body: "evil"}, link("esc", out)),
		"a hard link to a file outside":                with(entry{name: "h", typeflag: tar.TypeLink, link: out + "/Victim"}),
		"a hard link to an absolute path":              with(entry{name: "h", typeflag: tar.TypeLink, link: "/etc/passwd"}),
		"a hard link to a file that is not in it":      with(entry{name: "h", typeflag: tar.TypeLink, link: "Nothing"}),
		"a name with parent parts":                     with(entry{name: "../../../apps/bob/Victim.app/Victim", body: "evil"}),
		"a name that goes up in the middle":            with(entry{name: "a/../../../../apps/bob/Victim.app/Victim", body: "evil"}),
		"an absolute name":                             with(entry{name: "/tmp/evil", body: "evil"}),
		"a link then a folder of the same name":        with(link("esc", out), entry{name: "esc", typeflag: tar.TypeDir, mode: 0o755}),
		"a folder then a link of the same name":        with(entry{name: "esc", typeflag: tar.TypeDir, mode: 0o755}, link("esc", out)),
		"a link then a file of the same name":          with(link("esc", out), entry{name: "esc", body: "evil"}),
		"a device":                                     with(entry{name: "dev", typeflag: tar.TypeChar}),
		"a block device":                               with(entry{name: "dev", typeflag: tar.TypeBlock}),
		"a fifo":                                       with(entry{name: "fifo", typeflag: tar.TypeFifo}),
		"a link to a link that leaves through a chain": with(link("a", ".."), link("b", "a/.."), entry{name: "b/x", body: "evil"}),
	}
}

func TestAnArchiveThatWritesThroughItsOwnLinkIsRefused(t *testing.T) {
	domaintest.NoneStarted(t)
	for name, entries := range escapes() {
		raw := tarBytes(t, entries)
		for shown, body := range map[string][]byte{"evil.tar": raw, "evil.tar.gz": gzipped(t, raw), "evil.tgz": gzipped(t, raw)} {
			t.Run(name+" as "+shown, func(t *testing.T) {
				s, victim := bobState(t)
				before := stateTree(t, s.State)
				_, err := s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, body)), Shown: shown})
				if got := victimBytes(t, victim); got != victimBody {
					t.Fatalf("bob's app was written: %q (stage said %v)", got, err)
				}
				if after := stateTree(t, s.State); strings.Join(before, "\n") != strings.Join(after, "\n") {
					t.Fatalf("the state changed:\nbefore %q\nafter  %q (stage said %v)", before, after, err)
				}
				if err == nil {
					t.Fatalf("the archive was staged")
				}
				if e := refusal(t, err); e.Class != "usage" || strings.HasPrefix(e.What, "No .app inside") {
					t.Fatalf("got %+v", e)
				}
			})
		}
	}
}

func TestAnArchiveThatWritesThroughItsOwnLinkIsRefusedAsBzip(t *testing.T) {
	raw, err := base64.StdEncoding.DecodeString(strings.ReplaceAll(evilBzip, "\n", ""))
	if err != nil {
		t.Fatal(err)
	}
	// the fixture is the probe: a link out and a file under it
	names := map[string]string{}
	tr := tar.NewReader(bzip2.NewReader(bytes.NewReader(raw)))
	for {
		h, nextErr := tr.Next()
		if nextErr != nil {
			break
		}
		names[h.Name] = h.Linkname
	}
	if names["esc"] != "../../../apps/bob/Victim.app" {
		t.Fatalf("the fixture is not the probe: %v", names)
	}
	if _, ok := names["esc/Victim"]; !ok {
		t.Fatalf("the fixture is not the probe: %v", names)
	}
	s, victim := bobState(t)
	_, err = s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, raw)), Shown: "evil.tar.bz2"})
	if e := refusal(t, err); e.Class != "usage" {
		t.Fatalf("got %+v", e)
	}
	if got := victimBytes(t, victim); got != victimBody {
		t.Fatalf("bob's app was written: %q", got)
	}
}

func TestAZipThatWritesOutsideIsRefused(t *testing.T) {
	// Go's zip reader makes every entry a regular file, so a link entry is a file holding its target; the names are the risk.
	cases := map[string][][2]string{
		"parent parts":                {{"../../../apps/bob/Victim.app/Victim", "evil"}},
		"parent parts in the middle":  {{"a/../../../../apps/bob/Victim.app/Victim", "evil"}},
		"an absolute name":            {{"/tmp/evil", "evil"}},
		"a file under a link's name":  {{"esc", "../../../apps/bob/Victim.app"}, {"esc/Victim", "evil"}},
		"a folder under a file":       {{"esc", "x"}, {"esc/sub/f", "evil"}},
		"a name with parent only":     {{"..", "x"}},
		"a name that is a folder dot": {{"a/./../../../../apps/bob/Victim.app/Victim", "evil"}},
	}
	for name, files := range cases {
		t.Run(name, func(t *testing.T) {
			var b bytes.Buffer
			zw := zip.NewWriter(&b)
			zipFile(t, zw, "Demo.app/Info.plist", plistXML)
			for _, f := range files {
				header := &zip.FileHeader{Name: f[0], Method: zip.Store}
				if f[0] == "esc" {
					header.SetMode(os.ModeSymlink | 0o777)
				}
				w, err := zw.CreateHeader(header)
				if err != nil {
					t.Fatal(err)
				}
				_, _ = w.Write([]byte(f[1]))
			}
			if err := zw.Close(); err != nil {
				t.Fatal(err)
			}
			s, victim := bobState(t)
			before := stateTree(t, s.State)
			_, err := s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, b.Bytes())), Shown: "evil.zip"})
			if err == nil {
				t.Fatal("the archive was staged")
			}
			if e := refusal(t, err); e.Class != "usage" {
				t.Fatalf("got %+v", e)
			}
			if got := victimBytes(t, victim); got != victimBody {
				t.Fatalf("bob's app was written: %q", got)
			}
			if after := stateTree(t, s.State); strings.Join(before, "\n") != strings.Join(after, "\n") {
				t.Fatalf("the state changed:\nbefore %q\nafter  %q", before, after)
			}
		})
	}
}

// A good archive keeps working: links inside the app, a hard link to a file the archive holds, a leading ./ and a dot-only
// root entry, as a macOS or GNU tar writes them.
func TestAnArchiveWithLinksInsideItsAppStillUnpacks(t *testing.T) {
	var b bytes.Buffer
	w := tar.NewWriter(&b)
	put := func(h *tar.Header, body string) {
		h.Mode = max(h.Mode, 0o644)
		h.Size = int64(len(body))
		if err := w.WriteHeader(h); err != nil {
			t.Fatal(err)
		}
		_, _ = w.Write([]byte(body))
	}
	put(&tar.Header{Name: "./", Typeflag: tar.TypeDir, Mode: 0o755}, "")
	put(&tar.Header{Name: "./Demo.app/", Typeflag: tar.TypeDir, Mode: 0o755}, "")
	put(&tar.Header{Name: "./Demo.app/Info.plist", Typeflag: tar.TypeReg}, plistXML)
	put(&tar.Header{Name: "./Demo.app/Demo", Typeflag: tar.TypeReg, Mode: 0o755}, "binary")
	put(&tar.Header{Name: "./Demo.app/Again", Typeflag: tar.TypeLink, Linkname: "./Demo.app/Demo"}, "")
	put(&tar.Header{Name: "./Demo.app/Frameworks/", Typeflag: tar.TypeDir, Mode: 0o755}, "")
	put(&tar.Header{Name: "./Demo.app/Frameworks/Current", Typeflag: tar.TypeSymlink, Linkname: "../Demo"}, "")
	put(&tar.Header{Name: "./Demo.app/Frameworks/Sibling", Typeflag: tar.TypeSymlink, Linkname: "Current"}, "")
	put(&tar.Header{Name: "./Demo.app/._Demo", Typeflag: tar.TypeReg}, "x")
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	s := testStore(t)
	st, err := s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, b.Bytes())), Shown: "Demo.tar"})
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = st.Close() }()
	added, err := s.Install(st, &ports.AppPlan{})
	if err != nil {
		t.Fatal(err)
	}
	if got, readErr := os.ReadFile(filepath.Join(added.Path, "Again")); readErr != nil || string(got) != "binary" {
		t.Fatalf("a hard link inside the archive: %q %v", got, readErr)
	}
	if got, readErr := os.Readlink(filepath.Join(added.Path, "Frameworks", "Sibling")); readErr != nil || got != "Current" {
		t.Fatalf("a link inside the app: %q %v", got, readErr)
	}
	a, _ := os.Stat(filepath.Join(added.Path, "Again"))
	d, _ := os.Stat(filepath.Join(added.Path, "Demo"))
	if os.SameFile(a, d) {
		t.Fatal("a hard link must be a copy: a later write to one must not change the other")
	}
}
