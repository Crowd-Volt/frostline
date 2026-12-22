// Ported from x86Sim (https://github.com/x86sim/x86sim), tools/launcher/core/src/axaudit.rs at commit
// 7398534a18c2c2dbb6ebda16486d00df643e5f1c, Copyright (C) 2025-2026 the x86Sim authors (GPL-3.0-or-later; see NOTICE): luminance,
// ratio, contrastIn and unreadable. Changed here: contrastIn takes the strongest colour, not the 90th percentile, and gives no answer over a
// picture.

package lookaudit

import (
	"cmp"
	"fmt"
	"math"
	"slices"
	"strings"

	"frostline/cli/lookdiff"
)

type rgb [3]uint8

func (c rgb) String() string { return fmt.Sprintf("#%02X%02X%02X", c[0], c[1], c[2]) }

// luminance is WCAG 2's relative luminance.
func luminance(c rgb) float64 {
	linear := func(v uint8) float64 {
		s := float64(v) / 255
		if s <= 0.04045 {
			return s / 12.92
		}
		return math.Pow((s+0.055)/1.055, 2.4)
	}
	return 0.2126*linear(c[0]) + 0.7152*linear(c[1]) + 0.0722*linear(c[2])
}

// ratio is WCAG 2's contrast ratio, 1 to 21.
func ratio(a, b rgb) float64 {
	x, y := luminance(a), luminance(b)
	return (max(x, y) + 0.05) / (min(x, y) + 0.05)
}

const (
	maxSamples = 40_000
	// differs is the ratio above which a pixel is not the background.
	differs = 1.15
	// plain is the share of the frame one colour must fill to be called its background.
	plain = 0.4
)

type contrast struct {
	Ratio      float64
	Text, Back rgb
}

// mean is the mean of n colour values that sum to total.
func mean(total, n int) uint8 { return uint8(min(total/n, math.MaxUint8)) } //nolint:gosec // bounded above

// contrastIn is the contrast of the text inside a frame (points) of a picture of scale pixels per point. The background is the most
// common colour there. The text's colour is the strongest of the pixels that differ from it, a few stray ones left out: the soft edges
// of letters and the page around a round button do not count. unseen says why there is no answer, or is empty.
func contrastIn(screen *lookdiff.Image, frame box, scale float64) (found contrast, unseen string) {
	x0, y0, x1, y1 := pixels(screen, frame, scale)
	if x1 <= x0+1 || y1 <= y0+1 {
		return found, isUnseen
	}
	step := max(1, int(math.Ceil(math.Sqrt(float64((x1-x0)*(y1-y0))/maxSamples))))
	type bin struct{ count, r, g, b int }
	bins := map[[3]uint8]bin{}
	var all []rgb
	for y := y0; y < y1; y += step {
		for x := x0; x < x1; x += step {
			at := (y*screen.W + x) * 4
			c := rgb(screen.Pix[at : at+3])
			key := [3]uint8{c[0] >> 4, c[1] >> 4, c[2] >> 4}
			b := bins[key]
			bins[key] = bin{b.count + 1, b.r + int(c[0]), b.g + int(c[1]), b.b + int(c[2])}
			all = append(all, c)
		}
	}
	var most bin
	for _, b := range bins {
		if b.count > most.count || b.count == most.count && b.r+b.g+b.b > most.r+most.g+most.b {
			most = b
		}
	}
	if float64(most.count) < plain*float64(len(all)) {
		return found, isOverPicture
	}
	found.Back = rgb{mean(most.r, most.count), mean(most.g, most.count), mean(most.b, most.count)}
	type sample struct {
		ratio float64
		c     rgb
	}
	var text []sample
	for _, c := range all {
		if r := ratio(c, found.Back); r > differs {
			text = append(text, sample{r, c})
		}
	}
	// a few samples are text too (a short label in a wide frame), a stray pixel is not
	if len(text)*400 < len(all) || len(text) < 8 {
		return found, isUnseen
	}
	slices.SortStableFunc(text, func(a, b sample) int { return cmp.Compare(a.ratio, b.ratio) })
	strong := text[max(len(text)/2, len(text)-1-max(4, len(text)/50))]
	found.Ratio, found.Text = strong.ratio, strong.c
	return found, ""
}

// pixels is the part of the picture a frame (points) covers.
func pixels(screen *lookdiff.Image, frame box, scale float64) (x0, y0, x1, y1 int) {
	pixel := func(points float64, limit int) int { return min(max(int(points*scale), 0), limit) }
	return pixel(math.Floor(frame.x), screen.W), pixel(math.Floor(frame.y), screen.H),
		pixel(math.Ceil(frame.x+frame.w), screen.W), pixel(math.Ceil(frame.y+frame.h), screen.H)
}

