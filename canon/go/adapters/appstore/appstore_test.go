//go:build linux

package appstore

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"compress/gzip"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/ports"
)

const plistXML = `<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>dev.test.demo</string>
<key>CFBundleExecutable</key><string>Demo</string>
<key>CFBundleShortVersionString</key><string>1.2</string>
<key>CFBundleSupportedPlatforms</key><array><string>iPhoneSimulator</string></array>
</dict></plist>`

type entry struct {
	name, body, link string
	typeflag         byte
	mode             int64
}

// tarOf is what the caller's side sends for an app folder: names relative to the folder.
func tarOf(t *testing.T, entries []entry) *os.File {
	t.Helper()
	var buf bytes.Buffer
	w := tar.NewWriter(&buf)
	for _, e := range entries {
		h := &tar.Header{Name: e.name, Mode: e.mode, Typeflag: e.typeflag, Linkname: e.link, Size: int64(len(e.body)), Format: tar.FormatPAX}
		if h.Typeflag == 0 {
			h.Typeflag = tar.TypeReg
		}
		if h.Mode == 0 {
			h.Mode = 0o644
		}
		if h.Typeflag != tar.TypeReg {
			h.Size = 0
		}
		if err := w.WriteHeader(h); err != nil {
			t.Fatal(err)
		}
		if h.Typeflag == tar.TypeReg {
			_, _ = w.Write([]byte(e.body))
		}
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	return fileOf(t, buf.Bytes())
}

func fileOf(t *testing.T, b []byte) *os.File {
	t.Helper()
	f, err := os.Create(filepath.Join(t.TempDir(), "input"))
	if err != nil {
		t.Fatal(err)
	}
	if _, err = f.Write(b); err != nil {
		t.Fatal(err)
	}
	return f
}

func goodApp() []entry {
	return []entry{{name: "Info.plist", body: plistXML}, {name: "Demo", body: "binary", mode: 0o755}, {name: "Res", typeflag: tar.TypeDir, mode: 0o755},
		{name: "Res/a.txt", body: "a"}}
}

func copyOf(f *os.File) func(io.Writer, int64) (int64, error) {
	return func(dst io.Writer, limit int64) (int64, error) {
		st, err := f.Stat()
		if err != nil || st.Size() > limit {
			return 0, errors.New("too big")
		}
		return io.Copy(dst, io.NewSectionReader(f, 0, st.Size()))
	}
}

func mustStage(t *testing.T, s Store, f *os.File) ports.StagedApp {
	t.Helper()
	st, err := stage(t, s, f, "Demo.app")
	if err != nil || st == nil {
		t.Fatalf("stage: %v", err)
	}
	return st
}

func stage(t *testing.T, s Store, f *os.File, root string) (ports.StagedApp, error) {
	t.Helper()
	return s.Stage(t.Context(), ports.AppStage{Copy: copyOf(f), Root: root, Shown: root, Tree: true})
}

func refusal(t *testing.T, err error) *ports.AppError {
	t.Helper()
	var e *ports.AppError
	if !errors.As(err, &e) {
		t.Fatalf("got %v, want a refusal of the caller's app", err)
	}
	return e
}

func TestAFolderTarIsStagedCheckedAndFiled(t *testing.T) {
	s := testStore(t)
	st, err := stage(t, s, tarOf(t, goodApp()), "Demo.app")
	if err != nil {
		t.Fatal(err)
	}
	if st.Stem() != "Demo" {
		t.Fatalf("stem %q", st.Stem())
	}
	added, err := s.Install(st, &ports.AppPlan{Owner: "alice", Sig: "tree:abc"})
	if err != nil {
		t.Fatal(err)
	}
	if added.Name != "alice/Demo" || added.Owner != "alice" || added.Path != filepath.Join(s.State, "apps", "alice", "Demo.app") ||
		added.Bytes != int64(len(plistXML)+len("binary")+1) || *added.Info.BundleID != "dev.test.demo" {
		t.Fatalf("added %+v", added)
	}
	if err = st.Close(); err != nil {
		t.Fatal(err)
	}
	mode, err := os.Stat(filepath.Join(added.Path, "Demo"))
	if err != nil || mode.Mode().Perm() != 0o700 {
		t.Fatalf("an executable keeps its bit as 0700: %v %v", mode, err)
	}
	stored, found, err := s.Book.AppRecord(t.Context(), "alice/Demo")
	if err != nil || !found {
		t.Fatalf("the app's record: %v %v", found, err)
	}
	var rec struct{ Sig, Copy string }
	if json.Unmarshal(stored.Source, &rec) != nil || rec.Sig != "tree:abc" || len(rec.Copy) != 32 {
		t.Fatalf("source record %s", stored.Source)
	}
	if entries, _ := os.ReadDir(filepath.Join(s.State, "apps", "alice")); len(entries) != 1 {
		t.Fatalf("a record was left beside the app: %v", entries)
	}
	if kept := s.Kept("alice/Demo", "tree:abc"); kept == nil || kept.Name != "Demo" {
		t.Fatalf("an untouched copy of the same build is kept: %+v", kept)
	}
	if s.Kept("alice/Demo", "tree:other") != nil {
		t.Fatal("another build is not kept")
	}
	if err = os.WriteFile(filepath.Join(added.Path, "Res", "a.txt"), []byte("changed"), 0o600); err != nil {
		t.Fatal(err)
	}
	if s.Kept("alice/Demo", "tree:abc") != nil {
		t.Fatal("a copy that changed since is not kept")
	}
}

func TestAnAddOverAnOldCopyExchangesItAndRemovesNoOtherApp(t *testing.T) {
	s := testStore(t)
	for _, body := range []string{"one", "two"} {
		st, err := stage(t, s, tarOf(t, append(goodApp()[:3], entry{name: "Res/a.txt", body: body})), "Demo.app")
		if err != nil {
			t.Fatal(err)
		}
		if _, err = s.Install(st, &ports.AppPlan{Owner: "alice"}); err != nil {
			t.Fatal(err)
		}
		_ = st.Close()
	}
	if got, _ := os.ReadFile(filepath.Join(s.State, "apps", "alice", "Demo.app", "Res", "a.txt")); string(got) != "two" {
		t.Fatalf("the replacement is %q", got)
	}
	left, _ := filepath.Glob(filepath.Join(s.State, "apps", "alice", "*"))
	if len(left) != 1 {
		t.Fatalf("the registry folder holds %v", left)
	}
	if tmp, _ := filepath.Glob(filepath.Join(s.State, "tmp", "*")); len(tmp) != 0 {
		t.Fatalf("staging left %v", tmp)
	}
}

func ptr(s string) *string { return &s }

func TestAnAppIsFiledSharedWithItsAdder(t *testing.T) {
	s := testStore(t)
	st := mustStage(t, s, tarOf(t, goodApp()))
	defer func() { _ = st.Close() }()
	added, err := s.Install(st, &ports.AppPlan{Owner: "root", Shared: true, AddedBy: "root"})
	if err != nil {
		t.Fatal(err)
	}
	if added.Name != "Demo" || added.Owner != "" {
		t.Fatalf("added %+v", added)
	}
	app, ok := s.Existing("Demo")
	if !ok || app.Owner != "root" || app.Namespaced {
		t.Fatalf("existing %+v %v", app, ok)
	}
}

func TestRefusedBundles(t *testing.T) {
	plist := func(extra string) string {
		return strings.Replace(plistXML, "<key>CFBundleSupportedPlatforms</key><array><string>iPhoneSimulator</string></array>", extra, 1)
	}
	for name, c := range map[string]struct { //nolint:govet // a test table
		entries []entry
		want    string
	}{
		"no executable": {[]entry{{name: "Info.plist", body: plistXML}}, "Demo.app doesn't look like a complete app."},
		"no bundle id":  {[]entry{{name: "Info.plist", body: strings.Replace(plistXML, "<key>CFBundleIdentifier</key><string>dev.test.demo</string>", "", 1)}, {name: "Demo", body: "x"}}, "Demo.app doesn't look like a complete app."},
		"device build with no Mach-O executable": {[]entry{{name: "Info.plist", body: plist("<key>CFBundleSupportedPlatforms</key><array><string>iPhoneOS</string></array>")}, {name: "Demo", body: "x"}},
			"Demo.app is a device build (iPhoneOS), and its executable Demo is not an arm64 Mach-O file."},
		"another platform": {[]entry{{name: "Info.plist", body: plist("<key>CFBundleSupportedPlatforms</key><array><string>WatchOS</string></array>")}, {name: "Demo", body: "x"}},
			"Demo.app is built for WatchOS, not iOS."},
		// SEC-2656 L1: the id reaches next commands and store names, so words a shell would run are refused at the door
		"a forged bundle id": {[]entry{{name: "Info.plist", body: strings.Replace(plistXML, "<string>dev.test.demo</string>", "<string>x; touch /tmp/pwned #</string>", 1)}, {name: "Demo", body: "x"}},
			`Demo.app names itself "x; touch /tmp/pwned #", which is not a bundle identifier.`},
		"a leading period": {[]entry{{name: "Info.plist", body: strings.Replace(plistXML, "<string>dev.test.demo</string>", "<string>..</string>", 1)}, {name: "Demo", body: "x"}},
			`Demo.app names itself "..", which is not a bundle identifier.`},
	} {
		t.Run(name, func(t *testing.T) {
			s := testStore(t)
			st, err := stage(t, s, tarOf(t, c.entries), "Demo.app") // a device build is refused while staged, the rest at install
			if err == nil {
				defer func() { _ = st.Close() }()
				_, err = s.Install(st, &ports.AppPlan{})
			}
			if e := refusal(t, err); e.Class != "usage" || e.What != c.want {
				t.Fatalf("got %+v, want %q", e, c.want)
			}
			if _, ok := s.Existing("Demo"); ok {
				t.Fatal("a refused bundle was filed")
			}
		})
	}
}

// Loop built without a team id names itself com..loopkit.Loop: the board census found no other real id the rule refused.
func TestARealDotDotBundleIDIsFiled(t *testing.T) {
	s := testStore(t)
	app := goodApp()
	app[0].body = strings.Replace(plistXML, "<string>dev.test.demo</string>", "<string>com..loopkit.Loop</string>", 1)
	st := mustStage(t, s, tarOf(t, app))
	defer func() { _ = st.Close() }()
	if _, err := s.Install(st, &ports.AppPlan{}); err != nil {
		t.Fatal(err)
	}
	if _, ok := s.Existing("Demo"); !ok {
		t.Fatal("com..loopkit.Loop was not filed")
	}
}

func TestAFolderWithNoInfoPlistHoldsNoApp(t *testing.T) {
	_, err := stage(t, testStore(t), tarOf(t, []entry{{name: "Demo", body: "x"}}), "Demo.app")
	if e := refusal(t, err); e.Class != "usage" || e.What != "No .app inside Demo.app." || e.Why != "It needs an iOS simulator build (a folder ending in .app)." || !e.Step.IsZero() {
		t.Fatalf("got %+v", e)
	}
}

func TestAMachOLongerThanItsSignatureIsRefused(t *testing.T) {
	macho := func(extra int) []byte {
		head := make([]byte, 32)
		binary.LittleEndian.PutUint32(head[0:], 0xfeedfacf)
		binary.LittleEndian.PutUint32(head[16:], 1)  // ncmds
		binary.LittleEndian.PutUint32(head[20:], 16) // sizeofcmds
		cmd := make([]byte, 16)
		binary.LittleEndian.PutUint32(cmd[0:], 0x1d)
		binary.LittleEndian.PutUint32(cmd[4:], 16)
		binary.LittleEndian.PutUint32(cmd[8:], 64)  // dataoff
		binary.LittleEndian.PutUint32(cmd[12:], 32) // datasize: the signature ends at 96
		return append(append(head, cmd...), make([]byte, 96-48+extra)...)
	}
	s := testStore(t)
	for extra, want := range map[int]string{0: "", 7: "Demo.app: Demo is 7 bytes longer than its code signature says (103 bytes on disk, the signature ends at 96)."} {
		app := []entry{{name: "Info.plist", body: plistXML}, {name: "Demo", body: string(macho(extra)), mode: 0o755}}
		st, err := stage(t, s, tarOf(t, app), "Demo.app")
		if err != nil {
			t.Fatal(err)
		}
		_, err = s.Install(st, &ports.AppPlan{Alias: ptr("sig")})
		_ = st.Close()
		if want == "" {
			if err != nil {
				t.Fatalf("a file that ends with its signature: %v", err)
			}
			continue
		}
		if e := refusal(t, err); e.What != want || !strings.Contains(e.Step.Said("").Hint, "stat -c %s Demo)") {
			t.Fatalf("got %+v", e)
		}
	}
	app := []entry{{name: "Info.plist", body: plistXML}, {name: "Demo", body: string(macho(0)), mode: 0o755}, {name: "Plug In", body: string(macho(7)), mode: 0o755}}
	st, err := stage(t, s, tarOf(t, app), "Demo.app")
	if err != nil {
		t.Fatal(err)
	}
	_, err = s.Install(st, &ports.AppPlan{Alias: ptr("sig2")})
	_ = st.Close()
	if e := refusal(t, err); !strings.Contains(e.Step.Said("").Hint, "stat -c %s 'Plug In')") {
		t.Fatalf("got %+v", e)
	}
}

func TestRefusedArchives(t *testing.T) {
	long := strings.Repeat("d/", 33) + "f"
	for name, entries := range map[string][]entry{
		"parent path":          {{name: "../x", body: "x"}},
		"absolute link":        {{name: "l", typeflag: tar.TypeSymlink, link: "/etc/passwd"}},
		"link out of the tree": {{name: "l", typeflag: tar.TypeSymlink, link: "../../x"}},
		"hard link":            {{name: "h", typeflag: tar.TypeLink, link: "Info.plist"}},
		"device":               {{name: "d", typeflag: tar.TypeChar}},
		"case collision":       {{name: "A", body: "1"}, {name: "a", body: "2"}},
		"duplicate":            {{name: "A", body: "1"}, {name: "A", body: "2"}},
		"file with children":   {{name: "f", body: "1"}, {name: "f/g", body: "2"}},
		"too deep":             {{name: long, body: "x"}},
		"link loop":            {{name: "a", typeflag: tar.TypeSymlink, link: "b"}, {name: "b", typeflag: tar.TypeSymlink, link: "a"}},
	} {
		t.Run(name, func(t *testing.T) {
			s := testStore(t)
			_, err := stage(t, s, tarOf(t, entries), "Demo.app")
			if e := refusal(t, err); e.Class != "stage" {
				t.Fatalf("got %+v", e)
			}
			if tmp, _ := filepath.Glob(filepath.Join(s.State, "tmp", "*")); len(tmp) != 0 {
				t.Fatalf("a refused input left %v", tmp)
			}
		})
	}
	t.Run("data after the end", func(t *testing.T) {
		f := tarOf(t, goodApp())
		_, _ = f.WriteAt([]byte("junk"), mustSize(t, f)+1024)
		_, err := stage(t, testStore(t), f, "Demo.app")
		if e := refusal(t, err); e.Class != "stage" {
			t.Fatalf("got %+v", e)
		}
	})
	t.Run("a link inside the tree is fine", func(t *testing.T) {
		_, err := stage(t, testStore(t), tarOf(t, append(goodApp(), entry{name: "ok", typeflag: tar.TypeSymlink, link: "Res/a.txt"})), "Demo.app")
		if err != nil {
			t.Fatal(err)
		}
	})
	t.Run("a link that leaves the bundle once staged", func(t *testing.T) {
		_, err := stage(t, testStore(t), tarOf(t, append(goodApp(), entry{name: "Res/up", typeflag: tar.TypeSymlink, link: "../../.."})), "Demo.app")
		if e := refusal(t, err); e.Class != "stage" && !strings.Contains(e.What, "must stay inside the app") {
			t.Fatalf("got %+v", e)
		}
	})
}

func mustSize(t *testing.T, f *os.File) int64 {
	t.Helper()
	st, err := f.Stat()
	if err != nil {
		t.Fatal(err)
	}
	return st.Size() - 1024
}

func zipFile(t *testing.T, zw *zip.Writer, name, body string) {
	t.Helper()
	w, err := zw.Create(name)
	if err != nil || w == nil {
		t.Fatalf("zip %s: %v", name, err)
	}
	if _, err = w.Write([]byte(body)); err != nil {
		t.Fatal(err)
	}
}

func TestAnArchiveFileIsUnpackedAndItsOneAppFound(t *testing.T) {
	var tgz bytes.Buffer
	gz := gzip.NewWriter(&tgz)
	tw := tar.NewWriter(gz)
	for _, e := range append([]entry{{name: "Demo.app", typeflag: tar.TypeDir, mode: 0o755}}, goodApp()...) {
		name := "Demo.app/" + e.name
		if e.name == "Demo.app" {
			name = e.name
		}
		_ = tw.WriteHeader(&tar.Header{Name: name, Mode: 0o644, Typeflag: map[bool]byte{true: tar.TypeDir, false: tar.TypeReg}[e.typeflag == tar.TypeDir], Size: int64(len(e.body))})
		_, _ = tw.Write([]byte(e.body))
	}
	_ = tw.WriteHeader(&tar.Header{Name: "Demo.app/._Info.plist", Mode: 0o644, Typeflag: tar.TypeReg, Size: 1})
	_, _ = tw.Write([]byte("x"))
	_ = tw.Close()
	_ = gz.Close()
	var zipped bytes.Buffer
	zw := zip.NewWriter(&zipped)
	for _, e := range goodApp() {
		if e.typeflag == tar.TypeDir {
			_, _ = zw.Create("Demo.app/" + e.name + "/")
			continue
		}
		zipFile(t, zw, "Demo.app/"+e.name, e.body)
	}
	zipFile(t, zw, "__MACOSX/Demo.app/x", "x")
	_ = zw.Close()
	for name, body := range map[string][]byte{"Demo.tar.gz": tgz.Bytes(), "Demo.zip": zipped.Bytes()} {
		t.Run(name, func(t *testing.T) {
			s := testStore(t)
			st, err := s.Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, body)), Shown: name})
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = st.Close() }()
			if st.Stem() != "Demo" {
				t.Fatalf("stem %q", st.Stem())
			}
			added, err := s.Install(st, &ports.AppPlan{})
			if err != nil {
				t.Fatal(err)
			}
			if _, statErr := os.Stat(filepath.Join(added.Path, "._Info.plist")); statErr == nil {
				t.Fatal("an AppleDouble file was kept")
			}
			if _, statErr := os.Stat(filepath.Join(s.State, "apps", "__MACOSX")); statErr == nil {
				t.Fatal("a __MACOSX folder was kept")
			}
		})
	}
	t.Run("not an archive", func(t *testing.T) {
		_, err := testStore(t).Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, []byte("not a tar at all"))), Shown: "x.bin"})
		if e := refusal(t, err); e.What != "x.bin isn't an app Frostline can read." {
			t.Fatalf("got %+v", e)
		}
	})
	t.Run("two apps", func(t *testing.T) {
		var b bytes.Buffer
		w := tar.NewWriter(&b)
		for _, n := range []string{"A.app", "B.app"} {
			_ = w.WriteHeader(&tar.Header{Name: n + "/", Typeflag: tar.TypeDir, Mode: 0o755})
			_ = w.WriteHeader(&tar.Header{Name: n + "/Info.plist", Typeflag: tar.TypeReg, Mode: 0o644, Size: 1})
			_, _ = w.Write([]byte("x"))
		}
		_ = w.Close()
		_, err := testStore(t).Stage(t.Context(), ports.AppStage{Copy: copyOf(fileOf(t, b.Bytes())), Shown: "two.tar"})
		if e := refusal(t, err); e.What != "two.tar holds 2 apps: A.app, B.app." {
			t.Fatalf("got %+v", e)
		}
	})
	t.Run("a folder holding the app", func(t *testing.T) {
		s := testStore(t)
		var entries []entry
		entries = append(entries, entry{name: "Demo.app", typeflag: tar.TypeDir, mode: 0o755})
		for _, e := range goodApp() {
			e.name = "Demo.app/" + e.name
			entries = append(entries, e)
		}
		st, err := stage(t, s, tarOf(t, entries), "Build")
		if err != nil {
			t.Fatal(err)
		}
		defer func() { _ = st.Close() }()
		if st.Stem() != "Demo" {
			t.Fatalf("stem %q", st.Stem())
		}
	})
}

