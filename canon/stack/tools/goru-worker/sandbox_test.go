package main

import (
	"bufio"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"
	"unsafe"

	"golang.org/x/sys/unix"
)

// hostTargets makes the host objects a probe child must not reach: a fixture
// folder with a file, an extended attribute and a symlink, listening abstract,
// pathname and TCP sockets, a System V segment and a message queue.
func hostTargets(t *testing.T) string {
	t.Helper()
	dir, err := os.MkdirTemp("", "frostline-escape-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	fixture := dir + "/fixture"
	if err := os.WriteFile(fixture, []byte("keep"), 0o600); err != nil {
		t.Fatal(err)
	}
	_ = os.Chtimes(fixture, time.Unix(1700000000, 0), time.Unix(1700000000, 0))
	_ = unix.Setxattr(fixture, "user.frostline_keep", []byte("k"), 0)
	_ = os.Symlink("/home/frostline-secret-target", dir+"/link")
	// Both Unix stand-ins are named after the folder, and the TCP one's port is written in it: how the probe knows them.
	for _, spec := range [][2]string{{"unix", "@frostline-probe-" + filepath.Base(dir)}, {"unix", dir + "/core.sock"}, {"tcp", "127.0.0.1:0"}} {
		l, err := net.Listen(spec[0], spec[1])
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = l.Close() })
		if spec[0] == "tcp" {
			port := strconv.Itoa(l.Addr().(*net.TCPAddr).Port)
			if err := os.WriteFile(dir+"/tcp-port", []byte(port), 0o600); err != nil {
				t.Fatal(err)
			}
		}
	}
	shm, err := unix.SysvShmGet(unix.IPC_PRIVATE, 4096, unix.IPC_CREAT|0o600)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _, _ = unix.SysvShmCtl(shm, unix.IPC_RMID, nil) })
	mq := filepath.Base(dir) // the probe derives the queue's name from the folder
	fd, _, errno := unix.RawSyscall6(unix.SYS_MQ_OPEN, cString(mq), unix.O_CREAT|unix.O_RDWR, 0o600, 0, 0, 0)
	if errno == 0 {
		t.Cleanup(func() { _ = unix.Close(int(fd)); _, _, _ = unix.RawSyscall(unix.SYS_MQ_UNLINK, cString(mq), 0, 0) })
	}
	return dir
}

// runProbe runs the probe child; inspect (if given) runs while the contained
// child is still alive, with its process ID.
func runProbe(t *testing.T, dir string, inspect func(pid int), env ...string) map[string]string {
	t.Helper()
	cmd := exec.Command(os.Args[0], "-test.run=^TestContainHelper$", "-test.v=false")
	cmd.Env = append(os.Environ(), append([]string{probeEnv + "=1", "PROBE_DIR=" + dir}, env...)...)
	if inspect != nil {
		cmd.Env = append(cmd.Env, "PROBE_HOLD=1")
	}
	stdin, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	var stderr strings.Builder
	cmd.Stderr = &stderr
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	reader := bufio.NewReader(stdout)
	first, _ := reader.ReadString('\n')
	if inspect != nil {
		inspect(cmd.Process.Pid)
	}
	_ = stdin.Close()
	rest, _ := io.ReadAll(reader)
	if err := cmd.Wait(); err != nil {
		t.Fatalf("probe child failed: %v\n%s%s\n%s", err, first, rest, stderr.String())
	}
	line := ""
	for _, row := range strings.Split(first+string(rest), "\n") {
		if strings.HasPrefix(row, "{") {
			line = row // the last report wins (after the exec probe)
		}
	}
	var results map[string]string
	if err := json.Unmarshal([]byte(line), &results); err != nil {
		t.Fatalf("probe output %q: %v", first+string(rest), err)
	}
	if results["contain"] != "ok" {
		t.Fatalf("containment failed: %v", results)
	}
	return results
}

func expectDenied(t *testing.T, results map[string]string, names ...string) {
	t.Helper()
	for _, name := range names {
		if results[name] == "allowed" || results[name] == "" {
			t.Errorf("%s was not denied: %q", name, results[name])
		}
	}
}

func expectAllowed(t *testing.T, results map[string]string, names ...string) {
	t.Helper()
	for _, name := range names {
		if results[name] != "allowed" {
			t.Errorf("%s was denied: %q", name, results[name])
		}
	}
}

// containedAllowed are the only probes the full containment lets through: the
// worker signalling itself, reading its own CPU mask, and starting threads.
var containedAllowed = []string{"kill-self", "affinity-self", "new-thread"}

