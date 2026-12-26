package rn

import (
	"bufio"
	"net"
	"os"
	"path/filepath"
	"testing"
)

// serveControl answers every question to a session's control socket with answer.
func serveControl(t *testing.T, socket, answer string) {
	t.Helper()
	listener, err := new(net.ListenConfig).Listen(t.Context(), "unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = listener.Close() })
	go func() {
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			_, _ = bufio.NewReader(conn).ReadString('\n')
			_, _ = conn.Write([]byte(answer + "\n"))
			_ = conn.Close()
		}
	}()
}

// The console of a device is Metro's log of its running session, and asking for it makes nothing.
func TestTheConsoleLogIsTheRunningSessions(t *testing.T) {
	home, err := os.MkdirTemp("", "rn") // a socket's path has a short limit
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(home) })
	env := &Env{Home: home, Device: "ada", Getenv: func(string) string { return "" }}
	if got := env.ConsoleLog(t.Context()); got != "" {
		t.Fatalf("no session: %q", got)
	}
	if left, _ := os.ReadDir(home); len(left) != 0 {
		t.Fatalf("a read made %v", left)
	}
	dir, err := env.stateDirectory()
	if err != nil {
		t.Fatal(err)
	}
	serveControl(t, filepath.Join(dir, "control"), `{"ok":true,"metro_log":"/work/metro.log"}`)
	if got := env.ConsoleLog(t.Context()); got != "/work/metro.log" {
		t.Fatalf("console %q", got)
	}
	if other := (&Env{Home: home, Device: "lin", Getenv: env.Getenv}).ConsoleLog(t.Context()); other != "" {
		t.Fatalf("another device has %q", other)
	}
}
