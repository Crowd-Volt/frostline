package hostfacts

import (
	"bytes"
	"encoding/binary"
	"errors"
	"os"
	"path/filepath"
	"testing"

	"frostline/domain/model"
	"frostline/domain/netcalls"
)

// The fakes go into the device's folder whole, replace what was there, and never through a link that code in the device left at the name.
func TestTheFakesFileIsReplacedAndNeverWrittenThrough(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	if raw, err := netFile(t.Context(), dir, netBookFile, netBookMax); raw != nil || err != nil {
		t.Fatalf("%q %v", raw, err)
	}
	large := bytes.Repeat([]byte("a"), 300<<10) // past what one observer command may hold
	for _, book := range [][]byte{[]byte("one"), large, []byte("two")} {
		if err := setNetBook(t.Context(), dir, book); err != nil {
			t.Fatal(err)
		}
		raw, err := netFile(t.Context(), dir, netBookFile, netBookMax)
		if err != nil || !bytes.Equal(raw, book) {
			t.Fatalf("%d bytes %v, want %d", len(raw), err, len(book))
		}
	}
	host := filepath.Join(t.TempDir(), "host")
	if err := os.WriteFile(host, []byte("host"), 0o600); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(frames, netBookFile)
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(host, path); err != nil {
		t.Fatal(err)
	}
	if raw, err := netFile(t.Context(), dir, netBookFile, netBookMax); err == nil {
		t.Fatalf("read %q through a link", raw)
	}
	if err := setNetBook(t.Context(), dir, []byte("three")); err != nil {
		t.Fatal(err)
	}
	if kept, _ := os.ReadFile(host); string(kept) != "host" { //nolint:gosec // a test folder
		t.Fatalf("the host's file is %q", kept)
	}
}

func TestHitsAreReadByNumber(t *testing.T) {
	t.Parallel()
	dir, frames := sceneFrames(t)
	if hits, err := netHits(t.Context(), dir); err != nil || len(hits) != netcalls.FakesMax+1 {
		t.Fatalf("%d %v", len(hits), err)
	}
	raw := make([]byte, 14) // cut in the middle of a number
	binary.LittleEndian.PutUint32(raw[8:], 7)
	if err := os.WriteFile(filepath.Join(frames, netHitsFile), raw, 0o600); err != nil {
		t.Fatal(err)
	}
	if hits, err := netHits(t.Context(), dir); err != nil || hits[2] != 7 || hits[1] != 0 {
		t.Fatalf("%v %v", hits[:4], err)
	}
}

func TestWaitingFakesAreOneFilePerDevice(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	if err := os.Mkdir(filepath.Join(state, "frostline-agent"), 0o700); err != nil {
		t.Fatal(err)
	}
	rows := NetWaitingRows{State: state, UID: uint32(os.Getuid())} //nolint:gosec // a test's own uid
	if raw, err := rows.Read(t.Context(), "a"); raw != nil || err != nil {
		t.Fatalf("%q %v", raw, err)
	}
	if err := rows.Write(t.Context(), "a", nil); err != nil {
		t.Fatal(err)
	}
	for device, book := range map[string]string{"": "own", "a": "of a"} {
		if err := rows.Write(t.Context(), model.DeviceID(device), []byte(book)); err != nil {
			t.Fatal(err)
		}
	}
	// the name frostline_core.py _net_fakes_waiting reads
	path := filepath.Join(state, "frostline-agent", "net-fakes", "default.json")
	if info, err := os.Stat(path); err != nil || info.Mode().Perm() != 0o600 {
		t.Fatalf("%v %v", info, err)
	}
	if raw, err := rows.Read(t.Context(), "a"); string(raw) != "of a" || err != nil {
		t.Fatalf("%q %v", raw, err)
	}
	if err := rows.Write(t.Context(), "a", nil); err != nil {
		t.Fatal(err)
	}
	if raw, err := rows.Read(t.Context(), "a"); raw != nil || err != nil {
		t.Fatalf("%q %v", raw, err)
	}
	if err := rows.Write(t.Context(), "../a", []byte("x")); err == nil {
		t.Fatal("a name that leaves the folder")
	}
}

// What waits is given to the next app that starts, so it is read only as the lone file that this account wrote.
func TestWaitingFakesOfSomebodyElseAreNotRead(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	folder := filepath.Join(state, "frostline-agent", "net-fakes")
	if err := os.MkdirAll(folder, 0o700); err != nil {
		t.Fatal(err)
	}
	other, shared := filepath.Join(state, "other"), filepath.Join(state, "shared")
	if err := errors.Join(os.WriteFile(other, []byte("other"), 0o600), os.WriteFile(shared, []byte("shared"), 0o600)); err != nil {
		t.Fatal(err)
	}
	if err := errors.Join(os.Symlink(other, filepath.Join(folder, "linked.json")), os.Link(shared, filepath.Join(folder, "twice.json")),
		os.WriteFile(filepath.Join(folder, "open.json"), []byte("open"), 0o600), os.Chmod(filepath.Join(folder, "open.json"), 0o666)); err != nil { //nolint:gosec // the very thing that is refused
		t.Fatal(err)
	}
	rows := NetWaitingRows{State: state, UID: uint32(os.Getuid())} //nolint:gosec // a test's own uid
	for _, device := range []model.DeviceID{"linked", "twice", "open"} {
		if raw, err := rows.Read(t.Context(), device); raw != nil || err == nil {
			t.Errorf("%s: read %q", device, raw)
		}
	}
	if err := rows.Write(t.Context(), "linked", []byte("own")); err != nil {
		t.Fatal(err)
	}
	if kept, _ := os.ReadFile(other); string(kept) != "other" { //nolint:gosec // a test folder
		t.Fatalf("written through a link: %q", kept)
	}
}