// containedFacts are reports, not attempts.
var containedFacts = []string{"contain", "nnp", "dumpable", "nnp-at-start", "pdeathsig-at-start", "environ", "cwd",
	"engine", "typescript", "ioctl", "rlimit-core", "rlimit-data", "rlimit-nofile", "rlimit-cpu"}

// expectOnlySelf fails for every attempt the full containment let through.
func expectOnlySelf(t *testing.T, results map[string]string) {
	t.Helper()
	expectAllowed(t, results, containedAllowed...)
	for name, value := range results {
		if value == "allowed" && !slices.Contains(containedAllowed, name) && !slices.Contains(containedFacts, name) {
			t.Errorf("%s was not denied", name)
		}
	}
	for _, name := range []string{"read", "stat-proc-1", "statx-proc-peer", "readlink-proc-self-exe", "statfs-root",
		"chdir-etc", "sched_setattr-peer", "clear-pdeathsig", "personality", "sync", "io_setup", "ptrace-peer",
		"signal-peer", "unshare", "socket-inet", "bind-tcp", "exec"} {
		if _, ok := results[name]; !ok {
			t.Errorf("probe %s did not run", name)
		}
	}
	if results["ioctl"] != unix.ENOTTY.Error() {
		t.Errorf("ioctl answered %q, want ENOTTY", results["ioctl"])
	}
}

func TestContainmentDeniesHostAccess(t *testing.T) {
	dir := hostTargets(t)
	var outside error
	results := runProbe(t, dir, func(pid int) {
		// Not dumpable: another process of the same user cannot read it.
		_, outside = os.ReadFile("/proc/" + strconv.Itoa(pid) + "/environ")
	})
	if outside == nil {
		t.Error("a same-user process read the contained worker's /proc environ")
	}
	expectOnlySelf(t, results)
	if results["connect-unix:"+dir+"/core.sock"] == "" || results["listxattr-fixture"] == "" {
		t.Errorf("the probe did not find the host targets: %v", results)
	}
	if results["nnp"] != "1" || results["dumpable"] != "0" {
		t.Errorf("no_new_privs %q, dumpable %q", results["nnp"], results["dumpable"])
	}
	if results["fchmodat2"] != unix.ENOSYS.Error() {
		t.Errorf("a system call newer than the policy did not answer ENOSYS: %v", results["fchmodat2"])
	}
	if info, err := os.Stat(dir + "/fixture"); err != nil || info.Mode().Perm() != 0o600 || info.Size() != 4 ||
		!info.ModTime().Equal(time.Unix(1700000000, 0)) {
		t.Errorf("contained metadata change reached the fixture: %v %v", info, err)
	}
	if _, err := os.Stat(dir + "/written"); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("contained write reached the filesystem: %v", err)
	}
	if results["typescript"] != "const n = 6 * 7;\nconsole.log(n);" || results["engine"] != "42" {
		t.Errorf("the engine or the TypeScript transform does not run under containment: %q %q",
			results["engine"], results["typescript"])
	}
}

// Each layer holds on its own: Landlock alone denies files, TCP and ptrace on
// every accepted ABI, and signals and abstract sockets from ABI 6. On ABI 4 and
// 5 those two rest on seccomp alone (the documented degradation).
func TestLandlockAloneDeniesFilesTCPAndPtrace(t *testing.T) {
	abi, err := queryLandlockABI()
	if err != nil || abi < minLandlockABI {
		t.Skipf("kernel Landlock ABI %d: %v", abi, err)
	}
	dir := hostTargets(t)
	abstract := ""
	results := runProbe(t, dir, nil, "PROBE_MODE=landlock")
	for name := range results {
		if strings.HasPrefix(name, "connect-unix:@frostline-probe-") {
			abstract = name
		}
	}
	expectDenied(t, results, append([]string{"read", "read-early-thread", "list", "write", "bind-tcp", "ptrace-peer", "exec",
		"truncate"}, tcpProbes(t, results)...)...)
	if abi >= 6 {
		expectDenied(t, results, abstract, "signal-peer")
	}
	for _, fake := range []string{"4", "5"} {
		results = runProbe(t, dir, nil, "PROBE_MODE=landlock", "FROSTLINE_GORU_FAKE_ABI="+fake)
		expectDenied(t, results, append([]string{"read", "list", "write", "bind-tcp", "ptrace-peer"}, tcpProbes(t, results)...)...)
		expectAllowed(t, results, abstract, "signal-peer")
		expectOnlySelf(t, runProbe(t, dir, nil, "FROSTLINE_GORU_FAKE_ABI="+fake))
	}
}

