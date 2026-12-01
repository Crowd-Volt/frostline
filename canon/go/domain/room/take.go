package room

import "math"

// TakeAsk is what a recording call says about how big its take can get, read from its arguments by the verb.
type TakeAsk struct {
	// MaxMB is --max-mb, the take's own safety stop (0: not given).
	MaxMB int64
	// Seconds is the duration asked, in app seconds (a wall: duration counts as the same number, which is the more it can be); 0 when
	// the call does not say or says something unreadable, which holds the take at the cap.
	Seconds float64
	// FPS and EveryMS are the frame rate asked (--fps, --every): 0 when neither is given.
	FPS, EveryMS float64
	// Native, Raw and NoLength: a native take writes the device's raw frames, --raw keeps RGBA frames, and a native take with no
	// --seconds is bounded by the cap alone.
	Native, Raw, NoLength bool
}

// Take is how big a take is held at: the megabytes its folder may reach and the entries (frame files) it may hold. Its output tar is
// as big again.
type Take struct{ MB, Frames uint64 }

// The sizes a take's hold is judged by when the call does not say how big it may get. They are upper bounds: the capture step ends a
// take at its own --max-mb, sized from the same duration and frame rate (frostline_record.size_take), so a hold at these never
// charges less than the take can write.
const (
	minTakeMB        = 64
	rawFrameMB       = 16 // an RGBA frame of the largest screen at 3x
	pngFrameMB       = 2
	defaultRate      = 60 // frames per app second with no --fps or --every
	nativeRate       = 120
	frameSlack       = 1.05
	takeNoteEntries  = 16
	frameEntriesSlop = 64
)

// SizeTake is the size a take is held at: --max-mb when the call gives it, else the frames its duration and frame rate can write, never
// more than the caps (maxMB the folder an artifact can carry, maxFrames its entries).
func SizeTake(a TakeAsk, maxMB, maxFrames uint64) Take {
	most := Take{MB: maxMB, Frames: maxFrames}
	switch {
	case a.MaxMB > 0:
		return Take{MB: min(max(uint64(a.MaxMB), minTakeMB), maxMB), Frames: maxFrames}
	case a.NoLength:
		return most
	case a.Seconds <= 0 || math.IsInf(a.Seconds, 0) || math.IsNaN(a.Seconds):
		return most
	}
	rate := float64(defaultRate)
	switch {
	case a.FPS > 0:
		rate = a.FPS
	case a.EveryMS > 0:
		rate = 1000 / a.EveryMS
	case a.Native:
		rate = nativeRate
	}
	frameMB := float64(pngFrameMB)
	if a.Raw || a.Native {
		frameMB = rawFrameMB
	}
	count := math.Ceil(a.Seconds*rate) + 1
	need := count*frameMB*frameSlack + minTakeMB
	if need >= float64(maxMB) || count+frameEntriesSlop >= float64(maxFrames) {
		return most
	}
	return Take{MB: uint64(math.Ceil(need)), Frames: uint64(count) + frameEntriesSlop}
}

// Reserve is the room the take needs on a volume of block-sized blocks: its folder, its output tar and an entry per file.
func (t Take) Reserve(block uint64) Usage {
	return Usage{Bytes: 2*(t.MB<<20) + (t.Frames+takeNoteEntries)*block, Inodes: t.Frames + takeNoteEntries}
}
