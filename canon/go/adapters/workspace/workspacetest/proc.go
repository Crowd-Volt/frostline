// Package workspacetest holds the fixtures tests of the private workspace share.
package workspacetest

import (
	"os"
	"path/filepath"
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
	return proc
}
