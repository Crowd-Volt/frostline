package hostfacts

import (
	"bufio"
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/domain/model"
	"frostline/ports"
)

// flushDevice is a state folder with one device's prefix and its frames folder.
func flushDevice(t *testing.T) (state, prefix, frames string) {
	t.Helper()
	state = t.TempDir()
	prefix = filepath.Join(state, "dn-0000abcd", "p")
	frames = filepath.Join(prefix, "frames")
	if err := os.MkdirAll(frames, 0o700); err != nil {
		t.Fatal(err)
	}
	return state, prefix, frames
}

// answer plays the device's side (runtime/linux-uikit-mark/cfprefs_flush.h): one request read from the FIFO, then its file.
func answer(t *testing.T, frames, stem string) <-chan string {
	t.Helper()
	path := filepath.Join(frames, prefsFlushFIFO)
	if err := syscall.Mkfifo(path, 0o600); err != nil {
		t.Fatal(err)
	}
	fifo, err := os.OpenFile(path, os.O_RDWR, 0) //nolint:gosec // a test folder
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = fifo.Close() })
	asked := make(chan string, 1)
	go func() {
		line, err := bufio.NewReader(fifo).ReadString('\n')
		if err != nil {
			return
		}
		token := strings.TrimSuffix(line, "\n")
		if stem != "" {
			_ = os.WriteFile(filepath.Join(frames, stem+token), nil, 0o600)
		}
		asked <- token
	}()
	return asked
}

func TestFlushPreferencesAsksAndWaitsForTheAnswer(t *testing.T) {
	state, prefix, frames := flushDevice(t)
	asked := answer(t, frames, prefsFlushedStem)
	if err := FlushPreferences(context.Background(), state, uint32(os.Getuid()), model.NewGuestPath(prefix)); err != nil { //nolint:gosec // a uid
		t.Fatal(err)
	}
	token := <-asked
	if len(token) != 16 || strings.Trim(token, "0123456789abcdef") != "" {
		t.Fatalf("the request %q is not the 16 hex digits the device accepts", token)
	}
	if left, _ := os.ReadDir(frames); len(left) != 1 {
		t.Fatalf("the answer was not removed: %v", left)
	}
}

func TestFlushPreferencesWithoutAFlusherSaysSoAtOnce(t *testing.T) {
	state, prefix, _ := flushDevice(t)
	start := time.Now()
	err := FlushPreferences(context.Background(), state, uint32(os.Getuid()), model.NewGuestPath(prefix)) //nolint:gosec // a uid
	if !errors.Is(err, ErrNoPrefsFlusher) || time.Since(start) > time.Second {
		t.Fatalf("%v after %s", err, time.Since(start))
	}
}

func TestFlushPreferencesGivesUpOnASilentFlusher(t *testing.T) {
	state, prefix, frames := flushDevice(t)
	asked := answer(t, frames, "")
	ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
	defer cancel()
	err := FlushPreferences(ctx, state, uint32(os.Getuid()), model.NewGuestPath(prefix)) //nolint:gosec // a uid
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("a flusher that never answers: %v", err)
	}
	<-asked
}

func TestFlushPreferencesSaysAtOnceThatNothingWasWritten(t *testing.T) {
	state, prefix, frames := flushDevice(t)
	asked := answer(t, frames, prefsNotStem)
	start := time.Now()
	err := FlushPreferences(context.Background(), state, uint32(os.Getuid()), model.NewGuestPath(prefix)) //nolint:gosec // a uid
	if !errors.Is(err, ports.ErrPrefsNotWritten) || time.Since(start) > time.Second {
		t.Fatalf("%v after %s", err, time.Since(start))
	}
	<-asked
	if left, _ := os.ReadDir(frames); len(left) != 1 {
		t.Fatalf("the answer was not removed: %v", left)
	}
}

func TestFlushPreferencesStaysBelowTheState(t *testing.T) {
	state, _, _ := flushDevice(t)
	other, _, frames := flushDevice(t)
	answer(t, frames, prefsFlushedStem)
	link := filepath.Join(state, "dn-link")
	if err := os.Symlink(filepath.Join(other, "dn-0000abcd"), link); err != nil {
		t.Fatal(err)
	}
	for _, prefix := range []string{filepath.Join(other, "dn-0000abcd", "p"), filepath.Join(link, "p")} {
		err := FlushPreferences(context.Background(), state, uint32(os.Getuid()), model.NewGuestPath(prefix)) //nolint:gosec // a uid
		if err == nil || errors.Is(err, ErrNoPrefsFlusher) {
			t.Fatalf("prefix %s: %v", prefix, err)
		}
	}
}
