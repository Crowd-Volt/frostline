package hostfacts

import (
	"bufio"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"frostline/internal/devicecg"
)

// walledApp is an app that a walled device calls number: a process of a numbering of its own, whose number no process of this machine
// has. here is what this machine calls it, and quit ends it.
func walledApp(t *testing.T) (number, here int, quit func()) {
	t.Helper()
	for number = 4_100_000; ; number++ {
		if _, err := os.Stat("/proc/" + strconv.Itoa(number)); errors.Is(err, os.ErrNotExist) {
			break
		}
	}
	device := exec.CommandContext(t.Context(), "sh", "-c",
		"echo $0 > /proc/sys/kernel/ns_last_pid || exit 1; sleep 60 & echo $!; read end; kill $!; wait; echo ended; read end", strconv.Itoa(number-1)) // #nosec G204 -- a number
	device.SysProcAttr = &syscall.SysProcAttr{
		Cloneflags:  syscall.CLONE_NEWUSER | syscall.CLONE_NEWPID,
		UidMappings: []syscall.SysProcIDMap{{ContainerID: 0, HostID: os.Getuid(), Size: 1}},
	}
	in, err := device.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	out, err := device.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err = device.Start(); err != nil {
		t.Skipf("this machine makes no user namespace for a test: %v", err)
	}
	t.Cleanup(func() { _ = device.Process.Kill(); _ = device.Wait() })
	lines := bufio.NewReader(out)
	if line, _ := lines.ReadString('\n'); strings.TrimSpace(line) != strconv.Itoa(number) {
		t.Skipf("this machine does not let a namespace choose its next number: %q", line)
	}
	children, err := os.ReadFile(fmt.Sprintf("/proc/%d/task/%d/children", device.Process.Pid, device.Process.Pid))
	if err != nil {
		t.Fatal(err)
	}
	if here, err = strconv.Atoi(strings.TrimSpace(string(children))); err != nil {
		t.Fatal(err)
	}
	return number, here, func() {
		t.Helper()
		if _, err := in.Write([]byte("\n")); err != nil {
			t.Fatal(err)
		}
		if line, _ := lines.ReadString('\n'); line != "ended\n" {
			t.Fatalf("the app did not end: %q", line)
		}
	}
}

// walledLife is lifeOf for that app on a walled device, whose launch unit holds these processes.
func walledLife(t *testing.T, number int, unit ...int) (*AppLife, *heldBook) {
	t.Helper()
	life, store := lifeOf(t, number)
	s := &life.Session
	s.Variant, s.Unit = "webkit+ownlocalhost", launchUnitPrefix+"20261225T100000Z-abcdef"
	store.put("variant", s.Variant)
	store.put("unit", s.Unit)
	if err := os.MkdirAll(filepath.Join(life.State, "controller-runs", "app-h85-I-"+strings.TrimPrefix(s.Unit, launchUnitPrefix)), 0o700); err != nil {
		t.Fatal(err)
	}
	was := cgroupRoot
	cgroupRoot = t.TempDir()
	t.Cleanup(func() { cgroupRoot = was })
	group := filepath.Join(devicecg.ManagerDir(cgroupRoot, uint64(life.UID)), "app.slice", devicecg.Slice, s.Unit+".service")
	if err := os.MkdirAll(group, 0o700); err != nil {
		t.Fatal(err)
	}
	procs := strings.Trim(strings.ReplaceAll(fmt.Sprint(unit), " ", "\n"), "[]")
	if err := os.WriteFile(filepath.Join(group, "cgroup.procs"), []byte(procs+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	return life, store
}

// A walled device numbers its own processes, so what its app wrote down as its number is nobody's out here: taken for this machine's, an
// app that runs would look like one that is gone, and every tap would wait for an account that nobody writes.
func TestAWalledAppThatRunsIsNotMissing(t *testing.T) {
	number, here, quit := walledApp(t)
	life, store := walledLife(t, number, os.Getpid(), here)
	const wait = 800 * time.Millisecond
	began := time.Now()
	if end, ok := life.End(t.Context(), wait); ok || time.Since(began) > wait/2 {
		t.Fatalf("an app that runs: %+v %v after %v", end, ok, time.Since(began))
	}
	exited, stop := life.processExit(t.Context())
	defer stop()
	select {
	case <-exited:
		t.Fatal("the exit of an app that runs")
	case <-time.After(50 * time.Millisecond):
	}
	watched, unwatch := life.While(t.Context())
	defer unwatch()
	quit()
	select {
	case <-exited:
	case <-time.After(5 * time.Second):
		t.Fatal("nobody heard the app's process exit")
	}
	timer := time.AfterFunc(wait/8, func() { store.put("app_exit", map[string]any{"pid": number, "exit_status": 3, "verified": true}) })
	defer timer.Stop()
	began = time.Now()
	if end, ok := life.End(t.Context(), wait); !ok || end.PID != int64(number) || len(end.Record) == 0 || time.Since(began) > wait {
		t.Errorf("an app that ended: %d %s, %v after %v", end.PID, end.Record, ok, time.Since(began))
	}
	select {
	case <-watched.Done():
	case <-time.After(2 * time.Second):
		t.Error("the watch went on without the app")
	}
}

// The other way round: the number belongs to a live process of this machine that is not the device's.
func TestAWalledAppIsMissingBesideItsNamesake(t *testing.T) {
	life, store := walledLife(t, os.Getpid())
	timer := time.AfterFunc(100*time.Millisecond, func() {
		store.put("app_exit", map[string]any{"pid": os.Getpid(), "exit_signal": "SIGTRAP", "verified": true})
	})
	defer timer.Stop()
	if end, ok := life.End(t.Context(), 2*time.Second); !ok || len(end.Record) == 0 {
		t.Errorf("%+v %v", end, ok)
	}
}
