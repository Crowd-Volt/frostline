package typecheck

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"syscall"
	"time"
	"unsafe"

	"golang.org/x/sys/unix"
)

const systemdRun = "/usr/bin/systemd-run"

// The compiler's own limits, apart from the script worker's. MEASURED: a check of a 150-line script needs about 26 MiB.
var scopeProperties = []string{"MemoryMax=512M", "MemorySwapMax=0", "TasksMax=64", "CPUQuota=200%", "RuntimeMaxSec=5", "OOMPolicy=kill"}

var digest = regexp.MustCompile(`^[0-9a-f]{64}$`)

var (
	errPin    = errors.New("the checker does not match the kit's pin")
	errLoud   = errors.New("the checker said too much")
	errKilled = errors.New("the checker was killed")
	errJail   = errors.New("the checker did not start")
)

// verified opens the compiler and checks the very file it will execute against the pin.
func (p *Pinned) verified() (file *os.File, err error) {
	pin, err := os.ReadFile(p.Folder + ".sha256") // #nosec G304 -- the kit's own pin
	if err != nil {
		return nil, fmt.Errorf("the checker's pin: %w", err)
	}
	want := strings.TrimSpace(string(pin))
	if !digest.MatchString(want) {
		return nil, fmt.Errorf("%w: the pin is not a digest", errPin)
	}
	file, err = os.OpenFile(filepath.Join(p.Folder, "tsc"), os.O_RDONLY|syscall.O_NOFOLLOW, 0) // #nosec G304 -- the kit's compiler
	if err != nil {
		return nil, fmt.Errorf("the checker: %w", err)
	}
	defer func() {
		if err != nil {
			err = errors.Join(err, file.Close())
		}
	}()
	info, err := file.Stat()
	if err != nil {
		return file, fmt.Errorf("the checker: %w", err)
	}
	if !info.Mode().IsRegular() || info.Mode().Perm()&0o111 == 0 {
		return file, fmt.Errorf("%w: not a regular executable", errPin)
	}
	sum := sha256.New()
	if _, err = io.Copy(sum, file); err != nil {
		return file, fmt.Errorf("read the checker: %w", err)
	}
	if hex.EncodeToString(sum.Sum(nil)) != want {
		return file, errPin
	}
	return file, nil
}

// Run runs the verified compiler on args in folder.
func (p *Pinned) Run(ctx context.Context, folder string, args []string) (output []byte, status int, err error) {
	compiler, err := p.verified()
	if err != nil {
		return nil, 0, err
	}
	defer func() { err = errors.Join(err, compiler.Close()) }()
	argv := append([]string{p.Self, p.Jail, p.Folder, folder, "/proc/self/fd/3"}, args...)
	if !p.Unscoped {
		var unit [8]byte
		if _, err = rand.Read(unit[:]); err != nil {
			return nil, 0, fmt.Errorf("name the checker's scope: %w", err)
		}
		scope := []string{systemdRun, "--user", "--scope", "--quiet", "--collect", "--unit", "frostline-tc-" + hex.EncodeToString(unit[:])}
		for _, property := range scopeProperties {
			scope = append(scope, "-p", property)
		}
		argv = append(append(scope, "--"), argv...)
	}
	command := exec.CommandContext(ctx, argv[0], argv[1:]...) // #nosec G204 -- the front, the kit's compiler and fixed options
	command.Dir = folder
	command.Env = p.Env
	command.ExtraFiles = []*os.File{compiler} // descriptor 3
	command.SysProcAttr = &syscall.SysProcAttr{Setpgid: true, Pdeathsig: syscall.SIGKILL}
	command.Cancel = func() error { return syscall.Kill(-command.Process.Pid, syscall.SIGKILL) }
	command.WaitDelay = 500 * time.Millisecond
	stdout, stderr := &capped{limit: maxOutput}, &capped{limit: 4 << 10}
	command.Stdout, command.Stderr = stdout, stderr
	runtime.LockOSThread() // Pdeathsig follows the thread that started the child
	defer runtime.UnlockOSThread()
	failed := command.Run()
	var exited *exec.ExitError
	switch {
	case ctx.Err() != nil:
		return nil, 0, fmt.Errorf("the checker ran past %s: %w", Wall, ctx.Err())
	case stdout.over:
		return nil, 0, errLoud
	case errors.As(failed, &exited):
		status = exited.ExitCode()
	case failed != nil:
		return nil, 0, fmt.Errorf("start the checker: %w", failed)
	}
	if status < 0 {
		return nil, status, errKilled
	}
	if status > 2 || stdout.kept.Len() == 0 && stderr.kept.Len() > 0 && status != 0 {
		said, _, _ := strings.Cut(strings.TrimSpace(stderr.kept.String()), "\n")
		return nil, status, fmt.Errorf("%w (status %d): %s", errJail, status, clip(said, 150))
	}
	return stdout.kept.Bytes(), status, nil
}

