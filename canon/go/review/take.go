package review

import (
	"archive/tar"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"image"
	"image/png"
	"io"
	"math"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/lazyre"
)

const (
	// maxPart bounds one file of a take that is read whole; a take's own recorder stops its layer list at 64 MiB.
	maxPart = 96 << 20
	// maxPixels bounds one picture of a take.
	maxPixels = 40_000_000
)

// ErrTake is a recording that cannot be read: damaged, without pictures, or no recording at all.
var ErrTake = errors.New("this is not a recording that can be compared")

func broken(format string, args ...any) error {
	return fmt.Errorf("%w: "+format, append([]any{ErrTake}, args...)...)
}

// Frame is a place on the screen in points: x, y, width and height.
type Frame [4]float64

func (f Frame) area() float64   { return f[2] * f[3] }
func (f Frame) right() float64  { return f[0] + f[2] }
func (f Frame) bottom() float64 { return f[1] + f[3] }

// Picture is one screen's pixels, three bytes each, at one pixel a point.
type Picture struct {
	rgb  []byte
	W, H int
}

func (p *Picture) at(i int) (r, g, b int) {
	return int(p.rgb[i*3]), int(p.rgb[i*3+1]), int(p.rgb[i*3+2])
}

// decode reads a picture of a take. What lies behind a see-through pixel is not looked at: a screen has none.
func decode(data []byte) (*Picture, error) {
	config, err := png.DecodeConfig(bytes.NewReader(data))
	if err != nil {
		return nil, fmt.Errorf("%w: a picture is damaged: %w", ErrTake, err)
	}
	if config.Width <= 0 || config.Height <= 0 || config.Width > maxPixels/config.Height {
		return nil, broken("a picture is too large")
	}
	img, err := png.Decode(bytes.NewReader(data))
	if err != nil {
		return nil, fmt.Errorf("%w: a picture is damaged: %w", ErrTake, err)
	}
	p := &Picture{W: config.Width, H: config.Height, rgb: make([]byte, 0, config.Width*config.Height*3)}
	four := func(pix []byte, stride int) {
		for y := range p.H {
			row := pix[y*stride : y*stride+p.W*4]
			for x := 0; x < len(row); x += 4 {
				p.rgb = append(p.rgb, row[x], row[x+1], row[x+2])
			}
		}
	}
	switch m := img.(type) {
	case *image.RGBA:
		four(m.Pix, m.Stride)
	case *image.NRGBA:
		four(m.Pix, m.Stride)
	default:
		for y := range p.H {
			for x := range p.W {
				r, g, b, _ := img.At(img.Bounds().Min.X+x, img.Bounds().Min.Y+y).RGBA()
				p.rgb = append(p.rgb, byte(r>>8), byte(g>>8), byte(b>>8)) // #nosec G115 -- 16 bits to their upper 8
			}
		}
	}
	return p, nil
}

// Element is one thing on the screen as Frostline read it. Its words come from the app, so they are only ever text.
type Element struct {
	Class string
	ID    string
	Label string
	Value string // what is written in it, for a field; never of a password
	State string // what else describes it, such as button or selected
	Frame Frame
	Up    int // the element that holds it, -1 for none
	Depth int
}

func (e *Element) words() string {
	if e.Label != "" {
		return e.Label
	}
	return e.Value
}

// place are a node's keys that say what and where it is. Every other plain value of it is its state.
func place(key string) bool {
	return slices.Contains([]string{"cls", "id", "label", "value", "text", "p", "c", "d", "i", "f", "fid", "vis", "empty"}, key)
}

type node map[string]json.RawMessage

func (n node) text(key string) (string, bool) {
	raw, has := n[key]
	if !has || string(raw) == "null" {
		return "", false
	}
	var s string
	if json.Unmarshal(raw, &s) != nil {
		s = string(raw) // a number or a flag, as it is written
	}
	return s, true
}

func (n node) whole(key string) (int, bool) {
	var v int
	raw, has := n[key]
	if !has || json.Unmarshal(raw, &v) != nil {
		return 0, false
	}
	return v, true
}

