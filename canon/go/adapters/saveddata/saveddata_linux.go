//go:build linux

package saveddata

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/appdata"
	"frostline/internal/statelayout"
	"frostline/ports"
)

// Data is ports.SavedData over the state folder.
type Data struct {
	// Getenv reads the box's environment for the snapshot quota (nil: the process's).
	Getenv func(string) string
	// State is the box's state folder: its appdata and appdata-snapshots folders hold the saved data and the snapshots.
	State string
}

var _ ports.SavedData = Data{}

const (
	launchLockWait = 200 * time.Millisecond
	defaultLimit   = 2048 << 20
)

func (d Data) root() string { return filepath.Join(d.State, "appdata") }

// Store implements ports.SavedData.
func (d Data) Store(ref ports.StoreRef) string {
	return appdata.StorePath(d.State, ref.Key, ref.Bundle)
}

// Root implements ports.SavedData.
func (d Data) Root() string { return d.root() }

func (d Data) snapshots() string { return filepath.Join(d.State, "appdata-snapshots") }

// Quota implements ports.SavedData: FROSTLINE_SNAPSHOT_MAX_COUNT and FROSTLINE_SNAPSHOT_MAX_MIB (the service's environment) raise or
// lower the defaults.
func (d Data) Quota() appdata.Quota {
	get := d.Getenv
	if get == nil {
		get = os.Getenv
	}
	read := func(name string, def int) int {
		if n, err := strconv.Atoi(get(name)); err == nil && n > 0 {
			return n
		}
		return def
	}
	return appdata.Quota{Count: read("FROSTLINE_SNAPSHOT_MAX_COUNT", appdata.DefaultQuota.Count), MiB: read("FROSTLINE_SNAPSHOT_MAX_MIB", appdata.DefaultQuota.MiB)}
}

func absent(err error) bool {
	return errors.Is(err, fs.ErrNotExist) || errors.Is(err, unix.ENOTDIR) || errors.Is(err, unix.ELOOP)
}

// descend opens the folders parts one below the other from fd, never through a link. A part that is not there, or is a link or a
// file, is an absent error.
func descend(fd int, parts ...string) (int, error) {
	cur, owned := fd, false
	for _, part := range parts {
		next, err := openDirAt(cur, part)
		if owned {
			closeFD(cur)
		}
		if err != nil {
			return -1, err
		}
		cur, owned = next, true
	}
	if !owned {
		return unix.Dup(fd) //nolint:wrapcheck // the descriptor of the same folder
	}
	return cur, nil
}

