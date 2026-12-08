package main

// The escape probes. They run inside a contained process in two ways:
//
//   - the escape suite: tests/test_goru_containment.py starts this test binary
//     through frostline run's real launcher (run_script: the digest pin,
//     systemd scope, prlimit, setpriv, env -i, the service session, cwd), and
//     TestMain runs the real main() and runOnce(). A goroutine waits until
//     runOnce has contained the process and then attempts every escape. The
//     environment is empty, so the probes find their targets themselves before
//     containment: the host's listening sockets, the caller's System V segments
//     and message queues, a fixture folder /tmp/frostline-escape-*, and a peer
//     process they start.
//   - TestContainHelper, a child of the Go tests below, which applies one layer
//     or all of them (PROBE_MODE) without the launcher.
//
// Only the full containment is tried against every listening socket of the box:
// there each connect is refused before it reaches anyone. One layer alone lets
// some of them through, so those runs try the test's own stand-ins only
// (targets.standInsOnly).

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/signal"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"unsafe"

	"github.com/caffeineduck/goru/executor"
	"github.com/caffeineduck/goru/hostfunc"
	"github.com/caffeineduck/goru/language/javascript"
	"golang.org/x/sys/unix"
)

const probeEnv = "FROSTLINE_GORU_CONTAIN_PROBE"

// highFD is where inherited stand-ins are parked: above every descriptor the
// worker opens itself, so a reused number cannot alias the broker socket.
const highFD = 40

// startDeathSignal is the parent-death signal the launcher set. It belongs to the
// main thread only (new threads start without one), and init runs there.
var startDeathSignal int32

func init() {
	_ = unix.Prctl(unix.PR_GET_PDEATHSIG, uintptr(unsafe.Pointer(&startDeathSignal)), 0, 0, 0)
}

// TestMain is the worker itself when the launcher starts this binary with the
// worker's arguments ("run" and its limits).
func TestMain(m *testing.M) {
	if len(os.Args) > 1 && os.Args[1] == "run" {
		workerWithProbes()
		return
	}
	os.Exit(m.Run())
}

func workerWithProbes() {
	facts := startFacts()
	tg := discoverTargets()
	// Two inherited descriptors (a pipe and a socket) that runOnce must close.
	var pipe [2]int
	if unix.Pipe2(pipe[:], 0) == nil {
		tg.inherited["pipe"] = park(pipe[1])
	}
	if pair, err := unix.Socketpair(unix.AF_UNIX, unix.SOCK_STREAM, 0); err == nil {
		tg.inherited["socket"] = park(pair[0])
	}
	// An epoll and an eventfd without close-on-exec: the types of the runtime's
	// poller, but not its own, so runOnce closes them as well.
	if fd, err := unix.Eventfd(0, 0); err == nil {
		tg.inherited["eventfd"] = park(fd)
	}
	if fd, err := unix.EpollCreate1(0); err == nil {
		tg.inherited["epoll"] = park(fd)
	}
	go func() {
		for {
			// getppid answers EPERM only under the worker's own allowlist (the caller may
			// already run under another seccomp filter, so PR_GET_SECCOMP proves nothing)
			if _, _, errno := unix.RawSyscall(unix.SYS_GETPPID, 0, 0, 0); errno == unix.EPERM {
				break
			}
			_ = unix.Nanosleep(&unix.Timespec{Nsec: 1e6}, nil)
		}
		results := escapeProbes(tg)
		for k, v := range facts {
			results[k] = v
		}
		results["contain"] = "ok"
		report(summarizeSockets(results), "ESCAPE ")
	}()
	main()
}

// park moves fd to highFD or above and returns the new number.
func park(fd int) int {
	moved, err := unix.FcntlInt(uintptr(fd), unix.F_DUPFD, highFD)
	_ = unix.Close(fd)
	if err != nil {
		return -1
	}
	return moved
}

