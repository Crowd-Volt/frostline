package lookcompare_test

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math/rand/v2"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/cli/argparse"
	"frostline/cli/frontargs"
	"frostline/cli/lookcompare"
	"frostline/cli/lookdiff"
	"frostline/domain/domaintest"
	"frostline/domain/nextstep"
	"frostline/schema"
)

type rgb [3]byte

var grey = rgb{100, 100, 100}

// screen is a w x h opaque grey picture.
type screen struct {
	pix  []byte
	w, h int
}

func blank(w, h int) *screen {
	return &screen{pix: bytes.Repeat([]byte{grey[0], grey[1], grey[2], 255}, w*h), w: w, h: h}
}

func points() *screen { return blank(402, 874) }

func (s *screen) set(x, y int, c rgb) *screen {
	copy(s.pix[(y*s.w+x)*4:], c[:])
	return s
}

// run makes n pixels from (x, y) rightwards, wrapping inside a band of width wide.
func (s *screen) run(x, y, wide, n int, c rgb) *screen {
	for i := range n {
		s.set(x+i%wide, y+i/wide, c)
	}
	return s
}

func (s *screen) png() []byte { return lookdiff.EncodePNG(s.w, s.h, s.pix) }

type call struct {
	stdout, err []byte
	code        int
}

type fake struct {
	asked      []map[string]any
	shot, tree call
}

type outcome struct {
	stdout, stderr string
	reply          struct {
		Error   string `json:"error"`
		Message string `json:"message"`
		nextstep.Said
		Cmd     string `json:"cmd"`
		Compare struct {
			Diff      *string            `json:"diff"`
			Baseline  string             `json:"baseline"`
			Scale     string             `json:"scale"`
			Regions   []lookdiff.Region  `json:"regions"`
			Masks     []lookcompare.Mask `json:"masks"`
			Size      [2]int             `json:"size"`
			Tolerance int                `json:"tolerance"`
			Threshold float64            `json:"threshold_pct"`
			Pct       float64            `json:"changed_pct"`
			Changed   int                `json:"changed_pixels"`
			Compared  int                `json:"compared_pixels"`
		} `json:"compare"`
		Exit int  `json:"exit"`
		OK   bool `json:"ok"`
	}
	code int
}

// run parses argv with the shipped grammar and runs the compare against the fake looks.
func run(t *testing.T, f *fake, jsonMode bool, argv ...string) *outcome {
	t.Helper()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	parsed, err := argparse.Parse(&catalog, append([]string{"look"}, argv...), argparse.Options{JSON: jsonMode})
	if err != nil {
		t.Fatal(err)
	}
	if frontargs.For(&catalog, parsed) == nil {
		t.Fatalf("%q is not seen as a compare", argv)
	}
	var stdout, stderr bytes.Buffer
	got := &outcome{}
	got.code = lookcompare.Run(t.Context(), parsed.Args, &lookcompare.Front{
		JSON: jsonMode, Stdout: &stdout, Stderr: &stderr, Home: t.TempDir(), Device: "d1",
		Look: func(_ context.Context, args schema.RawArgs, out, notes io.Writer) int {
			plain := map[string]any{}
			data, _ := json.Marshal(args)
			_ = json.Unmarshal(data, &plain)
			f.asked = append(f.asked, plain)
			answer := f.shot
			if plain["raw"] == true {
				answer = f.tree
			}
			_, _ = out.Write(answer.stdout)
			_, _ = notes.Write(answer.err)
			return answer.code
		},
		Refuse: func(kind, message string, next nextstep.Said, code int) int {
			line, _ := json.Marshal(map[string]any{"ok": false, "cmd": "look", "error": kind, "message": message, "next": next.Next, "hint": next.Hint, "or": next.Or, "exit": code})
			stdout.Write(append(line, '\n'))
			return code
		},
	})
	got.stdout, got.stderr = stdout.String(), stderr.String()
	if jsonMode {
		if err := json.Unmarshal(stdout.Bytes(), &got.reply); err != nil {
			t.Fatalf("reply %q: %v (stderr %q)", got.stdout, err, got.stderr)
		}
	}
	return got
}

func showing(s *screen) *fake { return &fake{shot: call{stdout: s.png()}} }