// Stores implements ports.SavedData.
func (d Data) Stores(ctx context.Context) ([]appdata.Store, error) {
	root, err := openDirAt(unix.AT_FDCWD, d.root())
	if absent(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	defer closeFD(root)
	keys, err := listDir(root)
	if err != nil {
		return nil, err
	}
	var out []appdata.Store
	for _, k := range keys {
		if k.mode != unix.S_IFDIR {
			continue
		}
		if xerr := ctx.Err(); xerr != nil {
			return nil, fmt.Errorf("listing the saved data was cancelled: %w", xerr)
		}
		out, err = d.keyStores(root, k.name, out)
		if err != nil {
			return nil, err
		}
	}
	return out, nil
}

func (d Data) keyStores(root int, key string, out []appdata.Store) ([]appdata.Store, error) {
	dev, err := openDirAt(root, key)
	if absent(err) {
		return out, nil
	}
	if err != nil {
		return nil, err
	}
	defer closeFD(dev)
	bundles, err := listDir(dev)
	if err != nil {
		return nil, err
	}
	for _, b := range bundles {
		if b.mode != unix.S_IFDIR || strings.HasPrefix(b.name, ".") {
			continue
		}
		st := appdata.Store{Key: key, Bundle: b.name, Path: filepath.Join(d.root(), key, b.name)}
		if store, serr := openDirAt(dev, b.name); serr == nil {
			var info unix.Stat_t
			st.Saved = unix.Fstatat(store, "home", &info, unix.AT_SYMLINK_NOFOLLOW) == nil && info.Mode&unix.S_IFMT == unix.S_IFDIR
			if raw, rerr := readMeta(store); rerr == nil {
				var meta map[string]json.RawMessage
				if json.Unmarshal(raw, &meta) == nil {
					st.SavedAt, st.Files, st.Bytes = meta["saved_at"], meta["files"], meta["bytes"]
				}
			}
			closeFD(store)
		}
		out = append(out, st)
	}
	return out, nil
}

func (d Data) storePath(ref ports.StoreRef) (string, error) {
	path := appdata.StorePath(d.State, ref.Key, ref.Bundle)
	if path == "" {
		return "", &ports.SavedError{Kind: "usage", Message: "give an added app name or a valid bundle ID", Next: "frostline app list"}
	}
	return path, nil
}

// groups are the application groups of the group containers of the store's home: the app's own, never the system File Provider's
// or a link.
func groups(store int) []string {
	fd, err := descend(store, "home", "Library", "Group Containers")
	if err != nil {
		return nil
	}
	defer closeFD(fd)
	entries, err := listDir(fd)
	if err != nil {
		return nil
	}
	var out []string
	for _, e := range entries {
		if e.mode == unix.S_IFDIR && strings.HasPrefix(e.name, "group.") && e.name != appdata.SystemGroupContainer {
			out = append(out, e.name)
		}
	}
	return out
}

// clearFacts reads what an erase of the store needs: the keychain, and the groups another app of the device also stores.
func clearFacts(dev int, bundle string) (appdata.ClearFacts, error) {
	var f appdata.ClearFacts
	store, err := openDirAt(dev, bundle)
	if err != nil {
		return f, err
	}
	defer closeFD(store)
	if fd, kerr := descend(store, "home", "Library", "Keychains"); kerr == nil {
		f.HasKeychain = true
		closeFD(fd)
	}
	f.Present = groups(store)
	if len(f.Present) == 0 {
		return f, nil
	}
	others, err := listDir(dev)
	if err != nil {
		return f, err
	}
	taken := map[string]bool{}
	for _, o := range others {
		if o.mode != unix.S_IFDIR || strings.HasPrefix(o.name, ".") || o.name == bundle {
			continue
		}
		if fd, oerr := openDirAt(dev, o.name); oerr == nil {
			for _, g := range groups(fd) {
				taken[g] = true
			}
			closeFD(fd)
		}
	}
	for _, g := range f.Present {
		if taken[g] {
			f.Shared = append(f.Shared, g)
		}
	}
	return f, nil
}

// Clear implements ports.SavedData (frostline_core.app_data_clear, canon4.33 L4-0184, canon4.35, canon4.36).
func (d Data) Clear(ctx context.Context, ref ports.StoreRef, keepKeychain, force bool) (ports.ClearResult, error) {
	path, err := d.storePath(ref)
	if err != nil {
		return ports.ClearResult{}, err
	}
	gone := ports.ClearResult{Cleared: false, Why: "no saved data", Store: path}
	dev, err := openDirAt(unix.AT_FDCWD, filepath.Dir(path))
	if absent(err) {
		return gone, nil
	}
	if err != nil {
		return ports.ClearResult{}, err
	}
	defer closeFD(dev)
	var info unix.Stat_t
	if xerr := unix.Fstatat(dev, ref.Bundle, &info, unix.AT_SYMLINK_NOFOLLOW); xerr != nil {
		return gone, nil //nolint:nilerr // no store is nothing to erase
	}
	if info.Mode&unix.S_IFMT != unix.S_IFDIR {
		return ports.ClearResult{}, &ports.SavedError{Kind: "internal", Message: "the saved data of " + ref.Bundle + " is not a folder"}
	}
	release, err := lockAt(ctx, dev, ref.Bundle, false) // never under a save in progress, and the kept entries back before one
	if err != nil {
		return ports.ClearResult{}, err
	}
	defer release()
	facts, err := clearFacts(dev, ref.Bundle)
	if err != nil {
		return ports.ClearResult{}, err
	}
	plan := appdata.PlanClear(&facts, keepKeychain, force)
	res := ports.ClearResult{Cleared: true, Store: path, Keychain: "removed", Shared: plan.Shared}
	if keepKeychain {
		res.Keychain = "kept"
	}
	aside := fmt.Sprintf(".%s.clear-%d-%d", ref.Bundle, os.Getpid(), time.Now().UnixNano()) // a stale one never blocks the next erase
	asidePath := filepath.Join(filepath.Dir(path), aside)
	if err := unix.Renameat(dev, ref.Bundle, dev, aside); err != nil {
		return ports.ClearResult{}, fmt.Errorf("move the saved data aside: %w", err)
	}
	if len(plan.Keep) > 0 {
		kept, kerr := keepBack(dev, aside, ref.Bundle, plan.Keep)
		res.Kept = kept
		if kerr != nil { // what was to be kept is never deleted with the rest: the saved data is put back as it was
			_ = removeTree(path)
			if rerr := unix.Renameat(dev, aside, dev, ref.Bundle); rerr != nil {
				return ports.ClearResult{}, fmt.Errorf("keep the kept entries (%w) and put the data back: %w", kerr, rerr)
			}
			return ports.ClearResult{}, fmt.Errorf("keep the kept entries: %w", kerr)
		}
	}
	if err := removeTree(asidePath); err != nil {
		return ports.ClearResult{}, &ports.SavedError{Kind: "internal", Message: "the saved data was moved aside but could not be removed: " + err.Error()}
	}
	return res, nil
}

// keepBack makes a fresh store and moves the entries rels of the home in aside into its home (the keychain, a shared group
// container). An entry that is not there as a plain path, a link or a folder behind a link, is not kept.
func keepBack(dev int, aside, bundle string, rels []string) ([]string, error) {
	if err := unix.Mkdirat(dev, bundle, 0o700); err != nil {
		return nil, fmt.Errorf("make a fresh store: %w", err)
	}
	newStore, err := openDirAt(dev, bundle)
	if err != nil {
		return nil, err
	}
	defer closeFD(newStore)
	var kept []string
	for _, rel := range rels {
		parts := strings.Split(rel, "/")
		src, serr := descend(dev, append([]string{aside, "home"}, parts[:len(parts)-1]...)...)
		if serr != nil {
			continue
		}
		var info unix.Stat_t
		if unix.Fstatat(src, parts[len(parts)-1], &info, unix.AT_SYMLINK_NOFOLLOW) != nil {
			closeFD(src)
			continue
		}
		dst, derr := ensureDirs(newStore, append([]string{"home"}, parts[:len(parts)-1]...)...)
		if derr != nil {
			closeFD(src)
			return kept, derr
		}
		rerr := unix.Renameat(src, parts[len(parts)-1], dst, parts[len(parts)-1])
		closeFD(src)
		closeFD(dst)
		if rerr != nil {
			return kept, fmt.Errorf("keep %s: %w", rel, rerr)
		}
		kept = append(kept, rel)
	}
	slices.Sort(kept)
	return kept, nil
}

// ensureDirs opens the folders parts below fd, making the ones that are not there (home 0700, the others 0755).
func ensureDirs(fd int, parts ...string) (int, error) {
	cur, owned := fd, false
	for i, part := range parts {
		mode := uint32(0o755)
		if i == 0 {
			mode = 0o700
		}
		if err := unix.Mkdirat(cur, part, mode); err != nil && !errors.Is(err, unix.EEXIST) {
			if owned {
				closeFD(cur)
			}
			return -1, fmt.Errorf("make %s: %w", part, err)
		}
		next, err := openDirAt(cur, part)
		if owned {
			closeFD(cur)
		}
		if err != nil {
			return -1, err
		}
		cur, owned = next, true
	}
	if !owned {
		return unix.Dup(fd) //nolint:wrapcheck // the same folder
	}
	return cur, nil
}

func (d Data) memberDir(member string, create bool) (string, int, error) {
	if !appdata.ValidMember(member) {
		return "", -1, &ports.SavedError{Kind: "internal", Message: "the snapshot owner is not an account"}
	}
	path := filepath.Join(d.snapshots(), member)
	if create {
		if err := os.MkdirAll(d.snapshots(), 0o755); err != nil { //nolint:gosec // a folder of names, like the saved data's own
			return "", -1, fmt.Errorf("make the snapshot folder: %w", err)
		}
		if err := os.Mkdir(path, 0o700); err != nil && !errors.Is(err, fs.ErrExist) {
			return "", -1, fmt.Errorf("make the member's snapshot folder: %w", err)
		}
	}
	fd, err := openDirAt(unix.AT_FDCWD, path)
	return path, fd, err
}

// Snapshots implements ports.SavedData.
func (d Data) Snapshots(_ context.Context, member string) ([]appdata.Snapshot, error) {
	_, fd, err := d.memberDir(member, false)
	if absent(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	defer closeFD(fd)
	return snapshotRows(fd), nil
}

// snapshotRows are the member's snapshots by name (hidden stages are not snapshots).
func snapshotRows(member int) []appdata.Snapshot {
	entries, err := listDir(member)
	if err != nil {
		return nil
	}
	var rows []appdata.Snapshot
	for _, e := range entries {
		if strings.HasPrefix(e.name, ".") || e.mode != unix.S_IFDIR {
			continue
		}
		row := appdata.Snapshot{Name: e.name}
		var meta map[string]json.RawMessage
		if fd, oerr := openDirAt(member, e.name); oerr == nil {
			if raw, rerr := readMeta(fd); rerr == nil {
				_ = json.Unmarshal(raw, &meta)
			}
			closeFD(fd)
		}
		var bundle string
		if json.Unmarshal(meta["snapshot_bundle"], &bundle) == nil && bundle != "" {
			row.Bundle = &bundle
		} else {
			row.Problem = "no receipt"
		}
		row.Bytes, row.Files = intOf(meta["bytes"]), intOf(meta["files"])
		row.SavedAt, row.CloneMode = meta["forked_at"], meta["clone_mode"]
		_ = json.Unmarshal(meta["session"], &row.Session)    // no receipt word: no session saved it
		_ = json.Unmarshal(meta["forked_from"], &row.Device) // no receipt word: no device recorded
		rows = append(rows, row)
	}
	return rows
}

// intOf is int(meta.get(key) or 0): a number or a numeral, else 0.
func intOf(raw json.RawMessage) int64 {
	var f float64
	if json.Unmarshal(raw, &f) == nil {
		return int64(f)
	}
	var text string
	if json.Unmarshal(raw, &text) == nil {
		n, _ := strconv.ParseInt(text, 10, 64)
		return n
	}
	return 0
}

// SnapshotBundle implements ports.SavedData (frostline_core._snapshot_source).
func (d Data) SnapshotBundle(_ context.Context, member, name string) (string, bool, error) {
	if !appdata.ValidSnapshotName(name) {
		return "", false, &ports.SavedError{Kind: "usage", Message: appdata.NameProblem}
	}
	_, fd, err := d.memberDir(member, false)
	if absent(err) {
		return "", false, nil
	}
	if err != nil {
		return "", false, err
	}
	defer closeFD(fd)
	var info unix.Stat_t
	if xerr := unix.Fstatat(fd, name, &info, unix.AT_SYMLINK_NOFOLLOW); xerr != nil {
		return "", false, nil //nolint:nilerr // no such snapshot
	}
	snap, err := openDirAt(fd, name)
	if err != nil {
		return "", false, &ports.SavedError{Kind: "internal", Message: "snapshot " + name + " has no receipt"}
	}
	defer closeFD(snap)
	raw, err := readMeta(snap)
	if err != nil {
		if absent(unwrapPath(err)) {
			return "", false, &ports.SavedError{Kind: "internal", Message: "snapshot " + name + " has no receipt"}
		}
		return "", false, &ports.SavedError{Kind: "internal", Message: "snapshot " + name + " has an invalid receipt"}
	}
	var meta struct {
		Bundle any `json:"snapshot_bundle"`
	}
	if json.Unmarshal(raw, &meta) != nil {
		return "", false, &ports.SavedError{Kind: "internal", Message: "snapshot " + name + " has an invalid receipt"}
	}
	bundle, ok := meta.Bundle.(string)
	if !ok || !appdata.ValidBundleID(bundle) {
		return "", false, &ports.SavedError{Kind: "internal", Message: "snapshot " + name + " has an invalid bundle ID"}
	}
	return bundle, true, nil
}

func unwrapPath(err error) error {
	var errno unix.Errno
	if errors.As(err, &errno) {
		return errno
	}
	return err
}

// Remove implements ports.SavedData (appdata.remove_store): the snapshot is renamed to a hidden name first, so a reader sees all of it
// or none, and a crash leaves only a .NAME.rm that gc collects.
func (d Data) Remove(ctx context.Context, member, name string) error {
	path, fd, err := d.memberDir(member, false)
	if err != nil {
		if absent(err) {
			return &ports.SavedError{Kind: "not-found", Message: "nothing saved there"}
		}
		return err
	}
	defer closeFD(fd)
	release, err := lockAt(ctx, fd, name, false)
	if err != nil {
		return err
	}
	defer release()
	var info unix.Stat_t
	if unix.Fstatat(fd, name, &info, unix.AT_SYMLINK_NOFOLLOW) != nil || info.Mode&unix.S_IFMT != unix.S_IFDIR {
		return &ports.SavedError{Kind: "not-found", Message: "nothing saved there"}
	}
	hidden := "." + name + ".rm"
	if unix.Fstatat(fd, hidden, &info, unix.AT_SYMLINK_NOFOLLOW) == nil {
		if err := removeTree(filepath.Join(path, hidden)); err != nil {
			return err
		}
	}
	if err := unix.Renameat(fd, name, fd, hidden); err != nil {
		return fmt.Errorf("remove a snapshot: %w", err)
	}
	return removeTree(filepath.Join(path, hidden))
}

// removeTree deletes a folder a clone made, whose folders may have inherited a mode that cannot be entered.
func removeTree(path string) error {
	_ = filepath.WalkDir(path, func(p string, e fs.DirEntry, err error) error {
		if e != nil && e.IsDir() {
			_ = os.Chmod(p, 0o700) //nolint:gosec // a clone's own folder, made enterable to be removed
		}
		return nil
	})
	if err := os.RemoveAll(path); err != nil {
		return fmt.Errorf("remove %s: %w", filepath.Base(path), err)
	}
	return nil
}

// Save implements ports.SavedData (frostline_core.cmd_app_data_snapshot, save).
func (d Data) Save(ctx context.Context, req *ports.SnapshotSave) (ports.CloneReport, error) {
	src, err := d.storePath(req.From)
	if err != nil {
		return ports.CloneReport{}, err
	}
	memberPath, member, err := d.memberDir(req.Member, true)
	if err != nil {
		return ports.CloneReport{}, err
	}
	defer closeFD(member)
	release, err := lockAt(ctx, member, "_quota", false) // one account's saves count and publish one at a time
	if err != nil {
		return ports.CloneReport{}, err
	}
	defer release()
	q := d.Quota()
	dec := appdata.Save(snapshotRows(member), req.Name, req.App, req.Replace, q)
	if dec.Refusal != nil {
		return ports.CloneReport{}, &ports.SavedError{Kind: dec.Refusal.Class, Message: dec.Refusal.Message, Next: dec.Refusal.Next}
	}
	limit := req.LimitMiB << 20
	if limit <= 0 {
		limit = defaultLimit
	}
	quotaHit := dec.Left < limit
	if quotaHit {
		limit = dec.Left
	}
	report, err := fork(ctx, src, filepath.Join(memberPath, req.Name), limit, req.From.Bundle, req.Session, dec.Replace)
	if err != nil {
		var f *forkError
		if errors.As(err, &f) && f.kind == kindTooBig && quotaHit {
			return ports.CloneReport{}, &ports.SavedError{Kind: "full", Message: fmt.Sprintf("this snapshot would go over your snapshot quota (%d MiB of saved data in total)", q.MiB),
				Next: "frostline state list   (what you hold), then frostline state rm NAME", Bytes: f.bytes, Limit: f.limit}
		}
		return ports.CloneReport{}, savedErr(err)
	}
	report.Replaced = &dec.Replace
	return report, nil
}

// Restore implements ports.SavedData: the device's launch lock first, so no launch can start between the answer of InUse and the copy.
func (d Data) Restore(ctx context.Context, req *ports.SnapshotRestore) (ports.CloneReport, error) {
	dst, err := d.storePath(req.Into)
	if err != nil {
		return ports.CloneReport{}, err
	}
	memberPath, member, err := d.memberDir(req.Member, false)
	if err != nil {
		return ports.CloneReport{}, &ports.SavedError{Kind: "not-found", Message: "no snapshot called " + req.Name, Next: "frostline state list"}
	}
	closeFD(member)
	lockDir := statelayout.DeviceRoot(d.State, req.Device)
	if req.Device == "" {
		lockDir = d.State // the solo session's launch lock is the state folder's own (LAUNCH_LOCK = R/LAUNCH.lock)
	}
	if xerr := os.MkdirAll(lockDir, 0o755); xerr != nil { //nolint:gosec // the device's own folder
		return ports.CloneReport{}, fmt.Errorf("make the device folder: %w", xerr)
	}
	lock, err := unix.Open(filepath.Join(lockDir, "LAUNCH.lock"), unix.O_RDWR|unix.O_CREAT|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return ports.CloneReport{}, fmt.Errorf("open the launch lock: %w", err)
	}
	release, err := waitFlock(ctx, lock, unix.LOCK_EX, launchLockWait) // a boot replay's lock probe may finish first
	if err != nil {
		if errors.Is(err, errBusy) {
			return ports.CloneReport{}, &ports.SavedError{Kind: "busy", Message: "the target device is in use", Next: "frostline down"}
		}
		return ports.CloneReport{}, err
	}
	defer release()
	if busy, ierr := req.InUse(ctx); ierr != nil {
		return ports.CloneReport{}, fmt.Errorf("check the saved data is not in use: %w", ierr)
	} else if busy {
		return ports.CloneReport{}, &ports.SavedError{Kind: "busy", Message: "the target app data is in use", Next: "frostline down"}
	}
	limit := req.LimitMiB << 20
	if limit <= 0 {
		limit = defaultLimit
	}
	report, err := fork(ctx, filepath.Join(memberPath, req.Name), dst, limit, "", "", false)
	if err != nil {
		return ports.CloneReport{}, savedErr(err)
	}
	return report, nil
}

// CloneLive implements ports.SavedData (`fork`): the live home of a running device, which its caller holds still, cloned into a new
// store and published with its receipt. The store must hold no saved data: a fork never replaces a device's data.
func (d Data) CloneLive(ctx context.Context, req *ports.LiveClone) (ports.CloneReport, error) {
	dst, err := d.storePath(req.Into)
	if err != nil {
		return ports.CloneReport{}, err
	}
	timedOut := &ports.SavedError{Kind: "timeout", Message: "the copy outlived the device's hold"}
	release, err := lockStore(ctx, dst, false)
	if err != nil && ctx.Err() != nil { // the store's lock was not had within the hold
		return ports.CloneReport{}, timedOut
	}
	if err != nil {
		return ports.CloneReport{}, err
	}
	defer release()
	var st unix.Stat_t
	for _, name := range []string{"home", "home.old"} {
		if unix.Lstat(filepath.Join(dst, name), &st) == nil {
			return ports.CloneReport{}, &ports.SavedError{Kind: "usage", Message: "the fork's device already keeps data for this app",
				Next: "name another fork device, or clear that device's data: frostline --device NAME state clear APP"}
		}
	}
	if unix.Lstat(dst, &st) == nil && st.Mode&unix.S_IFMT != unix.S_IFDIR {
		return ports.CloneReport{}, &ports.SavedError{Kind: "usage", Message: "the fork's store is not a folder"}
	}
	limit := req.LimitMiB << 20
	if limit <= 0 {
		limit = defaultLimit
	}
	parent, base := filepath.Dir(dst), filepath.Base(dst)
	stage, previous := filepath.Join(parent, "."+base+".fork-new"), filepath.Join(parent, "."+base+".fork-old")
	defer func() {
		if unix.Lstat(stage, &st) == nil {
			_ = removeTree(stage)
		}
	}()
	if unix.Lstat(stage, &st) == nil {
		if rmErr := removeTree(stage); rmErr != nil {
			return ports.CloneReport{}, rmErr
		}
	}
	if mkErr := unix.Mkdir(stage, 0o700); mkErr != nil {
		return ports.CloneReport{}, savedErr(&forkError{kind: kindCopyFailed, msg: mkErr.Error()})
	}
	report, err := cloneTree(ctx, req.Home, filepath.Join(stage, "home"), limit)
	if err != nil && ctx.Err() != nil { // the copy ran out of its time: a timeout, whatever step it was in
		return ports.CloneReport{}, timedOut
	}
	if err != nil {
		var l *limitError
		if errors.As(err, &l) {
			return ports.CloneReport{}, savedErr(&forkError{kind: kindTooBig, msg: l.Error(), bytes: l.size, limit: l.limit})
		}
		return ports.CloneReport{}, savedErr(&forkError{kind: kindCopyFailed, msg: err.Error()})
	}
	if ctx.Err() != nil { // a copy that outlived its hold is torn: never published
		return ports.CloneReport{}, timedOut
	}
	report.Method = "copy"
	if report.CloneMode == "reflink" {
		report.Method = "reflink"
	}
	report.Seconds = float64(int64(report.MS)) / 1000
	if err := writeReceipt("", stage, &report, "", "", req.From); err != nil {
		return ports.CloneReport{}, savedErr(&forkError{kind: kindCopyFailed, msg: err.Error()})
	}
	if err := publish(stage, previous, dst); err != nil {
		return ports.CloneReport{}, savedErr(&forkError{kind: kindCopyFailed, msg: err.Error()})
	}
	return report, nil
}

type forkKind int

const (
	kindExists   forkKind = iota + 1
	kindOccupied          // the target already has saved data: a copy never overwrites it
	kindTooBig
	kindNotFound
	kindCopyFailed
)

// forkError is appdata.ForkError.
type forkError struct {
	msg          string
	bytes, limit int64
	kind         forkKind
}

func (e *forkError) Error() string { return e.msg }

// DropStages implements ports.SavedData.
func (d Data) DropStages(ctx context.Context) (int, error) {
	keys, err := os.ReadDir(d.root())
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return 0, nil
		}
		return 0, fmt.Errorf("read the saved data: %w", err)
	}
	dropped := 0
	var failed []error
	for _, key := range keys {
		if !key.IsDir() || strings.HasPrefix(key.Name(), ".") {
			continue
		}
		folder := filepath.Join(d.root(), key.Name())
		entries, readErr := os.ReadDir(folder)
		if readErr != nil {
			continue
		}
		for _, entry := range entries {
			bundle, isStage := strings.CutSuffix(entry.Name(), ".fork-new")
			if !isStage || !strings.HasPrefix(bundle, ".") || len(bundle) < 2 {
				continue
			}
			release, lockErr := lockStore(ctx, filepath.Join(folder, bundle[1:]), false)
			if lockErr != nil {
				failed = append(failed, lockErr)
				continue
			}
			var st unix.Stat_t
			if stage := filepath.Join(folder, entry.Name()); unix.Lstat(stage, &st) == nil {
				if rmErr := removeTree(stage); rmErr != nil {
					failed = append(failed, rmErr)
				} else {
					dropped++
				}
			}
			release()
		}
	}
	return dropped, errors.Join(failed...)
}

