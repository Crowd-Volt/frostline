// Package hostfacts reads the host facts the authorization rules need: the account and group databases (live, as sudo's
// dynamic group source reads them) and each device's recorded owner.
package hostfacts

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/user"
	"regexp"
	"sort"
	"strconv"
	"time"

	"frostline/ports"
)

// The groups (frostline_users.USERS_GROUP, ADMIN_GROUP).
const (
	UsersGroup = "frostline-users"
	AdminGroup = "frostline-admin"
)

var (
	deviceRE = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,63}$`)
)

// Host reads facts from the passwd and group files and the state folder.
type Host struct {
	Owners     OwnerBook // the ownership store
	State      string    // FROSTLINE_STATE
	GroupFile  string    // /etc/group
	PasswdFile string    // /etc/passwd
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

// OwnerBook is the box's one ownership authority: the core's service-only SQLite store (adapters/sqlite). Device code
// can read the state tree, so no record under it (an owner.json) is ever trusted for ownership.
type OwnerBook interface {
	DeviceOwner(ctx context.Context, device string) (owner string, found bool, err error)
	RunOwner(ctx context.Context, run string) (owner string, found bool, err error)
}

// SoloSessionKey is the session store's key of the solo session (adapters/sqlite SoloSession).
const SoloSessionKey = "@solo"

// SessionBook is the box's one session authority: the core's SQLite store. A device's session record is never read from a
// file in the state tree (device code can read that tree).
type SessionBook interface {
	SessionDoc(ctx context.Context, key string) (doc []byte, found bool, err error)
}

// RunDocs is one run's documents of the store: the last-action record of its inputs and the keys it holds (service/tap).
type RunDocs struct {
	Book ports.RunDocBook
	Run  string // the run's id
}

func (d RunDocs) doc(ctx context.Context, kind ports.RunDocKind) []byte {
	doc, found, err := d.Book.RunDoc(ctx, d.Run, kind)
	if err != nil || !found {
		return nil
	}
	return doc
}

// LastAction is the run's last-action record, nil when it has none or the store cannot say.
func (d RunDocs) LastAction(ctx context.Context) []byte { return d.doc(ctx, ports.RunLastAction) }

// KeepAction replaces the run's last-action record.
func (d RunDocs) KeepAction(ctx context.Context, record []byte) error {
	return d.keep(ctx, ports.RunLastAction, record)
}

// HeldKeys is the run's held-key record, nil when it has none or the store cannot say.
func (d RunDocs) HeldKeys(ctx context.Context) []byte { return d.doc(ctx, ports.RunHeldKeys) }

// KeepHeldKeys replaces the run's held-key record.
func (d RunDocs) KeepHeldKeys(ctx context.Context, record []byte) error {
	return d.keep(ctx, ports.RunHeldKeys, record)
}

func (d RunDocs) keep(ctx context.Context, kind ports.RunDocKind, record []byte) error {
	if err := d.Book.PutRunDoc(ctx, d.Run, kind, record); err != nil {
		return fmt.Errorf("keep the run's %s: %w", kind, err)
	}
	return nil
}

// StateBook is the ownership, session and run-document authority of the core's store.
type StateBook interface {
	OwnerBook
	SessionBook
	ports.RunDocBook
}

// ErrNoSessionBook means the host has no session authority wired in: a session question is then an error, never "no session".
var ErrNoSessionBook = errors.New("no session store")

// ErrNoOwnerBook means the host has no ownership authority wired in: every owner question is then an error, never
// "no owner" (an unowned device is free to claim).
var ErrNoOwnerBook = errors.New("no ownership store")

// ownerLookupTimeout bounds one owner read (a busy database answers within its own busy timeout).
const ownerLookupTimeout = 5 * time.Second

// Owner is the device's recorded owner from the ownership store. Not found: the device is unowned. A store that cannot
// answer is an error, never "no owner".
func (h Host) Owner(device string) (string, bool, error) {
	if !deviceRE.MatchString(device) {
		return "", false, fmt.Errorf("device name %q", device)
	}
	if h.Owners == nil {
		return "", false, ErrNoOwnerBook
	}
	ctx, cancel := context.WithTimeout(context.Background(), ownerLookupTimeout)
	defer cancel()
	owner, found, err := h.Owners.DeviceOwner(ctx, device)
	if err != nil {
		return "", false, fmt.Errorf("owner of %s: %w", device, err)
	}
	return owner, found, nil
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
