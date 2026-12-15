// Package servebox is where a box's serves listen and who may run one: the administrator's team record (team.json), each
// member's port, the serve-listen address, and how exposed a listen address is. It reads only small administrator files and
// the box's interfaces, so the core (doctor) and the front share it without the serve itself.
package servebox

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/netip"
	"os"
	"os/user"
	"regexp"
	"strconv"
	"strings"
	"syscall"

	"frostline/internal/strictjson"
)

// TeamPath is the team box's membership record, written by the arbiter only (canon/docs/ARBITER.md). A box without it is a
// personal box.
const TeamPath = "/etc/frostline/team.json"

// Per-member ports run from FirstMemberPort to LastMemberPort; a personal box's serve keeps DefaultPort.
const (
	FirstMemberPort = 7401
	LastMemberPort  = 7499
)

// teamLimit is the largest team.json serve reads.
const teamLimit = 64 << 10

// AccountRE is what a member account name may be: it becomes a path, a unit name and an argument, so nothing else is accepted.
var AccountRE = regexp.MustCompile(`^[a-z_][a-z0-9_-]{0,31}$`)

// ErrTeam reports a team.json serve will not trust, or an account it does not list.
var ErrTeam = errors.New("serve: team.json")

// ListenPath is the admin's one choice of which address every member's serve on a team box listens on: one IP address, no
// port (each member keeps the port `team add` assigned). Absent, a serve listens on the tailnet address, else on loopback.
const ListenPath = "/etc/frostline/serve-listen"

// ErrListenFile reports a serve-listen file serve will not trust or cannot read as one address.
var ErrListenFile = errors.New("serve: serve-listen")

// ReadListen is the address in the serve-listen file, as a --listen spec, or "" when there is no file. The file is held to
// what team.json is (adminFile). It names an IP address alone; ResolveListen still refuses a public one, since
// nothing but --i-understand-public on a command line opens that.
func ReadListen(path string, owner uint32) (string, error) {
	data, err := adminFile(path, owner, 128)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return "", nil
	case err != nil:
		return "", fmt.Errorf("%w: %w", ErrListenFile, err)
	}
	addr, err := netip.ParseAddr(strings.TrimSpace(string(data)))
	if err != nil || addr.IsUnspecified() || addr.Zone() != "" {
		return "", fmt.Errorf("%w: %s must hold one IP address of this box, without a port (192.0.2.4)", ErrListenFile, path)
	}
	return addr.Unmap().String(), nil
}

// errAdminFile is a file that is not a small regular one that only its owner may write.
var errAdminFile = errors.New("must be a small regular file owned by root and writable only by root")

// adminFile reads a file an administrator wrote: a regular file, not a link, owned by owner (root in production), writable
// by nobody else and at most limit bytes.
func adminFile(path string, owner uint32, limit int64) ([]byte, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0) // #nosec G304 -- a fixed admin path
	if err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	defer func() { _ = f.Close() }()
	info, err := f.Stat()
	if err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !info.Mode().IsRegular() || !ok || st.Uid != owner || info.Mode().Perm()&0o022 != 0 || info.Size() > limit {
		return nil, fmt.Errorf("%s %w", path, errAdminFile)
	}
	data, err := io.ReadAll(io.LimitReader(f, limit+1))
	if err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	return data, nil
}

// Team is the box's membership record (team.json, ARBITER.md).
type Team struct {
	Members  map[string]TeamMember
	BoxSlots int
}

// TeamMember is one member's entry: the account's uid, its serve port, its forward address range (127.(100+Net).x.y), its
// running-device cap and whether it may list every member's devices.
type TeamMember struct {
	UID   int  `json:"uid"`
	Port  int  `json:"port"`
	Net   int  `json:"net"`
	Slots int  `json:"slots"`
	Admin bool `json:"admin"`
}

// teamFile is team.json as written.
type teamFile struct {
	Members  map[string]TeamMember `json:"members"`
	V        int                   `json:"v"`
	BoxSlots int                   `json:"box_slots"`
}

// ReadTeam reads team.json. The file must be a regular file owned by owner (root in production), writable by nobody else, at
// most 64 KiB and strict JSON, of version 1, with every name an account name, every port in the member range and given to
// one member only. A missing file is an error that wraps fs.ErrNotExist (and not ErrTeam): that is a
// personal box, which callers tell from a damaged record.
func ReadTeam(path string, owner uint32) (*Team, error) {
	data, err := adminFile(path, owner, teamLimit)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, err
	}
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrTeam, err)
	}
	if err = strictjson.Validate(data); err != nil {
		return nil, fmt.Errorf("%w: %s: %w", ErrTeam, path, err)
	}
	var file teamFile
	if err = json.Unmarshal(data, &file); err != nil {
		return nil, fmt.Errorf("%w: %s: %w", ErrTeam, path, err)
	}
	if file.V != 1 {
		return nil, fmt.Errorf("%w: %s is version %d; this front reads version 1 (update the kit)", ErrTeam, path, file.V)
	}
	if file.BoxSlots < 0 {
		return nil, fmt.Errorf("%w: %s gives the box %d slots", ErrTeam, path, file.BoxSlots)
	}
	ports, nets := map[int]string{}, map[int]string{}
	for name, m := range file.Members {
		switch {
		case !AccountRE.MatchString(name):
			return nil, fmt.Errorf("%w: %s names %q, which is not an account name", ErrTeam, path, name)
		case m.UID < 1:
			return nil, fmt.Errorf("%w: %s gives %s uid %d", ErrTeam, path, name, m.UID)
		case m.Port < FirstMemberPort || m.Port > LastMemberPort:
			return nil, fmt.Errorf("%w: %s gives %s port %d, outside %d-%d", ErrTeam, path, name, m.Port, FirstMemberPort, LastMemberPort)
		case m.Slots < 0:
			return nil, fmt.Errorf("%w: %s gives %s %d slots", ErrTeam, path, name, m.Slots)
		case m.Net < 0 || m.Net > 98:
			return nil, fmt.Errorf("%w: %s gives %s net %d", ErrTeam, path, name, m.Net)
		}
		if other, dup := nets[m.Net]; dup {
			return nil, fmt.Errorf("%w: %s gives net %d to both %s and %s", ErrTeam, path, m.Net, other, name)
		}
		nets[m.Net] = name
		if other, dup := ports[m.Port]; dup {
			return nil, fmt.Errorf("%w: %s gives port %d to both %s and %s", ErrTeam, path, m.Port, other, name)
		}
		ports[m.Port] = name
	}
	members := file.Members
	if members == nil { // "members": null
		members = map[string]TeamMember{}
	}
	return &Team{BoxSlots: file.BoxSlots, Members: members}, nil
}

