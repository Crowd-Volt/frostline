package workspace

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/workspace/workspacetest"
	"frostline/ports"

	"golang.org/x/sys/unix"
)

// deviceCgroupText places a fake process in a device launch unit: only those are held to the mask.
const deviceCgroupText = "0::/user.slice/user-999.slice/user@999.service/app.slice/ios-linux-app-x.service\n"

func TestCoreIOBackstopChecksSameUIDMountNamespaces(t *testing.T) {
	t.Parallel()
	const target = "/state with spaces/core-io"
	const host = "24 1 0:19 / / rw - overlay overlay rw\n"
	const mask = `25 24 0:20 / /state\040with\040spaces/core-io ro,nosuid,nodev,noexec - tmpfs frostline-nsguard ro` + "\n"
	for _, tc := range []struct {
		name   string
		ns     string
		mounts string
		uid    string
		allow  bool
	}{
		{"host", "mnt:[1]", host, "1000", true},
		{"missing namespace link", "", host, "1000", false},
		{"other uid", "mnt:[2]", host, "1001", true},
		{"saved uid", "mnt:[2]", host, "1001 1001 1000 1001", false},
		{"fs uid", "mnt:[2]", host, "1001 1001 1001 1000", false},
		{"missing uid", "mnt:[2]", host, "", false},
		{"status disappeared", "mnt:[2]", host, "", true},
		{"mountinfo disappeared", "mnt:[2]", "", "1000", true},
		{"malformed uid", "mnt:[2]", host, "1001 1001", false},
		{"hidden state", "mnt:[2]", host, "1000", true},
		{"bind elsewhere", "mnt:[2]", host + `30 24 0:19 /state\040with\040spaces /run/alias rw - overlay overlay rw` + "\n", "1000", false},
		{"masked bind elsewhere", "mnt:[2]", host + mask + `30 24 0:19 /state\040with\040spaces /run/alias rw - overlay overlay rw` + "\n", "1000", false},
		{"masked runtime sibling bind", "mnt:[2]", host + mask + "30 24 0:19 /state\\040with\\040spaces/protected/views/resources /state\\040with\\040spaces/instance/runtime-resources ro - overlay overlay rw\n", "1000", true},
		{"masked private descendant bind", "mnt:[2]", host + mask + "30 24 0:19 /state\\040with\\040spaces/core-io/private /run/alias ro - overlay overlay rw\n", "1000", false},
		{"different userns", "mnt:[2]", host, "1000", false},
		{"hide then unmount", "mnt:[2]", host + mask, "1000", false},
		{"chroot with outside cwd", "mnt:[2]", host, "1000", false},
		{"visible state", "mnt:[2]", host, "1000", false},
		{"mountinfo read failure", "mnt:[2]", "", "1000", false},
		{"duplicated mask", "mnt:[2]", host + mask + mask, "1000", false},
		{"wrong mask source", "mnt:[2]", host + strings.ReplaceAll(mask, "frostline-nsguard", "other"), "1000", false},
		{"old device", "mnt:[2]", host, "1000", false},
		{"masked device", "mnt:[2]", host + mask, "1000", true},
		{"no namespace comparison available", "", "24 1 0:19 / / rw - overlay overlay rw,nosuid\n", "1000", false},
		{"writable replacement", "mnt:[2]", host + mask + `26 24 0:21 / /state\040with\040spaces/core-io rw - tmpfs other rw` + "\n", "1000", false},
		{"writable cover", "mnt:[2]", host + `25 24 0:20 / /state\040with\040spaces/core-io rw,nosuid,nodev,noexec - tmpfs frostline-nsguard rw` + "\n", "1000", false},
		{"wrong filesystem", "mnt:[2]", host + `25 24 0:20 / /state\040with\040spaces/core-io ro,nosuid,nodev,noexec - overlay frostline-nsguard ro` + "\n", "1000", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			proc := t.TempDir()
			self := filepath.Join(proc, "self")
			peer := filepath.Join(proc, "123", "task", "123")
			must(t, os.MkdirAll(filepath.Join(self, "ns"), 0o700))
			must(t, os.MkdirAll(filepath.Join(peer, "ns"), 0o700))
			must(t, os.Symlink("mnt:[1]", filepath.Join(self, "ns", "mnt")))
			must(t, os.Symlink("user:[1]", filepath.Join(self, "ns", "user")))
			hostRoot := filepath.Join(self, "root")
			must(t, os.Mkdir(hostRoot, 0o700))
			userNS := "user:[1]"
			if tc.name == "different userns" || tc.name == "hide then unmount" {
				userNS = "user:[2]"
			}
			must(t, os.Symlink(userNS, filepath.Join(peer, "ns", "user")))
			must(t, os.WriteFile(filepath.Join(self, "mountinfo"), []byte(host), 0o600))
			switch tc.name {
			case "mountinfo disappeared":
				// The peer exited after status was read.
			case "mountinfo read failure":
				must(t, os.Mkdir(filepath.Join(peer, "mountinfo"), 0o700))
			default:
				must(t, os.WriteFile(filepath.Join(peer, "mountinfo"), []byte(tc.mounts), 0o600))
			}
			status := ""
			if tc.uid != "" {
				ids := tc.uid
				if !strings.Contains(ids, " ") {
					ids = strings.TrimSpace(strings.Repeat(ids+" ", 4))
				}
				status = "Uid:\t" + ids + "\n"
			}
			if tc.name != "status disappeared" {
				must(t, os.WriteFile(filepath.Join(peer, "status"), []byte(status), 0o600))
			}
			must(t, os.WriteFile(filepath.Join(peer, "cgroup"), []byte(deviceCgroupText), 0o600))
			root := filepath.Join(peer, "root")
			switch tc.name {
			case "hidden state", "bind elsewhere", "masked bind elsewhere", "different userns", "hide then unmount":
				must(t, os.Symlink(hostRoot, root))
			case "visible state":
				must(t, os.Symlink(hostRoot, root))
				must(t, os.Mkdir(filepath.Join(hostRoot, strings.TrimPrefix(filepath.Dir(target), "/")), 0o700))
			case "chroot with outside cwd":
				must(t, os.Mkdir(root, 0o700))
				must(t, os.Symlink(hostRoot, filepath.Join(peer, "cwd")))
			}
			if tc.ns != "" {
				must(t, os.Symlink(tc.ns, filepath.Join(peer, "ns", "mnt")))
			}
			workspacetest.Cgroups(t, proc)
			err := CheckNamespaces(proc, target, 1000, nil)
			if (tc.allow && err != nil) || (!tc.allow && !errors.Is(err, errUnmaskedCoreIO)) {
				t.Fatalf("allow=%t, got %v", tc.allow, err)
			}
		})
	}
}

