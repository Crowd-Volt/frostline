package room

import (
	"cmp"
	"fmt"
	"math"
	"slices"
	"strings"

	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
)

// TakeAsk is what a recording call says about how big its take can get, read from its arguments by the verb.
type TakeAsk struct {
	// MaxMB is --max-mb, the take's own safety stop (0: not given).
	MaxMB int64
	// Seconds is the duration asked, in app seconds (a wall: duration counts as the same number, which is the more it can be); 0 when
	// the call does not say or says something unreadable, which holds the take at the cap.
	Seconds float64
	// FPS is the frame rate asked (--fps): 0 when not given.
	FPS float64
	// Layers is a take that also keeps the app's layer export, which the capture step does not count against --max-mb.
	Layers bool
	// Crop is a take cut to an element or a rect: the whole frames are written outside its folder first.
	Crop bool
	// Native and NoLength: a native take writes the device's raw frames, and a native take with no --seconds is bounded by the cap
	// alone.
	Native, NoLength bool
}

// Take is how big a take is held at: the megabytes its folder may reach and the entries (frame files) it may hold. Its output tar is
// not part of it: the tar is made only when the take is stopped, out of what the take wrote, and is held then for its own size
// (TarReserve). BesideMB is what it may write outside its folder while it records.
type Take struct{ MB, Frames, BesideMB uint64 }

// The sizes a take's hold is judged by when the call does not say how big it may get. They are upper bounds: the capture step ends a
// take at its own --max-mb, sized from the same duration and frame rate (frostline_record.size_take), and at the frames it is held
// for (frostline_record.held_frames reads the take's note; a native take has no more than the display presents), so a hold at these
// never charges less than the frames the take can write. A --video is not in it: a take that is larger than its hold for one counts
// at what it wrote (adapters/workspace.CountTakes).
const (
	minTakeMB       = 64
	layersMB        = 64 // the app's export stops there (frostline_core.motion_start)
	rawFrameMB      = 16 // an RGBA frame of the largest screen at 3x
	pngFrameMB      = 2
	defaultRate     = 60 // frames per app second with no --fps or --every
	nativeRate      = 120
	presentRate     = 120 // the most a display presents in an app second (a time scale's cadence): a take keeps a file for each at most
	frameSlack      = 1.05
	takeNoteEntries = 16
	// frameEntriesSlop is the entries of a take that are not frames (its notes, layer export and strip). frostline_record.held_frames
	// takes the same number off the note to know the frames.
	frameEntriesSlop = 64
)

// SizeTake is the size a take is held at: --max-mb when the call gives it, else what its duration and frame rate can write, never more
// than the caps (maxMB the folder an artifact can carry, maxFrames its entries). Its entries are bounded by its duration either way:
// each is charged a block, and on a volume with large ones (ZFS answers 128 KiB) the 50,000 of the cap were 6.1 GiB of every take that
// said --max-mb: an account had room for two beside its apps.
func SizeTake(a TakeAsk, maxMB, maxFrames uint64) Take {
	take := a.folder(maxMB, maxFrames)
	if a.Native { // the device writes the raw frames in its own folder, and the recorder ends the take when they reach the take's size
		take.BesideMB += take.MB
	}
	if a.Crop {
		take.BesideMB += take.MB
	}
	return take
}

func (a TakeAsk) folder(maxMB, maxFrames uint64) Take {
	take, beside := Take{MB: maxMB, Frames: a.entries(maxFrames)}, uint64(0)
	if a.Layers {
		beside = layersMB
	}
	switch {
	case a.MaxMB > 0:
		take.MB = min(max(uint64(a.MaxMB), minTakeMB)+beside, maxMB)
		return take
	case a.NoLength, !a.timed():
		return take
	}
	rate, frameMB := float64(defaultRate), float64(pngFrameMB)
	if a.Native {
		rate, frameMB = nativeRate, rawFrameMB
	}
	if a.FPS > 0 {
		rate = a.FPS
	}
	if need := (math.Ceil(a.Seconds*rate)+1)*frameMB*frameSlack + minTakeMB; need < float64(maxMB) {
		take.MB = min(uint64(math.Ceil(need))+beside, maxMB)
	}
	return take
}

// timed says the call gives a duration that can be read.
func (a TakeAsk) timed() bool {
	return a.Seconds > 0 && !math.IsInf(a.Seconds, 0) && !math.IsNaN(a.Seconds)
}

// entries is the most files the take can hold: one for each frame its duration allows, and what is written beside them.
func (a TakeAsk) entries(most uint64) uint64 {
	if !a.timed() {
		return most
	}
	rate := float64(presentRate)
	if a.FPS > 0 {
		rate = min(a.FPS, rate)
	}
	// The recorder ends a take at this many, as one cut short: the slack is for the still frame at its start and a display a little fast.
	if n := math.Ceil(a.Seconds*rate*frameSlack) + takeNoteEntries + frameEntriesSlop; n < float64(most) {
		return uint64(n)
	}
	return most
}

