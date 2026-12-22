package conditions

import (
	"net"
	"os"
	"strings"
	"testing"
)

func TestTheKernelSaysWhoDialled(t *testing.T) {
	text, err := os.ReadFile("/proc/self/cgroup")
	if err != nil {
		t.Skip(err)
	}
	_, path, _ := strings.Cut(strings.TrimSpace(string(text)), "::")
	own := cgroupID("/sys/fs/cgroup" + path)
	if own == 0 {
		t.Skip("no cgroup v2 here")
	}
	l, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = l.Close() }()
	c, err := (&net.Dialer{}).DialContext(t.Context(), "tcp4", l.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = c.Close() }()
	accepted, err := l.Accept()
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = accepted.Close() }()
	uid, cgroup, ok := peerOf(accepted, l.Addr().(*net.TCPAddr).Port) //nolint:forcetypeassert // a TCP listener's
	if !ok {
		t.Skip("this kernel does not say the cgroup of a socket")
	}
	if int(uid) != os.Getuid() || cgroup != own {
		t.Errorf("uid %d cgroup %d, want %d %d", uid, cgroup, os.Getuid(), own)
	}
	if _, _, ok := parseDiag(make([]byte, 20)); ok {
		t.Error("a short answer was read")
	}
}
