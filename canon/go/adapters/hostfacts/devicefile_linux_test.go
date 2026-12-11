package hostfacts

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/adapters/guest"
	"frostline/domain/model"
)

// #2605: every reader of a run's launch.stdout (a file the device can write) reads it by readDeviceFile's rules. Each reader
// is asked about the same launch.stdout, made in each of the ways a device could plant it; only the plain file is read.

// launchReader reads run/launch.stdout of run, a direct child of state/runs, as one product reader does, and says whether it
// took the controller line ctl's and the WebGL line from it. limit is the reader's bound.
type launchReader struct {
	read  func(t *testing.T, state, run string, uid uint32) bool
	name  string
	limit int
}

func launchReaders() []launchReader {
	return []launchReader{
		{name: "readLaunchRecord", limit: maxRunRecordBytes, read: func(t *testing.T, state, run string, uid uint32) bool {
			b, err := readLaunchRecord(t.Context(), &ControlSession{Run: run, Endpoint: ControlEndpoint{Root: state, UID: uid}}, uid)
			return err == nil && strings.Contains(string(b), `"unit": "ios-linux-app-x"`)
		}},
		{name: "LaunchWebGL", limit: maxRunRecordBytes, read: func(_ *testing.T, state, run string, uid uint32) bool {
			on, _ := WebGLApps{State: state, UID: uid}.LaunchWebGL(run)
			return on
		}},
		{name: "Usage.stoppedFiles", limit: recordLimit, read: func(_ *testing.T, state, run string, uid uint32) bool {
			return (&Usage{State: state, UID: uid}).stoppedFiles(run) != nil
		}},
		{name: "logList.record", limit: recordLimit, read: logListReads},
	}
}

func logListReads(t *testing.T, state, run string, uid uint32) bool {
	root, err := openControlDirectory(t.Context(), model.NewHostPath(state))
	if err != nil {
		t.Fatal(err)
	}
	defer unix.Close(root) //nolint:errcheck // release
	l := logList{root: root, state: state, run: run, uid: uid}
	return l.record(t.Context(), NewLimitCache().run(run), filepath.Join(run, "run", "launch.stdout"), recordLimit, launcherController).ctl != ""
}

// launchText is a launcher's stdout every reader takes something from: the WebGL line, a unit and the controller ctl.
func launchText(ctl string) string {
	return "webgl: WKWebView WebGL on (x)\n" + `{"controller": "` + ctl + `", "unit": "ios-linux-app-x"}` + "\n"
}

func TestEveryLaunchStdoutReaderKeepsTheGuestFileRules(t *testing.T) {
	cases := []struct {
		plant func(t *testing.T, r launchReader, record, text string) (uid uint32) // 0: the test's own
		name  string
		read  bool
	}{
		{name: "a plain file", plant: func(t *testing.T, _ launchReader, record, text string) uint32 {
			writeFile(t, record, text)
			return 0
		}, read: true},
		{name: "a symlink in its place", plant: func(t *testing.T, _ launchReader, record, text string) uint32 {
			elsewhere := filepath.Join(t.TempDir(), "launch.stdout")
			writeFile(t, elsewhere, text)
			mustT(t, os.Symlink(elsewhere, record))
			return 0
		}, read: false},
		{name: "a symlink in place of its folder", plant: func(t *testing.T, _ launchReader, record, text string) uint32 {
			elsewhere := t.TempDir()
			writeFile(t, filepath.Join(elsewhere, "launch.stdout"), text)
			mustT(t, os.Remove(filepath.Dir(record)))
			mustT(t, os.Symlink(elsewhere, filepath.Dir(record)))
			return 0
		}, read: false},
		{name: "a hard link to a file elsewhere", plant: func(t *testing.T, _ launchReader, record, text string) uint32 {
			elsewhere := filepath.Join(t.TempDir(), "secret")
			writeFile(t, elsewhere, text)
			mustT(t, os.Link(elsewhere, record))
			return 0
		}, read: false},
		{name: "a FIFO", plant: func(t *testing.T, _ launchReader, record, _ string) uint32 {
			mustT(t, syscall.Mkfifo(record, 0o600))
			return 0
		}, read: false},
		{name: "a file over the reader's bound", plant: func(t *testing.T, r launchReader, record, text string) uint32 {
			writeFile(t, record, text+strings.Repeat("x", r.limit+1-len(text)))
			return 0
		}, read: false},
		{name: "a file of another user", plant: func(t *testing.T, _ launchReader, record, text string) uint32 {
			writeFile(t, record, text)
			return ownUID() + 1 // every folder and file here is the test's: the reader asks for someone else's
		}, read: false},
		{name: "a folder others can write", plant: func(t *testing.T, _ launchReader, record, text string) uint32 {
			writeFile(t, record, text)
			mustT(t, os.Chmod(filepath.Dir(record), 0o777)) //nolint:gosec // the case under test
			return 0
		}, read: false},
	}
	for _, r := range launchReaders() {
		for _, c := range cases {
			t.Run(r.name+"/"+c.name, func(t *testing.T) {
				state := t.TempDir()
				run := filepath.Join(state, "runs", "r1")
				ctl := filepath.Join(state, "controller-runs", "c1")
				writeFile(t, filepath.Join(ctl, "unit-cgroup.json"), `{"cgroup":{"files":{"cpu.stat":"usage_usec 1\n"}}}`)
				record := filepath.Join(run, "run", "launch.stdout")
				mustT(t, os.MkdirAll(filepath.Dir(record), 0o700))
				uid := c.plant(t, r, record, launchText(ctl))
				if uid == 0 {
					uid = ownUID()
				}
				got := make(chan bool, 1)
				go func() { got <- r.read(t, state, run, uid) }()
				select {
				case read := <-got:
					if read != c.read {
						t.Fatalf("%s read %s: %v, want %v", r.name, c.name, read, c.read)
					}
				case <-time.After(5 * time.Second):
					unblockFIFO(record)
					t.Fatalf("%s waited on %s", r.name, c.name)
				}
			})
		}
	}
}

