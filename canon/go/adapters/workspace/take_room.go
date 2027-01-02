package workspace

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode"

	"golang.org/x/sys/unix"

	"frostline/domain/room"
)

// The files of a take that say what became of it.
const (
	// TakeExported says the take was handed to its caller once, or that this was begun: it is over and nothing writes it.
	TakeExported = "exported"
	// TakeForeground says a call waited for the take: the box lets go of it once its caller has the files.
	TakeForeground = "foreground"
	// TakeRetired starts the name of a take that is being deleted.
	TakeRetired = "cleanup-"

	takeOut      = "out"                           // the DIR the caller named
	takeRecorder = "output/recorder-identity.json" // the recorder's own name, written once it holds the take's lease
	takeStart    = time.Minute                     // a take with no recorder by then has none: the step that starts one answers within 5 s
	maxTakeNote  = 4096
)

// TakesHeld is what the recordings of the private root hold. Kept is on the disk now and Coming what running ones may still write, for
// every account; Owner is both for the caller's own, and Held those one by one.
type TakesHeld struct {
	Held                []room.HeldTake
	Owner, Kept, Coming room.Usage
}

// TakeBounds is how a take is held when it does not say how big it may get: Cap the most a sizing note may say, Whole the room of one
// that has none, or that cannot be read.
type TakeBounds struct {
	Cap   room.Take
	Whole room.Usage
	Block uint64
}

// CountTakes adds up the recordings under root. One that ended counts at what it uses. One that a recorder may still write counts at
// what it was held at when it was made, or at what it wrote if that is more; what it may write outside its folder stays whole until then,
// as nobody measures it there. bad is the answer to an entry that is not a take the core
// made.
func CountTakes(ctx context.Context, root string, uid uint32, bounds *TakeBounds, bad error) (TakesHeld, error) {
	var sum TakesHeld
	entries, err := os.ReadDir(root)
	if err != nil {
		return sum, fmt.Errorf("list the recordings: %w", err)
	}
	own := "take-" + strconv.FormatUint(uint64(uid), 10) + "-"
	for _, entry := range entries {
		if ctxErr := ctx.Err(); ctxErr != nil {
			return sum, fmt.Errorf("account for recordings: %w", ctxErr)
		}
		key, retired := strings.CutPrefix(entry.Name(), TakeRetired)
		if !strings.HasPrefix(key, "take-") {
			continue
		}
		if !entry.IsDir() {
			return sum, bad
		}
		kept, coming, countErr := countTake(filepath.Join(root, entry.Name()), retired, bounds, bad)
		if countErr != nil {
			return sum, countErr
		}
		sum.Kept, sum.Coming = sum.Kept.Plus(kept), sum.Coming.Plus(coming)
		if !strings.HasPrefix(key, own) {
			continue
		}
		sum.Owner = sum.Owner.Plus(kept).Plus(coming)
		if !retired {
			held := describeTake(filepath.Join(root, key))
			held.Use, held.Coming = kept.Plus(coming), coming
			if foreground, _ := TakeMarked(filepath.Join(root, key), TakeForeground, bad); foreground && coming != (room.Usage{}) {
				held.Out = "" // its own call holds it: no stop reaches it yet
			}
			sum.Held = append(sum.Held, held)
		}
	}
	return sum, nil
}

// countTake is what one take has on the disk and what may still come.
func countTake(take string, retired bool, bounds *TakeBounds, bad error) (kept, coming room.Usage, err error) {
	over := retired
	if !over {
		if over, err = TakeMarked(take, TakeExported, bad); err != nil {
			return kept, coming, err
		}
	}
	over = over || recorderGone(take) // before the walk: what a recorder wrote until it ended is all there
	kept, walkErr := takeUse(take)
	if walkErr != nil { // a folder that cannot be read, or is half deleted: what is in it is not known
		return room.Usage{}, bounds.Whole, nil //nolint:nilerr // held whole instead
	}
	if over {
		return kept, coming, nil
	}
	most := bounds.Whole
	if size, ok := ReadTakeSizing(take, bounds.Cap); ok {
		most = size.Reserve(bounds.Block)
	}
	return kept, most.Minus(kept), nil
}

// takeUse is what a take takes on the disk: each entry's blocks, a file's size while the volume has not given it blocks yet (ZFS does
// seconds after the write), and an inode each. It is not a block an entry, as the apps are counted: on a volume with large blocks that
// is several times a take of small frames.
func takeUse(take string) (use room.Usage, err error) {
	err = filepath.WalkDir(take, func(_ string, entry fs.DirEntry, walkErr error) error {
		if errors.Is(walkErr, fs.ErrNotExist) {
			return nil // the recorder renamed or removed it meanwhile
		}
		if walkErr != nil {
			return walkErr
		}
		info, statErr := entry.Info()
		if errors.Is(statErr, fs.ErrNotExist) {
			return nil
		}
		if statErr != nil {
			return fmt.Errorf("stat a recording's entry: %w", statErr)
		}
		one := room.Usage{Inodes: 1}
		if st, ok := info.Sys().(*syscall.Stat_t); ok {
			one.Bytes = uint64(max(st.Blocks, 0)) * 512 //nolint:gosec // not negative
		}
		if info.Mode().IsRegular() {
			one.Bytes = max(one.Bytes, uint64(info.Size())) //nolint:gosec // a file's size is not negative
		}
		use = use.Plus(one)
		return nil
	})
	if err != nil {
		return use, fmt.Errorf("measure a recording: %w", err)
	}
	return use, nil
}

