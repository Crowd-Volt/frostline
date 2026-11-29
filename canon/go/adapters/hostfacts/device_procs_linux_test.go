package hostfacts

import (
	"context"
	"os"
	"path/filepath"
	"strconv"
	"testing"
	"time"
)

func putFile(t *testing.T, path, text string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

// stat is a /proc/PID/stat line: comm, state, ppid and a start time of 100 ticks after boot.
func stat(pid int, comm string, ppid int) string {
	return itoa(pid) + " (" + comm + ") S " + itoa(ppid) + " 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 100 0 0"
}

func itoa(n int) string { return strconv.Itoa(n) }

// The device processes come from the cgroups ps may look in (the served slice of a member, the device unit of the service
// user) and from nowhere else: a process outside them is never read, however it is named.
func TestReadDeviceProcsFollowsTheCgroups(t *testing.T) {
	root := t.TempDir()
	cg, proc := filepath.Join(root, "cg"), filepath.Join(root, "proc")
	putFile(t, filepath.Join(proc, "stat"), "cpu 1\nbtime 1000\n")
	slice := filepath.Join(cg, "frostline-served-1001.slice")
	putFile(t, filepath.Join(slice, "cgroup.procs"), "10\n")
	putFile(t, filepath.Join(slice, "inner.scope", "cgroup.procs"), "11\n")
	unit := filepath.Join(cg, "user.slice", "user-999.slice", "user@999.service", "app.slice", "ios-linux-app-x.service")
	putFile(t, filepath.Join(unit, "cgroup.procs"), "12\n")
	putFile(t, filepath.Join(proc, "10", "cmdline"), "mldr\x00/state/dn-abcdef01/p/bin\x00")
	putFile(t, filepath.Join(proc, "10", "stat"), stat(10, "mldr", 1))
	putFile(t, filepath.Join(proc, "11", "cmdline"), "helper\x00")
	putFile(t, filepath.Join(proc, "11", "stat"), stat(11, "helper", 10))
	putFile(t, filepath.Join(proc, "12", "cmdline"), "darlingserver\x00")
	putFile(t, filepath.Join(proc, "12", "stat"), stat(12, "darlingserver", 1))
	putFile(t, filepath.Join(proc, "13", "cmdline"), "mldr\x00/state/dn-ffffff01/p\x00") // in no queried cgroup
	putFile(t, filepath.Join(proc, "13", "stat"), stat(13, "mldr", 1))
	roots := ProcRoots{Cgroup: cg, Proc: proc}
	got, err := ReadDeviceProcs(context.Background(), roots, []uint32{999}, []uint32{1001}, false, time.Unix(2000, 0))
	if err != nil {
		t.Fatal(err)
	}
	byPID := map[int]string{}
	for _, p := range got {
		byPID[p.PID] = p.Folder
	}
	if len(byPID) != 3 || byPID[10] != "/state/dn-abcdef01/p" || byPID[11] != "/state/dn-abcdef01/p" || byPID[12] != "" {
		t.Fatalf("processes %v", byPID)
	}
	if _, seen := byPID[13]; seen {
		t.Fatal("a process outside the queried cgroups was listed")
	}
	if got, err := ReadDeviceProcs(context.Background(), roots, nil, []uint32{4242}, false, time.Unix(2000, 0)); err != nil || len(got) != 0 {
		t.Fatalf("another member's slice: %v %v", got, err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := ReadDeviceProcs(ctx, roots, nil, nil, true, time.Unix(2000, 0)); err == nil {
		t.Fatal("a cancelled query must fail with the deadline error")
	}
}
