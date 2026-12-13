package callerio

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"compress/gzip"
	"io/fs"
	"net"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"

	"frostline/api/wire"
	"frostline/codemode"
)

// bplace is a person's machine for the add checks: a home folder holding a project (the agent's working folder), a folder
// beside the project that is not open, and a folder outside home.
type bplace struct {
	home, project, beside, outside string
}

func newBPlace(t *testing.T) bplace {
	t.Helper()
	top, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	p := bplace{home: filepath.Join(top, "home"), outside: filepath.Join(top, "elsewhere")}
	p.project, p.beside = filepath.Join(p.home, "proj"), filepath.Join(p.home, "secret")
	for _, dir := range []string{p.project, p.beside, p.outside} {
		bMkdir(t, dir)
	}
	return p
}

func (p bplace) folders() *codemode.Folders { return codemode.NewFolders(p.project, nil, p.home) }

func bMkdir(t *testing.T, dir string) {
	t.Helper()
	if err := os.MkdirAll(dir, 0o755); err != nil { //nolint:gosec // a test folder
		t.Fatal(err)
	}
}

func bWrite(t *testing.T, file, body string) {
	t.Helper()
	bMkdir(t, filepath.Dir(file))
	if err := os.WriteFile(file, []byte(body), 0o644); err != nil { //nolint:gosec // a test file
		t.Fatal(err)
	}
}

func bLink(t *testing.T, target, link string) {
	t.Helper()
	bMkdir(t, filepath.Dir(link))
	if err := os.Symlink(target, link); err != nil {
		t.Fatal(err)
	}
}

// bApp makes a small .app folder at dir and answers its path.
func bApp(t *testing.T, dir string) string {
	t.Helper()
	bWrite(t, filepath.Join(dir, "Info.plist"), "<plist/>")
	bWrite(t, filepath.Join(dir, "MyApp"), "binary")
	bWrite(t, filepath.Join(dir, "Frameworks", "A", "lib"), "lib")
	bLink(t, "A", filepath.Join(dir, "Frameworks", "Current"))
	bLink(t, "../Info.plist", filepath.Join(dir, "Frameworks", "plist"))
	return dir
}

// agentAdd runs the app tool's add of path as the upload does, closing what it opened; it answers the error.
func agentAdd(t *testing.T, folders *codemode.Folders, path string) error {
	t.Helper()
	bundle, file, err := agentSource(withPrivateRefusal(t.Context(), filepath.Base(path)), folders, path)
	if bundle != nil {
		bundle.Close()
	}
	if file != nil {
		_ = file.Close()
	}
	if err != nil && (bundle != nil || file != nil) {
		t.Fatalf("%s: refused (%v) and still opened what it refused", path, err)
	}
	return err
}

// buildRefused checks an add is refused with a message naming the rule and holding none of the leaks.
func buildRefused(t *testing.T, folders *codemode.Folders, path, rule string, leaks ...string) {
	t.Helper()
	err := agentAdd(t, folders, path)
	if err == nil {
		t.Fatalf("%s: accepted, want a refusal naming %q", path, rule)
	}
	if !strings.Contains(err.Error(), rule) {
		t.Fatalf("%s: %q, want it to name %q", path, err, rule)
	}
	for _, leak := range leaks {
		if leak != "" && strings.Contains(err.Error(), leak) {
			t.Fatalf("%s: the refusal %q echoes %q", path, err, leak)
		}
	}
}

func buildAccepted(t *testing.T, folders *codemode.Folders, path string) {
	t.Helper()
	if err := agentAdd(t, folders, path); err != nil {
		t.Fatalf("%s: %v", path, err)
	}
}