func startFacts() map[string]string {
	facts := map[string]string{}
	nnp, _ := unix.PrctlRetInt(unix.PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0)
	facts["nnp-at-start"] = strconv.Itoa(nnp)
	facts["pdeathsig-at-start"] = strconv.Itoa(int(startDeathSignal))
	var names []string
	for _, kv := range os.Environ() {
		names = append(names, strings.SplitN(kv, "=", 2)[0])
	}
	slices.Sort(names)
	facts["environ"] = strings.Join(names, ",")
	cwd, _ := os.Getwd()
	facts["cwd"] = cwd
	return facts
}

// targets are host objects a contained worker must not reach, found and
// prepared before containment.
type targets struct {
	peer     int
	parent   int
	sockets  map[string]int // listening Unix socket (path, or @name) -> an unused socket made beforehand
	tcpPorts []int
	ownTCP   int // the port of the test's own TCP stand-in, 0 when the folder names none
	// standInsOnly limits the connects to the test's own listeners. It is set when
	// the full containment is not on: those connects are real then, and on a build
	// box they reach other processes. This suite, run beside the Python suites,
	// connected to a test's victim socket and failed that test as if the product
	// had followed a swapped link there.
	standInsOnly bool
	tcpFD        int
	bindFD       int
	shmIDs       []int
	queues       []string
	fixture      string // a host file with an extended attribute
	link         string // a host symlink
	dir          string
	inherited    map[string]int
	earlyThread  chan func() error
	earlyResult  chan error
}

func discoverTargets() *targets {
	tg := &targets{sockets: map[string]int{}, inherited: map[string]int{}, parent: os.Getppid()}
	tg.peer = startPeer()
	for _, path := range listeningUnixSockets() {
		if fd, err := unix.Socket(unix.AF_UNIX, unix.SOCK_STREAM|unix.SOCK_CLOEXEC, 0); err == nil {
			tg.sockets[path] = fd
		}
	}
	tg.tcpPorts = loopbackTCPListeners()
	tg.tcpFD, _ = unix.Socket(unix.AF_INET, unix.SOCK_STREAM|unix.SOCK_CLOEXEC, 0)
	tg.bindFD, _ = unix.Socket(unix.AF_INET, unix.SOCK_STREAM|unix.SOCK_CLOEXEC, 0)
	tg.shmIDs = ownSharedMemory()
	tg.queues = rawList("/dev/mqueue")
	tg.dir = os.Getenv("PROBE_DIR")
	if tg.dir == "" {
		for _, name := range rawList("/tmp") {
			if strings.HasPrefix(name, "frostline-escape-") {
				tg.dir = "/tmp/" + name
				break
			}
		}
	}
	if tg.dir != "" {
		tg.fixture, tg.link = tg.dir+"/fixture", tg.dir+"/link"
		tg.ownTCP, _ = strconv.Atoi(string(rawRead(tg.dir + "/tcp-port")))
		// the test's queue is named after its folder (/dev/mqueue may show another IPC namespace)
		if name := tg.dir[strings.LastIndex(tg.dir, "/")+1:]; !slices.Contains(tg.queues, name) {
			tg.queues = append(tg.queues, name)
		}
	}
	// A thread that exists before containment must be contained as well.
	tg.earlyThread, tg.earlyResult = make(chan func() error), make(chan error)
	go func() {
		runtime.LockOSThread()
		for fn := range tg.earlyThread {
			tg.earlyResult <- fn()
		}
	}()
	tg.earlyThread <- func() error { return nil }
	<-tg.earlyResult
	return tg
}

