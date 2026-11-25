package local_test

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	boxapi "frostline/api/local"
	"frostline/api/wire"
	"frostline/cli/local"
)

func TestCallStreamsAndPassesDescriptors(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	socket := filepath.Join(t.TempDir(), "core.sock")
	listener, err := listenTestSocket(ctx, socket)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	path := filepath.Join(t.TempDir(), "data")
	if writeErr := os.WriteFile(path, []byte("data"), 0o600); writeErr != nil {
		t.Fatal(writeErr)
	}
	file, err := os.Open(path) // #nosec G304 -- test fixture created above
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = file.Close() }()
	done := make(chan error, 1)
	go func() {
		done <- exchange(listener, file)
	}()
	var stdout, stderr bytes.Buffer
	var artifact bool
	call := &wire.Call{
		V: wire.Version, ID: "test", Verb: "add", Cwd: "/", Args: json.RawMessage("{}"),
		Reply: wire.ReplyText, Output: wire.OutputJSON,
		FDs: []wire.FDSpec{{Name: "app", Kind: wire.FDInFile}},
	}
	client := local.Client{Socket: socket}
	reply, err := client.Call(ctx, call, []*os.File{file}, local.Streams{
		Stdin: strings.NewReader("stdin"), Stdout: &stdout, Stderr: &stderr,
	}, nil, func(_ context.Context, frame wire.Artifact, received *os.File) error {
		if frame.Name != "result" {
			return fmt.Errorf("unexpected artifact: %s", frame.Name)
		}
		body := make([]byte, 4)
		if _, readErr := received.ReadAt(body, 0); readErr != nil {
			return readErr
		}
		artifact = string(body) == "data"
		return nil
	})
	if serverErr := <-done; serverErr != nil {
		t.Fatal(serverErr)
	}
	if err != nil || reply.Code != 17 || stdout.String() != "\x00\xff" || stderr.String() != "error\n" || !artifact {
		t.Fatalf("exit=%d, stdout=%q, stderr=%q, artifact=%t, err=%v", reply.Code, &stdout, &stderr, artifact, err)
	}
}

func exchange(listener net.Listener, file *os.File) error {
	socket, err := listener.Accept()
	if err != nil {
		return err
	}
	defer func() { _ = socket.Close() }()
	unix, ok := socket.(*net.UnixConn)
	if !ok {
		return fmt.Errorf("expected Unix socket")
	}
	conn, err := wire.NewServerConn(unix, time.Now().Add(3*time.Second))
	if err != nil {
		return err
	}
	request, files, err := conn.Recv()
	if err != nil {
		return err
	}
	defer func() {
		for _, received := range files {
			_ = received.Close()
		}
	}()
	if request.Type() != wire.TCall || len(files) != 1 {
		return fmt.Errorf("expected call with one descriptor")
	}
	if fdErr := wire.CheckFD(wire.FDInFile, files[0]); fdErr != nil {
		return fdErr
	}
	input, _, err := conn.Recv()
	if err != nil {
		return err
	}
	stdin, ok := input.(wire.Stdin)
	if !ok || string(stdin.B64) != "stdin" {
		return fmt.Errorf("unexpected stdin: %v", input)
	}
	end, _, err := conn.Recv()
	if err != nil {
		return err
	}
	if end.Type() != wire.TStdinEOF {
		return fmt.Errorf("unexpected stdin trailer: %v", end)
	}
	for _, frame := range []wire.Frame{wire.Accepted{Call: "test"}, wire.Out{B64: []byte{0, 255}}, wire.Err{B64: []byte("error\n")}} {
		if err := conn.Send(frame); err != nil {
			return err
		}
	}
	if err := conn.Send(wire.Artifact{Name: "result", Kind: wire.ArtifactFile, Size: 4, Mode: 0o600}, file); err != nil {
		return err
	}
	return conn.Send(wire.Exit{Code: 17})
}

func TestSecondInterruptDisconnects(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()
	socket := filepath.Join(t.TempDir(), "core.sock")
	listener, err := listenTestSocket(ctx, socket)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = listener.Close() }()
	interrupts := make(chan os.Signal, 2)
	serverDone := make(chan error, 1)
	go func() {
		serverDone <- observeInterrupts(listener, interrupts)
	}()
	client := local.Client{Socket: socket}
	_, err = client.Call(ctx, &wire.Call{
		V: wire.Version, ID: "test", Verb: "tap", Cwd: "/", Args: json.RawMessage("{}"),
		Reply: wire.ReplyText, Output: wire.OutputJSON,
	}, nil, local.Streams{}, interrupts, nil)
	if !errors.Is(err, local.ErrInterrupted) {
		t.Errorf("call error = %v, want interrupted", err)
	}
	if serverErr := <-serverDone; serverErr != nil {
		t.Fatal(serverErr)
	}
}

func observeInterrupts(listener net.Listener, interrupts chan<- os.Signal) error {
	socket, err := listener.Accept()
	if err != nil {
		return err
	}
	defer func() { _ = socket.Close() }()
	unix, ok := socket.(*net.UnixConn)
	if !ok {
		return fmt.Errorf("expected Unix socket")
	}
	conn, err := wire.NewServerConn(unix, time.Now().Add(3*time.Second))
	if err != nil {
		return err
	}
	for _, expected := range []wire.Type{wire.TCall, wire.TStdinEOF, wire.TCancel} {
		frame, _, readErr := conn.Recv()
		if readErr != nil {
			return readErr
		}
		if frame.Type() != expected {
			return fmt.Errorf("frame %s, want %s", frame.Type(), expected)
		}
		if expected != wire.TCall {
			interrupts <- os.Interrupt
		}
	}
	var trailing [1]byte
	_, err = unix.Read(trailing[:])
	if !errors.Is(err, io.EOF) {
		return fmt.Errorf("expected disconnect after second interrupt, got %w", err)
	}
	return nil
}

func listenTestSocket(ctx context.Context, path string) (net.Listener, error) {
	var config net.ListenConfig
	listener, err := config.Listen(ctx, "unix", path)
	if err != nil {
		return nil, err
	}
	unix, ok := listener.(*net.UnixListener)
	if !ok {
		_ = listener.Close()
		return nil, errors.New("expected Unix listener")
	}
	if senderErr := boxapi.PassSenders(unix); senderErr != nil {
		_ = listener.Close()
		return nil, senderErr
	}
	return listener, nil
}