// AgentBuild's own rule: a .app folder, or a .zip or .tar.gz file.
func TestAnAgentAddTakesOnlyAnAppFolderOrAnArchiveFile(t *testing.T) {
	p := newBPlace(t)
	folders := p.folders()
	bWrite(t, filepath.Join(p.project, "MyApp.ipa"), "x")
	bMkdir(t, filepath.Join(p.project, "build"))
	bWrite(t, filepath.Join(p.project, "File.app"), "x")
	bMkdir(t, filepath.Join(p.project, "Dir.zip"))
	bMkdir(t, filepath.Join(p.project, "Dir.tar.gz"))
	for _, path := range []string{"MyApp.ipa", "build", "File.app", "Dir.zip", "Dir.tar.gz", "."} {
		if _, _, _, refusal := AgentBuild(folders, path); refusal == nil || !strings.Contains(refusal.Message, "a build is a .app folder, or a .zip or .tar.gz file") {
			t.Fatalf("%s: %v", path, refusal)
		}
		buildRefused(t, folders, path, "a build is a .app folder")
	}
	// a link to an archive is judged by what it resolves to
	bWrite(t, filepath.Join(p.project, "notes.txt"), "x")
	bLink(t, "notes.txt", filepath.Join(p.project, "Build.zip"))
	buildRefused(t, folders, "Build.zip", "a build is a .app folder")
	// the path rule is the folders' own
	buildRefused(t, folders, filepath.Join(p.outside, "Other.app"), "outside the folders", p.outside)
	app := bApp(t, filepath.Join(p.project, "build", "MyApp.app"))
	resolved, root, bundle, refusal := AgentBuild(folders, "build/MyApp.app")
	if refusal != nil || resolved != app || root != p.project || !bundle {
		t.Fatalf("%s %s %v %v", resolved, root, bundle, refusal)
	}
}

// The whole bundle is walked as it is sent, and nothing in it leads out or carries another file of the person's.
// The walk's own link check (checkLink, then a stat below the opened root) refuses most escapes first, in its words; the
// build tree's resolver adds the dangling link, which the walk leaves to the box.
func TestABundleIsWalkedWholeBeforeItIsSent(t *testing.T) {
	p := newBPlace(t)
	folders := p.folders()
	bWrite(t, filepath.Join(p.beside, "id_rsa.pem"), "secret")
	for _, c := range []struct {
		build func(app string)
		name  string
		rule  string
	}{
		{func(app string) { bLink(t, "/etc", filepath.Join(app, "l")) }, "absolute link", "must stay inside the app"},
		{func(app string) { bLink(t, "../../secret", filepath.Join(app, "Frameworks", "l")) }, "link out", "must stay inside the app"},
		{func(app string) { bLink(t, "..", filepath.Join(app, "l")) }, "link up", "must stay inside the app"},
		{func(app string) {
			bMkdir(t, filepath.Join(app, "x", "y"))
			bLink(t, "..", filepath.Join(app, "x", "l1"))
			bLink(t, "../l1/..", filepath.Join(app, "x", "y", "l2"))
		}, "composed escape", "path escapes from parent"},
		{func(app string) {
			bLink(t, "Frameworks/../..", filepath.Join(app, "a"))
			bLink(t, "a/secret", filepath.Join(app, "b"))
		}, "chained escape", "must stay inside the app"},
		{func(app string) { bLink(t, "Missing", filepath.Join(app, "l")) }, "dangling link", "points at nothing in the build"},
		{func(app string) { bLink(t, "Info.plist/.", filepath.Join(app, "l")) }, "link through a file", "not a directory"},
		{func(app string) {
			bLink(t, "b", filepath.Join(app, "a"))
			bLink(t, "a", filepath.Join(app, "b"))
		}, "link loop", "too many levels of symbolic links"},
		{func(app string) {
			if err := os.Link(filepath.Join(p.beside, "id_rsa.pem"), filepath.Join(app, "Resources.bin")); err != nil {
				t.Fatal(err)
			}
		}, "hard link", "has other hard links"},
	} {
		t.Run(c.name, func(t *testing.T) {
			app := bApp(t, filepath.Join(p.project, strings.ReplaceAll(c.name, " ", "-"), "MyApp.app"))
			c.build(app)
			buildRefused(t, folders, app, c.rule, p.beside, p.outside, "/etc", "secret")
		})
	}
	// links that stay inside pass, through other links too
	app := bApp(t, filepath.Join(p.project, "fine", "MyApp.app"))
	bLink(t, "Frameworks/Current/lib", filepath.Join(app, "lib"))
	bLink(t, "x/../Frameworks/./plist", filepath.Join(app, "plist"))
	bMkdir(t, filepath.Join(app, "x"))
	bLink(t, ".", filepath.Join(app, "self"))
	buildAccepted(t, folders, app)
}

