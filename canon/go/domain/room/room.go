// Package room judges the archive budget's reservations: which limit one would pass, what is using the room, and the command
// that frees it. It reads nothing: the caller brings the usage and the saved-data stores.
package room

import (
	"cmp"
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/nextstep"
)

// ErrNoRoom is what every refusal of the budget is.
var ErrNoRoom = errors.New("no room to unpack the archive")

// Refusal is the budget's refusal: What says which limit the call would pass and what is using the room, Step is the way to free it. It is an
// ErrNoRoom, and it carries the budget's own error.
type Refusal struct {
	Cause error
	What  string
	// Why is what can go from a disk that is too full. Judge does not know it: whoever asks the runtime sets it.
	Why  string
	Step nextstep.Step
	// Free and Want are the volume's free bytes and how many the call asks to find free, set only when the disk is what is short.
	Free, Want uint64
	Admin      bool // the room on the disk is an admin's to make (a box of several accounts)
	Removes    bool // the way on removes recordings: no advice for the stop of one
}

func refusal(cause error, what string, step nextstep.Step) *Refusal {
	return &Refusal{Cause: cause, What: what, Step: step}
}

func (e *Refusal) Error() string {
	said := e.Step.Said("")
	text := e.What + ". Next: " + cmp.Or(said.Next, said.Hint)
	if said.Next != "" && said.Hint != "" {
		text += "   (" + said.Hint + ")"
	}
	if e.Cause != nil {
		return e.Cause.Error() + ": " + text
	}
	return text
}

// Is makes a Refusal an ErrNoRoom.
func (e *Refusal) Is(target error) bool { return target == ErrNoRoom }

// Unwrap is the budget's own error.
func (e *Refusal) Unwrap() error { return e.Cause }

// Usage is what something takes on disk. Beside is what it may write there outside what the share and the box count: only the volume's
// floor is judged by it.
type Usage struct{ Bytes, Inodes, Beside uint64 }

// Plus is a and b together.
func (a Usage) Plus(b Usage) Usage {
	return Usage{Bytes: a.Bytes + b.Bytes, Inodes: a.Inodes + b.Inodes, Beside: a.Beside + b.Beside}
}

// Minus is a without b, never below nothing.
func (a Usage) Minus(b Usage) Usage {
	return Usage{Bytes: a.Bytes - min(a.Bytes, b.Bytes), Inodes: a.Inodes - min(a.Inodes, b.Inodes), Beside: a.Beside - min(a.Beside, b.Beside)}
}

// TreeReserve is the room archives of size bytes need once their entries are counted: twice their size, and a block and an
// inode for every entry.
func TreeReserve(size, entries, block uint64) Usage {
	return Usage{Bytes: 2*size + entries*block, Inodes: entries}
}

// Limits are the floors the volume keeps free, and the most one caller (UID) and the box may hold. Team is a box of several
// accounts, whose records an admin removes.
type Limits struct {
	Floor, UID, Box Usage
	Team            bool
}

// Use is what stands against a reservation. Apps, Saved (counted for a push only), Takes, Uploads and Held are the caller's,
// Incoming what is asked for. Held is the room of the caller's other calls in progress (Calls of them: its calls run side by
// side, and each holds its own room). Installed is every installed app, recording and upload on the box's disk, and Peak what the
// calls and recordings in progress may still write, with Incoming not yet in it. Free is the volume's. Recordings are the caller's,
// one by one (Takes is their sum).
type Use struct {
	Recordings                                                         []HeldTake
	Free, Installed, Peak, Apps, Saved, Takes, Uploads, Held, Incoming Usage
	Calls                                                              int
}

// SavedStore is one app's saved data on one device ("" is the account's default device), as its record says.
type SavedStore struct {
	Device, Bundle string
	Bytes          int64
}

type limit int

const (
	fits limit = iota
	disk
	diskFiles
	share
	shareFiles
	box
	boxFiles
)

// savedShown is how many of the biggest saved-data stores a refusal names.
const savedShown = 3

// Smaller is the way out when the call itself is the biggest part.
func Smaller() nextstep.Step {
	return nextstep.Words("send less in one call (a smaller folder, or fewer --same-path folders)")
}

// AdminDisk is the way out of a team box short of disk.
func AdminDisk() nextstep.Step {
	return nextstep.Words("ask an admin of the box to free disk space: `gc` lists what old run records would free, and its last line is the command that deletes them")
}

