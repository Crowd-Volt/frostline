//go:build linux

package main

import (
	"net"
	"syscall"
	"testing"
)

// A browser on a long lossy link is not taken for one that went: its connections outlast what such a link leaves unacknowledged
// (MEASURED 12-18 at 270 ms and 20 % each way: 45 s ended live pages two to four times a visit, 180 s none).
func TestABrowserIsGoneOnlyAfterThreeMinutesUnanswered(t *testing.T) {
	_, s, at := start(t)
	conn, err := net.Dial("tcp", at)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	var held *net.TCPConn
	eventually(t, "the connection to be admitted", func() bool {
		s.mu.Lock()
		defer s.mu.Unlock()
		for k := range s.conns {
			held, _ = k.(*net.TCPConn)
		}
		return held != nil
	})
	raw, err := held.SyscallConn()
	if err != nil {
		t.Fatal(err)
	}
	got := -1
	if err := raw.Control(func(fd uintptr) { got, _ = syscall.GetsockoptInt(int(fd), syscall.IPPROTO_TCP, tcpUserTimeout) }); err != nil {
		t.Fatal(err)
	}
	if got != 180000 {
		t.Errorf("TCP_USER_TIMEOUT %d ms, want 180000", got)
	}
}

// A browser on a lossy link whose packets are lost a few times in a row is tried again within a second each time: Linux's
// doubling waits stood the edge's connections still for 8 to 30 s at 270 ms and 20 % each way.
func TestALossyBrowserIsTriedAgainWithinASecond(t *testing.T) {
	_, s, at := start(t)
	conn, err := net.Dial("tcp", at)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	var held *net.TCPConn
	eventually(t, "the connection to be admitted", func() bool {
		s.mu.Lock()
		defer s.mu.Unlock()
		for k := range s.conns {
			held, _ = k.(*net.TCPConn)
		}
		return held != nil
	})
	raw, err := held.SyscallConn()
	if err != nil {
		t.Fatal(err)
	}
	thin, most := -1, -1
	var mostErr error
	if err := raw.Control(func(fd uintptr) {
		thin, _ = syscall.GetsockoptInt(int(fd), syscall.IPPROTO_TCP, tcpThinLinearTimeouts)
		most, mostErr = syscall.GetsockoptInt(int(fd), syscall.IPPROTO_TCP, tcpRTOMaxMs)
	}); err != nil {
		t.Fatal(err)
	}
	if thin != 1 {
		t.Errorf("TCP_THIN_LINEAR_TIMEOUTS %d, want 1", thin)
	}
	if mostErr != nil {
		t.Logf("this kernel has no TCP_RTO_MAX_MS (%v): only the thin streams' linear waits", mostErr)
	} else if most != 1000 {
		t.Errorf("TCP_RTO_MAX_MS %d, want 1000", most)
	}
}
