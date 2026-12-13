package machine

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"compress/gzip"
	"context"
	"io/fs"
	"os"
	"os/user"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/cli/remote"
	"frostline/codemode"
)

// place is a person's machine: a home folder holding a project (the agent's working folder), a folder beside the project
// that is not a root, and a folder outside home.
type place struct {
	home, project, beside, outside string
}

func newPlace(t *testing.T) place {
	t.Helper()
	top, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	p := place{home: filepath.Join(top, "home"), outside: filepath.Join(top, "elsewhere")}
	p.project, p.beside = filepath.Join(p.home, "proj"), filepath.Join(p.home, "secret")
	for _, dir := range []string{p.project, p.beside, p.outside} {
		mkdir(t, dir)
	}
	return p
}

func (p place) roots(extra ...string) *BuildRoots { return NewBuildRoots(p.project, extra, p.home) }

func mkdir(t *testing.T, dir string) {
	t.Helper()
	if err := os.MkdirAll(dir, 0o755); err != nil { //nolint:gosec // a test folder
		t.Fatal(err)
	}
}

func write(t *testing.T, file, body string) {
	t.Helper()
	mkdir(t, filepath.Dir(file))
	if err := os.WriteFile(file, []byte(body), 0o644); err != nil { //nolint:gosec // a test file
		t.Fatal(err)
	}
}

func symlink(t *testing.T, target, link string) {
	t.Helper()
	mkdir(t, filepath.Dir(link))
	if err := os.Symlink(target, link); err != nil {
		t.Fatal(err)
	}
}

// makeApp makes a small .app folder at dir and answers its path.
func makeApp(t *testing.T, dir string) string {
	t.Helper()
	write(t, filepath.Join(dir, "Info.plist"), "<plist/>")
	write(t, filepath.Join(dir, "MyApp"), "binary")
	write(t, filepath.Join(dir, "Frameworks", "A", "lib"), "lib")
	symlink(t, "A", filepath.Join(dir, "Frameworks", "Current"))
	symlink(t, "../Info.plist", filepath.Join(dir, "Frameworks", "plist"))
	return dir
}

func addArgs(path string, extra ...any) map[string]any {
	args := map[string]any{"action": "add", "path": path}
	for i := 0; i+1 < len(extra); i += 2 {
		key, ok := extra[i].(string)
		if !ok {
			panic("addArgs takes key, value pairs")
		}
		args[key] = extra[i+1]
	}
	return args
}

// refused checks an add is refused with a message naming the rule and holding none of the leaks.
func refused(t *testing.T, roots *BuildRoots, args map[string]any, rule string, leaks ...string) {
	t.Helper()
	_ = refusedAs(t, roots, args, rule, leaks...) // the refusal itself is checked inside
}

// refusedAs is refused, answering the refusal for a closer look.
func refusedAs(t *testing.T, roots *BuildRoots, args map[string]any, rule string, leaks ...string) *Refusal {
	t.Helper()
	argv, refusal := roots.addArgv(t.Context(), args)
	if refusal == nil {
		t.Fatalf("%v: ran %v, want a refusal naming %q", args, argv, rule)
	}
	if !strings.Contains(refusal.Message, rule) {
		t.Fatalf("%v: %q, want it to name %q", args, refusal.Message, rule)
	}
	for _, leak := range leaks {
		if leak != "" && (strings.Contains(refusal.Message, leak) || strings.Contains(refusal.Next, leak)) {
			t.Fatalf("%v: the refusal %q echoes %q", args, refusal.Message, leak)
		}
	}
	return refusal
}

func accepted(t *testing.T, roots *BuildRoots, args map[string]any) []string {
	t.Helper()
	argv, refusal := roots.addArgv(t.Context(), args)
	if refusal != nil {
		t.Fatalf("%v: %v", args, refusal)
	}
	return argv
}

// The deny-list is data, pinned here: a change to it is a change of this test.
func TestTheDenyListIsPinned(t *testing.T) {
	want := map[string]string{
		".ssh": "credential folder", ".gnupg": "credential folder", ".aws": "credential folder", ".azure": "credential folder",
		".config": "credential folder", ".kube": "credential folder", ".docker": "credential folder",
		".password-store": "credential folder", ".local": "credential folder",
		".git": "version-control folder", ".hg": "version-control folder", ".svn": "version-control folder",
		".netrc": "credential file", ".npmrc": "credential file", ".pypirc": "credential file", ".pgpass": "credential file",
		".git-credentials": "credential file", ".env": "credential file",
	}
	got := map[string]string{}
	for _, d := range deniedNames {
		got[d.name] = d.kind
	}
	if len(got) != len(want) || len(deniedNames) != len(want) {
		t.Fatalf("deny-list %v, want %v", got, want)
	}
	for name, kind := range want {
		if got[name] != kind {
			t.Errorf("%s: %q, want %q", name, got[name], kind)
		}
	}
	for _, allowed := range []string{".build", "DerivedData", "Build", ".github", "git", ".sshkeys", ".envrc"} {
		if d, found := deniedIn("a/"+allowed+"/b", false); found {
			t.Errorf("%s denied as %v", allowed, d)
		}
	}
}

