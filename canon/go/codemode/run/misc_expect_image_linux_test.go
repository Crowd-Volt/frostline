//go:build linux

package run

import (
	"bytes"
	"context"
	"encoding/base64"
	"image"
	"image/png"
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