func TestCoreIODumpabilityBlocksUnguardedSameUIDPeer(t *testing.T) {
	t.Parallel()
	if os.Geteuid() == 0 {
		t.Skip("root may bypass proc-root restrictions with CAP_SYS_PTRACE")
	}
	const childMode = "FROSTLINE_TEST_CORE_DUMPABLE"
	if mode := os.Getenv(childMode); mode != "" {
		if mode == "protected" {
			must(t, ProtectProcess())
		}
		fmt.Println("ready") //nolint:forbidigo // the helper process tells its parent it is up
		_, _ = io.Copy(io.Discard, os.Stdin)
		return
	}
	executable, err := os.Executable()
	must(t, err)
	for _, mode := range []string{"baseline", "protected"} {
		t.Run(mode, func(t *testing.T) {
			cmd := exec.CommandContext(t.Context(), executable, "-test.run=^TestCoreIODumpabilityBlocksUnguardedSameUIDPeer$") //nolint:gosec // re-execute test binary
			cmd.Env = append(os.Environ(), childMode+"="+mode)
			stdout, pipeErr := cmd.StdoutPipe()
			must(t, pipeErr)
			stdin, pipeErr := cmd.StdinPipe()
			must(t, pipeErr)
			must(t, cmd.Start())
			defer func() {
				_ = stdin.Close()
				_ = cmd.Wait()
			}()
			ready, readErr := bufio.NewReader(stdout).ReadString('\n')
			must(t, readErr)
			if ready != "ready\n" {
				t.Fatalf("child failed: %s", ready)
			}
			path := filepath.Join(string(os.PathSeparator), "proc", fmt.Sprint(cmd.Process.Pid), "root")
			_, linkErr := os.Readlink(path)
			if mode == "baseline" && linkErr != nil {
				t.Fatalf("unguarded peer precondition failed: %v", linkErr)
			}
			if mode == "protected" && !errors.Is(linkErr, os.ErrPermission) {
				t.Fatalf("unguarded peer accessed protected process root: %v", linkErr)
			}
			// The mask check reads every device thread's mount table and refuses one it cannot read (launcherRecord.hold): a
			// process that makes itself non-dumpable must not be able to hide its table from the same account.
			if _, err := os.ReadFile(filepath.Join(string(os.PathSeparator), "proc", fmt.Sprint(cmd.Process.Pid), "mountinfo")); err != nil {
				t.Fatalf("%s peer's mount table is unreadable to its own account: %v", mode, err)
			}
		})
	}
}

