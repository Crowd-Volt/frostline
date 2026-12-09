// Package motion reads the app's per-frame layer export and answers what moved and how: the port of frostline_motion.py's
// reader and analysis (lab 4 L4-0196, L4-0197). It is pure: it reads the export's bytes and does arithmetic.
//
// Source: the app's per-frame layer export (the observer's "motion" verb). Every display-link tick of the app the observer writes
// the layers whose presentation values changed (frame in points, opacity, effective opacity, transform scale/rotation/translation,
// hidden) to frostline-motion.jsonl, a two-segment ring. Times are the app's CACurrentMediaTime, the device's CLOCK_MONOTONIC.
package motion

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"sort"
	"strconv"
	"strings"
	"unicode"

	"frostline/domain/observe"
)

// Channels are the names of the twelve values of a layer record, in the export's order.
var channelNames = []string{"x", "y", "w", "h", "opacity", "eff_opacity", "sx", "sy", "rot", "tx", "ty", "hidden"}

// DefaultChannels are the channels analyze looks at (eff_opacity only by name).
var DefaultChannels = []string{"cx", "cy", "w", "h", "opacity", "sx", "sy", "rot"}

// ErrNoExport is the error of a folder that holds no export; its text is the one the Python verb gave.
type ErrNoExport struct{ Where string }

func (e *ErrNoExport) Error() string {
	return "no motion export in " + e.Where + " (frostline record DIR --layers)"
}

// Error is a refusal of the reader or the analysis, with the text the Python verb gave.
type Error struct{ Message string }

func (e *Error) Error() string { return e.Message }

func fail(format string, args ...any) error { return &Error{Message: fmt.Sprintf(format, args...)} }

// Num is a number as the app wrote it: Python's json read it as an int or a float and writes it back the same.
type Num struct {
	F     float64
	Float bool
}

// MarshalJSON writes the number as Python's json.dumps writes it.
func (n Num) MarshalJSON() ([]byte, error) {
	if n.Float || n.F != math.Trunc(n.F) || math.Abs(n.F) >= 1e15 {
		return observe.PyFloat(n.F).MarshalJSON()
	}
	return []byte(strconv.FormatInt(int64(n.F), 10)), nil
}

// Values is one layer's twelve values at a frame.
type Values [12]Num

// Frame is one display-link tick of the app.
type Frame struct{ T float64 }

type change struct {
	values *Values // nil: the layer is gone
	frame  int
}

// Layer is a layer record as the app wrote it (the keys the readers use).
type Layer struct {
	text   map[string]json.RawMessage
	id     int64
	parent int64
}

func (l *Layer) str(key string) string {
	if l == nil {
		return ""
	}
	var s string
	_ = json.Unmarshal(l.text[key], &s)
	return s
}

// rawText is a key of the record as written, null when the layer or the key is not there.
func (l *Layer) rawText(key string) json.RawMessage {
	if l == nil || l.text[key] == nil {
		return json.RawMessage("null")
	}
	return l.text[key]
}

// parentID is the layer's parent record, 0 for none.
func (l *Layer) parentID() int64 {
	if l == nil {
		return 0
	}
	return l.parent
}

func (l *Layer) has(key string) bool {
	if l == nil {
		return false
	}
	v, ok := l.text[key]
	return ok && string(v) != "null"
}

// Export is the export replayed: its frames, its layers, and each layer's sparse changes.
type Export struct {
	Layers      map[int64]*Layer
	Changes     map[int64][]change
	TreeStart   *Tree
	TreeStop    *Tree
	Dir         string
	LayerOrder  []int64
	Frames      []Frame
	ChangeOrder []int64
	T0          float64
}

// Tree is a ui-tree the export was captured with: the nodes' labels and frames.
type Tree struct {
	Nodes []TreeNode
}

// TreeNode is the part of a ui-tree node the label match reads.
type TreeNode struct {
	Label, Text, ID string
	F               []float64
}

