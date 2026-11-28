//go:build linux

package wire

import (
	"encoding/hex"
	"errors"
	"os"
	"os/exec"
	"testing"
)

// writeFromChild writes b to the client end of the connection from another process (the test binary in helper mode),
// as a process that inherited or was handed the socket would.
func writeFromChild(t *testing.T, client *Conn, b []byte) int {
	t.Helper()
	f, err := client.Unix().File()
	check(t, err)
	t.Cleanup(func() { _ = f.Close() })
	cmd := exec.CommandContext(t.Context(), os.Args[0], "-test.run=^TestWireHelper$") //nolint:gosec // the test binary
	cmd.Env = append(os.Environ(), "FROSTLINE_WIRE_HELPER="+hex.EncodeToString(b))
	cmd.ExtraFiles = []*os.File{f}
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("helper: %v %s", err, out)
	}
	return cmd.Process.Pid
}

// TestWireHelper is the helper process: it writes FROSTLINE_WIRE_HELPER's bytes to fd 3.
func TestWireHelper(t *testing.T) {
	data := os.Getenv("FROSTLINE_WIRE_HELPER")
	if data == "" {
		t.Skip("helper mode only")
	}
	b, err := hex.DecodeString(data)
	check(t, err)
	if _, err := os.NewFile(3, "conn").Write(b); err != nil {
		t.Fatal(err)
	}
}

func TestTheCallsSenderIsTheProcessThatWroteIt(t *testing.T) {
	client, server := pair(t)
	buf, err := AppendFrame([]byte{}, sampleCall())
	check(t, err)
	pid := writeFromChild(t, client, buf)
	if _, _, err := server.Recv(); err != nil {
		t.Fatal(err)
	}
	s := server.Sender()
	if s == nil || int(s.PID) != pid || s.Pidfd == nil || int(s.UID) != os.Getuid() {
		t.Fatalf("sender %+v, want pid %d", s, pid)
	}
}

func TestACallWrittenByTwoProcessesIsRefused(t *testing.T) {
	client, server := pair(t)
	buf, err := AppendFrame([]byte{}, sampleCall())
	check(t, err)
	if len(buf) < 8 {
		t.Fatal("short")
	}
	rawSend(t, client, buf[:6]) // the opener starts the call
	writeFromChild(t, client, buf[6:])
	if _, _, err := server.Recv(); !errors.Is(err, ErrProtocol) {
		t.Fatalf("got %v", err)
	}
}

func TestAFrameFromAnotherProcessAfterTheCallIsRefused(t *testing.T) {
	client, server := pair(t)
	check(t, client.Send(sampleCall()))
	if _, _, err := server.Recv(); err != nil {
		t.Fatal(err)
	}
	stdin, err := AppendFrame([]byte{}, Stdin{B64: []byte("x")})
	check(t, err)
	writeFromChild(t, client, stdin) // a process the socket was handed to
	if _, _, err := server.Recv(); !errors.Is(err, ErrProtocol) {
		t.Fatalf("got %v", err)
	}
	// The opener itself may still send.
	client2, server2 := pair(t)
	check(t, client2.Send(sampleCall()))
	if _, _, err := server2.Recv(); err != nil {
		t.Fatal(err)
	}
	check(t, client2.Send(Stdin{B64: []byte("x")}))
	if _, _, err := server2.Recv(); err != nil {
		t.Fatal(err)
	}
}

// Close is how the service cancels a call, so it runs while the connection is still being read: frostline serve's MCP pipe
// closes a session whose client is still sending. Under -race this is the test.
func TestCloseWhileTheClientIsStillSending(t *testing.T) {
	for range 20 {
		client, server := pair(t)
		check(t, client.Send(sampleCall()))
		if _, _, err := server.Recv(); err != nil {
			t.Fatal(err)
		}
		started, read := make(chan struct{}), make(chan struct{})
		go func() {
			defer close(read)
			first := true
			for {
				if _, _, err := server.Recv(); err != nil {
					break
				}
				if first {
					first = false
					close(started)
				}
			}
		}()
		sent := make(chan struct{})
		go func() {
			defer close(sent)
			for client.Send(Stdin{B64: []byte("x")}) == nil {
			}
		}()
		<-started
		_ = server.Close()
		<-read
		_ = client.Close()
		<-sent
	}
}
