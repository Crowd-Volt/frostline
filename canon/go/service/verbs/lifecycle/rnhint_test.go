package lifecycleverbs

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/domain/status"
)

// An add of a React Native release build (JS baked in, no dev client) says, in one line, how to run the JS edit loop instead,
// with the exact command for the name it was added as; any other app says nothing of it.
func TestABakedJSBuildPointsAtRNUp(t *testing.T) {
	app := filepath.Join(t.TempDir(), "cv r5.app")
	if err := os.MkdirAll(app, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(app, "main.jsbundle"), []byte("js"), 0o600); err != nil {
		t.Fatal(err)
	}
	res := map[string]any{"name": "cv r5", "bytes": int64(1)}
	bakedJS(res, app)
	settleNext(res, "")
	loop, _ := res["js_loop"].(map[string]any)
	if loop["next"] != `frostline rn up 'cv r5-dev'` || loop["add"] != `frostline app add DEV_BUILD.app --name 'cv r5-dev'` || loop["bundle"] != "main.jsbundle" {
		t.Fatalf("js_loop %v", res["js_loop"])
	}
	lines := strings.Join(addLines(status.UnicodeMarks, res), "\n")
	want := `  Tip: this build has its JS baked in (main.jsbundle), so each JS change means a new build and add. For a live JS loop, add a Debug simulator (or expo-dev-client) build once:  frostline app add DEV_BUILD.app --name 'cv r5-dev'   then, on the machine running Metro:  frostline rn up 'cv r5-dev'`
	if !strings.Contains(lines, want) {
		t.Fatalf("lines:\n%s", lines)
	}
	res["unchanged"] = true
	if lines = strings.Join(addLines(status.UnicodeMarks, res), "\n"); !strings.Contains(lines, "frostline rn up") {
		t.Fatalf("an unchanged add says nothing of it:\n%s", lines)
	}
	native := filepath.Join(t.TempDir(), "Wiki.app")
	if err := os.MkdirAll(native, 0o700); err != nil {
		t.Fatal(err)
	}
	other := map[string]any{"name": "Wiki"}
	if bakedJS(other, native); other["js_loop"] != nil || strings.Contains(strings.Join(addLines(status.UnicodeMarks, other), "\n"), "rn up") {
		t.Fatalf("a native app: %v", other)
	}
}

// The dev build's name comes from the added app, so the add and rn up lines quote it as shlex.quote does.
func TestTheJSLoopLinesQuoteTheNameForAShell(t *testing.T) {
	app := filepath.Join(t.TempDir(), "x.app")
	if err := os.MkdirAll(app, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(app, "main.jsbundle"), []byte("js"), 0o600); err != nil {
		t.Fatal(err)
	}
	res := map[string]any{"name": "$(id)", "bytes": int64(1)}
	bakedJS(res, app)
	settleNext(res, "")
	loop, _ := res["js_loop"].(map[string]any)
	if loop["next"] != "frostline rn up '$(id)-dev'" || loop["add"] != "frostline app add DEV_BUILD.app --name '$(id)-dev'" {
		t.Fatalf("js_loop %v", res["js_loop"])
	}
}
