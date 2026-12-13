package main

// The handoff record: JSON in a sealed memfd that exists only in this PID (exec in place). Python writes it before it execs
// this binary; this binary writes one the same way before it execs back into Python.

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"os"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"unsafe"
)

const (
	fAddSeals    = 1033
	fGetSeals    = 1034
	sealSeal     = 0x1
	sealShrink   = 0x2
	sealGrow     = 0x4
	sealWrite    = 0x8
	sealAll      = sealSeal | sealShrink | sealGrow | sealWrite
	mfdCloexec   = 0x1
	mfdSealing   = 0x2
	handoffName  = "frostline-handoff"
	maxRecord    = 1 << 20
	sysPidfdOpen = 434 // the same number on every Linux architecture (new syscall table)
)

func fcntl(fd, cmd, arg int) (int, error) {
	r, _, e := syscall.Syscall(syscall.SYS_FCNTL, uintptr(fd), uintptr(cmd), uintptr(arg))
	if e != 0 {
		return -1, e
	}
	return int(r), nil
}

func setCloexec(fd int, on bool) error {
	flags, err := fcntl(fd, syscall.F_GETFD, 0)
	if err != nil {
		return err
	}
	if on {
		flags |= syscall.FD_CLOEXEC
	} else {
		flags &^= syscall.FD_CLOEXEC
	}
	_, err = fcntl(fd, syscall.F_SETFD, flags)
	return err
}

// readHandoff verifies and returns the record behind fd. It never trusts a descriptor that is not a sealed memfd of ours.
func readHandoff(fd int, wantSHA, wantKind string) (map[string]any, []byte, error) {
	link, err := os.Readlink("/proc/self/fd/" + strconv.Itoa(fd))
	if err != nil {
		return nil, nil, fmt.Errorf("handoff fd %d: %v", fd, err)
	}
	if !strings.HasPrefix(link, "/memfd:"+handoffName) {
		return nil, nil, fmt.Errorf("handoff fd %d is not a handoff memfd (%s)", fd, link)
	}
	seals, err := fcntl(fd, fGetSeals, 0)
	if err != nil {
		return nil, nil, fmt.Errorf("handoff seals: %v", err)
	}
	if seals&sealAll != sealAll {
		return nil, nil, fmt.Errorf("handoff record is not sealed (0x%x)", seals)
	}
	var st syscall.Stat_t
	if err := syscall.Fstat(fd, &st); err != nil {
		return nil, nil, err
	}
	if st.Size <= 0 || st.Size > maxRecord {
		return nil, nil, fmt.Errorf("handoff record size %d", st.Size)
	}
	data := make([]byte, st.Size)
	n, err := syscall.Pread(fd, data, 0)
	if err != nil || int64(n) != st.Size {
		return nil, nil, fmt.Errorf("handoff read: %d %v", n, err)
	}
	sum := sha256.Sum256(data)
	if hex.EncodeToString(sum[:]) != wantSHA {
		return nil, nil, errors.New("handoff record digest does not match")
	}
	var rec map[string]any
	if err := json.Unmarshal(data, &rec); err != nil {
		return nil, nil, fmt.Errorf("handoff record: %v", err)
	}
	if k, _ := rec["kind"].(string); k != wantKind {
		return nil, nil, fmt.Errorf("handoff record kind %q, want %q", k, wantKind)
	}
	if v, _ := rec["v"].(float64); v != 1 {
		return nil, nil, fmt.Errorf("handoff record version %v", rec["v"])
	}
	return rec, data, nil
}

// writeHandoff creates the sealed memfd for the way back (inheritable: the exec keeps it).
func writeHandoff(rec any) (int, string, error) {
	data, err := json.Marshal(rec)
	if err != nil {
		return -1, "", err
	}
	name := []byte(handoffName + "\x00")
	r, _, e := syscall.Syscall(sysMemfdCreate, uintptr(unsafe.Pointer(&name[0])), mfdSealing, 0)
	if e != 0 {
		return -1, "", e
	}
	fd := int(r)
	for off := 0; off < len(data); {
		n, err := syscall.Write(fd, data[off:])
		if err != nil {
			_ = syscall.Close(fd)
			return -1, "", err
		}
		off += n
	}
	if _, err := fcntl(fd, fAddSeals, sealAll); err != nil {
		_ = syscall.Close(fd)
		return -1, "", err
	}
	sum := sha256.Sum256(data)
	return fd, hex.EncodeToString(sum[:]), nil
}

