//go:build linux

package workspace

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"frostline/adapters/workspace/workspacetest"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

const identityMap = "         0          0 4294967295\n"

func TestFullIdentityMapsRequireBothCompleteKernelMaps(t *testing.T) {
	t.Parallel()
	for _, name := range []string{"uid_map", "gid_map"} {
		for _, data := range []string{"", "0 0 65536\n", "0 1 4294967295\n", identityMap + "\n", "0 0 invalid\n"} {
			t.Run(name+"/"+strconv.Quote(data), func(t *testing.T) {
				dir := t.TempDir()
				for _, mapName := range []string{"uid_map", "gid_map"} {
					must(t, os.WriteFile(filepath.Join(dir, mapName), []byte(identityMap), 0o600))
				}
				must(t, os.WriteFile(filepath.Join(dir, name), []byte(data), 0o600))
				if fullIdentityMaps(dir) {
					t.Fatal("accepted an incomplete namespace map")
				}
				must(t, os.Remove(filepath.Join(dir, name)))
				if fullIdentityMaps(dir) {
					t.Fatal("accepted a missing namespace map")
				}
			})
		}
	}
}

func TestMaskedPeerDoesNotFallBackWhenNamespaceLinkIsMissing(t *testing.T) {
	t.Parallel()
	proc := workspacetest.HostProc(t)
	peer := filepath.Join(proc, "123", "task", "123")
	must(t, os.MkdirAll(filepath.Join(peer, "ns"), 0o700))
	must(t, os.Symlink("mnt:[2]", filepath.Join(peer, "ns", "mnt")))
	must(t, os.WriteFile(filepath.Join(peer, "status"), []byte("Uid:\t1000 1000 1000 1000\n"), 0o600))
	must(t, os.WriteFile(filepath.Join(peer, "cgroup"), []byte("0::/user.slice/user-999.slice/user@999.service/app.slice/ios-linux-app-x.service\n"), 0o600))
	mounts := "24 1 0:19 / / rw - overlay overlay rw\n" +
		"25 24 0:20 / /state/core-io ro,nosuid,nodev,noexec - tmpfs frostline-nsguard ro\n"
	must(t, os.WriteFile(filepath.Join(peer, "mountinfo"), []byte(mounts), 0o600))
	for _, dir := range []string{peer, filepath.Join(proc, "self")} {
		for _, name := range []string{"uid_map", "gid_map"} {
			must(t, os.WriteFile(filepath.Join(dir, name), []byte(identityMap), 0o600))
		}
	}
	workspacetest.Cgroups(t, proc)
	if err := CheckNamespaces(proc, "/state/core-io", 1000, nil); !errors.Is(err, errUnmaskedCoreIO) {
		t.Fatalf("missing namespace link was treated as protected: %v", err)
	}
}

func TestPinnedThreadCannotMixReusedNames(t *testing.T) {
	t.Parallel()
	path := filepath.Join(t.TempDir(), "123")
	must(t, os.Mkdir(path, 0o700))
	must(t, os.WriteFile(filepath.Join(path, "status"), []byte("original"), 0o600))
	must(t, inspectPinnedThread(path, func(pinned string) error {
		must(t, os.Rename(path, path+".original"))
		must(t, os.Mkdir(path, 0o700))
		must(t, os.WriteFile(filepath.Join(path, "status"), []byte("replacement"), 0o600))
		got, err := os.ReadFile(filepath.Join(pinned, "status")) //nolint:gosec // fixed test file
		must(t, err)
		if string(got) != "original" {
			t.Fatalf("pinned read returned %q", got)
		}
		return nil
	}))
}

func TestPinnedThreadExitDuringInspectionIsIgnored(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	status := filepath.Join(dir, "status")
	must(t, os.WriteFile(status, []byte("original"), 0o600))
	must(t, inspectPinnedThread(dir, func(string) error {
		must(t, os.Remove(status))
		return errUnmaskedCoreIO
	}))
}

