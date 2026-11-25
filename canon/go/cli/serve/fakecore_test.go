package serve

import (
	"context"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"frostline/api/local"
	"frostline/api/wire"
)

// fakeCore listens on a Unix socket and answers each call with script.
func fakeCore(t *testing.T, script func(conn *wire.Conn, call wire.Call)) string {
	t.Helper()
	sock := filepath.Join(t.TempDir(), "core.sock")
	var lc net.ListenConfig
	ln, err := lc.Listen(context.Background(), "unix", sock)
	if err != nil {
		t.Fatal(err)
	}
	if ul, ok := ln.(*net.UnixListener); !ok || local.PassSenders(ul) != nil { // before any client connects, as the core
		t.Fatal("cannot pass senders on the fake core's listener")
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		for {
			c, aerr := ln.Accept()
			if aerr != nil {
				return
			}
			unix, _ := c.(*net.UnixConn)
			conn, cerr := wire.NewServerConn(unix, time.Now().Add(10*time.Second))
			if cerr != nil {
				_ = c.Close()
				continue
			}
			frame, _, rerr := conn.Recv()
			if call, ok := frame.(wire.Call); rerr == nil && ok {
				script(conn, call)
			}
			// Drain the client's bytes before closing, as the core reads its stream to the end: closing a Unix socket with
			// unread data resets the peer, which may then lose frames it had not read yet.
			_ = unix.SetReadDeadline(time.Now().Add(5 * time.Second))
			_, _ = io.Copy(io.Discard, unix)
			_ = conn.Close()
		}
	}()
	t.Cleanup(func() { _ = ln.Close(); <-done })
	return sock
}

// Open takes exactly one artifact named blob: a core that sends two is refused and no descriptor leaks to the caller.
func TestOpenRefusesASecondArtifact(t *testing.T) {
	f, err := os.CreateTemp(t.TempDir(), "b")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = f.Close() })
	sock := fakeCore(t, func(conn *wire.Conn, _ wire.Call) {
		a := wire.Artifact{Name: "blob", Kind: wire.ArtifactFile, Size: 0, Mode: 0o400}
		for _, frame := range []wire.Frame{a, a} {
			if err := conn.Send(frame, f); err != nil {
				t.Errorf("fake core: %v", err)
			}
		}
		if err := conn.Send(wire.Exit{Code: 0}); err != nil {
			t.Logf("fake core exit: %v", err)
		}
	})
	if opened, oerr := NewBlobs(sock).Open(context.Background(), [32]byte{1}); !errors.Is(oerr, ErrCore) {
		if opened != nil {
			_ = opened.Close()
		}
		t.Fatalf("two artifacts: %v", oerr)
	}
	sock = fakeCore(t, func(conn *wire.Conn, _ wire.Call) {
		_ = conn.Send(wire.Artifact{Name: "other", Kind: wire.ArtifactFile, Size: 0, Mode: 0o400}, f)
		_ = conn.Send(wire.Exit{Code: 0})
	})
	if opened, oerr := NewBlobs(sock).Open(context.Background(), [32]byte{1}); oerr == nil || opened != nil {
		t.Fatalf("a misnamed artifact: %v", oerr)
	}
	sock = fakeCore(t, func(conn *wire.Conn, _ wire.Call) { _ = conn.Send(wire.Exit{Code: 0}) })
	if _, oerr := NewBlobs(sock).Open(context.Background(), [32]byte{1}); !errors.Is(oerr, ErrCore) {
		t.Fatalf("no artifact: %v", oerr)
	}
}
