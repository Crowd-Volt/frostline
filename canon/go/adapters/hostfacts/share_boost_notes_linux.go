package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
)

// A boost changes a device's unit for as long as the core holds it. A core that stops mid-boot (a kit switch's restart, the watchdog,
// an out-of-memory kill, a panic) runs no defer, and its token goes back to the box when its process ends. So before
// it changes a unit the boost writes down what the unit had, in a note under the core's runtime folder, and keeps the note current as
// it widens new threads; the core's next start puts back whatever a note names (Sweep) and removes it. A normal end removes the note
// after it has put everything back.

const (
	maxBoostNotes     = 256
	maxBoostNoteBytes = 256 << 10
)

// boostNote is what a boost changed on one unit: the unit's weight before it, and each thread's CPUs before it was widened.
type boostNote struct {
	Threads map[string]string `json:"threads"` // tid -> the CPU list it had
	Device  string            `json:"device"`
	Session string            `json:"session"`
	Unit    string            `json:"unit"`   // the launch unit, as the session record names it
	Weight  string            `json:"weight"` // cpu.weight before the boost ("" when the boost did not change it)
	Base    string            `json:"base"`   // the list the device's threads are born with
	Wide    string            `json:"wide"`   // the list the boost widened them to
	path    string
}

// shareBoostNotes is the folder of the account's boost notes: the core's runtime folder ($XDG_RUNTIME_DIR/frostline, as its socket),
// which ends with the account's last session or a reboot, as the devices do.
func shareBoostNotes(uid uint32) string {
	dir := os.Getenv("XDG_RUNTIME_DIR")
	if dir == "" {
		dir = "/run/user/" + strconv.FormatUint(uint64(uid), 10)
	}
	return filepath.Join(filepath.Clean(dir), "frostline", "share-boost")
}

