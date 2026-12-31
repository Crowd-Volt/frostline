package main

// host-wait and tree-wait: frostline_tree.py execs this in place (same PID) for the wait of a device's supervisor (`host`) and of
// its tree (`tree`). Both keep their child and end as it does. Somebody at the door is let in by the same Python as before,
// started for that one request: which caller is the account's core is decided there, and nothing is decided here.

import (
	"encoding/json"
	"fmt"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"
	"unsafe"
)

const (
	waitForever  = 1 << 30         // ms; the wait begins again then
	stopWorkerIn = 5 * time.Second // frostline_tree.py tree: what its worker has after a SIGTERM
	admitIn      = 10 * time.Second
	requestLimit = 128 << 10          // frostline_tree.LIMIT
	treePython   = "/usr/bin/python3" // as the service starts the tree itself
	treeRefused  = 125                // frostline_tree.py main: whatever ends the wait but the child
)

var interrupted = -1 // readable once a SIGINT has come (defaultStops, from init on)

// defaultStops gives the stop signals back their default action, which Go replaces by its own and Python has: this process ends
// at once. SIGINT ends it as Python's KeyboardInterrupt does, after what is left to do: a readable descriptor says it came.
func defaultStops() int {
	defaultActions()
	pipe := [2]int{-1, -1}
	_ = syscall.Pipe2(pipe[:], syscall.O_CLOEXEC)
	came := make(chan os.Signal, 1)
	signal.Notify(came, syscall.SIGINT)
	if woken == syscall.SIGINT {
		came <- woken
	}
	go func() {
		<-came
		_ = syscall.Close(pipe[1])
	}()
	return pipe[0] //nolint:gosec // G602: pipe is a [2]int
}

func defaultActions() {
	var action [4]uint64
	for _, sig := range []syscall.Signal{syscall.SIGTERM, syscall.SIGHUP, syscall.SIGQUIT, syscall.SIGUSR1, syscall.SIGUSR2} {
		_, _, _ = syscall.RawSyscall6(syscall.SYS_RT_SIGACTION, uintptr(sig), uintptr(unsafe.Pointer(&action)), 0, 8, 0, 0)
	}
}

// quietMs is how long one of these two waits before it goes to rest, which it does once: as long as ever when there is no rest.
func quietMs() int {
	if canRest {
		return int(restAfter / time.Millisecond)
	}
	return waitForever
}

func treeFailed(why string) int {
	fmt.Fprintln(os.Stderr, "frostline launch: "+why)
	return treeRefused
}

// endAsChild ends this process as its child ended (frostline_tree.exit_with_status).
func endAsChild(ws syscall.WaitStatus) int {
	if ws.Signaled() {
		_ = syscall.Setrlimit(syscall.RLIMIT_CORE, &syscall.Rlimit{})
		return endBySignal(uintptr(ws.Signal()))
	}
	return ws.ExitStatus()
}

func numbers(args []string) ([]int, bool) {
	out := make([]int, len(args))
	for i, a := range args {
		n, err := strconv.Atoi(a)
		if err != nil || n < 0 {
			return nil, false
		}
		out[i] = n
	}
	return out, true
}

func reap(pid int) syscall.WaitStatus {
	var ws syscall.WaitStatus
	for {
		if _, err := syscall.Wait4(pid, &ws, 0, nil); err != syscall.EINTR { //nolint:errorlint // a raw system call's errno
			return ws
		}
	}
}

// treeMode runs frostline_tree.py MODE with the descriptors FDS as its 0, 1, 2 and up.
func treeMode(script, mode string, fds []uintptr, args ...string) (int, error) {
	pid, _, err := syscall.StartProcess(treePython, append([]string{treePython, "-B", script, mode}, args...),
		&syscall.ProcAttr{Env: os.Environ(), Files: fds})
	return pid, err
}

// hostWaitMain CHILD LISTENER TREE FOLDER, NAME, SCRIPT: the view channel is closed, so what can still come is the child's end
// or a caller at the listener, whose socket file NAME goes from FOLDER at the end.
func hostWaitMain(args []string) int {
	if len(args) != 6 {
		return usage()
	}
	n, ok := numbers(args[:4])
	if !ok {
		return usage()
	}
	child, listener, tree, folder := n[0], n[1], n[2], n[3]
	name, script := args[4], args[5]
	defer func() { _ = unlinkAt(folder, name) }()
	for _, fd := range n[1:] {
		syscall.CloseOnExec(fd)
	}
	watch, err := pidfdOpen(child)
	if err != nil {
		return treeFailed(err.Error())
	}
	for {
		ready := pollIn([]int{watch, interrupted, listener}, quietMs())
		switch {
		case len(ready) == 0:
			restAgain(restText([]syscall.Signal{syscall.SIGINT}, restItem{'p', child}, restItem{'f', listener}),
				append([]string{"host-wait"}, args...), []os.Signal{syscall.SIGINT}, n[1:]...)
		case ready[0] == watch:
			ws := reap(child)
			_ = unlinkAt(folder, name) // a signal ends this process without its deferred part
			return endAsChild(ws)
		case ready[0] == interrupted:
			_ = unlinkAt(folder, name)
			return endBySignal(uintptr(syscall.SIGINT))
		default:
			if !admit(script, listener, tree) {
				refuseOne(listener) // nobody took it: it must not wait at the door for ever
			}
		}
	}
}

