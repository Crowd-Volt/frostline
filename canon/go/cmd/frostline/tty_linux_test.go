package main

import (
	"fmt"
	"os"
	"os/exec"
	"syscall"
	"testing"
	"time"
	"unsafe"
)

const (
	ptmxGetNumber  = 0x80045430 // TIOCGPTN
	ptmxUnlockSlot = 0x40045431 // TIOCSPTLCK
)

func ioctl(f *os.File, req, arg uintptr) error {
	if _, _, errno := syscall.Syscall(syscall.SYS_IOCTL, f.Fd(), req, arg); errno != 0 {
		return errno
	}
	return nil
}

func echoOn(t *testing.T, f *os.File) bool {
	t.Helper()
	var state syscall.Termios
	if err := ioctl(f, syscall.TCGETS, uintptr(unsafe.Pointer(&state))); err != nil { //nolint:gosec // G103: the ioctl fills a Termios
		t.Fatal(err)
	}
	return state.Lflag&syscall.ECHO != 0
}

// The child of TestCtrlCAtTheTokenPromptRestoresEcho: it asks for a token on the terminal it was given as stdin.
func TestHiddenPromptChild(t *testing.T) {
	if os.Getenv("FL_HIDDEN_PROMPT_CHILD") != "1" {
		t.Skip("run by TestCtrlCAtTheTokenPromptRestoresEcho")
	}
	_, _ = readHidden(os.Stdin)
	os.Exit(0)
}

// Ctrl-C at the hidden prompt ends the process without running defers; the terminal must still be put back, or the user's
// shell is left typing blind.
func TestCtrlCAtTheTokenPromptRestoresEcho(t *testing.T) {
	master, err := os.OpenFile("/dev/ptmx", os.O_RDWR|syscall.O_NOCTTY, 0)
	if err != nil {
		t.Skipf("no pseudo-terminal here: %v", err)
	}
	defer func() { _ = master.Close() }()
	var unlock, number uint32
	if err = ioctl(master, ptmxUnlockSlot, uintptr(unsafe.Pointer(&unlock))); err != nil { //nolint:gosec // G103: the ioctl reads an int
		t.Skipf("cannot unlock the pseudo-terminal: %v", err)
	}
	if err = ioctl(master, ptmxGetNumber, uintptr(unsafe.Pointer(&number))); err != nil { //nolint:gosec // G103: the ioctl fills an int
		t.Skipf("cannot name the pseudo-terminal: %v", err)
	}
	slave, err := os.OpenFile(fmt.Sprintf("/dev/pts/%d", number), os.O_RDWR|syscall.O_NOCTTY, 0)
	if err != nil {
		t.Skipf("cannot open the pseudo-terminal: %v", err)
	}
	defer func() { _ = slave.Close() }()
	if !echoOn(t, slave) {
		t.Fatal("a fresh terminal has echo off")
	}
	cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestHiddenPromptChild$") //nolint:gosec // G204: this test binary
	cmd.Env = append(os.Environ(), "FL_HIDDEN_PROMPT_CHILD=1")
	cmd.Stdin = slave
	if err = cmd.Start(); err != nil {
		t.Fatal(err)
	}
	exited := make(chan error, 1)
	go func() { exited <- cmd.Wait() }()
	deadline := time.Now().Add(10 * time.Second)
	for echoOn(t, slave) { // the child has turned echo off, and so installed its handler
		select {
		case err = <-exited:
			t.Fatalf("the child ended before it asked: %v", err)
		default:
		}
		if time.Now().After(deadline) {
			_ = cmd.Process.Kill()
			t.Fatal("the child never asked for a token")
		}
		time.Sleep(5 * time.Millisecond)
	}
	if err = cmd.Process.Signal(os.Interrupt); err != nil {
		t.Fatal(err)
	}
	select {
	case err = <-exited:
		if err == nil {
			t.Fatal("the child finished normally after Ctrl-C")
		}
	case <-time.After(10 * time.Second):
		_ = cmd.Process.Kill()
		t.Fatal("the child ignored Ctrl-C")
	}
	if !echoOn(t, slave) {
		t.Fatal("echo is still off after Ctrl-C at the token prompt")
	}
}
