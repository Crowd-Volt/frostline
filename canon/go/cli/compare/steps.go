package compare

import (
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"

	"frostline/cli/lookdiff"
)

// noiseGrow is how far, in points, a region that changed between the two base runs is grown before it is left out.
const noiseGrow = 2

var (
	countSuffix = regexp.MustCompile(` x\p{Nd}+$`)
	digits      = regexp.MustCompile(`\p{Nd}+`)
)

// Pass is what a pass left behind: one entry per step the flow ran.
type Pass map[int]*Step

// Step is one observed step: its picture, the row of the tree the call recorded, and the labels read from the rows.
type Step struct {
	PNG    []byte
	Cmd    json.RawMessage
	Labels []lookdiff.Label
}

// Tree is the rows added, removed or moved between a and b.
type Tree struct {
	Added   []string         `json:"added"`
	Removed []string         `json:"removed"`
	Moved   []lookdiff.Moved `json:"moved"`
}

// Pixels is the picture comparison of one step: either the sentence that says why the pictures cannot be compared, or the result.
type Pixels struct {
	Why          string
	Regions      []lookdiff.Region
	ChangedPct   float64
	NoiseRegions int
	NoisePct     float64
	Comparable   bool
}

// MarshalJSON writes the keys of the form the pictures were compared in.
func (p Pixels) MarshalJSON() ([]byte, error) {
	if !p.Comparable {
		return json.Marshal(struct {
			Why        string `json:"why"`
			Comparable bool   `json:"comparable"`
		}{Why: p.Why})
	}
	return json.Marshal(struct {
		Regions      []lookdiff.Region `json:"regions"`
		ChangedPct   float64           `json:"changed_pct"`
		NoiseRegions int               `json:"noise_regions"`
		NoisePct     float64           `json:"noise_pct"`
		Comparable   bool              `json:"comparable"`
	}{Regions: p.Regions, ChangedPct: p.ChangedPct, NoiseRegions: p.NoiseRegions, NoisePct: p.NoisePct, Comparable: true})
}

// StepResult is the verdict on one step.
type StepResult struct {
	Pixels  *Pixels `json:"pixels"`
	pair    *picturePair
	Verdict string          `json:"verdict"`
	Why     string          `json:"why,omitempty"`
	Tree    Tree            `json:"tree"`
	Cmd     json.RawMessage `json:"cmd"`
	N       int             `json:"n"`
}

type picturePair struct {
	old []byte
	new []byte
	w   int
	h   int
}

// ReadPass reads dir/observe/*.json and the picture beside each, in name order. A step that cannot be read is left out.
func ReadPass(dir string) Pass {
	out := Pass{}
	names, _ := filepath.Glob(filepath.Join(dir, "observe", "*.json"))
	sort.Strings(names)
	for _, name := range names {
		raw, err := os.ReadFile(name) // #nosec G304 -- the pass directory this compare made
		if err != nil {
			continue
		}
		var meta struct {
			N    json.Number     `json:"n"`
			Cmd  json.RawMessage `json:"cmd"`
			Rows []struct {
				Label json.RawMessage `json:"label"`
				Role  json.RawMessage `json:"role"`
				C     []float64       `json:"c"`
			} `json:"rows"`
		}
		decoder := json.NewDecoder(strings.NewReader(string(raw)))
		decoder.UseNumber()
		if decoder.Decode(&meta) != nil {
			continue
		}
		n, err := strconv.Atoi(meta.N.String())
		if err != nil {
			f, ferr := meta.N.Float64()
			if ferr != nil {
				continue
			}
			n = int(f)
		}
		file, err := os.Open(strings.TrimSuffix(name, ".json") + ".png") // #nosec G304 -- beside the step file
		if err != nil {
			continue
		}
		png, err := io.ReadAll(io.LimitReader(file, int64(lookdiff.MaxPNGBytes)+1)) // a picture over the cap is refused by the decoder, never read whole
		_ = file.Close()
		if err != nil {
			continue
		}
		step := &Step{PNG: png, Cmd: meta.Cmd}
		for _, row := range meta.Rows {
			if len(row.C) < 2 {
				continue
			}
			label, _ := value(row.Label).(string)
			if label == "" {
				label = "<" + pyString(row.Role) + ">"
			}
			step.Labels = append(step.Labels, lookdiff.Label{Label: label, X: row.C[0], Y: row.C[1]})
		}
		out[n] = step
	}
	return out
}

func grow(regions []lookdiff.Region, w, h int) []lookdiff.Region {
	out := make([]lookdiff.Region, 0, len(regions))
	for _, g := range regions {
		x, y := max(0, g.X-noiseGrow), max(0, g.Y-noiseGrow)
		out = append(out, lookdiff.Region{X: x, Y: y, W: min(w, g.X+g.W+noiseGrow) - x, H: min(h, g.Y+g.H+noiseGrow) - y})
	}
	return out
}

func stripCount(name string) string { return countSuffix.ReplaceAllString(name, "") }

// shape is a label with its numbers blanked: "clock 20:42:09" and "clock 20:42:11" are one thing that changes.
func shape(label string) string { return digits.ReplaceAllString(label, "#") }

