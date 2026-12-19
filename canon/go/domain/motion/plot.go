package motion

import (
	"bytes"
	"encoding/json"
	"fmt"
	"image"
	"image/color"
	"image/png"
	"math"
	"unicode"
)

// canvas is the plot's drawing surface: RGBA pixels, rectangles, lines and 5x7 text.
type canvas struct {
	img  *image.RGBA
	w, h int
}

func newCanvas(w, h int) *canvas {
	c := &canvas{img: image.NewRGBA(image.Rect(0, 0, w, h)), w: w, h: h}
	for i := range c.img.Pix {
		c.img.Pix[i] = 255
	}
	return c
}

func (c *canvas) rect(x, y, w, h int, col color.RGBA) {
	for yy := max(0, y); yy < min(c.h, y+h); yy++ {
		for xx := max(0, x); xx < min(c.w, x+w); xx++ {
			c.img.SetRGBA(xx, yy, col)
		}
	}
}

func (c *canvas) line(x0, y0, x1, y1 float64, col color.RGBA, wid int) {
	n := int(math.Max(math.Abs(x1-x0), math.Abs(y1-y0))) + 1
	for i := 0; i <= n; i++ {
		x, y := x0+(x1-x0)*float64(i)/float64(n), y0+(y1-y0)*float64(i)/float64(n)
		c.rect(int(math.RoundToEven(x))-wid/2, int(math.RoundToEven(y))-wid/2, wid, wid, col)
	}
}

func (c *canvas) text(x, y int, s string, col color.RGBA) {
	const scale = 2
	for _, ch := range s {
		for r, bits := range Glyph(ch) {
			for k := range 5 {
				if bits>>(4-k)&1 == 1 {
					c.rect(x+k*scale, y+r*scale, scale, scale, col)
				}
			}
		}
		x += 6 * scale
	}
}

// Glyph is ch's 5x7 glyph, rows of 5 bits with the leftmost pixel in bit 4: lower case for letters, '?' for a character
// it has none for.
func Glyph(ch rune) [7]int {
	if g, ok := font[unicode.ToLower(ch)]; ok {
		return g
	}
	return font['?']
}

// 5x7 glyphs (rows of 5 bits), enough for times, numbers and short labels.
var font = map[rune][7]int{
	'0': {14, 17, 19, 21, 25, 17, 14},
	'1': {4, 12, 4, 4, 4, 4, 14},
	'2': {14, 17, 1, 2, 4, 8, 31},
	'3': {31, 2, 4, 2, 1, 17, 14},
	'4': {2, 6, 10, 18, 31, 2, 2},
	'5': {31, 16, 30, 1, 1, 17, 14},
	'6': {6, 8, 16, 30, 17, 17, 14},
	'7': {31, 1, 2, 4, 8, 8, 8},
	'8': {14, 17, 17, 14, 17, 17, 14},
	'9': {14, 17, 17, 15, 1, 2, 12},
	'.': {0, 0, 0, 0, 0, 12, 12},
	'-': {0, 0, 0, 31, 0, 0, 0},
	'+': {0, 4, 4, 31, 4, 4, 0},
	'=': {0, 0, 31, 0, 31, 0, 0},
	' ': {0, 0, 0, 0, 0, 0, 0},
	':': {0, 12, 12, 0, 12, 12, 0},
	'%': {24, 25, 2, 4, 8, 19, 3},
	'(': {2, 4, 8, 8, 8, 4, 2},
	')': {8, 4, 2, 2, 2, 4, 8},
	',': {0, 0, 0, 0, 12, 4, 8},
	'/': {1, 1, 2, 4, 8, 16, 16},
	'?': {14, 17, 1, 2, 4, 0, 4},
	'#': {10, 10, 31, 10, 31, 10, 10},
	'_': {0, 0, 0, 0, 0, 0, 31},
	'[': {14, 8, 8, 8, 8, 8, 14},
	']': {14, 2, 2, 2, 2, 2, 14},
	'a': {0, 0, 14, 1, 15, 17, 15},
	'b': {16, 16, 22, 25, 17, 17, 30},
	'c': {0, 0, 14, 16, 16, 17, 14},
	'd': {1, 1, 13, 19, 17, 17, 15},
	'e': {0, 0, 14, 17, 31, 16, 14},
	'f': {6, 9, 8, 28, 8, 8, 8},
	'g': {0, 15, 17, 17, 15, 1, 14},
	'h': {16, 16, 22, 25, 17, 17, 17},
	'i': {4, 0, 12, 4, 4, 4, 14},
	'j': {2, 0, 6, 2, 2, 18, 12},
	'k': {16, 16, 18, 20, 24, 20, 18},
	'l': {12, 4, 4, 4, 4, 4, 14},
	'm': {0, 0, 26, 21, 21, 17, 17},
	'n': {0, 0, 22, 25, 17, 17, 17},
	'o': {0, 0, 14, 17, 17, 17, 14},
	'p': {0, 0, 30, 17, 30, 16, 16},
	'q': {0, 0, 13, 19, 15, 1, 1},
	'r': {0, 0, 22, 25, 16, 16, 16},
	's': {0, 0, 14, 16, 14, 1, 30},
	't': {8, 8, 28, 8, 8, 9, 6},
	'u': {0, 0, 17, 17, 17, 19, 13},
	'v': {0, 0, 17, 17, 17, 10, 4},
	'w': {0, 0, 17, 17, 21, 21, 10},
	'x': {0, 0, 17, 10, 4, 10, 17},
	'y': {0, 0, 17, 17, 15, 1, 14},
	'z': {0, 0, 31, 2, 4, 8, 31}}

