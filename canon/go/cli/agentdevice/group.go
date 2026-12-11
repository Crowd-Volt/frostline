package agentdevice

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
)

// The client runs in a process group of its own, so the launch can end it together with anything it started:
// the adapter signals the group whenever the client exits or the launch ends, and a watcher process ends the group when the
// adapter itself dies in a way that runs none of its code, SIGKILL included. A grandchild that leaves the group (setsid,
// setpgid) is out of reach; that is the limit of this. The watcher signals the group by number: if the group has emptied
// and the number has gone to a new group of the same uid in the milliseconds before the signal (3 s for the SIGKILL), that
// group gets it. pid numbers run to pid_max (4,194,304 on these boxes), so this is accepted. If the adapter dies between
// starting the client and handing the watcher its group, only the client's parent-death signal ends it.

// reaperEnv makes a frostline process the watcher of one launch's client group (Reap). It names no group: the group id
// arrives on a pipe whose only write end the adapter holds.
const reaperEnv = "FROSTLINE_AGENTDEVICE_REAPER"

// groupGrace is how long the group has between SIGTERM and SIGKILL once the adapter is gone.
const groupGrace = 3 * time.Second

// childGroup puts the client in a new process group. When this adapter's group holds the terminal's foreground, the client's
// group takes it, so the client reads the terminal and gets Ctrl-C as it would without the adapter; the returned fd is that
// terminal, -1 when there is none to give back.
func childGroup(cmd *exec.Cmd) int {
	if cmd.SysProcAttr == nil {
		cmd.SysProcAttr = &syscall.SysProcAttr{}
	}
	cmd.SysProcAttr.Setpgid = true
	if cmd.Stdin != os.Stdin {
		return -1
	}
	tty := int(os.Stdin.Fd()) // #nosec G115 -- a descriptor number
	if pgrp, err := unix.IoctlGetInt(tty, unix.TIOCGPGRP); err != nil || pgrp != unix.Getpgrp() {
		return -1
	}
	cmd.SysProcAttr.Foreground, cmd.SysProcAttr.Ctty = true, 0 // fd 0 in the client
	return tty
}

// signalGroup sends sig to every process still in the client's group.
func signalGroup(pgid int, sig syscall.Signal) {
	if pgid > 1 {
		_ = syscall.Kill(-pgid, sig)
	}
}

// restoreForeground gives the terminal back to this adapter's group once the client is gone.
func restoreForeground(tty int) {
	if tty < 0 {
		return
	}
	signal.Ignore(syscall.SIGTTOU) // a background group may take the foreground only while it ignores SIGTTOU
	_ = unix.IoctlSetPointerInt(tty, unix.TIOCSPGRP, unix.Getpgrp())
}

// watcher is the adapter's end of the pipe to the watcher process: it names the group once, and closing it (or the adapter's
// death, which closes it too) tells the watcher to end the group.
type watcher struct{ pipe *os.File }

// startWatcher runs this program again as the client group's watcher (Reap). env is this process's environment, minus the
// launch's own variables.
func startWatcher(ctx context.Context, env []string) (*watcher, error) {
	exe, err := os.Executable()
	if err != nil {
		return nil, err
	}
	read, write, err := os.Pipe()
	if err != nil {
		return nil, err
	}
	defer func() { _ = read.Close() }()
	cmd := exec.CommandContext(context.WithoutCancel(ctx), exe, "agent-device") // #nosec G204 -- this program itself
	cmd.Env = append(withoutDaemonVars(env), reaperEnv+"=1")
	cmd.ExtraFiles = []*os.File{read}
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true} // a group of its own: no terminal signal reaches it
	if err := cmd.Start(); err != nil {
		_ = write.Close()
		return nil, err
	}
	_ = cmd.Process.Release() // it outlives this adapter by design
	return &watcher{pipe: write}, nil
}

func (w *watcher) watch(pgid int) error {
	_, err := fmt.Fprintf(w.pipe, "%d\n", pgid)
	return err
}

func (w *watcher) close() { _ = w.pipe.Close() }

// ReaperAsked reports whether this process was started as a launch's watcher.
func ReaperAsked(getenv func(string) string) bool { return getenv(reaperEnv) == "1" }

// Reap is the watcher: it reads the client's group id from fd 3, waits until the adapter's end of that pipe closes, then
// sends the group SIGTERM and, after groupGrace, SIGKILL. It ignores terminal and termination signals, so only the pipe's
// close ends its wait; a group that is already gone ends it at once.
func Reap() int {
	signal.Ignore(syscall.SIGINT, syscall.SIGTERM, syscall.SIGHUP, syscall.SIGQUIT, syscall.SIGTSTP, syscall.SIGTTIN, syscall.SIGTTOU)
	pipe := os.NewFile(3, "agent-device watcher")
	if pipe == nil {
		return 2
	}
	defer func() { _ = pipe.Close() }()
	if info, err := pipe.Stat(); err != nil || info.Mode()&os.ModeNamedPipe == 0 {
		return 2
	}
	line, err := bufio.NewReaderSize(io.LimitReader(pipe, 24), 24).ReadString('\n')
	pgid, perr := strconv.Atoi(strings.TrimSuffix(line, "\n"))
	if err != nil || perr != nil || pgid <= 1 || pgid == unix.Getpgrp() {
		return 0 // the adapter ended before its client started
	}
	_, _ = io.Copy(io.Discard, pipe) // returns when the adapter's end closes
	endGroup(pgid)
	return 0
}

// endGroup sends SIGTERM to the group and, if it still had members, SIGKILL after groupGrace. Process ids are handed out
// cyclically, so a group id that empties is not reused within the grace period.
func endGroup(pgid int) {
	if syscall.Kill(-pgid, syscall.SIGTERM) != nil {
		return // no process is left in the group
	}
	<-time.After(groupGrace)
	_ = syscall.Kill(-pgid, syscall.SIGKILL)
}
