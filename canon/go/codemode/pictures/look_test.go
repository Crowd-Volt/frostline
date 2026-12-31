package pictures

import (
	"bytes"
	"compress/flate"
	"encoding/base64"
	"encoding/json"
	"testing"

	"frostline/codemode/runjson"
	"frostline/schema"
)

// screen is a w x h light frame with one dark box at x, y (size bw x bh) when bw > 0.
func screen(w, h, x, y, bw, bh int) []byte {
	raw := bytes.Repeat([]byte{240, 240, 240, 255}, w*h)
	for yy := y; yy < y+bh; yy++ {
		for xx := x; xx < x+bw; xx++ {
			copy(raw[(yy*w+xx)*4:], []byte{20, 20, 20, 255})
		}
	}
	return raw
}

// packed is a frame as the core sends it (observeverbs.PresentedFrame): raw deflate in base64.
func packed(raw []byte) string {
	var out bytes.Buffer
	writer, _ := flate.NewWriter(&out, flate.BestSpeed) //nolint:errcheck // a valid level
	_, _ = writer.Write(raw)
	_ = writer.Close()
	return base64.StdEncoding.EncodeToString(out.Bytes())
}

// look is a look's result as the core answers it, with its private frame.
func look(raw []byte, w, h int, extra runjson.Object) runjson.Object {
	result := runjson.Object{"ok": true, "state": "ready", "w": number(w), "h": number(h), "labels_total": number(5),
		"_presented": packed(raw), "_look_session": "s1"}
	for k, v := range extra {
		result[k] = v
	}
	return result
}

func TestTheFrameOfEveryDeviceIsTaken(t *testing.T) {
	for _, s := range schema.Screens {
		if got := TakePresented(look(screen(s.Width, s.Height, 0, 0, 0, 0), s.Width, s.Height, nil)); got == nil || got.W != s.Width || got.H != s.Height {
			t.Errorf("%s: no frame", s.ID)
		}
	}
}

func TestTheFrameIsTakenOutOfTheResultAndChecked(t *testing.T) {
	raw := screen(40, 80, 0, 0, 0, 0)
	result := look(raw, 40, 80, runjson.Object{"_look_action": "tap 1"})
	got := TakePresented(result)
	if got == nil || got.Session != "s1" || got.W != 40 || got.H != 80 || !bytes.Equal(got.Raw, raw) || string(got.Action) != `"tap 1"` {
		t.Fatalf("presented %+v", got)
	}
	for _, key := range []string{"_presented", "_look_session", "_look_action"} {
		if _, kept := result[key]; kept {
			t.Errorf("%s stayed in the result", key)
		}
	}
	for name, result := range map[string]runjson.Object{
		"short":      look(raw[:len(raw)-4], 40, 80, nil),
		"no session": look(raw, 40, 80, runjson.Object{"_look_session": nil}),
		"float size": look(raw, 40, 80, runjson.Object{"w": json.Number("40.0")}),
		"too big":    look(screen(schema.MostPoints()/800+1, 800, 0, 0, 0, 0), schema.MostPoints()/800+1, 800, nil),
		"not base64": look(raw, 40, 80, runjson.Object{"_presented": "!!!!"}),
		"newline":    look(raw, 40, 80, runjson.Object{"_presented": packed(raw[:30]) + "\n"}),
		"not packed": look(raw, 40, 80, runjson.Object{"_presented": base64.StdEncoding.EncodeToString(raw)}),
		"too long":   look(raw, 40, 80, runjson.Object{"_presented": packed(append(raw, raw...))}),
	} {
		if TakePresented(result) != nil {
			t.Errorf("%s: a frame was taken", name)
		}
		if _, kept := result["_presented"]; kept {
			t.Errorf("%s: the private frame stayed in the result", name)
		}
	}
}

func TestAFirstLookHasNothingToCompareWith(t *testing.T) {
	raw := screen(40, 80, 0, 0, 0, 0)
	result := look(raw, 40, 80, nil)
	current := TakePresented(result)
	if png := Perceive(result, current, nil, false, true, true, NoAction); png != nil {
		t.Error("a first look with labels earned a picture")
	}
	if result["changed_vs_last"] != nil || result["verdict"] != "ok" || result["image_reason"] != nil {
		t.Errorf("result %s", runjson.Encode(result))
	}
	if _, has := result["changed_share"]; has {
		t.Error("changed_share without a last frame")
	}
	if _, has := result["changed_vs_last"]; !has {
		t.Error("changed_vs_last is null, not missing")
	}
	diff := look(raw, 40, 80, nil)
	Perceive(diff, TakePresented(diff), nil, true, true, true, NoAction)
	if got := string(runjson.Encode(diff["diff"])); got != `{"comparable":false,"sentence":"No earlier look to compare with"}` {
		t.Errorf("diff %s", got)
	}
	none := runjson.Object{}
	if Perceive(none, nil, nil, true, true, true, NoAction) != nil ||
		string(runjson.Encode(none)) != `{"diff":{"comparable":false,"sentence":"No presented frame is available"}}` {
		t.Errorf("no frame: %s", runjson.Encode(none))
	}
}

