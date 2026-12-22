package room

import (
	"fmt"
	"math"
	"slices"
	"strings"
	"time"

	"frostline/domain/lifecycle"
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
	// Native and NoLength: a native take writes the device's raw frames, and a native take with no --seconds is bounded by the cap
	// alone.
	Native, NoLength bool
}

// Take is how big a take is held at: the megabytes its folder may reach and the entries (frame files) it may hold. Its output tar is
// not part of it: the tar is made only when the take is stopped, out of what the take wrote, and is held then for its own size
// (TarReserve).
type Take struct{ MB, Frames uint64 }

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
	return Usage{Bytes: most + rounding, Inodes: entries}
}

// TarReserve is the room a stopped take's tar needs on a volume of block-sized blocks, for an output folder of size bytes in entries
// files and folders: every file's data, a header for each entry (with the padding of its data, at most a header more), the two
// closing records, and the tar file's own last block.
func TarReserve(size, entries, block uint64) Usage {
	const record = 512
	return Usage{Bytes: size + 2*record*entries + 2*record + block, Inodes: 1}
}

// HeldTake is one of the caller's recordings as the budget counts it.
type HeldTake struct {
	Collected time.Time // when its caller got it (zero: nobody has it yet): from then on it is a copy, and makes room when room is needed
	Key       string    // its folder in the core's private root
	Out       string    // the DIR its caller named; "" when the take does not say
	Device    string    // "" is the account's default device
	Use       Usage     // what it holds
	Running   bool      // its recorder may still write
	InCall    bool      // it runs inside a call that is still open, and ends with it: a stop does not reach it
}

// Yield takes the recordings the caller already has out of u, oldest first, until what is asked fits, and answers them: they are the
// ones to remove. It answers none when everything fits as it is, and none when all of them would not be enough: u is then left
// without them, so that a refusal names what really is in the way.
func (u *Use) Yield(l *Limits) []HeldTake {
	if u.short(l) == fits {
		return nil
	}
	var copies, stay []HeldTake
	for _, t := range u.Recordings {
		if t.Collected.IsZero() || t.Key == u.Stopping {
			stay = append(stay, t)
		} else {
			copies = append(copies, t)
		}
	}
	slices.SortStableFunc(copies, func(a, b HeldTake) int { return a.Collected.Compare(b.Collected) })
	for i, t := range copies {
		u.Takes, u.Installed, u.Free = u.Takes.Minus(t.Use), u.Installed.Minus(t.Use), u.Free.Plus(t.Use)
		if u.short(l) == fits {
			u.Recordings = slices.Concat(stay, copies[i+1:])
			return copies[:i+1]
		}
	}
	u.Recordings = stay
	return nil
}

// stoppable is what the caller's recordings hold that a stop can free: all but the one this call is stopping.
func (u *Use) stoppable() (takes []HeldTake, all Usage) {
	all = u.Takes
	for _, t := range u.Recordings {
		if t.Key == u.Stopping {
			all = all.Minus(t.Use)
			continue
		}
		takes = append(takes, t)
	}
	return takes, all
}

// stopOne names the recordings that hold the most and the command that frees the biggest whose DIR is known. size is a take's size in
// the unit that ran out, and shown its words.
func stopOne(takes []HeldTake, size func(Usage) uint64, shown func(Usage) string) (named, next string) {
	if len(takes) == 0 {
		return "", TakesNext
	}
	sorted := slices.Clone(takes)
	slices.SortStableFunc(sorted, func(a, b HeldTake) int {
		switch x, y := size(a.Use), size(b.Use); {
		case x > y:
			return -1
		case x < y:
			return 1
		}
		return 0
	})
	names := make([]string, 0, savedShown)
	for i := range sorted[:min(savedShown, len(sorted))] {
		t := &sorted[i]
		name := t.words() + " " + shown(t.Use)
		switch {
		case t.InCall:
			name += " (recording in a call that is still open)"
		case t.Running:
			name += " (still recording)"
		}
		names = append(names, name)
	}
	named = fmt.Sprintf(". %d recordings hold room; the biggest: %s", len(sorted), strings.Join(names, ", "))
	if len(sorted) == 1 {
		named = ". It is " + strings.Join(names, "")
	}
	sorted = slices.DeleteFunc(sorted, func(t HeldTake) bool { return t.InCall })
	if len(sorted) == 0 {
		return named, "wait for your recordings in progress to end, then repeat"
	}
	known := slices.IndexFunc(sorted, func(t HeldTake) bool { return t.Out != "" })
	if known < 0 {
		return named, "frostline record --stop DIR" + sorted[0].flag() + "   (DIR is the folder it was started with; it hands you the recording and frees its room)"
	}
	t := &sorted[known]
	return named, "frostline record --stop " + lifecycle.ShellQuote(t.Out) + t.flag() + "   (it hands you the recording and frees its room)"
}

// words is the take as a person knows it: the folder they named and its device.
func (t *HeldTake) words() string {
	name := "a recording"
	if t.Out != "" {
		name = lifecycle.ShellQuote(t.Out)
	}
	if t.Device != "" {
		name += " on device " + t.Device
	}
	return name
}

func (t *HeldTake) flag() string {
	if t.Device == "" {
		return ""
	}
	return " --device " + t.Device
}