// state is what else a node says about itself, in the order of its names: "button", "traits 5".
func (n node) state() string {
	var names []string
	for key, raw := range n {
		if !place(key) && len(raw) > 0 && raw[0] != '{' && raw[0] != '[' && string(raw) != "false" && string(raw) != "null" {
			names = append(names, key)
		}
	}
	slices.Sort(names)
	for i, key := range names {
		raw := string(n[key])
		if raw == "true" {
			continue
		}
		said, _ := n.text(key)
		if f, err := strconv.ParseFloat(raw, 64); err == nil { // a number, not a text of digits
			said = number(f)
		}
		names[i] = key + " " + said
	}
	return strings.Join(names, ", ")
}

// readTree reads the screen's elements, those a person can see.
func readTree(data []byte) ([]Element, error) {
	if len(data) == 0 {
		return nil, nil
	}
	var file struct {
		Nodes []node `json:"nodes"`
	}
	if err := json.Unmarshal(data, &file); err != nil {
		return nil, fmt.Errorf("%w: its list of elements is damaged: %w", ErrTake, err)
	}
	type kept struct {
		n node
		f Frame
	}
	var list []kept
	at, parents := map[int]int{}, map[int]int{}
	for _, n := range file.Nodes {
		number, _ := n.whole("i")
		if up, has := n.whole("p"); has {
			parents[number] = up
		}
		var f []float64
		if string(n["vis"]) == "false" || json.Unmarshal(n["f"], &f) != nil || len(f) != 4 {
			continue
		}
		at[number] = len(list)
		list = append(list, kept{n, Frame{tenth(f[0]), tenth(f[1]), tenth(f[2]), tenth(f[3])}})
	}
	out := make([]Element, len(list))
	for k, item := range list {
		e := Element{Frame: item.f, Up: -1, State: item.n.state()}
		e.Class, _ = item.n.text("cls")
		e.ID, _ = item.n.text("id")
		e.Label, _ = item.n.text("label")
		if secure := string(item.n["secure"]); secure == "" || secure == "false" || secure == "null" || secure == "0" || secure == `""` {
			var has bool
			if e.Value, has = item.n.text("value"); !has {
				e.Value, _ = item.n.text("text")
			}
		}
		e.Depth, _ = item.n.whole("d")
		// The nearest one that is seen holds it, when its own parent is not. A list that goes in circles ends after its length.
		up, has := item.n.whole("p")
		for range len(file.Nodes) + 1 {
			if !has || up == -1 {
				break
			}
			if place, seen := at[up]; seen {
				e.Up = place
				break
			}
			up, has = parents[up]
		}
		out[k] = e
	}
	return out, nil
}

// Shot is one picture of a take and when it was shown.
type shot struct {
	png   []byte
	ms    float64
	drawn float64 // present_ns / 1e6 as the recording has it; ms of a picture from before the recording is the recording's start
}

// Take is one recording that Frostline kept: its pictures with their own times, the elements at both ends, and every layer's way.
type Take struct {
	ID     TakeID // the recording's name, for an answer that points at it
	motion *Moving
	shots  []shot
	// mosaics are the pictures in blocks, made when somebody asks: a review reads one take several times.
	mosaics []*mosaic
	slides  []*slid   // where the page is in each of them, nil where it stands
	open    []Element // the screen when it began
	close   []Element // and when it ended
	cut     bool      // it reached its longest time, so what came after is missing
}

var frameName = lazyre.New(`^frames/\d{6}\.png$`) //nolint:gochecknoglobals // a constant pattern

// ReadTake reads a kept recording: the tar archive `frostline artifacts save` writes, and what a script's d.record keeps.
func ReadTake(from io.Reader) (*Take, error) {
	files := map[string][]byte{}
	archive := tar.NewReader(from)
	for {
		head, err := archive.Next()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return nil, fmt.Errorf("%w: it is damaged: %w", ErrTake, err)
		}
		name := strings.TrimPrefix(head.Name, "./")
		wanted := frameName.MatchString(name) || slices.Contains([]string{"frames.json", "live.json", "motion/motion.jsonl", "motion/summary.json", "motion/tree-start.json", "motion/tree-stop.json"}, name)
		if head.Typeflag != tar.TypeReg || !wanted {
			continue
		}
		if head.Size > maxPart {
			return nil, broken("%s is too large", name)
		}
		body, err := io.ReadAll(io.LimitReader(archive, maxPart))
		if err != nil {
			return nil, fmt.Errorf("%w: it is damaged: %w", ErrTake, err)
		}
		files[name] = body
	}
	return takeOf(files)
}

