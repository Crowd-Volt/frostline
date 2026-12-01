package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"syscall"

	"frostline/adapters/hostfacts"
	"frostline/adapters/sqlite"
	"frostline/api/wire"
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

// openStateStore opens (and migrates) the state store.
func openStateStore(ctx context.Context, state string, uid uint32) (*sqlite.Store, error) {
	path, err := stateStorePath(state, uid)
	if err != nil {
		return nil, err
	}
	store, err := sqlite.Open(ctx, path, sqlite.Options{})
	if err != nil {
		return nil, fmt.Errorf("open state store: %w", err)
	}
	return store, nil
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
	if !c.Person() || c.Origin.Restricted() || c.RunOwnerOnly {
		return false
	}
	in, err := facts.InGroup(c.Principal.Account, authz.AdminGroup)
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
		box := c.Box()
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
	return service.FailCode(code, err.Error()).Outcome()
}