// Rule 1: a build is only read inside a root, and never through a denied name.
func TestAddReadsBuildsOnlyInsideTheRoots(t *testing.T) {
	p := newPlace(t)
	roots := p.roots()
	good := makeApp(t, filepath.Join(p.project, "build", "MyApp.app"))
	if argv := accepted(t, roots, addArgs("build/MyApp.app")); !slices.Equal(argv, []string{"app", "add", good, "--json"}) {
		t.Fatalf("argv %v", argv)
	}

	outside := makeApp(t, filepath.Join(p.outside, "Other.app"))
	r := refusedAs(t, roots, addArgs(outside), "outside the build folders", outside, p.outside)
	if !strings.Contains(r.Message, p.project) || !strings.Contains(r.Message, "frostline mcp install --build-root DIR") ||
		!strings.Contains(r.Next, "--build-root DIR") {
		t.Fatalf("the refusal does not list the roots and how to add one: %+v", r)
	}
	// .. that leaves the root, to a build beside it in home
	beside := makeApp(t, filepath.Join(p.beside, "Beside.app"))
	refused(t, roots, addArgs("../secret/Beside.app"), "outside the build folders", beside, p.beside, "../secret")
	// a link in the path that resolves outside
	symlink(t, p.outside, filepath.Join(p.project, "out"))
	refused(t, roots, addArgs("out/Other.app"), "outside the build folders", outside, p.outside)
	// a path outside that does not exist is told as outside, not as missing
	refused(t, roots, addArgs(filepath.Join(p.outside, "Nothing.app")), "outside the build folders", p.outside)
	refused(t, roots, addArgs("build/Nothing.app"), "nothing is there")
}

func TestAddRefusesEveryDeniedNameAtAnyDepth(t *testing.T) {
	p := newPlace(t)
	roots := p.roots()
	for _, c := range []struct{ path, rule string }{
		{"sub/.git/build/MyApp.app", "version-control folder (.git)"},
		{"deep/er/.ssh/MyApp.app", "credential folder (.ssh)"},
		{"x/.SSH/MyApp.app", "credential folder (.ssh)"},
		{".config/MyApp.app", "credential folder (.config)"},
		{"creds/.netrc/MyApp.app", "credential file (.netrc)"},
		{"y/.Env/MyApp.app", "credential file (.env)"},
	} {
		makeApp(t, filepath.Join(p.project, c.path))
		refused(t, roots, addArgs(c.path), c.rule)
	}
	// a name as given, even when the link through it leads back into the root
	makeApp(t, filepath.Join(p.project, "real", "MyApp.app"))
	symlink(t, filepath.Join(p.project, "real"), filepath.Join(p.project, ".aws"))
	refused(t, roots, addArgs(".aws/MyApp.app"), "credential folder (.aws)")
	// a name the path resolves through below its root, reached by a link that does not show it
	makeApp(t, filepath.Join(p.project, ".kube", "Hidden.app"))
	symlink(t, filepath.Join(p.project, ".kube", "Hidden.app"), filepath.Join(p.project, "Shown.app"))
	refused(t, roots, addArgs("Shown.app"), "credential folder (.kube)")
	// a build dot-folder is a build folder
	app := makeApp(t, filepath.Join(p.project, ".build", "debug", "MyApp.app"))
	if argv := accepted(t, roots, addArgs(".build/debug/MyApp.app")); argv[2] != app {
		t.Fatalf("argv %v", argv)
	}
}

func TestAddTakesOnlyAnAppFolderOrAnArchiveFile(t *testing.T) {
	p := newPlace(t)
	roots := p.roots()
	write(t, filepath.Join(p.project, "MyApp.ipa"), "x")
	mkdir(t, filepath.Join(p.project, "build"))
	write(t, filepath.Join(p.project, "File.app"), "x")
	mkdir(t, filepath.Join(p.project, "Dir.zip"))
	mkdir(t, filepath.Join(p.project, "Dir.tar.gz"))
	for _, path := range []string{"MyApp.ipa", "build", "File.app", "Dir.zip", "Dir.tar.gz", "."} {
		refused(t, roots, addArgs(path), "a build is a .app folder, or a .zip or .tar.gz file")
	}
	// a link to an archive is judged by what it resolves to
	write(t, filepath.Join(p.project, "notes.txt"), "x")
	symlink(t, "notes.txt", filepath.Join(p.project, "Build.zip"))
	refused(t, roots, addArgs("Build.zip"), "a build is a .app folder")
}

func TestAnAgentStartedInHomeOrAtTheTopHasNoDefaultRoot(t *testing.T) {
	p := newPlace(t)
	makeApp(t, filepath.Join(p.project, "MyApp.app"))
	for _, workdir := range []string{p.home, "/"} {
		roots := NewBuildRoots(workdir, nil, p.home)
		if len(roots.roots) != 0 {
			t.Fatalf("%s: roots %v", workdir, roots.roots)
		}
		r := refusedAs(t, roots, addArgs(filepath.Join(p.project, "MyApp.app")), "there is no build folder", p.home+"/")
		if !strings.Contains(r.Message, "The agent's working folder is not one") || !strings.Contains(r.Message, "--build-root DIR") {
			t.Fatalf("%q", r.Message)
		}
	}
	if r := refusedAs(t, NewBuildRoots(p.home, nil, p.home), addArgs("proj/MyApp.app"), "no build folder"); !strings.Contains(r.Message, "home folder") {
		t.Fatalf("the refusal does not say the working folder is home: %q", r.Message)
	}
	// a root named at install works from there
	roots := NewBuildRoots(p.home, []string{p.project}, p.home)
	if argv := accepted(t, roots, addArgs(filepath.Join(p.project, "MyApp.app"))); argv[2] != filepath.Join(p.project, "MyApp.app") {
		t.Fatalf("argv %v", argv)
	}
	if argv := accepted(t, roots, addArgs("proj/MyApp.app")); argv[2] != filepath.Join(p.project, "MyApp.app") {
		t.Fatalf("relative to home, inside the extra root: %v", argv)
	}
}