// savedErr is a clone's failure as the CLI said it (frostline_core._clone_app_data).
func savedErr(err error) error {
	var f *forkError
	if !errors.As(err, &f) {
		return err
	}
	switch f.kind {
	case kindCopyFailed:
	case kindExists:
		return &ports.SavedError{Kind: "usage", Message: f.msg}
	case kindOccupied:
		return &ports.SavedError{Kind: "usage", Message: f.msg,
			Next: "frostline state clear APP   (erases the app's saved data on that device; frostline state save NAME --app APP " +
				"first keeps a copy), then again"}
	case kindNotFound:
		return &ports.SavedError{Kind: "not-found", Message: f.msg,
			Next: "the app has saved nothing on that device yet: frostline up APP, use it, frostline down, then save again"}
	case kindTooBig:
		return &ports.SavedError{Kind: "usage", Message: f.msg, Bytes: f.bytes, Limit: f.limit,
			Next: fmt.Sprintf("retry with --limit-mib N (the data is at least %d bytes)", f.bytes)}
	}
	return &ports.SavedError{Kind: "internal", Message: f.msg}
}

// lockStore locks the store at path (src shared, dst exclusive), making its folder when it is not there.
func lockStore(ctx context.Context, path string, shared bool) (func(), error) {
	parent := filepath.Dir(path)
	if err := os.MkdirAll(parent, 0o755); err != nil { //nolint:gosec // a folder of the saved data's own
		return nil, fmt.Errorf("make %s: %w", filepath.Base(parent), err)
	}
	fd, err := openDirAt(unix.AT_FDCWD, parent)
	if err != nil {
		return nil, err
	}
	defer closeFD(fd)
	return lockAt(ctx, fd, filepath.Base(path), shared)
}