func TestNativeChanged(t *testing.T) {
	build := func(exe, res string) string {
		dir := t.TempDir()
		_ = os.WriteFile(filepath.Join(dir, "Demo"), append([]byte{0xcf, 0xfa, 0xed, 0xfe}, exe...), 0o755) //nolint:gosec // a test fixture
		_ = os.WriteFile(filepath.Join(dir, "Info.plist"), []byte(plistXML), 0o644)                         //nolint:gosec // a test fixture
		_ = os.WriteFile(filepath.Join(dir, "res.txt"), []byte(res), 0o644)                                 //nolint:gosec // a test fixture
		return dir
	}
	if nativeChanged(build("a", "x"), build("a", "y")) {
		t.Fatal("a resource is not native")
	}
	if !nativeChanged(build("a", "x"), build("b", "x")) {
		t.Fatal("a Mach-O file is native")
	}
	if !nativeChanged(filepath.Join(t.TempDir(), "absent"), build("a", "x")) {
		t.Fatal("nothing installed is a native change")
	}
	changed := build("a", "x")
	_ = os.WriteFile(filepath.Join(changed, "Info.plist"), []byte(plistXML+" "), 0o644) //nolint:gosec // a test fixture
	if !nativeChanged(build("a", "x"), changed) {
		t.Fatal("an Info.plist is native")
	}
	sealed := func(seal string) string {
		dir := build("a", "x")
		_ = os.Mkdir(filepath.Join(dir, "_CodeSignature"), 0o755)                                    //nolint:gosec // a test fixture
		_ = os.WriteFile(filepath.Join(dir, "_CodeSignature", "CodeResources"), []byte(seal), 0o644) //nolint:gosec // a test fixture
		return dir
	}
	if nativeChanged(sealed("sealed"), sealed("sealed")) || !nativeChanged(sealed("sealed"), sealed("modified")) {
		t.Fatal("a signature seal is native")
	}
	for _, name := range []string{"info.plist", "_codesignature/CodeResources", "embedded.mobileprovision"} {
		empty, withFile := t.TempDir(), t.TempDir()
		_ = os.MkdirAll(filepath.Dir(filepath.Join(withFile, name)), 0o755)               //nolint:gosec // a test fixture
		_ = os.WriteFile(filepath.Join(withFile, name), []byte("native metadata"), 0o644) //nolint:gosec // a test fixture
		if nativeChanged(empty, t.TempDir()) || !nativeChanged(empty, withFile) {
			t.Fatalf("%s is native metadata whatever its case", name)
		}
	}
}

