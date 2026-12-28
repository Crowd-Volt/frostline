package main

// launch-wait SOCKET: frostline_launch.py execs this in place (same PID) once the namespace service has started the process it
// stands for, a device's supervisor or its tree. What is left is this wait: each stop signal goes to the service as a frame, and
// the process's end comes back as one and becomes this process's own (run_through_service, which a kit without this helper
// keeps). The connection is the handle: the service ends the process when this one is gone.

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"runtime"
	"strconv"
	"syscall"
	"unsafe"
)

const maxFrame = 64 << 10 // frostline_nsproto.MAX_FRAME

// stopSig takes the stop signals from init on (main.go); launchStops is frostline_launch.FORWARD.
var (
	stopSig     = make(chan os.Signal, 64)
	launchStops = []os.Signal{syscall.SIGTERM, syscall.SIGINT, syscall.SIGHUP, syscall.SIGQUIT, syscall.SIGUSR1, syscall.SIGUSR2}
)

func launchWaitMain(args []string) int {
	if len(args) != 1 {
		return usage()
	}
	fd, err := strconv.Atoi(args[0])
	if err != nil {
		return usage()
	}
	service, ended := os.NewFile(uintptr(fd), "namespace service"), make(chan map[string]any, 1)
	go func() {
		end, err := readEnd(service)
		if err != nil {
			end = nil
		}
		ended <- end
	}()
	for {
		select {
		case sig := <-stopSig:
			n, ok := sig.(syscall.Signal)
			if msg, err := frame(map[string]int{"signal": int(n)}, maxFrame); ok && err == nil {
				_, _ = service.Write(msg) // a service that is gone says so on the read
			}
		case end := <-ended:
			if end == nil {
				fmt.Fprintln(os.Stderr, "frostline-launch: refused: the namespace service closed the connection")
				return 2
			}
			return endAs(end)
		}
	}
}

// readEnd reads the service's one last message (frostline_nsproto.recv_frame).
func readEnd(r io.Reader) (map[string]any, error) {
	var head [4]byte
	if _, err := io.ReadFull(r, head[:]); err != nil {
		return nil, err
	}
	size := binary.BigEndian.Uint32(head[:])
	if size > maxFrame {
		return nil, errors.New("message too large")
	}
	body := make([]byte, size)
	if _, err := io.ReadFull(r, body); err != nil {
		return nil, err
	}
	var end map[string]any
	err := json.Unmarshal(body, &end)
	return end, err
}

// endAs ends this process as END says the other one did: by the same signal, which is what the unit's accounting expects, or
// with its exit code.
func endAs(end map[string]any) int {
	if sig, ok := end["signal"].(float64); ok && sig >= 1 && sig <= 64 {
		return endBySignal(uintptr(sig))
	}
	if code, ok := end["exit"].(float64); ok {
		return int(code)
	}
	return 2
}

// endBySignal sends this process SIG with its default action; the code is for one that does not end it.
func endBySignal(sig uintptr) int {
	var action [4]uint64 // struct sigaction: the default action, no flags, no mask
	set := uint64(1) << (sig - 1)
	runtime.LockOSThread()
	_, _, _ = syscall.RawSyscall6(syscall.SYS_RT_SIGACTION, sig, uintptr(unsafe.Pointer(&action)), 0, 8, 0, 0)
	_, _, _ = syscall.RawSyscall6(syscall.SYS_RT_SIGPROCMASK, 1 /* SIG_UNBLOCK */, uintptr(unsafe.Pointer(&set)), 0, 8, 0, 0)
	_, _, _ = syscall.RawSyscall(syscall.SYS_TGKILL, uintptr(syscall.Getpid()), uintptr(syscall.Gettid()), sig)
	return 128 + int(sig)
}
