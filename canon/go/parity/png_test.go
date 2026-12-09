package parity

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"image"
	"image/color"
	"image/png"
	"testing"
)

func pngArtifact(t *testing.T, src image.Image, compression png.CompressionLevel) Artifact {
	t.Helper()
	var out bytes.Buffer
	encoder := png.Encoder{CompressionLevel: compression}
	if err := encoder.Encode(&out, src); err != nil {
		t.Fatal(err)
	}
	digest := sha256.Sum256(out.Bytes())
	return Artifact{Bytes: out.Bytes(), Size: int64(out.Len()), SHA256: hex.EncodeToString(digest[:]), Mode: 0o644}
}

func TestPNGFileEquivalenceIsOptIn(t *testing.T) {
	pixels := image.NewNRGBA(image.Rect(0, 0, 32, 32))
	pixels.SetNRGBA(5, 7, color.NRGBA{R: 44, B: 140, A: 200})
	name := "screen.png"
	want := Result{Files: map[string]Artifact{name: pngArtifact(t, pixels, png.NoCompression)}}
	got := Result{Files: map[string]Artifact{name: pngArtifact(t, pixels, png.BestCompression)}}
	rules := []Mask{{Stream: "png-file", Pattern: `^screen\.png$`, Reason: "PNG compression differs by encoder"}}
	if diffs, err := Compare(&want, &got, nil); err != nil || len(diffs) != 1 {
		t.Fatalf("exact compare: %v, %v", diffs, err)
	}
	if diffs, err := Compare(&want, &got, rules); err != nil || len(diffs) != 0 {
		t.Fatalf("opt-in compare: %v, %v", diffs, err)
	}
	pixels.SetNRGBA(5, 7, color.NRGBA{R: 50, B: 140, A: 200})
	got.Files[name] = pngArtifact(t, pixels, png.BestCompression)
	if diffs, err := Compare(&want, &got, rules); err != nil || len(diffs) != 1 {
		t.Fatalf("changed pixels: %v, %v", diffs, err)
	}
}

func TestInlinePNGMaskLeavesTextOutputToTheByteComparison(t *testing.T) {
	masks := []Mask{{Stream: "png-json", Pattern: "image_b64", Reason: "encoder bytes"}}
	for _, text := range []string{"Screen: 3 labels\n", "", "  indented text"} {
		if diffs, err := Compare(&Result{Stdout: []byte(text)}, &Result{Stdout: []byte(text)}, masks); err != nil || len(diffs) != 0 {
			t.Errorf("text %q: %v, %v", text, diffs, err)
		}
	}
	if diffs, err := Compare(&Result{Stdout: []byte("a")}, &Result{Stdout: []byte("b")}, masks); err != nil || len(diffs) == 0 {
		t.Errorf("different text must still differ: %v, %v", diffs, err)
	}
	if _, err := Compare(&Result{Stdout: []byte(`{"image_b64": "not base64!"}`)}, &Result{Stdout: []byte("{}")}, masks); err == nil {
		t.Error("a JSON reply with a malformed image is still an error")
	}
}