func TestAResourcesOnlyAddRefusesANativeChange(t *testing.T) {
	s := testStore(t)
	st := mustStage(t, s, tarOf(t, goodApp()))
	if _, err := s.Install(st, &ports.AppPlan{ResourcesOnly: true}); refusal(t, err).What != "native files changed → build and add" {
		t.Fatalf("a resources-only add with nothing installed: %v", err)
	}
	_ = st.Close()
	st = mustStage(t, s, tarOf(t, goodApp()))
	if _, err := s.Install(st, &ports.AppPlan{}); err != nil {
		t.Fatal(err)
	}
	_ = st.Close()
	st = mustStage(t, s, tarOf(t, append(goodApp()[:3], entry{name: "Res/a.txt", body: "other"})))
	defer func() { _ = st.Close() }()
	if _, err := s.Install(st, &ports.AppPlan{ResourcesOnly: true}); err != nil {
		t.Fatalf("a resource-only change: %v", err)
	}
}

// The review of #1783 (N1): a shared add filed in STATE/apps itself and set that folder to 0755, widening the 0700 the install
// lock made it on a fresh box. A member's own folder is still set to 0755.
func TestAnAddLeavesTheRegistryFolderModeAlone(t *testing.T) {
	s := testStore(t)
	apps := filepath.Join(s.State, "apps")
	if err := os.Mkdir(apps, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, plan := range []*ports.AppPlan{{Shared: true, AddedBy: "alice"}, {Owner: "alice"}} {
		st, err := stage(t, s, tarOf(t, goodApp()), "Demo.app")
		if err != nil {
			t.Fatal(err)
		}
		if _, err = s.Install(st, plan); err != nil {
			t.Fatal(err)
		}
		_ = st.Close()
	}
	if st, err := os.Stat(apps); err != nil || st.Mode().Perm() != 0o700 {
		t.Fatalf("the registry folder is %v %v", st, err)
	}
	if st, err := os.Stat(filepath.Join(apps, "alice")); err != nil || st.Mode().Perm() != 0o755 {
		t.Fatalf("a member's folder is %v %v", st, err)
	}
}

// The review of #1783 (N3): a core killed in the middle of an add left its staging folder, and nothing removed it.
func TestAStaleStagingFolderIsSweptAtStart(t *testing.T) {
	s := testStore(t)
	tmp := filepath.Join(s.State, "tmp")
	old := time.Now().Add(-3 * time.Hour)
	for _, name := range []string{"add-dead", "add-live", "other-dead", "add-link"} {
		dir := filepath.Join(tmp, name)
		if err := os.MkdirAll(filepath.Join(dir, "in"), 0o700); err != nil {
			t.Fatal(err)
		}
		if name != "add-live" {
			if err := os.Chtimes(dir, old, old); err != nil {
				t.Fatal(err)
			}
		}
	}
	keep := filepath.Join(s.State, "keep")
	if err := os.WriteFile(keep, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.RemoveAll(filepath.Join(tmp, "add-link")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(s.State, filepath.Join(tmp, "add-link")); err != nil {
		t.Fatal(err)
	}
	if err := s.Sweep(time.Hour); err != nil {
		t.Fatal(err)
	}
	for name, want := range map[string]bool{"add-dead": false, "add-live": true, "other-dead": true, "add-link": true} {
		if _, err := os.Lstat(filepath.Join(tmp, name)); (err == nil) != want {
			t.Errorf("%s present=%v, want %v", name, err == nil, want)
		}
	}
	if _, err := os.Stat(keep); err != nil {
		t.Fatalf("a link was followed: %v", err)
	}
	if err := (testStore(t)).Sweep(time.Hour); err != nil {
		t.Fatalf("no tmp folder: %v", err)
	}
	// opening the registry at start sweeps what a dead add left
	if err := os.Chtimes(filepath.Join(tmp, "add-live"), old, old); err != nil {
		t.Fatal(err)
	}
	NewStore(t.Context(), s.State, s.Book)
	if _, err := os.Lstat(filepath.Join(tmp, "add-live")); err == nil {
		t.Fatal("a stale staging folder survived the start")
	}
}

// testStore is a registry in a fresh state folder, its records in a real store.
func testStore(t *testing.T) Store {
	t.Helper()
	book, err := sqlite.Open(t.Context(), filepath.Join(t.TempDir(), "s.sqlite"), sqlite.Options{})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = book.Close() })
	return Store{State: t.TempDir(), Book: book, holds: &holds{wanted: map[string]int{}}}
}