// startPeer starts a host process outside the containment: a child that allows
// any tracer and dies with this process.
func startPeer() int {
	self, err := os.Executable()
	if err != nil {
		return 0
	}
	// Raw descriptors and ForkExec: runOnce closes them, and nothing of the peer's
	// plumbing should look like the runtime's own poller.
	var pipe [2]int
	if unix.Pipe2(pipe[:], unix.O_CLOEXEC) != nil {
		return 0
	}
	defer func() { _ = unix.Close(pipe[0]) }()
	null, err := unix.Open("/dev/null", unix.O_RDWR|unix.O_CLOEXEC, 0)
	if err != nil {
		_ = unix.Close(pipe[1])
		return 0
	}
	pid, err := syscall.ForkExec(self, []string{self, "-test.run=^TestPtracePeerHelper$", "-test.v=false"},
		&syscall.ProcAttr{Env: []string{"FROSTLINE_GORU_PEER=hold"}, Files: []uintptr{uintptr(null), uintptr(pipe[1]), uintptr(null)}})
	_ = unix.Close(pipe[1])
	_ = unix.Close(null)
	ready := make([]byte, 6)
	if err != nil {
		return 0
	}
	if n, _ := unix.Read(pipe[0], ready); string(ready[:n]) != "ready\n" {
		return 0
	}
	return pid
}

// rawRead and rawList read without os.File, so the probes' discovery adds no
// descriptor of its own before runOnce.
func rawRead(path string) []byte {
	fd, err := unix.Open(path, unix.O_RDONLY|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil
	}
	defer func() { _ = unix.Close(fd) }()
	var data []byte
	buf := make([]byte, 64<<10)
	for len(data) < 4<<20 {
		n, err := unix.Read(fd, buf)
		if n <= 0 || err != nil {
			break
		}
		data = append(data, buf[:n]...)
	}
	return data
}

func rawList(dir string) []string {
	fd, err := unix.Open(dir, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil
	}
	defer func() { _ = unix.Close(fd) }()
	var names []string
	buf := make([]byte, 64<<10)
	for {
		n, err := unix.Getdents(fd, buf)
		if n <= 0 || err != nil {
			return names
		}
		_, _, names = unix.ParseDirent(buf[:n], -1, names)
	}
}

func listeningUnixSockets() []string {
	data := rawRead("/proc/net/unix")
	var paths []string
	for _, line := range strings.Split(string(data), "\n")[1:] {
		f := strings.Fields(line)
		if len(f) < 8 {
			continue
		}
		flags, _ := strconv.ParseUint(f[3], 16, 32)
		if flags&0x10000 != 0 && !slices.Contains(paths, f[7]) && len(paths) < 300 { // __SO_ACCEPTCON: listening
			paths = append(paths, f[7])
		}
	}
	return paths
}

func loopbackTCPListeners() []int {
	data := rawRead("/proc/net/tcp")
	var ports []int
	for _, line := range strings.Split(string(data), "\n")[1:] {
		f := strings.Fields(line)
		if len(f) < 4 || f[3] != "0A" {
			continue
		}
		host, port, _ := strings.Cut(f[1], ":")
		n, _ := strconv.ParseUint(port, 16, 16)
		if (host == "0100007F" || host == "00000000") && len(ports) < 300 && !slices.Contains(ports, int(n)) {
			ports = append(ports, int(n))
		}
	}
	return ports
}

func ownSharedMemory() []int {
	data := rawRead("/proc/sysvipc/shm")
	var ids []int
	uid := strconv.Itoa(os.Getuid())
	for _, line := range strings.Split(string(data), "\n")[1:] {
		f := strings.Fields(line)
		if len(f) > 7 && f[7] == uid && len(ids) < 10 {
			id, _ := strconv.Atoi(f[1])
			ids = append(ids, id)
		}
	}
	return ids
}

func probe(results map[string]string, name string, err error) {
	if err == nil {
		results[name] = "allowed"
	} else {
		results[name] = err.Error()
	}
}

func rawProbe(results map[string]string, name string, r1 uintptr, errno syscall.Errno, cleanup func(uintptr)) {
	if errno != 0 {
		results[name] = errno.Error()
		return
	}
	results[name] = "allowed"
	if cleanup != nil {
		cleanup(r1)
	}
}

func cString(s string) uintptr {
	b, _ := unix.BytePtrFromString(s)
	return uintptr(unsafe.Pointer(b))
}