// A fifo or a socket in a bundle refuses the whole add (a fifo would hold the upload; neither is a build's).
func TestABundleWithAFifoOrASocketIsRefused(t *testing.T) {
	p := newBPlace(t)
	folders := p.folders()
	fifo := bApp(t, filepath.Join(p.project, "fifo", "MyApp.app"))
	if err := syscall.Mkfifo(filepath.Join(fifo, "pipe"), 0o644); err != nil {
		t.Fatal(err)
	}
	buildRefused(t, folders, fifo, "is a fifo, socket or device")
	sock := bApp(t, filepath.Join(p.project, "s", "MyApp.app"))
	t.Chdir(sock) // bound by a relative name: the test's folder may be longer than sun_path allows
	listener, err := (&net.ListenConfig{}).Listen(t.Context(), "unix", "s")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	buildRefused(t, folders, sock, "is a fifo, socket or device")
}

// Inside a build the credential and version-control folders are refused at any depth (a working folder that is itself a .app
// hands over its .git and .ssh with `path: "."`), and plain files such as .env stay allowed.
func TestABuildHoldsNoDeniedFolder(t *testing.T) {
	p := newBPlace(t)
	folders := p.folders()
	for _, c := range []struct{ entry, rule string }{
		{".git/config", "version-control folder (.git"},
		{"Frameworks/A/.SSH/id", "credential folder (.ssh"},
		{"x/.config/gh/hosts.yml", "credential folder (.config"},
	} {
		app := bApp(t, filepath.Join(p.project, "deny", strings.ReplaceAll(c.entry, "/", "_"), "B.app"))
		bWrite(t, filepath.Join(app, c.entry), "secret")
		buildRefused(t, folders, app, c.rule)
	}
	flutter := bApp(t, filepath.Join(p.project, "flutter", "Runner.app"))
	bWrite(t, filepath.Join(flutter, "Frameworks", "App.framework", "flutter_assets", ".env"), "API=1")
	bWrite(t, filepath.Join(flutter, ".npmrc"), "x")
	buildAccepted(t, folders, flutter)

	project := bApp(t, filepath.Join(p.home, "Proj.app"))
	proj := codemode.NewFolders(project, nil, p.home)
	bWrite(t, filepath.Join(project, ".env"), "API=1")
	buildAccepted(t, proj, ".")
	bWrite(t, filepath.Join(project, ".git", "config"), "[remote]")
	buildRefused(t, proj, ".", "version-control folder (.git")

	for _, c := range []struct {
		rule    string
		entries []archEntry
	}{
		{"version-control folder (.git)", []archEntry{aFile("MyApp.app/Info.plist"), aFile("MyApp.app/.git/config")}},
		{"credential folder (.ssh)", []archEntry{aFile("MyApp.app/Info.plist"), aDir(".ssh/")}},
		{"credential folder (.kube)", []archEntry{aFile("MyApp.app/Info.plist"), aLink("MyApp.app/.Kube", "Info.plist")}},
	} {
		at := filepath.Join(p.project, "arch", strings.Fields(c.rule)[0]+c.rule[len(c.rule)-5:len(c.rule)-1])
		buildRefused(t, folders, makeZip(t, at+".zip", c.entries...), c.rule)
		buildRefused(t, folders, makeTarGz(t, at+".tar.gz", c.entries...), c.rule)
	}
	env := []archEntry{aFile("Runner.app/Info.plist"), aFile("Runner.app/flutter_assets/.env")}
	buildAccepted(t, folders, makeZip(t, filepath.Join(p.project, "env.zip"), env...))
	buildAccepted(t, folders, makeTarGz(t, filepath.Join(p.project, "env.tar.gz"), env...))
}

// archEntry is one entry of a test archive.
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
	bWrite(t, at, buf.String())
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
	bWrite(t, at, buf.String())
	return at
}