func pidfdOpen(pid int) (int, error) {
	r, _, e := syscall.Syscall(sysPidfdOpen, uintptr(pid), 0, 0)
	if e != 0 {
		return -1, e
	}
	return int(r), nil
}

// pollIn waits up to timeoutMs for any fd to be readable; returns the readable fds.
func pollIn(fds []int, timeoutMs int) []int {
	type pollFd struct {
		fd      int32
		events  int16
		revents int16
	}
	if len(fds) == 0 {
		if timeoutMs > 0 {
			ts := syscall.NsecToTimespec(int64(timeoutMs) * 1e6)
			_, _, _ = syscall.Syscall(syscall.SYS_NANOSLEEP, uintptr(unsafe.Pointer(&ts)), 0, 0)
		}
		return nil
	}
	p := make([]pollFd, len(fds))
	for i, fd := range fds {
		p[i] = pollFd{fd: int32(fd), events: 0x1} // POLLIN
	}
	ts := syscall.NsecToTimespec(int64(timeoutMs) * 1e6)
	for {
		_, _, e := syscall.Syscall6(syscall.SYS_PPOLL, uintptr(unsafe.Pointer(&p[0])), uintptr(len(p)),
			uintptr(unsafe.Pointer(&ts)), 0, 0, 0)
		if e == syscall.EINTR {
			continue
		}
		break
	}
	var out []int
	for _, x := range p {
		if x.revents != 0 {
			out = append(out, int(x.fd))
		}
	}
	return out
}

// startTicks is field 22 of /proc/PID/stat (the process start time), or -1.
func startTicks(pid int) int64 {
	b, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/stat")
	if err != nil {
		return -1
	}
	s := string(b)
	i := strings.LastIndexByte(s, ')')
	if i < 0 {
		return -1
	}
	f := strings.Fields(s[i+1:])
	if len(f) < 20 {
		return -1
	}
	v, err := strconv.ParseInt(f[19], 10, 64)
	if err != nil {
		return -1
	}
	return v
}

// procState is the one-letter state of PID ("" when it is gone).
func procState(pid int) string {
	b, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/stat")
	if err != nil {
		return ""
	}
	s := string(b)
	i := strings.LastIndexByte(s, ')')
	if i < 0 || i+3 > len(s) {
		return ""
	}
	return s[i+2 : i+3]
}

// childPids lists this process's children (all threads).
func childPids() []int {
	var out []int
	tasks, _ := os.ReadDir("/proc/self/task")
	for _, t := range tasks {
		b, err := os.ReadFile("/proc/self/task/" + t.Name() + "/children")
		if err != nil {
			continue
		}
		for _, f := range strings.Fields(string(b)) {
			if v, err := strconv.Atoi(f); err == nil {
				out = append(out, v)
			}
		}
	}
	return out
}

// reapExcept reaps exited children that are not in keep (wait4 WNOHANG per PID: never touches a kept child's status).
func reapExcept(keep map[int]bool) {
	for _, pid := range childPids() {
		if keep[pid] {
			continue
		}
		if st := procState(pid); st == "Z" {
			var ws syscall.WaitStatus
			_, _ = syscall.Wait4(pid, &ws, syscall.WNOHANG, nil)
		}
	}
}

// exitCode turns a wait status into Python's Popen.returncode convention (-N for a signal).
func exitCode(ws syscall.WaitStatus) int {
	if ws.Signaled() {
		return -int(ws.Signal())
	}
	return ws.ExitStatus()
}

// handoffFD is the --handoff-fd argument.
func handoffFD(args []string) (int, bool) {
	for i := 0; i+1 < len(args); i++ {
		if args[i] == "--handoff-fd" {
			v, err := strconv.Atoi(args[i+1])
			return v, err == nil
		}
	}
	return 0, false
}

func argStr(args []string, name string) string {
	for i := 0; i+1 < len(args); i++ {
		if args[i] == "--" {
			return ""
		}
		if args[i] == name {
			return args[i+1]
		}
	}
	return ""
}

// Typed reads from the decoded record.
func rStr(m map[string]any, k string) string {
	s, _ := m[k].(string)
	return s
}

func rNum(m map[string]any, k string) float64 {
	f, _ := m[k].(float64)
	return f
}

func rInt(m map[string]any, k string) int { return int(rNum(m, k)) }