func TestAnExtraRootWorksAndAnUnfitOneIsNoRoot(t *testing.T) {
	p := newPlace(t)
	app := makeApp(t, filepath.Join(p.outside, "Other.app"))
	roots := p.roots(p.outside, p.home, "/", "relative/dir", filepath.Join(p.outside, "missing"))
	if !slices.Equal(roots.roots, []string{p.project, p.outside}) {
		t.Fatalf("roots %v", roots.roots)
	}
	if argv := accepted(t, roots, addArgs(app)); argv[2] != app {
		t.Fatalf("argv %v", argv)
	}
}

func TestCheckBuildRoot(t *testing.T) {
	p := newPlace(t)
	write(t, filepath.Join(p.project, "file"), "x")
	mkdir(t, filepath.Join(p.project, ".git", "builds"))
	mkdir(t, filepath.Join(p.project, ".Config"))
	symlink(t, p.home, filepath.Join(p.outside, "to-home"))
	symlink(t, filepath.Join(p.project, ".git", "builds"), filepath.Join(p.outside, "to-git"))
	for _, c := range []struct{ dir, rule string }{
		{"proj", "absolute path"},
		{filepath.Join(p.project, "missing"), "existing folder"},
		{filepath.Join(p.project, "file"), "existing folder"},
		{"/", "cannot be /"},
		{p.home, "home folder"},
		{filepath.Dir(p.home), "home folder"},
		{filepath.Join(p.outside, "to-home"), "home folder"},
		{filepath.Join(p.project, ".git", "builds"), "version-control folder (.git)"},
		{filepath.Join(p.project, ".Config"), "credential folder (.config)"},
		{filepath.Join(p.outside, "to-git"), "version-control folder (.git)"},
	} {
		err := CheckBuildRoot(c.dir, p.home)
		if err == nil || !strings.Contains(err.Error(), c.rule) {
			t.Errorf("%s: %v, want %q", c.dir, err, c.rule)
			continue
		}
		if strings.Contains(err.Error(), p.home) {
			t.Errorf("%s: the error names the folder: %v", c.dir, err)
		}
	}
	for _, dir := range []string{p.project, p.outside, filepath.Join(p.project, ".build")} {
		mkdir(t, dir)
		if err := CheckBuildRoot(dir, p.home); err != nil {
			t.Errorf("%s: %v", dir, err)
		}
	}
}

// Rule 2: the whole bundle is walked, and nothing in it leads out or carries another file of the person's.
func TestABundleIsWalkedWholeBeforeItIsSent(t *testing.T) {
	p := newPlace(t)
	roots := p.roots()
	write(t, filepath.Join(p.beside, "id_rsa.pem"), "secret")
	for _, c := range []struct {
		name  string
		build func(app string)
		rule  string
	}{
		{"absolute link", func(app string) { symlink(t, "/etc", filepath.Join(app, "l")) }, "leads outside the build"},
		{"link out", func(app string) { symlink(t, "../../secret", filepath.Join(app, "Frameworks", "l")) }, "leads outside the build"},
		{"link up", func(app string) { symlink(t, "..", filepath.Join(app, "l")) }, "leads outside the build"},
		{"composed escape", func(app string) {
			mkdir(t, filepath.Join(app, "x", "y"))
			symlink(t, "..", filepath.Join(app, "x", "l1"))
			symlink(t, "../l1/..", filepath.Join(app, "x", "y", "l2"))
		}, "leads outside the build"},
		{"chained escape", func(app string) {
			symlink(t, "Frameworks/../..", filepath.Join(app, "a"))
			symlink(t, "a/secret", filepath.Join(app, "b"))
		}, "leads outside the build"},
		{"dangling link", func(app string) { symlink(t, "Missing", filepath.Join(app, "l")) }, "points at nothing in the build"},
		{"link through a file", func(app string) { symlink(t, "Info.plist/.", filepath.Join(app, "l")) }, "points at nothing in the build"},
		{"link loop", func(app string) {
			symlink(t, "b", filepath.Join(app, "a"))
			symlink(t, "a", filepath.Join(app, "b"))
		}, "goes through more than 40 links"},
		{"hard link", func(app string) {
			if err := os.Link(filepath.Join(p.beside, "id_rsa.pem"), filepath.Join(app, "Resources.bin")); err != nil {
				t.Fatal(err)
			}
		}, "has other hard links"},
	} {
		t.Run(c.name, func(t *testing.T) {
			app := makeApp(t, filepath.Join(p.project, strings.ReplaceAll(c.name, " ", "-"), "MyApp.app"))
			c.build(app)
			refused(t, roots, addArgs(app), c.rule, p.beside, p.outside, "/etc", "secret")
		})
	}
	// links that stay inside pass, through other links too
	app := makeApp(t, filepath.Join(p.project, "fine", "MyApp.app"))
	symlink(t, "Frameworks/Current/lib", filepath.Join(app, "lib"))
	symlink(t, "x/../Frameworks/./plist", filepath.Join(app, "plist"))
	mkdir(t, filepath.Join(app, "x"))
	symlink(t, ".", filepath.Join(app, "self"))
	accepted(t, roots, addArgs(app))
}