const compilerCPUSeconds = 4

// Jail confines this process to the compiler's folder (read and execute) and the check folder (read), with no sockets and,
// on Landlock ABI 6, no signals or abstract unix sockets outside itself, and becomes the compiler. argv is COMPILER_FOLDER CHECK_FOLDER EXECUTABLE ARG...
//
// The compiler is given --noResolve, yet it still opens the package.json of any folder a script names in an import()
// (MEASURED, TypeScript 7.0.2), so the flag alone does not keep it to the files it is given. Without Landlock it does not
// start.
func Jail(argv []string) error {
	if len(argv) < 3 {
		return fmt.Errorf("%w: it takes COMPILER_FOLDER CHECK_FOLDER EXECUTABLE and the compiler's arguments", errJail)
	}
	// Landlock and no_new_privs hold for this thread, and the program it executes keeps them.
	runtime.LockOSThread()
	if err := contain(argv[0], argv[1]); err != nil {
		return err
	}
	if err := unix.Setrlimit(unix.RLIMIT_CPU, &unix.Rlimit{Cur: compilerCPUSeconds, Max: compilerCPUSeconds}); err != nil {
		return fmt.Errorf("limit the checker's CPU: %w", err)
	}
	environment := []string{"GOMAXPROCS=2", "GOMEMLIMIT=384MiB", "GODEBUG=containermaxprocs=0,updatemaxprocs=0"}
	return fmt.Errorf("execute the checker: %w", unix.Exec(argv[2], argv[2:], environment)) // #nosec G204 -- the verified compiler
}

// contain applies a Landlock ruleset that handles every filesystem right the kernel knows and grants the two folders, and
// the seccomp filter that refuses sockets.
func contain(compilerFolder, checkFolder string) (err error) {
	abi, _, errno := unix.Syscall(unix.SYS_LANDLOCK_CREATE_RULESET, 0, 0, unix.LANDLOCK_CREATE_RULESET_VERSION)
	if errno != 0 {
		return fmt.Errorf("%w: Landlock is unavailable: %w", errJail, errno)
	}
	attr := unix.LandlockRulesetAttr{Access_fs: 1<<13 - 1} // execute .. make_sym (ABI 1)
	size := uintptr(8)
	if abi >= 2 {
		attr.Access_fs |= unix.LANDLOCK_ACCESS_FS_REFER
	}
	if abi >= 3 {
		attr.Access_fs |= unix.LANDLOCK_ACCESS_FS_TRUNCATE
	}
	if abi >= 4 {
		attr.Access_net, size = unix.LANDLOCK_ACCESS_NET_BIND_TCP|unix.LANDLOCK_ACCESS_NET_CONNECT_TCP, 16
	}
	if abi >= 5 {
		attr.Access_fs |= unix.LANDLOCK_ACCESS_FS_IOCTL_DEV
	}
	if abi >= 6 {
		attr.Scoped, size = unix.LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET|unix.LANDLOCK_SCOPE_SIGNAL, 24
	}
	ruleset, _, errno := unix.Syscall(unix.SYS_LANDLOCK_CREATE_RULESET, uintptr(unsafe.Pointer(&attr)), size, 0) // #nosec G103
	if errno != 0 {
		return fmt.Errorf("%w: Landlock ruleset: %w", errJail, errno)
	}
	defer func() { err = errors.Join(err, unix.Close(int(ruleset))) }()
	for _, grant := range []struct {
		folder string
		rights uint64
	}{
		{compilerFolder, unix.LANDLOCK_ACCESS_FS_EXECUTE | unix.LANDLOCK_ACCESS_FS_READ_FILE | unix.LANDLOCK_ACCESS_FS_READ_DIR},
		{checkFolder, unix.LANDLOCK_ACCESS_FS_READ_FILE | unix.LANDLOCK_ACCESS_FS_READ_DIR},
	} {
		if failed := allow(ruleset, grant.folder, grant.rights); failed != nil {
			return failed
		}
	}
	if err = unix.Prctl(unix.PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0); err != nil {
		return fmt.Errorf("%w: no_new_privs: %w", errJail, err)
	}
	if _, _, errno = unix.Syscall(unix.SYS_LANDLOCK_RESTRICT_SELF, ruleset, 0, 0); errno != 0 {
		return fmt.Errorf("%w: Landlock restrict: %w", errJail, errno)
	}
	return refuseSockets()
}