// MemberPort is the port the serve of account (this process's uid) listens on. A box with no team.json is a personal box and gets
// 0: serve then keeps DefaultPort and may name any other. On a team box the account must be listed, by name and by this uid, and
// gets its entry's port; an unlisted account, a uid that is not the listed one or any defect in the record is an error and serve
// does not start: a member never picks its own port (REVIEW-1684 finding 6). The port is a reservation, not enforcement: it stops
// a cooperating serve from taking another member's port, but any account can still bind a free port first with another program.
// That is a denial of service and nothing more, because clients pin the serve's key and an invite carries it, so a squatter never
// sees a token or a code (REVIEW-1684b A4). The kernel cannot enforce it without a root-owned socket unit; frostline doctor says
// when another account holds a member's port.
func MemberPort(path string, owner uint32, account string, uid int) (int, error) {
	team, err := ReadTeam(path, owner)
	if errors.Is(err, fs.ErrNotExist) {
		return 0, nil
	}
	if err != nil {
		return 0, fmt.Errorf("%w; ask an administrator to look at it", err)
	}
	m, ok := team.Members[account]
	if !ok {
		return 0, fmt.Errorf("%w: %s does not list %s; ask an administrator to run `sudo frostline team add %s`", ErrTeam, path, account, account)
	}
	if m.UID != uid {
		return 0, fmt.Errorf("%w: %s lists %s as uid %d, but this is uid %d; ask an administrator to run `sudo frostline team add %s`", ErrTeam, path, account, m.UID, uid, account)
	}
	return m.Port, nil
}

// Admin is where the administrator's files are and who must own them: team.json, the serve-listen address, root (a test names
// another owner and other files).
type Admin struct {
	// Account is the account name of a uid; nil asks the system (tests replace it).
	Account    func(uid int) (string, error)
	TeamFile   string // "" is TeamPath
	ListenFile string // "" is ListenPath
	Owner      uint32
}

// TeamPath is the team.json to read.
func (a *Admin) TeamPath() string {
	if a.TeamFile != "" {
		return a.TeamFile
	}
	return TeamPath
}

// ListenSpec is the admin's serve-listen address, or "" when the box has none.
func (a *Admin) ListenSpec() (string, error) {
	path := a.ListenFile
	if path == "" {
		path = ListenPath
	}
	spec, err := ReadListen(path, a.Owner)
	if err != nil {
		return "", fmt.Errorf("the box's listen address: %w", err)
	}
	return spec, nil
}

// Stranger names the account of uid when this box is a team box that does not list it by that name and uid. A personal box, and
// a record or name that cannot be read, answer false: whoever needs them says why.
func (a *Admin) Stranger(uid int) (account string, stranger bool) {
	team, err := ReadTeam(a.TeamPath(), a.Owner)
	if err != nil {
		return "", false
	}
	name, err := a.accountName(uid)
	if err != nil {
		return "", false
	}
	member, listed := team.Members[name]
	return name, !listed || member.UID != uid
}

// ForAccount is what the box gives the serve of the account with this uid: its port (0 on a personal box) and the address to listen
// on. spec is the --listen the caller gave; with none, a team box serves the admin's serve-listen address (the unit passes no
// --listen: the file is how a team box serves a LAN or VPN address).
func (a *Admin) ForAccount(uid int, spec string) (port int, listen string, err error) {
	name, err := a.accountName(uid)
	if err != nil {
		return 0, "", err
	}
	if port, err = MemberPort(a.TeamPath(), a.Owner, name, uid); err != nil {
		return 0, "", err
	}
	if port != 0 && spec == "" {
		if spec, err = a.ListenSpec(); err != nil {
			return 0, "", err
		}
	}
	return port, spec, nil
}

// ServeWarning is what the serve of the account with uid would warn about its listen address as its unit starts it (no --listen:
// on a team box the admin's serve-listen address on the member's port, else the tailnet address or loopback), for doctor. It is
// "" when there is nothing to say, and when the account has no serve here or its address is refused (serve says why at start).
func (a *Admin) ServeWarning(uid int, interfaces func() (map[string][]netip.Addr, error)) string {
	port, spec, err := a.ForAccount(uid, "")
	if err != nil {
		return ""
	}
	listen, err := ResolveListen(ListenInput{Interfaces: interfaces, Spec: spec, Port: port})
	if err != nil {
		return ""
	}
	return listen.Warning()
}

func (a *Admin) accountName(uid int) (string, error) {
	if a.Account != nil {
		return a.Account(uid)
	}
	u, err := user.LookupId(strconv.Itoa(uid))
	if err != nil {
		return "", fmt.Errorf("find this account's name: %w", err)
	}
	return u.Username, nil
}
