// Package hostfacts reads the host facts the authorization rules need: the account and group databases (live, as sudo's
// dynamic group source reads them) and each device's recorded owner.
package hostfacts

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/user"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"syscall"

	"frostline/internal/statelayout"
)

// The groups (frostline_users.USERS_GROUP, ADMIN_GROUP).
const (
	UsersGroup = "frostline-users"
	AdminGroup = "frostline-admin"
)

var (
	deviceRE = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,63}$`)
	ownerRE  = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$`)
)

// Host reads facts from the passwd and group files and the state folder.
type Host struct {
	State      string // FROSTLINE_STATE
	GroupFile  string // /etc/group
	PasswdFile string // /etc/passwd
}

type group struct {
	name    string
	gid     string
	members []string
}

func (h Host) groups() ([]group, error) {
	b, err := os.ReadFile(h.GroupFile)
	if err != nil {
		return nil, fmt.Errorf("group database: %w", err)
	}
	var out []group
	for _, line := range splitLines(string(b)) {
		f := splitN(line, ':', 4)
		if len(f) != 4 {
			continue
		}
		var members []string
		if f[3] != "" {
			members = splitN(f[3], ',', -1)
		}
		out = append(out, group{name: f[0], gid: f[2], members: members})
	}
	return out, nil
}

func (h Host) passwd() (map[string][2]string, error) { // name → (uid, gid)
	b, err := os.ReadFile(h.PasswdFile)
	if err != nil {
		return nil, fmt.Errorf("account database: %w", err)
	}
	out := map[string][2]string{}
	for _, line := range splitLines(string(b)) {
		f := splitN(line, ':', 7)
		if len(f) == 7 {
			out[f[0]] = [2]string{f[2], f[3]}
		}
	}
	return out, nil
}

func (h Host) find(name string) (group, bool, error) {
	gs, err := h.groups()
	if err != nil {
		return group{}, false, err
	}
	for _, g := range gs {
		if g.name == name {
			return g, true, nil
		}
	}
	return group{}, false, nil
}

// InGroup reports a listed member, or an account whose primary group it is.
func (h Host) InGroup(account, name string) (bool, error) {
	g, ok, err := h.find(name)
	if err != nil || !ok || account == "" {
		return false, err
	}
	for _, m := range g.members {
		if m == account {
			return true, nil
		}
	}
	pw, err := h.passwd()
	if err != nil {
		return false, err
	}
	return pw[account][1] == g.gid, nil
}

// MemberList is frostline-users' accounts (listed, or by primary group), sorted.
func (h Host) MemberList() ([]string, error) {
	g, ok, err := h.find(UsersGroup)
	if err != nil || !ok {
		return nil, err
	}
	pw, err := h.passwd()
	if err != nil {
		return nil, err
	}
	set := map[string]bool{}
	for _, m := range g.members {
		set[m] = true
	}
	for name, ids := range pw {
		if ids[1] == g.gid {
			set[name] = true
		}
	}
	out := make([]string, 0, len(set))
	for m := range set {
		out = append(out, m)
	}
	sort.Strings(out)
	return out, nil
}

// UID is the account's passwd uid.
func (h Host) UID(account string) (uint32, bool, error) {
	pw, err := h.passwd()
	if err != nil {
		return 0, false, err
	}
	ids, ok := pw[account]
	if !ok {
		return 0, false, nil
	}
	u, err := strconv.ParseUint(ids[0], 10, 32)
	if err != nil {
		return 0, false, fmt.Errorf("account database: bad uid for %s", account)
	}
	return uint32(u), true, nil
}

// Owner reads frostline-agent/devices/<device>/owner.json: a regular file, no link, at most 4 KiB, {"owner": NAME}. No file: not found.
// Anything else that is not a valid record (unreadable, a link, too big, malformed) is an error, never "no owner".
func (h Host) Owner(device string) (string, bool, error) {
	if !deviceRE.MatchString(device) {
		return "", false, fmt.Errorf("device name %q", device)
	}
	path := filepath.Join(statelayout.AgentRoot(h.State), "devices", device, "owner.json")
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // under the state folder, device name validated
	if errors.Is(err, os.ErrNotExist) {
		return "", false, nil
	}
	if err != nil {
		return "", false, fmt.Errorf("owner record of %s: %w", device, err)
	}
	defer func() { _ = f.Close() }()
	if st, serr := f.Stat(); serr != nil || !st.Mode().IsRegular() {
		return "", false, fmt.Errorf("owner record of %s is not a regular file", device)
	}
	b, err := io.ReadAll(io.LimitReader(f, 4097))
	if err != nil || len(b) > 4096 {
		return "", false, fmt.Errorf("owner record of %s unreadable", device)
	}
	var rec struct {
		Owner string `json:"owner"`
	}
	if json.Unmarshal(b, &rec) != nil || !ownerRE.MatchString(rec.Owner) {
		return "", false, fmt.Errorf("owner record of %s is malformed", device)
	}
	return rec.Owner, true, nil
}

// ErrNoAccount is returned for a uid without a passwd entry.
var ErrNoAccount = errors.New("no such account")

// Lookup is os/user's uid lookup (kept for callers that want the system's own reader).
func Lookup(uid uint32) (string, error) {
	u, err := user.LookupId(strconv.FormatUint(uint64(uid), 10))
	if err != nil {
		return "", ErrNoAccount
	}
	return u.Username, nil
}

func splitLines(s string) []string { return splitN(s, '\n', -1) }

func splitN(s string, sep byte, n int) []string {
	var out []string
	for n < 0 || len(out) < n-1 {
		i := indexByte(s, sep)
		if i < 0 {
			break
		}
		out = append(out, s[:i])
		s = s[i+1:]
	}
	return append(out, s)
}

func indexByte(s string, c byte) int {
	for i := 0; i < len(s); i++ {
		if s[i] == c {
			return i
		}
	}
	return -1
}