// checkCoreIOProcess judges one thread directory as a device process of its own.
func checkCoreIOProcess(dir, target, uid string, core *coreIOMountView) error {
	return checkDeviceProcess(dir, []string{dir}, target, uid, core)
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func TestUnmaskedNamespaceRefusesStagingBeforeCreatingWork(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	proc := workspacetest.HostProc(t)
	peer := filepath.Join(proc, "123", "task", "123")
	must(t, os.MkdirAll(filepath.Join(peer, "ns"), 0o700))
	must(t, os.Symlink("mnt:[2]", filepath.Join(peer, "ns", "mnt")))
	must(t, os.Symlink("user:[1]", filepath.Join(peer, "ns", "user")))
	uid := os.Geteuid()
	must(t, os.WriteFile(filepath.Join(peer, "status"), []byte(fmt.Sprintf("Uid:\t%d\t%d\t%d\t%d\n", uid, uid, uid, uid)), 0o600))
	must(t, os.WriteFile(filepath.Join(peer, "cgroup"), []byte("0::/user.slice/user-999.slice/user@999.service/app.slice/ios-linux-app-x.service\n"), 0o600))
	must(t, os.WriteFile(filepath.Join(peer, "mountinfo"), []byte("26 1 0:19 / / rw - overlay overlay rw\n"), 0o600))
	workspacetest.Cgroups(t, proc)
	space := &Space{State: state, Proc: proc}
	if work, err := space.Scratch(ports.ScratchShot); work != "" || !errors.Is(err, errUnmaskedCoreIO) {
		t.Fatalf("allocated work %q with unmasked namespace: %v", work, err)
	}
	entries, err := os.ReadDir(filepath.Join(state, "core-io"))
	must(t, err)
	if len(entries) != 0 {
		t.Fatalf("private work escaped admission: %v", entries)
	}
}

func TestExitedProcessErrorsAreIgnored(t *testing.T) {
	t.Parallel()
	for _, errno := range []error{syscall.ESRCH, syscall.ENOENT} {
		if !processGone(&os.PathError{Op: "read", Path: "status", Err: errno}) {
			t.Errorf("process disappearance refused: %v", errno)
		}
	}
	if processGone(syscall.EACCES) {
		t.Fatal("permission failure treated as process exit")
	}
}

func TestRootVisibilityRefusesPermissionErrorsAndEmptyState(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	host, err := os.Stat(dir)
	must(t, err)
	different, absent := stateAbsentInProcessRoot(dir, "/state", host, func(string) (*os.Root, error) {
		return nil, syscall.EACCES
	})
	if different || absent {
		t.Fatal("unreadable peer root was treated as absent")
	}
	must(t, os.Symlink(dir, filepath.Join(dir, "root")))
	if _, emptyAbsent := stateAbsentInProcessRoot(dir, "/", host, os.OpenRoot); emptyAbsent {
		t.Fatal("empty state was treated as absent")
	}
	must(t, os.Symlink("/outside", filepath.Join(dir, "escape")))
	if _, escapedAbsent := stateAbsentInProcessRoot(dir, "/escape/state", host, os.OpenRoot); escapedAbsent {
		t.Fatal("unsafe stat error was treated as absent")
	}
}

func TestBackstopChecksLiveThreadWithExitedLeader(t *testing.T) {
	t.Parallel()
	proc := workspacetest.HostProc(t)
	group := filepath.Join(proc, "123")
	leader := filepath.Join(group, "task", "123")
	peer := filepath.Join(group, "task", "124")
	must(t, os.MkdirAll(leader, 0o700))
	must(t, os.MkdirAll(filepath.Join(peer, "ns"), 0o700))
	zombie := []byte("State: Z (zombie)\nUid: 1000 1000 1000 1000\n")
	must(t, os.WriteFile(filepath.Join(group, "status"), zombie, 0o600))
	must(t, os.WriteFile(filepath.Join(leader, "status"), zombie, 0o600))
	must(t, os.WriteFile(filepath.Join(peer, "status"), []byte("State: S (sleeping)\nUid: 1000 1000 1000 1000\n"), 0o600))
	must(t, os.WriteFile(filepath.Join(peer, "cgroup"), []byte("0::/user.slice/user-999.slice/user@999.service/app.slice/ios-linux-app-x.service\n"), 0o600))
	must(t, os.Symlink("mnt:[2]", filepath.Join(peer, "ns", "mnt")))
	must(t, os.Symlink("user:[1]", filepath.Join(peer, "ns", "user")))
	must(t, os.WriteFile(filepath.Join(peer, "mountinfo"), []byte("26 1 0:19 / / rw - overlay overlay rw\n"), 0o600))
	workspacetest.Cgroups(t, proc)
	if err := CheckNamespaces(proc, "/state/core-io", 1000, nil); !errors.Is(err, errUnmaskedCoreIO) {
		t.Fatalf("live thread escaped the backstop: %v", err)
	}
}

func TestMaskedParity2RuntimeBindsDoNotExposePrivateIO(t *testing.T) {
	t.Parallel()
	const target = "/var/lib/frostline/core-io"
	host := "367 366 8:1 / / rw,relatime master:1 - ext4 /dev/root rw,discard,errors=remount-ro,commit=30\n"
	// Relevant entries from the mldr mount table collected on parity2.
	runtime := "394 367 8:1 /var/lib/frostline/protected/views/688c0facac1ff61be0bde39c832ba079ba24c0775723486811df99a7589054b7/runtime-resources /var/lib/frostline/sr-ea70b748/p/runtime-resources ro,nosuid,nodev,relatime master:1 - ext4 /dev/root rw,discard,errors=remount-ro,commit=30\n"
	mask := "412 367 0:59 / /var/lib/frostline/core-io ro,nosuid,nodev,noexec,relatime - tmpfs frostline-nsguard ro,size=4k,nr_inodes=2,mode=555,inode64\n"
	for _, tc := range []struct {
		name, addedMounts string
		allow             bool
	}{
		{"runtime only", "", true},
		{"ancestor on parent chain", "366 365 8:1 / / rw - ext4 /dev/root rw\n", true},
		{"alternate ancestor", "450 367 8:1 /var/lib/frostline /run/alternate ro - ext4 /dev/root rw\n", false},
		{"alternate core-io root", "450 367 8:1 " + target + " /run/alternate ro - ext4 /dev/root rw\n", false},
		{"alternate descendant", "450 367 8:1 " + target + "/archive-1 /run/alternate ro - ext4 /dev/root rw\n", false},
		{"off-chain state mount", "450 367 8:1 /var/lib/frostline /var/lib/frostline ro - ext4 /dev/root rw\n", false},
		{"off-chain ancestor mount", "450 367 8:1 /var/lib /var/lib ro - ext4 /dev/root rw\n", false},
		{"off-chain root mount", "450 367 8:1 / / ro - ext4 /dev/root rw\n", false},
		{"unrelated overlay", "450 367 0:90 / /run/fixture rw - overlay overlay rw,lowerdir=/tmp/local:/var/lib/frostline-adjacent\n", true},
		{"overlay lower state", "450 367 0:90 / /run/fixture rw - overlay overlay rw,lowerdir=/tmp/local:/var/lib/frostline\n", false},
		{"overlay upper ancestor", "450 367 0:90 / /run/fixture rw - overlay overlay rw,lowerdir=/tmp/local,upperdir=/var/lib,workdir=/tmp/work\n", false},
		{"overlay work descendant", "450 367 0:90 / /run/fixture rw - overlay overlay rw,lowerdir=/tmp/local,upperdir=/tmp/upper,workdir=/var/lib/frostline/work\n", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			peer := t.TempDir()
			must(t, os.Mkdir(filepath.Join(peer, "ns"), 0o700))
			must(t, os.Symlink("mnt:[2]", filepath.Join(peer, "ns", "mnt")))
			must(t, os.Symlink("user:[1]", filepath.Join(peer, "ns", "user")))
			must(t, os.WriteFile(filepath.Join(peer, "status"), []byte("Uid:\t999\t999\t999\t999\n"), 0o600))
			must(t, os.WriteFile(filepath.Join(peer, "cgroup"), []byte("0::/user.slice/user-999.slice/user@999.service/app.slice/ios-linux-app-x.service\n"), 0o600))
			mounts := host + runtime + mask + tc.addedMounts
			must(t, os.WriteFile(filepath.Join(peer, "mountinfo"), []byte(mounts), 0o600))
			state, ok := stateMountAt([]byte(host), filepath.Dir(target))
			if !ok {
				t.Fatal("fixture lacks state mount")
			}
			core := coreIOMountView{mounts: []byte(host), mountNS: "mnt:[1]", userNS: "user:[1]", state: state}
			err := checkCoreIOProcess(peer, target, "999", &core)
			if tc.allow && err != nil || !tc.allow && !errors.Is(err, errUnmaskedCoreIO) {
				t.Fatalf("allow=%t: %v", tc.allow, err)
			}
		})
	}
}

