package local

import (
	"context"
	"net"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"testing/synctest"
	"time"

	boxapi "frostline/api/local"
	"frostline/api/wire"
	"frostline/internal/sampler"
)

func TestTheWaitForTheCoreIsSaid(t *testing.T) {
	t.Parallel()
	t0 := time.Unix(1_800_000_000, 0)
	at := func(ms int) time.Time { return t0.Add(time.Duration(ms) * time.Millisecond) }
	var quick strings.Builder
	w := &coreWait{begun: t0, w: &quick, tty: true}
	w.look(at(900))
	w.done(at(950), true)
	if quick.String() != "" {
		t.Fatalf("an answer within a second is worth no line: %q", quick.String())
	}
	var short strings.Builder
	w = &coreWait{begun: t0, w: &short, tty: true}
	w.look(at(1000))
	w.look(at(2100))
	w.done(at(2200), true)
	if want := "\r\x1b[K  ⠙ Waiting for Frostline · 1 s\r\x1b[K  ⠹ Waiting for Frostline · 2 s\r\x1b[K"; short.String() != want {
		t.Fatalf("terminal: %q\nwant %q", short.String(), want)
	}
	var long strings.Builder
	w = &coreWait{begun: t0, w: &long, tty: true}
	w.booted.Store(true)
	w.look(at(23000))
	w.done(at(23000), true)
	if want := "\r\x1b[K  ⠙ Waiting for Frostline, the machine was just switched on · 23 s\r\x1b[K" +
		"  Frostline took 23 s to answer: the machine was just switched on\n"; long.String() != want {
		t.Fatalf("after a boot: %q\nwant %q", long.String(), want)
	}
	var never strings.Builder
	w = &coreWait{begun: t0, w: &never, tty: true}
	w.look(at(23000))
	w.done(at(23000), false)
	if want := "\r\x1b[K  ⠙ Waiting for Frostline · 23 s\r\x1b[K"; never.String() != want {
		t.Fatalf("a core that never answered: %q\nwant %q", never.String(), want)
	}
	var plain strings.Builder
	w = &coreWait{begun: t0, w: &plain}
	w.booted.Store(true)
	for _, ms := range []int{1000, 14900, 15000, 24900, 25000} {
		w.look(at(ms))
	}
	w.done(at(26000), true)
	if want := "frostline up: waiting for Frostline, the machine was just switched on, 15 s so far\n" +
		"frostline up: waiting for Frostline, the machine was just switched on, 25 s so far\n"; plain.String() != want {
		t.Fatalf("not a terminal: %q\nwant %q", plain.String(), want)
	}
}

// An update and a boot at once: the update's sentence gave the reason, so the boot is not named as a second one.
func TestOneReasonIsEnough(t *testing.T) {
	t.Parallel()
	t0 := time.Unix(1_800_000_000, 0)
	update := []byte("Frostline is updating\n")
	for name, tc := range map[string]struct {
		want string
		tty  bool
	}{
		"terminal": {"\r\x1b[K  ⠙ Waiting for Frostline, " + bootReason + " · 2 s\r\x1b[KFrostline is updating\n" +
			"\r\x1b[K  ⠹ Waiting for Frostline · 17 s\r\x1b[K  Frostline took 17 s to answer\n", true},
		"not a terminal": {"Frostline is updating\nfrostline up: waiting for Frostline, 17 s so far\n", false},
	} {
		var out strings.Builder
		w := &coreWait{begun: t0, w: &out, tty: tc.tty}
		w.booted.Store(true)
		w.look(t0.Add(2 * time.Second))
		if n, err := w.Write(update); n != len(update) || err != nil {
			t.Fatalf("%s: wrote %d, %v", name, n, err)
		}
		w.look(t0.Add(17 * time.Second))
		w.done(t0.Add(17*time.Second), true)
		if out.String() != tc.want {
			t.Errorf("%s: %q\nwant %q", name, out.String(), tc.want)
		}
	}
}

// Who asks for JSON gets no drawing, on a terminal too: whole lines, the first after a while.
func TestJSONIsNotDrawnOver(t *testing.T) {
	t.Parallel()
	folder := t.TempDir()
	synctest.Test(t, func(t *testing.T) { // the 26 s take no time
		seen, asked := &screen{}, 0
		client := Client{
			Socket:    filepath.Join(folder, "absent.sock"),
			Wake:      func(ctx context.Context) error { return sampler.Pause(ctx, 26*time.Second) },
			AfterBoot: func(context.Context) bool { asked++; return true },
		}
		_, _ = client.Call(t.Context(), &wire.Call{Verb: "up", Output: wire.OutputJSON, TTY: wire.TTY{Stderr: true}}, nil, Streams{Stderr: seen}, nil, nil) //nolint:errcheck // only what it says counts here
		want := "frostline up: waiting for Frostline, " + bootReason + ", 15 s so far\nfrostline up: waiting for Frostline, " + bootReason + ", 25 s so far\n"
		if seen.String() != want || asked != 1 {
			t.Fatalf("on the screen: %q\nwant %q; systemd was asked %d times", seen.String(), want, asked)
		}
	})
}