func TestABundleBeyondTheCapsIsRefused(t *testing.T) {
	p := newPlace(t)
	roots := p.roots()
	app := makeApp(t, filepath.Join(p.project, "MyApp.app")) // 7 entries, 3 deep, 17 bytes
	accepted(t, roots, addArgs(app))
	saved := treeLimits
	t.Cleanup(func() { treeLimits = saved })
	for _, c := range []struct {
		set  func()
		rule string
	}{
		{func() { treeLimits.entries = 6 }, "more than 6 entries"},
		{func() { treeLimits.depth = 2 }, "deeper than 2 folders"},
		{func() { treeLimits.bytes = 16 }, "more than 16 bytes"},
	} {
		treeLimits = saved
		c.set()
		refused(t, roots, addArgs(app), c.rule)
	}
}

// Rule 3: an archive is scanned whole before it is sent.
type archEntry struct {
	name, target, body string
	mode               fs.FileMode
	tarType            byte
}

func aFile(name string) archEntry { return archEntry{name: name, body: "x"} }
func aDir(name string) archEntry  { return archEntry{name: name, mode: fs.ModeDir} }
func aLink(name, target string) archEntry {
	return archEntry{name: name, target: target, mode: fs.ModeSymlink}
}
func aHardLink(name, target string) archEntry {
	return archEntry{name: name, target: target, tarType: tar.TypeLink}
}

