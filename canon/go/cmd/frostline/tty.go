package main

import (
	"bufio"
	"errors"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"unsafe"
)

// readHidden reads one line from a terminal with echo off, so a pasted token is not left on the screen.
func readHidden(in *os.File) (string, error) {
	fd := in.Fd()
	var state syscall.Termios
	if _, _, errno := syscall.Syscall(syscall.SYS_IOCTL, fd, getTermios, uintptr(unsafe.Pointer(&state))); errno != 0 { //nolint:gosec // G103: the ioctl fills a Termios
		return "", errno
	}
	quiet := state
	quiet.Lflag &^= syscall.ECHO
	restore := func() {
		_, _, _ = syscall.Syscall(syscall.SYS_IOCTL, fd, setTermios, uintptr(unsafe.Pointer(&state))) //nolint:gosec // G103: restores the saved Termios
	}
	// Ctrl-C ends the process without running defers: put the terminal back first, then let the signal do what it would
	// have done (the shell sees the usual 130).
	caught := make(chan os.Signal, 1)
	signal.Notify(caught, os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
	done := make(chan struct{})
	finished := make(chan struct{})
	go func() {
		defer close(finished)
		select {
		case sig := <-caught:
			restore()
			signal.Reset(os.Interrupt, syscall.SIGTERM, syscall.SIGHUP)
			if s, ok := sig.(syscall.Signal); ok {
				_ = syscall.Kill(os.Getpid(), s)
			}
		case <-done:
		}
	}()
	defer func() {
		close(done)
		<-finished
		signal.Stop(caught)
		restore()
	}()
	// Echo goes off only now, with the Ctrl-C handler already in place: a signal between the two used to end the process with
	// echo still off (TestCtrlCAtTheTokenPromptRestoresEcho flaked on loaded runners). A failure here restores the saved state.
	if _, _, errno := syscall.Syscall(syscall.SYS_IOCTL, fd, setTermios, uintptr(unsafe.Pointer(&quiet))); errno != 0 { //nolint:gosec // G103: the ioctl reads a Termios
		return "", errno
	}
	var line strings.Builder
	reader := bufio.NewReader(in)
	for line.Len() < maxTokenRead {
		c, err := reader.ReadByte()
		if err != nil || c == '\n' {
			return line.String(), nil //nolint:nilerr // the end of input ends the line
		}
		line.WriteByte(c)
	}
	return "", errors.New("the line is too long")
}