// The front's own client has somebody to ask, and this machine says how long it is up.
func TestTheFrontCanNameTheBoot(t *testing.T) {
	t.Parallel()
	if DefaultClient().AfterBoot == nil || runtime.GOOS == "linux" && machineUp() <= 0 {
		t.Fatalf("the boot can never be named: the machine is up %s", machineUp())
	}
}

// screen is a stderr the wait's ticker and the call write to.
type screen struct {
	text strings.Builder
	mu   sync.Mutex
}

func (s *screen) Write(b []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.text.Write(b)
}

func (s *screen) String() string {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.text.String()
}

// A core that is slow to answer: an `up` says that it waits, the line is gone before the core's first word, and every other
// command stays silent.
func TestTheWaitIsSaid(t *testing.T) {
	t.Parallel()
	boot, none := func(context.Context) bool { return true }, func(context.Context) bool { return false }
	for name, tc := range map[string]struct {
		env    map[string]string
		after  func(context.Context) bool
		verb   wire.VerbName
		line   string
		absent string
		more   time.Duration
	}{
		"up":              {nil, none, "up", "Waiting for Frostline · ", bootReason, 0},
		"a long wait":     {nil, none, "up", "\r\x1b[K  Frostline took ", bootReason, waitTold - waitShown},
		"after a boot":    {nil, boot, "up", "Waiting for Frostline, " + bootReason + " · ", "Frostline took", 0},
		"nobody to ask":   {nil, nil, "up", "Waiting for Frostline · ", bootReason, 0},
		"another command": {nil, boot, "look", "", "", 0},
		"no progress":     {map[string]string{"FROSTLINE_NO_PROGRESS": "1"}, boot, "up", "", "", 0},
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			socket := filepath.Join(t.TempDir(), "core.sock")
			listener, err := (&net.ListenConfig{}).Listen(t.Context(), "unix", socket)
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = listener.Close() }()
			unix, ok := listener.(*net.UnixListener)
			if !ok {
				t.Fatal("not a Unix socket")
			}
			if err = boxapi.PassSenders(unix); err != nil {
				t.Fatal(err)
			}
			seen := &screen{}
			call := &wire.Call{V: wire.Version, ID: "a", Verb: tc.verb, Cwd: "/", Args: []byte("{}"), Reply: wire.ReplyText, Output: wire.OutputHuman, TTY: wire.TTY{Stderr: true}, Env: tc.env}
			go answerLate(listener, waitShown+3*waitDraw+tc.more)
			if _, err = (&Client{Socket: socket, AfterBoot: tc.after}).Call(t.Context(), call, nil, Streams{Stdout: seen, Stderr: seen}, nil, nil); err != nil {
				t.Fatal(err)
			}
			waited, core := strings.CutSuffix(seen.String(), "from the core\n")
			if tc.line == "" {
				if seen.String() != "from the core\n" {
					t.Fatalf("on the screen: %q", seen.String())
				}
				return
			}
			if !core || !strings.HasSuffix(waited, "\r\x1b[K") && tc.more == 0 || !strings.Contains(waited, tc.line) || tc.absent != "" && strings.Contains(waited, tc.absent) {
				t.Fatalf("on the screen: %q", seen.String())
			}
		})
	}
}

func answerLate(listener net.Listener, after time.Duration) { answer(listener, after, 0) }

// answer is a core that says something to its first call after a time, and is busy with it for another.
func answer(listener net.Listener, after, busy time.Duration) {
	socket, err := listener.Accept()
	if err != nil {
		return
	}
	unix, ok := socket.(*net.UnixConn)
	if !ok {
		return
	}
	conn, err := wire.NewServerConn(unix, time.Now().Add(5*time.Second))
	if err != nil {
		return
	}
	defer func() { _ = conn.Close() }()
	if _, _, err := conn.Recv(); err != nil {
		return
	}
	time.Sleep(after)
	for _, frame := range []wire.Frame{wire.Accepted{Call: "a-1"}, wire.Err{B64: []byte("from the core\n")}, wire.Exit{}} {
		if _, last := frame.(wire.Exit); last {
			time.Sleep(busy)
		}
		if conn.Send(frame) != nil {
			return
		}
	}
}