func TestMaskedPeerWithUnreadableNamespaceLinks(t *testing.T) {
	t.Parallel()
	if os.Geteuid() == 0 {
		t.Skip("root can read mode-000 fixture directories")
	}
	const host = "24 1 8:1 / / rw - ext4 /dev/root rw\n"
	const target = "/state/core-io"
	const mask = "25 24 0:20 / " + target + " ro,nosuid,nodev,noexec - tmpfs frostline-nsguard ro\n"
	const full = "0 0 4294967295\n"
	const partial = "0 0 65536\n"
	for _, tc := range []struct {
		name, mounts, uidMap, gidMap string
		initial, allow               bool
	}{
		{"full maps", host + mask, full, full, true, true},
		{"partial uid map", host + mask, partial, full, true, false},
		{"partial gid map", host + mask, full, partial, true, false},
		{"partial core maps", host + mask, full, full, false, false},
		{"no mask", host + "26 24 0:21 / /unrelated ro - tmpfs unrelated ro\n", full, full, true, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			peer := t.TempDir()
			ns := filepath.Join(peer, "ns")
			must(t, os.Mkdir(ns, 0o700))
			must(t, os.Symlink("user:[2]", filepath.Join(ns, "user")))
			must(t, os.Symlink("mnt:[2]", filepath.Join(ns, "mnt")))
			must(t, os.Chmod(ns, 0))
			t.Cleanup(func() {
				must(t, os.Chmod(ns, 0o700)) //nolint:gosec // restore traversal on the test directory
			})
			if _, err := os.Readlink(filepath.Join(ns, "user")); !errors.Is(err, os.ErrPermission) {
				t.Fatalf("namespace fixture did not produce EACCES: %v", err)
			}
			for name, content := range map[string]string{
				"status": "Uid: 999 999 999 999\n", "mountinfo": tc.mounts, "cgroup": deviceCgroupText,
				"uid_map": tc.uidMap, "gid_map": tc.gidMap,
			} {
				must(t, os.WriteFile(filepath.Join(peer, name), []byte(content), 0o600))
			}
			state, ok := stateMountAt([]byte(host), filepath.Dir(target))
			if !ok {
				t.Fatal("fixture lacks state mount")
			}
			core := coreIOMountView{mounts: []byte(host), mountNS: "mnt:[1]", userNS: "user:[1]", state: state, initialMaps: tc.initial}
			err := checkCoreIOProcess(peer, target, "999", &core)
			if tc.allow && err != nil || !tc.allow && !errors.Is(err, errUnmaskedCoreIO) {
				t.Fatalf("allow=%t: %v", tc.allow, err)
			}
		})
	}
}

func TestOverlayLayerPaths(t *testing.T) {
	t.Parallel()
	const state = "/var/lib/frostline:space dir"
	for _, tc := range []struct {
		name, options string
		refuse        bool
	}{
		{"data-only legacy layer", `lowerdir=/fixture::/var/lib/frostline\134:space\040dir/data`, true},
		{"new api lower", `lowerdir+=/fixture,lowerdir+=/var/lib/frostline\072space\040dir`, true},
		{"new api data", `lowerdir+=/fixture,datadir+=/var/lib/frostline\072space\040dir`, true},
		{"upper with literal colon", `lowerdir=/fixture,upperdir=/var/lib/frostline:space\040dir`, true},
		{"escaped comma in separate layer", `lowerdir=/var/lib/frostline-copy\054not-state:/tmp/other`, false},
		{"escaped colon in separate layer", `lowerdir=/var/lib/frostline\134:space\040dir-other:/tmp/other`, false},
		{"dot components", `lowerdir=/var/empty/../lib`, true},
		{"relative name", `lowerdir=relative`, true},
		{"incomplete escape", `lowerdir=/fixture\134`, true},
		{"incomplete row", "", true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			line := "25 24 0:21 / /fixture ro - overlay overlay"
			if tc.options != "" {
				line += " ro," + tc.options
			}
			if got := overlayUsesState([]byte(line+"\n"), state); got != tc.refuse {
				t.Fatalf("refuse=%t, got %t", tc.refuse, got)
			}
		})
	}
}

