package local

import (
	"context"
	"net"
	"path/filepath"
	"strings"
	"sync"
	"testing"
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
	w.done(at(950))
	if quick.String() != "" {
		t.Fatalf("an answer within a second is worth no line: %q", quick.String())
	}
	var short strings.Builder
	w = &coreWait{begun: t0, w: &short, tty: true}
	w.look(at(1000))
	w.look(at(2100))
	w.done(at(2200))
	if want := "\r\x1b[K  ⠙ Waiting for Frostline · 1 s\r\x1b[K  ⠹ Waiting for Frostline · 2 s\r\x1b[K"; short.String() != want {
		t.Fatalf("terminal: %q\nwant %q", short.String(), want)
	}
	var long strings.Builder
	w = &coreWait{begun: t0, w: &long, tty: true, booted: true}
	w.look(at(23000))
	w.done(at(23000))
	if want := "\r\x1b[K  ⠙ Waiting for Frostline, the machine was just switched on · 23 s\r\x1b[K" +
		"  Frostline took 23 s to answer: the machine was just switched on\n"; long.String() != want {
		t.Fatalf("after a boot: %q\nwant %q", long.String(), want)
	}
	var plain strings.Builder
	w = &coreWait{begun: t0, w: &plain, booted: true}
	for _, ms := range []int{1000, 14900, 15000, 24900, 25000} {
		w.look(at(ms))
	}
	w.done(at(26000))
	if want := "frostline up: waiting for Frostline, the machine was just switched on, 15 s so far\n" +
		"frostline up: waiting for Frostline, the machine was just switched on, 25 s so far\n"; plain.String() != want {
		t.Fatalf("not a terminal: %q\nwant %q", plain.String(), want)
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
func TestAnUpThatWaitsForTheCoreSaysSo(t *testing.T) {
	t.Parallel()
	for name, tc := range map[string]struct {
		env  map[string]string
		verb wire.VerbName
		said bool
	}{"up": {nil, "up", true}, "another command": {nil, "look", false}, "no progress": {map[string]string{"FROSTLINE_NO_PROGRESS": "1"}, "up", false}} {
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
			go answerLate(listener, waitShown+3*waitDraw)
			if _, err = (Client{Socket: socket}).Call(t.Context(), call, nil, Streams{Stdout: seen, Stderr: seen}, nil, nil); err != nil {
				t.Fatal(err)
			}
			waited, _, core := strings.Cut(seen.String(), "\r\x1b[Kfrom the core\n")
			if tc.said != (core && strings.Contains(waited, "Waiting for Frostline")) || !tc.said && seen.String() != "from the core\n" {
				t.Fatalf("on the screen: %q", seen.String())
			}
		})
	}
}

func answerLate(listener net.Listener, after time.Duration) {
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