// notesFolder makes (when make) and checks the notes folder: a real folder of the account's, which nobody else may write in.
func notesFolder(dir string, uid uint32, create bool) bool {
	if dir == "" {
		return false
	}
	if create {
		_ = os.MkdirAll(filepath.Dir(dir), 0o700)
		_ = os.Mkdir(dir, 0o700)
	}
	info, err := os.Lstat(dir)
	if err != nil || !info.IsDir() || info.Mode().Perm()&0o022 != 0 {
		return false
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	return ok && st.Uid == uid
}

func cpuSetText(set *unix.CPUSet) string {
	var parts []string
	for cpu := range len(set) * 64 {
		if set.IsSet(cpu) {
			parts = append(parts, strconv.Itoa(cpu))
		}
	}
	return strings.Join(parts, ",")
}

func cpuSetOf(text string) unix.CPUSet {
	var set unix.CPUSet
	for _, cpu := range parseCPUList(boundedCPUText(text)) {
		set.Set(cpu)
	}
	return set
}

// save writes the note of h (atomically: a new file renamed over the old one). A note that cannot be written leaves the boost as it
// is: the normal end still puts everything back.
func (h *unitBoost) save() {
	n := h.note
	if n == nil {
		return
	}
	n.Weight, n.Base, n.Wide = "", "", cpuSetText(&h.wide)
	if h.weighted {
		n.Weight = h.weight
	}
	if h.haveBase {
		n.Base = cpuSetText(&h.base)
	}
	n.Threads = make(map[string]string, len(h.orig))
	for tid := range h.orig {
		set := h.orig[tid]
		n.Threads[strconv.Itoa(tid)] = cpuSetText(&set)
	}
	data, err := json.Marshal(n)
	if err != nil {
		return
	}
	tmp := filepath.Join(filepath.Dir(n.path), "."+filepath.Base(n.path))
	fd, err := syscall.Open(tmp, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_TRUNC|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return
	}
	file := os.NewFile(uintptr(fd), filepath.Base(tmp))
	_, werr := file.Write(data)
	if cerr := file.Close(); werr != nil || cerr != nil {
		_ = os.Remove(tmp)
		return
	}
	_ = os.Rename(tmp, n.path)
}

// cgroupDefaultWeight is a unit's cpu.weight when nothing set one (cgroup v2).
const cgroupDefaultWeight = "100"

// originalWeight is the weight a boost gives back at its end: the unit's weight as read, unless that is the boost's own (a boost a
// stopped core left, REV-2500 N1), which is never an original: then the weight the unit's note recorded, else the default.
func originalWeight(seen string, note *boostNote, uid uint32) string {
	if seen != shareBoostWeight {
		return seen
	}
	if note != nil {
		if prior, err := readNote(note.path, uid); err == nil && prior.Weight != "" && prior.Weight != shareBoostWeight {
			return prior.Weight
		}
	}
	return cgroupDefaultWeight
}

// forget removes the note of h once everything is back.
func (h *unitBoost) forget() {
	if h.note != nil {
		_ = os.Remove(h.note.path)
	}
}

// readNote reads one note: a regular file of the account's, opened without following a link or blocking, at most maxBoostNoteBytes.
func readNote(path string, uid uint32) (*boostNote, error) {
	fd, err := syscall.Open(path, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, err //nolint:wrapcheck // the sweep only drops the note
	}
	file := os.NewFile(uintptr(fd), filepath.Base(path))
	defer func() { _ = file.Close() }()
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil || st.Mode&syscall.S_IFMT != syscall.S_IFREG || st.Uid != uid || st.Size > maxBoostNoteBytes {
		return nil, errors.New("not a boost note")
	}
	data, err := io.ReadAll(io.LimitReader(file, maxBoostNoteBytes+1))
	if err != nil {
		return nil, err //nolint:wrapcheck // as above
	}
	var n boostNote
	if err := json.Unmarshal(data, &n); err != nil {
		return nil, err //nolint:wrapcheck // as above
	}
	n.path = path
	return &n, nil
}

// hold is the boost the note describes, on the unit folder dir, ready to be ended.
func (n *boostNote) hold(roots burstRoots, dir string, uid uint32) *unitBoost {
	h := &unitBoost{since: time.Now(), roots: roots, unit: dir, uid: uid, note: n, orig: make(map[int]unix.CPUSet, len(n.Threads)),
		born: map[int]bool{}, weight: n.Weight, weighted: n.Weight != "", wide: cpuSetOf(n.Wide)}
	if n.Base != "" {
		h.base, h.haveBase = cpuSetOf(n.Base), true
	}
	for tid, text := range n.Threads {
		if id, err := strconv.Atoi(tid); err == nil && cpuSetOf(text) != h.wide { // a thread born wide takes base
			h.orig[id] = cpuSetOf(text)
		}
	}
	return h
}

// Sweep puts back what a boost of a core that stopped mid-boot left on the account's units, from their notes, and removes the
// notes. It returns the units it put back. Only the account's one core may run it (Start): the notes do not say which core wrote
// them, so any other caller ends the boost of a device that is still booting.
func (b *ShareBoost) Sweep(ctx context.Context) int {
	if !notesFolder(b.notes, b.uid, false) {
		return 0
	}
	entries, err := os.ReadDir(b.notes)
	if err != nil {
		return 0
	}
	swept := 0
	for i, entry := range entries {
		path := filepath.Join(b.notes, entry.Name())
		if i >= maxBoostNotes || !strings.HasSuffix(entry.Name(), ".json") || strings.HasPrefix(entry.Name(), ".") {
			_ = os.Remove(path) // a note being written when the core stopped, or more than a core could have left
			continue
		}
		n, err := readNote(path, b.uid)
		if err != nil {
			_ = os.Remove(path)
			continue
		}
		dir, ok := b.unitDir(n.Unit)
		if !ok { // the device has gone, and its unit with it
			_ = os.Remove(path)
			continue
		}
		read, cancel := context.WithTimeout(ctx, 2*time.Second)
		moved := n.hold(b.roots, dir, b.uid).end(func() []int { return b.current(read, n.Device, n.Session) })
		cancel()
		swept++
		slog.Info("share launch boost put back after a core stop", "device", n.Device, "session", n.Session, //nolint:gosec // the core's own note
			"unit", filepath.Base(dir), "threads", moved, "weight", n.Weight)
	}
	return swept
}
