package pictures

import (
	"bytes"
	"compress/flate"
	"encoding/base64"
	"encoding/json"
	"io"
	"sort"
	"strconv"
	"strings"

	"frostline/codemode/runjson"
	"frostline/schema"
)

const (
	// cell is the grid (in points) the changed regions are found on; maxRegions is how many are listed.
	cell       = 16
	maxRegions = 8
)

// MaxPresentedPixels bounds the presented frame a look hands the broker: the screen of the largest device type, in points.
var MaxPresentedPixels = int64(schema.MostPoints())

// maxPackedBytes bounds the deflated frame (observeverbs.PresentedFrame): a frame deflate cannot shrink grows by its stored blocks'
// headers, 5 bytes in 64 KiB.
var maxPackedBytes = int(MaxPresentedPixels)*4 + 4096

// Presented is the frame a look presented (frostline_lookdiff.take_presented): the look's session, its size, the action it
// followed (its JSON, null when none) and its RGBA pixels.
type Presented struct {
	Session string
	Action  json.RawMessage
	Raw     []byte
	W, H    int
}

// Action is what a look follows: no action, an action, or an action whose input the server left to settle had no visible effect
// (the broker's after_action False, True or "unchanged").
type Action int

const (
	// NoAction is a look that follows no action of the run.
	NoAction Action = iota
	// AfterAction is a look that follows an action.
	AfterAction
	// AfterUnchanged is a look after an action whose effect said the screen did not change.
	AfterUnchanged
)

// action is the look's action as Python holds it: nil, or the decoded JSON value.
func (p *Presented) action() any {
	v, err := runjson.Decode(p.Action)
	if err != nil {
		return nil
	}
	return v
}

// TakePresented is frostline_lookdiff.take_presented: it removes the private frame (_presented, _look_session, _look_action) from
// a look's result and returns it when its size is valid, else nil. The frame comes deflated (observeverbs.PresentedFrame).
func TakePresented(result runjson.Object) *Presented {
	encoded, session, action := result["_presented"], result["_look_session"], result["_look_action"]
	delete(result, "_presented")
	delete(result, "_look_session")
	delete(result, "_look_action")
	text, isText := encoded.(string)
	name, named := session.(string)
	w, wok := runjson.Int(result["w"])
	h, hok := runjson.Int(result["h"])
	// Python takes any w*h in (0, MAX]; a negative pair is no frame a look can present, and encoding one fails there.
	if !isText || !named || !wok || !hok || w <= 0 || h <= 0 || w > MaxPresentedPixels || h > MaxPresentedPixels ||
		w*h > MaxPresentedPixels || len(text) > 4*((maxPackedBytes+2)/3) || strings.ContainsAny(text, "\r\n") {
		return nil
	}
	packed, err := base64.StdEncoding.DecodeString(text)
	if err != nil {
		return nil
	}
	raw, err := io.ReadAll(io.LimitReader(flate.NewReader(bytes.NewReader(packed)), w*h*4+1))
	if err != nil || int64(len(raw)) != w*h*4 {
		return nil
	}
	return &Presented{Session: name, W: int(w), H: int(h), Action: runjson.Encode(action), Raw: raw}
}

