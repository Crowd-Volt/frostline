package machine

import (
	"context"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/cli/remote"
	"frostline/codemode"
)

// The path rule is codemode.Folders' (codemode/folders_test.go) and the build's check is the upload's (cli/callerio
// add_check_test.go); the tool owns its arguments, the session's cap, what it hands the upload and what the agent sees.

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

func (p place) folders(extra ...string) *codemode.Folders {
	return codemode.NewFolders(p.project, extra, p.home)
}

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

// refusedAs checks an add is refused with a message naming the rule and holding none of the leaks.
func refusedAs(t *testing.T, folders *codemode.Folders, args map[string]any, rule string, leaks ...string) *Refusal {
	t.Helper()
	argv, refusal := addArgv(folders, args)
	if refusal == nil {
		t.Fatalf("%v: ran %v, want a refusal naming %q", args, argv, rule)
	}
	if !strings.Contains(refusal.Message, rule) {
		t.Fatalf("%v: %q, want it to name %q", args, refusal.Message, rule)
	}
	for _, leak := range leaks {
		if leak != "" && (strings.Contains(refusal.Message, leak) || strings.Contains(strings.Join(refusal.Next.Said("").Lines(), " "), leak)) {
			t.Fatalf("%v: the refusal %q echoes %q", args, refusal.Message, leak)
		}
	}
	return refusal
}

func accepted(t *testing.T, folders *codemode.Folders, args map[string]any) []string {
	t.Helper()
	argv, refusal := addArgv(folders, args)
	if refusal != nil {
		t.Fatalf("%v: %v", args, refusal)
	}
	return argv
}

// Only action, path and name; a name the registry can hold; no device.
func TestAddTakesOnlyItsOwnArguments(t *testing.T) {
	p := newPlace(t)
	folders := p.folders()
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
		{addArgs("a\x00.app"), "path is the build to add"},
		{addArgs(strings.Repeat("a", 4097) + ".app"), "path is the build to add"},
		{map[string]any{"action": "add", "path": number("1")}, "path is a string"},
		{addArgs(app, "name", ".hidden"), "cannot start with a dot"},
		{addArgs(app, "name", "a/b/c"), "app alias or MEMBER/ALIAS"},
		{addArgs(app, "name", "--force"), "cannot start with -"},
		{addArgs(app, "name", number("3")), "name is a string"},
	} {
		_ = refusedAs(t, folders, c.args, c.rule)
	}
	if argv := accepted(t, folders, addArgs("MyApp.app", "name", "Shell")); !slices.Equal(argv, []string{"app", "add", app, "--name", "Shell", "--json"}) {
		t.Fatalf("argv %v", argv)
	}
}

// The session words a path refusal itself (callerio.AgentBuild, the upload's own rule): the agent's own way on first, then the person's.
func TestAPathRefusalSaysTheWayOn(t *testing.T) {
	p := newPlace(t)
	folders := p.folders()
	outside := makeApp(t, filepath.Join(p.outside, "Other.app"))
	r := refusedAs(t, folders, addArgs(outside), "app add refused: the path is outside the folders open to this agent", outside, p.outside)
	if said := r.Next.Said(""); !strings.Contains(r.Message, p.project) || said.Next != "" || !strings.HasPrefix(said.Hint, "put it under "+p.project) ||
		!strings.Contains(said.Hint, "mcp install --folder") {
		t.Fatalf("%+v", r)
	}
	write(t, filepath.Join(p.project, "MyApp.ipa"), "x")
	_ = refusedAs(t, folders, addArgs("MyApp.ipa"), "a build is a .app folder, or a .zip or .tar.gz file")
}

// addFront is a front that logs its runs and the folders it was handed, and answers an add as the box does, with fields the
// agent must not see.
func addFront(t *testing.T, answer string) (front, log string) {
	t.Helper()
	dir := t.TempDir()
	front, log = filepath.Join(dir, "front"), filepath.Join(dir, "log")
	body := "#!/bin/sh\necho \"$*\" >> " + log + "\necho \"folders=$" + codemode.FoldersEnv + "\" >> " + log + ".env\ncat <<'EOF'\n" + answer + "\nEOF\n"
	if err := os.WriteFile(front, []byte(body), 0o700); err != nil { //nolint:gosec // a test script
		t.Fatal(err)
	}
	return front, log
}

const addAnswer = `{"name":"MyApp","path":"/var/lib/frostline/apps/alice/MyApp.app","bundle_id":"com.example.my","version":"1.2",` +
	`"display":"My App","platforms":["iphonesimulator"],"executable":"MyApp","bytes":123,"owner":"alice","source":"/Users/alice/secret",` +
	`"older_copies":{"bundle_id":"com.example.my","removed":["MyApp-old"],"kept":[],"running":[],"launched_recently":[],"not_removed":[]},` +
	`"warm":{"ok":true,"seconds":3.1},"ok":true,"next":"frostline up MyApp"}`

// An app that was added and does not start says that first, and is not offered to be started again.
func TestAnAddedAppThatDoesNotStart(t *testing.T) {
	p := newPlace(t)
	makeApp(t, filepath.Join(p.project, "MyApp.app"))
	front, _ := addFront(t, `{"ok":true,"starts":false,"why":"app exited before first UI: dyld: Library not loaded: K",`+
		`"next":"frostline autopsy --run r-1","name":"MyApp","path":"/var/lib/frostline/apps/alice/MyApp.app","warm":{"ok":false}}`)
	got := newSession(front, p.folders()).Call(t.Context(), codemode.ToolApp, raw(addArgs("MyApp.app"))).JSON(codemode.JSONStyle{Compact: true})
	if want := `{"ok":true,"starts":false,"why":"app exited before first UI: dyld: Library not loaded: K","name":"MyApp"}`; got != want {
		t.Fatalf("got  %s\nwant %s", got, want)
	}
}