// TestDyingServiceProcessesAreNotUnmasked checks a service process that is
// being killed with the real kernel. A task that has run exit_task_namespaces
// but is not yet a zombie answers EINVAL to mountinfo while its State line
// still reads R, D or X; the canary's screenshot PATH hit that window (rc 125,
// "private caller I/O"). The children share this process's mount namespace,
// so every live answer is "protected" and a dying one must be too.
func TestDyingServiceProcessesAreNotUnmasked(t *testing.T) {
	if ready := os.Getenv("FROSTLINE_TEST_DYING_CHILD"); ready != "" {
		runDyingChild(ready)
		return
	}
	if testing.Short() {
		t.Skip("kills several processes with large memory")
	}
	hostNS, err := os.Readlink("/proc/self/ns/mnt")
	must(t, err)
	userNS, err := os.Readlink("/proc/self/ns/user")
	must(t, err)
	core := coreIOMountView{mountNS: hostNS, userNS: userNS}
	uid := strconv.Itoa(os.Geteuid())
	target := filepath.Join(t.TempDir(), "core-io")
	windows := 0
	for round := 0; round < 8; round++ {
		children := make([]*exec.Cmd, 0, 4)
		ready := t.TempDir()
		for index := range 4 {
			cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestDyingServiceProcessesAreNotUnmasked$") //nolint:gosec // re-executes this test binary
			cmd.Env = append(os.Environ(), "FROSTLINE_TEST_DYING_CHILD="+filepath.Join(ready, strconv.Itoa(index)))
			must(t, cmd.Start())
			children = append(children, cmd)
		}
		for index, cmd := range children {
			waitForChild(t, filepath.Join(ready, strconv.Itoa(index)), cmd.Process.Pid)
		}
		for _, cmd := range children {
			must(t, cmd.Process.Kill())
		}
		deadline := time.Now().Add(300 * time.Millisecond)
		for time.Now().Before(deadline) {
			for _, cmd := range children {
				group := fmt.Sprintf("/proc/%d/task", cmd.Process.Pid)
				tasks, listErr := os.ReadDir(group)
				if listErr != nil {
					continue
				}
				for _, task := range tasks {
					dir := filepath.Join(group, task.Name())
					if _, mountErr := os.ReadFile(filepath.Join(dir, "mountinfo")); errors.Is(mountErr, syscall.EINVAL) { //nolint:gosec // procfs entry of this test's child
						windows++
					}
					if checkErr := checkCoreIOProcess(dir, target, uid, &core); checkErr != nil {
						t.Fatalf("dying process %d task %s refused: %v", cmd.Process.Pid, task.Name(), checkErr)
					}
					if holdErr := holdUnlessEnded(dir, target, &core); holdErr != nil {
						t.Fatalf("dying process %d task %s: mount view refused: %v", cmd.Process.Pid, task.Name(), holdErr)
					}
				}
			}
		}
		for _, cmd := range children {
			_ = cmd.Wait()
		}
	}
	t.Logf("%d mountinfo reads answered EINVAL", windows)
}

// holdUnlessEnded is the mount view's own answer for a task, without
// excused(): a child here is not in a device cgroup, so excused() would pass
// any refusal and checkCoreIOProcess alone could not see the EINVAL window
// refused. Only a task that has ended (a zombie, or gone) may be refused.
func holdUnlessEnded(dir, target string, core *coreIOMountView) error {
	return inspectPinnedThread(dir, func(pinned string) error {
		err := core.hold(pinned, target)
		if err == nil {
			return nil
		}
		status, statusErr := os.ReadFile(filepath.Join(pinned, "status")) //nolint:gosec // procfs entry of this test's child
		if processGone(statusErr) || statusErr == nil && strings.HasPrefix(statusField(string(status), "State:"), "Z ") {
			return nil
		}
		return err
	})
}

// waitForChild waits for a child's ready file. A child that ends first is
// reported with how it ended, not waited on for the whole bound.
func waitForChild(t *testing.T, path string, pid int) {
	t.Helper()
	for deadline := time.Now().Add(20 * time.Second); time.Now().Before(deadline); time.Sleep(10 * time.Millisecond) {
		if _, err := os.Stat(path); err == nil {
			return
		}
		var status syscall.WaitStatus
		if got, _ := syscall.Wait4(pid, &status, syscall.WNOHANG, nil); got == pid {
			t.Fatalf("child %d ended before it was ready (exit %d, signal %v): %s", pid, status.ExitStatus(), status.Signal(), path)
		}
	}
	t.Fatalf("child did not start: %s", path)
}

