package hostfacts

import (
	"os"
	"os/exec"
	"slices"
	"strconv"
	"syscall"
	"testing"
	"time"

	"frostline/adapters/ax"
)

// apart starts a sleep that is the first process of a numbering of its own, as a walled device's tree is.
func apart(t *testing.T) int {
	t.Helper()
	cmd := exec.CommandContext(t.Context(), "sleep", "60")
	cmd.SysProcAttr = &syscall.SysProcAttr{
		Cloneflags:  syscall.CLONE_NEWUSER | syscall.CLONE_NEWPID,
		UidMappings: []syscall.SysProcIDMap{{ContainerID: os.Getuid(), HostID: os.Getuid(), Size: 1}},
	}
	if err := cmd.Start(); err != nil {
		t.Skipf("this machine makes no user namespace for a test: %v", err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	return cmd.Process.Pid
}

func TestTheLastNameOfAProcessIsItsDevices(t *testing.T) {
	pid, me := apart(t), os.Getpid()
	if got := pidNames(pid); !slices.Equal(got, []int64{int64(pid), 1}) {
		t.Fatalf("names of %d: %v", pid, got)
	}
	for _, c := range []struct {
		what   string
		unit   []int
		number int64
		want   int64
	}{
		{"the device's own number", []int{me, pid}, 1, int64(pid)},
		{"this machine's number of it says nothing", []int{me, pid}, int64(pid), 0},
		{"nobody is called so", []int{me, pid}, 7, 0},
		{"a device that numbers none keeps the machine's", []int{me}, int64(me), int64(me)},
		{"a process that has gone", []int{1 << 30}, 1, 0},
		{"the device's own comes before the machine's with that number", []int{pid, 1}, 1, int64(pid)},
	} {
		if got := named(c.unit, c.number); got != c.want {
			t.Errorf("%s: %d, want %d", c.what, got, c.want)
		}
	}
}

func TestAWalledSessionIsAskedForItsOwnNumbers(t *testing.T) {
	me := int64(os.Getpid())
	runner := int64(os.Getppid())
	ordinary := &ControlSession{RunShPID: runner}
	if got := processOf(ordinary, me); got != me {
		t.Errorf("an ordinary device's process below its runner: %d, want %d", got, me)
	}
	if got := processOf(ordinary, 1); got != 0 {
		t.Errorf("a process that is not its launch's: %d", got)
	}
	// no launch unit: nothing out here can be called the device's, not even a live process with that number
	walled := &ControlSession{RunShPID: runner, Variant: "webkit+ownlocalhost"}
	for _, number := range []int64{me, 1, 0, -1} {
		if got := processOf(walled, number); got != 0 {
			t.Errorf("walled, %d: %d, want nobody", number, got)
		}
	}
	mailbox := &ObservationSession{session: *walled}
	if mailbox.hostedAlive(int(me)) {
		t.Error("a hosted app of a walled device is not whoever has its number on this machine")
	}
	mailbox.session = *ordinary
	if !mailbox.hostedAlive(int(me)) {
		t.Error("an ordinary device's hosted app is the process with that number")
	}
}

// The number in client-pid.txt is this test's own: a live process of this machine that a walled device's app is not.
func TestAWalledAppIsNotWhoeverHasItsNumberHere(t *testing.T) {
	me := os.Getpid()
	f := exitFixture(t, me)
	f.session.RunShPID = int64(os.Getppid())
	f.session.AppExit = `{"pid": ` + strconv.Itoa(me) + `, "exit_status": 3, "verified": true}`
	frames, err := OpenFrames(t.Context(), f.session.Endpoint.Root, f.session.Endpoint.UID, &f.session)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = frames.Close() }()
	for _, c := range []struct {
		variant string
		gone    bool
	}{{"webkit", false}, {"webkit+ownlocalhost", true}} {
		f.session.Variant = c.variant
		if _, gone := ReadAppExit(t.Context(), &f.session); gone != c.gone {
			t.Errorf("%s: gone %v, want %v", c.variant, gone, c.gone)
		}
		typist := &typist{session: &ObservationSession{session: f.session}, mailbox: &ax.Mailbox{Dir: frames}}
		if _, known := typist.MainThreadWait(t.Context()); known == c.gone {
			t.Errorf("%s: its main thread's wait is known: %v", c.variant, known)
		}
	}
}

func TestAZombieIsStillCalledByItsNumber(t *testing.T) {
	pid := apart(t)
	if err := syscall.Kill(pid, syscall.SIGKILL); err != nil {
		t.Fatal(err)
	}
	for end := time.Now().Add(5 * time.Second); procStateOf(pid) != "Z"; time.Sleep(time.Millisecond) {
		if time.Now().After(end) {
			t.Fatal("it did not end")
		}
	}
	if got := pidNames(pid); !slices.Equal(got, []int64{int64(pid), 1}) {
		t.Errorf("names of an ended process: %v", got)
	}
}

func procStateOf(pid int) string {
	stat, err := os.ReadFile("/proc/" + strconv.Itoa(pid) + "/stat")
	if err != nil {
		return ""
	}
	state, _, _ := statFields(stat)
	return state
}