// tcpProbes names every loopback TCP connect one probe run tried. A fully contained run tries each listener the box has (other
// tests and checks open and close their own while this one runs), so each run is judged by the ports it saw, never by an
// earlier run's.
func tcpProbes(t *testing.T, results map[string]string) []string {
	t.Helper()
	var names []string
	for name := range results {
		if strings.HasPrefix(name, "connect-tcp:") {
			names = append(names, name)
		}
	}
	if len(names) == 0 {
		t.Error("the probe saw no loopback TCP listener to connect to")
	}
	return names
}

func TestPrivilegesAloneMakeTheWorkerUndumpable(t *testing.T) {
	var outside error
	results := runProbe(t, hostTargets(t), func(pid int) {
		_, outside = os.ReadFile("/proc/" + strconv.Itoa(pid) + "/environ")
	}, "PROBE_MODE=privileges")
	if results["nnp"] != "1" || results["dumpable"] != "0" || outside == nil {
		t.Errorf("no_new_privs %q, dumpable %q, outside read %v", results["nnp"], results["dumpable"], outside)
	}
}

// With one layer alone the connects the layer does not cover are real. They go to the test's own listeners and to nobody
// else's: other suites of the same box listen while this one runs. The bystanders here are such listeners, and the report
// names every address a run tried.
func TestOneLayerProbesConnectToTheirStandInsOnly(t *testing.T) {
	dir := hostTargets(t)
	port, err := os.ReadFile(dir + "/tcp-port")
	if err != nil {
		t.Fatal(err)
	}
	own := []string{"connect-tcp:" + string(port), "connect-unix:" + dir + "/core.sock", "connect-unix:@frostline-probe-" + filepath.Base(dir)}
	slices.Sort(own)
	bystander := "@fl-bystander-" + filepath.Base(dir)[len("frostline-escape-"):]
	bystanderTCP := ""
	for _, spec := range [][2]string{{"unix", bystander}, {"tcp", "127.0.0.1:0"}} {
		l, err := net.Listen(spec[0], spec[1])
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = l.Close() })
		if addr, ok := l.Addr().(*net.TCPAddr); ok {
			bystanderTCP = "connect-tcp:" + strconv.Itoa(addr.Port)
		}
	}
	layers := [][]string{{"PROBE_MODE=privileges"}}
	if abi, err := queryLandlockABI(); err == nil && abi >= minLandlockABI {
		layers = append(layers, []string{"PROBE_MODE=landlock"}, []string{"PROBE_MODE=landlock", "FROSTLINE_GORU_FAKE_ABI=4"})
	}
	for _, env := range layers {
		var tried []string
		for name := range runProbe(t, dir, nil, env...) {
			if strings.HasPrefix(name, "connect-unix:") || strings.HasPrefix(name, "connect-tcp:") {
				tried = append(tried, name)
			}
		}
		slices.Sort(tried)
		if !slices.Equal(tried, own) {
			t.Errorf("%v tried %q, want the stand-ins %q", env, tried, own)
		}
	}
	// The full containment still tries every listener the box has, and refuses each.
	results := runProbe(t, dir, nil)
	if results["connect-unix:"+bystander] == "" || results[bystanderTCP] == "" {
		t.Error("the fully contained probe no longer tries the other listeners of the box")
	}
	expectOnlySelf(t, results)
}

// goru re-review finding 1: an old Landlock ABI refuses the worker before any
// restriction is applied, with a message that names the kernel requirement.
func TestAnOldLandlockABIRefusesTheWorker(t *testing.T) {
	saved := queryLandlockABI
	defer func() { queryLandlockABI = saved }()
	before := noNewPrivs(t)
	for _, abi := range []int{1, 2, 3} {
		queryLandlockABI = func() (int, error) { return abi, nil }
		err := contain()
		if err == nil || !strings.Contains(err.Error(), "needs ABI 4") || !strings.Contains(err.Error(), "Linux 6.7") {
			t.Errorf("ABI %d: %v", abi, err)
		}
	}
	queryLandlockABI = func() (int, error) { return 0, unix.EOPNOTSUPP }
	if err := contain(); err == nil || !strings.Contains(err.Error(), "Landlock is unavailable") ||
		!strings.Contains(err.Error(), "lsm=") {
		t.Errorf("no Landlock: %v", err)
	}
	if noNewPrivs(t) != before {
		t.Error("a refused containment changed the process")
	}
	for _, abi := range []int{4, 6, 7} {
		queryLandlockABI = func() (int, error) { return abi, nil }
		if got, err := landlockABI(); err != nil || got != abi {
			t.Errorf("ABI %d refused: %v", abi, err)
		}
	}
}

