package private_test

import (
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/private"
)

const (
	key   = "made-up-key-of-one-private-device"
	other = "made-up-key-of-another-private-device"
)

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

// got is the word a call of the book answered with, which has to be there.
func got(t *testing.T) func(*private.Word, error) private.Word {
	t.Helper()
	return func(w *private.Word, err error) private.Word {
		t.Helper()
		if err != nil || w == nil {
			t.Fatalf("no word: %v", err)
			return private.Word{}
		}
		return *w
	}
}

func TestAWordOpensToItsKeyAlone(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	book := private.Open(state)
	if w, err := book.Word("mine"); w != nil || err != nil {
		t.Fatalf("a device nobody made private: %v %v", w, err)
	}
	given := got(t)(book.Give("mine", key, time.Now()))
	word := got(t)(private.Open(state).Word("mine")) // another core reads it
	if !word.Opens(key) || word.Opens(other) || word.Opens("") || word.Opens(word.Sum) || word.ID != given.ID {
		t.Fatal("the word opens to something other than its key")
	}
	var none *private.Word
	if none.Opens(key) || none.Opens("") {
		t.Fatal("no word opened")
	}
	if _, err := book.Give("mine", other, time.Now()); !errors.Is(err, private.ErrTaken) {
		t.Fatalf("a second key took the device: %v", err)
	}
	if word = got(t)(book.Word("mine")); !word.Opens(key) {
		t.Fatal("the refused key changed the word")
	}
	// nobody else on the machine reads the folder or the word, and neither the key nor half of it is on the disk
	must(t, filepath.WalkDir(filepath.Join(state, "private"), func(path string, d fs.DirEntry, err error) error {
		must(t, err)
		info, err := d.Info()
		must(t, err)
		if info.Mode().Perm()&0o077 != 0 {
			t.Errorf("%s has mode %v", path, info.Mode().Perm())
		}
		if !d.IsDir() {
			raw, err := os.ReadFile(path) //nolint:gosec // the test's own folder
			must(t, err)
			if strings.Contains(string(raw), key[:16]) || strings.HasPrefix(d.Name(), ".new-") {
				t.Errorf("%s holds the key, or is a file that was only being made", path)
			}
		}
		return nil
	}))
}

// A word that is there and cannot be read is an error and never "not private"; ending the word by its name still works.
func TestAWordNobodyCanReadIsNoOpenDevice(t *testing.T) {
	t.Parallel()
	for name, make := range map[string]func(path string) error{
		"empty":      func(path string) error { return os.WriteFile(path, nil, 0o600) },
		"half":       func(path string) error { return os.WriteFile(path, []byte(`{"since":"2026-12-0`), 0o600) },
		"no sum":     func(path string) error { return os.WriteFile(path, []byte(`{"id":"x","sum":""}`), 0o600) },
		"a link":     func(path string) error { return os.Symlink("/dev/null", path) },
		"a dead one": func(path string) error { return os.Symlink("gone", path) },
		"a folder":   func(path string) error { return os.Mkdir(path, 0o700) },
	} {
		state := t.TempDir()
		dir := filepath.Join(state, "private", "devices")
		must(t, os.MkdirAll(dir, 0o700))
		must(t, make(filepath.Join(dir, "mine.json")))
		book := private.Open(state)
		if w, err := book.Word("mine"); !errors.Is(err, private.ErrDamaged) || w != nil {
			t.Errorf("%s: %v %v", name, w, err)
		}
		if _, err := book.Give("mine", key, time.Now()); !errors.Is(err, private.ErrTaken) {
			t.Errorf("%s: a new word was written over it: %v", name, err)
		}
		if err := book.Drop("mine"); err != nil {
			t.Errorf("%s: it stays for good: %v", name, err)
		}
		if w, err := book.Word("mine"); err != nil || w != nil {
			t.Errorf("%s: after its end: %v %v", name, w, err)
		}
	}
}

