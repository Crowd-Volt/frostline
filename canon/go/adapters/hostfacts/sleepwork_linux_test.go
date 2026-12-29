package hostfacts

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/model"
	"frostline/schema"
)

// A device whose app was started with arguments sleeps as any other. The record is made of the words that an up keeps, by the type that
// writes them, so another form of an argument is seen here.
func TestADeviceStartedWithAppArgumentsSleeps(t *testing.T) {
	mode, name := "--mode=demo", "TOKEN"
	words, err := json.Marshal(&schema.UpArgs{AppArg: []schema.LaunchArg{{Text: &mode}, {Secret: &name}}})
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(words), `["--mode=demo",{"secret":"TOKEN"}]`) {
		t.Fatalf("the up keeps %s", words)
	}
	s, book := sleeperFor(t, &fakeSystemd{state: systemdRunning})
	book["d1"] = `{"id":"I-a","state":"ready","sleep_idle_s":3,"up_words":{"words":` + string(words) + `}}`
	if devices, err := s.Sleepers(t.Context()); err != nil || !slices.Equal(devices, []model.DeviceID{"d1"}) {
		t.Errorf("a core that starts looks after %q, %v", devices, err)
	}
	if state, ok, err := s.State(t.Context(), "d1"); err != nil || !ok || state.Idle != 3*time.Second {
		t.Errorf("its setting: %+v %v %v", state, ok, err)
	}
	if why := s.KeptAwake(t.Context(), "d1"); why != "" {
		t.Errorf("kept awake: %s", why)
	}
	if err := s.Sleep(t.Context(), "d1"); err != nil || !asleepNow(t, s) {
		t.Errorf("it does not sleep: %v", err)
	}
}

// A record that cannot be read is told when a core starts, and the others are looked after all the same.
func TestARecordThatCannotBeReadIsTold(t *testing.T) {
	s, book := sleeperFor(t, &fakeSystemd{state: systemdRunning})
	book["d2"] = `{"id":"I-b","state":"ready","sleep_idle_s":"soon"}`
	devices, err := s.Sleepers(t.Context())
	if err == nil || !strings.Contains(err.Error(), "d2") || !slices.Equal(devices, []model.DeviceID{"d1"}) {
		t.Errorf("%q, %v", devices, err)
	}
	for i := range 8 {
		book["d"+itoa(3+i)] = `{"id":7}`
	}
	_, err = s.Sleepers(t.Context())
	for range 20 { // the core tells a reason once, so the same records make the same words
		if _, again := s.Sleepers(t.Context()); err == nil || again == nil || again.Error() != err.Error() {
			t.Fatalf("the same records, told as\n%v\nand as\n%v", err, again)
		}
	}
}

// A start leaves things that end by themselves a little later; asleep before that the device would hold them until its next call.
func TestADeviceComesToRestBeforeItsFirstSleep(t *testing.T) {
	s, book := sleeperFor(t, &fakeSystemd{state: systemdRunning})
	at := func(ago time.Duration) string {
		return fmt.Sprintf("%.3f", float64(time.Now().Add(-ago).UnixMilli())/1000)
	}
	const long = 10 * time.Minute
	for name, c := range map[string]struct {
		times string
		waits bool
	}{
		"just started":                       {`"t_up":` + at(5*time.Second), true},
		"started a little less than so":      {`"t_up":` + at(comesToRest-5*time.Second), true},
		"at rest":                            {`"t_up":` + at(comesToRest+time.Second) + `,"standby":false,"relaunch_t0":null`, false},
		"an old up, just relaunched":         {`"t_up":` + at(long) + `,"relaunch_t0":` + at(5*time.Second), true},
		"a waiting device just taken":        {`"t_up":` + at(long) + `,"standby":{"claimed_at":` + at(5*time.Second) + `}`, true},
		"the clock of the host was put back": {`"t_up":` + at(-long), false},
	} {
		book["d1"] = `{"id":"I-a","state":"ready","sleep_idle_s":3,` + c.times + `}`
		if why := s.KeptAwake(t.Context(), "d1"); (why == "it comes to rest after its start") != c.waits {
			t.Errorf("%s: kept awake by %q", name, why)
		}
	}
}

// workingDevice is a sleeper whose device has this very process in its launch unit, and the folder of its launch's control files.
func workingDevice(t *testing.T) (s *DeviceSleeper, sd *fakeSystemd, control string) {
	t.Helper()
	sd = &fakeSystemd{state: systemdRunning}
	s, book := sleeperFor(t, sd)
	const run = "20261229T010203Z-abcd"
	book["d1"] = `{"id":"I-a","state":"ready","sleep_idle_s":3,"app_run":"/s/launch/r/` + run + `"}`
	dir, _, err := s.Pauser.unit(t.Context(), "d1")
	control = filepath.Join(s.Root, "control", run)
	if err = errors.Join(err, os.WriteFile(filepath.Join(dir, "cgroup.procs"), []byte(itoa(os.Getpid())+"\n"), 0o600), os.MkdirAll(control, 0o700)); err != nil {
		t.Fatal(err)
	}
	return s, sd, control
}

// openLock opens the file name and, when locked, holds a lock of that kind on it as Python's fcntl.flock does.
func openLock(t *testing.T, name string, kind int) (locked, unlocked func()) {
	t.Helper()
	path := filepath.Join(t.TempDir(), name)
	fd, err := unix.Open(path, unix.O_RDWR|unix.O_CREAT|unix.O_CLOEXEC, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = unix.Close(fd) })
	flock := func(how int) func() {
		return func() {
			if err := unix.Flock(fd, how); err != nil {
				t.Error(err)
			}
		}
	}
	return flock(kind), flock(unix.LOCK_UN)
}

