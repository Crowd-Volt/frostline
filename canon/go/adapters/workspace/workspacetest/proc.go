// Package workspacetest holds the fixtures tests of the private workspace share.
package workspacetest

import (
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
)

// HostProc is a procfs fixture holding only the dispatcher's own entry: one mount namespace, one user namespace and an overlay root,
// so no other process of the fixture sees the state differently.
func HostProc(t *testing.T) string {
	t.Helper()
	proc := t.TempDir()
	for _, step := range []func() error{
		func() error { return os.MkdirAll(filepath.Join(proc, "self", "ns"), 0o700) },
		func() error { return os.Symlink("mnt:[1]", filepath.Join(proc, "self", "ns", "mnt")) },
		func() error {
			return os.WriteFile(filepath.Join(proc, "self", "mountinfo"), []byte("24 1 0:19 / / rw - overlay overlay rw\n"), 0o600)
		},
		func() error { return os.Symlink("user:[1]", filepath.Join(proc, "self", "ns", "user")) },
		func() error { return os.Mkdir(filepath.Join(proc, "self", "root"), 0o700) },
	} {
		if err := step(); err != nil {
			t.Fatal(err)
		}
	}
	Cgroups(t, proc)
	return proc
}

// Cgroups writes proc's cgroup filesystem (under self/root, where the check reads it) as the kernel would for the fixture's own
// processes: the thread of every PID/task/TID/cgroup text is a member of the cgroup the text names, and the test process is in a
// cgroup of its own. Call it again after adding a process.
func Cgroups(t *testing.T, proc string) {
	t.Helper()
	self := filepath.Join(proc, "self")
	root := filepath.Join(self, "root", "sys", "fs", "cgroup")
	members := map[string][2][]string{"/core.service": {{strconv.Itoa(os.Getpid())}, {strconv.Itoa(os.Getpid())}}}
	texts, err := filepath.Glob(filepath.Join(proc, "[0-9]*", "task", "*", "cgroup"))
	if err != nil {
		t.Fatal(err)
	}
	for _, text := range texts {
		data, readErr := os.ReadFile(text) //nolint:gosec // the fixture's own file
		if readErr != nil {
			t.Fatal(readErr)
		}
		_, group, ok := strings.Cut(strings.TrimSpace(string(data)), "::")
		if !ok {
			t.Fatalf("%s names no unified cgroup", text)
		}
		thread := filepath.Dir(text)
		list := members[group]
		list[0] = append(list[0], filepath.Base(filepath.Dir(filepath.Dir(thread))))
		list[1] = append(list[1], filepath.Base(thread))
		members[group] = list
	}
	write := func(path, body string) {
		if mkdirErr := os.MkdirAll(filepath.Dir(path), 0o700); mkdirErr != nil {
			t.Fatal(mkdirErr)
		}
		if writeErr := os.WriteFile(path, []byte(body), 0o600); writeErr != nil {
			t.Fatal(writeErr)
		}
	}
	if err = os.RemoveAll(root); err != nil {
		t.Fatal(err)
	}
	write(filepath.Join(self, "cgroup"), "0::/core.service\n")
	for group, list := range members {
		slices.Sort(list[0])
		write(filepath.Join(root, group, "cgroup.procs"), strings.Join(slices.Compact(list[0]), "\n")+"\n")
		write(filepath.Join(root, group, "cgroup.threads"), strings.Join(list[1], "\n")+"\n")
	}
}