// differ says the two pictures are not the same inside the frame: something moved, faded or played there.
func differ(a, b *lookdiff.Image, frame box, scale float64) bool {
	if a == nil || b == nil || a.W != b.W || a.H != b.H {
		return a != b
	}
	const strong, few = 16, 8 // a change of a channel anyone can see, in more than a few pixels
	x0, y0, x1, y1 := pixels(a, frame, scale)
	changed := 0
	for y := y0; y < y1; y++ {
		for at := (y*a.W + x0) * 4; at < (y*a.W+x1)*4; at++ {
			if max(a.Pix[at], b.Pix[at])-min(a.Pix[at], b.Pix[at]) > strong {
				if changed++; changed > few {
					return true
				}
			}
		}
	}
	return false
}

// systemColour says the text has a colour of iOS itself that is under WCAG's ratio by Apple's own choice: the default tint, or the
// secondary label (the label's colour at 60 %) over what is behind it.
func systemColour(text, back rgb) bool {
	near := func(c rgb) bool {
		for i := range c {
			if max(c[i], text[i])-min(c[i], text[i]) > 3 {
				return false
			}
		}
		return true
	}
	at60 := func(c rgb) (mixed rgb) {
		for i := range c {
			mixed[i] = uint8(math.Round(0.6*float64(c[i]) + 0.4*float64(back[i])))
		}
		return mixed
	}
	return slices.ContainsFunc([]rgb{{0x00, 0x88, 0xFF}, {0x00, 0x91, 0xFF}, {0x00, 0x7A, 0xFF}, {0x0A, 0x84, 0xFF},
		at60(rgb{60, 60, 67}), at60(rgb{235, 235, 245})}, near)
}

func isLower(r rune) bool  { return r >= 'a' && r <= 'z' }
func isUpper(r rune) bool  { return r >= 'A' && r <= 'Z' }
func isDigit(r rune) bool  { return r >= '0' && r <= '9' }
func isLetter(r rune) bool { return isLower(r) || isUpper(r) }

func every(s string, ok func(rune) bool) bool {
	return !strings.ContainsFunc(s, func(r rune) bool { return !ok(r) })
}

// unreadable says what a label is when it is no words but a file's, a symbol's or a developer's name, or "".
func unreadable(label string) string {
	t := strings.TrimSpace(label)
	if t == "" || strings.Contains(t, " ") {
		return ""
	}
	lower := strings.ToLower(t)
	for _, ext := range []string{".png", ".jpg", ".jpeg", ".pdf", ".svg", ".heic", ".gif", ".webp", "@2x", "@3x"} {
		if strings.HasSuffix(lower, ext) || strings.Contains(lower, ext+".") {
			return "a file name"
		}
	}
	words := strings.Split(t, ".")
	if len(words) > 1 && !slices.ContainsFunc(words, func(w string) bool {
		return w == "" || !every(w, func(r rune) bool { return isLower(r) || isDigit(r) })
	}) && strings.ContainsFunc(t, isLower) {
		return "a symbol's name"
	}
	if strings.Contains(t, "_") && strings.ContainsFunc(t, isLetter) &&
		every(t, func(r rune) bool { return isLetter(r) || isDigit(r) || r == '_' || r == '-' }) {
		return "an identifier"
	}
	for _, prefix := range []string{"ic-", "icon-", "btn-", "img-"} {
		if strings.HasPrefix(lower, prefix) {
			return "an identifier"
		}
	}
	// settingsButton, imgProfile; not iPhone, macOS or eBay
	upper := strings.IndexFunc(t, isUpper)
	if upper >= 3 && isLower(rune(t[0])) && strings.ContainsFunc(t[upper+1:], isLower) &&
		every(t, func(r rune) bool { return isLetter(r) || isDigit(r) }) {
		return "an identifier"
	}
	return ""
}

// lines counts the lines of a text: the runs of pixel rows with something on them. A gap under two points is inside a letter (the
// dot of an i), not between lines.
func lines(screen *lookdiff.Image, frame box, scale float64, back rgb) float64 {
	x0, x1 := max(0, int(frame.x*scale)), min(screen.W, int((frame.x+frame.w)*scale))
	y0, y1 := max(0, int(frame.y*scale)), min(screen.H, int((frame.y+frame.h)*scale))
	count, empty := 0, math.MaxInt32
	for y := y0; y < y1; y++ {
		drawn := false
		for x := x0; x < x1 && !drawn; x++ {
			at := (y*screen.W + x) * 4
			drawn = ratio(rgb(screen.Pix[at:at+3]), back) > 1.5
		}
		if !drawn {
			empty++
			continue
		}
		if float64(empty) >= 2*scale {
			count++
		}
		empty = 0
	}
	return float64(count)
}