// A core that cannot be reached: the line is gone before the error is printed.
func TestTheWaitEndsWithTheCall(t *testing.T) {
	t.Parallel()
	seen := &screen{}
	call := &wire.Call{Verb: "up", TTY: wire.TTY{Stderr: true}}
	client := Client{Socket: filepath.Join(t.TempDir(), "absent.sock"), Wake: func(ctx context.Context) error {
		for !strings.Contains(seen.String(), "Waiting for Frostline") {
			if err := sampler.Pause(ctx, 5*time.Millisecond); err != nil {
				return err
			}
		}
		return nil
	}}
	if _, err := client.Call(t.Context(), call, nil, Streams{Stderr: seen}, nil, nil); err == nil || !strings.HasSuffix(seen.String(), " s\r\x1b[K") {
		t.Fatalf("%v, on the screen: %q", err, seen.String())
	}
}

// The boot is given as the reason only when it is known: a young machine, and a core that systemd has not seen ready yet.
func TestTheBootIsTheReasonOnlyForTheFirstStart(t *testing.T) {
	bin := t.TempDir()
	t.Setenv("PATH", bin)
	for name, tc := range map[string]struct {
		systemd string
		up      time.Duration
		want    bool
	}{
		"first start":            {"echo LoadState=loaded; echo ActiveEnterTimestampMonotonic=0", time.Minute, true},
		"not installed":          {"echo LoadState=not-found; echo ActiveEnterTimestampMonotonic=0", time.Minute, false},
		"was ready before":       {"echo LoadState=loaded; echo ActiveEnterTimestampMonotonic=41250000", time.Minute, false},
		"the machine is up long": {"echo LoadState=loaded; echo ActiveEnterTimestampMonotonic=0", justBooted, false},
		"the kernel is silent":   {"echo LoadState=loaded; echo ActiveEnterTimestampMonotonic=0", 0, false},
		"systemd is silent":      {"exit 1", time.Minute, false},
	} {
		script := "#!/bin/sh\n[ \"$*\" = \"--user show --property=LoadState,ActiveEnterTimestampMonotonic frostline-core.service\" ] || exit 1\n" + tc.systemd + "\n"
		if err := os.WriteFile(filepath.Join(bin, "systemctl"), []byte(script), 0o700); err != nil { //nolint:gosec // a program to run
			t.Fatal(err)
		}
		if got := firstStart(t.Context(), tc.up); got != tc.want {
			t.Errorf("%s: %v, want %v", name, got, tc.want)
		}
	}
}

// An `up` beside an update: the sentence about it is on a line of its own, and the wait's line goes on after it.
func TestTheUpdateIsSaidOnAClearLine(t *testing.T) {
	t.Parallel()
	folder := t.TempDir()
	lock := filepath.Join(folder, "core-switch.lock")
	seen := &screen{}
	call := &wire.Call{Verb: "up", TTY: wire.TTY{Stderr: true}}
	ctx, cancel := context.WithTimeout(t.Context(), waitShown+5*waitDraw)
	defer cancel()
	client := Client{Socket: filepath.Join(folder, "absent.sock"), Switch: lock, Wake: func(ctx context.Context) error {
		if err := sampler.Pause(ctx, waitShown+2*waitDraw); err != nil { // slow enough that the wait's line is there first
			return err
		}
		return os.WriteFile(lock, nil, 0o600) // the installer takes the lock while the call waits: a lock that is there already is seen before the line
	}}
	_, _ = client.Call(ctx, call, nil, Streams{Stderr: seen}, nil, nil) //nolint:errcheck // only what it says counts here
	before, after, said := strings.Cut(seen.String(), "\r\x1b[Kfrostline: Frostline is updating, the new kit is going in; this goes on by itself after it, usually within 20 s\n\r\x1b[K")
	if !said || !strings.Contains(before, "Waiting for Frostline · ") || !strings.Contains(after, "Waiting for Frostline · ") {
		t.Fatalf("on the screen: %q", seen.String())
	}
}

// A core that never answers, however long it was: the line is gone before the error, and nothing says that Frostline answered.
func TestNoAnswerIsNotToldAsOne(t *testing.T) {
	t.Parallel()
	folder := t.TempDir()
	synctest.Test(t, func(t *testing.T) { // the 23 s take no time
		seen := &screen{}
		client := Client{Socket: filepath.Join(folder, "absent.sock"), Wake: func(ctx context.Context) error { return sampler.Pause(ctx, 23*time.Second) }}
		_, err := client.Call(t.Context(), &wire.Call{Verb: "up", TTY: wire.TTY{Stderr: true}}, nil, Streams{Stderr: seen}, nil, nil)
		if said := seen.String(); err == nil || !strings.HasSuffix(said, "Waiting for Frostline · 23 s\r\x1b[K") && !strings.HasSuffix(said, "Waiting for Frostline · 22 s\r\x1b[K") {
			t.Fatalf("%v, on the screen: %q", err, said)
		}
	})
}