func TestNondumpableHostMountCoverageDuringScan(t *testing.T) {
	t.Parallel()
	if os.Geteuid() == 0 {
		t.Skip("root can read mode-000 fixture directories")
	}
	const target = "/state/core-io"
	const root = "24 1 8:1 / / rw - ext4 /dev/root rw\n"
	const state = "25 24 8:2 / /state rw - ext4 /dev/state rw\n"
	const unrelated = "26 25 0:20 / /state/device/p rw - tmpfs device rw\n"
	for _, tc := range []struct {
		name, mounts string
		allow        bool
	}{
		{"unrelated device mount after snapshot", root + state + unrelated, true},
		{"mount table reorder", unrelated + state + root, true},
		{"different kernel mount ID", strings.Replace(root, "24 1", "40 1", 1) + state, false},
		{"different root view", strings.Replace(root, " / / ", " /other / ", 1) + state, false},
		{"shadowed root", root + state + "40 24 8:1 / / rw - ext4 /dev/root rw\n", false},
		{"shadowed ancestor", root + state + "40 25 8:2 / /state rw - ext4 /dev/state rw\n", false},
		{"shadowed private directory", root + state + "40 25 8:2 /core-io /state/core-io rw - ext4 /dev/state rw\n", false},
		{"overlay uses state", root + state + "40 24 0:20 / /overlay rw - overlay overlay rw,lowerdir=/state\n", false},
		{"private alias", root + state + "40 24 8:2 /core-io /elsewhere rw - ext4 /dev/state rw\n", false},
		{"no root evidence", state, false},
		{"both lack root evidence", state, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			proc := workspacetest.HostProc(t)
			hostMounts := root + state
			if tc.name == "both lack root evidence" {
				hostMounts = state
			}
			must(t, os.WriteFile(filepath.Join(proc, "self", "mountinfo"), []byte(hostMounts), 0o600))
			peer := filepath.Join(proc, "123", "task", "123")
			ns := filepath.Join(peer, "ns")
			must(t, os.MkdirAll(ns, 0o700))
			must(t, os.Symlink("mnt:[1]", filepath.Join(ns, "mnt")))
			must(t, os.Symlink("user:[1]", filepath.Join(ns, "user")))
			must(t, os.Chmod(ns, 0))
			t.Cleanup(func() { must(t, os.Chmod(ns, 0o700)) }) //nolint:gosec // restore traversal on the test directory
			must(t, os.WriteFile(filepath.Join(peer, "status"), []byte("Uid: 999 999 999 999\n"), 0o600))
			must(t, os.WriteFile(filepath.Join(peer, "cgroup"), []byte("0::/user.slice/user-999.slice/user@999.service/app.slice/ios-linux-app-x.service\n"), 0o600))
			must(t, os.WriteFile(filepath.Join(peer, "mountinfo"), []byte(tc.mounts), 0o600))
			workspacetest.Cgroups(t, proc)
			err := CheckNamespaces(proc, target, 999, nil)
			if tc.allow && err != nil || !tc.allow && !errors.Is(err, errUnmaskedCoreIO) {
				t.Fatalf("allow=%t: %v", tc.allow, err)
			}
		})
	}
}

// The account's own processes (its shell, its session manager, the core's steps) are the account: only a device's processes are
// held to the mask. The same process that is refused in a device unit is let through outside one.
func TestOnlyADevicesProcessesAreHeldToTheMask(t *testing.T) {
	t.Parallel()
	const target = "/state/core-io"
	const host = "24 1 0:19 / / rw - overlay overlay rw\n"
	for _, tc := range []struct {
		name, cgroup string
		allow        bool
	}{
		{"a device's process with the state visible", deviceCgroupText, false},
		{"the account's shell with the state visible", "0::/user.slice/user-999.slice/session-3.scope\n", true},
		{"a user service with the state visible", "0::/user.slice/user-999.slice/user@999.service/app.slice/frostline-core.service\n", true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			proc := t.TempDir()
			self := filepath.Join(proc, "self")
			peer := filepath.Join(proc, "123", "task", "123")
			must(t, os.MkdirAll(filepath.Join(self, "ns"), 0o700))
			must(t, os.MkdirAll(filepath.Join(peer, "ns"), 0o700))
			must(t, os.Symlink("mnt:[1]", filepath.Join(self, "ns", "mnt")))
			must(t, os.Symlink("user:[1]", filepath.Join(self, "ns", "user")))
			hostRoot := filepath.Join(self, "root")
			must(t, os.Mkdir(hostRoot, 0o700))
			must(t, os.Symlink("user:[1]", filepath.Join(peer, "ns", "user")))
			must(t, os.Symlink("mnt:[2]", filepath.Join(peer, "ns", "mnt")))
			must(t, os.WriteFile(filepath.Join(self, "mountinfo"), []byte(host), 0o600))
			must(t, os.WriteFile(filepath.Join(peer, "mountinfo"), []byte(host), 0o600))
			must(t, os.WriteFile(filepath.Join(peer, "status"), []byte("Uid:\t1000\t1000\t1000\t1000\n"), 0o600))
			must(t, os.WriteFile(filepath.Join(peer, "cgroup"), []byte(tc.cgroup), 0o600))
			must(t, os.Symlink(hostRoot, filepath.Join(peer, "root")))
			must(t, os.Mkdir(filepath.Join(hostRoot, "state"), 0o700)) // the state is visible in the peer's root
			workspacetest.Cgroups(t, proc)
			err := CheckNamespaces(proc, target, 1000, nil)
			if (tc.allow && err != nil) || (!tc.allow && !errors.Is(err, errUnmaskedCoreIO)) {
				t.Fatalf("allow=%t, got %v", tc.allow, err)
			}
		})
	}
}