// fork is appdata.fork: it clones the saved home of the store src into a new store dst and publishes its receipt with it. Source
// readers can run together. replace swaps an existing dst for the clone under dst's exclusive lock: a failure leaves the old as it was.
func fork(ctx context.Context, src, dst string, limit int64, snapshotBundle, session string, replace bool) (ports.CloneReport, error) {
	if src == dst {
		return ports.CloneReport{}, &forkError{kind: kindExists, msg: "the source and target are the same store"}
	}
	var releases []func()
	defer func() {
		for _, r := range slices.Backward(releases) {
			r()
		}
	}()
	for _, store := range []string{min(src, dst), max(src, dst)} {
		release, err := lockStore(ctx, store, store == src)
		if err != nil {
			return ports.CloneReport{}, err
		}
		releases = append(releases, release)
	}
	home := ""
	for _, name := range []string{"home", "home.old"} {
		if isDir(filepath.Join(src, name)) {
			home = filepath.Join(src, name)
			break
		}
	}
	if home == "" {
		return ports.CloneReport{}, &forkError{kind: kindNotFound, msg: "no saved data to copy"}
	}
	var st unix.Stat_t
	if unix.Lstat(dst, &st) == nil && st.Mode&unix.S_IFMT != unix.S_IFDIR {
		return ports.CloneReport{}, &forkError{kind: kindOccupied, msg: "the target already has saved data"}
	}
	occupied := false
	for _, name := range []string{"home", "home.old"} {
		if unix.Lstat(filepath.Join(dst, name), &st) == nil {
			occupied = true
		}
	}
	if occupied && !replace {
		return ports.CloneReport{}, &forkError{kind: kindOccupied, msg: "the target already has saved data"}
	}
	parent, base := filepath.Dir(dst), filepath.Base(dst)
	stage, previous := filepath.Join(parent, "."+base+".fork-new"), filepath.Join(parent, "."+base+".fork-old")
	defer func() {
		if unix.Lstat(stage, &st) == nil {
			_ = removeTree(stage)
		}
	}()
	if unix.Lstat(stage, &st) == nil {
		if err := removeTree(stage); err != nil {
			return ports.CloneReport{}, err
		}
	}
	if err := unix.Mkdir(stage, 0o700); err != nil {
		return ports.CloneReport{}, &forkError{kind: kindCopyFailed, msg: err.Error()}
	}
	report, err := cloneTree(ctx, home, filepath.Join(stage, "home"), limit)
	if err != nil {
		var l *limitError
		if errors.As(err, &l) {
			return ports.CloneReport{}, &forkError{kind: kindTooBig, msg: l.Error(), bytes: l.size, limit: l.limit}
		}
		return ports.CloneReport{}, &forkError{kind: kindCopyFailed, msg: err.Error()}
	}
	report.Method = "copy"
	if report.CloneMode == "reflink" {
		report.Method = "reflink"
	}
	report.Seconds = float64(int64(report.MS)) / 1000
	if err := writeReceipt(src, stage, &report, snapshotBundle, session, filepath.Base(filepath.Dir(src))); err != nil {
		return ports.CloneReport{}, &forkError{kind: kindCopyFailed, msg: err.Error()}
	}
	if err := publish(stage, previous, dst); err != nil {
		return ports.CloneReport{}, &forkError{kind: kindCopyFailed, msg: err.Error()}
	}
	return report, nil
}