func TestASparseTreeEarnsItsPictureWhenAuto(t *testing.T) {
	raw := screen(40, 80, 0, 0, 0, 0)
	result := look(raw, 40, 80, runjson.Object{"labels_total": number(1)})
	png := Perceive(result, TakePresented(result), nil, false, true, true, NoAction)
	pic, err := DecodePNG(png)
	if err != nil || pic.W != 40 || pic.H != 80 || result["image_reason"] != "sparse-tree" {
		t.Fatalf("picture %v, result %s", err, runjson.Encode(result))
	}
	quiet := look(raw, 40, 80, runjson.Object{"labels_total": number(1)})
	if Perceive(quiet, TakePresented(quiet), nil, false, false, true, NoAction) != nil || quiet["image_reason"] != nil {
		t.Error("a picture without auto")
	}
	room := look(raw, 40, 80, runjson.Object{"labels_total": number(1)})
	if Perceive(room, TakePresented(room), nil, false, true, false, NoAction) != nil || room["image_reason"] != "sparse-tree" {
		t.Error("a picture without room, or no reason")
	}
	rows := look(raw, 40, 80, runjson.Object{"rows_total": true})
	delete(rows, "labels_total")
	Perceive(rows, TakePresented(rows), nil, false, true, true, NoAction)
	if rows["image_reason"] != "sparse-tree" { // True is 1 label
		t.Errorf("rows_total true: %s", runjson.Encode(rows))
	}
}

func TestAnUnchangedScreenAfterAnActionSaysSo(t *testing.T) {
	raw := screen(40, 80, 0, 0, 0, 0)
	first := look(raw, 40, 80, nil)
	last := TakePresented(first)
	Perceive(first, last, nil, false, true, true, NoAction)
	again := look(raw, 40, 80, nil)
	current := TakePresented(again)
	png := Perceive(again, current, last, false, true, true, AfterAction)
	if png == nil || again["changed_vs_last"] != false || again["verdict"] != "unchanged" || again["image_reason"] != "unchanged-after-action" ||
		string(runjson.Encode(again["changed_share"])) != "0.0" {
		t.Errorf("result %s", runjson.Encode(again))
	}
	// Without an action an unchanged screen is no reason; a new action the look itself names is one.
	idle := look(raw, 40, 80, nil)
	Perceive(idle, TakePresented(idle), last, false, true, true, NoAction)
	if idle["image_reason"] != nil {
		t.Errorf("idle: %s", runjson.Encode(idle))
	}
	acted := look(raw, 40, 80, runjson.Object{"_look_action": json.Number("2")})
	Perceive(acted, TakePresented(acted), last, false, true, true, NoAction)
	if acted["image_reason"] != "unchanged-after-action" {
		t.Errorf("observed action: %s", runjson.Encode(acted))
	}
	same := look(raw, 40, 80, runjson.Object{"_look_action": json.Number("2.0")})
	previous := TakePresented(look(raw, 40, 80, runjson.Object{"_look_action": json.Number("2")}))
	Perceive(same, TakePresented(same), previous, false, true, true, NoAction)
	if same["image_reason"] != nil {
		t.Errorf("the same action (2 == 2.0): %s", runjson.Encode(same))
	}
	// A deferred input whose effect said nothing changed: no last frame to compare with, and still the reason.
	deferred := look(raw, 40, 80, nil)
	Perceive(deferred, TakePresented(deferred), nil, false, true, true, AfterUnchanged)
	if deferred["image_reason"] != "unchanged-after-action" {
		t.Errorf("deferred: %s", runjson.Encode(deferred))
	}
}