func makeZip(t *testing.T, at string, entries ...archEntry) string {
	t.Helper()
	var buf bytes.Buffer
	w := zip.NewWriter(&buf)
	for _, e := range entries {
		header := &zip.FileHeader{Name: e.name, Method: zip.Store}
		body := e.body
		switch {
		case e.mode&fs.ModeSymlink != 0:
			header.SetMode(fs.ModeSymlink | 0o777)
			body = e.target
		case e.mode&fs.ModeDir != 0:
			header.SetMode(fs.ModeDir | 0o755)
		case e.mode != 0:
			header.SetMode(e.mode)
		default:
			header.SetMode(0o644)
		}
		out, err := w.CreateHeader(header)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := out.Write([]byte(body)); err != nil {
			t.Fatal(err)
		}
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	write(t, at, buf.String())
	return at
}

func makeTarGz(t *testing.T, at string, entries ...archEntry) string {
	t.Helper()
	var buf bytes.Buffer
	gz := gzip.NewWriter(&buf)
	w := tar.NewWriter(gz)
	for _, e := range entries {
		header := &tar.Header{Name: e.name, Mode: 0o644, Typeflag: tar.TypeReg, Size: int64(len(e.body)), Format: tar.FormatPAX}
		switch {
		case e.tarType != 0:
			header.Typeflag, header.Linkname, header.Size = e.tarType, e.target, 0
		case e.mode&fs.ModeSymlink != 0:
			header.Typeflag, header.Linkname, header.Size = tar.TypeSymlink, e.target, 0
		case e.mode&fs.ModeDir != 0:
			header.Typeflag, header.Size = tar.TypeDir, 0
		}
		if err := w.WriteHeader(header); err != nil {
			t.Fatal(err)
		}
		if header.Size > 0 {
			if _, err := w.Write([]byte(e.body)); err != nil {
				t.Fatal(err)
			}
		}
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	if err := gz.Close(); err != nil {
		t.Fatal(err)
	}
	write(t, at, buf.String())
	return at
}

func TestAnArchiveIsScannedWholeBeforeItIsSent(t *testing.T) {
	p := newPlace(t)
	roots := p.roots()
	good := []archEntry{aDir("MyApp.app/"), aFile("MyApp.app/Info.plist"), aFile("MyApp.app/Frameworks/A/lib"),
		aLink("MyApp.app/Frameworks/Current", "A"), aLink("MyApp.app/plist", "Frameworks/Current/../../Info.plist")}
	cases := []struct {
		name    string
		rule    string
		only    string // "zip" or "tar" when the case is one format's
		entries []archEntry
	}{
		{"absolute name", "an absolute name", "", []archEntry{aFile("/etc/passwd")}},
		{"dot dot", "a .. component", "", []archEntry{aFile("MyApp.app/../../x")}},
		{"backslash", "a backslash", "", []archEntry{aFile(`MyApp.app\..\x`)}},
		{"nul", "a NUL", "zip", []archEntry{aFile("MyApp.app/a\x00b")}},
		{"not local", "not inside the archive", "zip", []archEntry{aDir("./")}},
		{"duplicate", "a duplicate name", "", []archEntry{aFile("MyApp.app/Info.plist"), aFile("MyApp.app/./Info.plist")}},
		{"duplicate folder", "a duplicate name", "", []archEntry{aDir("MyApp.app/"), aFile("MyApp.app")}},
		{"link out", "leads outside the build", "", []archEntry{aFile("MyApp.app/Info.plist"), aLink("MyApp.app/l", "../../secret")}},
		{"absolute link", "leads outside the build", "", []archEntry{aLink("MyApp.app/l", "/etc")}},
		{"dangling link", "points at nothing", "", []archEntry{aFile("MyApp.app/Info.plist"), aLink("MyApp.app/l", "Missing")}},
		{"composed escape", "leads outside the build", "", []archEntry{aDir("MyApp.app/x/y/"), aLink("MyApp.app/x/l1", ".."), aLink("MyApp.app/x/y/l2", "../l1/../..")}},
		{"below a link", "below a link", "", []archEntry{aDir("MyApp.app/d/"), aLink("MyApp.app/l", "d"), aFile("MyApp.app/l/f")}},
		{"below a file", "below a file", "", []archEntry{aFile("MyApp.app/f"), aFile("MyApp.app/f/g")}},
		{"hard link", "a hard link", "tar", []archEntry{aFile("MyApp.app/Info.plist"), aHardLink("MyApp.app/h", "MyApp.app/Info.plist")}},
		{"fifo", "not a file, folder or link", "tar", []archEntry{{name: "MyApp.app/p", tarType: tar.TypeFifo}}},
		{"zip fifo", "not a file, folder or link", "zip", []archEntry{{name: "MyApp.app/p", mode: fs.ModeNamedPipe | 0o644}}},
	}
	for _, c := range cases {
		for _, format := range []string{"zip", "tar"} {
			if c.only != "" && c.only != format {
				continue
			}
			t.Run(format+" "+c.name, func(t *testing.T) {
				at := filepath.Join(p.project, format, strings.ReplaceAll(c.name, " ", "-"))
				if format == "zip" {
					at = makeZip(t, at+".zip", c.entries...)
				} else {
					at = makeTarGz(t, at+".tar.gz", c.entries...)
				}
				refused(t, roots, addArgs(at), c.rule, "/etc", "secret")
			})
		}
	}
	for _, at := range []string{makeZip(t, filepath.Join(p.project, "Good.zip"), good...), makeTarGz(t, filepath.Join(p.project, "Good.tar.gz"), good...)} {
		if argv := accepted(t, roots, addArgs(at)); argv[2] != at {
			t.Fatalf("argv %v", argv)
		}
	}
	// zip names whose folders are only implied pass
	accepted(t, roots, addArgs(makeZip(t, filepath.Join(p.project, "Implied.zip"), aFile("MyApp.app/Info.plist"), aLink("MyApp.app/l", "Info.plist"))))
	// a .tar.gz that is a zip (the box would unzip what starts with PK) and a .zip that is not one are refused
	zipped := makeZip(t, filepath.Join(p.project, "z.zip"), good...)
	data, err := os.ReadFile(zipped) //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	write(t, filepath.Join(p.project, "Polyglot.tar.gz"), string(data))
	refused(t, roots, addArgs("Polyglot.tar.gz"), "cannot be read as a .tar.gz")
	write(t, filepath.Join(p.project, "Plain.zip"), "not a zip")
	refused(t, roots, addArgs("Plain.zip"), "cannot be read as a zip")
	// an archive with other hard links may be another file of the person's
	if err := os.Link(zipped, filepath.Join(p.project, "Linked.zip")); err != nil {
		t.Fatal(err)
	}
	refused(t, roots, addArgs("Linked.zip"), "has other hard links")
}

func TestAnArchiveBeyondTheCapsIsRefused(t *testing.T) {
	p := newPlace(t)
	roots := p.roots()
	entries := []archEntry{aFile("MyApp.app/a"), aFile("MyApp.app/b"), aFile("MyApp.app/c/d")}
	z := makeZip(t, filepath.Join(p.project, "Caps.zip"), entries...)
	g := makeTarGz(t, filepath.Join(p.project, "Caps.tar.gz"), entries...)
	saved := treeLimits
	t.Cleanup(func() { treeLimits = saved })
	for _, c := range []struct {
		set  func()
		rule string
	}{
		{func() { treeLimits.entries = 2 }, "more than 2 entries"},
		{func() { treeLimits.depth = 2 }, "deeper than 2 folders"},
		{func() { treeLimits.bytes = 2 }, "unpacks to more than 2 bytes"},
	} {
		treeLimits = saved
		c.set()
		refused(t, roots, addArgs(z), c.rule)
		refused(t, roots, addArgs(g), c.rule)
	}
}

// Rule 4: only action, path and name; a name the registry can hold; no device.
func TestAddTakesOnlyItsOwnArguments(t *testing.T) {
	p := newPlace(t)
	roots := p.roots()
	app := makeApp(t, filepath.Join(p.project, "MyApp.app"))
	for _, c := range []struct {
		args map[string]any
		rule string
	}{
		{map[string]any{"action": "remove", "path": app}, "app action is add"},
		{map[string]any{"path": app}, "app action is add"},
		{addArgs(app, "device", "d1"), `not "device"`},
		{addArgs(app, "force", true), `not "force"`},
		{addArgs(app, "shared", true), `not "shared"`},
		{addArgs(app, "keep", "all"), `not "keep"`},
		{addArgs(app, "noWarm", true), `not "noWarm"`},
		{map[string]any{"action": "add"}, "path is the build to add"},
		{addArgs(""), "path is the build to add"},
		{map[string]any{"action": "add", "path": number("1")}, "path is a string"},
		{addArgs(app, "name", ".hidden"), "cannot start with a dot"},
		{addArgs(app, "name", "a/b/c"), "app alias or MEMBER/ALIAS"},
		{addArgs(app, "name", "--force"), "cannot start with -"},
		{addArgs(app, "name", number("3")), "name is a string"},
	} {
		refused(t, roots, c.args, c.rule)
	}
	if argv := accepted(t, roots, addArgs("MyApp.app", "name", "Shell")); !slices.Equal(argv, []string{"app", "add", app, "--name", "Shell", "--json"}) {
		t.Fatalf("argv %v", argv)
	}
}

// addFront is a front that counts its runs and answers an add as the box does, with fields the agent must not see.
func addFront(t *testing.T, answer string) (front, log string) {
	t.Helper()
	dir := t.TempDir()
	front, log = filepath.Join(dir, "front"), filepath.Join(dir, "log")
	body := "#!/bin/sh\necho \"$*\" >> " + log + "\ncat <<'EOF'\n" + answer + "\nEOF\n"
	if err := os.WriteFile(front, []byte(body), 0o700); err != nil { //nolint:gosec // a test script
		t.Fatal(err)
	}
	return front, log
}

const addAnswer = `{"name":"MyApp","path":"/var/lib/frostline/apps/alice/MyApp.app","bundle_id":"com.example.my","version":"1.2",` +
	`"display":"My App","platforms":["iphonesimulator"],"executable":"MyApp","bytes":123,"owner":"alice","source":"/Users/alice/secret",` +
	`"older_copies":{"bundle_id":"com.example.my","removed":["MyApp-old"],"kept":[],"running":[],"launched_recently":[],"not_removed":[]},` +
	`"warm":{"ok":true,"seconds":3.1},"ok":true,"next":"frostline up MyApp"}`

// The add runs this front's own `app add` with the context word and no device word, before the box has named a device; a
// session runs at most maxAdds, and the next is refused with nothing run.
func TestASessionAddsAtMostFourBuildsWithNoDevice(t *testing.T) {
	p := newPlace(t)
	app := makeApp(t, filepath.Join(p.project, "MyApp.app"))
	front, log := addFront(t, addAnswer)
	session := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return "/conf", nil }, "", p.roots())
	for i := range maxAdds {
		if got := session.Call(t.Context(), codemode.ToolApp, raw(addArgs("MyApp.app", "name", "MyApp"))); !got.IsTrue("ok") {
			t.Fatalf("add %d: %s", i+1, got.JSON(codemode.JSONStyle{Compact: true}))
		}
	}
	runs := lines(t, log)
	if len(runs) != maxAdds || runs[0] != "--context box app add "+app+" --name MyApp --json" {
		t.Fatalf("runs %q", runs)
	}
	fifth := session.Call(t.Context(), codemode.ToolApp, raw(addArgs("MyApp.app")))
	if fifth.IsTrue("ok") || fifth.Text("error") != "usage" || !strings.Contains(fifth.Text("message"), "4 builds") ||
		!strings.Contains(fifth.Text("next"), "terminal") {
		t.Fatalf("fifth: %s", fifth.JSON(codemode.JSONStyle{Compact: true}))
	}
	if got := lines(t, log); len(got) != maxAdds {
		t.Fatalf("the fifth add ran: %q", got)
	}
	// a refused add is not counted and runs nothing
	other := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return "/conf", nil }, "", p.roots())
	for range maxAdds + 1 {
		if got := other.Call(t.Context(), codemode.ToolApp, raw(addArgs(p.outside))); got.IsTrue("ok") || !strings.Contains(got.Text("message"), "outside") {
			t.Fatalf("%s", got.JSON(codemode.JSONStyle{Compact: true}))
		}
	}
	if got := lines(t, log); len(got) != maxAdds {
		t.Fatalf("a refused add ran: %q", got)
	}
	if got := other.Call(t.Context(), codemode.ToolApp, raw(addArgs("MyApp.app"))); !got.IsTrue("ok") {
		t.Fatalf("refusals were counted: %s", got.JSON(codemode.JSONStyle{Compact: true}))
	}
}