func baseline(t *testing.T, s *screen) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "base.png")
	if err := os.WriteFile(path, s.png(), 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func passes(t *testing.T, got *outcome) {
	t.Helper()
	if got.code != 0 || !got.reply.OK || got.reply.Error != "" {
		t.Fatalf("want a pass, got exit %d: %s", got.code, got.stdout)
	}
}

func fails(t *testing.T, got *outcome) {
	t.Helper()
	if got.code != 1 || got.reply.OK || got.reply.Error != "expectation" || got.reply.Exit != 1 || got.reply.Next == "" || got.reply.Cmd != "look" {
		t.Fatalf("want a failed expectation, got exit %d: %s", got.code, got.stdout)
	}
}

func refused(t *testing.T, got *outcome, words ...string) {
	t.Helper()
	if got.code != 2 || got.reply.OK || got.reply.Error != "usage" || got.reply.IsZero() {
		t.Fatalf("want a usage refusal, got exit %d: %s", got.code, got.stdout)
	}
	for _, word := range words {
		if !strings.Contains(got.reply.Message, word) {
			t.Fatalf("message %q lacks %q", got.reply.Message, word)
		}
	}
}

func TestExactMatchReplyShape(t *testing.T) {
	path := baseline(t, points())
	f := showing(points())
	got := run(t, f, true, "--compare", path)
	passes(t, got)
	var reply map[string]any
	if err := json.Unmarshal([]byte(got.stdout), &reply); err != nil {
		t.Fatal(err)
	}
	compare, ok := reply["compare"].(map[string]any)
	if !ok || len(reply) != 3 || reply["cmd"] != "look" {
		t.Fatalf("reply %s", got.stdout)
	}
	keys := make([]string, 0, len(compare))
	for key := range compare {
		keys = append(keys, key)
	}
	slices.Sort(keys)
	want := []string{"baseline", "changed_pct", "changed_pixels", "compared_pixels", "diff", "masks", "regions", "scale", "size", "threshold_pct", "tolerance"}
	if !slices.Equal(keys, want) {
		t.Fatalf("compare keys %v, want %v", keys, want)
	}
	for _, part := range []string{`"size":[402,874]`, `"scale":"points"`, `"tolerance":0`, `"threshold_pct":0`, `"changed_pixels":0`,
		`"compared_pixels":351348`, `"changed_pct":0`, `"regions":[]`, `"masks":[]`, `"diff":null`} {
		if !strings.Contains(got.stdout, part) {
			t.Errorf("reply lacks %s: %s", part, got.stdout)
		}
	}
	if got.reply.Compare.Baseline != path {
		t.Errorf("baseline %q", got.reply.Compare.Baseline)
	}
	if len(f.asked) != 1 || f.asked[0]["out"] != "-" || f.asked[0]["scale"] != nil || f.asked[0]["compare"] != nil {
		t.Errorf("asked %v: want one plain look --out -", f.asked)
	}
}

func TestOnePixelFailsAnExactCompare(t *testing.T) {
	got := run(t, showing(points().set(401, 873, rgb{101, 100, 100})), true, "--compare", baseline(t, points()))
	fails(t, got)
	c := got.reply.Compare
	if c.Changed != 1 || c.Compared != 351348 || c.Pct <= 0 {
		t.Fatalf("compare %+v", c)
	}
	if len(c.Regions) != 1 || c.Regions[0].X != 400 || c.Regions[0].Y != 864 || c.Regions[0].W != 2 || c.Regions[0].H != 10 {
		t.Fatalf("regions %+v", c.Regions)
	}
	if !strings.Contains(got.reply.Next, "--diff-out") || len(got.reply.Or) != 1 || !strings.HasPrefix(got.reply.Or[0], "frostline --device d1 look --out ") {
		t.Errorf("next %q", got.reply.Next)
	}
}

func TestToleranceEdge(t *testing.T) {
	path := baseline(t, points())
	for channel := range 3 {
		for _, sign := range []int{1, -1} {
			c := grey
			c[channel] = byte(int(c[channel]) + sign*8)
			passes(t, run(t, showing(points().set(10, 100, c)), true, "--compare", path, "--tolerance", "8"))
			got := run(t, showing(points().set(10, 100, c)), true, "--compare", path, "--tolerance", "7")
			fails(t, got)
			if got.reply.Compare.Tolerance != 7 {
				t.Errorf("tolerance %d", got.reply.Compare.Tolerance)
			}
		}
	}
}

func TestAlphaIsIgnored(t *testing.T) {
	changed := points()
	changed.pix[(100*402+10)*4+3] = 0
	passes(t, run(t, showing(changed), true, "--compare", baseline(t, points())))
}

func TestThresholdEdge(t *testing.T) {
	path := baseline(t, points())
	// 57 of 10,000 compared pixels is 0.57 % exactly: the threshold itself passes.
	window := []string{"--compare", path, "--mask", "0,100,402,774", "--mask", "100,0,302,100"}
	changed := points().run(0, 0, 100, 57, rgb{200, 0, 0})
	got := run(t, showing(changed), true, append(window, "--threshold", "0.57")...)
	passes(t, got)
	if got.reply.Compare.Compared != 10000 || got.reply.Compare.Changed != 57 || got.reply.Compare.Threshold != 0.57 || got.reply.Compare.Pct != 0.57 {
		t.Fatalf("compare %+v", got.reply.Compare)
	}
	fails(t, run(t, showing(changed), true, append(window, "--threshold", "0.5699")...))
}

func TestRectangleMask(t *testing.T) {
	path := baseline(t, points())
	changed := points().set(20, 200, rgb{0, 0, 0}).set(29, 204, rgb{0, 0, 0})
	fails(t, run(t, showing(changed), true, "--compare", path))
	got := run(t, showing(changed), true, "--compare", path, "--mask", "20,200,10,5")
	passes(t, got)
	want := lookcompare.Mask{Name: "rect", X: 20, Y: 200, W: 10, H: 5}
	if got.reply.Compare.Compared != 351348-50 || len(got.reply.Compare.Masks) != 1 || got.reply.Compare.Masks[0] != want {
		t.Fatalf("compare %+v", got.reply.Compare)
	}
	for _, outside := range [][2]int{{19, 200}, {30, 200}, {20, 199}, {20, 205}} {
		fails(t, run(t, showing(points().set(outside[0], outside[1], rgb{0, 0, 0})), true, "--compare", path, "--mask", "20,200,10,5"))
	}
}

func TestNamedMasks(t *testing.T) {
	path := baseline(t, points())
	for _, c := range []struct {
		name          string
		inside, below int
		area          int
	}{{"status-bar", 58, 59, 402 * 59}, {"home-indicator", 840, 839, 402 * 34}} {
		changed := points().set(5, c.inside, rgb{0, 0, 0})
		fails(t, run(t, showing(changed), true, "--compare", path))
		got := run(t, showing(changed), true, "--compare", path, "--mask", c.name)
		passes(t, got)
		if got.reply.Compare.Compared != 351348-c.area || got.reply.Compare.Masks[0].Name != c.name {
			t.Fatalf("%s: %+v", c.name, got.reply.Compare)
		}
		fails(t, run(t, showing(points().set(5, c.below, rgb{0, 0, 0})), true, "--compare", path, "--mask", c.name))
	}
}

const tree = `{"ok":true,"cmd":"look","screen":[402,874],"nodes":[
 {"i":1,"p":-1,"cls":"UIWindow","vis":true,"f":[0,0,402,874],"c":[201,437]},
 {"i":2,"p":1,"cls":"UILabel","text":"12:41","vis":true,"f":[10.5,100.25,50,20],"c":[35.5,110.25]},
 {"i":3,"p":1,"cls":"UIButton","label":"Continue","vis":true,"button":true,"f":[100,700,200,44],"c":[200,722]},
 {"i":4,"p":3,"cls":"UIButtonLabel","text":"Continue","vis":true,"f":[160,712,80,20],"c":[200,722]},
 {"i":5,"p":1,"cls":"UIButton","label":"Delete","vis":true,"f":[10,300,80,40],"c":[50,320]},
 {"i":6,"p":1,"cls":"UIButton","label":"Delete","vis":true,"f":[10,400,80,40],"c":[50,420]},
 {"i":7,"p":1,"cls":"UILabel","text":"Hidden","vis":false,"f":[10,500,80,40],"c":[50,520]},
 {"i":8,"p":1,"cls":"UILabel","text":"Under","vis":true,"hit":false,"f":[10,550,80,40],"c":[50,570]},
 {"i":9,"p":1,"cls":"UILabel","text":"Offscreen","vis":true,"f":[10,900,80,40],"c":[50,920]},
 {"i":10,"p":1,"cls":"UILabel","text":"Twin","vis":true,"f":[200,500,40,20],"c":[220,510]},
 {"i":11,"p":1,"cls":"UIView","label":"Twin","vis":true,"f":[200,500,40,20],"c":[220,510]},
 {"i":12,"p":1,"cls":"UITableViewCell","label":"Remove","vis":true,"f":[0,600,402,44],"c":[201,622]},
 {"i":13,"p":12,"cls":"UIButton","label":"Remove","vis":true,"button":true,"f":[300,606,80,32],"c":[340,622]},
 {"i":14,"p":1,"cls":"_UIButtonBarButton","label":"Back","vis":true,"button":true,"f":[8,60,60,44],"c":[38,82]},
 {"i":15,"p":14,"cls":"_UIModernBarButton","label":"Back","vis":true,"button":true,"f":[12,66,40,32],"c":[32,82]}
]}`

func withTree(s *screen) *fake {
	f := showing(s)
	f.tree = call{stdout: []byte(strings.ReplaceAll(tree, "\n", "") + "\n")}
	return f
}

func TestLabelMask(t *testing.T) {
	path := baseline(t, points())
	// the frame 10.5,100.25 50x20 covers the pixels it touches: columns 10..60, rows 100..120
	changed := points().set(10, 100, rgb{0, 0, 0}).set(60, 120, rgb{0, 0, 0})
	f := withTree(changed)
	got := run(t, f, true, "--compare", path, "--mask-label", "12:41")
	passes(t, got)
	want := lookcompare.Mask{Name: "label:12:41", X: 10.5, Y: 100.25, W: 50, H: 20}
	if len(got.reply.Compare.Masks) != 1 || got.reply.Compare.Masks[0] != want {
		t.Fatalf("masks %+v", got.reply.Compare.Masks)
	}
	if len(f.asked) != 2 || f.asked[0]["raw"] != true || f.asked[0]["out"] != nil || f.asked[1]["out"] != "-" || f.asked[1]["raw"] == true {
		t.Fatalf("asked %v: want look --raw then look --out -", f.asked)
	}
	fails(t, run(t, withTree(points().set(61, 100, rgb{0, 0, 0})), true, "--compare", path, "--mask-label", "12:41"))
}

func TestLabelMaskTakesTheOuterViewOfOneElement(t *testing.T) {
	path := baseline(t, points())
	got := run(t, withTree(points().set(101, 701, rgb{0, 0, 0})), true, "--compare", path, "--mask-label", "Continue", "--mask-label", "Twin")
	passes(t, got)
	if len(got.reply.Compare.Masks) != 2 || got.reply.Compare.Masks[0] != (lookcompare.Mask{Name: "label:Continue", X: 100, Y: 700, W: 200, H: 44}) {
		t.Fatalf("masks %+v", got.reply.Compare.Masks)
	}
}

func TestLabelMaskTakesOneControlMadeOfTwoButtons(t *testing.T) {
	got := run(t, withTree(points().set(9, 61, rgb{0, 0, 0})), true, "--compare", baseline(t, points()), "--mask-label", "Back")
	passes(t, got)
	if len(got.reply.Compare.Masks) != 1 || got.reply.Compare.Masks[0] != (lookcompare.Mask{Name: "label:Back", X: 8, Y: 60, W: 60, H: 44}) {
		t.Fatalf("masks %+v", got.reply.Compare.Masks)
	}
}

// A mask is rounded outward to the pixels of the compared picture, not to whole points first.
func TestNativeMaskHidesOnlyThePixelsItNames(t *testing.T) {
	domaintest.NoneStarted(t)
	path := baseline(t, blank(1206, 2622))
	mask := []string{"--compare", path, "--mask", "20.9,200,0.2,0.2"} // native columns 62 and 63, row 600
	passes(t, run(t, showing(blank(1206, 2622).set(62, 600, rgb{0, 0, 0}).set(63, 600, rgb{0, 0, 0})), true, mask...))
	for _, outside := range [][2]int{{61, 600}, {64, 600}, {62, 599}, {62, 601}} {
		fails(t, run(t, showing(blank(1206, 2622).set(outside[0], outside[1], rgb{0, 0, 0})), true, mask...))
	}
	// an edge on a third of a point is that pixel's: here the right edge comes to 26.000000000000004 pixels, and column 26 stays in
	third := []string{"--compare", path, "--mask", "0.3333333333333333,0,8.333333333333334,1"} // native columns 1..25, rows 0..2
	got := run(t, showing(blank(1206, 2622)), true, third...)
	passes(t, got)
	if got.reply.Compare.Compared != 1206*2622-25*3 {
		t.Fatalf("compared %d", got.reply.Compare.Compared)
	}
	fails(t, run(t, showing(blank(1206, 2622).set(26, 0, rgb{0, 0, 0})), true, third...))
}

func TestMaskFarOffTheScreenIsRefused(t *testing.T) {
	path := baseline(t, points())
	for _, spec := range []string{"1e19,0,10,10", "0,1e19,10,10", "1e308,0,1e308,10", "-1e308,0,1e308,10"} {
		refused(t, run(t, showing(points()), true, "--compare", path, "--mask="+spec), "covers nothing")
	}
}

func TestLabelMaskRefusals(t *testing.T) {
	path := baseline(t, points())
	for label, words := range map[string]string{
		"Nowhere": "not on the screen", "Hidden": "not on the screen", "Under": "not on the screen",
		"Offscreen": "not on the screen", "Delete": "2 elements",
		"Remove": "2 elements", // a button inside a row of the same name is not the row's title
	} {
		f := withTree(points())
		got := run(t, f, true, "--compare", path, "--mask-label", label)
		refused(t, got, label, words)
		if len(f.asked) != 1 {
			t.Errorf("%s: asked %v, want the tree read only", label, f.asked)
		}
	}
}

// Every device the product has can be compared, in points and native, upright and on its side, and its masks reach its own edges.
func TestEveryDeviceCompares(t *testing.T) {
	domaintest.NoneStarted(t)
	for _, s := range schema.Screens {
		for _, k := range []int{1, s.Scale} {
			for _, side := range []bool{false, true} {
				w, h := s.Width, s.Height
				if side {
					w, h = h, w
				}
				path := baseline(t, blank(w*k, h*k))
				corner := showing(blank(w*k, h*k).set(w*k-1, h*k-1, rgb{0, 0, 0}))
				fails(t, run(t, corner, true, "--compare", path))
				if k > 1 {
					passes(t, run(t, corner, true, "--compare", path, "--mask", "home-indicator"))
					continue // the masks are in points: the same at any scale
				}
				for _, mask := range []string{"home-indicator", fmt.Sprintf("%d,%d,1,1", w-1, h-1)} {
					passes(t, run(t, corner, true, "--compare", path, "--mask", mask))
				}
				top := showing(blank(w*k, h*k).set(w*k-1, (s.StatusBar+5)*k-1, rgb{0, 0, 0}))
				if side && s.Clock[0][0] > 0 && s.ClockSide[0][0] == 0 {
					refused(t, run(t, top, true, "--compare", path, "--mask", "status-bar"), "another corner for each way")
					continue
				}
				if side && !s.Pad && s.ClockSide[0][0] == 0 {
					refused(t, run(t, top, true, "--compare", path, "--mask", "status-bar"), "shows no status bar")
					continue
				}
				passes(t, run(t, top, true, "--compare", path, "--mask", "status-bar"))
			}
		}
	}
}

func TestSizeRefusal(t *testing.T) {
	f := showing(points())
	got := run(t, f, true, "--compare", baseline(t, blank(390, 844)))
	refused(t, got, "baseline is 390x844", "no device has a screen of that size")
	if len(f.asked) != 0 {
		t.Errorf("asked %v before refusing", f.asked)
	}
	// the screen is rotated since the baseline was saved
	refused(t, run(t, showing(blank(874, 402)), true, "--compare", baseline(t, points())), "baseline is 402x874", "874x402")
}

func TestNativeScale(t *testing.T) {
	path := baseline(t, blank(1206, 2622))
	changed := blank(1206, 2622).set(60, 600, rgb{0, 0, 0}).set(89, 614, rgb{0, 0, 0})
	f := showing(changed)
	got := run(t, f, true, "--compare", path)
	fails(t, got)
	c := got.reply.Compare
	if c.Scale != "native" || c.Size != [2]int{1206, 2622} || c.Compared != 1206*2622 || c.Changed != 2 {
		t.Fatalf("compare %+v", c)
	}
	// regions are in points, like the masks
	if len(c.Regions) != 1 || c.Regions[0].X != 16 || c.Regions[0].Y != 192 || c.Regions[0].W != 16 || c.Regions[0].H != 16 {
		t.Fatalf("regions %+v", c.Regions)
	}
	if f.asked[0]["scale"] != "native" {
		t.Fatalf("asked %v", f.asked)
	}
	if len(got.reply.Or) != 1 || !strings.Contains(got.reply.Or[0], "--scale native") {
		t.Errorf("or %q does not say how to save a native baseline", got.reply.Or)
	}
	got = run(t, showing(changed), true, "--compare", path, "--mask", "20,200,10,5")
	passes(t, got)
	if got.reply.Compare.Compared != 1206*2622-30*15 || got.reply.Compare.Masks[0] != (lookcompare.Mask{Name: "rect", X: 20, Y: 200, W: 10, H: 5}) {
		t.Fatalf("compare %+v", got.reply.Compare)
	}
}

func decode(t *testing.T, path string) *lookdiff.Image {
	t.Helper()
	data, err := os.ReadFile(path) // #nosec G304 -- a file this test wrote
	if err != nil {
		t.Fatal(err)
	}
	image, err := lookdiff.DecodePNG(data)
	if err != nil {
		t.Fatal(err)
	}
	return image
}

func TestDiffImage(t *testing.T) {
	path := baseline(t, points())
	out := filepath.Join(t.TempDir(), "diff.png")
	changed := points().set(100, 300, rgb{0, 0, 0}).set(200, 500, rgb{103, 100, 100}).set(5, 5, rgb{0, 0, 0})
	got := run(t, showing(changed), true, "--compare", path, "--tolerance", "3", "--mask", "status-bar", "--diff-out", out)
	fails(t, got)
	if got.reply.Compare.Diff == nil || *got.reply.Compare.Diff != out || !strings.Contains(got.reply.Hint, out) {
		t.Fatalf("diff %v, hint %q", got.reply.Compare.Diff, got.reply.Hint)
	}
	image := decode(t, out)
	if image.W != 402 || image.H != 874 {
		t.Fatalf("size %dx%d", image.W, image.H)
	}
	at := func(x, y int) rgb { return rgb(image.Pix[(y*402+x)*4 : (y*402+x)*4+3]) }
	red := rgb{255, 40, 40}
	if at(100, 300) != red {
		t.Errorf("changed pixel %v", at(100, 300))
	}
	// within tolerance, and masked: not red
	if at(200, 500) == red || at(5, 5) == red {
		t.Errorf("tolerated %v, masked %v", at(200, 500), at(5, 5))
	}
	if dim := byte(grey[0]/3 + 160); at(300, 700) != (rgb{dim, dim, dim}) {
		t.Errorf("unchanged pixel %v, want the screen dimmed", at(300, 700))
	}
	// the box of the region the change is in
	if at(96, 288) != red {
		t.Errorf("region box corner %v", at(96, 288))
	}
}

func TestDiffImageOfAPass(t *testing.T) {
	out := filepath.Join(t.TempDir(), "diff.png")
	got := run(t, showing(points()), true, "--compare", baseline(t, points()), "--diff-out", out)
	passes(t, got)
	if got.reply.Compare.Diff == nil {
		t.Fatal("no diff path")
	}
	decode(t, out)
}

func TestDiffImageNeverReplacesTheBaseline(t *testing.T) {
	path := baseline(t, points())
	link := filepath.Join(filepath.Dir(path), "link.png")
	if err := os.Symlink(path, link); err != nil {
		t.Fatal(err)
	}
	for _, out := range []string{path, link, filepath.Dir(path), "-", filepath.Join(path, "x.png")} {
		f := showing(points().set(1, 1, rgb{0, 0, 0}))
		refused(t, run(t, f, true, "--compare", path, "--diff-out", out), "--diff-out")
		if len(f.asked) != 0 {
			t.Errorf("%s: asked %v before refusing", out, f.asked)
		}
	}
	if decode(t, path).W != 402 {
		t.Fatal("the baseline changed")
	}
}

func TestArgumentRefusals(t *testing.T) {
	path := baseline(t, points())
	for name, argv := range map[string][]string{
		"modifier alone":   {"--tolerance", "3"},
		"mask alone":       {"--mask", "status-bar"},
		"with out":         {"--compare", path, "--out", "x.png"},
		"with raw":         {"--compare", path, "--raw"},
		"with image":       {"--compare", path, "--image"},
		"with diff":        {"--compare", path, "--diff"},
		"with zoom":        {"--compare", path, "--zoom", "x"},
		"with only":        {"--compare", path, "--only", "text"},
		"with scale":       {"--compare", path, "--scale", "native"},
		"with labels":      {"--compare", path, "--labels", "3"},
		"with all labels":  {"--compare", path, "--all-labels"},
		"tolerance high":   {"--compare", path, "--tolerance", "256"},
		"tolerance low":    {"--compare", path, "--tolerance", "-1"},
		"threshold high":   {"--compare", path, "--threshold", "101"},
		"threshold low":    {"--compare", path, "--threshold", "-0.1"},
		"mask word":        {"--compare", path, "--mask", "keyboard"},
		"mask three":       {"--compare", path, "--mask", "1,2,3"},
		"mask empty":       {"--compare", path, "--mask", "1,2,0,4"},
		"mask off screen":  {"--compare", path, "--mask", "500,0,10,10"},
		"mask everything":  {"--compare", path, "--mask", "0,0,402,874"},
		"empty label":      {"--compare", path, "--mask-label", ""},
		"no baseline":      {"--compare", filepath.Join(t.TempDir(), "none.png")},
		"empty baseline":   {"--compare", ""},
		"baseline on pipe": {"--compare", "-"},
	} {
		t.Run(name, func(t *testing.T) {
			refused(t, run(t, showing(points()), true, argv...))
		})
	}
}

func TestUnreadableBaseline(t *testing.T) {
	path := filepath.Join(t.TempDir(), "base.png")
	data := points().png()
	data[24] = 16 // the header says 16 bits per channel
	for _, content := range [][]byte{data, []byte("not a png")} {
		if err := os.WriteFile(path, content, 0o600); err != nil {
			t.Fatal(err)
		}
		got := run(t, showing(points()), true, "--compare", path)
		refused(t, got, "cannot be read")
		if got.reply.IsZero() {
			t.Errorf("no way on: %s", got.stdout)
		}
	}
}

func TestAFailedLookKeepsItsOwnError(t *testing.T) {
	f := &fake{shot: call{code: 3, stdout: []byte(`{"ok":false,"error":"no-session","message":"no app","next":"frostline apps"}` + "\n")}}
	got := run(t, f, true, "--compare", baseline(t, points()))
	if got.code != 3 || got.reply.Error != "no-session" || got.reply.Message != "no app" || got.reply.Next != "frostline apps" {
		t.Fatalf("exit %d: %s", got.code, got.stdout)
	}
	f = &fake{shot: call{code: 1, err: []byte("frostline: the core is not running\n")}}
	got = run(t, f, true, "--compare", baseline(t, points()))
	if got.code != 1 || got.reply.Error == "expectation" || !strings.Contains(got.reply.Message, "the core is not running") {
		t.Fatalf("exit %d: %s", got.code, got.stdout)
	}
	got = run(t, &fake{}, true, "--compare", baseline(t, points()))
	if got.code == 0 || got.reply.OK {
		t.Fatalf("an empty screen passed: %s", got.stdout)
	}
}

func TestHumanLines(t *testing.T) {
	path := baseline(t, points())
	got := run(t, showing(points()), false, "--compare", path)
	if got.code != 0 || got.stdout != "✓ matches "+path+" (0.00% of 351,348 pixels differ)\n" {
		t.Fatalf("exit %d: %q", got.code, got.stdout)
	}
	changed := points().run(0, 100, 402, 6465, rgb{0, 0, 0}) // 1.84 %
	got = run(t, showing(changed), false, "--compare", path, "--threshold", "0.5")
	if got.code != 1 || !strings.HasPrefix(got.stderr, "✗ 1.84% of pixels differ (threshold 0.5%)\n  Next:  frostline --device d1 look --compare ") {
		t.Fatalf("exit %d: %q", got.code, got.stderr)
	}
	out := filepath.Join(t.TempDir(), "d.png")
	got = run(t, showing(points().set(0, 0, rgb{0, 0, 0})), false, "--compare", path, "--diff-out", out)
	// one pixel is far below 0.01 %: the line never says 0.00 % of a failure
	if got.code != 1 || !strings.HasPrefix(got.stderr, "✗ 0.0003% of pixels differ (threshold 0%); diff: "+out+"\n") {
		t.Fatalf("exit %d: %q", got.code, got.stderr)
	}
}

func TestNextQuotesAPathWithASpace(t *testing.T) {
	path := filepath.Join(t.TempDir(), "my base.png")
	if err := os.WriteFile(path, points().png(), 0o600); err != nil {
		t.Fatal(err)
	}
	got := run(t, showing(points().set(0, 0, rgb{0, 0, 0})), true, "--compare", path)
	fails(t, got)
	if !strings.Contains(got.reply.Next, " --compare '"+path+"' ") || !slices.Equal(got.reply.Or, []string{"frostline --device d1 look --out '" + path + "'"}) {
		t.Errorf("next %q or %q", got.reply.Next, got.reply.Or)
	}
	out := filepath.Join(t.TempDir(), "my diff.png")
	got = run(t, showing(points().set(0, 0, rgb{0, 0, 0})), true, "--compare", path, "--diff-out", out)
	fails(t, got)
	if !strings.HasPrefix(got.reply.Hint, "see what changed in "+out+";") {
		t.Errorf("hint %q", got.reply.Hint)
	}
}

func TestBaselineUnderHome(t *testing.T) {
	// the compare runs with an empty home, so the file is missing: the error names the path that was tried
	got := run(t, showing(points()), true, "--compare", "~/base.png")
	refused(t, got, "cannot read the baseline")
	if strings.Contains(got.reply.Message, "~") {
		t.Errorf("~ was not expanded: %q", got.reply.Message)
	}
}

func TestOversizeBaseline(t *testing.T) {
	path := filepath.Join(t.TempDir(), "big.png")
	data := append(points().png(), make([]byte, lookdiff.MaxPNGBytes)...)
	if err := os.WriteFile(path, data, 0o600); err != nil {
		t.Fatal(err)
	}
	refused(t, run(t, showing(points()), true, "--compare", path), fmt.Sprintf("above %d MiB", lookdiff.MaxPNGBytes>>20))
}

// The heaviest picture there is, pure noise with alpha on the largest screen, compares: no picture that `look --out` saves is heavier.
func TestTheHeaviestFrameCompares(t *testing.T) {
	for _, s := range schema.Screens {
		if s.Width*s.Height*s.Scale*s.Scale != schema.MostPixels() {
			continue
		}
		noise := blank(s.Width*s.Scale, s.Height*s.Scale)
		_, _ = rand.NewChaCha8([32]byte{1}).Read(noise.pix)
		if n := len(noise.png()); n > lookdiff.MaxPNGBytes || n < len(noise.pix) {
			t.Fatalf("%s: a file of %d bytes, the limit is %d", s.ID, n, lookdiff.MaxPNGBytes)
		}
		passes(t, run(t, showing(noise), true, "--compare", baseline(t, noise)))
	}
}

func TestInterruptedLookSaysNothing(t *testing.T) {
	got := run(t, &fake{shot: call{code: 130}}, false, "--compare", baseline(t, points()))
	if got.code != 130 || got.stdout != "" || got.stderr != "" {
		t.Fatalf("exit %d: %q %q", got.code, got.stdout, got.stderr)
	}
}

func TestCutTreeIsNamedWhenALabelIsMissing(t *testing.T) {
	f := showing(points())
	f.tree = call{stdout: []byte(`{"ok":true,"truncated":true,"nodes":[]}` + "\n")}
	refused(t, run(t, f, true, "--compare", baseline(t, points()), "--mask-label", "Row 9000"), "cut short")
}