func newSession(front string, folders *codemode.Folders) *Runner {
	return New(front, &remote.Resolved{Context: remote.Context{Name: "box"}}, func() (string, error) { return "/conf", nil }, "", folders)
}

// The add runs this front's own `app add` with the context word and no device word, before the box has named a device; a
// session runs at most maxAdds, and the next is refused with nothing run.
func TestASessionAddsAtMostFourBuildsWithNoDevice(t *testing.T) {
	p := newPlace(t)
	app := makeApp(t, filepath.Join(p.project, "MyApp.app"))
	front, log := addFront(t, addAnswer)
	session := newSession(front, p.folders())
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
		fifth.Has("next") || !strings.Contains(fifth.Text("hint"), "terminal") {
		t.Fatalf("fifth: %s", fifth.JSON(codemode.JSONStyle{Compact: true}))
	}
	if got := lines(t, log); len(got) != maxAdds {
		t.Fatalf("the fifth add ran: %q", got)
	}
	// a refused add is not counted and runs nothing
	other := newSession(front, p.folders())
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

// The upload is handed the session's folders (codemode.FoldersEnv), so it checks the path and the build again on what it
// sends; a caller's own FROSTLINE_AGENT_FOLDERS never reaches it.
func TestTheUploadIsHandedTheSessionsFolders(t *testing.T) {
	p := newPlace(t)
	makeApp(t, filepath.Join(p.project, "MyApp.app"))
	front, log := addFront(t, addAnswer)
	folders := p.folders(p.outside)
	session := newSession(front, folders)
	session.Environ = []string{"PATH=" + os.Getenv("PATH"), codemode.FoldersEnv + `=["/"]`}
	if got := session.Call(t.Context(), codemode.ToolApp, raw(addArgs("MyApp.app"))); !got.IsTrue("ok") {
		t.Fatalf("%s", got.JSON(codemode.JSONStyle{Compact: true}))
	}
	if got := lines(t, log+".env"); len(got) != 1 || got[0] != "folders="+codemode.FoldersOf(folders) {
		t.Fatalf("the upload was handed %q, want %q", got, codemode.FoldersOf(folders))
	}
}

// A runner made with no folders reads nothing: every add is refused, and nothing runs.
func TestARunnerWithNoFoldersRefusesEveryAdd(t *testing.T) {
	p := newPlace(t)
	app := makeApp(t, filepath.Join(p.project, "MyApp.app"))
	front, log := addFront(t, addAnswer)
	session := newSession(front, nil)
	for _, path := range []string{app, "MyApp.app"} {
		got := session.Call(t.Context(), codemode.ToolApp, raw(addArgs(path)))
		if got.IsTrue("ok") || !strings.Contains(got.Text("message"), "No folder of this machine is open to this agent") {
			t.Fatalf("%s: %s", path, got.JSON(codemode.JSONStyle{Compact: true}))
		}
	}
	if got := lines(t, log); len(got) != 0 {
		t.Fatalf("ran %q", got)
	}
}

// The agent sees a small whitelist of the add's answer and the launch in words; a failure as the front answered it.
func TestTheAddAnswerKeepsOnlyTheApp(t *testing.T) {
	p := newPlace(t)
	makeApp(t, filepath.Join(p.project, "MyApp.app"))
	front, _ := addFront(t, addAnswer)
	session := newSession(front, p.folders())
	got := session.Call(t.Context(), codemode.ToolApp, raw(addArgs("MyApp.app")))
	want := `{"ok":true,"name":"MyApp","display":"My App","bundle_id":"com.example.my","version":"1.2",` +
		`"older_copies":{"bundle_id":"com.example.my","removed":["MyApp-old"],"kept":[],"running":[],"launched_recently":[],"not_removed":[]},` +
		`"hint":"d.up(\"MyApp\") in a script starts it; a device that is up keeps the build it runs until d.down(); d.up(\"MyApp\")"}`
	if text := got.JSON(codemode.JSONStyle{Compact: true}); text != want {
		t.Fatalf("%s\nwant %s", text, want)
	}
	kept, _ := addFront(t, `{"name":"My \"App\"","path":"/state/x.app","ok":true,"unchanged":true}`)
	session = newSession(kept, p.folders())
	if text := session.Call(t.Context(), codemode.ToolApp, raw(addArgs("MyApp.app"))).JSON(codemode.JSONStyle{Compact: true}); text != `{"ok":true,"name":"My \"App\"","unchanged":true,"hint":"d.up(\"My \\\"App\\\"\") in a script starts it; a device that is up keeps the build it runs until d.down(); d.up(\"My \\\"App\\\"\")"}` {
		t.Fatalf("%s", text)
	}
	failed, _ := addFront(t, `{"ok":false,"error":"permission","message":"this token has no install scope","next":"frostline token list","hint":"ask for a token with install","or":["frostline status"],"path":"/state/x"}`)
	session = newSession(failed, p.folders())
	if text := session.Call(t.Context(), codemode.ToolApp, raw(addArgs("MyApp.app"))).JSON(codemode.JSONStyle{Compact: true}); text != `{"ok":false,"error":"permission","message":"this token has no install scope","next":"frostline token list","hint":"ask for a token with install","or":["frostline status"]}` {
		t.Fatalf("%s", text)
	}
}

// A path refusal through the whole call never holds the resolved target or a path outside the folders.
func TestARefusalNeverEchoesAnOutsidePath(t *testing.T) {
	p := newPlace(t)
	outside := makeApp(t, filepath.Join(p.outside, "Hidden.app"))
	symlink(t, outside, filepath.Join(p.project, "Shown.app"))
	front, log := addFront(t, addAnswer)
	session := newSession(front, p.folders())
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