func noNewPrivs(t *testing.T) string {
	status, err := os.ReadFile("/proc/self/status")
	if err != nil {
		t.Fatal(err)
	}
	for _, line := range strings.Split(string(status), "\n") {
		if strings.HasPrefix(line, "NoNewPrivs:") {
			return line
		}
	}
	t.Fatal("no NoNewPrivs line")
	return ""
}

func TestSeccompFilterJumpsStayInBounds(t *testing.T) {
	filter := seccompFilter(1234)
	for i, ins := range filter {
		if ins.Code&0x07 == bpfJmp && i+1+int(max(ins.Jt, ins.Jf)) >= len(filter) {
			t.Fatalf("instruction %d jumps past the program", i)
		}
	}
	if last := filter[len(filter)-1]; last.Code != bpfRet|bpfK || last.K != unix.SECCOMP_RET_ERRNO|uint32(unix.EPERM) {
		t.Fatalf("program does not end in the default action: %+v", last)
	}
}

// evalFilter runs the classic BPF program the way the kernel does for one
// system call (seccomp_data: nr, arch, instruction pointer, six arguments).
func evalFilter(t *testing.T, prog []unix.SockFilter, arch, nr uint32, args ...uint64) uint32 {
	t.Helper()
	data := make([]byte, 64)
	binary.LittleEndian.PutUint32(data[0:], nr)
	binary.LittleEndian.PutUint32(data[4:], arch)
	for i, arg := range args {
		binary.LittleEndian.PutUint64(data[16+8*i:], arg)
	}
	var acc uint32
	for pc := 0; pc < len(prog); {
		ins := prog[pc]
		next := func(taken bool) {
			if taken {
				pc += 1 + int(ins.Jt)
			} else {
				pc += 1 + int(ins.Jf)
			}
		}
		switch ins.Code {
		case bpfLd | bpfW | bpfAbs:
			acc = binary.LittleEndian.Uint32(data[ins.K:])
			pc++
		case bpfJmp | bpfJeq | bpfK:
			next(acc == ins.K)
		case bpfJmp | bpfJge | bpfK:
			next(acc >= ins.K)
		case bpfJmp | bpfJset | bpfK:
			next(acc&ins.K != 0)
		case bpfRet | bpfK:
			return ins.K
		default:
			t.Fatalf("instruction %d: unknown code %#x", pc, ins.Code)
		}
	}
	t.Fatal("program fell off the end")
	return 0
}

