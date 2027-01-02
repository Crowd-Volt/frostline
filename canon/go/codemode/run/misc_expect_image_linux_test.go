//go:build linux

package run

import (
	"bytes"
	"context"
	"encoding/base64"
	"image"
	"image/png"
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

// An unmet expectation's evidence carries its screen inline (frostline_frame Expect._evidence keeps no broker artifact): the
// broker attaches it as the run's picture, with its reason.
func TestAFailedExpectationAttachesItsScreenInline(t *testing.T) {
	var screen bytes.Buffer
	if err := png.Encode(&screen, image.NewRGBA(image.Rect(0, 0, 40, 80))); err != nil {
		t.Fatal(err)
	}
	evidence := base64.StdEncoding.EncodeToString(screen.Bytes())
	caller := &fakeCaller{reply: func([]string) jsonValue {
		return runjson.Object{"ok": false, "error": "expectation", "message": "Missing is not visible", "png_b64": evidence}
	}}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "expect-fixture", CaptureImages: true, State: t.TempDir()})
	if err != nil {
		t.Fatal(err)
	}
	req, err := runjson.Decode([]byte(`{"op": "device", "args": {"path": "expect", "options": {"visible": ["Missing"]}}}`))
	if err != nil {
		t.Fatal(err)
	}
	result := b.HandleValue(context.Background(), req)
	if result["error"] != "expectation" || result["image_attached"] != true {
		t.Fatalf("result %v", result)
	}
	reasons := b.ImageReasons()
	if len(reasons) != 1 || pyStr(reasons[0]["index"]) != "1" || reasons[0]["reason"] != "failed-expectation" {
		t.Fatalf("image reasons %v", reasons)
	}
	if outcome := b.Outcome(); len(outcome.Images) != 1 {
		t.Fatalf("images %d", len(outcome.Images))
	}
}

// d.tap(target, {frames: 8}) attaches the sheet and leaves its bytes out of what the script reads.
func TestAFilmedTapAttachesItsSheet(t *testing.T) {
	var sheet bytes.Buffer
	if err := png.Encode(&sheet, image.NewRGBA(image.Rect(0, 0, 40, 80))); err != nil {
		t.Fatal(err)
	}
	encoded := base64.StdEncoding.EncodeToString(sheet.Bytes())
	var argv []string
	caller := &fakeCaller{reply: func(words []string) jsonValue {
		argv = words
		return runjson.Object{"ok": true, "label": "Open", "frames": map[string]any{"png_b64": encoded, "at_ms": []any{float64(0), float64(17)}, "stepped": float64(50)}}
	}}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "film-fixture", CaptureImages: true, State: t.TempDir()})
	if err != nil {
		t.Fatal(err)
	}
	req, err := runjson.Decode([]byte(`{"op": "device", "args": {"path": "tap", "options": {"target": "Open", "frames": 8}}}`))
	if err != nil {
		t.Fatal(err)
	}
	result := b.HandleValue(context.Background(), req)
	film, _ := result["frames"].(map[string]any)
	if words := strings.Join(argv, " "); !strings.Contains(words, "--frames 8") || !strings.Contains(words, "Open") {
		t.Errorf("called with %v", argv)
	}
	if result["ok"] != true || film["image_attached"] != true || film["png_b64"] != nil {
		t.Fatalf("result %v, called with %v", result, argv)
	}
	if outcome := b.Outcome(); len(outcome.Images) != 1 {
		t.Fatalf("images %d", len(outcome.Images))
	}
}
