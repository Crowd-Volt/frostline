package takes

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"

	"frostline/codemode/pictures"
	"frostline/codemode/runjson"
)

const (
	// MaxStripPixels bounds a contact strip: about 1,500 Claude image tokens at pixels / 750.
	MaxStripPixels = 1_125_000
	// minFactor is the smallest scale a strip is shrunk to before it is refused (factor < 0.18 refuses).
	minFactor = 0.18
)

// MotionError is a take folder the strip cannot read (frostline_motion.MotionError): no frames.json, no frames/ or a frame that
// is not a PNG the recorder writes.
type MotionError struct{ Message string }

func (e *MotionError) Error() string { return e.Message }

// row is one kept frame of frames.json: its row and its time on the app clock.
type row struct {
	item runjson.Object
	tMS  float64
}

// recordFrames is frostline_motion.record_frames: a take's frames.json (an object) and its rows, with frames/ beside it.
func recordFrames(take string) (runjson.Object, []row, error) {
	data, err := os.ReadFile(filepath.Join(take, "frames.json")) //nolint:gosec // G304: the take's own folder, which the run made
	var decoded any
	if err == nil {
		decoded, err = runjson.Decode(data)
	}
	if err != nil || !runjson.Truthy(decoded) {
		return nil, nil, &MotionError{fmt.Sprintf("no frames.json in %s (frostline record DIR first)", take)}
	}
	meta, isObject := decoded.(runjson.Object)
	items, isList := meta["frames"].([]any)
	if !isObject || !isList {
		return nil, nil, &MotionError{fmt.Sprintf("the frames.json in %s holds no frames list", take)}
	}
	if info, statErr := os.Stat(filepath.Join(take, "frames")); statErr != nil || !info.IsDir() {
		return nil, nil, &MotionError{fmt.Sprintf("%s has no frames/ (recorded with --raw?); strip reads the PNG frames", take)}
	}
	rows := make([]row, 0, len(items))
	for _, item := range items {
		o, isRow := item.(runjson.Object)
		t, timed := runjson.Number(o["t_ms"])
		if !isRow || !timed {
			return nil, nil, &MotionError{fmt.Sprintf("a frame row of %s has no t_ms", filepath.Join(take, "frames.json"))}
		}
		rows = append(rows, row{item: o, tMS: t})
	}
	return meta, rows, nil
}

// ContactStrip is frostline_region_record.contact_strip: count frames of the take folder at even steps of its app time, in one
// PNG of at most capBytes and MaxStripPixels (shrunk by 0.8 a step, never below 0.18, and never a native take), and the strip's
// summary: its times, the presented frames it shows, the take's clock and pace, the picture's size and the region's motion.
// expected, when given, is where the region was meant to end (ended_where_expected).
func ContactStrip(take string, count int, native bool, capBytes int, expected *Rect) (runjson.Object, []byte, error) {
	meta, rows, err := recordFrames(take)
	if err != nil {
		return nil, nil, err
	}
	if len(rows) == 0 {
		return nil, nil, refuse("no-frames", "the recorder captured no frames")
	}
	window, _ := runjson.Number(meta["window_ms"])
	start, stop := rows[0].tMS, max(rows[len(rows)-1].tMS, window)
	if stop <= start {
		return nil, nil, refuse("no-frames", "the take has no elapsed app time")
	}
	if count < 2 {
		return nil, nil, refuse("no-frames", "the take is too short for distinct time stamps")
	}
	times := make([]float64, count)
	distinct := map[float64]bool{}
	for i := range times {
		times[i] = round(start+(stop-start)*float64(i)/float64(count-1), 3)
		distinct[times[i]] = true
	}
	if len(distinct) != count {
		return nil, nil, refuse("no-frames", "the take is too short for distinct time stamps")
	}
	picks := make([]row, count)
	for k, ms := range times {
		picks[k] = rows[max(0, sort.Search(len(rows), func(i int) bool { return rows[i].tMS > ms })-1)]
	}
	width, wok := runjson.Int(meta["width"])
	height, hok := runjson.Int(meta["height"])
	scale, sok := runjson.Number(meta["scale"])
	if !wok || !hok || !sok || width <= 0 || height <= 0 || width > 16384 || height > 16384 {
		return nil, nil, &MotionError{fmt.Sprintf("the frames.json in %s has no width, height and scale", take)}
	}
	s := strip{take: take, width: int(width), height: int(height), frames: map[int64]*pictures.Image{}}
	cols, lines := min(4, count), (count+3)/4
	tileW, tileH := s.width, s.height
	factor := 1.0
	var png []byte
	var w, h int
	for {
		cellW := max(tileW, 72)
		w, h = cols*(cellW+4)+4, lines*(tileH+18)+4
		if w*h <= MaxStripPixels {
			png, err = s.draw(times, picks, cols, cellW, tileW, tileH, w, h)
			if err != nil {
				return nil, nil, err
			}
			if len(png) <= capBytes {
				break
			}
		}
		if native || factor < minFactor {
			return nil, nil, refuse("budget", "strip exceeds its image budget; choose a smaller target or fewer frames")
		}
		factor *= 0.8
		tileW, tileH = max(1, int(math.RoundToEven(float64(s.width)*factor))), max(1, int(math.RoundToEven(float64(s.height)*factor)))
	}
	summary, ok := meta["region"]
	if !ok {
		summary = runjson.Object{}
	}
	ended, err := endedWhere(summary, expected)
	if err != nil {
		return nil, nil, err
	}
	result := runjson.Object{
		"ok":                   true,
		"frames":               number(count),
		"times_ms":             floats(times),
		"present_times_ms":     presentTimes(picks),
		"time_scale":           timeScale(meta["time_scale"]),
		"clock":                pyFloats(runjson.Clone(meta["clock"])),
		"window_ms":            runjson.Float(round(stop-start, 3)),
		"frame_exact":          false,
		"held_strip_samples":   number(count - distinctFrames(picks)),
		"capture_ended_by":     pyFloats(runjson.Clone(meta["capture_ended_by"])),
		"motion":               pyFloats(runjson.Clone(summary)),
		"ended_where_expected": ended,
		"image": runjson.Object{"w": number(w), "h": number(h), "pixel_scale": runjson.Float(round(scale*factor, 3)),
			"claude_tokens": number((w*h + 749) / 750)},
	}
	pace, _ := meta["pace"].(runjson.Object)
	expectedPresented, basis := pace["expected"], pace["line"]
	if expectedPresented == nil {
		expectedPresented = number(int(math.RoundToEven((stop - start) * 60 / 1000)))
		basis = "60 Hz presentation opportunities over the capture window, including idle time"
	}
	result["expected_presented"] = pyFloats(runjson.Clone(expectedPresented))
	result["presentation_basis"] = pyFloats(runjson.Clone(basis))
	return result, png, nil
}