func rBool(m map[string]any, k string) bool {
	b, _ := m[k].(bool)
	return b
}

func rMap(m map[string]any, k string) map[string]any {
	x, _ := m[k].(map[string]any)
	return x
}

func rStrs(m map[string]any, k string) []string {
	xs, _ := m[k].([]any)
	out := make([]string, 0, len(xs))
	for _, x := range xs {
		if s, ok := x.(string); ok {
			out = append(out, s)
		}
	}
	return out
}

func rInts(m map[string]any, k string) []int {
	xs, _ := m[k].([]any)
	out := make([]int, 0, len(xs))
	for _, x := range xs {
		if f, ok := x.(float64); ok {
			out = append(out, int(f))
		}
	}
	return out
}

// execBack re-enters Python in place with a resume record. keepFds lose CLOEXEC only under the fork lock, for the exec
// (they were the caller's to keep); an exec that fails gives it back.
// holdSignals (#1212 review 2 and 5): Python is execed with SIGS blocked, so one that arrives in the exec window or while
// Python starts is pending (never the default action that would end the process before its cleanup is in place);
// Python unblocks them once its handlers and ownership are back. One the Go handler already took (on INTR) is raised
// again on this thread, where it stays pending across the exec.
func holdSignals(intr chan os.Signal, sigs ...syscall.Signal) {
	runtime.LockOSThread()
	var set uint64
	for _, s := range sigs {
		set |= uint64(1) << (uint(s) - 1)
	}
	_, _, _ = syscall.RawSyscall6(syscall.SYS_RT_SIGPROCMASK, 0 /* SIG_BLOCK */, uintptr(unsafe.Pointer(&set)), 0, 8, 0, 0)
	if intr == nil {
		return
	}
	for {
		select {
		case sig := <-intr:
			_ = syscall.Tgkill(syscall.Getpid(), syscall.Gettid(), sig.(syscall.Signal)) //nolint:forcetypeassert // signal.Notify delivers syscall.Signal on Linux
		default:
			return
		}
	}
}

func execBack(argv []string, rec map[string]any, keepFds []int) error {
	if ctrlChannel >= 0 { // Python takes the core's control channel back (cmd_supervise's resume)
		rec = maps.Clone(rec)
		rec["ctrl_fd"] = ctrlChannel
	}
	fd, sum, err := writeHandoff(rec)
	if err != nil {
		return err
	}
	full := append(append([]string{}, argv...), "--resume-fd", strconv.Itoa(fd), "--resume-sha256", sum)
	_ = os.Stdout.Sync()
	_ = os.Stderr.Sync()
	// The channel loses CLOEXEC only under the fork lock, so no child another goroutine starts meanwhile inherits it; an
	// exec that fails gives it back.
	syscall.ForkLock.Lock()
	defer syscall.ForkLock.Unlock()
	for _, k := range keepFds { // PARK-LOCKS: the runner's locks too, so no child started meanwhile holds one
		_ = setCloexec(k, false)
	}
	defer func() { // reached only when the exec failed
		for _, k := range keepFds {
			_ = setCloexec(k, true)
		}
	}()
	if ctrlChannel >= 0 {
		_ = setCloexec(ctrlChannel, false)
		defer func() { _ = setCloexec(ctrlChannel, true) }()
	}
	return syscall.Exec(argv[0], full, os.Environ())
}

// ctrlChannel is the core's control channel this supervisor holds (adoptChannel), or -1: close-on-exec except across
// execBack.
var ctrlChannel = -1

// adoptChannel takes the channel descriptor a park record names (its top-level "ctrl_fd", passed by Python across its
// exec), makes it close-on-exec at once and returns it, or -1 when the record names none. The supervisor does this before
// anything else, whether or not it serves the channel, so no child it starts inherits it and execBack hands it back.
func adoptChannel(rec map[string]any) int {
	v, ok := rec["ctrl_fd"].(float64)
	if !ok || v < 3 || v != float64(int(v)) {
		return -1
	}
	fd := int(v)
	_ = setCloexec(fd, true)
	if socketIs(fd, syscall.SOCK_SEQPACKET) != nil {
		return -1
	}
	ctrlChannel = fd
	return fd
}

func clockMonotonic(ts *syscall.Timespec) {
	_, _, _ = syscall.Syscall(syscall.SYS_CLOCK_GETTIME, 1, uintptr(unsafe.Pointer(ts)), 0)
}
