package guest

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// leaseHelperEnv names the file the re-executed test binary leases.
const leaseHelperEnv = "FROSTLINE_GUEST_LEASE_HELPER"

// TestLeaseHolderHelper is not a test. It runs only in a child process
// started by TestReadFileReturnsBusyWhileAWriteLeaseIsHeld and plays the
// guest: it takes a write lease, reports on fd 3 and holds the lease until
// its stdin closes.
func TestLeaseHolderHelper(_ *testing.T) {
	path := os.Getenv(leaseHelperEnv)
	if path == "" {
		return
	}
	ready := os.NewFile(3, "ready")
	report := func(line string) {
		_, _ = fmt.Fprintln(ready, line)
		_ = ready.Close()
	}
	fd, err := syscall.Open(path, syscall.O_RDWR|syscall.O_CLOEXEC, 0)
	if err != nil {
		report("open " + strconv.Itoa(int(errnoOf(err))))
		os.Exit(1)
	}
	if _, _, errno := syscall.Syscall(syscall.SYS_FCNTL, uintptr(fd), syscall.F_SETLEASE, syscall.F_WRLCK); errno != 0 {
		report("lease " + strconv.Itoa(int(errno)))
		os.Exit(1)
	}
	report("ready")
	// A broken lease raises SIGIO, which the Go runtime ignores without
	// signal.Notify, so the lease stays held until the parent lets go.
	_, _ = io.Copy(io.Discard, os.Stdin)
	os.Exit(0)
}

func errnoOf(err error) syscall.Errno {
	var errno syscall.Errno
	if errors.As(err, &errno) {
		return errno
	}
	return 0
}

// TestReadFileReturnsBusyWhileAWriteLeaseIsHeld guards review F1 on #1418:
// a guest-held write lease must not stall the host for
// /proc/sys/fs/lease-break-time. Without O_NONBLOCK the reopen blocks.
func TestReadFileReturnsBusyWhileAWriteLeaseIsHeld(t *testing.T) {
	active, _, dir := testDirectory(t)
	path := filepath.Join(active, "leased")
	if err := os.WriteFile(path, []byte("frame"), 0o600); err != nil {
		t.Fatal(err)
	}

	readyRead, readyWrite, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer readyRead.Close() //nolint:errcheck // test pipe

	helper := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestLeaseHolderHelper$", "-test.count=1") //nolint:gosec // re-exec of this test binary
	helper.Env = append(os.Environ(), leaseHelperEnv+"="+path)
	helper.ExtraFiles = []*os.File{readyWrite}
	hold, err := helper.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	if startErr := helper.Start(); startErr != nil {
		t.Fatal(startErr)
	}
	_ = readyWrite.Close()
	// Cleanup releases the lease, which also unblocks a stuck ReadFile.
	t.Cleanup(func() {
		_ = hold.Close()
		done := make(chan struct{})
		go func() { _ = helper.Wait(); close(done) }()
		select {
		case <-done:
		case <-time.After(5 * time.Second):
			_ = helper.Process.Kill()
			<-done
		}
	})

	line, err := bufio.NewReader(readyRead).ReadString('\n')
	if err != nil {
		t.Fatalf("lease helper exited before reporting: %v", err)
	}
	switch fields := strings.Fields(line); {
	case len(fields) == 1 && fields[0] == "ready":
	case len(fields) == 2 && fields[0] == "lease":
		code, _ := strconv.Atoi(fields[1])
		if errno := syscall.Errno(code); errno == syscall.EACCES || errno == syscall.EINVAL {
			t.Skipf("kernel refused F_SETLEASE(F_WRLCK): %v", errno)
		}
		t.Fatalf("lease helper: F_SETLEASE: %v", syscall.Errno(code))
	default:
		t.Fatalf("lease helper: %q", strings.TrimSpace(line))
	}

	type result struct {
		err     error
		elapsed time.Duration
	}
	got := make(chan result, 1)
	start := time.Now()
	go func() {
		_, readErr := dir.ReadFile(t.Context(), "leased", 64)
		got <- result{readErr, time.Since(start)}
	}()
	select {
	case r := <-got:
		t.Logf("ReadFile under a write lease: %v after %v", r.err, r.elapsed)
		if !errors.Is(r.err, ErrBusy) {
			t.Fatalf("ReadFile under a write lease: %v, want ErrBusy", r.err)
		}
		if r.elapsed >= 200*time.Millisecond {
			t.Fatalf("ReadFile under a write lease took %v, want under 200ms", r.elapsed)
		}
	case <-time.After(2 * time.Second):
		t.Fatalf("ReadFile blocked for over 2s on a guest write lease; the reopen must use O_NONBLOCK")
	}
}
