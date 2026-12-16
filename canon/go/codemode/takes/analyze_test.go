package takes

import (
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/codemode/runjson"
)

// builtFront is `frostline record analyze` alone (cli/recordanalyze/testdata/front), built for this test with the local Go
// toolchain: the analyzer a region take's moves are read with.
func builtFront(t *testing.T) string {
	t.Helper()
	goTool, err := exec.LookPath("go")
	if err != nil {
		t.Skip("no Go toolchain to build record analyze")
	}
	out := filepath.Join(t.TempDir(), "front")
	build := exec.CommandContext(t.Context(), goTool, "build", "-mod=vendor", "-o", out, "./cli/recordanalyze/testdata/front") // #nosec G204 -- the test's own build
	build.Dir = filepath.Join("..", "..")
	build.Env = append(os.Environ(), "CGO_ENABLED=0")
	if text, err := build.CombinedOutput(); err != nil {
		t.Fatalf("go build: %v\n%s", err, text)
	}
	return out
}

// cardExport writes the motion export of test_region_recording.card_capture(first_frame=3): layer 42 appears in frame 3 and moves
// 8 points a frame until frame 8.
func cardExport(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	lines := []string{`{"k": "meta"}`}
	for i := range 11 {
		if i == 3 {
			lines = append(lines, `{"k": "L", "id": 42, "ai": "fixture.card", "ax": "Card"}`)
		}
		change := "[]"
		if i >= 3 {
			change = fmt.Sprintf("[[42, %d, 16, 8, 8, 1, 1, 1, 1, 0, 0, 0, 0]]", 10+min(8, i)*8)
		}
		lines = append(lines, fmt.Sprintf(`{"k": "F", "n": %d, "t": %s, "ch": %s}`, i, pyRepr(10+float64(i*100)/1000), change))
	}
	if err := os.WriteFile(filepath.Join(dir, "motion.jsonl"), []byte(strings.Join(lines, "\n")), 0o600); err != nil {
		t.Fatal(err)
	}
	return dir
}

func script(t *testing.T, body string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "front")
	if err := os.WriteFile(path, []byte("#!/bin/sh\n"+body+"\n"), 0o700); err != nil { //nolint:gosec // G306: a test front that runs
		t.Fatal(err)
	}
	return path
}

func TestAnElementsMovesAreTheAnalyzersAnswer(t *testing.T) {
	front, export := builtFront(t), cardExport(t)
	reply, err := Analyzed(t.Context(), front, export, AnalyzeTimeout, "--element", "#42", "--channel", "cx,cy,w,h,opacity")
	if err != nil {
		t.Fatal(err)
	}
	moves, _ := reply["moves"].([]any)
	if len(moves) != 1 || reply["ok"] != true {
		t.Fatalf("reply %s", runjson.Encode(reply))
	}
	move, _ := moves[0].(runjson.Object)
	measured, _ := move["measured"].(runjson.Object)
	if move["channel"] != "cx" || measured["first_moved_s"] != json.Number("0.4") || move["from"] != json.Number("38.0") ||
		move["to"] != json.Number("78.0") {
		t.Errorf("move %s", runjson.Encode(move))
	}
	stutter, err := Analyzed(t.Context(), front, export, AnalyzeTimeout, "--stutter")
	if err != nil || stutter["ok"] != true {
		t.Errorf("stutter %s: %v", runjson.Encode(stutter), err)
	}
	_, err = Analyzed(t.Context(), front, export, AnalyzeTimeout, "--element", "#99")
	if code(err) != "tracking" || !strings.HasPrefix(err.Error(), "record analyze --element #99: ") || strings.HasSuffix(err.Error(), ": exit 2") {
		t.Errorf("an absent layer: %v", err)
	}
}

func TestAMissingFrontFailsTheTakeAndNamesIt(t *testing.T) {
	missing := filepath.Join(t.TempDir(), "no-front")
	_, err := Analyzed(t.Context(), missing, t.TempDir(), AnalyzeTimeout, "--stutter")
	if code(err) != "unsupported" || !strings.Contains(err.Error(), missing) || !strings.Contains(err.Error(), "frostline update") {
		t.Errorf("got %v", err)
	}
}

func TestARefusingFrontFailsTheTakeWithItsMessage(t *testing.T) {
	for body, want := range map[string]string{
		`echo '{"ok": false, "message": "the export broke"}'; exit 2`: "record analyze --element #42: the export broke",
		`echo 'not json'; echo 'it broke on stderr' >&2; exit 3`:      "record analyze --element #42: it broke on stderr",
		`echo 'usage text'`:           "record analyze --element #42: exit 0",
		`echo '{"ok": true}'; exit 1`: "record analyze --element #42: exit 1",
		`echo '{"ok": true} {}'`:      "record analyze --element #42: exit 0",
		`kill -9 $$`:                  "record analyze --element #42: exit -9",
	} {
		_, err := Analyzed(t.Context(), script(t, body), t.TempDir(), AnalyzeTimeout, "--element", "#42")
		if code(err) != "tracking" || err.Error() != want {
			t.Errorf("%s: %v", body, err)
		}
	}
	reply, err := Analyzed(t.Context(), script(t, `echo 'note'; echo '{"ok": true, "x": 0.00005, "n": 3}'`), t.TempDir(), AnalyzeTimeout)
	if err != nil || string(runjson.Encode(reply)) != `{"n":3,"ok":true,"x":5e-05}` {
		t.Errorf("the last line, its floats as Python writes them: %s, %v", runjson.Encode(reply), err)
	}
}

func TestAFrontThatDoesNotAnswerTimesOut(t *testing.T) {
	start := time.Now()
	_, err := Analyzed(t.Context(), script(t, "exec sleep 30"), t.TempDir(), 300*time.Millisecond, "--stutter")
	if code(err) != "timeout" || err.Error() != "record analyze did not answer within 0.3 s" || time.Since(start) > 20*time.Second {
		t.Errorf("got %v after %v", err, time.Since(start))
	}
}