// runDyingChild is a service process with enough memory and threads that its
// exit takes a while: populated pages, and one locked OS thread per goroutine.
// The pages are mapped outside the Go heap and populated by the kernel in one
// call. Touched one by one from a -race build, each write also faulted in its
// race shadow: about 600 MB of page faults per child, which took 0.3 to 16 s
// on a loaded check runner (12-10), past the 20 s start bound for four at once.
// Exit frees the same 192 MB of anonymous pages either way.
func runDyingChild(ready string) {
	memory, err := unix.Mmap(-1, 0, 192<<20, unix.PROT_READ|unix.PROT_WRITE, unix.MAP_PRIVATE|unix.MAP_ANONYMOUS)
	if err != nil {
		os.Exit(1)
	}
	if err := unix.Madvise(memory, unix.MADV_POPULATE_WRITE); err != nil { // Linux 5.14+
		os.Exit(1)
	}
	for range 12 {
		go func() {
			runtime.LockOSThread()
			select {}
		}()
	}
	if err := os.WriteFile(ready, nil, 0o600); err != nil {
		os.Exit(1)
	}
	time.Sleep(time.Minute)
	runtime.KeepAlive(memory)
}

func TestKernelMaskedResidentNamespaceAdmission(t *testing.T) {
	t.Parallel()
	if os.Getenv("FROSTLINE_TEST_BUILD_PARTIAL_NAMESPACE") == "1" {
		runRootBuiltPartialNamespace(t)
		return
	}
	resident := os.Getenv("FROSTLINE_TEST_MASKED_RESIDENT")
	if resident == "" || os.Geteuid() == 0 {
		t.Skip("requires a resident binary and a non-root scanner with sudo -n for the mount fixtures")
	}
	sandbox, err := os.MkdirTemp("/tmp", "flmask")
	must(t, err)
	t.Cleanup(func() { _ = os.RemoveAll(sandbox) })
	state, alias := filepath.Join(sandbox, "state"), filepath.Join(sandbox, "alias")
	target := filepath.Join(state, "core-io")
	must(t, os.MkdirAll(target, 0o700))
	must(t, os.Mkdir(alias, 0o700))
	must(t, os.Mkdir(filepath.Join(state, "resources"), 0o700))
	host := "/proc/self"
	mounts, err := os.ReadFile(filepath.Join(host, "mountinfo"))
	must(t, err)
	locations, ok := stateMountAt(mounts, state)
	if !ok {
		t.Fatal("missing host state mount")
	}
	mountNS, err := os.Readlink(filepath.Join(host, "ns", "mnt"))
	must(t, err)
	userNS, err := os.Readlink(filepath.Join(host, "ns", "user"))
	must(t, err)
	core := coreIOMountView{mounts: mounts, state: locations, mountNS: mountNS, userNS: userNS, initialMaps: fullIdentityMaps(host)}
	if !core.initialMaps {
		t.Skip("host service is not in the initial identity mapping")
	}

	uid, gid := strconv.Itoa(os.Getuid()), strconv.Itoa(os.Getgid())
	initial := []string{"sudo", "-n", "unshare", "--mount", "--propagation", "private"}
	child := []string{"unshare", "--map-root-user", "--mount", "--propagation", "private"}
	partial := []string{"sudo", "-n", "env", "FROSTLINE_TEST_BUILD_PARTIAL_NAMESPACE=1", os.Args[0],
		"-test.run=^TestKernelMaskedResidentNamespaceAdmission$", "--", uid, gid,
		"unshare", "--mount", "--propagation", "private"}
	for _, tc := range []struct {
		name              string
		command           []string
		init, mask, alias bool
		allow             bool
	}{
		{"initial", initial, true, true, false, true},
		{"runtime resource sibling", initial, true, true, false, true},
		{"unmasked", initial, true, false, false, false},
		{"alternate state mount", initial, true, true, true, false},
		{"service user namespace", child, false, true, false, false},
		{"root-created partial map", partial, false, true, false, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			peerDir, err := os.MkdirTemp(state, "peer")
			must(t, err)
			session := filepath.Join(peerDir, "session.json")
			frames := filepath.Join(peerDir, "frames")
			must(t, os.Mkdir(frames, 0o700))
			writeMaskFixtureJSON(t, session, map[string]any{"id": "test", "state": "ready", "t_up": 1.5, "frames": frames})
			record := filepath.Join(peerDir, "record.json")
			writeMaskFixtureJSON(t, record, map[string]any{
				"state": peerDir, "socket_root": peerDir, "key": "[\"test\",null,1.5,1]",
				"session_file": session, "sid": "test", "t_up": 1.5, "frames": frames,
				"screen_w": 402, "screen_h": 874, "app_scale": 3, "text_timeout_s": 2,
			})
			ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
			defer cancel()
			script := "set -eu\n"
			switch {
			case tc.name == "runtime resource sibling":
				script += "mount --bind \"$1/resources\" \"$2\"\nmount -o remount,bind,ro \"$2\"\n"
			case tc.alias:
				script += "mount --bind \"$1\" \"$2\"\n"
			case !tc.mask:
				// Distinguish a genuinely private unmasked mount table
				// from the pre-existing identical host table exemption.
				script += "mount -t tmpfs tmpfs \"$2\"\n"
			}
			if tc.mask {
				script += "mount -t tmpfs -o ro,nosuid,nodev,noexec,size=4k,nr_inodes=2,mode=555 frostline-nsguard \"$3\"\n"
			}
			script += "printf '%s\n' \"$$\"\nshift 3\nexec \"$@\""
			args := append(append([]string{}, tc.command[1:]...), "--", "sh", "-c", script, "fixture", state, alias, target)
			if tc.init {
				args = append(args, "setpriv", "--reuid="+uid, "--regid="+gid, "--clear-groups")
			}
			args = append(args, resident, "ctrl-serve")
			cmd := exec.CommandContext(ctx, tc.command[0], args...) //nolint:gosec // privileged, opt-in kernel fixture
			cmd.Stderr = os.Stderr
			stdin, err := cmd.StdinPipe()
			must(t, err)
			stdout, err := cmd.StdoutPipe()
			must(t, err)
			must(t, cmd.Start())
			defer func() { _ = stdin.Close(); _ = cmd.Wait() }()
			_, err = fmt.Fprintln(stdin, record)
			must(t, err)
			output := bufio.NewReader(stdout)
			pid, err := output.ReadString('\n')
			must(t, err)
			ready, err := output.ReadString('\n')
			if err != nil || ready != "ready\n" {
				t.Fatalf("resident readiness: %q %v", ready, err)
			}
			id := strings.TrimSpace(pid)
			dir := filepath.Join(string(os.PathSeparator), "proc", id, "task", id)
			if _, err = os.Readlink(filepath.Join(dir, "ns", "user")); tc.init && !errors.Is(err, syscall.EACCES) {
				t.Fatalf("expected nondumpable namespace, got %v", err)
			}
			peerMounts, err := os.ReadFile(filepath.Join(dir, "mountinfo")) //nolint:gosec // fixed procfs fixture entry
			must(t, err)
			if hasCoreIOMask(peerMounts, target) != tc.mask {
				t.Fatalf("fixture mask does not match expected state: %t", tc.mask)
			}
			if fullIdentityMaps(dir) != tc.init {
				t.Fatalf("fixture maps do not match the expected namespace: %t", tc.init)
			}
			got := checkCoreIOProcess(dir, target, uid, &core)
			if tc.allow && got != nil || !tc.allow && !errors.Is(got, errUnmaskedCoreIO) {
				t.Fatalf("allow=%t, got %v", tc.allow, got)
			}
			if tc.allow {
				unknownHost := core
				unknownHost.initialMaps = false
				if err := checkCoreIOProcess(dir, target, uid, &unknownHost); !errors.Is(err, errUnmaskedCoreIO) {
					t.Fatalf("fallback allowed without full core mappings: %v", err)
				}
			}
		})
	}
}