// An archive is scanned whole through the descriptor that is sent.
func TestAnArchiveIsScannedWholeBeforeItIsSent(t *testing.T) {
	p := newBPlace(t)
	folders := p.folders()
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
				buildRefused(t, folders, at, c.rule, "/etc", "secret")
			})
		}
	}
	buildAccepted(t, folders, makeZip(t, filepath.Join(p.project, "Good.zip"), good...))
	buildAccepted(t, folders, makeTarGz(t, filepath.Join(p.project, "Good.tar.gz"), good...))
	// zip names whose folders are only implied pass
	buildAccepted(t, folders, makeZip(t, filepath.Join(p.project, "Implied.zip"), aFile("MyApp.app/Info.plist"), aLink("MyApp.app/l", "Info.plist")))
	// the format is read as the box reads it: what starts with PK is a zip whatever its name, so a good zip named .tar.gz is
	// scanned as the zip the box unpacks, and taken; a .zip that is not one is refused
	zipped := makeZip(t, filepath.Join(p.project, "z.zip"), good...)
	data, err := os.ReadFile(zipped) //nolint:gosec // the test's own file
	if err != nil {
		t.Fatal(err)
	}
	bWrite(t, filepath.Join(p.project, "Polyglot.tar.gz"), string(data))
	buildAccepted(t, folders, "Polyglot.tar.gz")
	bWrite(t, filepath.Join(p.project, "Plain.zip"), "not a zip")
	buildRefused(t, folders, "Plain.zip", "cannot be read as a zip")
	bWrite(t, filepath.Join(p.project, "Plain.tar.gz"), "not a tar")
	buildRefused(t, folders, "Plain.tar.gz", "cannot be read as a tar")
	// an archive with other hard links may be another file of the person's
	if err := os.Link(zipped, filepath.Join(p.project, "Linked.zip")); err != nil {
		t.Fatal(err)
	}
	buildRefused(t, folders, "Linked.zip", "has other hard links")
}

func TestAnArchiveBeyondTheCapsIsRefused(t *testing.T) {
	p := newBPlace(t)
	folders := p.folders()
	entries := []archEntry{aFile("MyApp.app/a"), aFile("MyApp.app/b"), aFile("MyApp.app/c/d")}
	z := makeZip(t, filepath.Join(p.project, "Caps.zip"), entries...)
	g := makeTarGz(t, filepath.Join(p.project, "Caps.tar.gz"), entries...)
	buildAccepted(t, folders, z)
	buildAccepted(t, folders, g)
	saved := addLimits
	t.Cleanup(func() { addLimits = saved })
	for _, c := range []struct {
		set  func()
		rule string
	}{
		{func() { addLimits.entries = 2 }, "has more entries than 2"},
		{func() { addLimits.depth = 2 }, "is deeper, in folders, than 2"},
		{func() { addLimits.bytes = 2 }, "unpacks to more bytes than 2"},
	} {
		addLimits = saved
		c.set()
		buildRefused(t, folders, z, c.rule)
		buildRefused(t, folders, g, c.rule)
	}
}

// A tar.gz `git archive` makes starts with a pax global header: metadata the box skips, so the upload takes it too.
func TestATarWithAPaxGlobalHeaderIsTaken(t *testing.T) {
	p := newBPlace(t)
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
	bWrite(t, archive, buf.String())
	buildAccepted(t, p.folders(), archive)
}

// The check-then-upload race the security read measured: the session accepted build/My.app, then `build` was
// swapped for a link to an outside folder holding a My.app. The upload checks the path again and opens the build below its
// folder's own root, so it refuses and sends nothing.
func TestTheUploadRefusesABuildSwappedOutAfterTheSessionsCheck(t *testing.T) {
	p := newBPlace(t)
	folders := p.folders()
	build := filepath.Join(p.project, "build")
	bApp(t, filepath.Join(build, "My.app"))
	outApp := bApp(t, filepath.Join(p.outside, "build", "My.app"))
	bWrite(t, filepath.Join(outApp, "stolen.txt"), "OUTSIDE-SECRET")
	if _, _, _, refusal := AgentBuild(folders, "build/My.app"); refusal != nil {
		t.Fatal(refusal)
	}
	if err := os.Rename(build, build+".old"); err != nil {
		t.Fatal(err)
	}
	bLink(t, filepath.Join(p.outside, "build"), build)
	buildRefused(t, folders, filepath.Join(build, "My.app"), "outside the folders", p.outside)
	// and the archive alike
	if err := os.Remove(build); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(build+".old", build); err != nil {
		t.Fatal(err)
	}
	good := []archEntry{aFile("My.app/Info.plist")}
	archive := makeZip(t, filepath.Join(build, "My.zip"), good...)
	makeZip(t, filepath.Join(p.outside, "build2", "My.zip"), good...)
	if _, _, _, refusal := AgentBuild(folders, archive); refusal != nil {
		t.Fatal(refusal)
	}
	if err := os.Rename(build, build+".old"); err != nil {
		t.Fatal(err)
	}
	bLink(t, filepath.Join(p.outside, "build2"), build)
	buildRefused(t, folders, archive, "outside the folders", p.outside)
}

