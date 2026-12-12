package hostfacts

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

const burstUnit = "ios-linux-app-h85-I-20261125T000000Z-abcdef.service"

// noBurstSwitch unsets FROSTLINE_CPU_BURST for this test, so the hold follows the test's own opt-in file and not whatever the
// caller's environment says (the variable beats the file: =0, empty or any other value turned the fixture's hold off). The
// caller's value comes back when the test ends. Not for parallel tests: the environment is the process's.
func noBurstSwitch(t *testing.T) {
	t.Helper()
	t.Setenv("FROSTLINE_CPU_BURST", "") // registers the restore of the caller's value
	os.Unsetenv("FROSTLINE_CPU_BURST")  //nolint:errcheck,gosec // restored by t.Setenv's cleanup
}

type burstFixture struct {
	roots  burstRoots
	run    string
	state  string
	doc    []byte
	host   unix.CPUSet
	pid    int
	first  int
	second int
	uid    uint32
}

// newBurstFixture starts a child pinned to one CPU, names it in a fake unit cgroup and writes a session record whose block is that CPU.
func newBurstFixture(t *testing.T) *burstFixture {
	t.Helper()
	noBurstSwitch(t)
	var host unix.CPUSet
	if err := unix.SchedGetaffinity(0, &host); err != nil || host.Count() < 2 {
		t.Skip("needs two allowed CPUs")
	}
	first, second := -1, -1
	for cpu := range len(host) * 64 {
		if host.IsSet(cpu) {
			if first < 0 {
				first = cpu
			} else if second < 0 {
				second = cpu
			}
		}
	}
	child := exec.CommandContext(t.Context(), "sleep", "60")
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = child.Process.Kill(); _, _ = child.Process.Wait() })
	var block unix.CPUSet
	block.Set(first)
	if err := unix.SchedSetaffinity(child.Process.Pid, &block); err != nil {
		t.Fatal(err)
	}
	uid := rootUID() //nolint:gosec // a user id
	root := t.TempDir()
	optIn := filepath.Join(t.TempDir(), "cpu-burst")
	if err := os.WriteFile(optIn, []byte("1\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	unit := filepath.Join(root, "user.slice", fmt.Sprintf("user-%d.slice", uid), fmt.Sprintf("user@%d.service", uid), "app.slice", burstUnit)
	if err := os.MkdirAll(unit, 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(unit, "cgroup.procs"), []byte(fmt.Sprintf("%d\n", child.Process.Pid)), 0o600); err != nil {
		t.Fatal(err)
	}
	state := t.TempDir()
	run := filepath.Join(state, "runs", "run-1")
	if err := os.MkdirAll(filepath.Join(run, "run"), 0o750); err != nil {
		t.Fatal(err)
	}
	// launch.py made the launch's controller (before systemd-run): the session record's unit is the launch's from then on
	if err := os.MkdirAll(filepath.Join(state, "controller-runs", "app-h85-I-20261125T000000Z-abcdef"), 0o700); err != nil {
		t.Fatal(err)
	}
	return &burstFixture{doc: []byte(fmt.Sprintf(`{"id":"d","cpus":[%d]}`, first)), run: run, state: state, pid: child.Process.Pid, uid: uid, host: host, first: first, second: second, roots: burstRoots{cgroup: root, proc: "/proc", optIn: optIn, optInOwner: uid}}
}

// setDoc replaces the session record the fixture's store holds; nil removes it.
func (f *burstFixture) setDoc(body []byte) { f.doc = body }

// read is the fixture device's session record, as the session store answers it.
func (f *burstFixture) read() ([]byte, bool, error) { return f.doc, f.doc != nil, nil }

// control is the session record the host read for the fixture's device.
func (f *burstFixture) control() *ControlSession {
	return &ControlSession{Run: f.run, Unit: strings.TrimSuffix(burstUnit, ".service"), Endpoint: ControlEndpoint{Root: f.state, UID: f.uid}}
}

func (f *burstFixture) affinity(t *testing.T) unix.CPUSet {
	t.Helper()
	var got unix.CPUSet
	if err := unix.SchedGetaffinity(f.pid, &got); err != nil {
		t.Fatal(err)
	}
	return got
}

func TestCPUBurstWidensThenReturnsToTheBlock(t *testing.T) {
	f := newBurstFixture(t)
	burst, err := beginCPUBurst(t.Context(), f.roots, f.control(), f.uid, f.read)
	if err != nil || !burst.Active() {
		t.Fatalf("burst did not start: %v", err)
	}
	if got := f.affinity(t); got != f.host {
		t.Fatalf("during the burst the device has %v, want every host CPU %v", got, f.host)
	}
	burst.End(f.uid)
	var block unix.CPUSet
	block.Set(f.first)
	if got := f.affinity(t); got != block {
		t.Fatalf("after the burst the device has %v, want its block %v", got, block)
	}
	burst.End(f.uid) // twice is harmless
}

func TestCPUBurstFollowsABlockTheCoreMovedMeanwhile(t *testing.T) {
	f := newBurstFixture(t)
	burst, err := beginCPUBurst(t.Context(), f.roots, f.control(), f.uid, f.read)
	if err != nil {
		t.Fatal(err)
	}
	f.setDoc([]byte(fmt.Sprintf(`{"id":"d","cpus":[%d]}`, f.second)))
	burst.End(f.uid)
	var want unix.CPUSet
	want.Set(f.second)
	if got := f.affinity(t); got != want {
		t.Fatalf("after the core re-split the device has %v, want %v", got, want)
	}
}

func TestCPUBurstIsOffWhenThereIsNothingToWiden(t *testing.T) {
	cases := map[string]func(t *testing.T, f *burstFixture){
		"no budget record": func(t *testing.T, f *burstFixture) {
			t.Helper()
			f.setDoc([]byte(`{"id":"d"}`))
		},
		"every cpu already": func(t *testing.T, f *burstFixture) {
			t.Helper()
			all := "["
			for cpu := range len(f.host) * 64 {
				if f.host.IsSet(cpu) {
					if len(all) > 1 {
						all += ","
					}
					all += fmt.Sprint(cpu)
				}
			}
			f.setDoc([]byte(`{"id":"d","cpus":` + all + `]}`))
		},
		"no controller yet": func(t *testing.T, f *burstFixture) {
			t.Helper()
			if err := os.Remove(filepath.Join(f.state, "controller-runs", "app-h85-I-20261125T000000Z-abcdef")); err != nil {
				t.Fatal(err)
			}
		},
		"unit not in the cgroup tree": func(t *testing.T, f *burstFixture) {
			t.Helper()
			f.roots.cgroup = t.TempDir()
		},
		"not the service user's processes": func(t *testing.T, _ *burstFixture) {
			t.Helper()
		},
	}
	for name, mutate := range cases {
		t.Run(name, func(t *testing.T) {
			f := newBurstFixture(t)
			before := f.affinity(t)
			mutate(t, f)
			uid := f.uid
			if name == "not the service user's processes" {
				uid++
			}
			burst, err := beginCPUBurst(t.Context(), f.roots, f.control(), uid, f.read)
			if !errors.Is(err, ErrNoCPUBurst) || burst.Active() {
				t.Fatalf("burst = %v, %v; want none", burst.Active(), err)
			}
			burst.End(uid)
			if got := f.affinity(t); got != before {
				t.Fatalf("affinity changed to %v", got)
			}
		})
	}
}

func TestCPUBurstOffSwitch(t *testing.T) {
	f := newBurstFixture(t)
	t.Setenv("FROSTLINE_CPU_BURST", "0") // the environment beats the admin's file
	before := f.affinity(t)
	if burst, err := beginCPUBurst(t.Context(), f.roots, f.control(), f.uid, f.read); !errors.Is(err, ErrNoCPUBurst) || burst.Active() {
		t.Fatalf("burst started with the switch off: %v", err)
	}
	if got := f.affinity(t); got != before {
		t.Fatalf("affinity changed to %v", got)
	}
}

func TestOwnLaunchUnit(t *testing.T) {
	state := t.TempDir()
	const unit = "ios-linux-app-h85-I-20261203T231753Z-390fda"
	session := &ControlSession{Unit: unit, Endpoint: ControlEndpoint{Root: state}}
	if name, ok := ownLaunchUnit(session); ok {
		t.Fatalf("before launch.py made the controller: %q", name)
	}
	ctl := filepath.Join(state, "controller-runs", "app-h85-I-20261203T231753Z-390fda")
	if err := os.MkdirAll(ctl, 0o700); err != nil {
		t.Fatal(err)
	}
	if name, ok := ownLaunchUnit(session); !ok || name != unit+".service" {
		t.Fatalf("ownLaunchUnit = %q, %v", name, ok)
	}
	for _, bad := range []string{"", unit + ".service", "ios-linux-app-x", "ios-linux-app-h85-I-20261203T231753Z-390fda/..", "other"} {
		if name, ok := ownLaunchUnit(&ControlSession{Unit: bad, Endpoint: ControlEndpoint{Root: state}}); ok {
			t.Fatalf("ownLaunchUnit(%q) = %q, want none", bad, name)
		}
	}
	if name, ok := ownLaunchUnit(&ControlSession{Unit: unit, Endpoint: ControlEndpoint{Root: "rel"}}); ok {
		t.Fatalf("a relative state root: %q", name)
	}
	// a link at the controller, or at controller-runs, is not the launch's folder
	decoy := t.TempDir()
	if err := os.Remove(ctl); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(decoy, ctl); err != nil {
		t.Fatal(err)
	}
	if name, ok := ownLaunchUnit(session); ok {
		t.Fatalf("a link at the controller: %q", name)
	}
	linked := t.TempDir()
	if err := os.Symlink(filepath.Join(state, "controller-runs"), filepath.Join(linked, "controller-runs")); err != nil {
		t.Fatal(err)
	}
	if name, ok := ownLaunchUnit(&ControlSession{Unit: unit, Endpoint: ControlEndpoint{Root: linked}}); ok {
		t.Fatalf("a link at controller-runs: %q", name)
	}
}

func TestCPUBurstIsOptIn(t *testing.T) {
	dir := t.TempDir()
	file := filepath.Join(dir, "cpu-burst")
	roots := burstRoots{optIn: file, optInOwner: rootUID()}
	t.Setenv("FROSTLINE_CPU_BURST", "") // set but empty: not 1, so off
	if cpuBurstEnabled(roots) {
		t.Fatal("an empty environment value turned the hold on")
	}
	noBurstSwitch(t)
	if cpuBurstEnabled(roots) {
		t.Fatal("no file turned the hold on")
	}
	for text, want := range map[string]bool{"1\n": true, "1": true, "0": false, "yes": false, "": false} {
		if err := os.WriteFile(file, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := cpuBurstEnabled(roots); got != want {
			t.Errorf("file %q: enabled = %v, want %v", text, got, want)
		}
	}
	if err := os.WriteFile(file, []byte("1"), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("FROSTLINE_CPU_BURST", "0")
	if cpuBurstEnabled(roots) {
		t.Fatal("the file beat FROSTLINE_CPU_BURST=0")
	}
	t.Setenv("FROSTLINE_CPU_BURST", "1")
	if err := os.Remove(file); err != nil {
		t.Fatal(err)
	}
	if !cpuBurstEnabled(roots) {
		t.Fatal("FROSTLINE_CPU_BURST=1 did not turn the hold on")
	}
}

func TestCPUBurstHealsAHoldAKilledCoreLeft(t *testing.T) {
	f := newBurstFixture(t)
	if err := unix.SchedSetaffinity(f.pid, &f.host); err != nil { // the killed core never released: the device is already wide
		t.Fatal(err)
	}
	burst, err := beginCPUBurst(t.Context(), f.roots, f.control(), f.uid, f.read)
	if err != nil || !burst.Active() {
		t.Fatalf("a device found wide was not armed: %v", err)
	}
	burst.End(f.uid)
	var block unix.CPUSet
	block.Set(f.first)
	if got := f.affinity(t); got != block {
		t.Fatalf("after End the device has %v, want its block %v", got, block)
	}
}

func TestCPUBurstSwitchReadsAreSafe(t *testing.T) {
	dir := t.TempDir()
	noBurstSwitch(t)
	t.Run("a link is not followed", func(t *testing.T) {
		target, link := filepath.Join(dir, "target"), filepath.Join(dir, "link")
		if err := os.WriteFile(target, []byte("1"), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(target, link); err != nil {
			t.Fatal(err)
		}
		if cpuBurstEnabled(burstRoots{optIn: link, optInOwner: rootUID()}) {
			t.Fatal("the switch was read through a link")
		}
	})
	t.Run("a FIFO does not block", func(t *testing.T) {
		fifo := filepath.Join(dir, "fifo")
		if err := unix.Mkfifo(fifo, 0o600); err != nil {
			t.Skip(err)
		}
		done := make(chan bool, 1)
		go func() { done <- cpuBurstEnabled(burstRoots{optIn: fifo, optInOwner: rootUID()}) }()
		select {
		case on := <-done:
			if on {
				t.Fatal("an empty FIFO switched the hold on")
			}
		case <-time.After(2 * time.Second):
			t.Fatal("reading the switch blocked on a FIFO")
		}
	})
	t.Run("a file over sixteen bytes is not a switch", func(t *testing.T) {
		file := filepath.Join(dir, "big")
		if err := os.WriteFile(file, []byte("1"+strings.Repeat(" ", 16)), 0o600); err != nil { // 17 bytes
			t.Fatal(err)
		}
		if cpuBurstEnabled(burstRoots{optIn: file, optInOwner: rootUID()}) {
			t.Fatal("a 17-byte file switched the hold on")
		}
		if err := os.WriteFile(file, []byte("1"+strings.Repeat(" ", 15)), 0o600); err != nil { // 16 bytes
			t.Fatal(err)
		}
		if !cpuBurstEnabled(burstRoots{optIn: file, optInOwner: rootUID()}) {
			t.Fatal("a 16-byte file holding 1 is a switch")
		}
	})
}

func TestCPUBurstEndFallsBackToTheBlockItStartedWith(t *testing.T) {
	f := newBurstFixture(t)
	burst, err := beginCPUBurst(t.Context(), f.roots, f.control(), f.uid, f.read)
	if err != nil {
		t.Fatal(err)
	}
	f.setDoc(nil)
	burst.End(f.uid)
	var block unix.CPUSet
	block.Set(f.first)
	if got := f.affinity(t); got != block {
		t.Fatalf("after End with no record the device has %v, want the starting block %v", got, block)
	}
}

// SEC-2668 LOW-1: the hold widens the unit the session record names, never one run/launch.stdout (the device can write it)
// names, and does not read that file at all.
func TestCPUBurstTakesItsUnitFromTheSessionRecord(t *testing.T) {
	t.Run("a forged launch record names another unit", func(t *testing.T) {
		f := newBurstFixture(t)
		const decoy = "ios-linux-app-h85-I-20261125T000000Z-decoy0"
		app := filepath.Join(f.roots.cgroup, "user.slice", fmt.Sprintf("user-%d.slice", f.uid), fmt.Sprintf("user@%d.service", f.uid), "app.slice")
		if err := os.Rename(filepath.Join(app, burstUnit), filepath.Join(app, decoy+".service")); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(f.run, "run", "launch.stdout"), []byte(fmt.Sprintf(`{"unit": %q}`+"\n", decoy)), 0o600); err != nil {
			t.Fatal(err)
		}
		before := f.affinity(t)
		burst, err := beginCPUBurst(t.Context(), f.roots, f.control(), f.uid, f.read)
		if !errors.Is(err, ErrNoCPUBurst) || burst.Active() {
			t.Fatalf("burst = %v, %v; the forged record's unit was widened", burst.Active(), err)
		}
		if got := f.affinity(t); got != before {
			t.Fatalf("affinity changed to %v", got)
		}
	})
	t.Run("no launch record, or a FIFO in its place, is not read", func(t *testing.T) {
		f := newBurstFixture(t)
		if err := unix.Mkfifo(filepath.Join(f.run, "run", "launch.stdout"), 0o600); err != nil {
			t.Skip(err)
		}
		done := make(chan error, 1)
		go func() {
			burst, err := beginCPUBurst(t.Context(), f.roots, f.control(), f.uid, f.read)
			burst.End(f.uid)
			done <- err
		}()
		select {
		case err := <-done:
			if err != nil {
				t.Fatalf("err = %v, want the session's own unit widened", err)
			}
		case <-time.After(2 * time.Second):
			t.Fatal("a FIFO in the run folder hung the tap")
		}
	})
	t.Run("the cgroup of another user is not reached", func(t *testing.T) {
		f := newBurstFixture(t)
		session := f.control()
		session.Endpoint.UID = f.uid + 1
		if _, err := beginCPUBurst(t.Context(), f.roots, session, f.uid+1, f.read); !errors.Is(err, ErrNoCPUBurst) {
			t.Fatalf("another user's unit was widened: %v", err)
		}
	})
}

func TestCPUBurstOptInFileMustBeRootsRegularFile(t *testing.T) {
	noBurstSwitch(t)
	file := filepath.Join(t.TempDir(), "cpu-burst")
	if err := os.WriteFile(file, []byte("1"), 0o600); err != nil {
		t.Fatal(err)
	}
	mine := rootUID() //nolint:gosec // a user id
	if !cpuBurstEnabled(burstRoots{optIn: file, optInOwner: mine}) {
		t.Fatal("the owner's file did not turn the hold on")
	}
	if cpuBurstEnabled(burstRoots{optIn: file, optInOwner: mine + 1}) {
		t.Fatal("a file owned by someone other than the admin turned the hold on")
	}
	if cpuBurstEnabled(burstRoots{optIn: filepath.Dir(file), optInOwner: mine}) {
		t.Fatal("a directory turned the hold on")
	}
}

// rootUID is the test user's id, standing in for root as the opt-in file's owner.
func rootUID() uint32 { return uint32(os.Getuid()) } //nolint:gosec // a user id