// Rule 5: the agent sees a small whitelist of the add's answer and the launch as next; a failure as the front answered it.
func TestTheAddAnswerKeepsOnlyTheApp(t *testing.T) {
	p := newPlace(t)
	makeApp(t, filepath.Join(p.project, "MyApp.app"))
	front, _ := addFront(t, addAnswer)
	session := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return "/conf", nil }, "", p.roots())
	got := session.Call(t.Context(), codemode.ToolApp, raw(addArgs("MyApp.app")))
	want := `{"ok":true,"name":"MyApp","display":"My App","bundle_id":"com.example.my","version":"1.2",` +
		`"older_copies":{"bundle_id":"com.example.my","removed":["MyApp-old"],"kept":[],"running":[],"launched_recently":[],"not_removed":[]},` +
		`"next":"d.up(\"MyApp\")"}`
	if text := got.JSON(codemode.JSONStyle{Compact: true}); text != want {
		t.Fatalf("%s\nwant %s", text, want)
	}
	kept, _ := addFront(t, `{"name":"My \"App\"","path":"/state/x.app","ok":true,"unchanged":true}`)
	session = New(kept, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return "/conf", nil }, "", p.roots())
	if text := session.Call(t.Context(), codemode.ToolApp, raw(addArgs("MyApp.app"))).JSON(codemode.JSONStyle{Compact: true}); text != `{"ok":true,"name":"My \"App\"","unchanged":true,"next":"d.up(\"My \\\"App\\\"\")"}` {
		t.Fatalf("%s", text)
	}
	failed, _ := addFront(t, `{"ok":false,"error":"permission","message":"this token has no install scope","next":"ask for a token with install","path":"/state/x"}`)
	session = New(failed, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return "/conf", nil }, "", p.roots())
	if text := session.Call(t.Context(), codemode.ToolApp, raw(addArgs("MyApp.app"))).JSON(codemode.JSONStyle{Compact: true}); text != `{"ok":false,"error":"permission","message":"this token has no install scope","next":"ask for a token with install"}` {
		t.Fatalf("%s", text)
	}
}

