package compare

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/cli/lookdiff"
)

func TestSimpleYAMLApprovals(t *testing.T) {
	dir := t.TempDir()
	write := func(text string) string {
		p := filepath.Join(dir, "a.yaml")
		err := os.WriteFile(p, []byte(text), 0o644) // #nosec G306 -- a test fixture
		if err != nil {
			t.Fatal(err)
		}
		return p
	}
	got, problem := LoadApprovals(write("# reviewed\n- step: 2\n  region: [0, 0, 10, 20]  # the header\n  labels: [\"Buy now\", Cancel]\n- step: 3\n"), "a.yaml")
	if problem != nil || len(got) != 2 || got[0].Step != 2 || len(got[0].Region) != 4 || got[0].Labels[0] != "Buy now" || got[1].Step != 3 {
		t.Fatalf("got %+v, %v", got, problem)
	}
	for _, bad := range []string{"- step: one\n", "step: 1\n", "{a: [}", "- step: 1\n  region: [1, 2]\n", "- step: 1\n  region: [a, b, c, d]\n"} {
		if _, problem := LoadApprovals(write(bad), "a.yaml"); problem == nil || problem.Code != 2 {
			t.Errorf("%q was accepted", bad)
		}
	}
	if _, problem := LoadApprovals(filepath.Join(dir, "missing"), "missing"); problem == nil {
		t.Error("a missing file was accepted")
	}
}

func TestBundleRefusals(t *testing.T) {
	root := t.TempDir()
	app := filepath.Join(root, "A.app")
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	must(os.MkdirAll(app, 0o755)) // #nosec G301 -- a test fixture
	if _, problem := ValidateBundle("A.app", "--base-app", root); problem == nil || !strings.Contains(problem.Message, "Info.plist") {
		t.Errorf("a bundle with no Info.plist: %v", problem)
	}
	must(os.WriteFile(filepath.Join(app, "Info.plist"), []byte("x"), 0o644)) // #nosec G306 -- a test fixture
	first, problem := ValidateBundle("A.app", "--base-app", root)
	if problem != nil || len(first.Fingerprint) != 16 {
		t.Fatalf("a good bundle: %+v, %v", first, problem)
	}
	must(os.WriteFile(filepath.Join(app, "extra"), []byte("y"), 0o644)) // #nosec G306 -- a test fixture
	if second, _ := ValidateBundle("A.app", "--base-app", root); second.Fingerprint == first.Fingerprint {
		t.Error("the fingerprint ignores a new file")
	}
	must(os.Symlink("../../etc/passwd", filepath.Join(app, "escape")))
	if _, problem := ValidateBundle("A.app", "--base-app", root); problem == nil || !strings.Contains(problem.Message, "escaping") {
		t.Errorf("an escaping link: %v", problem)
	}
	must(os.Remove(filepath.Join(app, "escape")))
	must(os.Symlink("extra", filepath.Join(app, "inside")))
	if _, problem := ValidateBundle("A.app", "--base-app", root); problem != nil {
		t.Errorf("a link inside the bundle was refused: %v", problem)
	}
	must(os.Symlink(app, filepath.Join(root, "Link.app")))
	if _, problem := ValidateBundle("Link.app", "--base-app", root); problem == nil || !strings.Contains(problem.Message, "symbolic") {
		t.Errorf("a linked bundle path: %v", problem)
	}
	for _, bad := range []string{"", "-A.app", "../A.app", "A", ".app"} {
		if _, problem := ValidateBundle(bad, "--base-app", root); problem == nil {
			t.Errorf("%q was accepted", bad)
		}
	}
}