// noiseLabels are the labels that differ between two runs of the same build.
func noiseLabels(diff lookdiff.LabelDiff) map[string]bool {
	out := map[string]bool{}
	for _, name := range append(append([]string{}, diff.Added...), diff.Removed...) {
		out[stripCount(name)] = true
	}
	for _, m := range diff.Moved {
		out[m.Label] = true
	}
	return out
}

// treeChange is the rows added, removed or moved between a and b, except labels that were already unstable between the two base
// runs. A label that carried a number and was unstable counts for every other value of it too.
func treeChange(diff lookdiff.LabelDiff, noise map[string]bool) Tree {
	shapes := map[string]bool{}
	for name := range noise {
		if digits.MatchString(name) {
			shapes[shape(name)] = true
		}
	}
	keep := func(names []string) []string {
		out := []string{}
		for _, name := range names {
			base := stripCount(name)
			if !noise[base] && !shapes[shape(base)] {
				out = append(out, name)
			}
		}
		return out
	}
	moved := []lookdiff.Moved{}
	for _, m := range diff.Moved {
		if !noise[m.Label] {
			moved = append(moved, m)
		}
	}
	return Tree{Added: keep(diff.Added), Removed: keep(diff.Removed), Moved: moved}
}

func (t Tree) empty() bool { return len(t.Added) == 0 && len(t.Removed) == 0 && len(t.Moved) == 0 }

// names is every label a tree change involves, without count suffixes.
func (t Tree) names() []string {
	var out []string
	for _, name := range append(append([]string{}, t.Added...), t.Removed...) {
		out = append(out, stripCount(name))
	}
	for _, m := range t.Moved {
		out = append(out, m.Label)
	}
	return out
}

// barsOf are the masks of the system's bars on the screen a step's picture shows; a step with no picture has the default device's.
func barsOf(png []byte) []lookdiff.Mask {
	w, h, _ := lookdiff.PNGSize(png)
	return lookdiff.Bars(w, h)
}

// Diff is, per step (the steps b ran, and any a1 had), the tree and picture changes of a1 against b with the noise between
// a1 and a2 left out. It returns the steps and how many had noise.
func Diff(a1, a2, b Pass, pixels string) ([]StepResult, int) {
	numbers := map[int]bool{}
	for n := range a1 {
		numbers[n] = true
	}
	for n := range b {
		numbers[n] = true
	}
	order := make([]int, 0, len(numbers))
	for n := range numbers {
		order = append(order, n)
	}
	sort.Ints(order)
	steps := make([]StepResult, 0, len(order))
	noisy := 0
	for _, n := range order {
		x, y := a1[n], b[n]
		source := y
		if source == nil {
			source = x
		}
		if source == nil {
			continue
		}
		masks := barsOf(source.PNG)
		row := StepResult{N: n, Cmd: source.Cmd, Tree: Tree{Added: []string{}, Removed: []string{}, Moved: []lookdiff.Moved{}}}
		if x == nil || y == nil {
			row.Verdict, row.Why = Changed, "the step ran on the base only"
			if y != nil {
				row.Why = "the step ran on the head only"
			}
			steps = append(steps, row)
			continue
		}
		var noise map[string]bool
		var boxes []lookdiff.Region
		z := a2[n]
		if z != nil {
			noise = noiseLabels(lookdiff.DiffLabels(x.Labels, z.Labels, masks))
		}
		row.Tree = treeChange(lookdiff.DiffLabels(x.Labels, y.Labels, masks), noise)
		if pixels == "measured" {
			dx, errX := lookdiff.DecodePNG(x.PNG)
			dy, errY := lookdiff.DecodePNG(y.PNG)
			switch {
			case errX != nil || errY != nil || dx.W != dy.W || dx.H != dy.H:
				row.Pixels = &Pixels{Why: "a picture cannot be read or the sizes differ"}
			default:
				w, h := dx.W, dx.H
				if z != nil {
					if d2, err := lookdiff.DecodePNG(z.PNG); err == nil && d2.W == w && d2.H == h {
						boxes = grow(lookdiff.DiffRegions(dx.Pix, d2.Pix, w, h, masks).Regions, w, h)
					}
				}
				all := masks
				for _, g := range boxes {
					all = append(all[:len(all):len(all)], lookdiff.Mask{Name: "noise", X: g.X, Y: g.Y, W: g.W, H: g.H})
				}
				dd := lookdiff.DiffRegions(dx.Pix, dy.Pix, w, h, all)
				area := 0
				for _, g := range boxes {
					area += g.W * g.H
				}
				count, share := len(boxes), lookdiff.Round(100*min(1.0, float64(area)/float64(w*h)), 2)
				row.Pixels = &Pixels{Comparable: true, ChangedPct: dd.ChangedPct, Regions: dd.Regions, NoiseRegions: count, NoisePct: share}
				row.pair = &picturePair{w: w, h: h, old: dx.Pix, new: dy.Pix}
			}
		}
		if len(noise) > 0 || len(boxes) > 0 {
			noisy++
		}
		row.Verdict = Same
		if !row.Tree.empty() || (row.Pixels != nil && len(row.Pixels.Regions) > 0) {
			row.Verdict = Changed
		}
		steps = append(steps, row)
	}
	return steps, noisy
}