// A folder nobody can read says nothing of any device: another error than a damaged word's, whose data may be thrown away.
func TestAFolderNobodyCanReadIsNoDamagedWord(t *testing.T) {
	t.Parallel()
	if os.Geteuid() == 0 {
		t.Skip("root reads every folder")
	}
	state := t.TempDir()
	dir := filepath.Join(state, "private", "devices")
	must(t, os.MkdirAll(dir, 0o700))
	must(t, os.Chmod(dir, 0))
	t.Cleanup(func() { _ = os.Chmod(dir, 0o700) }) //nolint:gosec // a test's folder
	if w, err := private.Open(state).Word("mine"); err == nil || w != nil || errors.Is(err, private.ErrDamaged) {
		t.Fatalf("%v %v", w, err)
	}
}

func TestOneOfManyTakesAName(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	var took sync.Map
	var all sync.WaitGroup
	for i := range 16 {
		all.Go(func() {
			if w, err := book.Give("mine", key+string(rune('a'+i)), time.Now()); err == nil {
				took.Store(i, w.ID)
			} else if !errors.Is(err, private.ErrTaken) {
				t.Error(err)
			}
		})
	}
	all.Wait()
	n := 0
	took.Range(func(_, id any) bool {
		n++
		if w, err := book.Word("mine"); err != nil || w.ID != id {
			t.Errorf("the one that took it is not the one that has it: %v", err)
		}
		return true
	})
	if n != 1 {
		t.Fatalf("%d took one name", n)
	}
}

func TestAWordEndsOnlyWithItsOwnID(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	first := got(t)(book.Give("mine", key, time.Now()))
	must(t, book.End("mine", first.ID))
	second := got(t)(book.Give("mine", key, time.Now()))
	must(t, book.End("mine", first.ID)) // an end that comes late
	if w, err := book.Word("mine"); err != nil || w == nil || w.ID != second.ID || first.ID == second.ID {
		t.Fatalf("the end of an earlier word ended this one: %v %v", w, err)
	}
	must(t, book.End("never", first.ID))
	for _, name := range []string{"", ".", "..", "a/b", "../mine", "-x", "a b", strings.Repeat("a", 17)} {
		if _, err := book.Give(name, key, time.Now()); err == nil || errors.Is(err, private.ErrTaken) {
			t.Errorf("%q became private: %v", name, err)
		}
		if w, err := book.Word(name); w != nil || err != nil {
			t.Errorf("%q: %v %v", name, w, err)
		}
		must(t, book.Drop(name))
	}
	if devices, err := book.Devices(); err != nil || !slices.Equal(devices, []string{"mine"}) {
		t.Fatalf("%v %v", devices, err)
	}
}

func TestSharedWordOpensToTheSameKeyAndEndsAlone(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	parent := got(t)(book.Give("mine", key, time.Now()))
	gave, done, err := book.StartingAs("mine", "mine-f1", time.Now())
	must(t, err)
	if w, _ := book.Word("mine-f1"); w == nil || !w.Opens(key) || gave == parent.ID || gave != w.ID {
		t.Fatal("the copy is not as private as its parent, or has its parent's id")
	}
	done()
	if w, _ := book.Word("mine-f1"); w == nil {
		t.Fatal("the word of a copy went by itself: its data may be there")
	}
	must(t, book.End("mine-f1", gave))
	if w, _ := book.Word("mine"); w == nil {
		t.Fatal("the end of a copy ended its parent")
	}
	if _, _, err := book.StartingAs("open", "open-f1", time.Now()); err == nil {
		t.Fatal("a word came from a device that has none")
	}
}