func takeOf(files map[string][]byte) (*Take, error) {
	var frames struct {
		Frames []struct {
			Before  bool    `json:"before_start"`
			Number  int     `json:"i"`
			Present float64 `json:"present_ns"`
		} `json:"frames"`
		Composed struct {
			Start float64 `json:"window_start_ns"`
		} `json:"composed"`
	}
	if json.Unmarshal(files["frames.json"], &frames) != nil {
		return nil, broken("it has no list of pictures")
	}
	var live struct {
		Seconds float64 `json:"seconds"`
		Host    float64 `json:"host_s"`
		App     float64 `json:"elapsed_app_s"`
	}
	if json.Unmarshal(files["live.json"], &live) != nil {
		return nil, broken("it does not say how long it ran")
	}
	out := &Take{cut: live.Host >= live.Seconds-0.02 || live.App >= live.Seconds-0.02}
	for _, f := range frames.Frames {
		picture := files[fmt.Sprintf("frames/%06d.png", f.Number)]
		if picture == nil {
			continue
		}
		ms := f.Present / 1e6
		if f.Before {
			ms = max(ms, frames.Composed.Start/1e6)
		}
		out.shots = append(out.shots, shot{png: picture, ms: ms, drawn: f.Present / 1e6})
	}
	if len(out.shots) == 0 {
		return nil, broken("it has no pictures")
	}
	slices.SortStableFunc(out.shots, func(a, b shot) int { return compare(a.ms, b.ms) })
	var err error
	if out.open, err = readTree(files["motion/tree-start.json"]); err != nil {
		return nil, err
	}
	if out.close, err = readTree(files["motion/tree-stop.json"]); err != nil {
		return nil, err
	}
	if lines, has := files["motion/motion.jsonl"]; has {
		if out.motion, err = readMotion(lines, files["motion/summary.json"]); err != nil {
			return nil, err
		}
	}
	return out, nil
}

// Moment is one picture of a movement: ms since the movement's start, as MotionFrame has it.
type Moment struct {
	PNG []byte
	MS  float64
}

// Between is each new picture from just before a movement starts until it stands still. review/pr/frames.py makes the same list for the page,
// with the same numbers: 17 ms for the picture it starts from, 34 ms after its end, and at most 120 pictures.
func (t *Take) Between(starts, ends float64) []Moment {
	const before, after, most = 17, 34, 120
	shots := slices.Clone(t.shots)
	slices.SortStableFunc(shots, func(a, b shot) int { return compare(a.drawn, b.drawn) })
	var out []Moment
	for _, s := range shots {
		switch {
		case s.drawn < starts-before/2.0:
			out = []Moment{{PNG: s.png}}
		case s.drawn <= ends+after && (len(out) == 0 || !bytes.Equal(out[len(out)-1].PNG, s.png)):
			out = append(out, Moment{PNG: s.png, MS: s.drawn - starts + before})
		}
	}
	if len(out) <= most {
		return out
	}
	thin := make([]Moment, most)
	for i := range thin {
		thin[i] = out[int(math.Round(float64(i)*float64(len(out)-1)/(most-1)))]
	}
	return thin
}

// SumOf is the sha256 of data.
func SumOf(data []byte) Sum {
	sum := sha256.Sum256(data)
	return Sum("sha256:" + hex.EncodeToString(sum[:]))
}

func compare(a, b float64) int {
	switch {
	case a < b:
		return -1
	case a > b:
		return 1
	}
	return 0
}

// Screen is one screen that stands still: its elements, its picture and what a person would call it.
type Screen struct {
	Picture *Picture
	Title   string // what tells one screen from another
	Called  string // its name for a person
	Tree    []Element
}

// Opens is the screen a take begins on.
func (t *Take) Opens() (*Screen, error) { return screenOf(t.open, t.shots[0].png) }

// Closes is the screen a take ends on.
func (t *Take) Closes() (*Screen, error) { return screenOf(t.close, t.shots[len(t.shots)-1].png) }

func screenOf(tree []Element, data []byte) (*Screen, error) {
	picture, err := decode(data)
	if err != nil {
		return nil, err
	}
	return &Screen{Picture: picture, Tree: tree, Title: titleOf(tree), Called: calledOf(tree)}, nil
}
