package local

import (
	"errors"
	"os"
	"path/filepath"
	"strconv"
	"syscall"
	"testing"
)

// growingPeer is a fake /proc/PID whose peer starts a thread while each of its first n-1 threads is being read: the status
// of such a thread is a pipe, and the next thread is in the list before the reader gets a byte of it. The thread started
// last has the flag lastNNP.
func growingPeer(t *testing.T, n int, lastNNP string) string {
	t.Helper()
	proc := t.TempDir()
	status := func(tid int) string { return filepath.Join(proc, "task", strconv.Itoa(tid), "status") }
	add := func(tid int) error {
		if err := os.MkdirAll(filepath.Dir(status(tid)), 0o700); err != nil {
			return err
		}
		if tid == n {
			return os.WriteFile(status(tid), []byte("NoNewPrivs:\t"+lastNNP+"\n"), 0o600)
		}
		return syscall.Mkfifo(status(tid), 0o600)
	}
	if err := add(1); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	stop := make(chan struct{})
	go func() {
		done <- func() error {
			for tid := 1; tid < n; tid++ {
				w, err := os.OpenFile(status(tid), os.O_WRONLY, 0) // returns once the reader has opened it
				if err != nil {
					return err
				}
				select {
				case <-stop:
					return w.Close()
				default:
				}
				if err := replaceAndGrow(status(tid), func() error { return add(tid + 1) }); err != nil {
					return errors.Join(err, w.Close())
				}
				_, werr := w.WriteString("NoNewPrivs:\t0\n")
				if err := errors.Join(werr, w.Close()); err != nil {
					return err
				}
			}
			return nil
		}()
	}()
	t.Cleanup(func() {
		close(stop)
		// A check that gave up early left the writer waiting for a reader: be that reader.
		var readers []*os.File
		for tid := 1; tid < n; tid++ {
			if info, err := os.Lstat(status(tid)); err == nil && info.Mode()&os.ModeNamedPipe != 0 {
				if r, err := os.OpenFile(status(tid), os.O_RDONLY|syscall.O_NONBLOCK, 0); err == nil {
					readers = append(readers, r)
				}
			}
		}
		defer func() {
			for _, r := range readers {
				_ = r.Close()
			}
		}()
		if err := <-done; err != nil {
			t.Error(err)
		}
	})
	return proc
}

// replaceAndGrow puts a plain file where the thread's pipe was (a later read of the thread, if any, gets it) and then lists
// the next thread.
func replaceAndGrow(path string, grow func() error) error {
	plain := path + ".plain"
	if err := os.WriteFile(plain, []byte("NoNewPrivs:\t0\n"), 0o600); err != nil {
		return err
	}
	if err := os.Rename(plain, path); err != nil {
		return err
	}
	return grow()
}

// A busy peer that starts a few threads while it is checked is read until its list names no unread thread; before, three
// passes that each saw one more thread refused a native peer, and the broker closed the call without a word.
func TestAPeerThatStartsThreadsWhileItIsCheckedIsAdmitted(t *testing.T) {
	if nnp, err := anyThreadNoNewPrivs(growingPeer(t, 5, "0")); nnp || err != nil {
		t.Fatalf("a native peer was refused: %v %v", nnp, err)
	}
}

// A thread started during the check is checked too.
func TestAThreadStartedDuringTheCheckIsChecked(t *testing.T) {
	if nnp, err := anyThreadNoNewPrivs(growingPeer(t, 5, "1")); !nnp || err != nil {
		t.Fatalf("a sandboxed late thread was missed: %v %v", nnp, err)
	}
}

// A peer that has a new thread at every pass is refused.
func TestAPeerWhoseThreadsNeverSettleIsRefused(t *testing.T) {
	if nnp, err := anyThreadNoNewPrivs(growingPeer(t, maxThreadPasses+2, "0")); !nnp || err == nil {
		t.Fatalf("a peer that never settled was admitted: %v %v", nnp, err)
	}
}