func model(move *Object, dt float64) float64 {
	dur := move.float("duration_s")
	if move.String("class") == "spring" {
		var sp struct {
			Response float64 `json:"response_s"`
			Damping  float64 `json:"damping_ratio"`
		}
		_ = json.Unmarshal(move.Raw("spring"), &sp)
		return spring(dt, 2*math.Pi/sp.Response, sp.Damping)
	}
	u := 1.0
	if dur > 0 {
		u = clamp01(dt / dur)
	}
	if move.String("class") == "linear" {
		return u
	}
	var c [4]float64
	_ = json.Unmarshal(move.Raw("cubic_bezier"), &c)
	return bezier(u, c[0], c[1], c[2], c[3])
}

func num(o *Object, key string) float64 { return o.float(key) }

// Plot draws one move: the samples (dots) and the fitted curve (line), progress against app time. It returns the PNG.
func (mo *Export) Plot(id int64, move *Object) ([]byte, error) {
	const w, h = 640, 360
	if move == nil {
		return nil, fail("there is no move to plot")
	}
	ch := move.String("channel")
	t0 := num(move, "start_s") + mo.T0
	d := math.Max(math.Max(num(move, "duration_s"), num(move, "settle_s")), 0.05)
	lo, hi := t0-0.1*d, t0+1.25*d
	a, b := num(move, "from"), num(move, "to")
	type pt struct{ t, p float64 }
	var prog []pt
	for _, s := range mo.Series(id) {
		if s.V == nil || s.T < lo || s.T > hi {
			continue
		}
		v, _, err := ChannelOf(s.V, ch)
		if err != nil {
			return nil, err
		}
		prog = append(prog, pt{s.T, (v - a) / (b - a)})
	}
	pmin, pmax := 0.0, 1.0
	for _, q := range prog {
		pmin, pmax = math.Min(pmin, q.p), math.Max(pmax, q.p)
	}
	pmin -= 0.05
	pmax += 0.08
	cv := newCanvas(w, h)
	const l, r, top, bottom = 56, 16, 34, 40
	x := func(t float64) float64 { return l + (t-lo)/(hi-lo)*(w-l-r) }
	y := func(p float64) float64 { return h - bottom - (p-pmin)/(pmax-pmin)*(h-top-bottom) }
	grey, axis := color.RGBA{210, 210, 210, 255}, color.RGBA{120, 120, 120, 255}
	for _, p := range []float64{0, 1} {
		cv.line(l, y(p), w-r, y(p), grey, 1)
	}
	cv.line(l, h-bottom, w-r, h-bottom, axis, 1)
	cv.line(l, top, l, h-bottom, axis, 1)
	cv.text(4, int(y(1.0))-7, "1.0", color.RGBA{90, 90, 90, 255})
	cv.text(4, int(y(0.0))-7, "0.0", color.RGBA{90, 90, 90, 255})
	var prevX, prevY float64
	for i := 0; i <= 200; i++ {
		t := lo + (hi-lo)*float64(i)/200
		qx, qy := x(t), y(model(move, t-t0))
		if i > 0 {
			cv.line(prevX, prevY, qx, qy, color.RGBA{230, 80, 40, 255}, 2)
		}
		prevX, prevY = qx, qy
	}
	for _, q := range prog {
		cv.rect(int(x(q.t))-2, int(y(q.p))-2, 5, 5, color.RGBA{30, 90, 220, 255})
	}
	name := mo.Name(id)
	if name == "" {
		name = fmt.Sprintf("#%d", id)
	}
	title := fmt.Sprintf("%s %s %s", name, ch, move.String("class"))
	if curve := move.String("curve"); curve != "" {
		title += " " + curve
	}
	if _, ok := move.get("spring"); ok {
		var sp struct {
			Response float64 `json:"response_s"`
			Damping  float64 `json:"damping_ratio"`
		}
		_ = json.Unmarshal(move.Raw("spring"), &sp)
		title += fmt.Sprintf(" zeta=%.2f resp=%.3fs", sp.Damping, sp.Response)
	}
	runes := []rune(title)
	if len(runes) > 50 {
		runes = runes[:50]
	}
	cv.text(8, 8, string(runes), color.RGBA{20, 20, 20, 255})
	cv.text(l, h-bottom+10, fmt.Sprintf("dur %.0f ms  overshoot %.1f%%  rms %.3f", num(move, "duration_s")*1000, num(move, "overshoot_pct"),
		num(move, "residual_rms")), color.RGBA{20, 20, 20, 255})
	var out bytes.Buffer
	if err := png.Encode(&out, cv.img); err != nil {
		return nil, fmt.Errorf("encode the plot: %w", err)
	}
	return out.Bytes(), nil
}

// PlotPick is the move analyze --plot draws: the one with the largest change (a position channel in points, others scaled).
func PlotPick(moves []*Object) *Object {
	var best *Object
	bestScore := math.Inf(-1)
	for _, m := range moves {
		scale := 300.0
		switch m.String("channel") {
		case "cx", "cy", "w", "h":
			scale = 1
		}
		if s := math.Abs(num(m, "to")-num(m, "from")) * scale; s > bestScore {
			best, bestScore = m, s
		}
	}
	return best
}