// A path refusal through the whole call never holds the resolved target or a path outside the roots.
func TestARefusalNeverEchoesAnOutsidePath(t *testing.T) {
	p := newPlace(t)
	outside := makeApp(t, filepath.Join(p.outside, "Hidden.app"))
	symlink(t, outside, filepath.Join(p.project, "Shown.app"))
	front, log := addFront(t, addAnswer)
	session := New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return "/conf", nil }, "", p.roots())
	for _, path := range []string{"Shown.app", outside, "../../elsewhere/Hidden.app", filepath.Join(p.beside, "x.app")} {
		got := session.Call(context.Background(), codemode.ToolApp, raw(addArgs(path)))
		text := got.JSON(codemode.JSONStyle{Compact: true})
		if got.IsTrue("ok") || strings.Contains(text, p.outside) || strings.Contains(text, p.beside) || strings.Contains(text, "Hidden") || strings.Contains(text, "elsewhere") {
			t.Fatalf("%s: %s", path, text)
		}
	}
	if got := lines(t, log); len(got) != 0 {
		t.Fatalf("ran %q", got)
	}
}

// Fold 1 of SEC-2821: with no home known no folder is a root (the home rule cannot be checked), and a server started with
// no HOME takes the account's own.
func TestNoHomeKnownMeansNoRoot(t *testing.T) {
	p := newPlace(t)
	makeApp(t, filepath.Join(p.beside, "Stolen.app"))
	for _, home := range []string{"", "relative/home"} {
		roots := NewBuildRoots(p.home, []string{p.project}, home)
		if len(roots.roots) != 0 {
			t.Fatalf("home %q: roots %v", home, roots.roots)
		}
		refused(t, roots, addArgs("secret/Stolen.app"), "there is no build folder")
		if err := CheckBuildRoot(p.project, home); err == nil || !strings.Contains(err.Error(), "home folder is unknown") {
			t.Fatalf("home %q: %v", home, err)
		}
	}
	account, err := user.Current()
	if err != nil {
		t.Skip("no account entry:", err)
	}
	if got := Home(func(string) string { return "" }); got != account.HomeDir {
		t.Fatalf("Home with no HOME: %q, want the account's %q", got, account.HomeDir)
	}
	if got := Home(func(string) string { return p.home }); got != p.home {
		t.Fatalf("Home: %q", got)
	}
}

// Fold 2 of SEC-2821: "nothing is there" only when the part of the path that exists is inside a root, reached without leaving
// the roots, so a link in a root that leads out says "outside" whether or not anything is at its far end.
func TestAMissingBuildIsToldMissingOnlyInsideTheRoots(t *testing.T) {
	p := newPlace(t)
	roots := p.roots()
	makeApp(t, filepath.Join(p.outside, "Exists.app"))
	mkdir(t, filepath.Join(p.project, "build"))
	symlink(t, p.outside, filepath.Join(p.project, "out"))                                  // a cloned repo's link out
	symlink(t, "/", filepath.Join(p.project, "top"))                                        // out -> /
	symlink(t, filepath.Join(p.outside, "gone", "x"), filepath.Join(p.project, "dangling")) // its far end is not there
	symlink(t, filepath.Join(p.project, "build"), filepath.Join(p.outside, "in"))           // outside, back into the root
	symlink(t, filepath.Join(p.outside, "in"), filepath.Join(p.project, "round"))           // out and back in
	symlink(t, "loop-b", filepath.Join(p.project, "loop-a"))                                // a loop
	symlink(t, "loop-a", filepath.Join(p.project, "loop-b"))
	symlink(t, "build", filepath.Join(p.project, "inner")) // a link that stays inside
	for _, path := range []string{"out/Exists.app/x.app", "out/Missing.app", "out/gone/Missing.app",
		"top" + p.outside + "/Missing.app", "top" + p.outside + "/Exists.app/Missing.app",
		"dangling/Missing.app", "round/Missing.app", "loop-a/Missing.app", filepath.Join(p.outside, "Missing.app")} {
		refused(t, roots, addArgs(path), "outside the build folders", p.outside)
	}
	for _, path := range []string{"build/Missing.app", "inner/Missing.app", "Missing.app", "build/a/b/Missing.app",
		filepath.Join(p.project, "build", "Missing.app")} {
		refused(t, roots, addArgs(path), "nothing is there")
	}
	// a root named through a link is the folder it led to when the session started: a path through the old name is followed
	via := filepath.Join(p.outside, "via")
	symlink(t, p.project, via)
	refused(t, NewBuildRoots(via, nil, p.home), addArgs(filepath.Join(via, "build", "Missing.app")), "nothing is there")
}

