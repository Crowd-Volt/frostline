//go:build linux

package rn

import (
	"encoding/binary"
	"net"
	"os"
	"strconv"
	"strings"
	"syscall"
)

// netlinkSockDiag is NETLINK_SOCK_DIAG.
const netlinkSockDiag = 4

// PeerSocket asks the kernel (sock_diag, by the exact 4-tuple; no privilege needed) for the socket at the other end of a
// loopback TCP connection, over IPv4 or IPv6: false when the kernel does not answer. lport 0 is the connection's own local port
// (a redirected low port passes the port the peer asked for).
func PeerSocket(conn net.Conn, lport int) (PeerSock, bool) {
	local, lok := conn.LocalAddr().(*net.TCPAddr)
	remote, rok := conn.RemoteAddr().(*net.TCPAddr)
	if !lok || !rok {
		return PeerSock{}, false
	}
	if lport == 0 {
		lport = local.Port
	}
	family, lhost, rhost := byte(syscall.AF_INET), local.IP.To4(), remote.IP.To4()
	if lhost == nil || rhost == nil { // an IPv6 connection: inet_diag_sockid carries both addresses whole
		family, lhost, rhost = syscall.AF_INET6, local.IP.To16(), remote.IP.To16()
	}
	if lhost == nil || rhost == nil || lport < 0 || lport > 0xffff || remote.Port < 0 || remote.Port > 0xffff {
		return PeerSock{}, false
	}
	fd, err := syscall.Socket(syscall.AF_NETLINK, syscall.SOCK_RAW|syscall.SOCK_CLOEXEC, netlinkSockDiag)
	if err != nil {
		return PeerSock{}, false
	}
	defer func() { _ = syscall.Close(fd) }()
	tv := syscall.Timeval{Sec: 2}
	if syscall.SetsockoptTimeval(fd, syscall.SOL_SOCKET, syscall.SO_RCVTIMEO, &tv) != nil ||
		syscall.SetsockoptTimeval(fd, syscall.SOL_SOCKET, syscall.SO_SNDTIMEO, &tv) != nil {
		return PeerSock{}, false
	}
	ne := binary.NativeEndian
	req := []byte{family, syscall.IPPROTO_TCP, 0, 0}
	req = ne.AppendUint32(req, 0xffffffff)
	sockid := binary.BigEndian.AppendUint16(nil, uint16(remote.Port)) // #nosec G115 -- checked above
	sockid = binary.BigEndian.AppendUint16(sockid, uint16(lport))     // #nosec G115 -- checked above
	sockid = append(append(append(append(sockid, rhost...), make([]byte, 16-len(rhost))...), lhost...), make([]byte, 16-len(lhost))...)
	sockid = ne.AppendUint32(ne.AppendUint32(ne.AppendUint32(sockid, 0), 0xffffffff), 0xffffffff)
	msg := ne.AppendUint32(nil, uint32(16+len(req)+len(sockid))) // #nosec G115 -- a fixed size
	msg = ne.AppendUint16(ne.AppendUint16(msg, sockDiagByFamily), 1)
	msg = ne.AppendUint32(ne.AppendUint32(msg, 1), 0)
	msg = append(append(msg, req...), sockid...)
	if syscall.Sendto(fd, msg, 0, &syscall.SockaddrNetlink{Family: syscall.AF_NETLINK}) != nil {
		return PeerSock{}, false
	}
	buf := make([]byte, 65536)
	n, _, err := syscall.Recvfrom(fd, buf, 0)
	if err != nil || n < 0 {
		return PeerSock{}, false
	}
	return ParseDiag(buf[:n])
}

func defaultPeerUID(conn net.Conn) (uint32, bool) {
	peer, ok := PeerSocket(conn, 0)
	return peer.UID, ok
}

// peerCheck is on: the packager must belong to this account.
const peerCheck = true

// SameUser is whether the other end of a Unix socket runs as this account (SO_PEERCRED).
func SameUser(conn net.Conn) bool {
	sc, ok := conn.(syscall.Conn)
	if !ok {
		return false
	}
	raw, err := sc.SyscallConn()
	if err != nil {
		return false
	}
	var cred *syscall.Ucred
	if err := raw.Control(func(fd uintptr) {
		c, credErr := syscall.GetsockoptUcred(int(fd), syscall.SOL_SOCKET, syscall.SO_PEERCRED) // #nosec G115 -- a file descriptor
		if credErr == nil {
			cred = c
		}
	}); err != nil || cred == nil {
		return false
	}
	return int(cred.Uid) == os.Getuid()
}

// PortListeners is who listens on a TCP port on this machine, best effort: the LISTEN rows (state 0A, or states) of
// /proc/net/tcp{,6} for that port, whether one is on the wildcard address, and the processes that hold those sockets.
func PortListeners(port int, states ...string) (wildcard bool, owners []PortOwner) {
	if len(states) == 0 {
		states = []string{"0A"}
	}
	inodes := map[string]bool{}
	for _, name := range []string{"/proc/net/tcp", "/proc/net/tcp6"} {
		data, err := procRead(name)
		if err != nil {
			continue
		}
		rows := strings.Split(strings.TrimRight(string(data), "\n"), "\n")
		if len(rows) > 0 {
			rows = rows[1:]
		}
		for _, row := range rows {
			f := strings.Fields(row)
			if len(f) < 10 || !contains(states, f[3]) {
				continue
			}
			addr, portHex, _ := strings.Cut(f[1], ":")
			p, ok := pyInt([]byte(portHex), 16)
			if !ok || p != int64(port) {
				continue
			}
			inodes[f[9]] = true
			if addr != "" && strings.Trim(addr, "0") == "" {
				wildcard = true
			}
		}
	}
	if len(inodes) == 0 {
		return wildcard, nil
	}
	pids, err := procList("/proc")
	if err != nil {
		return wildcard, nil
	}
	for _, pid := range pids {
		n, err := strconv.Atoi(pid)
		if err != nil || strings.TrimLeft(pid, "0123456789") != "" {
			continue
		}
		fds, err := procList("/proc/" + pid + "/fd")
		if err != nil {
			continue
		}
		for _, fd := range fds {
			target, err := procLink("/proc/" + pid + "/fd/" + fd)
			if err != nil {
				continue
			}
			if strings.HasPrefix(target, "socket:[") && len(target) > 9 && inodes[target[8:len(target)-1]] {
				comm := "?"
				if data, err := procRead("/proc/" + pid + "/comm"); err == nil {
					comm = strings.TrimSpace(string(data))
				}
				owners = append(owners, PortOwner{PID: n, Comm: comm})
				break
			}
		}
	}
	return wildcard, owners
}

// procRead reads a /proc text file: /proc/net/tcp{,6} and /proc/PID/comm.
func procRead(path string) ([]byte, error) {
	return os.ReadFile(path) // #nosec G304 -- fixed /proc paths with a numeric pid
}

// procList lists /proc and /proc/PID/fd.
func procList(dir string) ([]string, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, err
	}
	names := make([]string, len(entries))
	for i, e := range entries {
		names[i] = e.Name()
	}
	return names, nil
}

// procLink reads one /proc/PID/fd/N link.
func procLink(path string) (string, error) { return os.Readlink(path) }