// records is the way out for whoever can make room for files themselves.
func records() nextstep.Step {
	return nextstep.Frostline("gc").Hint("it lists what old run records would free; its last line is the command that deletes them")
}

func freeApps() nextstep.Step {
	return nextstep.Frostline("app", "list").Hint("what is installed: `app remove` frees the room of an app you no longer need")
}

func freeBoxApps() nextstep.Step {
	return freeApps().Hint("an admin may remove other members' apps")
}

func freeSaved() nextstep.Step {
	return nextstep.Frostline("state", "list").Hint("every app's saved data and its size: `state clear` erases that of one app on one device, for good")
}

// freeTo is how many GB (of 10^9, as gc counts) make room for a call that asks to find WANT bytes free, with one or two to spare so
// that the next call does not stand at the same line: the runtime's own way out (frostline_gc.way_out) counts to the same number.
func freeTo(want uint64) uint64 { return want/1e9 + 2 }

// Disk is the way out for whoever can make room on the disk themselves: what can go until a call that asks to find WANT bytes
// free has its room. gc runs on the box alone, and the call may have come from another machine.
func Disk(want uint64) nextstep.Step {
	return nextstep.Frostline("gc", "--free-to", strconv.FormatUint(freeTo(want), 10)).
		Hint("on the box itself: it lists what can go and how much it frees; its last line is the command that deletes it")
}

func gib(n uint64) string { return fmt.Sprintf("%.1f GiB", float64(n)/(1<<30)) }

// shown is a size in the unit that ran out, small ones in MiB.
func shown(files bool) func(Usage) string {
	return func(a Usage) string {
		switch {
		case files:
			return fmt.Sprintf("%d files", a.Inodes)
		case a.Bytes < 1<<30/10:
			return fmt.Sprintf("%d MiB", max(1, (a.Bytes+1<<19)>>20))
		}
		return gib(a.Bytes)
	}
}

func (u *Use) owner() Usage { return u.Apps.Plus(u.Saved).Plus(u.Takes).Plus(u.Uploads).Plus(u.Held) }

// short is the first limit the reservation would pass: the volume's free-space floor, then the caller's share, then the box's.
func (u *Use) short(l *Limits) limit {
	peak := u.Peak.Plus(u.Incoming)
	mine, all := u.owner().Plus(u.Incoming), u.Installed.Plus(peak)
	switch {
	case peak.Bytes+peak.Beside+l.Floor.Bytes > u.Free.Bytes:
		return disk
	case peak.Inodes+l.Floor.Inodes > u.Free.Inodes:
		return diskFiles
	case mine.Bytes > l.UID.Bytes:
		return share
	case mine.Inodes > l.UID.Inodes:
		return shareFiles
	case all.Bytes > l.Box.Bytes:
		return box
	case all.Inodes > l.Box.Inodes:
		return boxFiles
	}
	return fits
}

// others names the caller's other calls in progress, with how many they are.
func (u *Use) others() string {
	if u.Calls == 1 {
		return "your other call in progress"
	}
	return fmt.Sprintf("your %d other calls in progress", u.Calls)
}

// parts names what holds the room, each with its size in the unit that ran out.
func (u *Use) parts(files bool) string {
	var out []string
	for _, p := range []struct {
		name string
		use  Usage
	}{{"installed apps (yours and the shared ones)", u.Apps}, {"saved app data", u.Saved}, {"recordings", u.Takes}, {"remote uploads", u.Uploads},
		{u.others(), u.Held}, {"this call", u.Incoming}} {
		switch {
		case p.use == (Usage{}):
		case files:
			out = append(out, fmt.Sprintf("%s %d", p.name, p.use.Inodes))
		default:
			out = append(out, p.name+" "+gib(p.use.Bytes))
		}
	}
	return strings.Join(out, ", ")
}

