//go:build linux

package agentdevice

import (
	"os/exec"
	"syscall"

	"golang.org/x/sys/unix"
)

// childAttributes ends the client with the adapter: the kernel sends it SIGTERM when the adapter's thread dies. Pdeathsig
// follows the thread that started the child (golang/go#27505), and Go ends a thread only when a goroutine locked to it
// returns, which the adapter never does; the watcher (group.go) ends the client's group whichever way the adapter dies.
func childAttributes(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{Pdeathsig: syscall.SIGTERM}
}

// dieWithParent asks the kernel for SIGTERM when the process that started a standalone adapter dies, so its config file
// goes with it.
func dieWithParent() { _ = unix.Prctl(unix.PR_SET_PDEATHSIG, uintptr(syscall.SIGTERM), 0, 0, 0) }
