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

type burstFixture struct {
	run    string
	state  string
	roots  burstRoots
	host   unix.CPUSet
	pid    int
	first  int
	second int
	uid    uint32
}

// newBurstFixture starts a child pinned to one CPU, names it in a fake unit cgroup and writes a session record whose block is that CPU.
func newBurstFixture(t *testing.T) *burstFixture {
	t.Helper()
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
	if err := os.WriteFile(filepath.Join(run, "session.json"), []byte(fmt.Sprintf(`{"id":"d","cpus":[%d]}`, first)), 0o600); err != nil {
		t.Fatal(err)
	}
	launch := fmt.Sprintf(`{"unit": %q, "other": 1}`+"\n", burstUnit)
	if err := os.WriteFile(filepath.Join(run, "run", "launch.stdout"), []byte(launch), 0o600); err != nil {
		t.Fatal(err)
	}
	return &burstFixture{run: run, state: state, pid: child.Process.Pid, uid: uid, host: host, first: first, second: second, roots: burstRoots{cgroup: root, proc: "/proc", optIn: optIn, optInOwner: uid}}
}

// control is the session record the host read for the fixture's device.
func (f *burstFixture) control() *ControlSession {
	return &ControlSession{Run: f.run, Endpoint: ControlEndpoint{Root: f.state, UID: f.uid}}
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
	burst, err := beginCPUBurst(f.roots, f.control(), f.uid)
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
	burst, err := beginCPUBurst(f.roots, f.control(), f.uid)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(f.run, "session.json"), []byte(fmt.Sprintf(`{"id":"d","cpus":[%d]}`, f.second)), 0o600); err != nil {
		t.Fatal(err)
	}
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
			if err := os.WriteFile(filepath.Join(f.run, "session.json"), []byte(`{"id":"d"}`), 0o600); err != nil {
				t.Fatal(err)
			}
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
			if err := os.WriteFile(filepath.Join(f.run, "session.json"), []byte(`{"id":"d","cpus":`+all+`]}`), 0o600); err != nil {
				t.Fatal(err)
			}
		},
		"no launch record": func(t *testing.T, f *burstFixture) {
			t.Helper()
			if err := os.Remove(filepath.Join(f.run, "run", "launch.stdout")); err != nil {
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
			burst, err := beginCPUBurst(f.roots, f.control(), uid)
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
	if burst, err := beginCPUBurst(f.roots, f.control(), f.uid); !errors.Is(err, ErrNoCPUBurst) || burst.Active() {
		t.Fatalf("burst started with the switch off: %v", err)
	}
	if got := f.affinity(t); got != before {
		t.Fatalf("affinity changed to %v", got)
	}
}

func TestLaunchUnit(t *testing.T) {
	good := `noise "unit": 5 {"x": 1, "unit": "ios-linux-app-h85-I-20261125T1Z-a.service", "y": 2}`
	if name, ok := launchUnit([]byte(good)); !ok || name != "ios-linux-app-h85-I-20261125T1Z-a.service" {
		t.Fatalf("launchUnit = %q, %v", name, ok)
	}
	for _, bad := range []string{``, `{"unit": "../../etc/passwd"}`, `{"unit": "other.service"}`, `{"unit": 7}`, `{"unit": "ios-linux-app-x`} {
		if name, ok := launchUnit([]byte(bad)); ok {
			t.Fatalf("launchUnit(%q) = %q, want none", bad, name)
		}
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
	os.Unsetenv("FROSTLINE_CPU_BURST") //nolint:errcheck,gosec // restored by t.Setenv's cleanup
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
	burst, err := beginCPUBurst(f.roots, f.control(), f.uid)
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
	os.Unsetenv("FROSTLINE_CPU_BURST")                       //nolint:errcheck,gosec // a clean slate for this test
	t.Cleanup(func() { os.Unsetenv("FROSTLINE_CPU_BURST") }) //nolint:errcheck,gosec // leave no switch behind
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
	burst, err := beginCPUBurst(f.roots, f.control(), f.uid)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(filepath.Join(f.run, "session.json")); err != nil { // the record cannot be read when the verb ends
		t.Fatal(err)
	}
	burst.End(f.uid)
	var block unix.CPUSet
	block.Set(f.first)
	if got := f.affinity(t); got != block {
		t.Fatalf("after End with no record the device has %v, want the starting block %v", got, block)
	}
}

func TestCPUBurstRunRecordsAreReadSafely(t *testing.T) {
	t.Run("a FIFO in place of the record does not hang", func(t *testing.T) {
		f := newBurstFixture(t)
		path := filepath.Join(f.run, "run", "launch.stdout")
		if err := os.Remove(path); err != nil {
			t.Fatal(err)
		}
		if err := unix.Mkfifo(path, 0o600); err != nil {
			t.Skip(err)
		}
		done := make(chan error, 1)
		go func() { _, err := beginCPUBurst(f.roots, f.control(), f.uid); done <- err }()
		select {
		case err := <-done:
			if !errors.Is(err, ErrNoCPUBurst) {
				t.Fatalf("err = %v, want no burst", err)
			}
		case <-time.After(2 * time.Second):
			t.Fatal("a FIFO in the run folder hung the tap")
		}
	})
	t.Run("a link in place of the record is refused", func(t *testing.T) {
		f := newBurstFixture(t)
		path := filepath.Join(f.run, "session.json")
		other := filepath.Join(f.state, "elsewhere.json")
		body, _ := os.ReadFile(path) //nolint:gosec // a test file
		if err := os.WriteFile(other, body, 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Remove(path); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(other, path); err != nil {
			t.Fatal(err)
		}
		if _, err := beginCPUBurst(f.roots, f.control(), f.uid); !errors.Is(err, ErrNoCPUBurst) {
			t.Fatalf("a linked run record was read: %v", err)
		}
	})
	t.Run("a run outside the host runs folder is refused", func(t *testing.T) {
		f := newBurstFixture(t)
		session := f.control()
		session.Run = filepath.Join(f.state, "elsewhere", "run-1")
		if _, err := beginCPUBurst(f.roots, session, f.uid); !errors.Is(err, ErrNoCPUBurst) {
			t.Fatalf("a run outside runs was read: %v", err)
		}
	})
	t.Run("a record of another user is refused", func(t *testing.T) {
		f := newBurstFixture(t)
		session := f.control()
		session.Endpoint.UID = f.uid + 1 // the host user is someone else: the files are not theirs
		if _, err := beginCPUBurst(f.roots, session, f.uid+1); !errors.Is(err, ErrNoCPUBurst) {
			t.Fatalf("a record of another user was read: %v", err)
		}
	})
	t.Run("an oversized record is refused", func(t *testing.T) {
		f := newBurstFixture(t)
		big := strings.Repeat("x", maxRunRecordBytes+1)
		if err := os.WriteFile(filepath.Join(f.run, "run", "launch.stdout"), []byte(big), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := beginCPUBurst(f.roots, f.control(), f.uid); !errors.Is(err, ErrNoCPUBurst) {
			t.Fatalf("an oversized record was read: %v", err)
		}
	})
}

func TestCPUBurstOptInFileMustBeRootsRegularFile(t *testing.T) {
	os.Unsetenv("FROSTLINE_CPU_BURST")                       //nolint:errcheck,gosec // a clean slate for this test
	t.Cleanup(func() { os.Unsetenv("FROSTLINE_CPU_BURST") }) //nolint:errcheck,gosec // leave no switch behind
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
