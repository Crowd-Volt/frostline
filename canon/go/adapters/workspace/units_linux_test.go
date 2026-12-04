package workspace

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"

	"frostline/adapters/workspace/workspacetest"
)

const (
	fixtureHost = "24 1 0:19 / / rw - overlay overlay rw\n"
	fixtureMask = "25 24 0:20 / /state/core-io ro,nosuid,nodev,noexec - tmpfs frostline-nsguard ro\n"
	fixtureUnit = "user.slice/user-1000.slice/user@1000.service/app.slice/ios-linux-app-x.service"
)

// deviceBox is a procfs fixture with device threads of user 1000. Threads given the same namespace and root see one mount table,
// as the kernel's do; whether the fixture's namespace can be held open is each thread's own.
type deviceBox struct {
	t     *testing.T
	roots map[string]string
	proc  string
	unit  string
}

func newDeviceBox(t *testing.T) *deviceBox {
	return &deviceBox{t: t, proc: workspacetest.HostProc(t), roots: map[string]string{}, unit: fixtureUnit}
}

func (b *deviceBox) thread(pid, tid int, namespace, root, mounts string, held bool) string {
	b.t.Helper()
	dir := filepath.Join(b.proc, strconv.Itoa(pid), "task", strconv.Itoa(tid))
	must(b.t, os.MkdirAll(filepath.Join(dir, "ns"), 0o700))
	must(b.t, os.Symlink(namespace, filepath.Join(dir, "ns", "mnt")))
	if held {
		must(b.t, os.WriteFile(filepath.Join(dir, "ns", namespace), nil, 0o600))
	}
	must(b.t, os.Symlink("user:[1]", filepath.Join(dir, "ns", "user")))
	if b.roots[root] == "" {
		b.roots[root] = b.t.TempDir()
	}
	must(b.t, os.Symlink(b.roots[root], filepath.Join(dir, "root")))
	must(b.t, os.WriteFile(filepath.Join(dir, "status"), []byte("State:\tS (sleeping)\nUid:\t1000\t1000\t1000\t1000\n"), 0o600))
	must(b.t, os.WriteFile(filepath.Join(dir, "cgroup"), []byte("0::/"+b.unit+"\n"), 0o600))
	must(b.t, os.WriteFile(filepath.Join(dir, "mountinfo"), []byte(mounts), 0o600))
	workspacetest.Cgroups(b.t, b.proc)
	return dir
}

func (b *deviceBox) cgroupFile(group, name string) string {
	return filepath.Join(b.proc, "self", "root", "sys", "fs", "cgroup", group, name)
}

func (b *deviceBox) check() error { return CheckNamespaces(b.proc, "/state/core-io", 1000) }

func (b *deviceBox) admits() {
	b.t.Helper()
	must(b.t, b.check())
}

// refuses wants the check to refuse, naming the thread.
func (b *deviceBox) refuses(thread int) {
	b.t.Helper()
	err := b.check()
	if err == nil || !errors.Is(err, errUnmaskedCoreIO) || thread != 0 && !strings.Contains(err.Error(), fmt.Sprintf("thread %d:", thread)) {
		b.t.Fatalf("thread %d was not refused: %v", thread, err)
	}
}

func TestAnUnmaskedViewBesideMaskedOnesIsStillRead(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct{ name, namespace, root string }{
		{"another namespace", "mnt:[3]", "tree"},
		{"the same namespace from another root", "mnt:[2]", "elsewhere"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			box := newDeviceBox(t)
			for _, pid := range []int{100, 101, 102} {
				box.thread(pid, pid, "mnt:[2]", "tree", fixtureHost+fixtureMask, true)
			}
			box.admits()
			box.thread(200, 200, tc.namespace, tc.root, fixtureHost, true)
			box.refuses(200)
		})
	}
}

func TestAViewIsReadOnceACheckAndAfreshByTheNext(t *testing.T) {
	t.Parallel()
	box := newDeviceBox(t)
	first := box.thread(100, 100, "mnt:[2]", "tree", fixtureHost+fixtureMask, true)
	// The kernel makes a table from the namespace and the root alone: a second thread of both is not read again. The fixture's own
	// file for it says otherwise only to show that.
	box.thread(100, 101, "mnt:[2]", "tree", fixtureHost, true)
	box.admits()
	// Nothing is kept for the next check: a mount the host made since reaches the tree's namespace under the same number.
	must(t, os.WriteFile(filepath.Join(first, "mountinfo"), []byte(fixtureHost), 0o600))
	box.refuses(100)
}

func TestAViewThatCannotBeHeldIsReadForEveryThread(t *testing.T) {
	t.Parallel()
	box := newDeviceBox(t)
	box.thread(100, 100, "mnt:[2]", "tree", fixtureHost+fixtureMask, false)
	box.thread(100, 101, "mnt:[2]", "tree", fixtureHost, false)
	box.refuses(101)
}

