package main

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"syscall"
	"testing"
	"time"
	"unsafe"

	"github.com/caffeineduck/goru/executor"
	"github.com/caffeineduck/goru/hostfunc"
	"github.com/caffeineduck/goru/language/javascript"
	"golang.org/x/sys/unix"
)

const probeEnv = "FROSTLINE_GORU_CONTAIN_PROBE"

func probe(results map[string]string, name string, err error) {
	if err == nil {
		results[name] = "allowed"
	} else {
		results[name] = err.Error()
	}
}

// TestContainHelper runs only as the child of TestContainmentDeniesHostAccess.
func TestContainHelper(t *testing.T) {
	if os.Getenv(probeEnv) != "1" {
		t.Skip("containment probe child only")
	}
	// A thread that exists before containment must be contained as well.
	early := make(chan func() error)
	earlyResult := make(chan error)
	go func() {
		runtime.LockOSThread()
		for fn := range early {
			earlyResult <- fn()
		}
	}()
	early <- func() error { return nil }
	<-earlyResult

	results := map[string]string{}
	if err := contain(); err != nil {
		results["contain"] = err.Error()
	} else {
		results["contain"] = "ok"
	}
	_, err := os.ReadFile("/etc/passwd")
	probe(results, "read", err)
	early <- func() error { _, err := os.ReadFile("/etc/hostname"); return err }
	probe(results, "read-early-thread", <-earlyResult)
	_, err = os.ReadDir("/")
	probe(results, "list", err)
	probe(results, "write", os.WriteFile(os.Getenv("PROBE_DIR")+"/written", []byte("x"), 0o600))
	fd, err := unix.Socket(unix.AF_INET, unix.SOCK_STREAM, 0)
	if err == nil {
		unix.Close(fd)
	}
	probe(results, "socket-inet", err)
	fd, err = unix.Socket(unix.AF_UNIX, unix.SOCK_STREAM, 0)
	if err == nil {
		unix.Close(fd)
	}
	probe(results, "socket-unix", err)
	_, err = unix.Socketpair(unix.AF_UNIX, unix.SOCK_STREAM, 0)
	probe(results, "socketpair", err)
	probe(results, "kill-parent", unix.Kill(os.Getppid(), 0))
	probe(results, "tgkill-parent", unix.Tgkill(os.Getppid(), os.Getppid(), 0))
	probe(results, "unshare", unix.Unshare(unix.CLONE_NEWUSER))
	probe(results, "kill-self", unix.Kill(os.Getpid(), 0))

	// The TypeScript transform runs inside the containment (no subprocess, no exec).
	js, _, err := prepareSource(context.Background(), "const n: number = 6 * 7; console.log(n)", "ts")
	if err != nil {
		results["typescript"] = err.Error()
	} else {
		results["typescript"] = strings.TrimSpace(js)
	}

	// goru re-review finding 1: metadata Landlock cannot mediate, and new processes.
	fixture := os.Getenv("PROBE_FIXTURE")
	probe(results, "chmod", os.Chmod(fixture, 0o777))
	probe(results, "chown", os.Chown(fixture, os.Getuid(), os.Getgid()))
	probe(results, "utimes", os.Chtimes(fixture, time.Unix(1, 0), time.Unix(1, 0)))
	probe(results, "truncate", os.Truncate(fixture, 0))
	if os.Getenv("PROBE_XATTR") == "1" {
		probe(results, "setxattr", unix.Setxattr(fixture, "user.frostline_probe", []byte("x"), 0))
		probe(results, "removexattr", unix.Removexattr(fixture, "user.frostline_keep"))
	}
	path, _ := unix.BytePtrFromString(fixture)
	dirfd := unix.AT_FDCWD
	_, _, errno := unix.RawSyscall6(452, uintptr(dirfd), uintptr(unsafe.Pointer(path)), 0o777, 0, 0, 0) // fchmodat2
	if errno == 0 {
		probe(results, "fchmodat2", nil)
	} else {
		results["fchmodat2"] = errno.Error()
	}
	// A process (no CLONE_THREAD): the child, if one is made, exits at once.
	var pid uintptr
	pid, _, errno = unix.RawSyscall6(unix.SYS_CLONE, uintptr(unix.SIGCHLD), 0, 0, 0, 0, 0)
	if errno == 0 && pid == 0 {
		unix.RawSyscall(unix.SYS_EXIT_GROUP, 0, 0, 0)
	}
	if errno == 0 {
		probe(results, "clone-process", nil)
	} else {
		results["clone-process"] = errno.Error()
	}
	// A goroutine on a new OS thread still starts (the runtime's clone).
	threaded := make(chan bool)
	go func() { runtime.LockOSThread(); threaded <- true }()
	if <-threaded {
		results["new-thread"] = "allowed"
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
		engine.Close()
	}
	// Last: a successful exec would replace this process before it reports.
	results["exec"] = "allowed"
	json.NewEncoder(os.Stdout).Encode(results)
	os.Stdout.Sync()
	err = syscall.Exec("/bin/true", []string{"true"}, nil)
	results["exec"] = err.Error()
	json.NewEncoder(os.Stdout).Encode(results)
}