// Perceive is frostline_lookdiff.perceive: it adds the look's verdict (changed_vs_last, changed_share, verdict, and diff or
// image_reason) to result from the presented frame current and the previous look's last, and returns the one picture the look
// earns, or nil. diff asks for the changed box against the last look; auto lets a blank, unchanged-after-action or sparse screen
// earn its picture; allowImage is whether a picture may be attached at all; after is the action the look follows.
func Perceive(result runjson.Object, current, last *Presented, diff, auto, allowImage bool, after Action) []byte {
	ready := result["state"] == "ready"
	labels, hasTotal := result["labels_total"]
	if !hasTotal {
		labels = result["rows_total"]
	}
	shown := int64(0)
	if b, ok := labels.(bool); ok {
		if b {
			shown = 1
		}
	} else if n, ok := runjson.Int(labels); ok {
		shown = n
	}
	if current == nil {
		if diff {
			result["diff"] = runjson.Object{"comparable": false, "sentence": "No presented frame is available"}
		}
		return nil
	}
	w, h, raw := current.W, current.H, current.Raw
	same := last != nil && last.Session == current.Session && last.W == w && last.H == h
	var before []byte
	if same {
		before = last.Raw
	}
	skip, _ := schema.SystemBars(w, h) // the status bar changes by itself
	var changed any
	if len(before) > 0 {
		changed = !bytes.Equal(below(withoutClock(raw, w, h), w, skip), below(withoutClock(before, w, h), w, skip))
	}
	result["changed_vs_last"] = changed
	if before != nil {
		if changed == true {
			result["changed_share"] = changedShare(withoutClock(raw, w, h), withoutClock(before, w, h), w, h, skip)
		} else {
			result["changed_share"] = runjson.Float(0)
		}
	}
	result["verdict"] = verdict(result["blank_pct"], changed, shown)
	observed := false
	if same {
		action := current.action()
		observed = runjson.Truthy(action) && !pyEqual(action, last.action())
	}
	reason := ""
	switch {
	case runjson.Truthy(result["system_alert"]):
		reason = "system-alert"
	case result["verdict"] == "blank":
		reason = "blank"
	case (changed == false && (after != NoAction || observed)) || (changed == nil && after == AfterUnchanged):
		reason = "unchanged-after-action"
	case ready && labels != nil && shown < 2:
		reason = "sparse-tree"
	}
	if diff {
		if before == nil {
			result["diff"] = runjson.Object{"comparable": false, "sentence": "No earlier look to compare with"}
			return nil
		}
		delta, box := diffRegions(before, raw, w, h)
		delta["comparable"] = true
		delta["sentence"] = "No visible change"
		result["diff"] = delta
		if box == nil {
			return nil
		}
		delta["sentence"] = "Visible change"
		if !allowImage {
			return nil
		}
		return EncodePNG(crop(raw, w, box), box[2], box[3], 1)
	}
	if reason != "" && auto {
		result["image_reason"] = reason
	}
	if allowImage && reason != "" && auto {
		return EncodePNG(raw, w, h, 1)
	}
	return nil
}

// withoutClock is the frame with nothing where the clock of a phone without a status bar stands (schema.ClockBoxes), and raw itself on any
// other screen.
func withoutClock(raw []byte, w, h int) []byte {
	boxes := schema.ClockBoxes(w, h)
	if len(boxes) == 0 || len(raw) != w*h*4 {
		return raw
	}
	raw = bytes.Clone(raw)
	for _, box := range boxes {
		for y := box[1]; y < box[1]+box[3]; y++ {
			clear(raw[(y*w+box[0])*4 : (y*w+box[0]+box[2])*4])
		}
	}
	return raw
}

// below is the frame under its first skip rows (frostline_look.content_hash hashes it: a clock tick is no change).
func below(raw []byte, w, skip int) []byte {
	return raw[min(len(raw), skip*w*4):]
}

// verdict is frostline_look.verdict: one word for an agent that only wants to know whether to look closer.
func verdict(blank, changed any, labels int64) string {
	if pct, ok := runjson.Number(blank); ok && pct >= 99.5 && labels == 0 {
		return "blank"
	}
	if changed == false {
		return "unchanged"
	}
	return "ok"
}

// changedShare is frostline_look.changed_share: the share (0..1) of every second pixel of every second row below skip that
// differs from the last frame, as a JSON float, or nil.
func changedShare(raw, last []byte, w, h, skip int) any {
	if len(raw) == 0 || len(last) == 0 || len(raw) != len(last) {
		return nil
	}
	if bytes.Equal(raw, last) {
		return runjson.Float(0)
	}
	const step = 2
	differ, n := 0, 0
	columns := (w + step - 1) / step
	for y := skip; y < h; y += step {
		ra, rb := raw[y*w*4:(y+1)*w*4], last[y*w*4:(y+1)*w*4]
		if bytes.Equal(ra, rb) {
			n += columns
			continue
		}
		for x := 0; x < w; x += step {
			n++
			if !bytes.Equal(ra[x*4:x*4+3], rb[x*4:x*4+3]) {
				differ++
			}
		}
	}
	if n == 0 {
		return nil
	}
	return runjson.Float(round(float64(differ)/float64(n), 4))
}