// Inside the launcher's namespace a device process is held to the launcher's two masks; a stand-in the service vouches for is
// passed, and a process whose mount table the core cannot read refuses at once (a read failure, not a view to wait out).
func TestDeviceProcessesInTheLauncherNamespace(t *testing.T) { //nolint:paralleltest // points a package variable at a fixture
	if os.Geteuid() == 0 {
		t.Skip("root can read mode-000 fixture directories")
	}
	const target = "/var/lib/frostline/core-io"
	const realState = "/home/u/.local/state/frostline"
	const host = "24 1 0:19 / / rw - overlay overlay rw\n25 24 8:1 /home/u/.local/state/frostline /var/lib/frostline rw - ext4 /dev/root rw\n"
	mask := func(at string) string {
		return "30 25 0:20 / " + at + " ro,nosuid,nodev,noexec - tmpfs frostline-nsguard ro\n"
	}
	both := host + mask(target) + "31 24 0:21 / " + realState + "/core-io ro,nosuid,nodev,noexec - tmpfs frostline-nsguard ro\n"
	record := filepath.Join(t.TempDir(), "userns.json")
	must(t, os.WriteFile(record, []byte(`{"real_state": "`+realState+`"}`), 0o600))
	old := userNamespaceRecord
	userNamespaceRecord = record
	vouchRoot := t.TempDir()
	t.Cleanup(func() { userNamespaceRecord = old; standInPaths.Store(nil) })
	for _, tc := range []struct {
		name, mounts, capEff string
		unreadable, allow    bool
	}{
		{"both paths masked", both, "0000000000000000", false, true},
		{"only the in-namespace path masked", host + mask(target), "0000000000000000", false, false},
		{"only the real path masked", host + "31 24 0:21 / " + realState + "/core-io ro,nosuid,nodev,noexec - tmpfs frostline-nsguard ro\n", "0000000000000000", false, false},
		{"a stacked second mask", both + mask(target), "0000000000000000", false, false},
		{"no mask at all", host, "0000000000000000", false, false},
		{"a stand-in the service vouches for", host, "0000000000000000", false, true},
		{"a process that only has the supervisor's capability bit", host, "0000000000200000", false, false},
		{"a process the core may not read", "", "0000000000000000", true, false},
		{"a masked process the core may not read", both, "0000000000000000", true, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			proc := t.TempDir()
			self := filepath.Join(proc, "self")
			peer := filepath.Join(proc, "123", "task", "123")
			must(t, os.MkdirAll(filepath.Join(self, "ns"), 0o700))
			must(t, os.MkdirAll(peer, 0o700))
			must(t, os.Symlink("mnt:[1]", filepath.Join(self, "ns", "mnt")))
			must(t, os.Symlink("user:[1]", filepath.Join(self, "ns", "user")))
			must(t, os.Mkdir(filepath.Join(self, "root"), 0o700))
			must(t, os.WriteFile(filepath.Join(self, "mountinfo"), []byte(host), 0o600))
			must(t, os.WriteFile(filepath.Join(peer, "status"), []byte("Uid:\t1000\t1000\t1000\t1000\nTgid:\t123\nCapEff:\t"+tc.capEff+"\n"), 0o600))
			must(t, os.MkdirAll(filepath.Join(vouchRoot, strconv.Itoa(os.Getuid())), 0o700))
			must(t, os.MkdirAll(filepath.Join(proc, "123"), 0o700))
			must(t, os.WriteFile(filepath.Join(proc, "123", "stat"), []byte("123 (python3) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 4242 0 0\n"), 0o600))
			must(t, os.RemoveAll(filepath.Join(vouchRoot, strconv.Itoa(os.Getuid()), "123")))
			if tc.name == "a stand-in the service vouches for" {
				must(t, os.WriteFile(filepath.Join(vouchRoot, strconv.Itoa(os.Getuid()), "123"), []byte("4242\n"), 0o600))
			}
			must(t, os.WriteFile(filepath.Join(peer, "cgroup"), []byte(deviceCgroupText), 0o600))
			mountinfo := filepath.Join(peer, "mountinfo")
			must(t, os.WriteFile(mountinfo, []byte(tc.mounts), 0o000))
			if !tc.unreadable {
				must(t, os.Chmod(mountinfo, 0o600))
			}
			standInPaths.Store(&[2]string{vouchRoot, proc})
			workspacetest.Cgroups(t, proc)
			err := CheckNamespaces(proc, target, 1000, nil)
			if (tc.allow && err != nil) || (!tc.allow && !errors.Is(err, errUnmaskedCoreIO)) {
				t.Fatalf("allow=%t, got %v", tc.allow, err)
			}
			var refused processRefused
			if tc.unreadable && errors.As(err, &refused) {
				t.Fatalf("an unreadable mount table is a read failure, answered at once, not a refusal to repeat: %v", err)
			}
		})
	}
	t.Run("a record that says nothing refuses", func(t *testing.T) {
		must(t, os.WriteFile(record, []byte(`{}`), 0o600))
		if err := CheckNamespaces(t.TempDir(), target, 1000, nil); !errors.Is(err, errUnmaskedCoreIO) {
			t.Fatalf("got %v", err)
		}
	})
}

