package main

// A unit's first process that hides itself: when.

import (
	"fmt"
	"os"
	"syscall"
	"time"
)

const notifyEnv = "NOTIFY_SOCKET"

// takenLimit is how long systemd may take to read what the unit's first process says; over it the process goes on, hidden.
const takenLimit = 5 * time.Second

// firstOfUnit says that this process is a device unit's first (`launch supervise` of a Type=notify unit): it hides itself once systemd
// has taken it (launchMain), not at its start.
func firstOfUnit() bool {
	return len(os.Args) > 2 && os.Args[1] == "launch" && os.Args[2] == "supervise" && os.Getenv(notifyEnv) != ""
}

// hide shuts the rest of the account out of this process's /proc entry and memory. An exec undoes it.
func hide() {
	if _, _, errno := syscall.RawSyscall6(syscall.SYS_PRCTL, syscall.PR_SET_DUMPABLE, 0, 0, 0, 0, 0); errno != 0 {
		logf("disable resident dumpability: %v", errno)
		os.Exit(1)
	}
}

// taken tells systemd that the unit has started and waits until it has read that. On a box whose /proc hides such a process
// (hidepid=invisible, a team box) a user manager that looks for its main process after hide() finds none: it takes the unit for dead
// and kills it, and the device does not start (MEASURED 2027-01-02: 2 of 942 starts on two such boxes, and 225 of 1,800 under a
// manager that was held up on purpose; frostline_launch.taken is the same in Python).
// The manager closes the barrier's pipe when it has handled all that came before it (sd_notify_barrier).
func taken() error {
	to := &syscall.SockaddrUnix{Name: os.Getenv(notifyEnv)}
	if err := os.Unsetenv(notifyEnv); err != nil { // nobody below speaks for the unit
		return err
	}
	fd, err := syscall.Socket(syscall.AF_UNIX, syscall.SOCK_DGRAM|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return err
	}
	defer func() { _ = syscall.Close(fd) }()
	if err := again(func() error { return syscall.Sendmsg(fd, []byte("READY=1"), nil, to, 0) }); err != nil {
		return err
	}
	read, write, err := os.Pipe()
	if err != nil {
		return err
	}
	defer func() { _ = read.Close() }()
	err = again(func() error {
		return syscall.Sendmsg(fd, []byte("BARRIER=1"), syscall.UnixRights(int(write.Fd())), to, 0)
	})
	_ = write.Close()
	if err != nil {
		return err
	}
	if err := read.SetReadDeadline(time.Now().Add(takenLimit)); err != nil {
		return err
	}
	_, _ = read.Read(make([]byte, 1)) // its end, or the limit
	return nil
}

// startHidden is the start of a device unit's first process.
func startHidden() {
	if err := taken(); err != nil {
		fmt.Fprintf(os.Stderr, "frostline-launch: systemd could not be told that the unit has started: %v\n", err)
		os.Exit(2)
	}
	hide()
}