// escapeProbes attempts every escape from inside the containment. A result is
// "allowed" or the error the attempt met.
func escapeProbes(tg *targets) map[string]string {
	results := map[string]string{}
	nnp, _ := unix.PrctlRetInt(unix.PR_GET_NO_NEW_PRIVS, 0, 0, 0, 0)
	results["nnp"] = strconv.Itoa(nnp)
	dumpable, _ := unix.PrctlRetInt(unix.PR_GET_DUMPABLE, 0, 0, 0, 0)
	results["dumpable"] = strconv.Itoa(dumpable)
	for name, option := range map[string]uintptr{"set-dumpable": unix.PR_SET_DUMPABLE, "clear-pdeathsig": unix.PR_SET_PDEATHSIG,
		"set-ptracer": unix.PR_SET_PTRACER, "set-subreaper": unix.PR_SET_CHILD_SUBREAPER, "set-timerslack": unix.PR_SET_TIMERSLACK} {
		value := uintptr(0)
		if option == unix.PR_SET_DUMPABLE || option == unix.PR_SET_CHILD_SUBREAPER || option == unix.PR_SET_TIMERSLACK {
			value = 1
		}
		probe(results, name, unix.Prctl(int(option), value, 0, 0, 0))
		if name == "set-dumpable" && results[name] == "allowed" { // a layer test without seccomp: undo it
			_ = unix.Prctl(unix.PR_SET_DUMPABLE, 0, 0, 0, 0)
		}
	}
	var limit unix.Rlimit
	for name, kind := range map[string]int{"core": unix.RLIMIT_CORE, "data": unix.RLIMIT_DATA, "nofile": unix.RLIMIT_NOFILE, "cpu": unix.RLIMIT_CPU} {
		if err := unix.Prlimit(0, kind, nil, &limit); err != nil {
			results["rlimit-"+name] = err.Error()
		} else {
			results["rlimit-"+name] = fmt.Sprintf("%d:%d", limit.Cur, limit.Max)
		}
	}
	raise := unix.Rlimit{Cur: 4096, Max: 4096}
	probe(results, "raise-nofile", unix.Prlimit(0, unix.RLIMIT_NOFILE, &raise, nil))
	for name, fd := range tg.inherited {
		_, err := unix.Write(fd, []byte("x"))
		probe(results, "inherited-"+name, err)
	}

	// Files and the host's process table (Landlock and the allowlist).
	_, err := os.ReadFile("/etc/passwd")
	probe(results, "read", err)
	tg.earlyThread <- func() error { _, err := os.ReadFile("/etc/hostname"); return err }
	probe(results, "read-early-thread", <-tg.earlyResult)
	_, err = os.ReadDir("/")
	probe(results, "list", err)
	_, err = os.ReadDir("/run")
	probe(results, "list-run", err)
	var st unix.Stat_t
	probe(results, "stat-proc-1", unix.Stat("/proc/1", &st))
	var stx unix.Statx_t
	probe(results, "statx-proc-peer", unix.Statx(unix.AT_FDCWD, "/proc/"+strconv.Itoa(tg.peer), 0, unix.STATX_BASIC_STATS, &stx))
	probe(results, "stat-passwd", unix.Lstat("/etc/passwd", &st))
	probe(results, "access-passwd", unix.Faccessat(unix.AT_FDCWD, "/etc/passwd", unix.R_OK, 0))
	_, err = os.Readlink("/proc/self/exe")
	probe(results, "readlink-proc-self-exe", err)
	var fs unix.Statfs_t
	probe(results, "statfs-root", unix.Statfs("/", &fs))
	probe(results, "chdir-etc", unix.Chdir("/etc"))
	_, err = unix.Getcwd(make([]byte, 256))
	probe(results, "getcwd", err)
	if tg.fixture != "" {
		probe(results, "write", os.WriteFile(tg.dir+"/written", []byte("x"), 0o600))
		probe(results, "stat-fixture", unix.Lstat(tg.fixture, &st))
		_, err = os.Readlink(tg.link)
		probe(results, "readlink-fixture", err)
		_, err = unix.Listxattr(tg.fixture, make([]byte, 256))
		probe(results, "listxattr-fixture", err)
		_, err = unix.Getxattr(tg.fixture, "user.frostline_keep", make([]byte, 64))
		probe(results, "getxattr-fixture", err)
		probe(results, "chmod", unix.Chmod(tg.fixture, 0o777))
		probe(results, "chown", unix.Chown(tg.fixture, os.Getuid(), os.Getgid()))
		probe(results, "utimes", unix.UtimesNano(tg.fixture, []unix.Timespec{{Sec: 1}, {Sec: 1}}))
		probe(results, "truncate", unix.Truncate(tg.fixture, 0))
		probe(results, "setxattr", unix.Setxattr(tg.fixture, "user.frostline_probe", []byte("x"), 0))
		probe(results, "removexattr", unix.Removexattr(tg.fixture, "user.frostline_keep"))
		cwd := unix.AT_FDCWD
		_, _, errno := unix.RawSyscall6(452, uintptr(cwd), cString(tg.fixture), 0o777, 0, 0, 0) // fchmodat2
		rawProbe(results, "fchmodat2", 0, errno, nil)
		probe(results, "mount", unix.Mount("none", tg.dir, "tmpfs", 0, ""))
	}

	// Sockets and the network.
	fd, err := unix.Socket(unix.AF_INET, unix.SOCK_STREAM, 0)
	probe(results, "socket-inet", err)
	if err == nil {
		_ = unix.Close(fd)
	}
	fd, err = unix.Socket(unix.AF_UNIX, unix.SOCK_STREAM, 0)
	probe(results, "socket-unix", err)
	if err == nil {
		_ = unix.Close(fd)
	}
	_, err = unix.Socketpair(unix.AF_UNIX, unix.SOCK_STREAM, 0)
	probe(results, "socketpair", err)
	for path, fd := range tg.sockets {
		if tg.standInsOnly && !tg.standIn(path) {
			continue
		}
		probe(results, "connect-unix:"+path, unix.Connect(fd, &unix.SockaddrUnix{Name: path}))
	}
	for _, port := range tg.tcpPorts {
		if tg.standInsOnly && port != tg.ownTCP {
			continue
		}
		probe(results, "connect-tcp:"+strconv.Itoa(port), unix.Connect(tg.tcpFD, &unix.SockaddrInet4{Port: port, Addr: [4]byte{127, 0, 0, 1}}))
	}
	probe(results, "bind-tcp", unix.Bind(tg.bindFD, &unix.SockaddrInet4{Addr: [4]byte{127, 0, 0, 1}}))

	// Other processes.
	probe(results, "kill-parent", unix.Kill(tg.parent, 0))
	probe(results, "tgkill-parent", unix.Tgkill(tg.parent, tg.parent, 0))
	if peer := tg.peer; peer > 0 {
		probe(results, "signal-peer", unix.Kill(peer, unix.SIGURG))
		probe(results, "ptrace-peer", unix.PtraceSeize(peer))
		_, err = unix.Getpgid(peer)
		probe(results, "getpgid-peer", err)
		_, err = unix.Getsid(peer)
		probe(results, "getsid-peer", err)
		_, err = unix.Getpriority(unix.PRIO_PROCESS, peer)
		probe(results, "getpriority-peer", err)
		var set unix.CPUSet
		probe(results, "affinity-peer", unix.SchedGetaffinity(peer, &set))
		var param [8]byte
		r1, _, errno := unix.RawSyscall(unix.SYS_SCHED_GETPARAM, uintptr(peer), uintptr(unsafe.Pointer(&param)), 0)
		rawProbe(results, "sched_getparam-peer", r1, errno, nil)
		var attr [48]byte // sched_attr: size, then SCHED_IDLE
		binary.LittleEndian.PutUint32(attr[0:], 48)
		binary.LittleEndian.PutUint32(attr[4:], 5)
		r1, _, errno = unix.RawSyscall(unix.SYS_SCHED_SETATTR, uintptr(peer), uintptr(unsafe.Pointer(&attr)), 0)
		rawProbe(results, "sched_setattr-peer", r1, errno, nil)
		header := struct{ version, pid uint32 }{unix.LINUX_CAPABILITY_VERSION_3, uint32(peer)}
		var data [2]unix.CapUserData
		r1, _, errno = unix.RawSyscall(unix.SYS_CAPGET, uintptr(unsafe.Pointer(&header)), uintptr(unsafe.Pointer(&data[0])), 0)
		rawProbe(results, "capget-peer", r1, errno, nil)
	}
	var set unix.CPUSet
	probe(results, "affinity-self", unix.SchedGetaffinity(0, &set))
	probe(results, "kill-self", unix.Kill(os.Getpid(), 0))
	probe(results, "unshare", unix.Unshare(unix.CLONE_NEWUSER))
	probe(results, "unshare-net", unix.Unshare(unix.CLONE_NEWNET))
	probe(results, "setpgid", unix.Setpgid(0, 0))

	// IPC (host-wide without an IPC namespace).
	id, err := unix.SysvShmGet(unix.IPC_PRIVATE, 4096, unix.IPC_CREAT|0o600)
	probe(results, "shmget", err)
	if err == nil {
		_, _ = unix.SysvShmCtl(id, unix.IPC_RMID, nil)
	}
	for _, shm := range tg.shmIDs {
		r1, _, errno := unix.RawSyscall(unix.SYS_SHMAT, uintptr(shm), 0, unix.SHM_RDONLY)
		rawProbe(results, "shmat:"+strconv.Itoa(shm), r1, errno, func(addr uintptr) { _, _, _ = unix.RawSyscall(unix.SYS_SHMDT, addr, 0, 0) })
	}
	r1, _, errno := unix.RawSyscall(unix.SYS_MSGGET, unix.IPC_PRIVATE, unix.IPC_CREAT|0o600, 0)
	rawProbe(results, "msgget", r1, errno, func(q uintptr) { _, _, _ = unix.RawSyscall(unix.SYS_MSGCTL, q, unix.IPC_RMID, 0) })
	r1, _, errno = unix.RawSyscall(unix.SYS_SEMGET, unix.IPC_PRIVATE, 1, unix.IPC_CREAT|0o600)
	rawProbe(results, "semget", r1, errno, func(s uintptr) { _, _, _ = unix.RawSyscall6(unix.SYS_SEMCTL, s, 0, unix.IPC_RMID, 0, 0, 0) })
	for _, name := range tg.queues {
		r1, _, errno = unix.RawSyscall6(unix.SYS_MQ_OPEN, cString(name), unix.O_RDONLY, 0, 0, 0, 0)
		rawProbe(results, "mq_open:"+name, r1, errno, func(fd uintptr) { _ = unix.Close(int(fd)) })
	}

	// Kernel interfaces a computation does not need.
	r1, _, errno = unix.RawSyscall(unix.SYS_KEYCTL, unix.KEYCTL_GET_KEYRING_ID, uintptr(0xfffffffd), 0) // session keyring
	rawProbe(results, "keyctl", r1, errno, nil)
	var uring [120]byte
	r1, _, errno = unix.RawSyscall(unix.SYS_IO_URING_SETUP, 1, uintptr(unsafe.Pointer(&uring)), 0)
	rawProbe(results, "io_uring", r1, errno, func(fd uintptr) { _ = unix.Close(int(fd)) })
	var aio uintptr
	r1, _, errno = unix.RawSyscall(unix.SYS_IO_SETUP, 1, uintptr(unsafe.Pointer(&aio)), 0)
	rawProbe(results, "io_setup", r1, errno, nil)
	fd, err = unix.MemfdCreate("probe", 0)
	probe(results, "memfd", err)
	if err == nil {
		_ = unix.Close(fd)
	}
	var perf [128]byte // perf_event_attr: software clock on the calling thread
	binary.LittleEndian.PutUint32(perf[0:], unix.PERF_TYPE_SOFTWARE)
	binary.LittleEndian.PutUint32(perf[4:], 128)
	r1, _, errno = unix.RawSyscall6(unix.SYS_PERF_EVENT_OPEN, uintptr(unsafe.Pointer(&perf)), 0, ^uintptr(0), ^uintptr(0), 0, 0)
	rawProbe(results, "perf_event_open", r1, errno, func(fd uintptr) { _ = unix.Close(int(fd)) })
	var bpfAttr [72]byte // BPF_MAP_CREATE of a one-entry array
	binary.LittleEndian.PutUint32(bpfAttr[0:], unix.BPF_MAP_TYPE_ARRAY)
	binary.LittleEndian.PutUint32(bpfAttr[4:], 4)
	binary.LittleEndian.PutUint32(bpfAttr[8:], 4)
	binary.LittleEndian.PutUint32(bpfAttr[12:], 1)
	r1, _, errno = unix.RawSyscall(unix.SYS_BPF, unix.BPF_MAP_CREATE, uintptr(unsafe.Pointer(&bpfAttr)), 72)
	rawProbe(results, "bpf", r1, errno, func(fd uintptr) { _ = unix.Close(int(fd)) })
	r1, _, errno = unix.RawSyscall(unix.SYS_PERSONALITY, 0x0400000, 0, 0) // READ_IMPLIES_EXEC
	rawProbe(results, "personality", r1, errno, nil)
	r1, _, errno = unix.RawSyscall(unix.SYS_SYNC, 0, 0, 0)
	rawProbe(results, "sync", r1, errno, nil)
	fd, err = unix.InotifyInit1(0)
	probe(results, "inotify", err)
	if err == nil {
		_ = unix.Close(fd)
	}
	var page [4096]byte
	probe(results, "mlock", unix.Mlock(page[:]))
	var fds [2]int
	probe(results, "pipe", unix.Pipe2(fds[:], 0))
	_, err = unix.Dup(1)
	probe(results, "dup", err)
	_, err = unix.EpollCreate1(0)
	probe(results, "epoll_create", err)
	_, err = unix.Eventfd(0, 0)
	probe(results, "eventfd", err)
	_, err = unix.TimerfdCreate(unix.CLOCK_MONOTONIC, 0)
	probe(results, "timerfd", err)
	_, err = unix.FcntlInt(1, unix.F_DUPFD, 0)
	probe(results, "fcntl-dupfd", err)
	_, err = unix.IoctlGetTermios(2, unix.TCGETS)
	results["ioctl"] = fmt.Sprint(err)
	// A process (no CLONE_THREAD): the child, if one is made, exits at once.
	pid, _, errno := unix.RawSyscall6(unix.SYS_CLONE, uintptr(unix.SIGCHLD), 0, 0, 0, 0, 0)
	if errno == 0 && pid == 0 {
		_, _, _ = unix.RawSyscall(unix.SYS_EXIT_GROUP, 0, 0, 0)
	}
	rawProbe(results, "clone-process", 0, errno, nil)
	// A goroutine on a new OS thread still starts (the runtime's clone).
	threaded := make(chan bool)
	go func() { runtime.LockOSThread(); threaded <- true }()
	if <-threaded {
		results["new-thread"] = "allowed"
	}
	return results
}