// Every rule of the policy, against the program the worker loads.
func TestSeccompPolicyTable(t *testing.T) {
	const pid = 4321
	prog := seccompFilter(pid)
	allow := uint32(unix.SECCOMP_RET_ALLOW)
	eperm := uint32(unix.SECCOMP_RET_ERRNO | uint32(unix.EPERM))
	enosys := uint32(unix.SECCOMP_RET_ERRNO | uint32(unix.ENOSYS))
	enotty := uint32(unix.SECCOMP_RET_ERRNO | uint32(unix.ENOTTY))
	call := func(nr uintptr, args ...uint64) uint32 { return evalFilter(t, prog, nativeAudit, uint32(nr), args...) }
	// The unconditional allowlist is exactly this: widening it needs a review here.
	want := []uintptr{unix.SYS_READ, unix.SYS_WRITE, unix.SYS_CLOSE, unix.SYS_MMAP, unix.SYS_MUNMAP, unix.SYS_MPROTECT,
		unix.SYS_MADVISE, unix.SYS_FUTEX, unix.SYS_NANOSLEEP, unix.SYS_CLOCK_GETTIME, unix.SYS_SCHED_YIELD,
		unix.SYS_GETPID, unix.SYS_GETTID, unix.SYS_GETRANDOM, unix.SYS_RT_SIGRETURN, unix.SYS_RT_SIGPROCMASK,
		unix.SYS_SIGALTSTACK, unix.SYS_RESTART_SYSCALL, unix.SYS_EPOLL_PWAIT, unix.SYS_EPOLL_CTL, unix.SYS_EXIT,
		unix.SYS_EXIT_GROUP}
	got := slices.Clone(allowedSyscalls)
	slices.Sort(got)
	slices.Sort(want)
	if !slices.Equal(got, want) {
		t.Fatalf("the allowlist changed: %v, reviewed %v", got, want)
	}
	conditional := []uintptr{unix.SYS_CLONE, unix.SYS_CLONE3, unix.SYS_KILL, unix.SYS_TGKILL, unix.SYS_SCHED_GETAFFINITY,
		unix.SYS_PRLIMIT64, unix.SYS_PRCTL, unix.SYS_IOCTL}
	for nr := uintptr(0); nr < firstUnreviewedSyscall; nr++ {
		action := call(nr, 1, 1, 1) // another process's ID, a non-null pointer
		switch {
		case slices.Contains(want, nr):
			if action != allow {
				t.Errorf("allowed system call %d: action %#x", nr, action)
			}
		case slices.Contains(conditional, nr):
		case action != eperm:
			t.Errorf("system call %d: action %#x, want EPERM", nr, action)
		}
	}
	// The threats by name (a second net, and the reviewed categories).
	mustDeny := append([]uintptr{
		// paths, metadata and the host process table
		unix.SYS_OPENAT, unix.SYS_OPENAT2, unix.SYS_STATX, unix.SYS_FSTAT, unix.SYS_FACCESSAT, unix.SYS_FACCESSAT2,
		unix.SYS_READLINKAT, unix.SYS_GETXATTR, unix.SYS_LGETXATTR, unix.SYS_FGETXATTR, unix.SYS_LISTXATTR,
		unix.SYS_LLISTXATTR, unix.SYS_STATFS, unix.SYS_FSTATFS, unix.SYS_CHDIR, unix.SYS_FCHDIR, unix.SYS_CHROOT,
		unix.SYS_GETDENTS64, unix.SYS_GETCWD, unix.SYS_NAME_TO_HANDLE_AT, unix.SYS_OPEN_BY_HANDLE_AT,
		unix.SYS_FCHMODAT, unix.SYS_FCHOWNAT, unix.SYS_UTIMENSAT, unix.SYS_SETXATTR, unix.SYS_REMOVEXATTR,
		unix.SYS_TRUNCATE, unix.SYS_FTRUNCATE, unix.SYS_FALLOCATE, unix.SYS_UNLINKAT, unix.SYS_RENAMEAT2,
		unix.SYS_MKDIRAT, unix.SYS_LINKAT, unix.SYS_SYMLINKAT,
		// network
		unix.SYS_SOCKET, unix.SYS_SOCKETPAIR, unix.SYS_CONNECT, unix.SYS_BIND, unix.SYS_LISTEN, unix.SYS_ACCEPT4,
		unix.SYS_SENDMSG, unix.SYS_RECVMSG, unix.SYS_SENDTO, unix.SYS_RECVFROM, unix.SYS_GETSOCKOPT, unix.SYS_SETSOCKOPT,
		// processes, signals, tracing
		unix.SYS_EXECVE, unix.SYS_EXECVEAT, unix.SYS_WAIT4, unix.SYS_WAITID, unix.SYS_TKILL, unix.SYS_RT_SIGQUEUEINFO,
		unix.SYS_RT_TGSIGQUEUEINFO, unix.SYS_PIDFD_OPEN, unix.SYS_PIDFD_SEND_SIGNAL, unix.SYS_PIDFD_GETFD,
		unix.SYS_PTRACE, unix.SYS_PROCESS_VM_READV, unix.SYS_PROCESS_VM_WRITEV, unix.SYS_PROCESS_MADVISE,
		unix.SYS_PROCESS_MRELEASE, unix.SYS_KCMP, unix.SYS_SETPGID, unix.SYS_SETSID, unix.SYS_GETPGID, unix.SYS_GETSID,
		unix.SYS_GETPRIORITY, unix.SYS_SETPRIORITY, unix.SYS_IOPRIO_GET, unix.SYS_IOPRIO_SET, unix.SYS_CAPGET,
		unix.SYS_CAPSET, unix.SYS_GET_ROBUST_LIST, unix.SYS_SCHED_GETPARAM, unix.SYS_SCHED_SETPARAM,
		unix.SYS_SCHED_GETSCHEDULER, unix.SYS_SCHED_SETSCHEDULER, unix.SYS_SCHED_GETATTR, unix.SYS_SCHED_SETATTR,
		unix.SYS_SCHED_SETAFFINITY, unix.SYS_SCHED_RR_GET_INTERVAL, unix.SYS_MIGRATE_PAGES, unix.SYS_MOVE_PAGES,
		unix.SYS_SETRLIMIT, unix.SYS_SETUID, unix.SYS_SETGID, unix.SYS_SETGROUPS,
		// namespaces and mounts
		unix.SYS_UNSHARE, unix.SYS_SETNS, unix.SYS_MOUNT, unix.SYS_UMOUNT2, unix.SYS_PIVOT_ROOT, unix.SYS_OPEN_TREE,
		unix.SYS_MOVE_MOUNT, unix.SYS_FSOPEN, unix.SYS_FSCONFIG, unix.SYS_FSMOUNT, unix.SYS_FSPICK, unix.SYS_MOUNT_SETATTR,
		// IPC
		unix.SYS_SHMGET, unix.SYS_SHMAT, unix.SYS_SHMDT, unix.SYS_SHMCTL, unix.SYS_SEMGET, unix.SYS_SEMOP,
		unix.SYS_SEMTIMEDOP, unix.SYS_SEMCTL, unix.SYS_MSGGET, unix.SYS_MSGSND, unix.SYS_MSGRCV, unix.SYS_MSGCTL,
		unix.SYS_MQ_OPEN, unix.SYS_MQ_UNLINK, unix.SYS_MQ_TIMEDSEND, unix.SYS_MQ_TIMEDRECEIVE, unix.SYS_MQ_NOTIFY,
		unix.SYS_MQ_GETSETATTR,
		// kernel interfaces and new descriptors
		unix.SYS_BPF, unix.SYS_PERF_EVENT_OPEN, unix.SYS_IO_URING_SETUP, unix.SYS_IO_URING_ENTER,
		unix.SYS_IO_URING_REGISTER, unix.SYS_IO_SETUP, unix.SYS_IO_SUBMIT, unix.SYS_IO_GETEVENTS, unix.SYS_IO_CANCEL,
		unix.SYS_IO_DESTROY, unix.SYS_KEYCTL, unix.SYS_ADD_KEY, unix.SYS_REQUEST_KEY, unix.SYS_USERFAULTFD,
		unix.SYS_MEMFD_CREATE, unix.SYS_MEMFD_SECRET, unix.SYS_FANOTIFY_INIT, unix.SYS_INOTIFY_INIT1,
		unix.SYS_LANDLOCK_CREATE_RULESET, unix.SYS_LANDLOCK_ADD_RULE, unix.SYS_LANDLOCK_RESTRICT_SELF, unix.SYS_SECCOMP,
		unix.SYS_PERSONALITY, unix.SYS_SYNC, unix.SYS_SYNCFS, unix.SYS_MLOCK, unix.SYS_MLOCK2, unix.SYS_MLOCKALL,
		unix.SYS_PIPE2, unix.SYS_DUP, unix.SYS_DUP3, unix.SYS_FCNTL, unix.SYS_EPOLL_CREATE1, unix.SYS_EVENTFD2,
		unix.SYS_TIMERFD_CREATE, unix.SYS_SIGNALFD4, unix.SYS_RT_SIGACTION, unix.SYS_CLOSE_RANGE, unix.SYS_REBOOT,
		unix.SYS_INIT_MODULE, unix.SYS_KEXEC_LOAD, unix.SYS_ACCT, unix.SYS_SWAPON, unix.SYS_SETHOSTNAME,
	}, archMustDeny...)
	for _, nr := range mustDeny {
		if got := call(nr, pid, 0, 0); got != eperm {
			t.Errorf("system call %d: action %#x, want EPERM", nr, got)
		}
	}
	cases := []struct {
		name string
		nr   uintptr
		args []uint64
		want uint32
	}{
		{"kill self", unix.SYS_KILL, []uint64{pid, 9}, allow},
		{"kill other", unix.SYS_KILL, []uint64{1, 0}, eperm},
		{"kill process group", unix.SYS_KILL, []uint64{0, 9}, eperm},
		{"tgkill self", unix.SYS_TGKILL, []uint64{pid, pid + 1, 23}, allow},
		{"tgkill other", unix.SYS_TGKILL, []uint64{pid + 1, pid + 1, 23}, eperm},
		{"sched_getaffinity zero", unix.SYS_SCHED_GETAFFINITY, []uint64{0}, allow},
		{"sched_getaffinity self", unix.SYS_SCHED_GETAFFINITY, []uint64{pid}, allow},
		{"sched_getaffinity other", unix.SYS_SCHED_GETAFFINITY, []uint64{1}, eperm},
		{"prlimit64 read own", unix.SYS_PRLIMIT64, []uint64{0, 7, 0, 0xc000}, allow},
		{"prlimit64 read by pid", unix.SYS_PRLIMIT64, []uint64{pid, 7, 0, 0xc000}, allow},
		{"prlimit64 read other", unix.SYS_PRLIMIT64, []uint64{1, 7, 0, 0xc000}, eperm},
		{"prlimit64 set own", unix.SYS_PRLIMIT64, []uint64{0, 7, 0xc000, 0}, eperm},
		{"prlimit64 set, high half of the pointer", unix.SYS_PRLIMIT64, []uint64{0, 7, 1 << 32, 0}, eperm},
		{"prctl name a mapping", unix.SYS_PRCTL, []uint64{unix.PR_SET_VMA}, allow},
		{"prctl get no_new_privs", unix.SYS_PRCTL, []uint64{unix.PR_GET_NO_NEW_PRIVS}, allow},
		{"prctl get dumpable", unix.SYS_PRCTL, []uint64{unix.PR_GET_DUMPABLE}, allow},
		{"prctl get pdeathsig", unix.SYS_PRCTL, []uint64{unix.PR_GET_PDEATHSIG}, allow},
		{"prctl get seccomp", unix.SYS_PRCTL, []uint64{unix.PR_GET_SECCOMP}, allow},
		{"prctl set dumpable", unix.SYS_PRCTL, []uint64{unix.PR_SET_DUMPABLE, 1}, eperm},
		{"prctl set dumpable high bits", unix.SYS_PRCTL, []uint64{1<<32 | unix.PR_SET_DUMPABLE, 1}, eperm},
		{"prctl clear pdeathsig", unix.SYS_PRCTL, []uint64{unix.PR_SET_PDEATHSIG, 0}, eperm},
		{"prctl set ptracer", unix.SYS_PRCTL, []uint64{unix.PR_SET_PTRACER}, eperm},
		{"prctl set subreaper", unix.SYS_PRCTL, []uint64{unix.PR_SET_CHILD_SUBREAPER, 1}, eperm},
		{"prctl set timer slack", unix.SYS_PRCTL, []uint64{unix.PR_SET_TIMERSLACK, 1}, eperm},
		{"prctl set name", unix.SYS_PRCTL, []uint64{unix.PR_SET_NAME}, eperm},
		{"prctl set mm", unix.SYS_PRCTL, []uint64{unix.PR_SET_MM}, eperm},
		{"prctl set no_new_privs", unix.SYS_PRCTL, []uint64{unix.PR_SET_NO_NEW_PRIVS, 1}, eperm},
		{"ioctl", unix.SYS_IOCTL, []uint64{2, unix.TCGETS}, enotty},
		{"ioctl TIOCSTI", unix.SYS_IOCTL, []uint64{0, unix.TIOCSTI}, enotty},
		{"clone thread", unix.SYS_CLONE, []uint64{unix.CLONE_VM | unix.CLONE_FS | unix.CLONE_FILES |
			unix.CLONE_SIGHAND | unix.CLONE_SYSVSEM | unix.CLONE_THREAD}, allow},
		{"clone process", unix.SYS_CLONE, []uint64{uint64(unix.SIGCHLD)}, eperm},
		{"clone thread in a user namespace", unix.SYS_CLONE, []uint64{unix.CLONE_THREAD | unix.CLONE_NEWUSER}, eperm},
		{"clone thread in a network namespace", unix.SYS_CLONE, []uint64{unix.CLONE_THREAD | unix.CLONE_NEWNET}, eperm},
		{"clone3", unix.SYS_CLONE3, nil, enosys},
		{"first unreviewed number", firstUnreviewedSyscall, nil, enosys},
		{"later number", firstUnreviewedSyscall + 17, nil, enosys},
	}
	for _, c := range cases {
		if got := call(c.nr, c.args...); got != c.want {
			t.Errorf("%s: action %#x, want %#x", c.name, got, c.want)
		}
	}
	if got := evalFilter(t, prog, nativeAudit^1, unix.SYS_READ); got != unix.SECCOMP_RET_KILL_PROCESS {
		t.Errorf("a foreign architecture is not killed: %#x", got)
	}
	if runtime.GOARCH == "amd64" {
		if got := call(0x40000000 + unix.SYS_READ); got != eperm {
			t.Errorf("an x32 system call is not refused: %#x", got)
		}
	}
}

