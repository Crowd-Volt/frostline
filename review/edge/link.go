package main

import (
	"encoding/binary"
	"net"
	"syscall"
	"unsafe"
)

// tcpInfo is what this reads of Linux's struct tcp_info (include/uapi/linux/tcp.h).
type tcpInfo struct {
	mss, unacked, rtt, window, unsent uint32
	acked, busy                       uint64
}

const infoSize = 176 // up to the end of tcpi_busy_time, in Linux since 4.10

func readInfo(fd uintptr) (tcpInfo, bool) {
	var raw [infoSize]byte
	size := uint32(infoSize)
	_, _, failed := syscall.Syscall6(syscall.SYS_GETSOCKOPT, fd, syscall.IPPROTO_TCP, syscall.TCP_INFO,
		uintptr(unsafe.Pointer(&raw[0])), uintptr(unsafe.Pointer(&size)), 0) //nolint:gosec // the kernel writes size bytes at most
	if failed != 0 || size < infoSize {
		return tcpInfo{}, false
	}
	u32 := func(at int) uint32 { return binary.NativeEndian.Uint32(raw[at:]) }
	u64 := func(at int) uint64 { return binary.NativeEndian.Uint64(raw[at:]) }
	return tcpInfo{mss: u32(16), unacked: u32(24), rtt: u32(68), window: u32(80), unsent: u32(144), acked: u64(120), busy: u64(168)}, true
}

// link is what the kernel knows of one browser's connection.
type link struct {
	conn  *net.TCPConn
	last  tcpInfo
	rate  float64 // bytes a second the browser acknowledged while there was something to send
	acked uint64
	busy  uint64 // microseconds
}

func newLink(c net.Conn) *link {
	t, ok := c.(*net.TCPConn)
	if !ok {
		return &link{}
	}
	_ = t.SetNoDelay(true)
	l := &link{conn: t}
	l.read()
	l.acked, l.busy = l.last.acked, l.last.busy
	return l
}

func (l *link) read() bool {
	if l.conn == nil {
		return false
	}
	raw, err := l.conn.SyscallConn()
	if err != nil {
		return false
	}
	var info tcpInfo
	known := false
	if raw.Control(func(fd uintptr) { info, known = readInfo(fd) }) != nil || !known {
		return false
	}
	l.last = info
	return true
}

// unsent is how many bytes the browser's connection still holds that no packet carried yet. What packets carry already is the
// link's own business: that much in flight is what keeps it full.
func (l *link) unsent() int {
	if !l.read() {
		return 0
	}
	if busy := l.last.busy - l.busy; busy > 400_000 { // a window of 0.4 s in which the connection had something to send
		now := float64(l.last.acked-l.acked) / (float64(busy) / 1e6)
		if l.rate == 0 {
			l.rate = now
		} else {
			l.rate = 0.6*l.rate + 0.4*now
		}
		l.acked, l.busy = l.last.acked, l.last.busy
	}
	return int(l.last.unsent)
}

// carries is the link's measured rate in bytes a second; before there is one, what its window allows.
func (l *link) carries() float64 {
	window := 1e9
	if l.last.rtt > 0 {
		window = float64(l.last.window) * float64(l.last.mss) / (float64(l.last.rtt) / 1e6)
	}
	if l.rate == 0 {
		return window
	}
	return min(l.rate*1.25, max(window, l.rate)) // room to find out that the link got better
}