// diffRegions is frostline_lookdiff.diff_regions with bounds: every pixel is compared, and the box that holds every changed pixel
// comes back with the regions (nil when nothing changed).
func diffRegions(oldPix, newPix []byte, w, h int) (runjson.Object, []int) {
	cols, rows := (w+cell-1)/cell, (h+cell-1)/cell
	hits, samples := make([]int, cols*rows), make([]int, cols*rows)
	total, differing := 0, 0
	left, top, right, bottom := w, h, -1, -1
	for y := range h {
		ra, rb := oldPix[y*w*4:(y+1)*w*4], newPix[y*w*4:(y+1)*w*4]
		base := (y / cell) * cols
		total += w
		if bytes.Equal(ra, rb) {
			for x := range w {
				samples[base+x/cell]++
			}
			continue
		}
		for x := range w {
			samples[base+x/cell]++
			if !bytes.Equal(ra[x*4:x*4+3], rb[x*4:x*4+3]) {
				differing++
				hits[base+x/cell]++
				left, top, right, bottom = min(left, x), min(top, y), max(right, x), max(bottom, y)
			}
		}
	}
	type found struct {
		region runjson.Object
		hit    int
	}
	var regions []found
	seen := make([]bool, len(hits))
	for start := range hits {
		if hits[start] == 0 || seen[start] {
			continue
		}
		stack := []int{start}
		seen[start] = true
		r0, r1, c0, c1, hit := rows, -1, cols, -1, 0
		for len(stack) > 0 {
			cur := stack[len(stack)-1]
			stack = stack[:len(stack)-1]
			r, c := cur/cols, cur%cols
			r0, r1, c0, c1 = min(r0, r), max(r1, r), min(c0, c), max(c1, c)
			hit += hits[cur]
			for _, next := range [4][2]int{{r + 1, c}, {r - 1, c}, {r, c + 1}, {r, c - 1}} {
				nr, nc := next[0], next[1]
				if nr < 0 || nr >= rows || nc < 0 || nc >= cols {
					continue
				}
				if i := nr*cols + nc; hits[i] > 0 && !seen[i] {
					seen[i] = true
					stack = append(stack, i)
				}
			}
		}
		area := 0
		for r := r0; r <= r1; r++ {
			for c := c0; c <= c1; c++ {
				area += samples[r*cols+c]
			}
		}
		area = max(area, 1)
		regions = append(regions, found{runjson.Object{"x": number(c0 * cell), "y": number(r0 * cell),
			"w": number(min(w, (c1+1)*cell) - c0*cell), "h": number(min(h, (r1+1)*cell) - r0*cell),
			"pct": runjson.Float(round(100*float64(hit)/float64(area), 1))}, hit})
	}
	sort.SliceStable(regions, func(i, j int) bool { return regions[i].hit > regions[j].hit })
	listed := []any{}
	for i, g := range regions {
		if i < maxRegions {
			listed = append(listed, g.region)
		}
	}
	out := runjson.Object{"changed_pct": runjson.Float(0), "regions": listed}
	if total > 0 {
		out["changed_pct"] = runjson.Float(round(100*float64(differing)/float64(total), 2))
	}
	var box []int
	if differing > 0 {
		box = []int{left, top, right - left + 1, bottom - top + 1}
		out["bounds"] = runjson.Object{"x": number(box[0]), "y": number(box[1]), "w": number(box[2]), "h": number(box[3])}
	}
	if len(regions) > maxRegions {
		out["regions_more"] = number(len(regions) - maxRegions)
	}
	return out, box
}

// crop is frostline_look.crop_rgba of a box inside the frame.
func crop(raw []byte, w int, box []int) []byte {
	x, y, width, height := box[0], box[1], box[2], box[3]
	out := make([]byte, 0, width*height*4)
	for row := y; row < y+height; row++ {
		out = append(out, raw[(row*w+x)*4:(row*w+x+width)*4]...)
	}
	return out
}

// round is Python's round(v, digits): half to even on the exact binary value.
func round(v float64, digits int) float64 {
	out, err := strconv.ParseFloat(strconv.FormatFloat(v, 'f', digits, 64), 64)
	if err != nil {
		return v
	}
	return out
}

// pyEqual is Python's == of two decoded JSON values: numbers (and booleans, which are numbers there) by value.
func pyEqual(a, b any) bool {
	if x, ok := numeric(a); ok {
		y, isNumber := numeric(b)
		return isNumber && x == y
	}
	switch x := a.(type) {
	case nil:
		return b == nil
	case string:
		y, ok := b.(string)
		return ok && x == y
	case []any:
		y, ok := b.([]any)
		if !ok || len(x) != len(y) {
			return false
		}
		for i := range x {
			if !pyEqual(x[i], y[i]) {
				return false
			}
		}
		return true
	case runjson.Object:
		y, ok := b.(runjson.Object)
		if !ok || len(x) != len(y) {
			return false
		}
		for k, v := range x {
			other, has := y[k]
			if !has || !pyEqual(v, other) {
				return false
			}
		}
		return true
	}
	return false
}

func numeric(v any) (float64, bool) {
	switch x := v.(type) {
	case bool:
		if x {
			return 1, true
		}
		return 0, true
	case json.Number:
		f, err := strconv.ParseFloat(string(x), 64)
		return f, err == nil
	case int, int64, float64:
		return runjson.Number(x)
	}
	return 0, false
}