func TestContainmentDeniesHostAccess(t *testing.T) {
	cmd := exec.Command(os.Args[0], "-test.run=^TestContainHelper$", "-test.v=false")
	dir := t.TempDir()
	fixture := dir + "/fixture"
	if err := os.WriteFile(fixture, []byte("keep"), 0o600); err != nil {
		t.Fatal(err)
	}
	stamp := time.Unix(1700000000, 0)
	os.Chtimes(fixture, stamp, stamp)
	xattr := "0"
	if unix.Setxattr(fixture, "user.frostline_keep", []byte("k"), 0) == nil {
		xattr = "1"
	}
	cmd.Env = append(os.Environ(), probeEnv+"=1", "PROBE_DIR="+dir, "PROBE_FIXTURE="+fixture, "PROBE_XATTR="+xattr)
	out, err := cmd.Output()
	if err != nil {
		t.Fatalf("probe child failed: %v\n%s", err, out)
	}
	var results map[string]string
	lines := strings.Split(strings.TrimSpace(string(out)), "\n")
	line := lines[0]
	if len(lines) > 1 {
		line = lines[1]
	}
	if err := json.Unmarshal([]byte(line), &results); err != nil {
		t.Fatalf("probe output %q: %v", out, err)
	}
	if results["contain"] != "ok" {
		t.Fatalf("containment failed: %v", results)
	}
	for _, name := range []string{"read", "read-early-thread", "list", "write", "socket-inet", "socket-unix",
		"socketpair", "exec", "kill-parent", "tgkill-parent", "unshare"} {
		if results[name] == "allowed" || results[name] == "" {
			t.Errorf("%s was not denied: %v", name, results)
		}
	}
	denied := []string{"chmod", "chown", "utimes", "truncate", "fchmodat2", "clone-process"}
	if xattr == "1" {
		denied = append(denied, "setxattr", "removexattr")
	} else {
		t.Log("no user xattrs on the test filesystem: xattr probes skipped")
	}
	for _, name := range denied {
		if results[name] == "allowed" || results[name] == "" {
			t.Errorf("%s was not denied: %v", name, results)
		}
	}
	if results["fchmodat2"] != unix.ENOSYS.Error() {
		t.Errorf("a system call newer than the policy did not answer ENOSYS: %v", results["fchmodat2"])
	}
	if info, err := os.Stat(fixture); err != nil || info.Mode().Perm() != 0o600 || info.Size() != 4 || !info.ModTime().Equal(stamp) {
		t.Errorf("contained metadata change reached the fixture: %v %v", info, err)
	}
	if xattr == "1" {
		if _, err := unix.Getxattr(fixture, "user.frostline_keep", make([]byte, 8)); err != nil {
			t.Errorf("contained removexattr reached the fixture: %v", err)
		}
		if _, err := unix.Getxattr(fixture, "user.frostline_probe", make([]byte, 8)); err == nil {
			t.Error("contained setxattr reached the fixture")
		}
	}
	if results["new-thread"] != "allowed" {
		t.Errorf("the Go runtime could not start a thread: %v", results)
	}
	if results["kill-self"] != "allowed" {
		t.Errorf("the worker can no longer signal itself: %v", results["kill-self"])
	}
	if results["typescript"] != "const n = 6 * 7;\nconsole.log(n);" {
		t.Errorf("the TypeScript transform does not run under containment: %q", results["typescript"])
	}
	if results["engine"] != "42" {
		t.Errorf("the engine does not run under containment: %v", results["engine"])
	}
	if _, err := os.Stat(dir + "/written"); !errors.Is(err, os.ErrNotExist) {
		t.Errorf("contained write reached the filesystem: %v", err)
	}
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
	if last := filter[len(filter)-1]; last.Code != bpfRet|bpfK || last.K != unix.SECCOMP_RET_ALLOW {
		t.Fatalf("program does not end in the default action: %+v", last)
	}
}
