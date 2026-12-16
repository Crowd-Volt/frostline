package takes

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/codemode/pictures"
	"frostline/codemode/runjson"
)

func object(t *testing.T, text string) runjson.Object {
	t.Helper()
	o, ok := runjson.DecodeObject([]byte(text))
	if !ok {
		t.Fatalf("not an object: %s", text)
	}
	return o
}

func code(err error) string {
	var region *RegionError
	if errors.As(err, &region) {
		return region.Code
	}
	return ""
}

func TestARectangleIsFourFiniteNumbersWithAPositiveSize(t *testing.T) {
	for text, want := range map[string]string{
		`{"r": {"x": 1, "y": 2, "w": 3, "h": 4}}`:            "1,2,3,4",
		`{"r": {"x": 1.5, "y": -2, "w": 3e0, "h": 0.00001}}`: "1.5,-2,3.0,1e-05",
		`{"r": "1,2,3,4"}`:             "1.0,2.0,3.0,4.0",
		`{"r": " 1_0 , 2.5,3e2,8192"}`: "10.0,2.5,300.0,8192.0",
	} {
		rect, err := PointRect(object(t, text), "r")
		if err != nil || rect.String() != want {
			t.Errorf("%s: %q, %v", text, rect.String(), err)
		}
	}
	for _, text := range []string{`{"r": "1,2,-3,4"}`, `{"r": "1,2,3"}`, `{"r": "1,2,3,4,"}`, `{"r": "0x1,2,3,4"}`, `{"r": "1,2,3,nan"}`,
		`{"r": "1,2,3,inf"}`, `{"r": {"x": 1, "y": 2, "w": 3}}`, `{"r": {"x": 1, "y": 2, "w": 3, "h": true}}`,
		`{"r": {"x": 1, "y": 2, "w": 3, "h": 4, "z": 0}}`, `{"r": {"x": 9000, "y": 2, "w": 3, "h": 4}}`, `{"r": [1, 2, 3, 4]}`, `{}`} {
		_, err := PointRect(object(t, text), "r")
		if code(err) != "usage" || err.Error() != "rectangle uses finite x, y, w and h in points with a positive size" {
			t.Errorf("%s: %v", text, err)
		}
	}
	rect, _ := PointRect(object(t, `{"r": {"x": 74, "y": 16, "w": 8.5, "h": 8}}`), "r")
	if rect.Values() != [4]float64{74, 16, 8.5, 8} {
		t.Errorf("values %v", rect.Values())
	}
}

func TestATargetIsALabelAnIdentifierOrARectangle(t *testing.T) {
	for text, want := range map[string]string{
		`{"t": "Card"}`:                                     "--element=Card",
		`{"t": {"label": "Card"}}`:                          "--element=Card",
		`{"t": {"id": "fixture.card"}}`:                     "--element=fixture.card",
		`{"t": {"rect": {"x": 1, "y": 2, "w": 3, "h": 4}}}`: "--rect=1,2,3,4",
		`{"t": {"x": 1, "y": 2, "w": 3, "h": 4}}`:           "--rect=1,2,3,4",
		`{"t": {"rect": "1,2,3,4"}}`:                        "--rect=1.0,2.0,3.0,4.0",
		`{"t": {"rect": {"label": "Card"}}}`:                "--element=Card",
		`{"t": "` + strings.Repeat("é", 240) + `"}`:         "--element=" + strings.Repeat("é", 240),
	} {
		words, err := TargetArgs(object(t, text), "t")
		if err != nil || len(words) != 1 || words[0] != want {
			t.Errorf("%s: %q, %v", text, words, err)
		}
	}
	for _, text := range []string{`{"t": ""}`, `{"t": "` + strings.Repeat("a", 241) + `"}`, `{"t": "a\nb"}`, `{"t": 5}`, `{"t": {"label": 5}}`} {
		_, err := TargetArgs(object(t, text), "t")
		if code(err) != "usage" || err.Error() != "target is a label, identifier or point rectangle" {
			t.Errorf("%s: %v", text, err)
		}
	}
	if _, err := TargetArgs(object(t, `{"t": {"label": "a", "id": "b"}}`), "t"); code(err) != "usage" || !strings.Contains(err.Error(), "rectangle") {
		t.Errorf("a label and an id are read as a rectangle, and refused: %v", err)
	}
}