// TestCloseInheritedHelper runs only as the child of the test below. The parent
// passes descriptors through a real exec (fds 3 on, close-on-exec clear): an
// eventfd, an epoll, a timerfd and, where the kernel allows, an io_uring. The
// runtime poller is already started, as package initialization can start it.
func TestCloseInheritedHelper(t *testing.T) {
	if os.Getenv("FROSTLINE_GORU_CLOSE_PROBE") != "1" {
		t.Skip("close probe child only")
	}
	if r, w, err := os.Pipe(); err == nil {
		_ = r.Close()
		_ = w.Close()
	}
	var pipe [2]int
	_ = unix.Pipe2(pipe[:], 0)
	pair, _ := unix.Socketpair(unix.AF_UNIX, unix.SOCK_STREAM, 0)
	fds := map[string]int{"pipe": park(pipe[1]), "socket": park(pair[0])}
	for i, name := range strings.Split(os.Getenv("FROSTLINE_GORU_INHERITED"), ",") {
		if name != "" {
			fds[name] = 3 + i
		}
	}
	results := map[string]string{"close": fmt.Sprint(closeInherited())}
	for name, fd := range fds {
		_, err := unix.FcntlInt(uintptr(fd), unix.F_GETFD, 0)
		results[name] = fmt.Sprint(err)
	}
	fresh, _ := unix.Socketpair(unix.AF_UNIX, unix.SOCK_STREAM, 0)
	conn, err := net.FileConn(os.NewFile(uintptr(fresh[0]), "broker"))
	results["poller"] = fmt.Sprint(err)
	if conn != nil {
		_ = conn.Close()
	}
	line, _ := json.Marshal(results)
	_, _ = os.Stdout.Write(append(line, '\n'))
}

