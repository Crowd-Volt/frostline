//go:build linux

package run

import (
	"os"
	"os/exec"
	"slices"
	"strconv"
	"strings"
	"testing"

	"golang.org/x/sys/unix"
)

// umaskOf reads the Umask line of a /proc status file.
func umaskOf(t *testing.T, status string) string {
	t.Helper()
	raw, err := os.ReadFile(status) //nolint:gosec // the test's own /proc status
	if err != nil {
		t.Fatal(err)
	}
	for line := range strings.SplitSeq(string(raw), "\n") {
		if value, found := strings.CutPrefix(line, "Umask:"); found {
			return strings.TrimSpace(value)
		}
	}
	t.Fatalf("%s has no Umask line", status)
	return ""
}

// SEC-3192 F8: workers are forked from one thread that lives as long as the process, with a umask of its own: the child gets
// 077 while the process keeps its own umask for every other goroutine's files.
func TestWorkersAreForkedFromOneThreadWithItsOwnUmask(t *testing.T) {
	old := unix.Umask(0o022)
	defer unix.Umask(old)
	threads := make([]int, 0, 2)
	for range 2 {
		var out strings.Builder
		command := exec.CommandContext(t.Context(), "/bin/sh", "-c", "umask")
		command.Stdout = &out
		var others []string
		var own string
		err := workerSpawner.spawn(func() error {
			tid := unix.Gettid()
			threads = append(threads, tid)
			own = umaskOf(t, "/proc/thread-self/status")
			tasks, err := os.ReadDir("/proc/self/task")
			if err != nil {
				return err
			}
			for _, task := range tasks {
				if task.Name() != strconv.Itoa(tid) {
					others = append(others, umaskOf(t, "/proc/self/task/"+task.Name()+"/status"))
				}
			}
			return command.Start()
		})
		if err != nil {
			t.Fatal(err)
		}
		if err := command.Wait(); err != nil {
			t.Fatal(err)
		}
		if got := strings.TrimSpace(out.String()); got != "0077" {
			t.Fatalf("the child's umask %s, want 0077", got)
		}
		if own != "0077" || len(others) == 0 || slices.ContainsFunc(others, func(u string) bool { return u != "0022" }) {
			t.Fatalf("while a worker started the other threads' umasks were %v and the spawner's %s", others, own)
		}
	}
	if len(threads) != 2 || threads[0] != threads[1] {
		t.Fatalf("workers were forked from threads %v", threads)
	}
}