// cropTake writes a take folder as crop_take leaves it: frames.json and eleven w x h frames (the card at its place in each).
func cropTake(t *testing.T, dir string, w, h, scale int, meta string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Join(dir, "frames"), 0o700); err != nil {
		t.Fatal(err)
	}
	var rows []string
	for i := range 11 {
		rgba := make([]byte, w*h*4)
		for p := 0; p < len(rgba); p += 4 {
			copy(rgba[p:], []byte{1, 2, 3, 255})
		}
		x := (2 + min(8, i)) * scale
		for yy := 2 * scale; yy < 4*scale && yy < h; yy++ {
			for xx := x; xx < x+2*scale && xx < w; xx++ {
				copy(rgba[(yy*w+xx)*4:], []byte{255, 0, 0, 255})
			}
		}
		if err := os.WriteFile(filepath.Join(dir, "frames", fmt.Sprintf("%06d.png", i)), pictures.EncodePNG(rgba, w, h, 1), 0o600); err != nil {
			t.Fatal(err)
		}
		rows = append(rows, fmt.Sprintf(`{"i": %d, "t_ms": %d, "present_ns": %d}`, i, i*100, (10000+i*100)*1_000_000))
	}
	text := fmt.Sprintf(`{"origin_ns": 10000000000, "frames": [%s], "scale": %d, "width": %d, "height": %d, %s}`,
		strings.Join(rows, ", "), scale, w, h, meta)
	if err := os.WriteFile(filepath.Join(dir, "frames.json"), []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

const cardMeta = `"clock": "present", "window_ms": 1000, "time_scale": {"n": 4}, "presented": 11, "missed": 0, "ended_by": "stop",
	"pace": {"expected": 11, "line": "fixture cadence"}, "capture_ended_by": "stop",
	"region": {"layer": 42, "from": [10, 16, 8, 8], "to": [74, 16, 8, 8], "tracking_gaps": 0, "moves": [{"channel": "cx", "from": 14, "to": 78, "duration_s": 0.7}], "held_frames": 0, "missed_app_ticks": 0}`

func TestAStripHasOrderedStampsOnTheAppClock(t *testing.T) {
	dir := t.TempDir()
	cropTake(t, dir, 20, 20, 1, cardMeta)
	expected, err := PointRect(object(t, `{"e": "74,16,8,8"}`), "e")
	if err != nil {
		t.Fatal(err)
	}
	out, png, err := ContactStrip(dir, 8, false, 512*1024, &expected)
	if err != nil {
		t.Fatal(err)
	}
	if pic, decodeErr := pictures.DecodePNG(png); decodeErr != nil || pic.W != 4*(72+4)+4 || pic.H != 2*(20+18)+4 {
		t.Fatalf("strip %v", decodeErr)
	}
	// What frostline_region_record.contact_strip answers for this folder.
	want := `{"capture_ended_by":"stop","clock":"present","ended_where_expected":true,"expected_presented":11,"frame_exact":false,` +
		`"frames":8,"held_strip_samples":0,"image":{"claude_tokens":33,"h":80,"pixel_scale":1.0,"w":308},` +
		`"motion":{"from":[10,16,8,8],"held_frames":0,"layer":42,"missed_app_ticks":0,"moves":[{"channel":"cx","duration_s":0.7,"from":14,"to":78}],"to":[74,16,8,8],"tracking_gaps":0},` +
		`"ok":true,"present_times_ms":[0,100,200,400,500,700,800,1000],"presentation_basis":"fixture cadence",` +
		`"time_scale":4,"times_ms":[0.0,142.857,285.714,428.571,571.429,714.286,857.143,1000.0],"window_ms":1000.0}`
	if got := string(runjson.Encode(out)); got != want {
		t.Errorf("strip\n got %s\nwant %s", got, want)
	}
	if _, has := out["presented"]; has {
		t.Error("the take's own reply carries presented, once")
	}
}

func TestANativeStripKeepsThePixelScale(t *testing.T) {
	dir := t.TempDir()
	cropTake(t, dir, 24, 24, 3, `"window_ms": 1000, "region": {"from": [10, 16, 8, 8], "to": [10, 16, 8, 8], "moves": [], "tracking_gaps": 11,
		"no_track_reason": "no layer export for this rectangle"}`)
	out, _, err := ContactStrip(dir, 5, true, 512*1024, nil)
	if err != nil {
		t.Fatal(err)
	}
	image, _ := out["image"].(runjson.Object)
	motion, _ := out["motion"].(runjson.Object)
	if image["pixel_scale"] != json.Number("3.0") || !bytes.Equal(runjson.Encode(motion["from"]), runjson.Encode(motion["to"])) ||
		!strings.Contains(motion["no_track_reason"].(string), "no layer export") || out["ended_where_expected"] != nil || //nolint:forcetypeassert // the fixture's
		out["expected_presented"] != json.Number("60") || out["time_scale"] != json.Number("1") || out["clock"] != nil {
		t.Errorf("strip %s", runjson.Encode(out))
	}
}

func TestAStripTooBigIsShrunkUnlessNative(t *testing.T) {
	dir := t.TempDir()
	cropTake(t, dir, 402, 874, 1, `"window_ms": 1000`)
	out, png, err := ContactStrip(dir, 8, false, 512*1024, nil)
	if err != nil {
		t.Fatal(err)
	}
	image, _ := out["image"].(runjson.Object)
	// frostline_region_record.contact_strip: 0.8^3 of 402 x 874, under MaxStripPixels.
	if got := string(runjson.Encode(image)); got != `{"claude_tokens":1052,"h":934,"pixel_scale":0.512,"w":844}` {
		t.Errorf("image %s", got)
	}
	if pic, decodeErr := pictures.DecodePNG(png); decodeErr != nil || pic.W*pic.H > MaxStripPixels {
		t.Errorf("strip %v", decodeErr)
	}
	if _, _, err := ContactStrip(dir, 8, true, 512*1024, nil); code(err) != "budget" {
		t.Errorf("native: %v", err)
	}
}

func TestANativeStripBudgetIsCheckedBeforeDecoding(t *testing.T) {
	dir := t.TempDir()
	if err := os.Mkdir(filepath.Join(dir, "frames"), 0o700); err != nil {
		t.Fatal(err)
	}
	meta := `{"frames": [{"i": 0, "t_ms": 0}, {"i": 1, "t_ms": 1000}], "width": 900, "height": 600, "scale": 3}`
	if err := os.WriteFile(filepath.Join(dir, "frames.json"), []byte(meta), 0o600); err != nil {
		t.Fatal(err)
	}
	_, _, err := ContactStrip(dir, 8, true, 512*1024, nil)
	if code(err) != "budget" || !strings.Contains(err.Error(), "budget") {
		t.Errorf("got %v", err)
	}
}

func TestAStripNeedsFramesAndTime(t *testing.T) {
	dir := t.TempDir()
	var motionErr *MotionError
	if _, _, err := ContactStrip(dir, 8, false, 1<<20, nil); !errors.As(err, &motionErr) || !strings.Contains(err.Error(), "no frames.json in") {
		t.Errorf("no frames.json: %v", err)
	}
	write := func(text string) {
		if err := os.WriteFile(filepath.Join(dir, "frames.json"), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	write(`{"frames": [{"i": 0, "t_ms": 0}], "width": 4, "height": 4, "scale": 1}`)
	if _, _, err := ContactStrip(dir, 8, false, 1<<20, nil); !strings.Contains(err.Error(), "has no frames/ (recorded with --raw?)") {
		t.Errorf("no frames/: %v", err)
	}
	if err := os.Mkdir(filepath.Join(dir, "frames"), 0o700); err != nil {
		t.Fatal(err)
	}
	for text, want := range map[string]string{
		`{"frames": [], "width": 4}`:                                 "the recorder captured no frames",
		`{"frames": [{"i": 0, "t_ms": 5}], "width": 4}`:              "the take has no elapsed app time",
		`{"frames": [{"i": 0, "t_ms": 5}], "window_ms": 5.004}`:      "the take is too short for distinct time stamps",
		`{"frames": [{"i": 0, "t_ms": 0}, {"i": 1, "t_ms": 0.004}]}`: "the take is too short for distinct time stamps",
	} {
		write(text)
		if _, _, err := ContactStrip(dir, 8, false, 1<<20, nil); code(err) != "no-frames" || err.Error() != want {
			t.Errorf("%s: %v", text, err)
		}
	}
}

func TestThePythonReprOfAFloat(t *testing.T) {
	for f, want := range map[float64]string{0: "0.0", 1: "1.0", 0.1: "0.1", 1e-4: "0.0001", 1e-5: "1e-05", 1e16: "1e+16",
		1e15: "1000000000000000.0", 123456.789: "123456.789", -2.5: "-2.5", 1.5e-7: "1.5e-07"} {
		if got := pyRepr(f); got != want {
			t.Errorf("%v: %s, want %s", f, got, want)
		}
	}
}