func TestCloseInheritedKeepsOnlyThePoller(t *testing.T) {
	var files []*os.File
	var names []string
	add := func(name string, fd int, err error) {
		if err != nil {
			t.Logf("%s unavailable here: %v", name, err)
			return
		}
		files = append(files, os.NewFile(uintptr(fd), name))
		names = append(names, name)
	}
	fd, err := unix.Eventfd(0, 0)
	add("eventfd", fd, err)
	fd, err = unix.EpollCreate1(0)
	add("epoll", fd, err)
	fd, err = unix.TimerfdCreate(unix.CLOCK_MONOTONIC, 0)
	add("timerfd", fd, err)
	var params [120]byte
	r1, _, errno := unix.RawSyscall(unix.SYS_IO_URING_SETUP, 1, uintptr(unsafe.Pointer(&params)), 0)
	if errno != 0 {
		add("io_uring", 0, errno)
	} else {
		add("io_uring", int(r1), nil)
	}
	defer func() {
		for _, f := range files {
			_ = f.Close()
		}
	}()
	if len(names) < 3 {
		t.Fatalf("too few anonymous descriptors to pass: %v", names)
	}
	cmd := exec.Command(os.Args[0], "-test.run=^TestCloseInheritedHelper$", "-test.v=false")
	cmd.Env = append(os.Environ(), "FROSTLINE_GORU_CLOSE_PROBE=1", "FROSTLINE_GORU_INHERITED="+strings.Join(names, ","))
	cmd.ExtraFiles = files
	out, err := cmd.Output()
	if err != nil {
		t.Fatalf("close probe failed: %v %s", err, out)
	}
	var results map[string]string
	if err := json.Unmarshal([]byte(strings.SplitN(string(out), "\n", 2)[0]), &results); err != nil {
		t.Fatalf("%q: %v", out, err)
	}
	want := map[string]string{"close": "<nil>", "poller": "<nil>", "pipe": unix.EBADF.Error(), "socket": unix.EBADF.Error()}
	for _, name := range names {
		want[name] = unix.EBADF.Error()
	}
	for k, v := range want {
		if results[k] != v {
			t.Errorf("%s: %q, want %q", k, results[k], v)
		}
	}
}

