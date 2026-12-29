package main

// #2605: the worker's readers of run files the app or the device can write (a launcher's launch.stdout, an app's app.stdout)
// read them by openRegular's rules, bounded; only the plain file is read.

import (
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

type guestFileReader struct {
	name  string
	file  string
	text  string
	limit int
	read  func(dir string) bool
	cuts  bool // reads the first limit bytes of a larger file (#2631) instead of refusing it
}

var guestFileReaders = []guestFileReader{
	{"launchUnits", "launch.stdout", `{"unit": "ios-linux-app-x"}` + "\nOBSERVER /x/y\n", launchStdoutMax, func(dir string) bool {
		return strings.Join(launchUnits(dir, "own"), ",") == "ios-linux-obs-y,own"
	}, false},
	{"readAppStdout", "app.stdout", "/out/launch/r/x\n", appStdoutCut, func(dir string) bool {
		b, err := readAppStdout(dir)
		return err == nil && strings.HasPrefix(string(b), "/out/launch/r/x\n") && len(b) <= appStdoutCut
	}, true},
}

func TestTheWorkersGuestFileReadersKeepTheRules(t *testing.T) {
	cases := []struct {
		name  string
		plant func(t *testing.T, r guestFileReader, path string)
		read  bool
	}{
		{"a plain file", func(t *testing.T, r guestFileReader, path string) {
			put2605(t, path, r.text)
		}, true},
		{"a symlink in its place", func(t *testing.T, r guestFileReader, path string) {
			elsewhere := filepath.Join(t.TempDir(), r.file)
			put2605(t, elsewhere, r.text)
			must2605(t, os.Symlink(elsewhere, path))
		}, false},
		{"a hard link to a file elsewhere", func(t *testing.T, r guestFileReader, path string) {
			elsewhere := filepath.Join(t.TempDir(), "secret")
			put2605(t, elsewhere, r.text)
			must2605(t, os.Link(elsewhere, path))
		}, false},
		{"a FIFO", func(t *testing.T, _ guestFileReader, path string) {
			must2605(t, syscall.Mkfifo(path, 0o600))
		}, false},
		{"a file over the reader's bound", func(t *testing.T, r guestFileReader, path string) {
			put2605(t, path, r.text+strings.Repeat("x", r.limit+1-len(r.text)))
		}, false}, // a reader that cuts reads its first part: want r.cuts (below)
		{"a file of another user", func(t *testing.T, r guestFileReader, path string) {
			put2605(t, path, r.text)
			old := guestUID
			t.Cleanup(func() { guestUID = old })
			guestUID = func() int { return os.Geteuid() + 1 } // every file here is the test's: the reader expects someone else's
		}, false},
	}
	for _, r := range guestFileReaders {
		for _, c := range cases {
			t.Run(r.name+"/"+c.name, func(t *testing.T) {
				dir := t.TempDir()
				path := filepath.Join(dir, r.file)
				c.plant(t, r, path)
				got := make(chan bool, 1)
				go func() { got <- r.read(dir) }()
				select {
				case read := <-got:
					want := c.read || r.cuts && c.name == "a file over the reader's bound"
					if read != want {
						t.Fatalf("%s read %s: %v, want %v", r.name, c.name, read, want)
					}
				case <-time.After(5 * time.Second):
					if fd, err := syscall.Open(path, syscall.O_WRONLY|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0); err == nil {
						_ = syscall.Close(fd) // let the stuck reader end
					}
					<-got
					t.Fatalf("%s waited on %s", r.name, c.name)
				}
			})
		}
	}
}

func put2605(t *testing.T, path, text string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

func must2605(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}
