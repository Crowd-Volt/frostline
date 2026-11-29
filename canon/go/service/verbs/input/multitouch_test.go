package inputverbs_test

import (
	"bytes"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/service"
)

func gestureBox(t *testing.T, body string) *box {
	t.Helper()
	b := newBox(t)
	path := filepath.Join(t.TempDir(), "gesture.json")
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
	file, err := os.Open(path) //nolint:gosec // test fixture
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	b.gesture = file
	return b
}

const pinch = `{"fingers": [[[0,150,400],[30,150,400],[330,100,400],[360,100,400]], [[0,250,400],[30,250,400],[330,300,400],[360,300,400]]]}`

func TestMultitouchPlaysTheFingersOnceAndRepliesAsPythonDoes(t *testing.T) {
	b := gestureBox(t, pinch)
	got := b.run("m", "multitouch", "/tmp/pinch.json", "--no-wait")
	want, _, err := gesture.FitFingers([][]gesture.Sample{
		{{TMS: 0, X: 150, Y: 400}, {TMS: 30, X: 150, Y: 400}, {TMS: 330, X: 100, Y: 400}, {TMS: 360, X: 100, Y: 400}},
		{{TMS: 0, X: 250, Y: 400}, {TMS: 30, X: 250, Y: 400}, {TMS: 330, X: 300, Y: 400}, {TMS: 360, X: 300, Y: 400}}}, 16, 402, 874)
	if err != nil {
		t.Fatal(err)
	}
	has(t, got, `"ok":true,"fingers":2,"duration_ms":360.0,"frames":`)
	has(t, got, `"plan":7,"injector":"done","semantics":"frames","cmd":"multitouch"`)
	if got.outcome.Code != 0 || len(b.sent) != 1 || !bytes.Equal(b.sent[0], gesture.Encode(want)) {
		t.Fatalf("outcome %+v, %d plans, plan differs from the planner's", got.outcome, len(b.sent))
	}
	if strings.Contains(got.raw, "frame_ms_used") {
		t.Fatalf("a frame period that fit was reported as changed: %s", got.raw)
	}
}

func TestMultitouchFileSaysItsOwnSemanticsAndFramePeriod(t *testing.T) {
	b := gestureBox(t, `{"fingers": [[[0,100,300],[100,100,300],[300,100,200]]], "semantics": "xctest", "frame_ms": 8}`)
	got := b.run("m", "multitouch", "/tmp/swipe.json", "--no-wait")
	has(t, got, `"semantics":"xctest"`)
	want, err := gesture.PlanXCTest([][]gesture.Sample{{{TMS: 0, X: 100, Y: 300}, {TMS: 100, X: 100, Y: 300}, {TMS: 300, X: 100, Y: 200}}}, 402, 874)
	if err != nil || !bytes.Equal(b.sent[0], gesture.Encode(want)) {
		t.Fatalf("the xctest plan differs: %v", err)
	}
	// the option names it when the file does not
	b2 := gestureBox(t, `[[[0,100,300],[300,100,200]]]`)
	has(t, b2.run("m", "multitouch", "/tmp/swipe.json", "--semantics", "xctest", "--no-wait"), `"semantics":"xctest"`)
	b3 := gestureBox(t, `{"fingers": [[[0,100,300],[300,100,200]]], "semantics": "tap"}`)
	got = b3.run("m", "multitouch", "/tmp/swipe.json", "--no-wait")
	has(t, got, `multitouch: semantics is frames (default) or xctest`)
	if got.outcome.Code != 2 || len(b3.sent) != 0 {
		t.Fatalf("outcome %+v", got.outcome)
	}
}

func TestAGestureTooLongForItsFramePeriodIsResampledAndSaysSo(t *testing.T) {
	b := gestureBox(t, `[[[0,100,100],[200000,300,700]]]`)
	got := b.run("m", "multitouch", "/tmp/long.json", "--no-wait")
	has(t, got, `"frame_ms_used":49`)
}

func TestAGestureThatIsNotOneIsRefusedWithItsShape(t *testing.T) {
	five := `[[0,1,1],[1,2,2]]`
	for _, body := range []string{`{"fingers": []}`, `[[[0, 1, 2], [5, 1]]]`, `[[[0, 1, 1], [-5, 2, 2]]]`, `not json`, `[[[1.0]]]`, `[]`, `[[]]`, `[3]`,
		`[[[0, 1, "a"], [5, 1, 2]]]`, `[[{"x": 100, "y": 300, "t": 0}, {"x": 100, "y": 200, "t": 300}]]`,
		`[` + strings.Join([]string{five, five, five, five, five, five}, ",") + `]`} {
		b := gestureBox(t, body)
		got := b.run("m", "multitouch", "/tmp/bad.json")
		if got.outcome.Code != 2 || len(b.sent) != 0 || !strings.Contains(got.raw, "multitouch: require 1–5 fingers") || !strings.Contains(fmt.Sprint(got.reply["message"]), gesture.Shape) {
			t.Errorf("%s: outcome %+v, plans %d: %s", body, got.outcome, len(b.sent), got.raw)
		}
	}
	b := newBox(t)
	if got := b.run("m", "multitouch", "/tmp/none.json"); got.outcome.Code != 2 || !strings.Contains(got.raw, "multitouch needs a gesture file") {
		t.Fatalf("no file: %+v %s", got.outcome, got.raw)
	}
}

func TestALandscapeGestureIsPlayedInDisplayPoints(t *testing.T) {
	b := gestureBox(t, `[[[0,700,200],[100,100,200]]]`)
	b.screen.Orientation = model.LandscapeRight
	has(t, b.run("m", "multitouch", "/tmp/l.json", "--no-wait"), `"ok":true,"fingers":1`)
	want, _, err := gesture.FitFingers([][]gesture.Sample{{{TMS: 0, X: 202, Y: 700}, {TMS: 100, X: 202, Y: 100}}}, 16, 402, 874)
	if err != nil || !bytes.Equal(b.sent[0], gesture.Encode(want)) {
		t.Fatalf("plan was not turned onto the display: %v", err)
	}
}

func TestMultitouchDoesNotWaitForTheScreenAsThePythonVerbDidNot(t *testing.T) {
	b := gestureBox(t, pinch)
	got := b.run("m", "multitouch", "/tmp/pinch.json")
	if strings.Contains(got.raw, `"effect"`) || strings.Contains(got.raw, `"settle_ms"`) || got.outcome.Code != 0 {
		t.Fatalf("%+v %s", got.outcome, got.raw)
	}
	b2 := gestureBox(t, pinch)
	if got := b2.run("m", "multitouch", "/tmp/pinch.json", "--strict"); got.outcome.Code != 0 {
		t.Fatalf("--strict with nothing to wait for failed: %+v", got.outcome)
	}
}

func TestAnOptionOnlyThePythonMultitouchHadIsRefusedBeforeTheDevice(t *testing.T) {
	b := gestureBox(t, pinch)
	got := b.run("m", "multitouch", "/tmp/pinch.json", "--only", "buttons")
	if got.outcome.Code != 2 || b.opened != 0 || !strings.Contains(got.raw, "is not available") {
		t.Fatalf("opened %d, %s", b.opened, got.raw)
	}
	_ = service.Request{}
}