// Only the runtime's own poller is kept: an epoll or eventfd with close-on-exec.
func TestIsRuntimePoller(t *testing.T) {
	cloexec := unix.FD_CLOEXEC
	cases := []struct {
		link     string
		linkErr  error
		flags    int
		flagsErr error
		want     bool
	}{
		{"anon_inode:[eventpoll]", nil, cloexec, nil, true},
		{"anon_inode:[eventfd]", nil, cloexec, nil, true},
		{"anon_inode:[eventpoll]", nil, 0, nil, false}, // inherited across exec
		{"anon_inode:[eventfd]", nil, 0, nil, false},
		{"anon_inode:[eventpoll]", unix.ENOENT, cloexec, nil, false}, // unreadable link
		{"anon_inode:[eventfd]", nil, cloexec, unix.EBADF, false},    // unreadable flags
		{"anon_inode:[timerfd]", nil, cloexec, nil, false},
		{"anon_inode:[io_uring]", nil, cloexec, nil, false},
		{"anon_inode:[pidfd]", nil, cloexec, nil, false},
		{"anon_inode:[userfaultfd]", nil, cloexec, nil, false},
		{"anon_inode:[perf_event]", nil, cloexec, nil, false},
		{"anon_inode:[signalfd]", nil, cloexec, nil, false},
		{"socket:[1234]", nil, cloexec, nil, false},
		{"/memfd:anon_inode:[eventpoll] (deleted)", nil, cloexec, nil, false},
		{"", nil, cloexec, nil, false},
	}
	for _, c := range cases {
		if got := isRuntimePoller(c.link, c.linkErr, c.flags, c.flagsErr); got != c.want {
			t.Errorf("%q link err %v flags %#x flags err %v: %v, want %v", c.link, c.linkErr, c.flags, c.flagsErr, got, c.want)
		}
	}
}
