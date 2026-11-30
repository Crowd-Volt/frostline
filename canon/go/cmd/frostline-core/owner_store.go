package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"syscall"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/adapters/sqlite"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/internal/statelayout"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// ownerStore is the ownership API of the core's state store (adapters/sqlite): the only authority for who owns a device
// or a run (REVIEW-1660 finding 4; root ruling 11-26 "one state store").
type ownerStore interface {
	hostfacts.StateBook
	Owner(ctx context.Context, kind sqlite.OwnerKind, name string) (string, bool, error)
	SetOwner(ctx context.Context, kind sqlite.OwnerKind, name, owner string) error
	ClaimOwner(ctx context.Context, kind sqlite.OwnerKind, name, owner string) (bool, error)
	ClearOwner(ctx context.Context, kind sqlite.OwnerKind, name string) error
	Owners(ctx context.Context, kind sqlite.OwnerKind) (map[string]string, error)
}

// stateStorePath is the core's one SQLite store (the tap journal, sessions, owners), under the host-only directory nsguard
// hides from every device tree. The file keeps its first name so an upgrade opens the same database.
func stateStorePath(state string, uid uint32) (string, error) {
	directory := filepath.Join(state, "control-socket")
	if err := os.Mkdir(directory, 0o700); err != nil && !errors.Is(err, os.ErrExist) {
		return "", fmt.Errorf("create control directory: %w", err)
	}
	info, err := os.Lstat(directory)
	if err != nil {
		return "", fmt.Errorf("inspect control directory: %w", err)
	}
	stat, ok := info.Sys().(*syscall.Stat_t)
	if !ok || stat.Uid != uid || !info.IsDir() || info.Mode().Perm() != 0o700 {
		return "", hostfacts.ErrControlPeer
	}
	return filepath.Join(directory, "tap-state.sqlite"), nil
}

// openStateStore opens (and migrates) the state store, then moves an older kit's owner.json records into it once.
func openStateStore(ctx context.Context, state, home string, uid uint32) (*sqlite.Store, error) {
	path, err := stateStorePath(state, uid)
	if err != nil {
		return nil, err
	}
	store, err := sqlite.Open(ctx, path, sqlite.Options{})
	if err != nil {
		return nil, fmt.Errorf("open state store: %w", err)
	}
	n, err := importLegacyOwners(ctx, store, state)
	if err != nil {
		return nil, errors.Join(err, store.Close())
	}
	if n > 0 {
		slog.Info("owners imported from owner.json", "records", n)
	}
	sessions, err := importLegacySessions(ctx, store, state,
		&olderKit{Procfs: "/proc", BootID: service.HostBootID(), Now: time.Now(), Home: home, UID: uid})
	if err != nil {
		return nil, errors.Join(err, store.Close())
	}
	if sessions > 0 {
		slog.Info("sessions imported from session.json", "records", sessions)
	}
	return store, nil
}

// maxOwnerFile bounds one legacy owner.json ({"owner": NAME}).
const maxOwnerFile = 4096

// legacyOwnerFile is one owner.json found by the import, with the device lock that guards it (devices only).
type legacyOwnerFile struct {
	lock   *os.File
	path   string
	record sqlite.OwnerRecord
}

