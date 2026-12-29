package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
)

func TestTheArgumentOfARest(t *testing.T) {
	if got := restText([]syscall.Signal{syscall.SIGINT, syscall.SIGTERM}, restItem{'p', 4711}, restItem{'f', 5}); got != "@r000000000000004002p00001267f00000005" {
		t.Errorf("restText = %q", got)
	}
	if got := restWatch("/etc/x", 0xabc, 10*time.Second); got != "s0000000a0000000000000abc/etc/x" {
		t.Errorf("restWatch = %q", got)
	}
	for _, c := range []struct {
		text string
		sig  syscall.Signal
		done bool
	}{
		{"@r000000000000004002f00000005", 0, false}, // a build without it never took it
		{"@w0f0000000000004002f00000005", syscall.SIGTERM, true},
		{"@w000000000000000000", 0, true},
		{"@", 0, false},
	} {
		if sig, done := restEnd(c.text); sig != c.sig || done != c.done {
			t.Errorf("restEnd(%q) = %v, %v", c.text, sig, done)
		}
	}
}

// A personality that a test runs in its own process must not go to rest: that is an exec of this program.
func init() { canRest = false }

// restProgram is the program as the kit builds it, with its own entry point.
func restProgram(t *testing.T) string {
	t.Helper()
	if runtime.GOARCH != "arm64" {
		t.Skip("a wait before the runtime is written for arm64 only")
	}
	bin := filepath.Join(t.TempDir(), "frostline-resident")
	build := exec.CommandContext(t.Context(), "bash", "build.sh", bin)
	build.Env = append(os.Environ(), "GOTOOLCHAIN=local")
	if out, err := build.CombinedOutput(); err != nil {
		t.Fatalf("build.sh: %v: %s", err, out)
	}
	return bin
}

// words is what a program said, read while it may still speak.
type words struct {
	mu   sync.Mutex
	text []byte
}

func (w *words) Write(p []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.text = append(w.text, p...)
	return len(p), nil
}

func (w *words) String() string {
	w.mu.Lock()
	defer w.mu.Unlock()
	return string(w.text)
}

type resting struct {
	*exec.Cmd
	out words
}

// rest starts the program with the argument TEXT and makes sure that it rests: one thread, next to no memory, no way in for a peer.
func rest(t *testing.T, bin, text string, files []*os.File, args ...string) *resting {
	t.Helper()
	r := &resting{Cmd: exec.CommandContext(t.Context(), bin, append([]string{text}, args...)...)} //nolint:gosec // this test's own build
	r.Stdout, r.Stderr, r.ExtraFiles = &r.out, &r.out, files
	if err := r.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = r.Process.Kill(); _ = r.Wait() })
	proc := "/proc/" + strconv.Itoa(r.Process.Pid)
	var status []byte
	for end := time.Now().Add(10 * time.Second); ; time.Sleep(5 * time.Millisecond) {
		status, _ = os.ReadFile(proc + "/status")
		if bytes.HasPrefix(status, []byte("Name:\tfrostline-resid\n")) && bytes.Contains(status, []byte("State:\tS")) {
			break
		}
		if time.Now().After(end) {
			t.Fatalf("no rest: %s%s", status, r.out.String())
		}
	}
	field := func(name string) int {
		m := regexp.MustCompile(name + `:\s+(\d+)`).FindSubmatch(status)
		if m == nil {
			t.Fatalf("no %s in %s", name, status)
		}
		n, _ := strconv.Atoi(string(m[1]))
		return n
	}
	if threads, held := field("Threads"), field("RssAnon"); threads != 1 || held > 128 {
		t.Errorf("at rest it has %d threads and holds %d KiB: the runtime has started", threads, held)
	}
	if _, err := os.Readlink(proc + "/root"); os.Geteuid() != 0 && !errors.Is(err, syscall.EACCES) {
		t.Errorf("a process of the same user could read its root: %v", err)
	}
	return r
}

func (r *resting) ends(t *testing.T, within time.Duration) int {
	t.Helper()
	done := make(chan error, 1)
	go func() { done <- r.Wait() }()
	select {
	case <-done:
		if ws, ok := r.ProcessState.Sys().(syscall.WaitStatus); ok && ws.Signaled() {
			return -int(ws.Signal())
		}
		return r.ProcessState.ExitCode()
	case <-time.After(within):
		t.Fatalf("still there after %v: %s", within, r.out.String())
		return 0
	}
}