// audit is the architecture a seccomp filter must see, by GOARCH.
var audit = map[string]uint32{"amd64": unix.AUDIT_ARCH_X86_64, "arm64": unix.AUDIT_ARCH_AARCH64} //nolint:gochecknoglobals // a constant table

// refuseSockets installs a seccomp filter that refuses socket(2), because Landlock has no UDP right, io_uring, which opens
// sockets without it, and every call of another architecture's table. The compiler needs none of them.
func refuseSockets() error {
	arch, known := audit[runtime.GOARCH]
	if !known {
		return fmt.Errorf("%w: no seccomp filter for %s", errJail, runtime.GOARCH)
	}
	const (
		number, architecture = 0, 4       // offsets in struct seccomp_data
		foreign              = 0x40000000 // x32's numbers on x86_64; no native call reaches it
		load                 = unix.BPF_LD | unix.BPF_W | unix.BPF_ABS
		equal                = unix.BPF_JMP | unix.BPF_JEQ | unix.BPF_K
		atLeast              = unix.BPF_JMP | unix.BPF_JGE | unix.BPF_K
		answer               = unix.BPF_RET | unix.BPF_K
	)
	// every jump that is taken lands on the last instruction, the refusal
	filter := []unix.SockFilter{
		{Code: load, K: architecture},
		{Code: equal, K: arch, Jf: 5},
		{Code: load, K: number},
		{Code: atLeast, K: foreign, Jt: 3},
		{Code: equal, K: unix.SYS_SOCKET, Jt: 2},
		{Code: equal, K: unix.SYS_IO_URING_SETUP, Jt: 1},
		{Code: answer, K: unix.SECCOMP_RET_ALLOW},
		{Code: answer, K: unix.SECCOMP_RET_ERRNO | uint32(unix.EPERM)},
	}
	program := unix.SockFprog{Len: uint16(len(filter)), Filter: &filter[0]}                                                                             // #nosec G115 -- eight instructions
	thread, _, errno := unix.Syscall(unix.SYS_SECCOMP, unix.SECCOMP_SET_MODE_FILTER, unix.SECCOMP_FILTER_FLAG_TSYNC, uintptr(unsafe.Pointer(&program))) // #nosec G103
	if errno != 0 || thread != 0 {
		return fmt.Errorf("%w: seccomp: thread %d: %w", errJail, thread, errno)
	}
	return nil
}

func allow(ruleset uintptr, folder string, rights uint64) (err error) {
	parent, err := unix.Open(folder, unix.O_PATH|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if err != nil {
		return fmt.Errorf("%w: open %s: %w", errJail, folder, err)
	}
	defer func() { err = errors.Join(err, unix.Close(parent)) }()
	rule := unix.LandlockPathBeneathAttr{Allowed_access: rights, Parent_fd: int32(parent)} // #nosec G115 -- a descriptor
	_, _, errno := unix.Syscall6(unix.SYS_LANDLOCK_ADD_RULE, ruleset, unix.LANDLOCK_RULE_PATH_BENEATH,
		uintptr(unsafe.Pointer(&rule)), 0, 0, 0) // #nosec G103
	if errno != 0 {
		return fmt.Errorf("%w: allow %s: %w", errJail, folder, errno)
	}
	return nil
}