func runRootBuiltPartialNamespace(t *testing.T) {
	t.Helper()
	separator := slices.Index(os.Args, "--")
	if os.Geteuid() != 0 || separator < 0 || len(os.Args)-separator < 4 {
		t.Fatal("invalid privileged kernel fixture")
	}
	args := os.Args[separator+1:]
	uid, err := strconv.Atoi(args[0])
	must(t, err)
	gid, err := strconv.Atoi(args[1])
	must(t, err)
	cmd := exec.CommandContext(t.Context(), args[2], args[3:]...) //nolint:gosec // opt-in namespace fixture
	cmd.Stdin, cmd.Stdout, cmd.Stderr = os.Stdin, os.Stdout, os.Stderr
	cmd.SysProcAttr = &syscall.SysProcAttr{
		Cloneflags:  syscall.CLONE_NEWUSER,
		UidMappings: []syscall.SysProcIDMap{{ContainerID: 0, HostID: uid, Size: 2}},
		GidMappings: []syscall.SysProcIDMap{{ContainerID: 0, HostID: gid, Size: 2}},
		Credential:  &syscall.Credential{NoSetGroups: true},
	}
	must(t, cmd.Run())
}

func writeMaskFixtureJSON(t *testing.T, path string, value map[string]any) {
	t.Helper()
	data, err := json.Marshal(value)
	must(t, err)
	must(t, os.WriteFile(path, data, 0o600))
}