// What ends a rest: each kind once, by the personality that only says that the runtime has started.
func TestWhatEndsARest(t *testing.T) {
	bin, dir := restProgram(t), t.TempDir()
	const nobody, said = "@r000000000000000000", "frostline-resident 1\n"
	over := func(t *testing.T, r *resting) {
		t.Helper()
		if code := r.ends(t, 10*time.Second); code != 0 || r.out.String() != said {
			t.Errorf("exit %d, said %q", code, r.out.String())
		}
	}
	asleep := func(t *testing.T, r *resting, d time.Duration) {
		t.Helper()
		time.Sleep(d)
		if st := procState(r.Process.Pid); st != "S" || r.out.String() != "" {
			t.Fatalf("it did not rest on: %q, %q", st, r.out.String())
		}
	}
	t.Run("a descriptor", func(t *testing.T) {
		in, out, err := os.Pipe()
		if err != nil {
			t.Fatal(err)
		}
		defer func() { _ = in.Close(); _ = out.Close() }()
		for _, kind := range []string{"f", "x"} {
			r := rest(t, bin, nobody+kind+"00000003", []*os.File{in}, "version")
			asleep(t, r, 200*time.Millisecond)
			_, _ = out.WriteString("x")
			over(t, r)
			_, _ = in.Read(make([]byte, 1))
		}
	})
	t.Run("a process", func(t *testing.T) {
		other := exec.CommandContext(t.Context(), "sleep", "30")
		if err := other.Start(); err != nil {
			t.Fatal(err)
		}
		text := restText(nil, restItem{'p', other.Process.Pid})
		r := rest(t, bin, text, nil, "version")
		asleep(t, r, 200*time.Millisecond)
		_ = other.Process.Kill()
		over(t, r) // not reaped yet: its end is what counts
		_ = other.Wait()
		gone := exec.CommandContext(t.Context(), bin, text, "version") //nolint:gosec // this test's own build
		if out, err := gone.Output(); err != nil || string(out) != said {
			t.Errorf("a process that is gone already: %q, %v", out, err)
		}
	})
	t.Run("a lock", func(t *testing.T) {
		path := filepath.Join(dir, "page")
		if err := os.WriteFile(path, []byte("x"), 0o600); err != nil {
			t.Fatal(err)
		}
		held, _ := os.Open(path)
		wants, _ := os.Open(path)
		defer func() { _ = wants.Close() }()
		if err := syscall.Flock(int(held.Fd()), syscall.LOCK_EX); err != nil {
			t.Fatal(err)
		}
		r := rest(t, bin, nobody+"l00000003", []*os.File{wants}, "version")
		asleep(t, r, 200*time.Millisecond)
		_ = held.Close()
		over(t, r)
	})
	t.Run("time", func(t *testing.T) {
		began := time.Now()
		r := rest(t, bin, nobody+"t00000002", nil, "version")
		over(t, r)
		if took := time.Since(began); took < time.Second || took > 8*time.Second {
			t.Errorf("two seconds were %v", took)
		}
	})
	t.Run("a path", func(t *testing.T) {
		path := filepath.Join(dir, "resolv.conf")
		for _, act := range []func() error{
			func() error { return os.WriteFile(path, []byte("one"), 0o600) },   // it was not there
			func() error { return os.WriteFile(path, []byte("three"), 0o600) }, // written in its place
			func() error { // another file at its place, alike in size and time
				st, err := os.Stat(path)
				return errors.Join(err, os.WriteFile(path+".new", []byte("seven"), 0o600), os.Chtimes(path+".new", st.ModTime(), st.ModTime()), os.Rename(path+".new", path))
			},
			func() error { return os.Remove(path) },
		} {
			r := rest(t, bin, nobody+restWatch(path, statSum(path), time.Second), nil, "version")
			asleep(t, r, 1200*time.Millisecond)
			if err := act(); err != nil {
				t.Fatal(err)
			}
			over(t, r)
		}
		r := rest(t, bin, nobody+restWatch(path, 1, time.Second), nil, "version") // it changed before the rest began
		over(t, r)
	})
	t.Run("nothing that it knows", func(t *testing.T) {
		for _, text := range []string{nobody + "?00000003", nobody + "f7fffffff", "@"} {
			r := exec.CommandContext(t.Context(), bin, text, "version") //nolint:gosec // this test's own build
			if out, err := r.Output(); err != nil || string(out) != said {
				t.Errorf("%q: %q, %v", text, out, err)
			}
		}
	})
	t.Run("a stop and going on", func(t *testing.T) {
		in, out, _ := os.Pipe()
		defer func() { _ = in.Close(); _ = out.Close() }()
		r := rest(t, bin, nobody+"f00000003", []*os.File{in}, "version")
		_ = r.Process.Signal(syscall.SIGSTOP)
		time.Sleep(50 * time.Millisecond)
		_ = r.Process.Signal(syscall.SIGCONT)
		asleep(t, r, 200*time.Millisecond)
		_ = out.Close()
		over(t, r)
	})
}