func isDir(path string) bool {
	var st unix.Stat_t
	return unix.Stat(path, &st) == nil && st.Mode&unix.S_IFMT == unix.S_IFDIR
}

// publish puts the stage where dst is: an existing dst with anything in it is moved aside first, and back if the swap fails.
func publish(stage, previous, dst string) error {
	entries, err := os.ReadDir(dst)
	if err != nil || len(entries) == 0 {
		if rerr := os.Rename(stage, dst); rerr != nil {
			return fmt.Errorf("publish the clone: %w", rerr)
		}
		return nil
	}
	var st unix.Stat_t
	if unix.Lstat(previous, &st) == nil {
		if err := removeTree(previous); err != nil {
			return err
		}
	}
	if err := os.Rename(dst, previous); err != nil {
		return fmt.Errorf("move the old data aside: %w", err)
	}
	if err := os.Rename(stage, dst); err != nil {
		_ = os.Rename(previous, dst) // the old one stays as it was
		return fmt.Errorf("publish the clone: %w", err)
	}
	_ = removeTree(previous)
	return nil
}

// writeReceipt writes the stage's meta.json: the source's record, the clone's own numbers and where it came from.
func writeReceipt(src, stage string, report *ports.CloneReport, snapshotBundle, session, forkedFrom string) error {
	meta := map[string]json.RawMessage{}
	if fd, err := openDirAt(unix.AT_FDCWD, src); err == nil {
		if raw, rerr := readMeta(fd); rerr == nil {
			var parsed map[string]json.RawMessage
			if json.Unmarshal(raw, &parsed) == nil && parsed != nil {
				meta = parsed
			}
		}
		closeFD(fd)
	}
	delete(meta, "snapshot_bundle")
	delete(meta, "session") // a clone is the saving session's only when it is a snapshot that session saved
	put := func(k string, v any) {
		raw, _ := json.Marshal(v) //nolint:errchkjson // plain values
		meta[k] = raw
	}
	if snapshotBundle != "" {
		put("snapshot_bundle", snapshotBundle)
	}
	if session != "" {
		put("session", session)
	}
	put("clone_mode", report.CloneMode)
	put("files", report.Files)
	put("bytes", report.Bytes)
	put("xattrs", report.Xattrs)
	put("xattrs_skipped", report.XattrsSkipped)
	put("xattrs_dropped", report.XattrsDropped)
	put("ms", report.MS)
	put("method", report.Method)
	put("seconds", report.Seconds)
	put("forked_from", forkedFrom)
	put("forked_at", float64(time.Now().UnixMicro())/1e6)
	raw, err := json.Marshal(meta)
	if err != nil {
		return fmt.Errorf("write the receipt: %w", err)
	}
	return os.WriteFile(filepath.Join(stage, "meta.json"), append(raw, '\n'), 0o600) //nolint:wrapcheck // the file's own error
}
