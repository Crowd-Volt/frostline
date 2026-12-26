package compare

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"frostline/cli/lookdiff"
)

// writeFiles leaves the pictures of each changed step, a tree.txt per step and the contact sheet; it returns the bytes of the pictures.
func writeFiles(out string, steps []StepResult) int {
	total := 0
	var tiles []lookdiff.Tile
	write := func(path string, data []byte) {
		_ = os.WriteFile(path, data, 0o666) // #nosec G306 -- the caller's own output directory
		if strings.HasSuffix(path, ".png") {
			total += len(data)
		}
	}
	for i := range steps {
		s := &steps[i]
		dir := filepath.Join(out, "steps", fmt.Sprintf("%02d", s.N))
		_ = os.MkdirAll(dir, 0o777) // #nosec G301 -- the caller's own output directory
		var lines []string
		for _, name := range s.Tree.Added {
			lines = append(lines, "+ "+name)
		}
		for _, name := range s.Tree.Removed {
			lines = append(lines, "- "+name)
		}
		for _, m := range s.Tree.Moved {
			lines = append(lines, fmt.Sprintf("~ %s %s -> %s", m.Label, pyPoint(m.From), pyPoint(m.To)))
		}
		write(filepath.Join(dir, "tree.txt"), []byte(strings.Join(lines, "\n")+"\n"))
		pair := s.pair
		if pair == nil {
			continue
		}
		w, h := pair.w, pair.h
		if s.Verdict != Same {
			diff := lookdiff.DiffPicture(pair.old, pair.new, w, h, s.Pixels.Regions)
			sw, sh, sbs := lookdiff.SideBySide([][]byte{pair.old, pair.new, diff}, w, h)
			write(filepath.Join(dir, "base.png"), lookdiff.EncodePNG(w, h, pair.old))
			write(filepath.Join(dir, "head.png"), lookdiff.EncodePNG(w, h, pair.new))
			write(filepath.Join(dir, "diff.png"), lookdiff.EncodePNG(w, h, diff))
			write(filepath.Join(dir, "side-by-side.png"), lookdiff.EncodePNG(sw, sh, sbs))
		}
		tw, th, both := lookdiff.SideBySide([][]byte{pair.old, pair.new}, w, h)
		sw, sh, small := lookdiff.Shrink(both, tw, th, 4)
		tiles = append(tiles, lookdiff.Tile{W: sw, H: sh, Pix: small})
	}
	if sheet := lookdiff.ContactSheet(tiles); sheet != nil {
		write(filepath.Join(out, "contact-sheet.png"), sheet)
	}
	return total
}

// pyPoint prints a point as [x, y] with the float forms the report has always used (40.0).
func pyPoint(p [2]float64) string { return "[" + pyFloat(p[0]) + ", " + pyFloat(p[1]) + "]" }

func pyFloat(v float64) string {
	if v == float64(int64(v)) {
		return fmt.Sprintf("%d.0", int64(v))
	}
	return fmt.Sprintf("%g", v)
}

func first(names []string, n int) string {
	if len(names) > n {
		names = names[:n]
	}
	return strings.Join(names, ", ")
}

// reportLines is the report: a header, the noise left out, a line per changed step (twenty at most) and what to do next.
func reportLines(res *Result) []string {
	lines := []string{fmt.Sprintf("frostline compare %s (%s) -> %s (%s) with flow %s: %s", res.Base.Ref, res.Base.SHA[:8], res.Head.Ref,
		res.Head.SHA[:8], filepath.Base(res.Flow), strings.ToUpper(res.Verdict))}
	if res.Noise != nil && res.Noise.StepsUnstable > 0 {
		lines = append(lines, fmt.Sprintf("noise: %d step(s) differed between the two base runs and were left out where they differ", res.Noise.StepsUnstable))
	}
	var bad []*StepResult
	if res.Steps != nil {
		for i := range *res.Steps {
			if s := &(*res.Steps)[i]; s.Verdict == Changed || s.Verdict == Approved {
				bad = append(bad, s)
			}
		}
	}
	shown := bad
	if len(shown) > maxStepRows {
		shown = shown[:maxStepRows]
	}
	for _, s := range shown {
		var what []string
		if len(s.Tree.Added) > 0 {
			what = append(what, "added "+first(s.Tree.Added, 3))
		}
		if len(s.Tree.Removed) > 0 {
			what = append(what, "removed "+first(s.Tree.Removed, 3))
		}
		if len(s.Tree.Moved) > 0 {
			var moved []string
			for _, m := range s.Tree.Moved {
				moved = append(moved, m.Label)
			}
			what = append(what, "moved "+first(moved, 3))
		}
		if s.Pixels != nil && len(s.Pixels.Regions) > 0 {
			what = append(what, fmt.Sprintf("%d pixel region(s), %.2f%% of the screen", len(s.Pixels.Regions), s.Pixels.ChangedPct))
		}
		if s.Why != "" {
			what = append(what, s.Why)
		}
		detail := strings.Join(what, "; ")
		if detail == "" {
			detail = "changed"
		}
		lines = append(lines, fmt.Sprintf("step %d (%s) %s: %s", s.N, pyString(s.Cmd), s.Verdict, detail))
	}
	if len(bad) > maxStepRows {
		lines = append(lines, fmt.Sprintf("... %d more changed steps (result.json)", len(bad)-maxStepRows))
	}
	if res.Error != "" {
		lines = append(lines, res.Error)
	}
	if res.Next != "" {
		lines = append(lines, "next: "+res.Next)
	}
	if res.Hint != "" {
		lines = append(lines, "hint: "+res.Hint)
	}
	if len(lines) > maxReport {
		lines = lines[:maxReport]
	}
	return lines
}
