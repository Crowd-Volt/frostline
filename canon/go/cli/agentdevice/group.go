package agentdevice

import (
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
)

// The client runs in the watcher's process group, so the launch can end it together with anything it started:
// the adapter signals the group whenever the client exits or the launch ends, and the watcher ends its group when the adapter
// itself dies in a way that runs none of its code, SIGKILL included. The watcher makes the group (it leads it) before the
// client is started into it, so the group is named before the client runs anything: an adapter that dies at any moment after
// the watcher started, even between starting the client and its next line, leaves nothing behind (12-11: a client's
// background process outlived an adapter killed in that gap). The watcher ignores the terminal's signals, so a group that
// holds the terminal's foreground behaves for the client as its own group would; the watcher's own end is the group's SIGKILL.
// While the watcher lives the group's number cannot go to another group. A grandchild that leaves the group (setsid, setpgid)
// is out of reach; that is the limit of this. A watcher that dies first (another process of the uid kills it) stays this
// adapter's unreaped zombie child (it is released, and nothing here waits for any child but the client), and a zombie is still
// a member of its group: the group's number stays reserved while the adapter lives, a client started after that still joins it,
// started() then finds the pipe broken and the adapter kills the group. Either way the adapter still signals that exact group
// on every exit path it runs.

// reaperEnv makes a frostline process the watcher of one launch's client group (Reap). It names no group: the group id
// arrives on a pipe whose only write end the adapter holds.
const reaperEnv = "FROSTLINE_AGENTDEVICE_REAPER"

// groupGrace is how long the group has between SIGTERM and SIGKILL once the adapter is gone.
const groupGrace = 3 * time.Second

// childGroup puts the client in process group pgid, the watcher's. When this adapter's group holds the terminal's foreground,
// that group takes it, so the client reads the terminal and gets Ctrl-C as it would without the adapter; the returned fd is
// that terminal, -1 when there is none to give back.
func childGroup(cmd *exec.Cmd, pgid int) int {
	if cmd.SysProcAttr == nil {
		cmd.SysProcAttr = &syscall.SysProcAttr{}
	}
	cmd.SysProcAttr.Setpgid, cmd.SysProcAttr.Pgid = true, pgid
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

// watcher is the adapter's end of the pipe to the watcher process, whose group (pgid, the watcher's pid) the client is started
// in. Closing the pipe (or the adapter's death, which closes it too) tells the watcher to end the group; the line the adapter
// writes once the client runs only shows that the watcher is still there.
type watcher struct {
	pipe *os.File
	pgid int
}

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
	pgid := cmd.Process.Pid   // Setpgid: the watcher leads a group of its own
	_ = cmd.Process.Release() // it outlives this adapter by design
	return &watcher{pipe: write, pgid: pgid}, nil
}

// started tells the watcher the client runs; an error means the watcher is gone.
func (w *watcher) started() error {
	_, err := fmt.Fprintf(w.pipe, "%d\n", w.pgid)
	return err
}

func (w *watcher) close() { _ = w.pipe.Close() }

// ReaperAsked reports whether this process was started as a launch's watcher.
func ReaperAsked(getenv func(string) string) bool { return getenv(reaperEnv) == "1" }

// Reap is the watcher: it leads the process group the client is started in, waits until the adapter's end of the pipe on fd 3
// closes, then sends its group SIGTERM and, after groupGrace, SIGKILL, which ends the watcher too. It ignores terminal and
// termination signals, so only the pipe's close ends its wait. It ends its group whether or not the adapter said the client
// started: the adapter may die between starting the client and saying so.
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
	pgid := unix.Getpgrp()
	if pgid != unix.Getpid() {
		return 2 // not the leader of a group of its own: not started by startWatcher
	}
	_, _ = io.Copy(io.Discard, pipe) // returns when the adapter's end closes
	endGroup(pgid)
	return 0
}

// endGroup sends SIGTERM to the watcher's group pgid (the watcher ignores it) and, after groupGrace, SIGKILL to the whole
// group, the watcher with it.
func endGroup(pgid int) {
	_ = syscall.Kill(-pgid, syscall.SIGTERM)
	<-time.After(groupGrace)
	_ = syscall.Kill(-pgid, syscall.SIGKILL)
}
