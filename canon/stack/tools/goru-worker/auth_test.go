package main

import (
	"bytes"
	"crypto/rand"
	"net"
	"os"
	"testing"

	"golang.org/x/sys/unix"
)

func socketPair(t *testing.T) (*net.UnixConn, *net.UnixConn) {
	t.Helper()
	fds, err := unix.Socketpair(unix.AF_UNIX, unix.SOCK_SEQPACKET, 0)
	if err != nil {
		t.Fatal(err)
	}
	conn := func(fd int) *net.UnixConn {
		file := os.NewFile(uintptr(fd), "pair")
		c, err := net.FileConn(file)
		file.Close()
		if err != nil {
			t.Fatal(err)
		}
		return c.(*net.UnixConn)
	}
	a, b := conn(fds[0]), conn(fds[1])
	t.Cleanup(func() { a.Close(); b.Close() })
	return a, b
}

// clientHandshake is the launcher's side, as frostline_run.py performs it.
func clientHandshake(t *testing.T, conn *net.UnixConn, key []byte, rights []byte) error {
	hello := make([]byte, 64)
	n, err := conn.Read(hello)
	if err != nil {
		return err
	}
	if n != len(authMagic)+nonceBytes || string(hello[:4]) != authMagic {
		t.Fatalf("hello %x", hello[:n])
	}
	serverNonce := hello[4:n]
	clientNonce := make([]byte, nonceBytes)
	rand.Read(clientNonce)
	if _, _, err := conn.WriteMsgUnix(append(clientNonce, authMAC(key, "client", serverNonce, clientNonce)...), rights, nil); err != nil {
		return err
	}
	reply := make([]byte, 64)
	n, err = conn.Read(reply)
	if err != nil {
		return err
	}
	if !bytes.Equal(reply[:n], authMAC(key, "server", clientNonce, serverNonce)) {
		t.Fatal("server MAC does not verify")
	}
	return nil
}

func TestHandshakeAcceptsTheKeyHolder(t *testing.T) {
	key := bytes.Repeat([]byte{7}, authKeyBytes)
	server, client := socketPair(t)
	done := make(chan error, 1)
	go func() { err := authenticateClient(server, key); server.Close(); done <- err }()
	if err := clientHandshake(t, client, key, nil); err != nil {
		t.Fatal(err)
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
}

func TestHandshakeRefusesAWrongKeyAndAnEarlyDescriptor(t *testing.T) {
	key := bytes.Repeat([]byte{7}, authKeyBytes)
	server, client := socketPair(t)
	done := make(chan error, 1)
	go func() { err := authenticateClient(server, key); server.Close(); done <- err }()
	clientHandshake(t, client, bytes.Repeat([]byte{8}, authKeyBytes), nil)
	if err := <-done; err == nil {
		t.Fatal("a client without the key was authenticated")
	}

	server, client = socketPair(t)
	pipe := make([]int, 2)
	unix.Pipe(pipe)
	defer unix.Close(pipe[1])
	go func() { err := authenticateClient(server, key); server.Close(); done <- err }()
	clientHandshake(t, client, key, unix.UnixRights(pipe[0]))
	unix.Close(pipe[0])
	if err := <-done; err == nil {
		t.Fatal("a descriptor sent during the handshake was accepted")
	}
	// The worker closed the smuggled read end: the write end now sees EPIPE.
	if _, err := unix.Write(pipe[1], []byte("x")); err != unix.EPIPE {
		t.Fatalf("smuggled descriptor still open in the worker: %v", err)
	}
}