// Reserve is the room the take needs while it records, on a volume of block-sized blocks: its folder and an entry per file. Holding
// its tar from the start as well charged every take twice what it can write: one account fitted two open-ended native takes
// (7.7 GiB each against a 20 GiB share) though each writes at most its 3.8 GiB folder until it is stopped.
//
// A block over 64 KiB is not what a file is rounded up to: no filesystem's allocation block is larger than that. It is the largest
// record (ZFS answers 128 KiB, or the 1 MiB it is set to). There a file under one record takes the sectors it needs, and a larger one
// is rounded up by less than itself, so all files together are rounded up by less than all they hold and a few sectors each.
func (t Take) Reserve(block uint64) Usage {
	const allocation, sectors = 64 << 10, 16 << 10 // MEASURED on ZFS (128 KiB records, 4 KiB sectors): 12.8 KiB over a file's size at most
	entries, most := t.Frames+takeNoteEntries, t.MB<<20
	rounding := entries * block
	if block > allocation {
		rounding = min(rounding, most+entries*sectors)
	}
	return Usage{Bytes: most + rounding, Inodes: entries, Beside: t.BesideMB << 20}
}

// TarReserve is the room a stopped take's tar needs on a volume of block-sized blocks, for an output folder of size bytes in entries
// files and folders: every file's data, a header for each entry (with the padding of its data, at most a header more), the two
// closing records, and the tar file's own last block.
func TarReserve(size, entries, block uint64) Usage {
	const record = 512
	return Usage{Bytes: size + 2*record*entries + 2*record + block, Inodes: 1}
}

// HeldTake is one of the caller's recordings as the budget counts it: Use is what it holds, and Coming the part of it that its recorder
// may still write (nothing once the recorder is gone).
type HeldTake struct {
	Out         string // the DIR its caller named; "" when no stop reaches it, or it does not say
	Device      string // "" is the account's default device
	Use, Coming Usage
}

// stopFrees is what stopping the take gives back: what it did not write, less its archive, which is kept beside what it wrote. A take
// that ended gives nothing back: a stop only hands it over.
func (t *HeldTake) stopFrees() Usage {
	kept := t.Use.Minus(t.Coming)
	return t.Coming.Minus(TarReserve(kept.Bytes, kept.Inodes, 0))
}

// stop is the call that ends the take and hands it over. A take on the account's default device is stopped by a call that names none.
func (t *HeldTake) stop() nextstep.Step {
	if t.Device == "" {
		return nextstep.Frostline("record", "--stop", t.Out)
	}
	return nextstep.Frostline("--device", t.Device, "record", "--stop", t.Out)
}

// freeTakes names the recordings that hold the most, and the way to free the most of it: the stop of one that still records, or the next
// start of a device, which removes the recordings of its last session (removes is then true). That start ends what runs there now, which may
// be another agent's, so it is said in words and is no command. size is a use in the unit that ran out, and shown its words.
func freeTakes(takes []HeldTake, size func(Usage) uint64, shown func(Usage) string) (named string, step nextstep.Step, removes bool) {
	sorted := slices.Clone(takes)
	slices.SortStableFunc(sorted, func(a, b HeldTake) int { return cmp.Compare(size(b.Use), size(a.Use)) })
	names := make([]string, 0, savedShown)
	ended := map[string]Usage{}
	var stop, start HeldTake
	var stopped, started Usage
	for i := range sorted {
		t := &sorted[i]
		name := "a recording"
		if t.Out != "" {
			name = lifecycle.ShellQuote(t.Out)
		}
		if t.Device != "" {
			name += " on device " + t.Device
		}
		name += " " + shown(t.Use)
		if t.Coming == (Usage{}) {
			ended[t.Device] = ended[t.Device].Plus(t.Use)
			if size(ended[t.Device]) > size(started) {
				start, started = *t, ended[t.Device]
			}
		} else {
			name += " (still recording)"
			if frees := t.stopFrees(); t.Out != "" && size(frees) > size(stopped) {
				stop, stopped = *t, frees
			}
		}
		if len(names) < savedShown {
			names = append(names, name)
		}
	}
	if len(names) != 0 {
		named = fmt.Sprintf(". Recordings that hold room: %d; the biggest: %s", len(sorted), strings.Join(names, ", "))
	}
	switch {
	case size(stopped) != 0 && size(stopped) >= size(started):
		return named, stop.stop().Hint("it ends the recording, hands it to you and frees about " + shown(stopped)), false
	case size(started) != 0:
		on := "your default device"
		if start.Device != "" {
			on = "device " + start.Device
		}
		return named, nextstep.Frostline("device", "list").Hint("the next start of " + on + " removes the recordings of its last session and frees " +
			shown(started) + ": first collect the ones you still need with `record --stop`, then stop it and start it again when nobody works on it"), true
	}
	return named, nextstep.Words("wait for your recordings in progress to end, then repeat"), false
}