// Source is where the export's bytes come from: its files in order (older segment first), the folder it sits in, and the two
// trees beside it.
type Source struct {
	Files     []io.Reader
	Dir       string
	TreeStart []byte
	TreeStop  []byte
}

// maxLine is the longest line of an export that is read.
const maxLine = 16 << 20

// Load replays an export. where is the name the refusals use.
func Load(src *Source, where string) (*Export, error) {
	if len(src.Files) == 0 {
		return nil, &ErrNoExport{Where: where}
	}
	mo := &Export{Layers: map[int64]*Layer{}, Changes: map[int64][]change{}, Dir: src.Dir}
	lastN := int64(-1)
	for _, file := range src.Files {
		reader := bufio.NewReaderSize(file, 1<<20)
		for {
			line, err := readLine(reader)
			if len(bytes.TrimSpace(line)) > 0 {
				mo.line(line, &lastN)
			}
			if err != nil {
				break
			}
		}
	}
	if len(mo.Frames) == 0 {
		return nil, fail("the export in %s has no frames yet", where)
	}
	mo.T0 = mo.Frames[0].T
	mo.TreeStart, mo.TreeStop = readTree(src.TreeStart), readTree(src.TreeStop)
	return mo, nil
}

// readLine is one line, never buffering more than maxLine of it: a line no export writes is skipped like a torn one (nil).
func readLine(r *bufio.Reader) ([]byte, error) {
	var line []byte
	skipped := false
	for {
		chunk, err := r.ReadSlice('\n')
		if !skipped {
			if len(line)+len(chunk) > maxLine {
				line, skipped = nil, true
			} else {
				line = append(line, chunk...)
			}
		}
		if errors.Is(err, bufio.ErrBufferFull) {
			continue
		}
		return line, err //nolint:wrapcheck // io.EOF ends the file
	}
}

func decode(line []byte) (map[string]any, bool) {
	dec := json.NewDecoder(bytes.NewReader(line))
	dec.UseNumber()
	var record map[string]any
	if dec.Decode(&record) != nil || record == nil {
		return nil, false // a torn last line of a live segment
	}
	return record, true
}

func asNum(v any) (Num, bool) {
	switch t := v.(type) {
	case json.Number:
		f, err := t.Float64()
		if err != nil {
			return Num{}, false
		}
		text := string(t)
		return Num{F: f, Float: strings.ContainsAny(text, ".eE")}, true
	case bool:
		if t {
			return Num{F: 1}, true
		}
		return Num{}, true
	}
	return Num{}, false
}

func asInt(v any) (int64, bool) {
	n, ok := asNum(v)
	if !ok {
		return 0, false
	}
	return int64(n.F), true
}

func (mo *Export) line(line []byte, lastN *int64) {
	record, ok := decode(line)
	if !ok {
		return
	}
	switch record["k"] {
	case "L":
		id, ok := asInt(record["id"])
		if !ok {
			return
		}
		if _, have := mo.Layers[id]; have {
			return
		}
		layer := &Layer{id: id, text: map[string]json.RawMessage{}}
		for key, value := range record {
			if raw, err := json.Marshal(value); err == nil {
				layer.text[key] = raw
			}
		}
		if p, ok := asInt(record["p"]); ok {
			layer.parent = p
		}
		mo.Layers[id] = layer
		mo.LayerOrder = append(mo.LayerOrder, id)
	case "F":
		n, ok := asInt(record["n"])
		if !ok || n <= *lastN {
			return // the newer segment's keyframe repeats nothing new in time
		}
		t, ok := asNum(record["t"])
		if !ok {
			return
		}
		*lastN = n
		index := len(mo.Frames)
		mo.Frames = append(mo.Frames, Frame{T: t.F})
		if rows, ok := record["ch"].([]any); ok {
			for _, row := range rows {
				cells, ok := row.([]any)
				if !ok || len(cells) < 1 {
					continue
				}
				id, ok := asInt(cells[0])
				if !ok {
					continue
				}
				var values Values
				for i := 0; i < 12 && i+1 < len(cells); i++ {
					values[i], _ = asNum(cells[i+1])
				}
				mo.addChange(id, change{frame: index, values: &values})
			}
		}
		if gone, ok := record["gone"].([]any); ok {
			for _, g := range gone {
				if id, ok := asInt(g); ok {
					mo.addChange(id, change{frame: index})
				}
			}
		}
	}
}