// admit lets the kit's Python judge one caller and hand it on, or refuse it. It never waits for the caller; one that hangs all
// the same is ended, for the child's end is not looked at meanwhile.
func admit(script string, listener, tree int) bool {
	pid, err := treeMode(script, "admit", []uintptr{uintptr(listener), 1, 2, uintptr(tree)})
	if err != nil {
		return false
	}
	if fd, err := pidfdOpen(pid); err == nil {
		if len(pollIn([]int{fd}, int(admitIn/time.Millisecond))) == 0 {
			_ = syscall.Kill(pid, syscall.SIGKILL)
		}
		_ = syscall.Close(fd)
	}
	ws := reap(pid)
	return ws.Exited() && ws.ExitStatus() == 0
}

// refuseOne closes one waiting caller's connection, if one still waits.
func refuseOne(listener int) {
	if len(pollIn([]int{listener}, 1)) == 0 {
		return
	}
	if fd, _, err := syscall.Accept4(listener, syscall.SOCK_CLOEXEC); err == nil {
		_ = syscall.Close(fd)
	}
}

func unlinkAt(folder int, name string) error {
	p, err := syscall.BytePtrFromString(name)
	if err != nil {
		return err
	}
	if _, _, errno := syscall.Syscall(syscall.SYS_UNLINKAT, uintptr(folder), uintptr(unsafe.Pointer(p)), 0); errno != 0 {
		return errno
	}
	return nil
}

// treeWaitMain WORKER CHANNEL, SCRIPT: the worker's end, a test request on the channel, or the end of the channel, which is how
// the tree learns that its supervisor is gone.
func treeWaitMain(args []string) int {
	if len(args) != 3 {
		return usage()
	}
	n, ok := numbers(args[:2])
	if !ok {
		return usage()
	}
	worker, channel, script := n[0], n[1], args[2]
	syscall.CloseOnExec(channel)
	watch, err := pidfdOpen(worker)
	if err != nil {
		return treeFailed(err.Error())
	}
	requests := map[int]int{} // pidfd: pid
	endRequests := func() {
		for _, pid := range requests {
			_ = syscall.Kill(pid, syscall.SIGTERM)
		}
	}
	giveUp := func(code int) int {
		endRequests()
		_ = syscall.Kill(worker, syscall.SIGTERM)
		if len(pollIn([]int{watch}, int(stopWorkerIn/time.Millisecond))) == 0 {
			logf("the launch worker did not end within %s", stopWorkerIn)
			return 1
		}
		_ = reap(worker)
		return code
	}
	for {
		fds := []int{watch, interrupted, channel}
		for fd := range requests {
			fds = append(fds, fd)
		}
		ready := pollIn(fds, quietMs())
		if len(ready) == 0 && len(requests) == 0 {
			restAgain(restText([]syscall.Signal{syscall.SIGINT}, restItem{'p', worker}, restItem{'f', channel}),
				append([]string{"tree-wait"}, args...), []os.Signal{syscall.SIGINT}, channel)
		}
		for _, fd := range ready {
			switch fd {
			case watch:
				endRequests()
				return endAsChild(reap(worker))
			case interrupted:
				giveUp(0)
				return endBySignal(uintptr(syscall.SIGINT))
			case channel:
				conn, err := receiveTest(channel)
				if err != nil {
					return giveUp(treeFailed(err.Error()))
				}
				pid, err := treeMode(script, "handle-test", []uintptr{uintptr(conn), 1, 2})
				_ = syscall.Close(conn)
				if err != nil {
					return giveUp(treeFailed(err.Error()))
				}
				if fd, err := pidfdOpen(pid); err == nil {
					requests[fd] = pid
				}
			default:
				_ = reap(requests[fd])
				_ = syscall.Close(fd)
				delete(requests, fd)
			}
		}
	}
}

type launchError string

func (e launchError) Error() string { return string(e) }

// receiveTest reads one operation of the supervisor, "test" with the caller's connection (frostline_tree.receive).
func receiveTest(channel int) (int, error) {
	data, rights := make([]byte, requestLimit), make([]byte, syscall.CmsgSpace(4))
	n, oob, flags, _, err := syscall.Recvmsg(channel, data, rights, syscall.MSG_CMSG_CLOEXEC)
	if err != nil {
		return -1, err
	}
	var fds []int
	if msgs, err := syscall.ParseSocketControlMessage(rights[:oob]); err == nil {
		for i := range msgs {
			if got, err := syscall.ParseUnixRights(&msgs[i]); err == nil {
				fds = append(fds, got...)
			}
		}
	}
	var operation string
	switch {
	case n == 0:
		err = launchError("launch channel closed")
	case flags&(syscall.MSG_TRUNC|syscall.MSG_CTRUNC) != 0 || len(fds) != 1:
		err = launchError("launch request has the wrong size or descriptor count")
	case json.Unmarshal(data[:n], &operation) != nil || operation != "test":
		err = launchError("invalid tree operation")
	default:
		return fds[0], nil
	}
	for _, fd := range fds {
		_ = syscall.Close(fd)
	}
	return -1, err
}