// A device process that refuses for a moment (a stand-in not yet vouched for) is checked again until it passes; one that stays
// refuses within settleTime; a walk that fails is not repeated (fix-exit22, lab 7: exit 22 as another device went down).
func TestACheckADeviceProcessRefusedIsRepeatedUntilItSettles(t *testing.T) {
	t.Parallel()
	clock := time.Unix(0, 0)
	now := func() time.Time { return clock }
	wait := func(d time.Duration) error { clock = clock.Add(d); return nil }
	refused := processRefused{fmt.Errorf("check process 7 for caller I/O: %w", errUnmaskedCoreIO)}
	calls := 0
	settles := func() error {
		if calls++; calls < 3 {
			return refused
		}
		return nil
	}
	if err := checkSettled(settles, wait, now); err != nil || calls != 3 {
		t.Fatalf("a refusal that settles: %v after %d checks", err, calls)
	}
	calls, clock = 0, time.Unix(0, 0)
	stays := func() error { calls++; return refused }
	if err := checkSettled(stays, wait, now); !errors.Is(err, errUnmaskedCoreIO) || !isHostBusy(err) || calls < 3 || clock.Sub(time.Unix(0, 0)) > settleTime {
		t.Fatalf("a refusal that stays: %v after %d checks and %v", err, calls, clock.Sub(time.Unix(0, 0)))
	}
	calls = 0
	walk := func() error {
		calls++
		return fmt.Errorf("%w: list the device processes: walk the cgroups", errUnmaskedCoreIO)
	}
	if err := checkSettled(walk, wait, now); err == nil || isHostBusy(err) || calls != 1 {
		t.Fatalf("a failed walk was repeated: %d checks", calls)
	}
}

// isHostBusy is whether err says that a later call may be let through.
func isHostBusy(err error) bool {
	var busy *ports.HostBusy
	return errors.As(err, &busy)
}

// A procfs mounted with hidepid answers "gone" for a live device thread the core may not ptrace-read (a non-dumpable one of its
// own account), and the check passes over a thread that is gone: a hidepid /proc the core is not exempt from refuses at once.
func TestAProcThatCanHideADeviceProcessRefuses(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		name, options string
		allow         bool
	}{
		{"no hidepid", "rw", true},
		{"hidepid=off", "rw,hidepid=off", true},
		{"invisible", "rw,hidepid=invisible", false},
		{"invisible with a group the core is not in", "rw,hidepid=invisible,gid=" + strconv.Itoa(unusedGroup(t)), false},
		{"invisible with the core's group", "rw,hidepid=invisible,gid=" + strconv.Itoa(os.Getegid()), true},
		{"noaccess with the core's group", "rw,hidepid=noaccess,gid=" + strconv.Itoa(os.Getegid()), true},
		{"ptraceable ignores the group", "rw,hidepid=ptraceable,gid=" + strconv.Itoa(os.Getegid()), false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			proc := workspacetest.HostProc(t)
			// Process 123 is in a device unit, and /proc does not show it: hidden, or gone.
			thread := filepath.Join(proc, "123", "task", "123")
			must(t, os.MkdirAll(thread, 0o700))
			must(t, os.WriteFile(filepath.Join(thread, "cgroup"), []byte(deviceCgroupText), 0o600))
			workspacetest.Cgroups(t, proc)
			must(t, os.RemoveAll(filepath.Join(proc, "123")))
			mounts := "24 1 0:19 / / rw - overlay overlay rw\n" + mountIDOf(t, proc) + " 24 0:64 / " + proc + " rw,nosuid - proc proc " + tc.options + "\n"
			must(t, os.WriteFile(filepath.Join(proc, "self", "mountinfo"), []byte(mounts), 0o600))
			must(t, os.WriteFile(filepath.Join(proc, "self", "gid_map"), []byte("         0          0 4294967295\n"), 0o600))
			err := CheckNamespaces(proc, "/state/core-io", os.Geteuid(), nil)
			if (tc.allow && err != nil) || (!tc.allow && !errors.Is(err, errUnmaskedCoreIO)) {
				t.Fatalf("allow=%t, got %v", tc.allow, err)
			}
			var refused processRefused
			if errors.As(err, &refused) {
				t.Fatalf("a /proc that can hide processes is answered at once, not repeated: %v", err)
			}
			// the refusal names the real cause and its fix first, not a namespace the box never had, and never tells a team box's
			// admin to turn hidepid off (that re-opens #2134): the fix is hidepid=invisible, which the team box's installer mounts
			if want := proc + " is mounted "; !tc.allow && (!strings.HasPrefix(err.Error(), want) ||
				!strings.Contains(err.Error(), "hidepid=invisible") || strings.Contains(err.Error(), "hidepid=off") ||
				strings.Contains(err.Error(), " off") || strings.Contains(err.Error(), "mount namespace")) {
				t.Fatalf("refusal %q, want it to start %q and name hidepid=invisible, never off", err, want)
			}
			if fix := "sudo mount --options-source=mtab -o remount,hidepid=invisible " + proc; !tc.allow &&
				!strings.Contains(tc.options, "invisible") && (!strings.Contains(err.Error(), fix) ||
				!strings.Contains(err.Error(), "works with /proc hidepid=invisible (what a team box mounts) or with no hidepid") ||
				!strings.Contains(err.Error(), "run the kit's installer again") || !strings.Contains(err.Error(), "/etc/fstab")) {
				t.Fatalf("refusal %q, want the fix %q and the team box's installer", err, fix)
			}
			// and it is the box's refusal, in those words, for the verbs that stage a call's folders
			if host := (*ports.HostRefusal)(nil); !tc.allow && (!errors.As(err, &host) || host.Message != err.Error()) {
				t.Fatalf("refusal %q is no ports.HostRefusal in its own words (%v)", err, host)
			}
		})
	}
}

// procHidesWhy is procHides's reason alone.
func procHidesWhy(mounts []byte, mountID string, gidMap []byte, member func(gid int) bool) string {
	why, _ := procHides(mounts, mountID, gidMap, member)
	return why
}

