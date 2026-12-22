package serve

import (
	"net"
	"os"

	"frostline/cli/rn"
	"frostline/internal/devicecg"
)

// loopbackOwn is https.Config.LoopbackOwn: whether the kernel (sock_diag, over IPv4 or IPv6) names the socket at the other end
// of a loopback connection as this account's own (ownPeer). Any answer but a yes is false: such a peer shares its address
// family's loopback source with every other local account.
func loopbackOwn(c net.Conn) bool {
	peer, ok := rn.PeerSocket(c, 0)
	return ok && ownPeer(peer, os.Getuid(), rn.CgroupPath)
}

// ownPeer is whether a loopback peer socket is this account's own: made by uid, in a cgroup outside every device launch unit
// and every conditions keeper's. A device's app runs as the account too and reaches loopback, by itself or through its keeper, so its refused codes must not use up the tries of the account's
// own laptop. A socket whose cgroup cannot be found (cgroupPath) is not the account's own.
func ownPeer(peer rn.PeerSock, uid int, cgroupPath func(id uint64) (string, bool)) bool {
	if int64(peer.UID) != int64(uid) || peer.CgroupID == nil {
		return false
	}
	path, ok := cgroupPath(*peer.CgroupID)
	return ok && !devicecg.ActsForDevice(path)
}