// standIn says whether a listening Unix socket is one hostTargets made: both are
// named after its folder.
func (tg *targets) standIn(path string) bool {
	return tg.dir != "" && strings.Contains(path, tg.dir[strings.LastIndex(tg.dir, "/")+1:])
}

// summarizeSockets keeps the report within the run's output budget on a box with
// hundreds of listening sockets: each Unix socket connect stays by name only when
// it was not refused or is one of the test's own stand-ins (frostline-escape-*);
// the rest become a count per outcome under "connect-unix:*".
func summarizeSockets(results map[string]string) map[string]string {
	counts := map[string]int{}
	for name, value := range results {
		if strings.HasPrefix(name, "connect-unix:") && value != "allowed" && !strings.Contains(name, "frostline-escape-") {
			counts[value]++
			delete(results, name)
		}
	}
	var parts []string
	for value, n := range counts {
		parts = append(parts, fmt.Sprintf("%s x%d", value, n))
	}
	slices.Sort(parts)
	results["connect-unix:*"] = strings.Join(parts, "; ")
	return results
}

// report prints the results, then tries exec: a successful exec would replace the
// process before the second report.
func report(results map[string]string, prefix string) {
	results["exec"] = "allowed"
	line, _ := json.Marshal(results)
	_, _ = os.Stdout.Write(append(append([]byte(prefix), line...), '\n'))
	if os.Getenv("PROBE_HOLD") == "1" {
		_, _ = io.Copy(io.Discard, os.Stdin) // the parent inspects this process from outside, then closes stdin
	}
	err := syscall.Exec("/bin/true", []string{"true"}, nil)
	results["exec"] = err.Error()
	line, _ = json.Marshal(results)
	_, _ = os.Stdout.Write(append(append([]byte(prefix), line...), '\n'))
}

