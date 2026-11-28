//go:build !linux

package rn

import "net"

// PeerSocket has no kernel answer off Linux.
func PeerSocket(net.Conn, int) (PeerSock, bool) { return PeerSock{}, false }

// peerCheck is off: only Linux names the packager's account (the Python checked sys.platform == 'linux').
const peerCheck = false

func defaultPeerUID(net.Conn) (uint32, bool) { return 0, false }

// SameUser is true off Linux: the filesystem owner check and the 0700 directory restrict access there.
func SameUser(net.Conn) bool { return true }

// PortListeners knows nothing off Linux.
func PortListeners(int, ...string) (wildcard bool, owners []PortOwner) { return false, nil }