// A stand-in of the namespace service's process, at rest: a stop signal goes to the service as before, and the end comes back.
func TestARestingStandInPassesOnSignalsAndTheEnd(t *testing.T) {
	bin := restProgram(t)
	start := func(t *testing.T) (*resting, *os.File) {
		t.Helper()
		pair, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_STREAM|syscall.SOCK_CLOEXEC, 0)
		if err != nil {
			t.Fatal(err)
		}
		theirs, ours := os.NewFile(uintptr(pair[0]), "theirs"), os.NewFile(uintptr(pair[1]), "ours")
		stops := []syscall.Signal{syscall.SIGTERM, syscall.SIGINT, syscall.SIGHUP, syscall.SIGQUIT, syscall.SIGUSR1, syscall.SIGUSR2}
		r := rest(t, bin, restText(stops, restItem{'f', 3}), []*os.File{theirs}, "launch-wait", "3")
		_ = theirs.Close()
		t.Cleanup(func() { _ = ours.Close() })
		return r, ours
	}
	say := func(t *testing.T, to io.Writer, end map[string]any) {
		t.Helper()
		body, _ := json.Marshal(end)
		if _, err := to.Write(append(binary.BigEndian.AppendUint32(nil, uint32(len(body))), body...)); err != nil { //nolint:gosec // a few bytes
			t.Fatal(err)
		}
	}
	t.Run("the end", func(t *testing.T) {
		r, service := start(t)
		say(t, service, map[string]any{"exit": 7})
		if code := r.ends(t, 10*time.Second); code != 7 {
			t.Errorf("exit %d: %s", code, r.out.String())
		}
	})
	t.Run("the service is gone", func(t *testing.T) {
		r, service := start(t)
		_ = service.Close()
		if code := r.ends(t, 10*time.Second); code != 2 || !strings.Contains(r.out.String(), "closed the connection") {
			t.Errorf("exit %d: %s", code, r.out.String())
		}
	})
	for _, sig := range []syscall.Signal{syscall.SIGTERM, syscall.SIGINT, syscall.SIGHUP, syscall.SIGUSR2} {
		t.Run(sig.String(), func(t *testing.T) {
			r, service := start(t)
			_ = r.Process.Signal(sig)
			in := bufio.NewReader(service)
			head := make([]byte, 4)
			_ = service.SetReadDeadline(time.Now().Add(10 * time.Second))
			if _, err := io.ReadFull(in, head); err != nil {
				t.Fatalf("no word of the signal: %v (%s)", err, r.out.String())
			}
			body := make([]byte, binary.BigEndian.Uint32(head))
			_, _ = io.ReadFull(in, body)
			if string(body) != `{"signal":`+strconv.Itoa(int(sig))+`}` {
				t.Errorf("the service was told %s", body)
			}
			say(t, service, map[string]any{"signal": int(sig)})
			if code := r.ends(t, 10*time.Second); code != -int(sig) {
				t.Errorf("ended with %d: %s", code, r.out.String())
			}
		})
	}
}

// again waits until the running program is at rest again by itself, and gives its arguments.
func (r *resting) again(t *testing.T) string {
	t.Helper()
	proc := "/proc/" + strconv.Itoa(r.Process.Pid)
	for end := time.Now().Add(restAfter + 20*time.Second); ; time.Sleep(50 * time.Millisecond) {
		args, _ := os.ReadFile(proc + "/cmdline")
		status, _ := os.ReadFile(proc + "/status")
		if bytes.Contains(args, []byte("\x00@r00")) && bytes.Contains(status, []byte("\nThreads:\t1\n")) && bytes.Contains(status, []byte("State:\tS")) {
			return string(args)
		}
		if time.Now().After(end) {
			t.Fatalf("it never went to rest: %q %s", args, r.out.String())
		}
	}
}