func TestMarksOutliveTheWordAndGoWithTheRecord(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	book := private.Open(state)
	word := got(t)(book.Give("mine", key, time.Now()))
	if made, err := book.Made(word.ID); made || err != nil {
		t.Fatalf("a run nobody made: %v %v", made, err)
	}
	mark := private.Mark{Device: "mine", ID: word.ID}
	must(t, book.MarkRun("run-old", mark))
	must(t, book.MarkRun("run-kept", mark))
	must(t, book.MarkRun("run-old", private.Mark{Device: "yours", ID: "x"})) // the first mark stays
	if m, err := book.Run("run-old"); err != nil || m == nil || *m != mark {
		t.Fatalf("%v %v", m, err)
	}
	if made, err := book.Made(word.ID); !made || err != nil {
		t.Fatalf("%v %v", made, err)
	}
	must(t, book.End("mine", word.ID))
	if m, _ := book.Run("run-old"); m == nil {
		t.Fatal("the mark went with the word: the record would be open")
	}
	must(t, os.MkdirAll(filepath.Join(state, "runs", "run-kept"), 0o700))
	long := time.Now().Add(-2 * time.Hour)
	for _, run := range []string{"run-old", "run-kept"} {
		must(t, os.Chtimes(filepath.Join(state, "private", "runs", run), long, long))
	}
	must(t, book.MarkRun("run-new", mark)) // a launch marks its run before the record's folder is there
	for run, there := range map[string]bool{"run-old": false, "run-kept": true, "run-new": true} {
		if m, err := book.Run(run); (m != nil) != there || err != nil {
			t.Errorf("%s: %v %v", run, m, err)
		}
	}
	for _, run := range []string{"", "..", "a/b", ".x"} {
		if book.MarkRun(run, mark) == nil {
			t.Errorf("%q was marked", run)
		}
	}
	must(t, os.WriteFile(filepath.Join(state, "private", "runs", "run-torn"), []byte("{"), 0o600))
	if m, err := book.Run("run-torn"); err == nil {
		t.Errorf("a mark nobody can read: %v", m)
	}
}

func TestAStartAndTheEndOfAWordExcludeEachOther(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	may := func(what string, want error, use func(string) (func(), error), device string) func() {
		t.Helper()
		done, err := use(device)
		if !errors.Is(err, want) || (err == nil) != (want == nil) {
			t.Fatalf("%s: %v, want %v", what, err, want)
		}
		return done
	}
	one := may("a start", nil, book.Starting, "mine")
	two := may("a second start of the name, which is refused elsewhere, with better words", nil, book.Starting, "mine")
	may("the end of a word under two starts", private.ErrStarting, book.Ending, "mine")
	may("the end of another device's word", nil, book.Ending, "yours")()
	one()
	may("the end of a word under one start", private.ErrStarting, book.Ending, "mine")
	two()
	done := may("the end of a word with no start under way", nil, book.Ending, "mine")
	may("a start while the data is erased", private.ErrEnding, book.Starting, "mine")
	may("a second end", private.ErrEnding, book.Ending, "mine")
	if _, err := book.StartingUnder("mine", key, time.Now()); !errors.Is(err, private.ErrEnding) {
		t.Fatalf("a private start while the data is erased: %v", err)
	}
	if w, err := book.Word("mine"); w != nil || err != nil {
		t.Fatalf("a start that was refused left a word: %v %v", w, err)
	}
	done()
	may("a start after the end", nil, book.Starting, "mine")()
}

// The word a start gave goes with the last start of the device, and only when no run was made under it: a second start of the same line
// relies on the word while the first one ends.
func TestAWordNobodyUsedGoesWithTheLastStart(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct{ run, stays bool }{"no run": {}, "the second made a run": {run: true, stays: true}} {
		book := private.Open(t.TempDir())
		first, err := book.StartingUnder("mine", key, time.Now())
		must(t, err)
		second, err := book.StartingUnder("mine", key, time.Now())
		must(t, err)
		first()
		w, err := book.Word("mine")
		if err != nil || w == nil {
			t.Fatalf("%s: the first start took the word from under the second: %v %v", name, w, err)
		}
		if tc.run {
			must(t, book.MarkRun("run-1", private.Mark{Device: "mine", ID: w.ID}))
		}
		second()
		if w, err := book.Word("mine"); err != nil || (w != nil) != tc.stays {
			t.Errorf("%s: afterwards %v %v, want it there = %v", name, w, err, tc.stays)
		}
	}
	book := private.Open(t.TempDir())
	before := got(t)(book.Give("mine", key, time.Now()))
	done, err := book.StartingUnder("mine", "another-"+key, time.Now())
	must(t, err)
	done()
	if w, err := book.Word("mine"); err != nil || w == nil || w.ID != before.ID {
		t.Errorf("a start took a word away it did not give: %v %v", w, err)
	}
}

