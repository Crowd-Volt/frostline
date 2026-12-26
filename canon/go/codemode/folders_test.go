package codemode

import (
	"encoding/json"
	"errors"
	"os"
	"os/user"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
)

// place is a person's machine: a home folder holding a project (the agent's working folder), a folder beside the project
// that is not open, and a folder outside home.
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

func (p place) folders(extra ...string) *Folders { return NewFolders(p.project, extra, p.home) }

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

// resolved checks a path resolves, answering its resolved path.
func resolved(t *testing.T, f *Folders, given string) string {
	t.Helper()
	path, _, refusal := f.Resolve(given)
	if refusal != nil {
		t.Fatalf("%s: %v", given, refusal)
	}
	return path
}

// refusedAs checks a path is refused with a message naming the rule and holding none of the leaks.
func refusedAs(t *testing.T, f *Folders, given, rule string, leaks ...string) *FolderRefusal {
	t.Helper()
	path, _, refusal := f.Resolve(given)
	if refusal == nil {
		t.Fatalf("%s: resolved to %s, want a refusal naming %q", given, path, rule)
	}
	if !strings.Contains(refusal.Message, rule) {
		t.Fatalf("%s: %q, want it to name %q", given, refusal.Message, rule)
	}
	for _, leak := range leaks {
		if leak != "" && (strings.Contains(refusal.Message, leak) || strings.Contains(strings.Join(refusal.Step.Said("").Lines(), " "), leak)) {
			t.Fatalf("%s: the refusal %q echoes %q", given, refusal.Message, leak)
		}
	}
	return refusal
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
		got[d.Name] = d.Kind
	}
	if len(got) != len(want) || len(deniedNames) != len(want) {
		t.Fatalf("deny-list %v, want %v", got, want)
	}
	for name, kind := range want {
		if got[name] != kind {
			t.Errorf("%s: %q, want %q", name, got[name], kind)
		}
		// inside a build only the folder kinds count
		if d, found := DeniedIn("a/"+name+"/b", true); found != strings.HasSuffix(kind, " folder") {
			t.Errorf("%s inside a build: denied %v (%v)", name, found, d)
		}
	}
	for _, allowed := range []string{".build", "DerivedData", "Build", ".github", "git", ".sshkeys", ".envrc"} {
		if d, found := DeniedIn("a/"+allowed+"/b", false); found {
			t.Errorf("%s denied as %v", allowed, d)
		}
	}
	// case folding as APFS does: the Kelvin sign and the long s fold to k and s
	for _, folded := range []string{".Kube", ".ſsh", ".GIT"} {
		if _, found := DeniedIn("a/"+folded, false); !found {
			t.Errorf("%q passed", folded)
		}
	}
}

// A path is read only inside a folder, and never through a denied name.
func TestAPathIsReadOnlyInsideTheFolders(t *testing.T) {
	p := newPlace(t)
	f := p.folders()
	good := filepath.Join(p.project, "build", "MyApp.app")
	mkdir(t, good)
	if got := resolved(t, f, "build/MyApp.app"); got != good {
		t.Fatalf("resolved %s", got)
	}
	outside := filepath.Join(p.outside, "Other.app")
	mkdir(t, outside)
	r := refusedAs(t, f, outside, "the path is outside the folders open to this agent", outside, p.outside)
	// first what the agent can do in the same session; no agent restarts itself or opens a folder to itself
	said := r.Step.Said("")
	if !strings.Contains(r.Message, p.project) || strings.Contains(r.Message, "restart") || said.Next != "" ||
		!strings.HasPrefix(said.Hint, "put it under "+p.project+" and give that path; only a person opens another folder") || r.Missing || r.Denied {
		t.Fatalf("the refusal does not list the folders and the way on: %+v", r)
	}
	if r = refusedAs(t, f, ".git/x.app", "a path cannot go through a version-control folder"); !r.Denied || strings.Contains(r.Step.Said("").Hint, "put it") {
		t.Fatalf("a name that no agent reads through is moved: %+v", r)
	}
	if _, _, none := (&Folders{}).Resolve(outside); none == nil || !strings.HasPrefix(none.Step.Said("").Hint, "only a person opens another folder") {
		t.Fatalf("no folder is open: %+v", none)
	}
	// .. that leaves the folder, to one beside it in home
	mkdir(t, filepath.Join(p.beside, "Beside.app"))
	_ = refusedAs(t, f, "../secret/Beside.app", "outside the folders", p.beside, "../secret")
	// a link in the path that resolves outside
	symlink(t, p.outside, filepath.Join(p.project, "out"))
	_ = refusedAs(t, f, "out/Other.app", "outside the folders", outside, p.outside)
	// /proc/self/root names the same file outside
	_ = refusedAs(t, f, "/proc/self/root"+outside, "outside the folders", p.outside)
	// ~ is no home: a literal folder name below the working folder
	_ = refusedAs(t, f, "~/x.app", "nothing is there")
}