// The devices of a machine share the shader cache and the check of the runtime's files. While a device does that work the others wait for
// it, so it does not fall asleep; also when it began in the moment between the last look and the freeze.
func TestADeviceThatWorksForOthersDoesNotFallAsleep(t *testing.T) {
	for name, kind := range map[string]int{"serve.log": unix.LOCK_SH, "custody-0123.walk.lock": unix.LOCK_EX} {
		s, sd, _ := workingDevice(t)
		locked, unlocked := openLock(t, name, kind)
		ctx := t.Context()
		if why := s.KeptAwake(ctx, "d1"); why != "" {
			t.Fatalf("%s is open and not locked: %s", name, why)
		}
		locked()
		if why := s.KeptAwake(ctx, "d1"); !strings.Contains(why, "other") {
			t.Errorf("%s is locked: kept awake by %q", name, why)
		}
		unlocked()
		systemctl := s.Pauser.systemctl
		s.Pauser.systemctl = func(ctx context.Context, verb, unit string) error {
			if verb == "freeze" {
				locked()
			}
			return systemctl(ctx, verb, unit)
		}
		if err := s.Sleep(ctx, "d1"); err == nil || sd.state != systemdRunning || s.marked("d1") {
			t.Errorf("%s was locked as the freeze came: %v, systemd %s, mark %v", name, err, sd.state, s.marked("d1"))
		}
		unlocked()
		s.Pauser.systemctl = systemctl
		if err := s.Sleep(ctx, "d1"); err != nil || !asleepNow(t, s) {
			t.Errorf("%s: the work is done, and the device does not sleep: %v", name, err)
		}
	}
}

// Another device's work, and a lock on any other file, keep nobody awake.
func TestOnlyADevicesOwnWorkCounts(t *testing.T) {
	s, _, _ := workingDevice(t)
	other, _ := openLock(t, "runner.lock", unix.LOCK_EX)
	other()
	if why := s.KeptAwake(t.Context(), "d1"); why != "" {
		t.Errorf("a lock of the device's own: %s", why)
	}
	walk, _ := openLock(t, "custody.walk.lock", unix.LOCK_EX)
	if why := s.KeptAwake(t.Context(), "d1"); why != "" { // it holds a lock and has this file open: a launch script that waits for another's walk
		t.Errorf("a walk that another device makes: %s", why)
	}
	walk()
	dir, _, err := s.Pauser.unit(t.Context(), "d1")
	if err = errors.Join(err, os.WriteFile(filepath.Join(dir, "cgroup.procs"), []byte("1\n"), 0o600)); err != nil {
		t.Fatal(err)
	}
	if why := s.KeptAwake(t.Context(), "d1"); why != "" {
		t.Errorf("work of a process that is not the device's: %s", why)
	}
}

// A device that is being stopped does not fall asleep under its own teardown, which would wait for processes that stand still.
func TestADeviceThatIsBeingStoppedDoesNotFallAsleep(t *testing.T) {
	s, sd, control := workingDevice(t)
	if err := os.WriteFile(filepath.Join(control, "teardown"), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if why := s.KeptAwake(t.Context(), "d1"); why != "it is being stopped" {
		t.Errorf("kept awake by %q", why)
	}
	if err := s.Sleep(t.Context(), "d1"); err == nil || sd.state != systemdRunning || s.marked("d1") {
		t.Errorf("it was put to sleep: %v, systemd %s", err, sd.state)
	}
}

// A call that comes after the freeze and before the last look ends the sleep; the thaw is made all the same, for the call waits for it.
func TestASleepGivenUpAfterItsFreezeRunsAgain(t *testing.T) {
	s, sd, control := workingDevice(t)
	ctx, giveUp := context.WithCancel(t.Context())
	systemctl := s.Pauser.systemctl
	s.Pauser.systemctl = func(ctx context.Context, verb, unit string) error {
		if ctx.Err() != nil {
			return errors.New("the caller is gone")
		}
		if verb == "freeze" {
			defer giveUp()
			if err := os.WriteFile(filepath.Join(control, "teardown"), nil, 0o600); err != nil {
				t.Error(err)
			}
		}
		return systemctl(ctx, verb, unit)
	}
	if err := s.Sleep(ctx, "d1"); err == nil || sd.state != systemdRunning || s.marked("d1") {
		t.Errorf("%v, systemd %s, mark %v", err, sd.state, s.marked("d1"))
	}
}

// Before its first sleep the launch script of a device is told that it sleeps between calls (run.py, asked_since_pause).
func TestTheLaunchScriptIsToldOfTheSleep(t *testing.T) {
	s, _, control := workingDevice(t)
	word := filepath.Join(control, sleepsWord)
	if _, err := os.Lstat(word); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("before the first sleep: %v", err)
	}
	if err := s.Sleep(t.Context(), "d1"); err != nil {
		t.Fatal(err)
	}
	first, err := os.Lstat(word)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = s.Wake(t.Context(), "d1"); err != nil {
		t.Fatal(err)
	}
	if err = s.Sleep(t.Context(), "d1"); err != nil {
		t.Fatal(err)
	}
	again, err := os.Lstat(word)
	if err != nil || !os.SameFile(first, again) {
		t.Errorf("each sleep writes it again, and each write wakes the script: %v", err)
	}
	run, err := os.ReadFile("../../../../runtime/app-runner/run.py")
	if err != nil || !strings.Contains(string(run), "SLEEPS = '"+sleepsWord+"'") {
		t.Errorf("run.py reads another word (%v)", err)
	}
}