// A person's own add (no folders) is checked by the same walk and scan: a hard-linked file or a .git folder in the bundle,
// and a hard-linked archive, are refused before anything is sent.
func TestAPersonsOwnAddIsCheckedByTheSameRules(t *testing.T) {
	p := newBPlace(t)
	bWrite(t, filepath.Join(p.beside, "id_rsa.pem"), "secret")
	linked := bApp(t, filepath.Join(p.project, "linked", "My.app"))
	if err := os.Link(filepath.Join(p.beside, "id_rsa.pem"), filepath.Join(linked, "Resources.bin")); err != nil {
		t.Fatal(err)
	}
	git := bApp(t, filepath.Join(p.project, "git", "My.app"))
	bWrite(t, filepath.Join(git, ".git", "config"), "[remote]")
	for app, rule := range map[string]string{linked: "has other hard links", git: "version-control folder (.git"} {
		b, err := PrepareBundle(withPrivateRefusal(t.Context(), "My.app"), app, "")
		if b != nil {
			b.Close()
		}
		if err == nil || !strings.Contains(err.Error(), rule) {
			t.Fatalf("%s: %v, want %q", app, err, rule)
		}
	}
	// a person's other trees are not builds: a non-add walk leaves the rules out
	b, err := PrepareBundle(t.Context(), git, "")
	if err != nil {
		t.Fatalf("a plain folder: %v", err)
	}
	b.Close()

	grammar := addGrammar(t)
	zipped := makeZip(t, filepath.Join(p.project, "z.zip"), aFile("My.app/Info.plist"))
	archive := filepath.Join(p.project, "Linked.zip")
	if err := os.Link(zipped, archive); err != nil {
		t.Fatal(err)
	}
	if tr, err := PrepareRemote(t.Context(), grammar, addArgs(t, map[string]any{"source": archive}), ""); err == nil || !strings.Contains(err.Error(), "has other hard links") {
		if tr != nil {
			tr.Close()
		}
		t.Fatalf("a hard-linked archive: %v", err)
	}
	bad := makeZip(t, filepath.Join(p.project, "Out.zip"), aFile("My.app/Info.plist"), aLink("My.app/l", "/etc"))
	if tr, err := PrepareRemote(t.Context(), grammar, addArgs(t, map[string]any{"source": bad}), ""); err == nil || !strings.Contains(err.Error(), "leads outside the build") {
		if tr != nil {
			tr.Close()
		}
		t.Fatalf("an archive link out: %v", err)
	}
}

// The front's own `app add`, run by the app tool with the session's folders in FoldersEnv, applies them: an outside build is
// refused in the folders' words, an inside one is sent as one bundle.
func TestAnAddWithTheSessionsFoldersReadsOnlyInsideThem(t *testing.T) {
	p := newBPlace(t)
	folders := p.folders()
	t.Setenv(codemode.FoldersEnv, codemode.FoldersOf(folders))
	grammar := addGrammar(t)
	outside := bApp(t, filepath.Join(p.outside, "Other.app"))
	tr, err := PrepareRemote(t.Context(), grammar, addArgs(t, map[string]any{"source": outside}), "")
	if err == nil || !strings.Contains(err.Error(), "outside the folders") || strings.Contains(err.Error(), p.outside) {
		if tr != nil {
			tr.Close()
		}
		t.Fatalf("outside: %v", err)
	}
	// missing outside is "outside" too: no stock "no file or folder at" that would tell
	if gone, goneErr := PrepareRemote(t.Context(), grammar, addArgs(t, map[string]any{"source": filepath.Join(p.outside, "Gone.app")}), ""); goneErr == nil ||
		!strings.Contains(goneErr.Error(), "outside the folders") {
		if gone != nil {
			gone.Close()
		}
		t.Fatalf("missing outside: %v", goneErr)
	}
	inside := bApp(t, filepath.Join(p.project, "build", "MyApp.app"))
	tr, err = PrepareRemote(t.Context(), grammar, addArgs(t, map[string]any{"source": inside}), "")
	if err != nil {
		t.Fatal(err)
	}
	defer tr.Close()
	if len(tr.Specs) != 1 || tr.Specs[0] != (wire.FDSpec{Name: "source", Kind: wire.FDInDir}) || tr.Bundles[0] == nil {
		t.Fatalf("inside: %+v", tr.Specs)
	}
	// with no folder at all nothing is read
	t.Setenv(codemode.FoldersEnv, codemode.FoldersOf(&codemode.Folders{}))
	if tr, err := PrepareRemote(t.Context(), grammar, addArgs(t, map[string]any{"source": inside}), ""); err == nil {
		tr.Close()
		t.Fatal("an add with no folders read the build")
	}
}