// A device that starts as an open one gets no word: it would come up open under it.
func TestNoWordForADeviceThatStartsOpen(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	got(t)(book.Give("mine", key, time.Now()))
	done, err := book.Starting("open")
	must(t, err)
	if _, err = book.StartingUnder("open", key, time.Now()); !errors.Is(err, private.ErrStarting) {
		t.Errorf("an open start under way: %v", err)
	}
	if _, _, err = book.StartingAs("mine", "open", time.Now()); !errors.Is(err, private.ErrStarting) {
		t.Errorf("a copy onto an open start under way: %v", err)
	}
	if w, unread := book.Word("open"); w != nil || unread != nil {
		t.Errorf("it has a word all the same: %v %v", w, unread)
	}
	done()
	done, err = book.StartingUnder("open", key, time.Now())
	must(t, err)
	done()
}

// The word a copy got goes once somebody says that nothing of the copy is saved, with the last start, and not for a device that had one.
func TestTheWordOfACopyThatIsNotThereGoes(t *testing.T) {
	t.Parallel()
	book := private.Open(t.TempDir())
	got(t)(book.Give("mine", key, time.Now()))
	gave, done, err := book.StartingAs("mine", "copy", time.Now())
	must(t, err)
	again, other, err := book.StartingAs("mine", "copy", time.Now())
	must(t, err)
	if again != "" {
		t.Error("a second copy says that it gave the word")
	}
	book.Loosen("copy", again) // nothing: it gave none
	other()
	book.Loosen("copy", gave)
	if w, _ := book.Word("copy"); w == nil {
		t.Error("the word went before the start ended")
	}
	done()
	if w, unread := book.Word("copy"); w != nil || unread != nil {
		t.Errorf("%v %v", w, unread)
	}
	kept := got(t)(book.Give("kept", key, time.Now()))
	book.Loosen("kept", kept.ID) // outside any start: nothing would ever take it back
	done, err = book.Starting("kept")
	must(t, err)
	done()
	if w, _ := book.Word("kept"); w == nil {
		t.Error("a word was let go outside its start")
	}
}

func TestRunOf(t *testing.T) {
	t.Parallel()
	device, at, ok := private.RunOf("agent-20261203T101112-000000001-my-phone")
	if !ok || device != "my-phone" || !at.Equal(time.Date(2026, 12, 3, 10, 11, 12, 0, time.UTC)) {
		t.Fatalf("%q %v %v", device, at, ok)
	}
	for _, name := range []string{"", "agent-20261203T101112-000000001", "agent-20261399T101112-1-mine", "adhoc-mine", "flow-1"} {
		if device, _, ok := private.RunOf(name); ok {
			t.Errorf("%q names %q", name, device)
		}
	}
}

func TestReadKeyNeverRepeatsWhatItRead(t *testing.T) {
	t.Parallel()
	for name, text := range map[string]string{"plain": key, "one line": key + "\n", "a line of another system": key + "\r\n"} {
		if got, err := private.ReadKey(strings.NewReader(text)); err != nil || got != key {
			t.Errorf("%s: %v", name, err)
		}
	}
	const marker = "do-not-print-me"
	for name, text := range map[string]string{
		"empty": "", "short": marker, "two lines": key + marker + "\n" + key, "a space": marker + " " + key, "not plain": marker + "\u00e9" + key,
		"long": strings.Repeat(marker, 40), "far too long": strings.Repeat(marker, 1000), "a zero byte": marker + "\x00" + key,
	} {
		got, err := private.ReadKey(strings.NewReader(text))
		if err == nil || got != "" || strings.Contains(err.Error(), marker) || !strings.Contains(err.Error(), private.MakeKey) {
			t.Errorf("%s: %q %v", name, got, err)
		}
	}
}
