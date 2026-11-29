package local

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"syscall"

	"frostline/api/wire"
)

// Policy is /etc/frostline/callers.json: the sudoers policy for bin/frostline written as data by install.sh from the same
// variables it used for the sudoers lines (design §3). UsersGID is null on a box that is not a team box.
type Policy struct {
	AdminUID *uint32 `json:"admin_uid"`
	UsersGID *uint32 `json:"users_gid"`
	SvcUID   uint32  `json:"svc_uid"`
}

// PolicyPath is where install.sh writes the policy.
const PolicyPath = "/etc/frostline/callers.json"

// LoadPolicy reads the policy file. It must be a regular file owned by root and writable only by root (as a sudoers drop-in
// is), and decode strictly: exactly the three members, admin_uid null or a uid, users_gid null or a gid.
func LoadPolicy(path string) (Policy, error) {
	pol, _, err := loadPolicy(path, true)
	return pol, err
}

// TrustedDir opens an absolute directory without following links and requires every directory on the way, the target
// included, to be root's and writable by nobody else: no other account can rename, replace or redirect what is in it.
func TrustedDir(dir string) (int, error) {
	if !filepath.IsAbs(dir) || filepath.Clean(dir) != dir {
		return -1, errors.New("expected an absolute directory")
	}
	fd, err := syscall.Open("/", oPathFlag|syscall.O_DIRECTORY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return -1, fmt.Errorf("trusted directory: %w", err)
	}
	check := func(fd int, at string) error {
		var st syscall.Stat_t
		if err := syscall.Fstat(fd, &st); err != nil {
			return fmt.Errorf("trusted directory %s: %w", at, err)
		}
		if st.Uid != 0 || st.Mode&0o022 != 0 {
			return fmt.Errorf("%s must be root's and writable by no other account", at)
		}
		return nil
	}
	if err := check(fd, "/"); err != nil {
		_ = syscall.Close(fd)
		return -1, err
	}
	at := ""
	for _, part := range strings.Split(strings.TrimPrefix(dir, "/"), "/") {
		if part == "" {
			continue
		}
		at += "/" + part
		next, err := syscall.Openat(fd, part, oPathFlag|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
		_ = syscall.Close(fd)
		if err != nil {
			return -1, fmt.Errorf("trusted directory %s: %w", at, err)
		}
		fd = next
		if err := check(fd, at); err != nil {
			_ = syscall.Close(fd)
			return -1, err
		}
	}
	return fd, nil
}

const oPathFlag = 0x200000 // O_PATH on linux/arm64 and linux/amd64

// loadPolicy reads the policy through a trusted directory: the file is opened without following a link and without
// blocking (a FIFO in its place is refused, never waited on), checked on the descriptor itself, read whole, and checked
// again after the read (an in-place rewrite during the read is refused; atomic rename is the supported publication). It
// returns the descriptor's identity, which keys the cache.
func loadPolicy(path string, rootOnly bool) (Policy, [4]int64, error) {
	var none [4]int64
	var fd int
	var err error
	if rootOnly {
		dir, derr := TrustedDir(filepath.Dir(path))
		if derr != nil {
			return Policy{}, none, fmt.Errorf("caller policy: %w", derr)
		}
		fd, err = syscall.Openat(dir, filepath.Base(path), syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
		_ = syscall.Close(dir)
	} else {
		fd, err = syscall.Open(path, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	}
	if err != nil {
		return Policy{}, none, fmt.Errorf("caller policy: %w", err)
	}
	f := os.NewFile(uintptr(fd), path)
	defer func() { _ = f.Close() }()
	var st, after syscall.Stat_t
	if serr := syscall.Fstat(fd, &st); serr != nil {
		return Policy{}, none, fmt.Errorf("caller policy: %w", serr)
	}
	if st.Mode&syscall.S_IFMT != syscall.S_IFREG || (rootOnly && st.Uid != 0) || st.Mode&0o022 != 0 || st.Size > 4096 {
		return Policy{}, none, fmt.Errorf("%s must be a regular file owned by root, not group or world writable", path)
	}
	b, err := io.ReadAll(io.LimitReader(f, 4097))
	if err != nil {
		return Policy{}, none, fmt.Errorf("caller policy: %w", err)
	}
	if serr := syscall.Fstat(fd, &after); serr != nil {
		return Policy{}, none, fmt.Errorf("caller policy: %w", serr)
	}
	key := fileKey4(&st)
	if len(b) > 4096 || int64(len(b)) != st.Size || fileKey4(&after) != key {
		return Policy{}, none, errors.New("caller policy: changed while it was read")
	}
	pol, err := ParsePolicy(b)
	return pol, key, err
}

func fileKey4(st *syscall.Stat_t) [4]int64 {
	return [4]int64{int64(st.Ino), st.Mtim.Nano(), st.Ctim.Nano(), st.Size} //nolint:gosec // an inode number
}

// PolicySource gives the caller policy in force now.
type PolicySource interface {
	Current() (Policy, error)
}

// PolicyFile re-reads the policy file whenever its identity or modification time changes, so an atomic replacement by
// install.sh takes effect for the next admission without a restart. A file that cannot be read or does not validate
// refuses every caller until it is fixed (fail closed).
type PolicyFile struct {
	err      error
	pol      Policy
	path     string
	key      [4]int64
	mu       sync.Mutex
	anyOwner bool
}

// NewPolicyFile watches path.
func NewPolicyFile(path string) *PolicyFile { return &PolicyFile{path: path} }

// Current is the policy as the file says now. The file is opened (through its trusted directory) on every call and the
// cached policy is used only while the opened descriptor's identity is the one it was read from: there is no window
// between a stat of the name and the read.
func (f *PolicyFile) Current() (Policy, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	pol, key, err := f.check() // pol: the loader
	if err != nil {
		f.key, f.pol, f.err = [4]int64{}, Policy{}, err
		return Policy{}, err
	}
	if key != f.key || f.err != nil {
		f.pol, f.key, f.err = pol()
		if f.err != nil {
			f.key = [4]int64{}
		}
	}
	return f.pol, f.err
}

// check opens the file and returns its identity, and a loader for when it changed.
func (f *PolicyFile) check() (func() (Policy, [4]int64, error), [4]int64, error) {
	load := func() (Policy, [4]int64, error) { return loadPolicy(f.path, !f.anyOwner) }
	var fd int
	var err error
	if f.anyOwner {
		fd, err = syscall.Open(f.path, syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
	} else {
		dir, derr := TrustedDir(filepath.Dir(f.path))
		if derr != nil {
			return nil, [4]int64{}, fmt.Errorf("caller policy: %w", derr)
		}
		fd, err = syscall.Openat(dir, filepath.Base(f.path), syscall.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0)
		_ = syscall.Close(dir)
	}
	if err != nil {
		return nil, [4]int64{}, fmt.Errorf("caller policy: %w", err)
	}
	defer func() { _ = syscall.Close(fd) }()
	var st syscall.Stat_t
	if err := syscall.Fstat(fd, &st); err != nil {
		return nil, [4]int64{}, fmt.Errorf("caller policy: %w", err)
	}
	return load, fileKey4(&st), nil
}

// StaticPolicy is a fixed policy (tests).
type StaticPolicy Policy

// Current is the fixed policy.
func (p StaticPolicy) Current() (Policy, error) { return Policy(p), nil }

// ParsePolicy decodes the policy strictly (wire rules: no duplicate keys, exact members).
func ParsePolicy(b []byte) (Policy, error) {
	if err := wire.Validate(b); err != nil {
		return Policy{}, err
	}
	var members map[string]json.RawMessage
	if err := json.Unmarshal(b, &members); err != nil || len(members) != 3 {
		return Policy{}, errors.New("callers.json: want exactly admin_uid, users_gid and svc_uid")
	}
	for _, k := range []string{"admin_uid", "users_gid", "svc_uid"} {
		if _, ok := members[k]; !ok {
			return Policy{}, errors.New("callers.json: missing " + k)
		}
	}
	var p Policy
	if err := json.Unmarshal(b, &p); err != nil {
		return Policy{}, fmt.Errorf("callers.json: %w", err)
	}
	if string(members["svc_uid"]) == "null" || p.SvcUID == 0 {
		return Policy{}, errors.New("callers.json: svc_uid must be the service account's non-zero uid")
	}
	if p.AdminUID != nil && (*p.AdminUID == 0 || *p.AdminUID == p.SvcUID) {
		return Policy{}, errors.New("callers.json: admin_uid must be a person's account (not root, not the service user)")
	}
	return p, nil
}

// Role is how a connected principal was admitted.
type Role string

// The roles.
const (
	RoleRoot    Role = "root"    // uid 0: single-user semantics
	RoleService Role = "service" // the service user itself (bin/frostline run as the service account)
	RoleAdmin   Role = "admin"   // the recorded installing admin (sudoers: ADMIN ALL=(svc) NOPASSWD: bin/frostline)
	RoleMember  Role = "member"  // a member of frostline-users on a team box
)

// Principal is a connected, admitted caller. Account is the peer uid's account name; it replaces SUDO_USER. A request never
// carries identity.
type Principal struct {
	Account string
	Role    Role
	Groups  []uint32
	UID     uint32
	GID     uint32
	PID     int32
	// Delegated marks a call the service account made for Account (wire Call.ActingFor): UID, GID, Groups and PID are the
	// service's, Account and Role are the account's.
	Delegated bool
}

// Refusal is a connection the §3 table refuses. Message is what the front prints; the exit status is RefusedExit.
type Refusal struct {
	Reason  string // for the service log
	Message string
}

func (r *Refusal) Error() string { return r.Reason }

// RefusedExit is the exit status of a refused connection.
const RefusedExit = 125

// RefusedMessage is the line a refused caller sees (today sudo -n printed "sudo: a password is required" and exited 1).
const RefusedMessage = "frostline: this account may not use Frostline on this box. An admin adds people with " +
	"`sudo usermod -aG frostline-users NAME`; the new member then logs in again."

// FileAccounts is the account database read from the passwd and group files, re-parsed only when either file changes
// (identity, size or modification time), so a group change applies to the next call and repeated checks cost a stat.
type FileAccounts struct {
	passwd    map[uint32]account
	named     map[string]uint32   // account name → uid, for a name one line holds
	ambiguous map[string]bool     // names more than one line holds
	groups    map[string][]uint32 // account → groups that list it
	Passwd    string
	Group     string
	key       [8]int64
	mu        sync.Mutex
}

type account struct {
	name string
	gid  uint32
}

// ErrAmbiguousAccount is a name that more than one passwd line holds: which account it means is not known.
var ErrAmbiguousAccount = errors.New("more than one account has this name")

// SystemAccounts is the box's own database (/etc/passwd, /etc/group).
func SystemAccounts() *FileAccounts { return &FileAccounts{Passwd: "/etc/passwd", Group: "/etc/group"} }

func fileKey(path string) ([4]int64, error) {
	var st syscall.Stat_t
	if err := syscall.Stat(path, &st); err != nil {
		return [4]int64{}, fmt.Errorf("account database: %w", err)
	}
	return [4]int64{int64(st.Ino), st.Mtim.Nano(), st.Ctim.Nano(), st.Size}, nil //nolint:gosec // an inode number
}

func (a *FileAccounts) load() error {
	pk, err := fileKey(a.Passwd)
	if err != nil {
		return err
	}
	gk, err := fileKey(a.Group)
	if err != nil {
		return err
	}
	key := [8]int64{pk[0], pk[1], pk[2], pk[3], gk[0], gk[1], gk[2], gk[3]}
	if key == a.key && a.passwd != nil {
		return nil
	}
	pb, err := os.ReadFile(a.Passwd)
	if err != nil {
		return fmt.Errorf("account database: %w", err)
	}
	gb, err := os.ReadFile(a.Group)
	if err != nil {
		return fmt.Errorf("account database: %w", err)
	}
	passwd := map[uint32]account{}
	named := map[string]uint32{}
	ambiguous := map[string]bool{}
	for _, line := range strings.Split(string(pb), "\n") {
		f := strings.Split(line, ":")
		if len(f) < 4 || strings.HasPrefix(line, "#") {
			continue
		}
		uid, uerr := strconv.ParseUint(f[2], 10, 32)
		gid, gerr := strconv.ParseUint(f[3], 10, 32)
		if uerr != nil || gerr != nil {
			continue
		}
		if _, dup := passwd[uint32(uid)]; !dup {
			passwd[uint32(uid)] = account{name: f[0], gid: uint32(gid)}
			if _, again := named[f[0]]; again {
				ambiguous[f[0]] = true
			}
			named[f[0]] = uint32(uid)
		}
	}
	groups := map[string][]uint32{}
	for _, line := range strings.Split(string(gb), "\n") {
		f := strings.Split(line, ":")
		if len(f) < 4 || strings.HasPrefix(line, "#") {
			continue
		}
		gid, err := strconv.ParseUint(f[2], 10, 32)
		if err != nil {
			continue
		}
		for _, m := range strings.Split(f[3], ",") {
			if m != "" {
				groups[m] = append(groups[m], uint32(gid))
			}
		}
	}
	for name := range ambiguous {
		delete(named, name)
	}
	a.passwd, a.groups, a.named, a.ambiguous, a.key = passwd, groups, named, ambiguous, key
	return nil
}

// UID is the uid of the account called name, as the passwd file says now. A name two lines hold is refused.
func (a *FileAccounts) UID(name string) (uint32, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if err := a.load(); err != nil {
		return 0, err
	}
	if a.ambiguous[name] {
		return 0, ErrAmbiguousAccount
	}
	uid, ok := a.named[name]
	if !ok {
		return 0, fmt.Errorf("no account named %q", name)
	}
	return uid, nil
}

// Name is the account name of uid.
func (a *FileAccounts) Name(uid uint32) (string, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if err := a.load(); err != nil {
		return "", err
	}
	acct, ok := a.passwd[uid]
	if !ok {
		return "", fmt.Errorf("no account for uid %d", uid)
	}
	return acct.name, nil
}

// GroupIDs is the account's primary group and every group that lists it, as the files say now.
func (a *FileAccounts) GroupIDs(uid uint32) ([]uint32, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if err := a.load(); err != nil {
		return nil, err
	}
	acct, ok := a.passwd[uid]
	if !ok {
		return nil, fmt.Errorf("no account for uid %d", uid)
	}
	return append([]uint32{acct.gid}, a.groups[acct.name]...), nil
}

func liveMember(accounts Accounts, uid, gid uint32) bool {
	ids, err := accounts.GroupIDs(uid)
	if err != nil {
		return false
	}
	for _, id := range ids {
		if id == gid {
			return true
		}
	}
	return false
}

// Accounts is the live account database (NSS): names for uids and group membership now, not at the peer's login.
type Accounts interface {
	Name(uid uint32) (string, error)
	// UID is the uid of the account called name now, or an error when there is none or the name is not one account's.
	UID(name string) (uint32, error)
	// GroupIDs is the account's groups now: its primary group and every group that lists it.
	GroupIDs(uid uint32) ([]uint32, error)
}

// Admit applies the §3 table (and root's rulings on the design review), in order, to a peer. The rows:
//
//	uid 0, alive                                       → allow, root
//	any thread NoNewPrivs (any uid but 0)              → refuse (a device, guest or sandboxed process; sudo refused it too)
//	peer exited (pidfd)                                → refuse (its pid may already be another process's)
//	service uid, inside a device unit's cgroup         → refuse (every svc_uid process in a device tree is untrusted)
//	service uid, another mount namespace               → refuse (an nsguard tree, or any process that is not the box's)
//	service uid                                        → allow, service
//	uid == admin_uid                                   → allow, admin
//	users_gid in the peer's groups (primary or the
//	  kernel's supplementary vector) AND in the live
//	  account database                                 → allow, member (a removal from the group takes effect at once)
//	anyone else                                        → refuse
func (pol Policy) Admit(p Peer, accounts Accounts) (Principal, error) {
	deny := func(reason string) (Principal, error) {
		return Principal{}, &Refusal{Reason: reason, Message: RefusedMessage}
	}
	var role Role
	switch {
	case p.UID == 0:
		role = RoleRoot
	case p.NoNewPrivs:
		return deny(fmt.Sprintf("uid %d pid %d has NoNewPrivs set", p.UID, p.PID))
	case !p.Alive:
		return deny(fmt.Sprintf("uid %d pid %d exited before it was authenticated", p.UID, p.PID))
	case p.UID == pol.SvcUID && p.DeviceCgroup:
		return deny(fmt.Sprintf("service uid pid %d runs inside a device unit", p.PID))
	case p.UID == pol.SvcUID && !p.SameMountNS:
		return deny(fmt.Sprintf("service uid pid %d is in another mount namespace", p.PID))
	case p.UID == pol.SvcUID:
		role = RoleService
	case pol.AdminUID != nil && p.UID == *pol.AdminUID:
		role = RoleAdmin
	case pol.UsersGID != nil && inGroups(*pol.UsersGID, p) && liveMember(accounts, p.UID, *pol.UsersGID):
		role = RoleMember
	default:
		return deny(fmt.Sprintf("uid %d is neither the admin nor in the users group", p.UID))
	}
	if p.UID == 0 && !p.Alive {
		return deny(fmt.Sprintf("uid 0 pid %d exited before it was authenticated", p.PID))
	}
	name, err := accounts.Name(p.UID)
	if err != nil || name == "" {
		return deny(fmt.Sprintf("uid %d has no account name", p.UID))
	}
	// The legacy CLI treats a SUDO_USER outside its owner grammar as no caller at all (single-user authority): an account
	// it cannot represent is refused here, before anything runs for it.
	if (role == RoleAdmin || role == RoleMember) && !accountRE.MatchString(name) {
		return deny(fmt.Sprintf("account %q is not a name Frostline can act for", name))
	}
	return Principal{UID: p.UID, GID: p.GID, Groups: p.Groups, PID: p.PID, Account: name, Role: role}, nil
}

// Delegate is who a call from the admitted principal p acts as, given the account its call says it is made for
// (wire Call.ActingFor). Only the service account speaks for another: the service-side CLI the box's sudo rule or the
// core itself starts calls the core through the front for the member it serves, and the front names that account from
// SUDO_USER. The call is then the account's, decided under the account's rules, as the admission table would have
// admitted it: the admin recorded in the policy, or a live member of the users group. An account the table would not
// admit is refused here, never answered as the service. A call that names nobody, root, or the service's own account is
// the kit's own job and stays the service's; so does any call on a box that is not a team box (single-user authority),
// and any statement from a principal that is not the service account (void: it can only keep its own authority).
func (pol Policy) Delegate(p Principal, actingFor string, accounts Accounts) (Principal, error) {
	if actingFor == "" || p.Role != RoleService || pol.UsersGID == nil || actingFor == "root" || actingFor == p.Account {
		return p, nil
	}
	deny := func(reason string) (Principal, error) {
		return Principal{}, &Refusal{Reason: reason, Message: RefusedMessage}
	}
	if !accountRE.MatchString(actingFor) {
		return deny(fmt.Sprintf("service pid %d made a call for %q, which is not an account name Frostline can act for", p.PID, actingFor))
	}
	uid, err := accounts.UID(actingFor)
	if err != nil {
		return deny(fmt.Sprintf("service pid %d made a call for %q: %v", p.PID, actingFor, err))
	}
	role := RoleMember
	switch {
	case uid == 0 || uid == p.UID:
		return p, nil
	case pol.AdminUID != nil && uid == *pol.AdminUID:
		role = RoleAdmin
	case !liveMember(accounts, uid, *pol.UsersGID):
		return deny(fmt.Sprintf("service pid %d made a call for %q (uid %d), who is neither the admin nor in the users group", p.PID, actingFor, uid))
	}
	if name, nerr := accounts.Name(uid); nerr != nil || name != actingFor {
		return deny(fmt.Sprintf("service pid %d made a call for %q, which uid %d does not carry", p.PID, actingFor, uid))
	}
	return Principal{UID: p.UID, GID: p.GID, Groups: p.Groups, PID: p.PID, Account: actingFor, Role: role, Delegated: true}, nil
}

// accountRE is frostline_users.OWNER_RE.
var accountRE = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$`)

func inGroups(gid uint32, p Peer) bool {
	if p.GID == gid {
		return true
	}
	for _, g := range p.Groups {
		if g == gid {
			return true
		}
	}
	return false
}