func TestEveryDeniedNameIsRefusedAtAnyDepth(t *testing.T) {
	p := newPlace(t)
	f := p.folders()
	for _, c := range []struct{ path, rule string }{
		{"sub/.git/build/MyApp.app", "version-control folder (.git)"},
		{"deep/er/.ssh/MyApp.app", "credential folder (.ssh)"},
		{"x/.SSH/MyApp.app", "credential folder (.ssh)"},
		{".config/MyApp.app", "credential folder (.config)"},
		{"creds/.netrc/MyApp.app", "credential file (.netrc)"},
		{"y/.Env/MyApp.app", "credential file (.env)"},
		{"never/made/.aws/x", "credential folder (.aws)"}, // before anything is looked at
	} {
		if !strings.HasPrefix(c.path, "never/") {
			mkdir(t, filepath.Join(p.project, c.path))
		}
		_ = refusedAs(t, f, c.path, "a path cannot go through a "+c.rule)
	}
	// a name as given, even when the link through it leads back into the folder
	mkdir(t, filepath.Join(p.project, "real", "MyApp.app"))
	symlink(t, filepath.Join(p.project, "real"), filepath.Join(p.project, ".aws"))
	_ = refusedAs(t, f, ".aws/MyApp.app", "credential folder (.aws)")
	// a name the path resolves through below its folder, reached by a link that does not show it
	mkdir(t, filepath.Join(p.project, ".kube", "Hidden.app"))
	symlink(t, filepath.Join(p.project, ".kube", "Hidden.app"), filepath.Join(p.project, "Shown.app"))
	_ = refusedAs(t, f, "Shown.app", "credential folder (.kube)")
	// a build dot-folder is a build folder
	app := filepath.Join(p.project, ".build", "debug", "MyApp.app")
	mkdir(t, app)
	if got := resolved(t, f, ".build/debug/MyApp.app"); got != app {
		t.Fatalf("resolved %s", got)
	}
}

func TestAnAgentStartedInHomeOrAtTheTopHasNoDefaultFolder(t *testing.T) {
	p := newPlace(t)
	app := filepath.Join(p.project, "MyApp.app")
	mkdir(t, app)
	for _, workdir := range []string{p.home, "/"} {
		f := NewFolders(workdir, nil, p.home)
		if len(f.roots) != 0 {
			t.Fatalf("%s: folders %v", workdir, f.roots)
		}
		r := refusedAs(t, f, app, "No folder of this machine is open to this agent", p.home+"/")
		if !strings.Contains(r.Message, "The agent's working folder is not one") || !strings.Contains(r.Step.Said("").Hint, "--folder DIR") {
			t.Fatalf("%+v", r)
		}
	}
	if r := refusedAs(t, NewFolders(p.home, nil, p.home), "proj/MyApp.app", "no folder"); !strings.Contains(r.Message, "home folder") {
		t.Fatalf("the refusal does not say the working folder is home: %q", r.Message)
	}
	// a folder named at install works from there
	f := NewFolders(p.home, []string{p.project}, p.home)
	if got := resolved(t, f, app); got != app {
		t.Fatalf("resolved %s", got)
	}
	if got := resolved(t, f, "proj/MyApp.app"); got != app {
		t.Fatalf("relative to home, inside the extra folder: %s", got)
	}
}

// An extra folder works; one that is none now (DerivedData wiped) is left out and named in the refusals.
func TestAnExtraFolderWorksAndAnUnfitOneIsNamed(t *testing.T) {
	p := newPlace(t)
	app := filepath.Join(p.outside, "Other.app")
	mkdir(t, app)
	wiped := filepath.Join(p.outside, "missing")
	f := p.folders(p.outside, p.home, "/", "relative/dir", wiped)
	if !slices.Equal(f.roots, []string{p.project, p.outside}) {
		t.Fatalf("folders %v", f.roots)
	}
	if got := resolved(t, f, app); got != app {
		t.Fatalf("resolved %s", got)
	}
	r := refusedAs(t, NewFolders(p.project, []string{wiped}, p.home), filepath.Join(wiped, "MyApp.app"), "outside the folders")
	if !strings.Contains(r.Message, "Not used: --folder "+wiped+" (a folder for the agent is an existing folder)") {
		t.Fatalf("the refusal does not name the unused folder: %q", r.Message)
	}
}