// A thread that exits while its cgroup's thread list is read is printed as 0 (MEASURED on lab 7, kernel 7.0: a quarter of
// reads under churn). Such a list must not refuse private staging (exit 22 under load): it is read again.
func TestAThreadListReadUnderChurnIsNotRefused(t *testing.T) {
	if os.Getenv(churnChildEnv) != "" {
		churnAndRead(t)
		return
	}
	// The churn must be this test's alone. Its own cgroup is the whole check's under pr_check, where every other test binary's
	// threads come and go too, so a 0 can be named in every read the check makes (12-14 and 12-15 release checks: "lists "0"
	// after 7 reads"; 8 copies in one scope on a pool runner: 8 of 24 refused, one copy alone: 10 of 10 taken). The test runs
	// again in a cgroup made for it, which holds its threads and nothing else.
	text, err := os.ReadFile("/proc/self/cgroup")
	own := statusField(string(text), "0::")
	if err != nil || !filepath.IsAbs(own) {
		t.Skipf("no unified cgroup: %v", err)
	}
	cgroup := "/sys/fs/cgroup" + filepath.Join(own, "churn-"+strconv.Itoa(os.Getpid()))
	if mkErr := os.Mkdir(cgroup, 0o755); mkErr != nil { //nolint:gosec // a child of this test process's own cgroup
		t.Skipf("cannot make a cgroup of its own for the churn: %v", mkErr)
	}
	defer func() { must(t, os.Remove(cgroup)) }() // the child has exited: the cgroup is empty
	dir, err := os.Open(cgroup)                   //nolint:gosec // the cgroup this test just made
	must(t, err)
	defer func() { _ = dir.Close() }()
	child := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestAThreadListReadUnderChurnIsNotRefused$", "-test.v") //nolint:gosec // the test binary itself
	child.Env = append(os.Environ(), churnChildEnv+"=1")
	child.SysProcAttr = &syscall.SysProcAttr{UseCgroupFD: true, CgroupFD: int(dir.Fd())} // born in it: no thread of it runs elsewhere
	out, err := child.CombinedOutput()
	switch {
	case err != nil && strings.Contains(string(out), "--- FAIL"):
		t.Fatalf("in a cgroup of its own:\n%s", out)
	case err != nil:
		t.Skipf("cannot start the test in a cgroup of its own: %v %s", err, out)
	case strings.Contains(string(out), "--- SKIP"):
		t.Skipf("in a cgroup of its own:\n%s", out)
	}
	t.Logf("in a cgroup of its own:\n%s", out)
}

const churnChildEnv = "FROSTLINE_TEST_CHURN_CHILD"

// churnAndRead starts and ends threads as fast as it can and reads its own cgroup's thread list meanwhile: a read that names an
// exiting thread 0 must still be taken by the check's own read of the list.
func churnAndRead(t *testing.T) {
	t.Helper()
	text, err := os.ReadFile("/proc/self/cgroup")
	own := statusField(string(text), "0::")
	list := "/sys/fs/cgroup" + filepath.Join(own, "cgroup.threads")
	if _, readErr := os.ReadFile(list); err != nil || !filepath.IsAbs(own) || readErr != nil { //nolint:gosec // this test process's own cgroup
		t.Skipf("no readable unified cgroup: %v %v", err, readErr)
	}
	ctx, stop := context.WithTimeout(context.Background(), 1500*time.Millisecond)
	defer stop()
	for range 4 {
		go func() {
			for ctx.Err() == nil {
				done := make(chan struct{})
				go func() { runtime.LockOSThread(); close(done) }() // the thread exits with its goroutine
				<-done
			}
		}()
	}
	reads, dirty := 0, 0
	for ; ctx.Err() == nil; reads++ {
		raw, err := os.ReadFile(list) //nolint:gosec // this test process's own cgroup
		if err != nil || !slices.Contains(strings.Fields(string(raw)), "0") {
			continue
		}
		dirty++ // the kernel named an exiting thread 0 in this read: the check's own read of the list must still take it
		if _, err := newMemberLists().read(list); err != nil {
			t.Fatalf("after read %d named a 0, the check refused the list: %v", reads, err)
		}
	}
	if dirty == 0 {
		t.Skipf("no read of %d named a 0 on this kernel and load", reads)
	}
	t.Logf("%d reads, %d named a 0", reads, dirty)
}