// The personalities go to rest by themselves and still do what they wait for when it comes: the whole way, from the kit's program awake
// to the exec back into Python (here a shell that says what it was given).
func TestWhoWentToRestByItselfStillDoesItsWork(t *testing.T) {
	bin := restProgram(t)
	start := func(t *testing.T, dir string, files []*os.File, args ...string) *resting {
		t.Helper()
		r := &resting{Cmd: exec.CommandContext(t.Context(), bin, args...)} //nolint:gosec // this test's own build
		r.Dir, r.Stdout, r.Stderr, r.ExtraFiles = dir, &r.out, &r.out, files
		if err := r.Start(); err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = r.Process.Kill(); _ = r.Wait() })
		return r
	}
	t.Run("a shader's request", func(t *testing.T) {
		t.Parallel()
		h, key := mslCache(t), strings.Repeat("a1", 32)
		r := start(t, "", nil, "msl-hold", "--cache", filepath.Dir(h.req), "--", "/bin/echo", "back")
		if args := r.again(t); !strings.Contains(args, h.req) {
			t.Errorf("no look at the folder itself: %q", args)
		}
		putFile(t, filepath.Join(h.req, key+".json"))
		if code := r.ends(t, 3*time.Second); code != 0 || r.out.String() != "back --woken "+key+"\n" {
			t.Errorf("exit %d: %s", code, r.out.String())
		}
	})
	t.Run("a launch's time", func(t *testing.T) {
		t.Parallel()
		dir, began := t.TempDir(), time.Now()
		plan := `{"kind": "k", "timeout": 3, "output_root": "/nonexistent", "argv": ["sleep", "60"], "env": {"PATH": "/usr/bin:/bin"}}`
		if err := os.WriteFile(filepath.Join(dir, "launch.json"), []byte(plan), 0o600); err != nil {
			t.Fatal(err)
		}
		program, err := os.ReadFile(bin)
		if err != nil {
			t.Fatal(err)
		}
		pin := sha256.Sum256(program)
		r := start(t, dir, nil, "launch-worker", "--sha256", hex.EncodeToString(pin[:]))
		r.again(t)
		code := r.ends(t, 15*time.Second)
		done, _ := os.ReadFile(filepath.Join(dir, "completion.json"))
		if code != 0 || !bytes.Contains(done, []byte(`"actual_native_exit": -9`)) || time.Since(began) < 2*time.Second {
			t.Errorf("exit %d after %v: %s %s", code, time.Since(began), done, r.out.String())
		}
	})
	for event, act := range map[string]func(r, daemon *os.Process){
		"terminate": func(r, _ *os.Process) { _ = r.Signal(syscall.SIGTERM) },
		"interrupt": func(r, _ *os.Process) { _ = r.Signal(syscall.SIGINT) },
		"exited":    func(_, daemon *os.Process) { _ = daemon.Kill() },
	} {
		t.Run("the name service, "+event, func(t *testing.T) {
			t.Parallel()
			daemon := exec.CommandContext(t.Context(), "sleep", "90")
			if err := daemon.Start(); err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { _ = daemon.Process.Kill(); _ = daemon.Wait() })
			before := map[string]any{}
			if text, err := os.ReadFile(resolverFile); err == nil {
				sum := sha256.Sum256(text)
				before["sha256"] = hex.EncodeToString(sum[:])
			}
			fd, sum, err := writeHandoff(map[string]any{"kind": "dnssd-hold", "v": 1, "child_pid": daemon.Process.Pid,
				"deadline_monotonic": monoNow() + 80, "before": before})
			if err != nil {
				t.Fatal(err)
			}
			record := os.NewFile(uintptr(fd), "record") //nolint:gosec // a descriptor
			defer func() { _ = record.Close() }()
			r := start(t, "", []*os.File{record}, "dnssd-hold", "--handoff-fd", "3", "--handoff-sha256", sum, "--",
				"/bin/sh", "-c", `cat "/proc/self/fd/$2"`, "sh")
			if args := r.again(t); !strings.Contains(args, resolverFile) {
				t.Errorf("no look at the DNS servers: %q", args)
			}
			act(r.Process, daemon.Process)
			if code := r.ends(t, 10*time.Second); code != 0 || !strings.Contains(r.out.String(), `"event":"`+event+`"`) {
				t.Errorf("exit %d: %s", code, r.out.String())
			}
		})
	}
}

// One that was woken is likely to be asked again soon: it stays awake for a while, and one that never slept goes at once.
func TestOneThatWasWokenStaysAwakeForAWhile(t *testing.T) {
	was, could := rested, canRest
	defer func() { rested, canRest = was, could }()
	for _, c := range []struct {
		can, rested bool
		quiet       time.Duration
		want        bool
	}{{true, false, 0, true}, {true, true, restAfter / 2, false}, {true, true, restAfter + time.Second, true}, {false, true, time.Hour, false}} {
		canRest, rested = c.can, c.rested
		if got := restDue(time.Now().Add(-c.quiet)); got != c.want {
			t.Errorf("can %v, rested %v, quiet for %v: %v", c.can, c.rested, c.quiet, got)
		}
	}
}