func TestCheckFolder(t *testing.T) {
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
		err := CheckFolder(c.dir, p.home)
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
		if err := CheckFolder(dir, p.home); err != nil {
			t.Errorf("%s: %v", dir, err)
		}
	}
}

// With no home known no folder is open (the home rule cannot be checked), and a server started with no HOME takes the
// account's own.
func TestNoHomeKnownMeansNoFolder(t *testing.T) {
	p := newPlace(t)
	mkdir(t, filepath.Join(p.beside, "Stolen.app"))
	for _, home := range []string{"", "relative/home"} {
		f := NewFolders(p.home, []string{p.project}, home)
		if len(f.roots) != 0 {
			t.Fatalf("home %q: folders %v", home, f.roots)
		}
		_ = refusedAs(t, f, "secret/Stolen.app", "No folder of this machine is open")
		if err := CheckFolder(p.project, home); err == nil || !strings.Contains(err.Error(), "home folder is unknown") {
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

// "nothing is there" only when the part of the path that exists is inside a folder, reached without leaving the folders, so a
// link in a folder that leads out says "outside" whether or not anything is at its far end.
func TestAMissingPathIsToldMissingOnlyInsideTheFolders(t *testing.T) {
	p := newPlace(t)
	f := p.folders()
	mkdir(t, filepath.Join(p.outside, "Exists.app"))
	mkdir(t, filepath.Join(p.project, "build"))
	symlink(t, p.outside, filepath.Join(p.project, "out"))                                  // a cloned repo's link out
	symlink(t, "/", filepath.Join(p.project, "top"))                                        // out -> /
	symlink(t, filepath.Join(p.outside, "gone", "x"), filepath.Join(p.project, "dangling")) // its far end is not there
	symlink(t, filepath.Join(p.project, "build"), filepath.Join(p.outside, "in"))           // outside, back into the folder
	symlink(t, filepath.Join(p.outside, "in"), filepath.Join(p.project, "round"))           // out and back in
	symlink(t, "loop-b", filepath.Join(p.project, "loop-a"))                                // a loop
	symlink(t, "loop-a", filepath.Join(p.project, "loop-b"))
	symlink(t, "build", filepath.Join(p.project, "inner")) // a link that stays inside
	for _, path := range []string{"out/Exists.app/x.app", "out/Missing.app", "out/gone/Missing.app",
		"top" + p.outside + "/Missing.app", "top" + p.outside + "/Exists.app/Missing.app",
		"dangling/Missing.app", "round/Missing.app", "loop-a/Missing.app", filepath.Join(p.outside, "Missing.app")} {
		if r := refusedAs(t, f, path, "the path is outside the folders open to this agent", p.outside); r.Missing {
			t.Fatalf("%s: told missing", path)
		}
	}
	for _, path := range []string{"build/Missing.app", "inner/Missing.app", "Missing.app", "build/a/b/Missing.app",
		filepath.Join(p.project, "build", "Missing.app")} {
		if r := refusedAs(t, f, path, "nothing is there"); !r.Missing {
			t.Fatalf("%s: not marked missing", path)
		}
	}
	// a folder named through a link is the folder it led to when the session started: a path through the old name is followed
	via := filepath.Join(p.outside, "via")
	symlink(t, p.project, via)
	_ = refusedAs(t, NewFolders(via, nil, p.home), filepath.Join(via, "build", "Missing.app"), "nothing is there")
}

// What Resolve answered is opened below its folder's own root: a path part swapped for a link out after the check makes the
// open fail, and never reads outside.
func TestAnOpenBelowTheFolderRefusesALinkSwappedInAfterTheCheck(t *testing.T) {
	p := newPlace(t)
	f := p.folders()
	build := filepath.Join(p.project, "build")
	write(t, filepath.Join(build, "My.app", "Info.plist"), "inside")
	write(t, filepath.Join(build, "check.ts"), "inside")
	write(t, filepath.Join(p.outside, "build", "My.app", "Info.plist"), "OUTSIDE")
	write(t, filepath.Join(p.outside, "build", "check.ts"), "OUTSIDE")
	app, appRoot, refusal := f.Resolve("build/My.app")
	if refusal != nil {
		t.Fatal(refusal)
	}
	file, fileRoot, refusal := f.Resolve("build/check.ts")
	if refusal != nil {
		t.Fatal(refusal)
	}
	// before the swap both open
	opened, err := OpenRoot(appRoot, app)
	if err != nil {
		t.Fatal(err)
	}
	_ = opened.Close()
	plain, err := OpenFile(fileRoot, file, syscall.O_NONBLOCK)
	if err != nil {
		t.Fatal(err)
	}
	_ = plain.Close()
	if renameErr := os.Rename(build, build+".old"); renameErr != nil {
		t.Fatal(renameErr)
	}
	symlink(t, filepath.Join(p.outside, "build"), build)
	if opened, openErr := OpenRoot(appRoot, app); openErr == nil {
		data, _ := opened.ReadFile("Info.plist")
		_ = opened.Close()
		t.Fatalf("the swapped folder opened, reading %q", data)
	}
	if swapped, openErr := OpenFile(fileRoot, file, syscall.O_NONBLOCK); openErr == nil {
		_ = swapped.Close()
		t.Fatal("the swapped file opened")
	}
	// the working folder itself as the build
	top, err := OpenRoot(p.project, p.project)
	if err != nil {
		t.Fatal(err)
	}
	_ = top.Close()
}

// OpenFile answers only a regular file with one link, without blocking on a fifo.
func TestOpenFileTakesOnlyARegularFileWithOneLink(t *testing.T) {
	p := newPlace(t)
	secret := filepath.Join(p.outside, "secret")
	write(t, secret, "secret")
	linked := filepath.Join(p.project, "linked.ts")
	if err := os.Link(secret, linked); err != nil {
		t.Fatal(err)
	}
	fifo := filepath.Join(p.project, "pipe.ts")
	if err := syscall.Mkfifo(fifo, 0o600); err != nil {
		t.Fatal(err)
	}
	folder := filepath.Join(p.project, "folder.ts")
	mkdir(t, folder)
	for path, want := range map[string]error{linked: ErrHardLinked, fifo: ErrNotRegular, folder: ErrNotRegular} {
		file, err := OpenFile(p.project, path, syscall.O_NONBLOCK)
		if file != nil {
			_ = file.Close()
		}
		if !errors.Is(err, want) {
			t.Errorf("%s: %v, want %v", filepath.Base(path), err, want)
		}
	}
	write(t, filepath.Join(p.project, "plain.ts"), "x")
	file, err := OpenFile(p.project, filepath.Join(p.project, "plain.ts"), syscall.O_NONBLOCK)
	if err != nil {
		t.Fatal(err)
	}
	_ = file.Close()
}

// The folders travel to the upload as FoldersEnv: the resolved folders, each checked by the folder rule again; "" is a
// person's own add, and a value that is not the session's encoding opens nothing.
func TestTheFoldersTravelToTheUpload(t *testing.T) {
	p := newPlace(t)
	t.Setenv("HOME", p.home)
	f := p.folders(p.outside)
	again := FoldersFrom(FoldersOf(f))
	if again == nil || !slices.Equal(again.roots, f.roots) {
		t.Fatalf("round trip %v, want %v", again, f.roots)
	}
	mkdir(t, filepath.Join(p.outside, "Other.app"))
	resolved(t, again, filepath.Join(p.outside, "Other.app"))
	_ = refusedAs(t, again, p.beside, "outside the folders")
	_ = refusedAs(t, again, "relative.app", "relative path needs the agent's working folder")
	if FoldersFrom("") != nil {
		t.Fatal(`"" carries folders`)
	}
	mkdir(t, filepath.Join(p.outside, ".git"))
	if err := os.Symlink(p.outside, filepath.Join(p.project, "link")); err != nil {
		t.Fatal(err)
	}
	unchecked, err := json.Marshal([]string{p.home, filepath.Dir(p.home), filepath.Join(p.outside, ".git"), filepath.Join(p.project, "link"), filepath.Join(p.outside, "gone")})
	if err != nil {
		t.Fatal(err)
	}
	for _, value := range []string{"garbage", "null", `["relative", "/", "/a/../b"]`, "{}", string(unchecked)} {
		none := FoldersFrom(value)
		if none == nil {
			t.Fatalf("%q: nil, a person's own add", value)
		}
		_ = refusedAs(t, none, p.project, "No folder of this machine is open")
	}
	got := FoldersOf(&Folders{})
	if back := FoldersFrom(got); back == nil || len(back.roots) != 0 {
		t.Fatalf("no folders travel as %q", got)
	}
}
