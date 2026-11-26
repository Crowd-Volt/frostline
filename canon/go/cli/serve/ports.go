package serve

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"syscall"

	"frostline/internal/strictjson"
)

// PortsPath is the admin-owned map from member to serve port, written by `team add` (design W2-serve §4).
const PortsPath = "/etc/frostline/serve-ports"

// Per-member ports run from FirstMemberPort to LastMemberPort; the single-user admin's serve keeps DefaultPort.
const (
	FirstMemberPort = 7401
	LastMemberPort  = 7499
)

// ErrPorts reports a ports file serve will not trust, or a member it names no port for.
var ErrPorts = errors.New("serve: serve-ports")

// MemberPort is the port assigned to account in the ports file, a JSON object {"alice": 7401, ...}. The file must be a
// regular file owned by owner (root in production) and writable by nobody else, small, strict JSON, with every port in the
// member range and none given twice. A missing file, a missing entry or any defect is an error and serve does not start: a
// member never picks its own port (REVIEW-1684 finding 6). The map is a reservation, not enforcement: it stops a cooperating
// serve from taking another member's port, but any account can still bind a free port first with another program. That is a
// denial of service and nothing more, because clients pin the serve's key and an invite carries it, so a squatter never sees
// a token or a code (REVIEW-1684b A4). The kernel cannot enforce it without a root-owned socket unit; frostline doctor says
// when another account holds a member's port.
func MemberPort(path string, owner uint32, account string) (int, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0) // #nosec G304 -- a fixed admin path
	if err != nil {
		return 0, fmt.Errorf("%w: %s: %w; ask an administrator to run `sudo frostline team add %s`", ErrPorts, path, err, account)
	}
	defer func() { _ = f.Close() }()
	info, err := f.Stat()
	if err != nil {
		return 0, fmt.Errorf("%w: %w", ErrPorts, err)
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !info.Mode().IsRegular() || !ok || st.Uid != owner || info.Mode().Perm()&0o022 != 0 || info.Size() > 64<<10 {
		return 0, fmt.Errorf("%w: %s must be a small regular file owned by root and writable only by root", ErrPorts, path)
	}
	data, err := io.ReadAll(io.LimitReader(f, 64<<10+1))
	if err != nil {
		return 0, fmt.Errorf("%w: %w", ErrPorts, err)
	}
	if err = strictjson.Validate(data); err != nil {
		return 0, fmt.Errorf("%w: %s: %w", ErrPorts, path, err)
	}
	var ports map[string]int
	if err = json.Unmarshal(data, &ports); err != nil {
		return 0, fmt.Errorf("%w: %s: %w", ErrPorts, path, err)
	}
	seen := make(map[int]string, len(ports))
	for name, p := range ports {
		if p < FirstMemberPort || p > LastMemberPort {
			return 0, fmt.Errorf("%w: %s gives %s port %d, outside %d-%d", ErrPorts, path, name, p, FirstMemberPort, LastMemberPort)
		}
		if other, dup := seen[p]; dup {
			return 0, fmt.Errorf("%w: %s gives port %d to both %s and %s", ErrPorts, path, p, other, name)
		}
		seen[p] = name
	}
	p, ok := ports[account]
	if !ok {
		return 0, fmt.Errorf("%w: %s has no port for %s; ask an administrator to run `sudo frostline team add %s`", ErrPorts, path, account, account)
	}
	return p, nil
}