// Judge is nil when the reservation fits, else its refusal. saved is asked for the caller's saved-data stores only when the
// refusal names them. cause is the budget's own error.
func Judge(u *Use, l *Limits, saved func() []SavedStore, cause error) *Refusal {
	short := u.short(l)
	files := short == diskFiles || short == shareFiles || short == boxFiles
	var what string
	switch short {
	case fits:
		return nil
	case disk:
		peak := u.Peak.Plus(u.Incoming)
		need := peak.Bytes + peak.Beside
		want := need + l.Floor.Bytes
		gb := func(n uint64) float64 { return float64(n) / 1e9 }
		refused := refusal(cause, fmt.Sprintf(
			"the box is short of disk: %.1f GB is free, this call and the others in progress need %.1f GB and %.1f GB must stay free after them, so %.1f GB more has to be free",
			gb(u.Free.Bytes), max(0.1, gb(need)), gb(l.Floor.Bytes), float64(freeTo(want))-gb(u.Free.Bytes)), Disk(want))
		if refused.Free, refused.Want, refused.Admin = u.Free.Bytes, want, l.Team; l.Team {
			refused.Step = AdminDisk()
		}
		return refused
	case diskFiles:
		way := records()
		if l.Team {
			way = AdminDisk()
		}
		return refusal(cause, fmt.Sprintf(
			"the box is short of inodes: %d are free, this call and the others in progress need theirs and %d must stay free after them",
			u.Free.Inodes, l.Floor.Inodes), way)
	case share:
		what = fmt.Sprintf("your account would hold more than its %s share of the box: %s", gib(l.UID.Bytes), u.parts(false))
	case shareFiles:
		what = fmt.Sprintf("your account would hold more than its %d files and folders: %s", l.UID.Inodes, u.parts(true))
	case box, boxFiles:
		most := gib(l.Box.Bytes)
		if files {
			most = fmt.Sprintf("%d files and folders", l.Box.Inodes)
		}
		return refusal(cause, "everything installed and staged on this box would pass its "+most+": "+u.parts(files), freeBoxApps())
	}
	size := func(a Usage) uint64 {
		if files {
			return a.Inodes
		}
		return a.Bytes
	}
	largest := max(size(u.Apps), size(u.Saved), size(u.Held), size(u.Takes))
	switch {
	case size(u.Incoming) > largest:
		return refusal(cause, what, Smaller())
	case largest > 0 && size(u.Takes) == largest:
		named, step, removes := freeTakes(u.Recordings, size, shown(files))
		refused := refusal(cause, what+named, step)
		refused.Removes = removes
		return refused
	case largest > 0 && size(u.Saved) == largest:
		return refusal(cause, what+biggest(saved()), freeSaved())
	case largest > 0 && size(u.Held) == largest:
		return refusal(cause, what, nextstep.Words("wait for your calls in progress to end, then repeat"))
	}
	return refusal(cause, what, freeApps())
}

// SavedOver refuses a push whose account has saved more than its whole share (the walk of it stops there).
func SavedOver(l *Limits, saved []SavedStore, cause error) *Refusal {
	return refusal(cause, fmt.Sprintf(
		"your saved app data alone takes your %s (or %d files and folders) share of the box, so nothing more can be pushed into it",
		gib(l.UID.Bytes), l.UID.Inodes)+biggest(saved), freeSaved())
}

// AppsOver refuses a call on a box whose installed apps alone pass what the box may hold.
func AppsOver(l *Limits, cause error) *Refusal {
	return refusal(cause, "the apps installed on this box already take more than its "+gib(l.Box.Bytes)+" for apps and staged input", freeBoxApps())
}

// biggest names the biggest saved-data stores. Which of them can go is their owner's to say: no next step erases one.
func biggest(stores []SavedStore) string {
	if len(stores) == 0 {
		return ""
	}
	sorted := slices.Clone(stores)
	slices.SortStableFunc(sorted, func(a, b SavedStore) int { return int(max(-1, min(1, b.Bytes-a.Bytes))) })
	var names []string
	for _, s := range sorted[:min(savedShown, len(sorted))] {
		on := "your default device"
		if s.Device != "" {
			on = "device " + s.Device
		}
		names = append(names, fmt.Sprintf("%s on %s %s", s.Bundle, on, gib(uint64(max(s.Bytes, 0))))) //nolint:gosec // not negative
	}
	return fmt.Sprintf(". %d saved stores; the biggest: %s", len(sorted), strings.Join(names, ", "))
}

// OwnsKey is whether name, a folder of STATE/appdata, holds account's saved data: @ACCOUNT or @ACCOUNT@DEVICE. A box with one
// owner (no account) keys its data by the device alone.
func OwnsKey(account, name string) bool {
	if account == "" {
		return !strings.HasPrefix(name, "@")
	}
	owner := "@" + account
	return name == owner || strings.HasPrefix(name, owner+"@")
}