// SEC-2630 N2: on a team box the core runs with umask 002, so run folders are 0775 with the core's own group. Every reader
// reads that; a group-writable folder of any other group, an others-writable one and a sticky world-writable one are refused.
func TestEveryLaunchStdoutReaderTakesTheTeamFolderModes(t *testing.T) {
	old := syscall.Umask(0o002)
	t.Cleanup(func() { syscall.Umask(old) })
	other := -1 // a supplementary group of the test's own, not its effective group
	if groups, err := os.Getgroups(); err == nil {
		for _, g := range groups {
			if g != os.Getegid() {
				other = g
				break
			}
		}
	}
	cases := []struct {
		name          string
		gid           int
		mode          os.FileMode
		read          bool
		supplementary bool
	}{
		{name: "0775, the core's own group", mode: 0o775, gid: os.Getegid(), read: true},
		{name: "0775, a supplementary group", mode: 0o775, gid: other, read: false, supplementary: true},
		{name: "0757", mode: 0o757, gid: -1, read: false},
		{name: "1777", mode: 0o777 | os.ModeSticky, gid: -1, read: false},
	}
	for _, r := range launchReaders() {
		for _, c := range cases {
			t.Run(r.name+"/"+c.name, func(t *testing.T) {
				if c.supplementary && other == -1 {
					t.Skip("the test's account has no supplementary group to give the folders")
				}
				state := t.TempDir()
				run := filepath.Join(state, "runs", "r1")
				ctl := filepath.Join(state, "controller-runs", "c1")
				writeFile(t, filepath.Join(ctl, "unit-cgroup.json"), `{"cgroup":{"files":{"cpu.stat":"usage_usec 1\n"}}}`)
				for _, d := range []string{filepath.Join(state, "runs"), run, filepath.Join(run, "run")} {
					mustT(t, os.MkdirAll(d, 0o700))
					if c.gid >= 0 {
						mustT(t, os.Chown(d, -1, c.gid))
					}
					mustT(t, os.Chmod(d, c.mode)) //nolint:gosec // the case under test
				}
				writeFile(t, filepath.Join(run, "run", "launch.stdout"), launchText(ctl))
				if got := r.read(t, state, run, ownUID()); got != c.read {
					t.Fatalf("%s read %s: %v, want %v", r.name, c.name, got, c.read)
				}
			})
		}
	}
}

// SEC-2630 L1: a run file that changed while it was read (a launcher still appending) is read again, three reads in all; any
// other refusal is final at the first read. readDeviceFile reads through readUnchanged; the tests above check its real reads.
func TestARunFileThatChangedWhileReadIsReadAgainTwiceAtMost(t *testing.T) {
	cases := []struct {
		fail  error // what the first `fails` reads answer
		name  string
		fails int
		reads int
		read  bool
	}{
		{name: "changed once", fail: guest.ErrChanged, fails: 1, reads: 2, read: true},
		{name: "changed twice", fail: guest.ErrChanged, fails: 2, reads: 3, read: true},
		{name: "changed on every read", fail: guest.ErrChanged, fails: 99, reads: 3, read: false},
		{name: "a second link", fail: guest.ErrLink, fails: 1, reads: 1, read: false},
		{name: "busy", fail: guest.ErrBusy, fails: 1, reads: 1, read: false},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			reads := 0
			_, err := readUnchanged(func() (guest.Snapshot, error) {
				reads++
				if reads <= c.fails {
					return guest.Snapshot{}, c.fail
				}
				return guest.Snapshot{}, nil
			})
			if (err == nil) != c.read || reads != c.reads {
				t.Fatalf("%s: read %v after %d reads (%v), want %v after %d", c.name, err == nil, reads, err, c.read, c.reads)
			}
			if !c.read && !errors.Is(err, c.fail) {
				t.Fatalf("%s: refused with %v, want %v", c.name, err, c.fail)
			}
		})
	}
}

func mustT(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

// unblockFIFO opens the FIFO at path for writing and closes it, so that a reader stuck in its open or read ends.
func unblockFIFO(path string) {
	if fd, err := unix.Open(path, unix.O_WRONLY|unix.O_NONBLOCK|unix.O_CLOEXEC, 0); err == nil {
		_ = unix.Close(fd)
	}
}
