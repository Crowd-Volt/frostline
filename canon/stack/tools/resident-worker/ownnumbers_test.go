package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

// walledApp is a device that numbers its own processes (up --own-localhost): its first process and, called 2 by it, its app. The unit is a
// folder with their names in cgroup.procs, beside this test's, which stands for the launch's supervisor outside the device.
func walledApp(t *testing.T) (s *supervisor, app int) {
	t.Helper()
	cmd := exec.Command("sh", "-c", "sleep 60 & wait")
	cmd.SysProcAttr = &syscall.SysProcAttr{
		Cloneflags:  syscall.CLONE_NEWUSER | syscall.CLONE_NEWPID,
		UidMappings: []syscall.SysProcIDMap{{ContainerID: os.Getuid(), HostID: os.Getuid(), Size: 1}},
	}
	// main.go hides this process, and the kernel lets nobody write the user numbers of a child that shares its memory while it is hidden
	hide := func(dumpable uintptr) {
		_, _, _ = syscall.RawSyscall(syscall.SYS_PRCTL, syscall.PR_SET_DUMPABLE, dumpable, 0)
	}
	hide(1)
	err := cmd.Start()
	hide(0)
	if err != nil {
		t.Skipf("this machine makes no user namespace for a test: %v", err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	first := cmd.Process.Pid
	for end := time.Now().Add(5 * time.Second); app == 0; time.Sleep(time.Millisecond) {
		b, _ := os.ReadFile(fmt.Sprintf("/proc/%d/task/%d/children", first, first))
		_, _ = fmt.Sscan(string(b), &app)
		if time.Now().After(end) {
			t.Fatal("the app did not start")
		}
	}
	d := t.TempDir()
	put2605(t, filepath.Join(d, "cgroup.procs"), fmt.Sprintf("%d\n%d\n%d\n", os.Getpid(), first, app))
	put2605(t, filepath.Join(d, "client-pid.txt"), "2\n")
	return &supervisor{receipt: filepath.Join(d, "client-pid.txt"), appUnit: "ios-linux-app-none", appCgroup: d, appPfd: -1, ownNumbers: true}, app
}

func TestTheRecordSaysWhoseNumbersTheyAre(t *testing.T) {
	dir := t.TempDir()
	for _, own := range []bool{true, false} {
		s := newSupervisor(map[string]any{"sid": "s", "stop_file": filepath.Join(dir, "stop"), "state_dir": dir, "own_numbers": own,
			"runsh_pid": float64(os.Getpid()), "step_argv": []any{"/bin/true", "--step"}}, nil)
		if s == nil || s.ownNumbers != own {
			t.Fatalf("own_numbers %v: %+v", own, s)
		}
	}
}

func TestTheDevicesOwnProcessComesBeforeOneOfThisMachine(t *testing.T) {
	s, app := walledApp(t)
	first, err := os.ReadFile(filepath.Join(s.appCgroup, "cgroup.procs"))
	if err != nil {
		t.Fatal(err)
	}
	var me, device int
	if _, err := fmt.Sscan(string(first), &me, &device); err != nil {
		t.Fatal(err)
	}
	// process 1 of this machine is called 1 too, and is later on the list
	put2605(t, filepath.Join(s.appCgroup, "cgroup.procs"), fmt.Sprintf("%d\n%d\n1\n", app, device))
	if got := s.processOf(1); got != device {
		t.Errorf("process 1 of the device: %d, want %d", got, device)
	}
}

// The app was never bound, and a process of this machine has its number: it says nothing about the app.
func TestAWalledAppIsGoneWhenItsDeviceHasItNoMore(t *testing.T) {
	s, _ := walledApp(t)
	put2605(t, filepath.Join(s.appCgroup, "cgroup.procs"), "")
	s.appPid, s.appSig = os.Getpid(), statSig(s.receipt)
	s.appCheck()
	if len(s.queue) != 1 || s.queue[0].event != "app-exit" {
		t.Errorf("nobody was asked about its end: %+v", s.queue)
	}
}

func TestAWalledAppIsBoundByItsDevicesNumber(t *testing.T) {
	s, app := walledApp(t)
	for number, want := range map[int]int{2: app, app: 0, 7: 0, os.Getpid(): os.Getpid()} {
		if got := s.processOf(number); got != want {
			t.Errorf("process %d of the device: %d, want %d", number, got, want)
		}
	}
	s.bindApp()
	if s.appPid != 2 || !s.appVerified || s.appPfd < 0 || s.appTicks != startTicks(app) {
		t.Fatalf("pid %d, verified %v, fd %d, ticks %d; want 2, true, a pidfd of %d", s.appPid, s.appVerified, s.appPfd, s.appTicks, app)
	}
	defer func() { _ = syscall.Close(s.appPfd) }()
	if len(pollIn([]int{s.appPfd}, 0)) != 0 {
		t.Fatal("the app is told to have ended, and it runs")
	}
	fd := s.appPfd
	s.bindApp()
	if s.appPfd != fd {
		t.Error("the same app was bound again")
	}
	if err := syscall.Kill(app, syscall.SIGKILL); err != nil {
		t.Fatal(err)
	}
	if len(pollIn([]int{s.appPfd}, 5000)) == 0 {
		t.Error("its end did not wake the supervisor")
	}
}

func TestAnAppBoundByPythonIsTakenOverByItsDevicesNumber(t *testing.T) {
	s, app := walledApp(t)
	for _, c := range []struct {
		what string
		own  bool
		pid  int
		take bool
	}{
		{"a walled device's", true, 2, true},
		{"another number of the device's", true, 3, false},
		{"an ordinary device has no such number", false, 2, false},
		{"an ordinary device's", false, app, true},
	} {
		fd, err := pidfdOpen(app)
		if err != nil {
			t.Fatal(err)
		}
		got := &supervisor{appPfd: -1, ownNumbers: c.own, appUnit: s.appUnit, appCgroup: s.appCgroup}
		got.adoptApp(map[string]any{"fd": float64(fd), "pid": float64(c.pid), "ticks": float64(startTicks(app))})
		if got.appVerified != c.take || (c.take && got.appPid != c.pid) {
			t.Errorf("%s: taken %v as %d", c.what, got.appVerified, got.appPid)
		}
		if got.appVerified {
			_ = syscall.Close(got.appPfd)
		}
	}
}
