package serve

import (
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"frostline/api/https"
)

func journalDir(t *testing.T) string {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "serve")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	return dir
}

func openJournal(t *testing.T, dir string, now func() time.Time) *Journal {
	t.Helper()
	j, err := OpenJournal(dir, slog.New(slog.NewTextHandler(io.Discard, nil)), now)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = j.Close() })
	return j
}

func digestOf(b byte) https.Digest { return https.Digest{b} }

func TestJournalKeepsWhatWasBegunAndNotEnded(t *testing.T) {
	dir := journalDir(t)
	j := openJournal(t, dir, nil)
	a, b := https.Grant{Name: "agent", Key: 1}, https.Grant{Name: "admin", Key: 0xfeedface12345678}
	j.Begin(a, digestOf(1), 100)
	j.Begin(b, digestOf(2), 200)
	j.Begin(a, digestOf(3), 300)
	j.End(a, digestOf(1))
	j.End(a, digestOf(9)) // never begun: nothing to write
	if err := j.Close(); err != nil {
		t.Fatal(err)
	}
	got := openJournal(t, dir, nil).Pending()
	if len(got) != 2 || got[0].Name != "admin" || got[0].Key != 0xfeedface12345678 || got[0].Total != 200 || got[0].Sha != digestOf(2) ||
		got[1].Name != "agent" || got[1].Sha != digestOf(3) || got[1].Total != 300 {
		t.Fatalf("pending %+v", got)
	}
	info, err := os.Stat(filepath.Join(dir, journalFile))
	if err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("journal file %v %v", info, err)
	}
}

func TestJournalForgetsAnHourOldEntryAndATornLine(t *testing.T) {
	dir := journalDir(t)
	clock := time.Date(2026, 11, 26, 12, 0, 0, 0, time.UTC)
	j := openJournal(t, dir, func() time.Time { return clock })
	j.Begin(https.Grant{Name: "old", Key: 1}, digestOf(1), 10)
	clock = clock.Add(59 * time.Minute)
	j.Begin(https.Grant{Name: "new", Key: 2}, digestOf(2), 20)
	_ = j.Close()
	f, err := os.OpenFile(filepath.Join(dir, journalFile), os.O_APPEND|os.O_WRONLY, 0) //nolint:gosec // a test file
	if err != nil {
		t.Fatal(err)
	}
	_, _ = f.WriteString("{\"op\":\"b\",\"token\":\"torn") // a crash in the middle of a line
	_ = f.Close()
	clock = clock.Add(2 * time.Minute) // "old" is now 61 minutes old, "new" is 2
	got := openJournal(t, dir, func() time.Time { return clock }).Pending()
	if len(got) != 1 || got[0].Name != "new" {
		t.Fatalf("pending %+v", got)
	}
}

func TestJournalCompactsAndStaysBounded(t *testing.T) {
	dir := journalDir(t)
	j := openJournal(t, dir, nil)
	g := https.Grant{Name: "t", Key: 1}
	for i := range 20000 { // each begin and end is ~200 bytes: several times journalCompact
		d := https.Digest{byte(i), byte(i >> 8), 1}
		j.Begin(g, d, 5)
		j.End(g, d)
	}
	j.Begin(g, digestOf(7), 5)
	info, err := os.Stat(filepath.Join(dir, journalFile))
	if err != nil || info.Size() > journalCompact {
		t.Fatalf("size %v %v", info, err)
	}
	_ = j.Close()
	if got := openJournal(t, dir, nil).Pending(); len(got) != 1 || got[0].Sha != digestOf(7) {
		t.Fatalf("pending %+v", got)
	}
}

func TestJournalCapsLiveEntries(t *testing.T) {
	j := openJournal(t, journalDir(t), nil)
	g := https.Grant{Name: "t", Key: 1}
	for i := range journalCap + 50 {
		j.Begin(g, https.Digest{byte(i), byte(i >> 8)}, 5)
	}
	_ = j.Close()
	if n := len(j.live); n != journalCap {
		t.Fatalf("%d live entries", n)
	}
}

func TestJournalRefusesALooseDirectoryAndASymlink(t *testing.T) {
	dir := journalDir(t)
	if err := os.Chmod(dir, 0o755); err != nil { //nolint:gosec // the test makes the directory loose
		t.Fatal(err)
	}
	if _, err := OpenJournal(dir, slog.New(slog.NewTextHandler(io.Discard, nil)), nil); err == nil {
		t.Fatal("a world-readable directory was accepted")
	}
	dir = journalDir(t)
	other := filepath.Join(t.TempDir(), "elsewhere")
	if err := os.WriteFile(other, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(other, filepath.Join(dir, journalFile)); err != nil {
		t.Fatal(err)
	}
	if _, err := OpenJournal(dir, slog.New(slog.NewTextHandler(io.Discard, nil)), nil); err == nil {
		t.Fatal("a symlink in place of the journal was accepted")
	}
}

func TestJournalHoldsNoSecretNorArguments(t *testing.T) {
	dir := journalDir(t)
	j := openJournal(t, dir, nil)
	j.Begin(https.Grant{Name: "laptop", Key: 3}, digestOf(4), 9)
	raw, err := os.ReadFile(filepath.Join(dir, journalFile)) //nolint:gosec // a test file
	if err != nil || !strings.Contains(string(raw), `"token":"laptop"`) || strings.Contains(string(raw), "flt_") {
		t.Fatalf("%q %v", raw, err)
	}
}
