package lastwords_test

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/internal/lastwords"
)

// home is a state folder with the core's own folder in it, and the path of the file.
func home(t *testing.T) (state, file string) {
	t.Helper()
	state = t.TempDir()
	if err := os.Mkdir(filepath.Join(state, "control-socket"), 0o700); err != nil {
		t.Fatal(err)
	}
	return state, filepath.Join(state, "control-socket", "core-ended.json")
}

func keep(t *testing.T, state, start, words string) {
	t.Helper()
	if err := lastwords.Keep(state, start, errors.New(words)); err != nil {
		t.Fatal(err)
	}
}

// The words are those of the start that is asked for, and of no other.
func TestWordsBelongToOneStart(t *testing.T) {
	state, file := home(t)
	if got := lastwords.Of(state, "one"); got != "" {
		t.Errorf("words before any: %q", got)
	}
	keep(t, state, "one", "the disk is full")
	if got := lastwords.Of(state, "one"); got != "the disk is full" {
		t.Errorf("its own words: %q", got)
	}
	for _, other := range []string{"two", ""} {
		if got := lastwords.Of(state, other); got != "" {
			t.Errorf("start %q got the words of another: %q", other, got)
		}
	}
	keep(t, state, "two", "no store")
	if one, two := lastwords.Of(state, "one"), lastwords.Of(state, "two"); one != "" || two != "no store" {
		t.Errorf("after the second: %q, %q", one, two)
	}
	info, err := os.Stat(file)
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Errorf("the file: %v %v", info, err)
	}
	if left, err := os.ReadDir(filepath.Dir(file)); err != nil || len(left) != 1 {
		t.Errorf("beside it: %v %v", left, err)
	}
	// Words that name no start are not the words of a start whose name is not known.
	if err := os.WriteFile(file, []byte(`{"words":"no store"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := lastwords.Of(state, ""); got != "" {
		t.Errorf("words of no start: %q", got)
	}
}

// A command that waits asks what a start said since it began, whichever start that was.
func TestWordsSinceAMoment(t *testing.T) {
	state, file := home(t)
	if got := lastwords.Since(state, time.Time{}); got != "" {
		t.Errorf("words before any: %q", got)
	}
	keep(t, state, "one", "the disk is full")
	written := time.Date(2026, 1, 2, 3, 4, 5, 0, time.UTC)
	if err := os.Chtimes(file, written, written); err != nil {
		t.Fatal(err)
	}
	for since, want := range map[time.Time]string{written.Add(-time.Second): "the disk is full", written: "", written.Add(time.Second): ""} {
		if got := lastwords.Since(state, since); got != want {
			t.Errorf("since %v: %q, want %q", since, got, want)
		}
	}
}

// Without a start, a state folder or an error there is nothing to keep, and what is there stays.
func TestNothingToKeep(t *testing.T) {
	state, _ := home(t)
	keep(t, state, "one", "the disk is full")
	t.Chdir(state) // "" as a state folder would be this one
	for name, err := range map[string]error{
		"no start": lastwords.Keep(state, "", errors.New("x")), "no folder": lastwords.Keep("", "one", errors.New("x")), "no error": lastwords.Keep(state, "one", nil),
	} {
		if err != nil {
			t.Errorf("%s: %v", name, err)
		}
	}
	if got := lastwords.Of(state, "one"); got != "the disk is full" {
		t.Errorf("the words: %q", got)
	}
	if err := lastwords.Keep(filepath.Join(state, "gone"), "one", errors.New("x")); err == nil {
		t.Error("a folder that is not there took the words")
	}
	// A folder stands where the file goes: the words are not kept, and nothing is left beside it.
	state, file := home(t)
	if err := os.Mkdir(file, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := lastwords.Keep(state, "one", errors.New("x")); err == nil {
		t.Error("a folder took the words")
	}
	if left, err := os.ReadDir(filepath.Dir(file)); err != nil || len(left) != 1 {
		t.Errorf("beside the folder: %v %v", left, err)
	}
}

// A core says its reason in its log and keeps it for the start its environment names; what it cannot keep it says as well.
func TestLeave(t *testing.T) {
	state, _ := home(t)
	t.Setenv("INVOCATION_ID", "one")
	t.Setenv("FROSTLINE_STATE", state)
	var log strings.Builder
	lastwords.Leave(&log, errors.New("the disk is full"))
	if got := lastwords.Of(state, "one"); got != "the disk is full" || log.String() != "frostline-core: the disk is full\n" {
		t.Errorf("kept %q, said %q", got, &log)
	}
	t.Setenv("FROSTLINE_STATE", filepath.Join(state, "gone"))
	log.Reset()
	lastwords.Leave(&log, errors.New("no store"))
	if lines := strings.Split(log.String(), "\n"); len(lines) != 3 || lines[0] != "frostline-core: no store" || !strings.HasPrefix(lines[1], "frostline-core: last words: ") {
		t.Errorf("said %q", &log)
	}
}

// The words are printed on one line of a terminal, whoever wrote the file.
func TestWordsAreOneLine(t *testing.T) {
	state, file := home(t)
	keep(t, state, "one", "\nfirst\nsecond \x1b[2Jthird\r\u202e")
	if got := lastwords.Of(state, "one"); got != "first; second  [2Jthird" {
		t.Errorf("%q", got)
	}
	keep(t, state, "one", strings.Repeat("é", 5000))
	if got := []rune(lastwords.Of(state, "one")); len(got) != 1202 || string(got[1200:]) != " …" {
		t.Errorf("%d runes", len(got))
	}
	if err := os.WriteFile(file, []byte(`{"start":"one","words":"a\u001b[2Jb"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := lastwords.Of(state, "one"); got != "a [2Jb" {
		t.Errorf("%q", got)
	}
}

// Whatever else lies at the path gives no words, and nobody waits for it.
func TestOnlyItsOwnFile(t *testing.T) {
	for name, make := range map[string]func(file string) error{
		"a link": func(file string) error {
			other := file + ".other"
			if err := os.WriteFile(other, []byte(`{"start":"one","words":"x"}`), 0o600); err != nil {
				return err
			}
			return os.Symlink(other, file)
		},
		"a pipe": func(file string) error { return syscall.Mkfifo(file, 0o600) },
		"a pipe somebody holds": func(file string) error {
			if err := syscall.Mkfifo(file, 0o600); err != nil {
				return err
			}
			held, err := os.OpenFile(file, os.O_RDWR, 0) //nolint:gosec // the test's own pipe
			t.Cleanup(func() { _ = held.Close() })
			return err
		},
		"a folder":    func(file string) error { return os.Mkdir(file, 0o700) },
		"half a file": func(file string) error { return os.WriteFile(file, []byte(`{"start":"one","wor`), 0o600) },
		"a large file": func(file string) error {
			return os.WriteFile(file, []byte(`{"start":"one","words":"`+strings.Repeat("x", 1<<20)+`"}`), 0o600)
		},
	} {
		t.Run(name, func(t *testing.T) {
			state, file := home(t)
			if err := make(file); err != nil {
				t.Fatal(err)
			}
			if got := lastwords.Of(state, "one") + lastwords.Since(state, time.Time{}); got != "" {
				t.Errorf("%q", got)
			}
		})
	}
}