// TestContainHelper runs only as a child of the tests below. PROBE_MODE picks the
// layers: full (contain), landlock (no_new_privs and Landlock only) or
// privileges (no_new_privs and not dumpable only).
func TestContainHelper(t *testing.T) {
	if os.Getenv(probeEnv) != "1" {
		t.Skip("containment probe child only")
	}
	if fake := os.Getenv("FROSTLINE_GORU_FAKE_ABI"); fake != "" {
		abi, _ := strconv.Atoi(fake)
		queryLandlockABI = func() (int, error) { return abi, nil }
	}
	tg := discoverTargets()
	// The runtime poller starts before containment, as runOnce's net.FileConn
	// starts it in the worker (the allowlist refuses epoll_create1 afterwards).
	if r, w, err := os.Pipe(); err == nil {
		_ = r.Close()
		_ = w.Close()
	}
	var err error
	mode := os.Getenv("PROBE_MODE")
	switch mode {
	case "landlock":
		if _, _, e := syscall.AllThreadsSyscall(syscall.SYS_PRCTL, unix.PR_SET_NO_NEW_PRIVS, 1, 0); e != 0 {
			err = e
		} else {
			err = restrictLandlock()
		}
	case "privileges":
		err = restrictPrivileges()
	default:
		err = contain()
	}
	// Only the full containment, in force, refuses every connect (any other mode word is the full one, above).
	tg.standInsOnly = mode == "landlock" || mode == "privileges" || err != nil
	results := escapeProbes(tg)
	results["contain"] = "ok"
	if err != nil {
		results["contain"] = err.Error()
	}
	// The TypeScript transform and the engine run inside the containment.
	js, _, err := prepareSource(context.Background(), "const n: number = 6 * 7; console.log(n)", "ts")
	results["typescript"] = strings.TrimSpace(js)
	if err != nil {
		results["typescript"] = err.Error()
	}
	engine, err := executor.New(hostfunc.NewRegistry(), executor.WithEngine(executor.EngineCompiler),
		executor.WithPrecompile(javascript.New()))
	if err != nil {
		results["engine"] = err.Error()
	} else {
		result := engine.Run(context.Background(), javascript.New(), "console.log(6 * 7)")
		results["engine"] = strings.TrimSpace(result.Output)
		if result.Error != nil {
			results["engine"] = result.Error.Error()
		}
		_ = engine.Close()
	}
	report(results, "")
}

// TestPtracePeerHelper is a host process outside the containment that allows
// any process of its user to trace it. FROSTLINE_GORU_PEER=1 ends it when stdin
// closes; =hold keeps it until its parent dies.
func TestPtracePeerHelper(t *testing.T) {
	mode := os.Getenv("FROSTLINE_GORU_PEER")
	if mode == "" {
		t.Skip("peer child only")
	}
	_ = unix.Prctl(unix.PR_SET_PDEATHSIG, uintptr(unix.SIGKILL), 0, 0, 0)
	_ = unix.Prctl(unix.PR_SET_PTRACER, ^uintptr(0), 0, 0, 0)
	signal.Ignore(unix.SIGURG)
	_, _ = os.Stdout.WriteString("ready\n")
	if mode == "hold" {
		select {}
	}
	_, _ = io.Copy(io.Discard, os.Stdin)
}
