// Package private is the account's private devices: which device names are private and which key opens each. A device is private
// from the start that said so (frostline up APP --private FILE) until its saved data is cleared, so its word outlives the device:
// the logins an app saved are still there after `down`. The book keeps the key's sum, never the key, and no reply, log or run record
// carries either. The one check of it is the service's custody check (service/custody.go).
//
// The words are files and no rows of the core's store, because a word lives exactly as long as the saved logins it stands for, and
// those are files beside it: a store that is removed or put back must not leave a signed-in device open, and a word is on the disk
// before the device starts, which a commit of the store is not.
//
// It keeps the account's own pages, scripts and mistakes out. It is no wall against a program of the same account, which can read
// the key's file and the state folder as the account itself can.
package private

import (
	"cmp"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"syscall"
	"time"
)

// Word is what makes a device private: the sum of its key, and the ID its runs' marks carry. The ID is random and no secret.
type Word struct {
	Since time.Time `json:"since"`
	ID    string    `json:"id"`
	Sum   string    `json:"sum"`
}

// Opens says whether key is the word's key.
func (w *Word) Opens(key string) bool {
	return w != nil && key != "" && subtle.ConstantTimeCompare([]byte(sumOf(key)), []byte(w.Sum)) == 1
}

func sumOf(key string) string {
	sum := sha256.Sum256([]byte(key))
	return hex.EncodeToString(sum[:])
}

var (
	// ErrTaken is a word for a device that has one already.
	ErrTaken = errors.New("the device is private already")
	// ErrStarting is a word for a device that starts without one: it would come up open, or shut to whoever starts it.
	ErrStarting = errors.New("the device is starting, and not as a private one")
	// ErrEnding is a start of a device whose data is being erased.
	ErrEnding = errors.New("the saved data of the device is being erased")
	// ErrDamaged is a word that is there and is none (a half-written file, a link, a folder): no key opens it, and it can only be ended.
	// Every other error says that the word could not be read, which may pass: nothing is known of the device then.
	ErrDamaged = errors.New("not a word")
)

// Book is the folder the words are kept in: one file per private device, and one mark per run a private device made.
type Book struct {
	using map[string]int    // by device: how many starts are under way, or -1 while its word ends
	loose map[string]string // by device: the ID of a word that goes with the last of those starts when no run was made under it
	state string
	mu    sync.Mutex
}

// Open is the book of the account whose Frostline state folder is state. It touches nothing.
func Open(state string) *Book {
	return &Book{state: state, using: map[string]int{}, loose: map[string]string{}}
}

// Starting holds device's word as it is while a start of device is under way: ErrEnding while that word is being ended.
func (b *Book) Starting(device string) (done func(), err error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.start(device)
}

// StartingUnder is Starting of a device that is private under key from here on: the word is there before anything of the start is, and
// a device that starts without one gets none (ErrStarting). It leaves a word that is there as it is, whatever its key. The word it gave
// goes again when no run was made under it by the time the last start of the device has ended, and never before: another start may rely
// on it by then.
func (b *Book) StartingUnder(device, key string, now time.Time) (done func(), err error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	w, err := b.first(device, sumOf(key), now)
	if err != nil {
		return nil, err
	}
	done, err = b.start(device)
	if w != nil && err == nil {
		b.loose[device] = w.ID
	}
	return done, err
}