// recorderGone says the take had its recorder and it is over, whatever ended it: a kill, the device's end, a restart of the core. The
// proof is the lease, a lock the kernel takes back when its holder is gone. The order is the point: a recorder takes the lease, then
// names itself, and there is one recorder a take, so a take with a named recorder and a free lease is written by nobody again. A take
// with no named recorder may have one that is only starting, and trying its lease could make that one give up.
func recorderGone(take string) bool {
	if _, err := os.Lstat(filepath.Join(take, takeRecorder)); err != nil {
		return false
	}
	return unlocked(take, "worker.lock")
}

// unlocked says nobody holds the lock of a take's file name.
func unlocked(take, name string) bool {
	fd, err := unix.Open(filepath.Join(take, name), unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0)
	if err != nil {
		return false
	}
	defer func() { _ = unix.Close(fd) }()
	return unix.Flock(fd, unix.LOCK_EX|unix.LOCK_NB) == nil
}

// TakeNeverBegan says no recorder ever took the take and none will: the call that was to start one is long over. The caller of this
// holds the take's identity lock, which a starting call holds too.
func TakeNeverBegan(take string) bool {
	made, err := os.Lstat(filepath.Join(take, "identity.json"))
	if err != nil || time.Since(made.ModTime()) < takeStart {
		return false
	}
	for _, name := range []string{takeRecorder, TakeExported} {
		if _, statErr := os.Lstat(filepath.Join(take, name)); !errors.Is(statErr, fs.ErrNotExist) {
			return false
		}
	}
	return true
}

// TakeMarked says a take has the mark name. One that is not the core's own empty private file answers bad.
func TakeMarked(take, name string, bad error) (bool, error) {
	st, err := os.Lstat(filepath.Join(take, name))
	if errors.Is(err, fs.ErrNotExist) {
		return false, nil
	}
	if err != nil || !ownNote(st) || st.Size() != 0 {
		return false, bad
	}
	return true, nil
}

// describeTake is a take as a refusal names it. What cannot be read is left out.
func describeTake(take string) (held room.HeldTake) {
	var identity struct {
		Device string `json:"device"`
	}
	if raw, ok := readNote(take, "identity.json"); ok && json.Unmarshal(raw, &identity) == nil && identity.Device != "solo" {
		held.Device = identity.Device
	}
	if raw, ok := readNote(take, takeOut); ok && filepath.IsAbs(string(raw)) &&
		strings.IndexFunc(string(raw), func(r rune) bool { return !unicode.IsPrint(r) }) < 0 {
		held.Out = string(raw)
	}
	return held
}

// NameTake writes down the DIR the caller named, for a refusal to say which recording holds the room: without it the take is not named.
// The path is the caller's own text: nothing opens it on the box. foreground is a take its call waits for; without that mark it is kept as
// a background take is.
func NameTake(take *os.Root, out string, foreground bool) {
	if foreground {
		_ = take.WriteFile(TakeForeground, nil, 0o600)
	}
	_ = take.WriteFile(takeOut, []byte(out), 0o600)
}

// TakeInUse is busy for a take that somebody has open: waited with it when a call waits for the take, and may be the one that has it.
func TakeInUse(take *os.Root, busy, waited error) error {
	if _, err := take.Lstat(TakeForeground); err == nil {
		return fmt.Errorf("%w: %w", busy, waited)
	}
	return busy
}

// KeptTake says a take that a call waited for holds its name with nobody at it: its recorder is gone and no call has it open. device is
// the one it was recorded on ("" is the account's default), made when it began.
func KeptTake(take string, bad error) (device string, made time.Time, kept bool) {
	if foreground, err := TakeMarked(take, TakeForeground, bad); err != nil || !foreground || !recorderGone(take) || !unlocked(take, "identity.json") {
		return "", time.Time{}, false
	}
	if identity, err := os.Lstat(filepath.Join(take, "identity.json")); err == nil {
		made = identity.ModTime()
	}
	return describeTake(take).Device, made, true
}

// readNote is one of the core's own small files in a take.
func readNote(take, name string) ([]byte, bool) {
	path := filepath.Join(take, name)
	st, err := os.Lstat(path)
	if err != nil || !ownNote(st) || st.Size() > maxTakeNote {
		return nil, false
	}
	raw, err := os.ReadFile(path) //nolint:gosec // the take's own private folder
	return raw, err == nil
}

// ownNote says a file is the core's own private one, with one name.
func ownNote(st os.FileInfo) bool {
	sys, ok := st.Sys().(*syscall.Stat_t)
	return ok && st.Mode() == 0o600 && int(sys.Uid) == os.Geteuid() && sys.Nlink == 1
}

// TakeRuns says a recording of device that uid started has a recorder that may still write it. state is the account's state folder.
func TakeRuns(state string, uid uint32, device string) bool {
	root := filepath.Join(state, "core-io")
	entries, err := os.ReadDir(root)
	if err != nil {
		return false
	}
	own := "take-" + strconv.FormatUint(uint64(uid), 10) + "-"
	for _, entry := range entries {
		take := filepath.Join(root, entry.Name())
		if !entry.IsDir() || !strings.HasPrefix(entry.Name(), own) {
			continue
		}
		var identity struct {
			Device string `json:"device"`
		}
		raw, ok := readNote(take, "identity.json")
		if !ok || json.Unmarshal(raw, &identity) != nil || identity.Device != device {
			continue
		}
		if _, statErr := os.Lstat(filepath.Join(take, TakeExported)); statErr == nil || recorderGone(take) || TakeNeverBegan(take) {
			continue
		}
		return true
	}
	return false
}