// importLegacyOwners moves every devices/NAME/owner.json and runs/ID/owner.json of an older kit into the store, once:
// each device's under its lock (LAUNCH.lock, the lock `up` claims under), in one transaction that also marks the import
// done, and deletes the files after the commit. A file that appears later is never read; the state tree is readable by
// device code, so nothing in it is an ownership authority any more. It returns how many records it moved.
func importLegacyOwners(ctx context.Context, store *sqlite.Store, state string) (int, error) {
	done, err := store.LegacyOwnersImported(ctx)
	if err != nil || done {
		return 0, err
	}
	agent := statelayout.AgentRoot(state)
	var found []legacyOwnerFile
	defer func() {
		for _, f := range found {
			if f.lock != nil {
				_ = f.lock.Close()
			}
		}
	}()
	scan := func(dir string, kind sqlite.OwnerKind) error {
		entries, rerr := os.ReadDir(dir)
		if errors.Is(rerr, os.ErrNotExist) {
			return nil
		}
		if rerr != nil {
			return fmt.Errorf("list %s: %w", dir, rerr)
		}
		for _, e := range entries {
			name := e.Name()
			if !e.IsDir() || sqlite.ValidOwnerRecord(kind, name, "") != nil {
				continue
			}
			path := filepath.Join(dir, name, "owner.json")
			if _, lerr := os.Lstat(path); lerr != nil {
				continue
			}
			f := legacyOwnerFile{path: path}
			if kind == sqlite.OwnerDevice {
				f.lock = lockDevice(filepath.Join(dir, name, "LAUNCH.lock"))
			}
			owner, oerr := readLegacyOwner(path)
			if oerr != nil {
				slog.Warn("owner.json not imported", "path", path, "err", oerr)
			} else {
				f.record = sqlite.OwnerRecord{Kind: kind, Name: name, Owner: owner}
			}
			found = append(found, f)
		}
		return nil
	}
	if serr := scan(filepath.Join(agent, "devices"), sqlite.OwnerDevice); serr != nil {
		return 0, serr
	}
	if serr := scan(filepath.Join(state, "runs"), sqlite.OwnerRun); serr != nil {
		return 0, serr
	}
	var records []sqlite.OwnerRecord
	for _, f := range found {
		if f.record.Owner != "" {
			records = append(records, f.record)
		}
	}
	imported, err := store.ImportLegacyOwners(ctx, records)
	if err != nil || !imported {
		return 0, err
	}
	for _, f := range found {
		if rmErr := os.Remove(f.path); rmErr != nil && !errors.Is(rmErr, os.ErrNotExist) {
			slog.Warn("imported owner.json not removed (never read again)", "path", f.path, "err", rmErr)
		}
	}
	return len(records), nil
}

// lockDevice takes the device's launch lock for the import. A lock held by a live `up` (its device is running) is not
// waited for: that up claimed before it started, the claim is in the file, and no writer of owner.json exists in this kit.
func lockDevice(path string) *os.File {
	f, err := os.OpenFile(path, os.O_RDWR|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0) //nolint:gosec // under the state folder, name validated
	if err != nil {
		return nil
	}
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil { //nolint:gosec // an fd
		_ = f.Close()
		return nil
	}
	return f
}

// readLegacyOwner reads one owner.json: a regular file, no link, at most 4 KiB, {"owner": NAME}.
func readLegacyOwner(path string) (string, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK|syscall.O_CLOEXEC, 0) //nolint:gosec // under the state folder
	if err != nil {
		return "", fmt.Errorf("open: %w", err)
	}
	defer func() { _ = f.Close() }()
	if st, serr := f.Stat(); serr != nil || !st.Mode().IsRegular() {
		return "", errors.New("not a regular file")
	}
	b, err := io.ReadAll(io.LimitReader(f, maxOwnerFile+1))
	if err != nil || len(b) > maxOwnerFile {
		return "", errors.New("unreadable or too big")
	}
	var rec struct {
		Owner string `json:"owner"`
	}
	if json.Unmarshal(b, &rec) != nil || sqlite.ValidOwnerRecord(sqlite.OwnerDevice, "x", rec.Owner) != nil || rec.Owner == "" {
		return "", errors.New("malformed")
	}
	return rec.Owner, nil
}

// groupFacts answers the one host question ownerHandler asks about a person (hostfacts.Host).
type groupFacts interface {
	InGroup(account, group string) (bool, error)
}

var (
	// errOwnerCaller: the caller may not use _owner at all.
	errOwnerCaller = errors.New("_owner is for the Frostline service and " + authz.AdminGroup + " only")
	// errOwnerSelf: an admin's direct run reads ownership and records only itself.
	errOwnerSelf = errors.New("_owner: an admin may only get, list, or set their own account as owner")
	// errOwnerRunsOnly: a direct run records runs. Only the service records who owns a device.
	errOwnerRunsOnly = errors.New("_owner: an admin may set the owner of a run only, never of a device")
	// errOwnerTaken: an admin's set never replaces another account's record.
	errOwnerTaken = errors.New("_owner: owned by another account")
)