// StartingAs is StartingUnder with the key that opens from: a copy of a private device is as private as it is. gave is the ID of the
// word it gave, "" for a device that had one. That word stays, because a copy of from's data may lie under it: Loosen lets it go.
func (b *Book) StartingAs(from, device string, now time.Time) (gave string, done func(), err error) {
	source, err := b.Word(from)
	if err != nil || source == nil {
		return "", nil, fmt.Errorf("the word of %s: %w", from, cmp.Or(err, fs.ErrNotExist))
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	w, err := b.first(device, source.Sum, now)
	if err != nil {
		return "", nil, err
	}
	if w != nil {
		gave = w.ID
	}
	done, err = b.start(device)
	return gave, done, err
}

// Loosen lets the word gave of device go with the last start of device, unless a run was made under it: nothing of what it guards is
// saved. The caller holds a start of device.
func (b *Book) Loosen(device, gave string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if gave != "" && b.using[device] > 0 {
		b.loose[device] = gave
	}
}

// first gives device its word before a start, nil when it has one already.
func (b *Book) first(device, sum string, now time.Time) (*Word, error) {
	if !isDevice(device) {
		return nil, fmt.Errorf("%q cannot be a private device", device)
	}
	switch n := b.using[device]; {
	case n < 0:
		return nil, ErrEnding
	case n > 0:
		if had, err := b.Word(device); had == nil && err == nil {
			return nil, ErrStarting
		}
	}
	w, err := b.give(device, sum, now)
	if errors.Is(err, ErrTaken) {
		return nil, nil //nolint:nilnil // it has one
	}
	return w, err
}

func (b *Book) start(device string) (done func(), err error) {
	if b.using[device] < 0 {
		return nil, ErrEnding
	}
	b.using[device]++
	return func() {
		b.mu.Lock()
		defer b.mu.Unlock()
		if b.using[device]--; b.using[device] > 0 {
			return
		}
		delete(b.using, device)
		id := b.loose[device]
		delete(b.loose, device)
		if id == "" {
			return
		}
		if made, err := b.Made(id); err == nil && !made { // no run, so nothing was saved under the word
			_ = b.End(device, id)
		}
	}, nil
}

// Ending keeps every start of device out while its data is erased and its word ended: ErrStarting while a start is under way, ErrEnding
// while another call erases it.
func (b *Book) Ending(device string) (done func(), err error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	switch n := b.using[device]; {
	case n > 0:
		return nil, ErrStarting
	case n < 0:
		return nil, ErrEnding
	}
	b.using[device] = -1
	return func() {
		b.mu.Lock()
		defer b.mu.Unlock()
		delete(b.using, device)
	}, nil
}

// isName says whether s is a name of at most limit letters, digits and signs that begins with a letter or a digit. It is no regular
// expression: every frostline command loads this package, and compiling three of them took a quarter more allocations for each command.
func isName(s string, limit int, signs string) bool {
	if s == "" || len(s) > limit {
		return false
	}
	for i := range len(s) {
		c := s[i]
		if (c < '0' || c > '9') && (c < 'A' || c > 'Z') && (c < 'a' || c > 'z') && (i == 0 || strings.IndexByte(signs, c) < 0) {
			return false
		}
	}
	return true
}

func isDevice(s string) bool { return isName(s, 16, "-") }
func isRun(s string) bool    { return isName(s, 128, "._-") }

func (b *Book) devices() string { return filepath.Join(b.state, "private", "devices") }
func (b *Book) runs() string    { return filepath.Join(b.state, "private", "runs") }

const maxBytes = 4096

// Word is device's word, nil for a device that is not private. A word that is there and is none (ErrDamaged) or cannot be read is an
// error, never "not private".
func (b *Book) Word(device string) (*Word, error) {
	if !isDevice(device) {
		return nil, nil //nolint:nilnil // no name a device can be started under: never private
	}
	return readWord(filepath.Join(b.devices(), device+".json"))
}

func readWord(path string) (*Word, error) {
	raw, err := read(path)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return nil, nil //nolint:nilnil // no word: not private
	case errors.Is(err, syscall.ELOOP), errors.Is(err, syscall.EISDIR):
		return nil, fmt.Errorf("%w: %w", ErrDamaged, err)
	case err != nil:
		return nil, err
	}
	var w Word
	if json.Unmarshal(raw, &w) != nil || w.ID == "" || len(w.Sum) != sha256.Size*2 {
		return nil, ErrDamaged
	}
	return &w, nil
}

// read reads one small file of the book, following no link.
func read(path string) ([]byte, error) {
	file, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // a checked name in the account's own state folder
	if err != nil {
		return nil, err //nolint:wrapcheck // the callers ask which error it is
	}
	defer func() { _ = file.Close() }()
	raw, err := io.ReadAll(io.LimitReader(file, maxBytes))
	if err != nil {
		return nil, fmt.Errorf("read %s: %w", filepath.Base(path), err)
	}
	return raw, nil
}

// Give makes device private under key, outside any start. ErrTaken when it is private already, whatever its key.
func (b *Book) Give(device, key string, now time.Time) (*Word, error) {
	if !isDevice(device) {
		return nil, fmt.Errorf("%q cannot be a private device", device)
	}
	return b.give(device, sumOf(key), now)
}

func (b *Book) give(device, sum string, now time.Time) (*Word, error) {
	id := make([]byte, 16)
	_, _ = rand.Read(id) // never fails (crypto/rand)
	w := &Word{ID: hex.EncodeToString(id), Sum: sum, Since: now.UTC().Truncate(time.Second)}
	raw, err := json.Marshal(w)
	if err != nil {
		return nil, fmt.Errorf("the word of %s: %w", device, err)
	}
	if err := put(b.devices(), device+".json", raw); errors.Is(err, fs.ErrExist) {
		return nil, ErrTaken
	} else if err != nil {
		return nil, fmt.Errorf("the word of %s: %w", device, err)
	}
	return w, nil
}

// put writes a new file whole: a reader sees all of it or none, and one that is there stays as it is (fs.ErrExist).
func put(dir, name string, raw []byte) error {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return fmt.Errorf("make its folder: %w", err)
	}
	tmp, err := os.CreateTemp(dir, ".new-") // 0600
	if err != nil {
		return fmt.Errorf("write it: %w", err)
	}
	defer func() { _ = os.Remove(tmp.Name()) }()
	_, err = tmp.Write(raw)
	if err == nil {
		err = tmp.Sync() // a word lost to a power cut would leave a signed-in device open
	}
	if closed := tmp.Close(); err == nil {
		err = closed
	}
	if err != nil {
		return fmt.Errorf("write it: %w", err)
	}
	if err := os.Link(tmp.Name(), filepath.Join(dir, name)); err != nil {
		return err //nolint:wrapcheck // the callers ask for fs.ErrExist
	}
	return syncDir(dir)
}