func TestStageFlowCopiesTheTreeOnceAndLeavesTheRestOut(t *testing.T) {
	root, home := t.TempDir(), t.TempDir()
	tree := filepath.Join(root, ".maestro")
	for path, text := range map[string]string{".maestro/login.yaml": "- runFlow: sub/a.yaml\n", ".maestro/sub/a.yaml": "x", ".maestro/.git/config": "g", ".maestro/Big.app/x": "b"} {
		err := os.MkdirAll(filepath.Dir(filepath.Join(root, path)), 0o755) // #nosec G301 -- a test fixture
		if err != nil {
			t.Fatal(err)
		}
		err = os.WriteFile(filepath.Join(root, path), []byte(text), 0o644) // #nosec G306 -- a test fixture
		if err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Symlink("/etc/hostname", filepath.Join(tree, "link.yaml")); err != nil {
		t.Fatal(err)
	}
	stage := t.TempDir()
	staged, problem := StageFlow(".maestro/login.yaml", stage, root, home, nil)
	if problem != nil {
		t.Fatal(problem)
	}
	if staged != filepath.Join(stage, "flow", "login.yaml") {
		t.Errorf("staged at %s", staged)
	}
	for path, want := range map[string]bool{"flow/sub/a.yaml": true, "flow/.git/config": false, "flow/Big.app/x": false, "flow/link.yaml": false} {
		if _, err := os.Stat(filepath.Join(stage, path)); (err == nil) != want {
			t.Errorf("%s present = %v, want %v", path, err == nil, want)
		}
	}
	inside := filepath.Join(tree, "tmp")
	err := os.MkdirAll(inside, 0o755) // #nosec G301 -- a test fixture
	if err != nil {
		t.Fatal(err)
	}
	if _, problem := StageFlow(".maestro/login.yaml", inside, root, home, nil); problem == nil || !strings.Contains(problem.Message, "inside an input tree") {
		t.Errorf("staging inside the tree: %v", problem)
	}
	if _, _, problem := readFlow("note.txt", root); problem == nil {
		t.Error("a non-yaml flow was accepted")
	}
}

func TestTheDeadlineIsCheckedBetweenPassesAndKeepsWhatRan(t *testing.T) {
	root := t.TempDir()
	makeApps(t, root)
	o := mustParse(t, []string{"--base-app", "Base.app", "--head-app", "Head.app", "--flow", "login.yaml", "--out", "out", "--deadline", "0.05"})
	calls := 0
	invoke := func(_ context.Context, args []string) (int, Answer) {
		args = asFlow(args)
		calls++
		if args[0] == "flow" {
			output := filepath.Join(root, args[3], "observe")
			_ = os.MkdirAll(output, 0o755)                                                                    // #nosec G301 -- a test fixture
			_ = os.WriteFile(filepath.Join(output, "001.json"), []byte(`{"n":1,"cmd":"x","rows":[]}`), 0o644) // #nosec G306 -- a test fixture
			_ = os.WriteFile(filepath.Join(output, "001.png"), []byte("not a picture"), 0o644)                // #nosec G306 -- a test fixture
			time.Sleep(80 * time.Millisecond)
		}
		return 0, Answer{OK: json.RawMessage("true")}
	}
	_, _, problem := Run(context.Background(), o, &Env{Invoke: invoke, Say: func(string) {}, Cwd: root, Home: root, TempDir: t.TempDir()})
	if problem == nil || problem.Kind != "timeout" || problem.Code != 5 || calls != 2 {
		t.Fatalf("problem = %+v after %d calls", problem, calls)
	}
	if _, err := os.Stat(filepath.Join(root, "out", "runs", "a1", "observe", "001.json")); err != nil {
		t.Error("the pass that ran was not kept")
	}
}

func TestInterruptStopsBetweenPasses(t *testing.T) {
	root := t.TempDir()
	makeApps(t, root)
	o := mustParse(t, []string{"--base-app", "Base.app", "--head-app", "Head.app", "--flow", "login.yaml", "--out", "out"})
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	_, _, problem := Run(ctx, o, &Env{Invoke: func(context.Context, []string) (int, Answer) { return 0, Answer{} }, Say: func(string) {}, Cwd: root, Home: root, TempDir: t.TempDir()})
	if problem == nil || problem.Code != 130 {
		t.Fatalf("problem = %+v", problem)
	}
}

func mustParse(t *testing.T, args []string) *Options {
	t.Helper()
	o, problem := Parse(args)
	if problem != nil {
		t.Fatal(problem)
	}
	return o
}

func TestStagedFlowModesAreReadableByTheBoxWhateverTheUmask(t *testing.T) {
	root, home := t.TempDir(), t.TempDir()
	for path, mode := range map[string]os.FileMode{".maestro/login.yaml": 0o600, ".maestro/sub/a.yaml": 0o644, ".maestro/run.sh": 0o755, ".maestro/private.yaml": 0o600} {
		err := os.MkdirAll(filepath.Dir(filepath.Join(root, path)), 0o755) // #nosec G301 -- staged/fixture files are readable by design
		if err != nil {
			t.Fatal(err)
		}
		err = os.WriteFile(filepath.Join(root, path), []byte("- runFlow: sub/a.yaml\n"), mode) // #nosec G306 -- staged/fixture files are readable by design
		if err != nil {
			t.Fatal(err)
		}
	}
	for _, path := range []string{".maestro", ".maestro/sub"} {
		err := os.Chmod(filepath.Join(root, path), 0o755) // #nosec G302 -- a test fixture
		if err != nil {
			t.Fatal(err)
		}
	}
	for path, mode := range map[string]os.FileMode{".maestro/sub/a.yaml": 0o644, ".maestro/run.sh": 0o755} {
		if err := os.Chmod(filepath.Join(root, path), mode); err != nil { // #nosec G302 -- a test fixture
			t.Fatal(err)
		}
	}
	stage := t.TempDir()
	old := syscall.Umask(0o077)
	_, problem := StageFlow(".maestro/login.yaml", stage, root, home, nil)
	syscall.Umask(old)
	if problem != nil {
		t.Fatal(problem)
	}
	// the flow itself is written from the bytes read once (0644 though its source is 0600), readable files keep 0644, the executable
	// one 0755, and a file only its owner can read stays out of the tree
	if _, err := os.Stat(filepath.Join(stage, "flow", "private.yaml")); err == nil {
		t.Error("an owner-only file was copied")
	}
	for path, want := range map[string]os.FileMode{"flow": 0o755, "flow/sub": 0o755, "flow/login.yaml": 0o644, "flow/sub/a.yaml": 0o644, "flow/run.sh": 0o755} {
		info, err := os.Stat(filepath.Join(stage, path))
		if err != nil {
			t.Errorf("%s: %v", path, err)
		} else if info.Mode().Perm() != want {
			t.Errorf("%s is %o, want %o", path, info.Mode().Perm(), want)
		}
	}
}

func TestApproveKeepsAHashInsideQuotesAndCapsTheFile(t *testing.T) {
	dir := t.TempDir()
	write := func(content string) string {
		p := filepath.Join(dir, "a.yaml")
		err := os.WriteFile(p, []byte(content), 0o644) // #nosec G306 -- staged/fixture files are readable by design
		if err != nil {
			t.Fatal(err)
		}
		return p
	}
	got, problem := LoadApprovals(write("- step: 2\n  labels: [\"Tab #1\", 'Item #2', plain]  # note\n- step: 3 # trailing\n"), "a.yaml")
	if problem != nil || len(got) != 2 || len(got[0].Labels) != 3 || got[0].Labels[0] != "Tab #1" || got[0].Labels[1] != "Item #2" || got[1].Step != 3 {
		t.Fatalf("got %+v, %v", got, problem)
	}
	if _, problem := LoadApprovals(write("- step: 1\n"+strings.Repeat("# filler\n", 1<<17)), "a.yaml"); problem == nil || !strings.Contains(problem.Message, "exceeds") {
		t.Errorf("a file over 1 MiB: %v", problem)
	}
}

func TestBundleRefusesALinkThatEscapesThroughAnotherLink(t *testing.T) {
	root := t.TempDir()
	app := filepath.Join(root, "A.app")
	err := os.MkdirAll(app, 0o755) // #nosec G301 -- staged/fixture files are readable by design
	if err != nil {
		t.Fatal(err)
	}
	err = os.WriteFile(filepath.Join(app, "Info.plist"), []byte("x"), 0o644) // #nosec G306 -- staged/fixture files are readable by design
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(".", filepath.Join(app, "d")); err != nil {
		t.Fatal(err)
	}
	if _, problem := ValidateBundle("A.app", "--base-app", root); problem != nil {
		t.Fatalf("a link to the bundle itself: %v", problem)
	}
	if err := os.Symlink("d/../x", filepath.Join(app, "l")); err != nil {
		t.Fatal(err)
	}
	if _, problem := ValidateBundle("A.app", "--base-app", root); problem == nil || !strings.Contains(problem.Message, "escaping") {
		t.Errorf("l -> d/../x was accepted: %v", problem)
	}
}

func TestAPictureOverTheCapIsNotReadWhole(t *testing.T) {
	dir := t.TempDir()
	obs := filepath.Join(dir, "observe")
	err := os.MkdirAll(obs, 0o755) // #nosec G301 -- staged/fixture files are readable by design
	if err != nil {
		t.Fatal(err)
	}
	err = os.WriteFile(filepath.Join(obs, "001.json"), []byte(`{"n":1,"cmd":"x","rows":[]}`), 0o644) // #nosec G306 -- staged/fixture files are readable by design
	if err != nil {
		t.Fatal(err)
	}
	err = os.WriteFile(filepath.Join(obs, "001.png"), make([]byte, lookdiff.MaxPNGBytes+(1<<20)), 0o644) // #nosec G306 -- staged/fixture files are readable by design
	if err != nil {
		t.Fatal(err)
	}
	if step := ReadPass(dir)[1]; step == nil || len(step.PNG) > lookdiff.MaxPNGBytes+1 {
		t.Errorf("the picture was read in full: %v", step)
	}
}

func TestACallCutByCtrlCIsInterruptedNotAnInfrastructureFailure(t *testing.T) {
	for _, during := range []string{"up", "flow"} {
		t.Run(during, func(t *testing.T) {
			root := t.TempDir()
			makeApps(t, root)
			o := mustParse(t, []string{"--base-app", "Base.app", "--head-app", "Head.app", "--flow", "login.yaml", "--out", "out"})
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			invoke := func(_ context.Context, args []string) (int, Answer) {
				args = asFlow(args)
				if args[0] == during {
					cancel() // Ctrl-C arrives while this call runs; the killed call reports -1
					return -1, Answer{}
				}
				return 0, Answer{OK: json.RawMessage("true")}
			}
			code, _, problem := Run(ctx, o, &Env{Invoke: invoke, Say: func(string) {}, Cwd: root, Home: root, TempDir: t.TempDir()})
			if problem == nil || problem.Kind != "interrupted" || problem.Code != 130 || code != 0 {
				t.Fatalf("code %d, problem %+v", code, problem)
			}
		})
	}
}

// asFlow reads the call `test flow ...` as the words after `test`: the fixtures were recorded from a compare that said `flow`.
func asFlow(args []string) []string {
	if len(args) > 1 && args[0] == "test" && args[1] == "flow" {
		return args[1:]
	}
	return args
}

// A flow that fails before anything is compared is run by itself next, on the phone that the call named.
func TestAFlowThatFailsNamesThePhoneOfTheCall(t *testing.T) {
	root := t.TempDir()
	makeApps(t, root)
	o := mustParse(t, []string{"--base-app", "Base.app", "--head-app", "Head.app", "--flow", "login.yaml", "--out", "out"})
	invoke := func(_ context.Context, args []string) (int, Answer) {
		if args[0] == "test" {
			return 11, Answer{Message: json.RawMessage(`"the label Buy is not there"`)}
		}
		return 0, Answer{}
	}
	code, result, problem := Run(t.Context(), o, &Env{Invoke: invoke, Say: func(string) {}, Cwd: root, Home: root, TempDir: t.TempDir(), Device: "d1"})
	if problem != nil || code != 11 || result == nil || result.Verdict != RecipeFailed || !strings.HasPrefix(result.Next, "frostline --device d1 test flow ") {
		t.Fatalf("exit %d, %+v, %v", code, result, problem)
	}
}