// endedWhere is whether the region's last box is within 2 points of expected each way, or nil when either is missing.
func endedWhere(summary any, expected *Rect) (any, error) {
	region, _ := summary.(runjson.Object)
	end, _ := region["to"].([]any)
	if len(end) == 0 || expected == nil {
		return nil, nil //nolint:nilnil // Python's None: no expected end to compare
	}
	want := expected.Values()
	for i := range min(len(end), len(want)) {
		got, ok := runjson.Number(end[i])
		if !ok {
			return nil, errors.New("the region's end is not a rectangle of numbers")
		}
		if math.Abs(got-want[i]) > 2 {
			return false, nil
		}
	}
	if len(end) != len(want) {
		return nil, errors.New("the region's end is not a rectangle of four numbers")
	}
	return true, nil
}

func timeScale(v any) any {
	if !runjson.Truthy(v) {
		return number(1)
	}
	if o, ok := v.(runjson.Object); ok {
		n, has := o["n"]
		if !has {
			return number(1)
		}
		v = n
	}
	return pyFloats(runjson.Clone(v))
}

func presentTimes(picks []row) []any {
	out := make([]any, len(picks))
	for i, p := range picks {
		out[i] = pyFloats(runjson.Clone(p.item["t_ms"]))
	}
	return out
}

func distinctFrames(picks []row) int {
	seen := map[float64]bool{}
	for _, p := range picks {
		i, _ := runjson.Number(p.item["i"])
		seen[i] = true
	}
	return len(seen)
}

func floats(values []float64) []any {
	out := make([]any, len(values))
	for i, v := range values {
		out[i] = runjson.Float(v)
	}
	return out
}

func number(n int) json.Number { return json.Number(strconv.Itoa(n)) }

// round is Python's round(v, digits) of a float: half to even on the exact binary value.
func round(v float64, digits int) float64 {
	out, err := strconv.ParseFloat(strconv.FormatFloat(v, 'f', digits, 64), 64)
	if err != nil {
		return v
	}
	return out
}

// strip draws a take's frames: each read once from frames/NNNNNN.png.
type strip struct {
	frames        map[int64]*pictures.Image
	take          string
	width, height int
}

func (s *strip) frame(item runjson.Object) (*pictures.Image, error) {
	i, ok := runjson.Int(item["i"])
	if !ok || i < 0 {
		return nil, &MotionError{"a frame row of " + filepath.Join(s.take, "frames.json") + " has no frame number"}
	}
	if pic, done := s.frames[i]; done {
		return pic, nil
	}
	path := filepath.Join(s.take, "frames", fmt.Sprintf("%06d.png", i))
	data, err := os.ReadFile(path) //nolint:gosec // G304: a frame of the take's own folder
	if err != nil {
		return nil, fmt.Errorf("read a frame of the take: %w", err)
	}
	pic, err := pictures.DecodeFrame(data)
	if err != nil {
		return nil, &MotionError{"unsupported PNG " + path}
	}
	if pic.W != s.width || pic.H != s.height {
		return nil, &MotionError{fmt.Sprintf("%s is %d x %d, not the take's %d x %d", path, pic.W, pic.H, s.width, s.height)}
	}
	s.frames[i] = pic
	return pic, nil
}