func syncDir(dir string) error {
	d, err := os.Open(dir) //nolint:gosec // the account's own state folder
	if err != nil {
		return fmt.Errorf("keep it: %w", err)
	}
	defer func() { _ = d.Close() }()
	if err := d.Sync(); err != nil {
		return fmt.Errorf("keep it: %w", err)
	}
	return nil
}

// End ends device's word when it is still the word id. The marks of its runs stay: no key opens those records any more.
func (b *Book) End(device, id string) error {
	w, err := b.Word(device)
	if err != nil || w == nil || w.ID != id {
		return err
	}
	return b.Drop(device)
}

// Drop ends device's word whatever it says, one that cannot be read too.
func (b *Book) Drop(device string) error {
	if !isDevice(device) {
		return nil
	}
	if err := os.Remove(filepath.Join(b.devices(), device+".json")); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("end the word of %s: %w", device, err)
	}
	return nil
}

// list is what one of the book's folders holds; one that is not there holds nothing.
func list(dir string) ([]fs.DirEntry, error) {
	entries, err := os.ReadDir(dir)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	return entries, err //nolint:wrapcheck // the callers say what they list
}

// Devices are the names of the private devices, sorted.
func (b *Book) Devices() ([]string, error) {
	entries, err := list(b.devices())
	if err != nil {
		return nil, fmt.Errorf("list the private devices: %w", err)
	}
	var out []string
	for _, e := range entries {
		if name, ok := strings.CutSuffix(e.Name(), ".json"); ok && isDevice(name) {
			out = append(out, name)
		}
	}
	slices.Sort(out)
	return out, nil
}

// Mark says which private device made a run, under which word.
type Mark struct {
	Device string `json:"device"`
	ID     string `json:"id"`
}

// MarkRun says run was made by the private device mark names, so its record needs that device's key, also when the run's name says
// another device (a prepared device that took its place) and after the word ended. The marks of runs whose records are gone go with
// the next one made.
func (b *Book) MarkRun(run string, mark Mark) error {
	if !isRun(run) {
		return fmt.Errorf("%q is no run", run)
	}
	if had, err := b.Run(run); err == nil && had != nil { // every write of a run's record asks; the first one marks it
		return nil
	}
	b.dropMarks()
	raw, err := json.Marshal(mark)
	if err != nil {
		return fmt.Errorf("the mark of run %s: %w", run, err)
	}
	if err := put(b.runs(), run, raw); err != nil && !errors.Is(err, fs.ErrExist) {
		return fmt.Errorf("the mark of run %s: %w", run, err)
	}
	return nil
}

// markKept is how long a mark is kept whatever it finds of its run: a launch marks its run before it makes the record's folder.
const markKept = time.Hour

func (b *Book) dropMarks() {
	entries, err := list(b.runs())
	if err != nil {
		return // they go with a later run's
	}
	for _, e := range entries {
		info, err := e.Info()
		if err != nil || time.Since(info.ModTime()) < markKept {
			continue
		}
		if _, err := os.Lstat(filepath.Join(b.state, "runs", e.Name())); errors.Is(err, fs.ErrNotExist) {
			_ = os.Remove(filepath.Join(b.runs(), e.Name()))
		}
	}
}

// Run is the mark of run, nil for a run no private device made. A mark that is there and cannot be read is an error.
func (b *Book) Run(run string) (*Mark, error) {
	if !isRun(run) {
		return nil, nil //nolint:nilnil // no run's name: no mark
	}
	raw, err := read(filepath.Join(b.runs(), run))
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil //nolint:nilnil // not marked
	}
	if err != nil {
		return nil, err
	}
	var m Mark
	if json.Unmarshal(raw, &m) != nil || m.Device == "" || m.ID == "" {
		return nil, errors.New("not a mark")
	}
	return &m, nil
}

// Made says whether a private device made a run under the word id.
func (b *Book) Made(id string) (bool, error) {
	entries, err := list(b.runs())
	if err != nil {
		return false, fmt.Errorf("list the runs of private devices: %w", err)
	}
	for _, e := range entries {
		mark, err := b.Run(e.Name())
		if err != nil || mark != nil && mark.ID == id {
			return true, err
		}
	}
	return false, nil
}

// RunOf reads a run's name, agent-DATE-NUMBER-DEVICE: the device it was started as and when. ok is false for a name that says neither
// (the session started without --device, which is never private).
func RunOf(run string) (device string, at time.Time, ok bool) {
	const layout = "20060102T150405"
	rest, agent := strings.CutPrefix(run, "agent-")
	date, rest, dated := strings.Cut(rest, "-")
	number, device, named := strings.Cut(rest, "-")
	if !agent || !dated || !named || device == "" || number == "" || strings.Trim(number, "0123456789") != "" || len(date) != len(layout) {
		return "", time.Time{}, false
	}
	at, err := time.Parse(layout, date)
	return device, at, err == nil
}