// The kernel facts procHides stands on: under hidepid=invisible a live non-dumpable
// process of the reader's own account is absent from /proc while a dumpable one is shown, the mount's gid= group shows both, and
// the mount line prints the options the check reads.
func TestKernelHidepidHidesANonDumpableProcessOfTheSameAccount(t *testing.T) {
	if mode := os.Getenv("FROSTLINE_TEST_HIDEPID_CHILD"); mode != "" {
		if mode == "nondumpable" {
			if err := ProtectProcess(); err != nil {
				t.Fatal(err)
			}
		}
		_, _ = os.Stdout.WriteString("ready\n")
		_, _ = bufio.NewReader(os.Stdin).ReadString('\n')
		return
	}
	if os.Geteuid() == 0 {
		t.Skip("a root reader sees every process")
	}
	if exec.CommandContext(t.Context(), "sudo", "-n", "true").Run() != nil {
		t.Skip("needs sudo -n to mount a procfs in a private mount namespace")
	}
	pids := map[string]int{}
	for _, mode := range []string{"dumpable", "nondumpable"} {
		child := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestKernelHidepidHidesANonDumpableProcessOfTheSameAccount$") //nolint:gosec // the test binary itself
		child.Env = append(os.Environ(), "FROSTLINE_TEST_HIDEPID_CHILD="+mode)
		stdin, err := child.StdinPipe()
		must(t, err)
		stdout, err := child.StdoutPipe()
		must(t, err)
		must(t, child.Start())
		t.Cleanup(func() { _ = stdin.Close(); _ = child.Wait() })
		if line, readErr := bufio.NewReader(stdout).ReadString('\n'); readErr != nil || line != "ready\n" {
			t.Fatalf("%s child: %q %v", mode, line, readErr)
		}
		pids[mode] = child.Process.Pid
	}
	dir, group := t.TempDir(), unusedGroup(t)
	// $1 mount point, $2 gid= group, $3 uid, $4 gid, $5 dumpable pid, $6 non-dumpable pid.
	const script = `set -e
mount -t proc -o hidepid=invisible,gid="$2" proc "$1"
grep " $1 " /proc/self/mountinfo
for groups in --clear-groups --groups="$2"; do
	for pid in "$5" "$6"; do
		if setpriv --reuid="$3" --regid="$4" $groups -- test -e "$1/$pid/status"; then seen=shown; else seen=absent; fi
		echo "$groups $pid $seen"
	done
done`
	out, err := exec.CommandContext(t.Context(), "sudo", "-n", "unshare", "--mount", "--propagation", "private", "sh", "-c", script, "sh", //nolint:gosec // fixed script
		dir, strconv.Itoa(group), strconv.Itoa(os.Getuid()), strconv.Itoa(os.Getgid()),
		strconv.Itoa(pids["dumpable"]), strconv.Itoa(pids["nondumpable"])).CombinedOutput()
	if err != nil {
		t.Fatalf("%v: %s", err, out)
	}
	lines := strings.Split(strings.TrimSpace(string(out)), "\n")
	if len(lines) != 5 {
		t.Fatalf("output: %s", out)
	}
	gidMap, err := os.ReadFile("/proc/self/gid_map")
	must(t, err)
	row := strings.Fields(lines[0])[0]
	if procHidesWhy([]byte(lines[0]), row, gidMap, func(int) bool { return false }) == "" {
		t.Errorf("the check did not see hidepid in %q", lines[0])
	}
	if why := procHidesWhy([]byte(lines[0]), row, gidMap, func(gid int) bool { return gid == group }); why != "" {
		t.Errorf("the check did not see the gid= exemption in %q: %s", lines[0], why)
	}
	want := []string{
		fmt.Sprintf("--clear-groups %d shown", pids["dumpable"]),
		fmt.Sprintf("--clear-groups %d absent", pids["nondumpable"]),
		fmt.Sprintf("--groups=%d %d shown", group, pids["dumpable"]),
		fmt.Sprintf("--groups=%d %d shown", group, pids["nondumpable"]),
	}
	if !slices.Equal(lines[1:], want) {
		t.Fatalf("got %q, want %q", lines[1:], want)
	}
}