// directAdmin reports a member of frostline-admin calling from their own shell: a CLI tree run directly (the lab and dev
// route), which records its own runs and asks who owns what. It is the live group database's answer, not the admission
// role (a second admin is admitted as a member); a group that cannot be read makes nobody an admin. A restricted origin
// or a Code Mode inner call is never a direct shell. facts reads the group and passwd files, not NSS: an admin who exists
// only in a directory service is refused.
func directAdmin(c *service.Request, facts groupFacts) bool {
	p := c.Principal
	if p.Role != principal.RoleAdmin && p.Role != principal.RoleMember {
		return false
	}
	if p.Account == "" || c.Origin.Restricted() || c.RunOwnerOnly {
		return false
	}
	in, err := facts.InGroup(p.Account, authz.AdminGroup)
	return err == nil && in
}

// ownerHandler serves the internal verb _owner, the only way the Python CLI reads or records ownership:
//
//	_owner get KIND NAME          → {"owner": NAME|null}
//	_owner set KIND NAME OWNER    → {}         (an `up` that holds the device's lock)
//	_owner clear KIND NAME        → {}
//	_owner list KIND              → {"owners": {NAME: OWNER}}
//
// KIND is device or run. The service account (a process of the box in the host namespace, outside every device unit:
// local.Policy.Admit) and root may do all four. A member of frostline-admin (directAdmin) may get and list, and set only a
// run, with their own account as OWNER, that is unowned or already theirs (ClaimOwner): this verb never lets a person take
// over a record, assign ownership to someone else, set a device's owner, or clear one. Everyone else is refused; other members already before this (authz: _owner is not in MEMBER_HIDDEN, so an underscore verb is
// admin-only) and here. A refusal or an unreadable store is an error to the caller, never "no owner".
func ownerHandler(store ownerStore, facts groupFacts) service.Handler {
	return func(ctx context.Context, c *service.Request) (service.Reply, error) {
		box := c.Principal.Role == principal.RoleService || c.Principal.Role == principal.RoleRoot
		if !box && !directAdmin(c, facts) {
			return ownerRefusal(wire.CodeDenied, errOwnerCaller), nil
		}
		args, ok := service.TypedArguments(c.Args).(*schema.InternalOwnerArgs)
		if !ok || args.Action == nil || args.Kind == nil {
			return ownerRefusal(wire.CodeUsage, errors.New("usage: _owner get|set|clear|list KIND [NAME [OWNER]]")), nil
		}
		kind, name, owner := sqlite.OwnerKind(*args.Kind), deref(args.Name), deref(args.Owner)
		if !box && *args.Action != "get" && *args.Action != "list" {
			if *args.Action != "set" || owner != c.Principal.Account {
				return ownerRefusal(wire.CodeDenied, errOwnerSelf), nil
			}
			if kind != sqlite.OwnerRun {
				return ownerRefusal(wire.CodeDenied, errOwnerRunsOnly), nil
			}
		}
		var result any
		var err error
		switch *args.Action {
		case "get":
			var found bool
			owner, found, err = store.Owner(ctx, kind, name)
			result = map[string]*string{"owner": nil}
			if found {
				result = map[string]*string{"owner": &owner}
			}
		case "set":
			claimed := true
			if box {
				err = store.SetOwner(ctx, kind, name, owner)
			} else {
				claimed, err = store.ClaimOwner(ctx, kind, name, owner)
			}
			if err == nil && !claimed {
				return ownerRefusal(wire.CodeDenied, errOwnerTaken), nil
			}
			result = struct{}{}
		case "clear":
			err = store.ClearOwner(ctx, kind, name)
			result = struct{}{}
		case "list":
			var owners map[string]string
			owners, err = store.Owners(ctx, kind)
			result = map[string]map[string]string{"owners": owners}
		default:
			err = fmt.Errorf("%w: action %q", sqlite.ErrOwnerRecord, *args.Action)
		}
		if errors.Is(err, sqlite.ErrOwnerRecord) {
			return ownerRefusal(wire.CodeUsage, err), nil
		}
		if err != nil {
			return ownerRefusal(wire.CodeDeviceFailure, err), nil
		}
		body, err := json.Marshal(result)
		if err != nil {
			return ownerRefusal(wire.CodeDeviceFailure, err), nil
		}
		return service.Reply{Code: 0, Started: true, Result: body}, nil
	}
}

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

func ownerRefusal(code wire.Code, err error) service.Reply {
	exit := 2
	if code == wire.CodeDeviceFailure {
		exit = 20
	}
	return service.Reply{Code: exit, Err: &wire.Error{Code: code, Message: err.Error(), Effect: wire.EffectNone}}
}
