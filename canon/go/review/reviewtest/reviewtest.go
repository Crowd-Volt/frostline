// Package reviewtest draws recordings as `frostline record --keep --layers` keeps them, for the tests of a review: screens of plain boxes,
// so no test needs a phone or an app.
package reviewtest

import (
	"archive/tar"
	"bytes"
	"cmp"
	"encoding/json"
	"fmt"
	"image"
	"image/color"
	"image/png"
	"slices"
)

// The screen's size in points. One point is one pixel here.
const (
	W = 200
	H = 400
)

// Thing is one element: a box with a name.
type Thing struct {
	Label, ID, Class, Value string
	X, Y, W, H              int
	Caret                   [2]int // the size of a mark drawn into it, which is no element
	Colour                  color.RGBA
	Ink                     bool // stripes, as text looks
	Clear                   bool // it draws nothing: what lies under it shows
}

// Shown is a screen, from the back to the front.
type Shown []Thing

// Text is a line of text at x, y.
func Text(label string, x, y int) Thing {
	return Thing{Label: label, Class: "UILabel", X: x, Y: y, W: 100, H: 20, Colour: color.RGBA{R: 20, G: 20, B: 20, A: 255}, Ink: true}
}

// Title is a screen's own title.
func Title(label string) Thing {
	t := Text(label, 30, 44)
	t.W, t.H = 140, 46
	return t
}

// Button is a button at x, y in a colour.
func Button(label string, x, y int, c color.RGBA) Thing {
	return Thing{Label: label, Class: "UIButton", X: x, Y: y, W: 120, H: 40, Colour: c}
}

// Blue is a colour for tests.
func Blue() color.RGBA { return color.RGBA{R: 30, G: 90, B: 220, A: 255} }

// Red is a colour for tests.
func Red() color.RGBA { return color.RGBA{R: 220, G: 40, B: 40, A: 255} }

// Green is a colour for tests.
func Green() color.RGBA { return color.RGBA{R: 30, G: 160, B: 70, A: 255} }

// Change is the screen with one thing of it changed.
func (s Shown) Change(label string, by func(*Thing)) Shown {
	out := slices.Clone(s)
	for i := range out {
		if out[i].Label == label {
			by(&out[i])
		}
	}
	return out
}

// Without is the screen without one thing.
func (s Shown) Without(label string) Shown {
	return slices.DeleteFunc(slices.Clone(s), func(t Thing) bool { return t.Label == label })
}

// Off is a page over the screen under it, so far to the right of its place and below it.
func Off(under, page Shown, right, down int) Shown {
	out := append(slices.Clone(under), Thing{X: right, Y: down, W: W, H: H, Colour: color.RGBA{R: 250, G: 250, B: 250, A: 255}})
	for _, t := range page {
		t.X, t.Y = t.X+right, t.Y+down
		out = append(out, t)
	}
	return out
}

// PNG is the picture of a screen.
func PNG(s Shown) []byte {
	img := image.NewRGBA(image.Rect(0, 0, W, H))
	fill := func(r image.Rectangle, c color.RGBA, stripes bool) {
		r = r.Intersect(img.Bounds())
		for y := r.Min.Y; y < r.Max.Y; y++ {
			for x := r.Min.X; x < r.Max.X; x++ {
				if !stripes || (x-r.Min.X)%4 < 2 && y-r.Min.Y > 3 && r.Max.Y-y > 3 {
					img.SetRGBA(x, y, c)
				}
			}
		}
	}
	fill(img.Bounds(), color.RGBA{R: 250, G: 250, B: 250, A: 255}, false)
	for i := range s {
		t := &s[i]
		if !t.Clear {
			fill(image.Rect(t.X, t.Y, t.X+t.W, t.Y+t.H), t.Colour, t.Ink)
		}
		if t.Caret[0] > 0 {
			fill(image.Rect(t.X+10, t.Y+10, t.X+10+t.Caret[0], t.Y+10+t.Caret[1]), Blue(), false)
		}
	}
	var out bytes.Buffer
	_ = png.Encode(&out, img)
	return out.Bytes()
}

func tree(s Shown) []byte {
	nodes := []map[string]any{{"i": 0, "d": 0, "cls": "UIWindow", "f": []int{0, 0, W, H}}}
	for i := range s {
		t := &s[i]
		n := map[string]any{"i": i + 1, "p": 0, "d": 1, "cls": t.Class, "f": []int{t.X, t.Y, t.W, t.H}}
		for key, value := range map[string]string{"label": t.Label, "id": t.ID, "value": t.Value} {
			if value != "" {
				n[key] = value
			}
		}
		nodes = append(nodes, n)
	}
	data, _ := json.Marshal(map[string]any{"nodes": nodes})
	return data
}

// Recording is one kept recording of a step.
type Recording struct {
	Open, Close Shown
	Between     []Shown   // pictures on the way, one each 100 ms after the first change
	Slide       []float64 // how far from its place a page is at each frame of 16.7 ms, 1 to 0: the layers' own way
	Cut         bool      // it ran out of its time
	Late        int       // ms until the first change, for one that comes later than all others
	Each        int       // ms that a picture on the way stands, 100 when it is not set
}

// Still is a recording in which nothing happens.
func Still(s Shown) *Recording { return &Recording{Open: s, Close: s} }

// To is a recording of a step from one screen to another.
func To(from, to Shown) *Recording { return &Recording{Open: from, Close: to} }

// Tar is the recording as Frostline keeps it.
func (r *Recording) Tar() []byte {
	files := map[string][]byte{"motion/tree-start.json": tree(r.Open), "motion/tree-stop.json": tree(r.Close)}
	shots := append(append([]Shown{r.Open}, r.Between...), r.Close)
	var frames []map[string]any
	for i, s := range shots {
		files[fmt.Sprintf("frames/%06d.png", i)] = PNG(s)
		ms := 1000 + cmp.Or(r.Each, 100)*i + r.Late
		if i == 0 {
			ms = 900
		}
		frames = append(frames, map[string]any{"i": i, "present_ns": ms * 1e6, "before_start": i == 0})
	}
	files["frames.json"], _ = json.Marshal(map[string]any{"frames": frames, "composed": map[string]any{"window_start_ns": 950 * 1e6}})
	ran := 1.0
	if r.Cut {
		ran = 30
	}
	files["live.json"], _ = json.Marshal(map[string]any{"seconds": 30, "host_s": ran, "elapsed_app_s": ran})
	if len(r.Slide) > 0 {
		var lines bytes.Buffer
		_, _ = fmt.Fprintf(&lines, "{\"k\":\"L\",\"id\":1,\"p\":0,\"v\":\"Page\",\"c\":\"CALayer\"}\n")
		for i, far := range r.Slide {
			_, _ = fmt.Fprintf(&lines, "{\"k\":\"F\",\"ts\":%.4f,\"ch\":[[1,%.2f,0,%d,%d,0,1,1,1,0,0]]}\n", 1+float64(i)/60, far*W, W, H)
		}
		files["motion/motion.jsonl"] = lines.Bytes()
		files["motion/summary.json"] = []byte(`{"moved":[{"label":"Page"}]}`)
	}
	var out bytes.Buffer
	archive := tar.NewWriter(&out)
	names := make([]string, 0, len(files))
	for name := range files {
		names = append(names, name)
	}
	slices.Sort(names)
	for _, name := range names {
		_ = archive.WriteHeader(&tar.Header{Name: name, Mode: 0o600, Size: int64(len(files[name])), Typeflag: tar.TypeReg})
		_, _ = archive.Write(files[name])
	}
	_ = archive.Close()
	return out.Bytes()
}