func (mo *Export) addChange(id int64, c change) {
	if _, have := mo.Changes[id]; !have {
		mo.ChangeOrder = append(mo.ChangeOrder, id)
	}
	mo.Changes[id] = append(mo.Changes[id], c)
}

func readTree(raw []byte) *Tree {
	if len(raw) == 0 {
		return nil
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	var doc map[string]any
	if dec.Decode(&doc) != nil {
		return nil
	}
	tree := &Tree{}
	nodes, _ := doc["nodes"].([]any)
	for _, n := range nodes {
		node, ok := n.(map[string]any)
		if !ok {
			continue
		}
		var out TreeNode
		out.Label, _ = node["label"].(string)
		out.Text, _ = node["text"].(string)
		out.ID, _ = node["id"].(string)
		if f, ok := node["f"].([]any); ok && len(f) >= 4 {
			for _, c := range f[:4] {
				v, _ := asNum(c)
				out.F = append(out.F, v.F)
			}
		}
		tree.Nodes = append(tree.Nodes, out)
	}
	return tree
}

// Sample is one frame of a layer's series: its time and its values, nil when the layer is gone.
type Sample struct {
	V *Values
	T float64
}

// Series is every frame from the layer's first appearance, the values carried between changes.
func (mo *Export) Series(id int64) []Sample {
	changes := mo.Changes[id]
	if len(changes) == 0 {
		return nil
	}
	var out []Sample
	var cur *Values
	k := 0
	for i := changes[0].frame; i < len(mo.Frames); i++ {
		for k < len(changes) && changes[k].frame == i {
			cur = changes[k].values
			k++
		}
		out = append(out, Sample{T: mo.Frames[i].T, V: cur})
	}
	return out
}

// Name is the label of a layer: its accessibility label, text, identifier or name.
func (mo *Export) Name(id int64) string {
	layer := mo.Layers[id]
	for _, key := range []string{"ax", "tx", "ai", "n"} {
		if s := layer.str(key); s != "" {
			return s
		}
	}
	return ""
}

// Object is a JSON object that keeps the order its keys were set in, as the Python dicts do.
type Object struct {
	vals map[string]field
	keys []string
}

// field is one value of an Object, in JSON, with what the readers of a result ask of it.
type field struct {
	text  string
	raw   json.RawMessage
	whole int64
	items int
}

// NewObject is an empty object.
func NewObject() *Object { return &Object{vals: map[string]field{}} }

// set adds or replaces a key; a new key goes last.
func (o *Object) set(key string, v any) *Object {
	if _, have := o.vals[key]; !have {
		o.keys = append(o.keys, key)
	}
	raw, err := marshal(v)
	if err != nil {
		raw = json.RawMessage("null")
	}
	f := field{raw: raw}
	switch t := v.(type) {
	case string:
		f.text = t
	case int64:
		f.whole = t
	case []*Object:
		f.items = len(t)
	}
	o.vals[key] = f
	return o
}

func (o *Object) get(key string) (field, bool) { v, ok := o.vals[key]; return v, ok }

func (o *Object) float(key string) float64 {
	var f float64
	_ = json.Unmarshal(o.vals[key].raw, &f)
	return f
}

// SetRaw adds or replaces a key with a value already in JSON; a new key goes last.
func (o *Object) SetRaw(key string, raw json.RawMessage) *Object { return o.set(key, raw) }

// Raw is a key's value as JSON, null when it is not there.
func (o *Object) Raw(key string) json.RawMessage {
	if v, ok := o.vals[key]; ok {
		return v.raw
	}
	return json.RawMessage("null")
}

// String is a key's value when it is text, "" when it is not.
func (o *Object) String(key string) string { return o.vals[key].text }

// Int is a key's value when it is a whole number, 0 when it is not.
func (o *Object) Int(key string) int64 { return o.vals[key].whole }

// Count is the number of items of a key that is a list of objects.
func (o *Object) Count(key string) int { return o.vals[key].items }

// Keys are the keys in order.
func (o *Object) Keys() []string { return o.keys }

// MarshalJSON writes the keys in the order they were set.
func (o *Object) MarshalJSON() ([]byte, error) {
	var out bytes.Buffer
	out.WriteByte('{')
	for i, key := range o.keys {
		if i != 0 {
			out.WriteByte(',')
		}
		k, _ := json.Marshal(key)
		out.Write(k)
		out.WriteByte(':')
		out.Write(o.vals[key].raw)
	}
	out.WriteByte('}')
	return out.Bytes(), nil
}

func marshal(v any) ([]byte, error) {
	var out bytes.Buffer
	enc := json.NewEncoder(&out)
	enc.SetEscapeHTML(false)
	switch t := v.(type) {
	case float64:
		v = observe.PyFloat(t)
	case []float64:
		list := make([]observe.PyFloat, len(t))
		for i, f := range t {
			list[i] = observe.PyFloat(f)
		}
		v = list
	}
	if err := enc.Encode(v); err != nil {
		return nil, fmt.Errorf("encode: %w", err)
	}
	return bytes.TrimRight(out.Bytes(), "\n"), nil
}

// Describe names a layer: its id, label, class, layer class, parent, and the nearest labelled ancestor when it has no label.
func (mo *Export) Describe(id int64) *Object {
	layer := mo.Layers[id]
	d := NewObject().set("id", id)
	label := mo.Name(id)
	if label != "" {
		d.set("label", label)
	}
	if s := layer.str("v"); s != "" {
		d.set("class", s)
	} else if layer.has("c") {
		d.set("class", layer.rawText("c"))
	}
	if layer.has("c") {
		d.set("layer_class", layer.rawText("c"))
	}
	if layer.has("p") {
		d.set("parent", layer.parentID())
	}
	if label == "" { // script-driven and SwiftUI leaves often have no label: name the nearest labelled ancestor
		p, seen := int64(0), 0
		if layer.has("p") {
			p = layer.parentID()
		}
		for p != 0 && seen < 40 {
			if name := mo.Name(p); name != "" {
				d.set("within", name)
				d.set("within_id", p)
				break
			}
			parent := mo.Layers[p]
			p = 0
			if parent.has("p") {
				p = parent.parentID()
			}
			seen++
		}
	}
	return d
}

func (mo *Export) parentOf(id int64) int64 {
	layer := mo.Layers[id]
	if layer.has("p") {
		return layer.parentID()
	}
	return 0
}

// Depth is how many parents a layer has.
func (mo *Export) Depth(id int64) int {
	d, seen := 0, map[int64]bool{}
	for id != 0 && !seen[id] {
		seen[id] = true
		id = mo.parentOf(id)
		d++
	}
	return d
}

// Activity is how much an element moved: summed |change| of its centre (points) + 100 x opacity + 100 x scale, over the export.
func (mo *Export) Activity(id int64) float64 {
	var s []*Values
	for _, sample := range mo.Series(id) {
		if sample.V != nil {
			s = append(s, sample.V)
		}
	}
	tot := 0.0
	for i := 1; i < len(s); i++ {
		a, b := s[i-1], s[i]
		tot += math.Abs((b[0].F+b[2].F/2)-(a[0].F+a[2].F/2)) + math.Abs((b[1].F+b[3].F/2)-(a[1].F+a[3].F/2))
		tot += 100*math.Abs(b[5].F-a[5].F) + 100*math.Abs(b[6].F-a[6].F) + 100*math.Abs(b[7].F-a[7].F)
	}
	return tot
}

func fold(s string) string {
	var b strings.Builder
	for _, r := range s {
		b.WriteString(observe.FoldRune(r))
	}
	return strings.TrimFunc(b.String(), func(r rune) bool { return unicode.IsSpace(r) || r >= 0x1c && r <= 0x1f })
}

// Resolve is the layer id for --element: an id (number or #id), else a label (layer ax/text/identifier/name, exact then
// contains; the outermost matching layer wins), else a ui-tree node with that label matched to the layer whose frame fits it best.
func (mo *Export) Resolve(element string) (int64, error) {
	e := strings.TrimLeft(element, "#")
	if isDigits(e) {
		id, err := strconv.ParseInt(e, 10, 64)
		if err != nil || mo.Layers[id] == nil {
			return 0, fail("no layer %s in this export", e)
		}
		return id, nil
	}
	want := fold(element)
	for _, exact := range []bool{true, false} {
		var hits []int64
		for _, id := range mo.LayerOrder {
			if _, moved := mo.Changes[id]; !moved {
				continue
			}
			layer := mo.Layers[id]
			for _, key := range []string{"ax", "tx", "ai", "n"} {
				if s := layer.str(key); s != "" && (exact && fold(s) == want || !exact && strings.Contains(fold(s), want)) {
					hits = append(hits, id)
					break
				}
			}
		}
		if len(hits) == 0 {
			continue
		}
		set := map[int64]bool{}
		for _, h := range hits {
			set[h] = true
		}
		var outer []int64
		for _, h := range hits {
			if !mo.hasAncestorIn(h, set) {
				outer = append(outer, h)
			}
		}
		activity := map[int64]float64{}
		for _, h := range outer {
			activity[h] = mo.Activity(h)
		}
		sort.SliceStable(outer, func(i, j int) bool {
			a, b := outer[i], outer[j]
			if activity[a] != activity[b] {
				return -activity[a] < -activity[b]
			}
			return mo.Depth(a) < mo.Depth(b)
		})
		if len(outer) == 0 {
			return 0, fail("no layer is labelled %s", want)
		}
		return outer[0], nil
	}
	for i, tree := range []*Tree{mo.TreeStart, mo.TreeStop} {
		node := treeNode(tree, want)
		if node == nil {
			continue
		}
		t := mo.Frames[len(mo.Frames)-1].T
		if i == 0 {
			t = mo.Frames[0].T
		}
		if id, ok := mo.matchFrame(node.F, t); ok {
			return id, nil
		}
	}
	return 0, fail("no element labelled %s in this export (frostline look shows the labels to name)", observe.PyRepr(element))
}

func isDigits(s string) bool {
	if s == "" {
		return false
	}
	for _, r := range s {
		if r < '0' || r > '9' {
			return false
		}
	}
	return true
}

func (mo *Export) hasAncestorIn(id int64, set map[int64]bool) bool {
	p, seen := mo.parentOf(id), map[int64]bool{}
	for p != 0 && !seen[p] {
		if set[p] {
			return true
		}
		seen[p] = true
		p = mo.parentOf(p)
	}
	return false
}

func treeNode(tree *Tree, want string) *TreeNode {
	if tree == nil {
		return nil
	}
	for _, exact := range []bool{true, false} {
		for i := range tree.Nodes {
			n := &tree.Nodes[i]
			if len(n.F) < 4 {
				continue
			}
			for _, s := range []string{n.Label, n.Text, n.ID} {
				if s != "" && (exact && fold(s) == want || !exact && strings.Contains(fold(s), want)) {
					return n
				}
			}
		}
	}
	return nil
}

func (mo *Export) matchFrame(f []float64, t float64) (int64, bool) {
	best, score := int64(0), 0.0
	found := false
	for _, id := range mo.ChangeOrder {
		v := mo.valueAt(id, t)
		if v == nil {
			continue
		}
		if s := iou(f, []float64{v[0].F, v[1].F, v[2].F, v[3].F}); s > score {
			best, score, found = id, s, true
		}
	}
	return best, found && score >= 0.5
}

func iou(a, b []float64) float64 {
	ax0, ay0, ax1, ay1 := a[0], a[1], a[0]+a[2], a[1]+a[3]
	bx0, by0, bx1, by1 := b[0], b[1], b[0]+b[2], b[1]+b[3]
	iw, ih := math.Max(0, math.Min(ax1, bx1)-math.Max(ax0, bx0)), math.Max(0, math.Min(ay1, by1)-math.Max(ay0, by0))
	inter := iw * ih
	union := a[2]*a[3] + b[2]*b[3] - inter
	if union > 0 {
		return inter / union
	}
	return 0
}

func (mo *Export) valueAt(id int64, t float64) *Values {
	var v *Values
	for _, s := range mo.Series(id) {
		if s.T > t {
			break
		}
		v = s.V
	}
	return v
}

// ChannelOf is one channel of a sample: cx and cy are the centre.
func ChannelOf(v *Values, channel string) (float64, bool, error) {
	if v == nil {
		return 0, false, nil
	}
	switch channel {
	case "cx":
		return v[0].F + v[2].F/2, true, nil
	case "cy":
		return v[1].F + v[3].F/2, true, nil
	}
	for i, name := range channelNames {
		if name == channel {
			return v[i].F, true, nil
		}
	}
	return 0, false, fail("no channel %s (%s)", observe.PyRepr(channel), strings.Join(append([]string{"cx", "cy"}, channelNames...), ", "))
}

// Timeline is the sampled values of one element, every Nth sample.
func (mo *Export) Timeline(id int64, every int) []*Object {
	var rows []*Object
	for k, s := range mo.Series(id) {
		if k%every != 0 {
			continue
		}
		row := NewObject().set("t", observe.Round(s.T-mo.T0, 6))
		if s.V == nil {
			rows = append(rows, row.set("gone", true))
			continue
		}
		v := s.V
		row.set("x", v[0]).set("y", v[1]).set("w", v[2]).set("h", v[3]).
			set("cx", observe.Round(v[0].F+v[2].F/2, 3)).set("cy", observe.Round(v[1].F+v[3].F/2, 3)).
			set("opacity", v[4]).set("eff_opacity", v[5]).set("sx", v[6]).set("sy", v[7]).set("rot", v[8]).
			set("tx", v[9]).set("ty", v[10]).set("hidden", v[11].F != 0)
		rows = append(rows, row)
	}
	return rows
}

// Moved lists the elements that moved, most first, one per labelled subtree.
func (mo *Export) Moved(top int) []*Object {
	type scored struct {
		id       int64
		activity float64
	}
	var all []scored
	for _, id := range mo.ChangeOrder {
		if a := mo.Activity(id); a > 1.0 {
			all = append(all, scored{id, a})
		}
	}
	depth := map[int64]int{}
	for _, s := range all {
		depth[s.id] = mo.Depth(s.id)
	}
	sort.SliceStable(all, func(i, j int) bool {
		a, b := -observe.Round(all[i].activity, 1), -observe.Round(all[j].activity, 1)
		if a != b {
			return a < b
		}
		return depth[all[i].id] < depth[all[j].id]
	})
	out := []*Object{}
	seen := map[string]bool{}
	for _, s := range all {
		name := mo.Name(s.id)
		if name != "" && seen[name] {
			continue
		}
		if name != "" {
			seen[name] = true
		}
		out = append(out, mo.Describe(s.id).set("activity", observe.Round(s.activity, 1)))
		if len(out) >= top {
			break
		}
	}
	return out
}

// SpanS is the export's span: first to last frame, or the capture window (the layer export's start to stop) when longer.
func (mo *Export) SpanS(window float64) float64 {
	span := mo.Frames[len(mo.Frames)-1].T - mo.T0
	return observe.Round(math.Max(span, window), 4)
}
