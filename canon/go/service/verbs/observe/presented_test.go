package observeverbs

import (
	"bytes"
	"compress/flate"
	"encoding/json"
	"io"
	"testing"
)

func TestAPresentedFrameGoesDeflatedAndComesBackWhole(t *testing.T) {
	frame := bytes.Repeat([]byte{255, 255, 255, 255, 0, 0, 0, 255}, 402*874/2)
	encoded, err := json.Marshal(struct {
		Frame PresentedFrame `json:"_presented,omitempty"`
	}{frame})
	if err != nil {
		t.Fatal(err)
	}
	if len(encoded) > len(frame)/20 {
		t.Fatalf("a flat frame took %d bytes of JSON", len(encoded))
	}
	var back struct {
		Frame []byte `json:"_presented"`
	}
	if err = json.Unmarshal(encoded, &back); err != nil {
		t.Fatal(err)
	}
	raw, err := io.ReadAll(flate.NewReader(bytes.NewReader(back.Frame)))
	if err != nil || !bytes.Equal(raw, frame) {
		t.Fatalf("inflated %d bytes, %v; want the frame", len(raw), err)
	}
	empty, err := json.Marshal(struct {
		Frame PresentedFrame `json:"_presented,omitempty"`
	}{nil})
	if err != nil || string(empty) != "{}" {
		t.Fatalf("no frame is %s, %v; want it left out", empty, err)
	}
}
