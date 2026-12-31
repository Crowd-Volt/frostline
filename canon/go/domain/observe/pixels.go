// Package observe computes evidence summaries from observations.
package observe

import (
	"crypto/sha256"
	"encoding/hex"
	"math"

	"frostline/domain/model"
)

const (
	bytesPerPixel = 4
	colourStep    = 3
)

// PixelSummary holds the look command's pixel evidence.
type PixelSummary struct {
	SHA256         string
	ContentSHA256  string
	DominantColour string
	BlankPercent   float64
}

type colourCount struct {
	count int
	first int
}

// clockRows are the rows that the clock across the top of an upright phone takes.
const clockRows = 59

// ClockRowsOf is how many rows at the top of a picture `look` leaves out when it says what changed since the last one: the clock's of a
// phone held upright. On its side it has none, and the outer screen of a phone that folds has its clock at the side.
func ClockRowsOf(width, height int) int {
	if height <= width || StatusRowsOf(int64(width), int64(height)) == 0 {
		return 0
	}
	return min(clockRows, height-1)
}

// SummarizeLook is SummarizePixels of a look's picture: its content begins below the status rows (StatusRowsOf).
func SummarizeLook(rgba []byte, width, height int) (PixelSummary, error) {
	return SummarizePixels(rgba, width, height, min(StatusRowsOf(int64(width), int64(height)), height-1))
}

// SummarizePixels computes the look hashes and samples the dominant display
// colour below startRow. The caller supplies dimensions from the host profile.
func SummarizePixels(rgba []byte, width, height, startRow int) (PixelSummary, error) {
	if width < 1 || height < 1 || startRow < 0 || startRow >= height ||
		width > len(rgba)/bytesPerPixel/height || width*height*bytesPerPixel != len(rgba) {
		return PixelSummary{}, &model.InvalidValue{Field: "observation frame dimensions"}
	}
	stride := width * bytesPerPixel
	counts := make(map[[3]byte]colourCount)
	total := 0
	for row := startRow; row < height; row += colourStep {
		for col := 0; col < width; col += colourStep {
			start := row*stride + col*bytesPerPixel
			colour := [3]byte{rgba[start], rgba[start+1], rgba[start+2]}
			count := counts[colour]
			if count.count == 0 {
				count.first = total
			}
			count.count++
			counts[colour] = count
			total++
		}
	}
	var dominant [3]byte
	var top colourCount
	for colour, count := range counts {
		if count.count > top.count || count.count == top.count && count.first < top.first {
			dominant, top = colour, count
		}
	}
	all := sha256.Sum256(rgba)
	content := sha256.Sum256(rgba[startRow*stride:])
	return PixelSummary{
		SHA256: hex.EncodeToString(all[:]), ContentSHA256: hex.EncodeToString(content[:]),
		DominantColour: "#" + hex.EncodeToString(dominant[:]),
		BlankPercent:   math.RoundToEven(1000*float64(top.count)/float64(total)) / 10,
	}, nil
}