// draw is one strip: the tiles in cols columns, each labelled with its time, as a PNG.
func (s *strip) draw(times []float64, picks []row, cols, cellW, tileW, tileH, w, h int) ([]byte, error) {
	c := newCanvas(w, h, [4]byte{22, 22, 24, 255})
	for i, ms := range times {
		pic, err := s.frame(picks[i].item)
		if err != nil {
			return nil, err
		}
		x, y := 4+i%cols*(cellW+4), 4+i/cols*(tileH+18)
		c.blit(x, y, tileW, tileH, nearest(pic.Pix, s.width, s.height, tileW, tileH))
		c.text(x, y+tileH+3, runjson.G(round(ms, 1))+" ms", [4]byte{242, 242, 242, 255})
	}
	return pictures.EncodePNG(c.px, w, h, 6), nil
}

// nearest is frostline_region_record.nearest: the picture resized to toW x toH by nearest pixel.
func nearest(raw []byte, width, height, toW, toH int) []byte {
	if width == toW && height == toH {
		return raw
	}
	out := make([]byte, 0, toW*toH*4)
	for y := range toH {
		start := y * height / toH * width * 4
		for x := range toW {
			at := start + x*width/toW*4
			out = append(out, raw[at:at+4]...)
		}
	}
	return out
}

// canvas is frostline_motion.Canvas: RGBA pixels, filled rectangles, pasted pictures and 5x7 text.
type canvas struct {
	px   []byte
	w, h int
}

func newCanvas(w, h int, bg [4]byte) *canvas {
	return &canvas{px: bytes.Repeat(bg[:], w*h), w: w, h: h}
}

func (c *canvas) rect(x, y, w, h int, col [4]byte) {
	for yy := max(0, y); yy < min(c.h, y+h); yy++ {
		for xx := max(0, x); xx < min(c.w, x+w); xx++ {
			copy(c.px[(yy*c.w+xx)*4:], col[:])
		}
	}
}

func (c *canvas) blit(x, y, w, h int, rgba []byte) {
	for yy := range h {
		if y+yy < 0 || y+yy >= c.h {
			continue
		}
		x0, x1 := max(0, x), min(c.w, x+w)
		if x1 > x0 {
			copy(c.px[((y+yy)*c.w+x0)*4:((y+yy)*c.w+x1)*4], rgba[(yy*w+(x0-x))*4:(yy*w+(x1-x))*4])
		}
	}
}

// text draws s at scale 1 in the 5x7 glyphs of frostline_motion.FONT; a character it has no glyph for is a '?'.
func (c *canvas) text(x, y int, s string, col [4]byte) {
	for _, ch := range strings.ToLower(s) {
		for r, bits := range glyph(ch) {
			for k := range 5 {
				if bits>>(4-k)&1 == 1 {
					c.rect(x+k, y+r, 1, 1, col)
				}
			}
		}
		x += 6
	}
}

// glyph is the 5x7 glyph of the characters a strip's time label uses (frostline_motion.FONT).
func glyph(ch rune) [7]uint8 {
	switch ch {
	case '0':
		return [7]uint8{14, 17, 19, 21, 25, 17, 14}
	case '1':
		return [7]uint8{4, 12, 4, 4, 4, 4, 14}
	case '2':
		return [7]uint8{14, 17, 1, 2, 4, 8, 31}
	case '3':
		return [7]uint8{31, 2, 4, 2, 1, 17, 14}
	case '4':
		return [7]uint8{2, 6, 10, 18, 31, 2, 2}
	case '5':
		return [7]uint8{31, 16, 30, 1, 1, 17, 14}
	case '6':
		return [7]uint8{6, 8, 16, 30, 17, 17, 14}
	case '7':
		return [7]uint8{31, 1, 2, 4, 8, 8, 8}
	case '8':
		return [7]uint8{14, 17, 17, 14, 17, 17, 14}
	case '9':
		return [7]uint8{14, 17, 17, 15, 1, 2, 12}
	case '.':
		return [7]uint8{0, 0, 0, 0, 0, 12, 12}
	case '-':
		return [7]uint8{0, 0, 0, 31, 0, 0, 0}
	case '+':
		return [7]uint8{0, 4, 4, 31, 4, 4, 0}
	case ' ':
		return [7]uint8{}
	case 'e':
		return [7]uint8{0, 0, 14, 17, 31, 16, 14}
	case 'm':
		return [7]uint8{0, 0, 26, 21, 21, 17, 17}
	case 's':
		return [7]uint8{0, 0, 14, 16, 14, 1, 30}
	}
	return [7]uint8{14, 17, 1, 2, 4, 0, 4}
}