// The send reopens each bundle file by name when its upload worker takes it, minutes after the walk for a big build (SEC-2842
// R1). A file swapped since it was hashed, for a same-size hard link to a file outside the folders or for a same-size file
// renamed in, is not the file that was hashed; a file given a second name since is not a one-name file. The add is refused
// there, before a byte of it is read.
func TestABundleFileSwappedAfterItsHashIsNotSent(t *testing.T) {
	for _, swap := range []string{"hard link out", "rename in", "second name"} {
		t.Run(swap, func(t *testing.T) {
			p := newBPlace(t)
			app := bApp(t, filepath.Join(p.project, "build", "My.app"))
			res := filepath.Join(app, "Res.bin")
			bWrite(t, res, "AAAAAAAAAA")
			b, file, err := agentSource(withPrivateRefusal(t.Context(), "My.app"), p.folders(), app)
			if err != nil || file != nil || b == nil {
				t.Fatalf("the add: %v", err)
			}
			defer b.Close()
			var hashed BundleFile
			for _, f := range b.Files {
				if f.Path == "Res.bin" {
					hashed = f
				}
			}
			if hashed.Path == "" {
				t.Fatal("Res.bin is not a file of the bundle")
			}
			switch swap {
			case "hard link out":
				secret := filepath.Join(p.beside, "token.txt")
				bWrite(t, secret, "SECRET-123")
				if err = os.Remove(res); err != nil {
					t.Fatal(err)
				}
				if err = os.Link(secret, res); err != nil {
					t.Fatal(err)
				}
			case "rename in":
				bWrite(t, res+".new", "BBBBBBBBBB")
				if err = os.Rename(res+".new", res); err != nil {
					t.Fatal(err)
				}
			case "second name":
				if err = os.Link(res, filepath.Join(p.outside, "Res.bin")); err != nil {
					t.Fatal(err)
				}
			}
			sent, err := b.Open(t.Context(), hashed)
			if err == nil {
				_ = sent.Close()
				t.Fatal("the swapped file is opened to be sent")
			}
			if !strings.Contains(err.Error(), "the build changed while it was read") || strings.Contains(err.Error(), "SECRET") {
				t.Fatalf("refused as %q", err)
			}
		})
	}
	// an untouched file is sent
	p := newBPlace(t)
	app := bApp(t, filepath.Join(p.project, "build", "My.app"))
	b, _, err := agentSource(withPrivateRefusal(t.Context(), "My.app"), p.folders(), app)
	if err != nil || b == nil {
		t.Fatal(err)
	}
	defer b.Close()
	for _, f := range b.Files {
		sent, openErr := b.Open(t.Context(), f)
		if openErr != nil {
			t.Fatalf("%s: %v", f.Path, openErr)
		}
		_ = sent.Close()
	}
}

// Between the path check and the open, the folder the build is in is swapped for a link to an outside folder holding the same
// names. The build is opened below its folder's own root, which does not follow the link out, so the add is refused, for a
// bundle and for an archive alike.
func TestABuildIsOpenedBelowItsFoldersOwnRoot(t *testing.T) {
	p := newBPlace(t)
	folders := p.folders()
	build := filepath.Join(p.project, "build")
	app := bApp(t, filepath.Join(build, "My.app"))
	archive := makeZip(t, filepath.Join(build, "My.zip"), aFile("My.app/Info.plist"))
	outApp := bApp(t, filepath.Join(p.outside, "build", "My.app"))
	bWrite(t, filepath.Join(outApp, "stolen.txt"), "OUTSIDE-SECRET")
	makeZip(t, filepath.Join(p.outside, "build", "My.zip"), aFile("My.app/stolen.txt"))
	swapped := false
	afterResolve = func(string) {
		if err := os.Rename(build, build+".old"); err != nil {
			t.Fatal(err)
		}
		bLink(t, filepath.Join(p.outside, "build"), build)
		swapped = true
	}
	t.Cleanup(func() { afterResolve = func(string) {} })
	for _, given := range []string{app, archive} {
		swapped = false
		buildRefused(t, folders, given, "the build changed while it was read", p.outside)
		if !swapped {
			t.Fatalf("%s: the swap did not run", given)
		}
		if err := os.Remove(build); err != nil {
			t.Fatal(err)
		}
		if err := os.Rename(build+".old", build); err != nil {
			t.Fatal(err)
		}
	}
}
