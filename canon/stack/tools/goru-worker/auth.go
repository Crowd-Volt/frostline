package main

// Mutual authentication of a warm-worker connection (security review finding 2).
// The launcher holds the worker's key in the member's private identity record and
// checks SO_PEERCRED against the recorded worker before it answers; the worker
// checks the peer's uid and the launcher's MAC before it accepts a descriptor.
//
//	worker -> client  "FLG1" || Ns
//	client -> worker  Nc || HMAC(key, "frostline-goru client v1" || Ns || Nc)
//	worker -> client  HMAC(key, "frostline-goru server v1" || Nc || Ns)

import (
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"errors"
	"net"
	"os"
	"time"

	"golang.org/x/sys/unix"
)

const (
	authKeyBytes = 32
	nonceBytes   = 32
	authMagic    = "FLG1"
)

func authMAC(key []byte, role string, first, second []byte) []byte {
	mac := hmac.New(sha256.New, key)
	mac.Write([]byte("frostline-goru " + role + " v1"))
	mac.Write(first)
	mac.Write(second)
	return mac.Sum(nil)
}

func peerUID(conn *net.UnixConn) (int, error) {
	raw, err := conn.SyscallConn()
	if err != nil {
		return -1, err
	}
	var cred *unix.Ucred
	var credErr error
	if err := raw.Control(func(fd uintptr) {
		cred, credErr = unix.GetsockoptUcred(int(fd), unix.SOL_SOCKET, unix.SO_PEERCRED)
	}); err != nil {
		return -1, err
	}
	if credErr != nil {
		return -1, credErr
	}
	return int(cred.Uid), nil
}

func closeRights(oob []byte) bool {
	messages, err := unix.ParseSocketControlMessage(oob)
	found := err != nil
	for _, message := range messages {
		fds, err := unix.ParseUnixRights(&message)
		if err != nil {
			found = true
			continue
		}
		for _, fd := range fds {
			unix.Close(fd)
			found = true
		}
	}
	return found
}

func authenticateClient(conn *net.UnixConn, key []byte) error {
	if err := conn.SetDeadline(time.Now().Add(time.Second)); err != nil {
		return err
	}
	if uid, err := peerUID(conn); err != nil || uid != os.Getuid() {
		return errors.New("worker peer is not the member")
	}
	serverNonce := make([]byte, nonceBytes)
	rand.Read(serverNonce)
	if _, err := conn.Write(append([]byte(authMagic), serverNonce...)); err != nil {
		return err
	}
	reply := make([]byte, 2*nonceBytes+1)
	oob := make([]byte, unix.CmsgSpace(4*4))
	n, oobn, flags, _, err := conn.ReadMsgUnix(reply, oob)
	if err != nil {
		return err
	}
	if closeRights(oob[:oobn]) || flags&(unix.MSG_CTRUNC|unix.MSG_TRUNC) != 0 || n != 2*nonceBytes {
		return errors.New("invalid worker handshake")
	}
	clientNonce := reply[:nonceBytes]
	if !hmac.Equal(reply[nonceBytes:n], authMAC(key, "client", serverNonce, clientNonce)) {
		return errors.New("worker handshake failed")
	}
	if _, err := conn.Write(authMAC(key, "server", clientNonce, serverNonce)); err != nil {
		return err
	}
	return conn.SetDeadline(time.Time{})
}