// Fold 3 of SEC-2821: inside a build the credential and version-control folders are refused at any depth (a working folder
// that is itself a .app hands over its .git and .ssh with `path: "."`), and plain files such as .env stay allowed.
func TestABuildHoldsNoDeniedFolder(t *testing.T) {
	p := newPlace(t)
	roots := p.roots()
	for _, c := range []struct{ entry, rule string }{
		{".git/config", "version-control folder (.git"},
		{"Frameworks/A/.SSH/id", "credential folder (.ssh"},
		{"x/.config/gh/hosts.yml", "credential folder (.config"},
	} {
		app := makeApp(t, filepath.Join(p.project, "deny", strings.ReplaceAll(c.entry, "/", "_"), "B.app"))
		write(t, filepath.Join(app, c.entry), "secret")
		refused(t, roots, addArgs(app), c.rule)
	}
	flutter := makeApp(t, filepath.Join(p.project, "flutter", "Runner.app"))
	write(t, filepath.Join(flutter, "Frameworks", "App.framework", "flutter_assets", ".env"), "API=1")
	write(t, filepath.Join(flutter, ".npmrc"), "x")
	accepted(t, roots, addArgs(flutter))

	project := makeApp(t, filepath.Join(p.home, "Proj.app"))
	proj := NewBuildRoots(project, nil, p.home)
	write(t, filepath.Join(project, ".env"), "API=1")
	if argv := accepted(t, proj, addArgs(".")); argv[2] != project {
		t.Fatalf("argv %v", argv)
	}
	write(t, filepath.Join(project, ".git", "config"), "[remote]")
	refused(t, proj, addArgs("."), "version-control folder (.git")

	for _, c := range []struct {
		rule    string
		entries []archEntry
	}{
		{"version-control folder (.git)", []archEntry{aFile("MyApp.app/Info.plist"), aFile("MyApp.app/.git/config")}},
		{"credential folder (.ssh)", []archEntry{aFile("MyApp.app/Info.plist"), aDir(".ssh/")}},
		{"credential folder (.kube)", []archEntry{aFile("MyApp.app/Info.plist"), aLink("MyApp.app/.Kube", "Info.plist")}},
	} {
		at := filepath.Join(p.project, "arch", strings.Fields(c.rule)[0])
		refused(t, roots, addArgs(makeZip(t, at+".zip", c.entries...)), c.rule)
		refused(t, roots, addArgs(makeTarGz(t, at+".tar.gz", c.entries...)), c.rule)
	}
	env := []archEntry{aFile("Runner.app/Info.plist"), aFile("Runner.app/flutter_assets/.env")}
	accepted(t, roots, addArgs(makeZip(t, filepath.Join(p.project, "env.zip"), env...)))
	accepted(t, roots, addArgs(makeTarGz(t, filepath.Join(p.project, "env.tar.gz"), env...)))
}

// A tar.gz `git archive` makes starts with a pax global header: metadata the box skips, so the front takes it too.
func TestATarWithAPaxGlobalHeaderIsTaken(t *testing.T) {
	p := newPlace(t)
	var buf bytes.Buffer
	gz := gzip.NewWriter(&buf)
	w := tar.NewWriter(gz)
	for _, h := range []*tar.Header{
		{Name: "pax_global_header", Typeflag: tar.TypeXGlobalHeader, PAXRecords: map[string]string{"comment": "0d22e0086"}, Format: tar.FormatPAX},
		{Name: "MyApp.app/", Typeflag: tar.TypeDir, Mode: 0o755},
	} {
		if err := w.WriteHeader(h); err != nil {
			t.Fatal(err)
		}
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}
	if err := gz.Close(); err != nil {
		t.Fatal(err)
	}
	archive := filepath.Join(p.project, "git.tar.gz")
	write(t, archive, buf.String())
	accepted(t, p.roots(), addArgs(archive))
}

// A --build-root that is no root now (DerivedData wiped) is left out and named in the refusals; the other roots still work.
func TestAnUnusableBuildRootIsNamedAndTheRestWork(t *testing.T) {
	p := newPlace(t)
	wiped := filepath.Join(p.outside, "DerivedData")
	roots := p.roots(wiped)
	app := makeApp(t, filepath.Join(p.project, "MyApp.app"))
	if argv := accepted(t, roots, addArgs("MyApp.app")); argv[2] != app {
		t.Fatalf("argv %v", argv)
	}
	r := refusedAs(t, roots, addArgs(filepath.Join(wiped, "MyApp.app")), "outside the build folders")
	if !strings.Contains(r.Message, "Not used: --build-root "+wiped+" (a build folder is an existing folder)") {
		t.Fatalf("the refusal does not name the unused root: %q", r.Message)
	}
}