func TestProcHides(t *testing.T) {
	t.Parallel()
	const base = "24 1 0:19 / / rw - overlay overlay rw\n"
	member := func(gid int) bool { return gid == 50 }
	for _, tc := range []struct {
		name, mounts     string
		hides, invisibly bool
	}{
		{"plain procfs", base + "112 24 0:64 / /proc rw,nosuid,nodev,noexec,relatime shared:581 - proc proc rw\n", false, false},
		{"numeric invisible", base + "112 24 0:64 / /proc rw - proc proc rw,hidepid=2\n", true, true},
		{"numeric noaccess with the group", base + "112 24 0:64 / /proc rw - proc proc rw,hidepid=1,gid=50\n", false, false},
		{"noaccess with another group", base + "112 24 0:64 / /proc rw - proc proc rw,hidepid=noaccess,gid=51\n", true, false},
		{"invisible with another group", base + "112 24 0:64 / /proc rw - proc proc rw,hidepid=invisible,gid=51\n", true, true},
		{"ptraceable", base + "112 24 0:64 / /proc rw - proc proc rw,hidepid=ptraceable\n", true, false},
		{"subset=pid alone hides no process", base + "112 24 0:64 / /proc rw - proc proc rw,subset=pid\n", false, false},
		{"an unknown hidepid value", base + "112 24 0:64 / /proc rw - proc proc rw,hidepid=9\n", true, false},
		{"the mount's own row, not another at the same path", base + "112 24 0:64 / /proc rw - proc proc rw,hidepid=2\n113 112 0:65 / /proc rw - proc proc rw\n", true, true},
		{"another mount's hidepid", base + "111 24 0:64 / /proc rw - proc proc rw,hidepid=2\n112 24 0:83 / /x rw - proc proc rw\n", false, false},
		{"no row for the mount", base, false, false},
		{"another filesystem", base + "112 24 0:64 / /proc rw - tmpfs tmpfs rw,hidepid=invisible\n", false, false},
		{"a cut mount line", base + "112 24 0:64 / /proc rw - proc\n", true, false},
	} {
		if got := procHidesWhy([]byte(tc.mounts), "112", nil, member) != ""; tc.hides && !got {
			t.Errorf("%s: no gid_map, and it did not hide", tc.name)
		}
		why, invisibly := procHides([]byte(tc.mounts), "112", []byte(identityMap), member)
		if got := why != ""; got != tc.hides || invisibly != tc.invisibly {
			t.Errorf("%s: hides=%t invisibly=%t, want %t %t", tc.name, got, invisibly, tc.hides, tc.invisibly)
		}
	}
	// This process's own table and /proc, reached directly and through a link: the check finds the procfs, so hidepid there is seen.
	own, err := os.ReadFile("/proc/self/mountinfo")
	must(t, err)
	gidMap, err := os.ReadFile("/proc/self/gid_map")
	must(t, err)
	link := filepath.Join(t.TempDir(), "proc")
	must(t, os.Symlink("/proc", link))
	id := mountIDOf(t, link)
	if id != mountIDOf(t, "/proc") {
		t.Fatal("the link does not lead to /proc's mount")
	}
	var marked []string
	for line := range strings.SplitSeq(string(own), "\n") {
		if fields := strings.Fields(line); len(fields) > 4 && fields[0] == id {
			line += ",hidepid=invisible"
		}
		marked = append(marked, line)
	}
	if why := procHidesWhy(own, id, gidMap, inGroup); why != "" {
		t.Fatalf("this test's own /proc: %s", why)
	}
	if procHidesWhy([]byte(strings.Join(marked, "\n")), id, gidMap, inGroup) == "" {
		t.Fatal("the check did not find this process's own procfs")
	}
}

// A /proc of another pid namespace numbers no process as the cgroup files do: the check would find none of them.
func TestAProcOfAnotherPidNamespaceRefuses(t *testing.T) {
	t.Parallel()
	proc := workspacetest.HostProc(t)
	self := filepath.Join(proc, "self")
	must(t, os.Rename(self, filepath.Join(proc, "1")))
	must(t, os.Symlink("1", self))
	if err := CheckNamespaces(proc, "/state/core-io", os.Geteuid(), nil); err == nil || !errors.Is(err, errUnmaskedCoreIO) || !strings.Contains(err.Error(), "pid namespace") {
		t.Fatalf("got %v", err)
	}
	must(t, os.Remove(self))
	must(t, os.Rename(filepath.Join(proc, "1"), filepath.Join(proc, strconv.Itoa(os.Getpid()))))
	must(t, os.Symlink(strconv.Itoa(os.Getpid()), self))
	must(t, CheckNamespaces(proc, "/state/core-io", os.Geteuid(), nil))
}

// mountIDOf is the id of the mount path resolves to, as mountinfo's first field names it.
func mountIDOf(t *testing.T, path string) string {
	t.Helper()
	var st unix.Statx_t
	must(t, unix.Statx(unix.AT_FDCWD, path, 0, unix.STATX_MNT_ID, &st))
	return strconv.FormatUint(st.Mnt_id, 10)
}

// unusedGroup is a group id the test process is not in.
func unusedGroup(t *testing.T) int {
	t.Helper()
	for gid := 60000; gid < 61000; gid++ {
		if !inGroup(gid) {
			return gid
		}
	}
	t.Fatal("no unused group")
	return -1
}

func TestGroupInside(t *testing.T) {
	t.Parallel()
	const container = "         0    1000000 1000000000\n"
	for _, tc := range []struct {
		gidMap      string
		gid, inside int
		mapped      bool
	}{
		{identityMap, 50, 50, true},
		{container, 1060000, 60000, true},
		{container, 60000, 0, false},
		{container, -1, 0, false},
		{"", 50, 0, false},
		{"0 x 5\n", 50, 0, false},
		{"0 1000 10\n100 2000 10\n", 2005, 105, true},
	} {
		if inside, mapped := groupInside([]byte(tc.gidMap), tc.gid); inside != tc.inside || mapped != tc.mapped {
			t.Errorf("%q %d: got %d %t", tc.gidMap, tc.gid, inside, mapped)
		}
	}
}