func TestABlankScreenAndASystemAlertEarnTheirPicture(t *testing.T) {
	raw := screen(40, 80, 0, 0, 0, 0)
	blank := look(raw, 40, 80, runjson.Object{"blank_pct": json.Number("99.7"), "labels_total": number(0)})
	if Perceive(blank, TakePresented(blank), nil, false, true, true, NoAction) == nil || blank["verdict"] != "blank" ||
		blank["image_reason"] != "blank" {
		t.Errorf("blank: %s", runjson.Encode(blank))
	}
	alert := look(raw, 40, 80, runjson.Object{"system_alert": runjson.Object{"title": "Allow?"}})
	Perceive(alert, TakePresented(alert), nil, false, true, true, NoAction)
	if alert["image_reason"] != "system-alert" {
		t.Errorf("alert: %s", runjson.Encode(alert))
	}
}

func TestADiffCropsTheChangedBox(t *testing.T) {
	w, h := 120, 200
	before := look(screen(w, h, 0, 0, 0, 0), w, h, nil)
	last := TakePresented(before)
	after := look(screen(w, h, 30, 100, 20, 10), w, h, nil)
	png := Perceive(after, TakePresented(after), last, true, true, true, NoAction)
	diff, _ := after["diff"].(runjson.Object)
	if got := string(runjson.Encode(diff["bounds"])); got != `{"h":10,"w":20,"x":30,"y":100}` {
		t.Fatalf("diff %s", runjson.Encode(diff))
	}
	if diff["sentence"] != "Visible change" || diff["comparable"] != true || string(runjson.Encode(diff["changed_pct"])) != "0.83" {
		t.Errorf("diff %s", runjson.Encode(diff))
	}
	// The values frostline_lookdiff.diff_regions(bounds=True) and frostline_look.changed_share give for these frames.
	if got := string(runjson.Encode(diff["regions"])); got != `[{"h":16,"pct":26.0,"w":48,"x":16,"y":96}]` {
		t.Errorf("regions %s", got)
	}
	pic, err := DecodePNG(png)
	if err != nil || pic.W != 20 || pic.H != 10 || !bytes.Equal(pic.Pix[:4], []byte{20, 20, 20, 255}) {
		t.Fatalf("crop %v", err)
	}
	if after["changed_vs_last"] != true || string(runjson.Encode(after["changed_share"])) != "0.0117" {
		t.Errorf("result %s", runjson.Encode(after))
	}
	if _, has := after["image_reason"]; has {
		t.Error("a diff gives no image_reason")
	}
	still := look(screen(w, h, 0, 0, 0, 0), w, h, nil)
	if Perceive(still, TakePresented(still), last, true, true, true, NoAction) != nil {
		t.Error("a picture of no change")
	}
	if got := string(runjson.Encode(still["diff"])); got != `{"changed_pct":0.0,"comparable":true,"regions":[],"sentence":"No visible change"}` {
		t.Errorf("still %s", got)
	}
}

func TestADiffListsAtMostEightRegions(t *testing.T) {
	w, h := 200, 200
	changed := screen(w, h, 0, 0, 0, 0)
	for i := range 10 {
		x, y := (i%5)*40, (i/5)*100
		copy(changed[(y*w+x)*4:], []byte{0, 0, 0, 255})
	}
	delta, box := diffRegions(screen(w, h, 0, 0, 0, 0), changed, w, h)
	if delta["regions_more"] != number(2) || len(delta["regions"].([]any)) != 8 || box == nil { //nolint:forcetypeassert // the delta's shape
		t.Errorf("delta %s", runjson.Encode(delta))
	}
}

// A phone that folds has its clock in the corner, below no status bar: a minute that passed is no change there either, and the picture
// still shows it.
func TestAMinuteThatPassedOnAFoldingPhoneIsNoChange(t *testing.T) {
	for name, c := range map[string]struct {
		x, y int
		want bool
	}{
		"the clock":            {890, 40, false},
		"the app's own corner": {700, 40, true},
	} {
		last := TakePresented(look(screen(951, 669, 0, 0, 0, 0), 951, 669, nil))
		after := look(screen(951, 669, c.x, c.y, 30, 20), 951, 669, nil)
		png := Perceive(after, TakePresented(after), last, false, true, true, AfterAction)
		if after["changed_vs_last"] != c.want {
			t.Errorf("%s: %s", name, runjson.Encode(after))
		}
		if c.want {
			continue
		}
		pic, err := DecodePNG(png)
		if err != nil {
			t.Fatal(err)
		}
		if at := (c.y*951 + c.x) * 4; pic.Pix[at] != 20 {
			t.Errorf("%s is gone from the picture", name)
		}
	}
}