func TestAThreadOnlyItsCgroupListsIsHeld(t *testing.T) {
	t.Parallel()
	box := newDeviceBox(t)
	box.thread(100, 101, "mnt:[2]", "tree", fixtureHost, true)
	// A threaded cgroup lists no process: the thread says whose it is, and its leader is not here to say for it.
	must(t, os.Remove(box.cgroupFile(fixtureUnit, "cgroup.procs")))
	must(t, os.MkdirAll(filepath.Join(box.proc, "101"), 0o700))
	must(t, os.WriteFile(filepath.Join(box.proc, "101", "status"), []byte("Tgid:\t100\n"), 0o600))
	box.refuses(101)
}

func TestACgroupTreeThatDoesNotNameTheDispatcherRefuses(t *testing.T) {
	t.Parallel()
	for name, spoil := range map[string]func(*deviceBox){
		"another process's tree": func(b *deviceBox) {
			must(b.t, os.WriteFile(b.cgroupFile("core.service", "cgroup.procs"), []byte("1\n"), 0o600))
		},
		"an empty tree": func(b *deviceBox) { must(b.t, os.RemoveAll(b.cgroupFile("", ""))) },
		"no unified cgroup": func(b *deviceBox) {
			must(b.t, os.WriteFile(filepath.Join(b.proc, "self", "cgroup"), []byte("1:name=x:/core\n"), 0o600))
		},
		"a member it cannot name": func(b *deviceBox) {
			must(b.t, os.WriteFile(b.cgroupFile(fixtureUnit, "cgroup.threads"), []byte("0\n"), 0o600))
		},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			box := newDeviceBox(t)
			box.thread(100, 100, "mnt:[2]", "tree", fixtureHost+fixtureMask, true)
			box.admits()
			spoil(box)
			box.refuses(0)
		})
	}
}

// A closed cgroup directory refuses only where it could hide a device of the core's account.
func TestAClosedCgroupRefusesOnlyWhereItCouldHideADevice(t *testing.T) {
	t.Parallel()
	if os.Geteuid() == 0 {
		t.Skip("root reads mode-000 fixture directories")
	}
	uid := os.Getuid()
	manager := fmt.Sprintf("user.slice/user-%d.slice/user@%d.service", uid, uid)
	unit := manager + "/app.slice/ios-linux-app-x.service"
	for _, tc := range []struct {
		name, closed string
		refused      bool
	}{
		{"a device unit", unit, true},
		{"a device unit outside the account's service manager", "system.slice/ios-linux-app-y.service", true},
		{"a directory of the account's service manager", manager + "/app.slice", true},
		{"a directory that leads to it", "user.slice", true},
		{"a hardened service elsewhere", "system.slice/hardened.service", false},
		{"another account's session", fmt.Sprintf("user.slice/user-%d.slice/session-1.scope", uid+7), false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			box := newDeviceBox(t)
			box.unit = unit
			box.thread(100, 100, "mnt:[2]", "tree", fixtureHost+fixtureMask, true)
			path := box.cgroupFile(tc.closed, "")
			must(t, os.MkdirAll(path, 0o700))
			must(t, os.Chmod(path, 0))
			t.Cleanup(func() { must(t, os.Chmod(path, 0o700)) }) //nolint:gosec // restore the fixture directory
			err := CheckNamespaces(box.proc, "/state/core-io", uid)
			if tc.refused && !errors.Is(err, errUnmaskedCoreIO) || !tc.refused && err != nil {
				t.Fatalf("refused=%t, got %v", tc.refused, err)
			}
			// The fixture's directories are another account's to a core of any other: one member of a box cannot refuse every
			// other's staging with what it closes.
			must(t, CheckNamespaces(box.proc, "/state/core-io", uid+1))
		})
	}
}

func TestARefusedThreadThatIsNoLiveDeviceThreadIsExcused(t *testing.T) {
	t.Parallel()
	for name, change := range map[string]struct{ file, body string }{
		"its number names a process outside every unit": {"cgroup", "0::/user.slice/session-3.scope\n"},
		"it became a zombie":                            {"status", "State:\tZ (zombie)\nUid:\t1000\t1000\t1000\t1000\n"},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			box := newDeviceBox(t)
			box.thread(100, 100, "mnt:[2]", "tree", fixtureHost+fixtureMask, true)
			stray := box.thread(100, 101, "mnt:[3]", "tree", fixtureHost, true)
			box.refuses(101)
			must(t, os.WriteFile(filepath.Join(stray, change.file), []byte(change.body), 0o600))
			box.admits()
		})
	}
}
