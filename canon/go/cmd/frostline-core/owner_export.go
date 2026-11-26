package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"path/filepath"

	"frostline/adapters/sqlite"
	"frostline/internal/statelayout"
)

// ownersCommand is `frostline-core owners export [--state DIR]`, run by the install.sh of a kit that has this store,
// before it re-activates an older kit that keeps ownership in devices/NAME/owner.json and runs/ID/owner.json. It runs
// as the service user (the owner of the store directory and of every state tree it writes into), with the core stopped
// by the installer's switch lock.
func ownersCommand(args []string) error {
	if len(args) == 0 || args[0] != "export" {
		return errors.New("usage: frostline-core owners export [--state DIR]")
	}
	fs := flag.NewFlagSet("owners export", flag.ContinueOnError)
	state := fs.String("state", readFirstLine("/etc/frostline/state", "/var/lib/frostline"), "FROSTLINE_STATE")
	if err := fs.Parse(args[1:]); err != nil {
		return err
	}
	ctx := context.Background()
	path, err := stateStorePath(filepath.Clean(*state), uint32(os.Getuid())) //nolint:gosec // a uid
	if err != nil {
		return err
	}
	// No store yet (this kit's core never started): the older kit's files are the only owners. Create nothing, touch nothing.
	if _, statErr := os.Lstat(path); errors.Is(statErr, os.ErrNotExist) {
		fmt.Println("owners export: no state store; owner.json files left as they are")
		return nil
	} else if statErr != nil {
		return fmt.Errorf("inspect state store: %w", statErr)
	}
	store, err := sqlite.Open(ctx, path, sqlite.Options{})
	if err != nil {
		return fmt.Errorf("open state store: %w", err)
	}
	n, err := exportOwners(ctx, store, filepath.Clean(*state))
	if cerr := store.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		return err
	}
	fmt.Printf("owners exported to owner.json: %d\n", n)
	return nil
}

// exportOwners writes the store's owners as the owner.json files an older kit reads, then deletes the rows and the
// import marker in the same transaction, so this kit's next start imports whatever the files hold by then. An
// owner.json that has no row is a leftover this kit never read: it is removed, so the older kit does not honour it.
//
// The store owns the files only after its import ran. Without the marker (already exported by an earlier run that was
// interrupted before the kit switch, or never imported) the files on disk are the truth: export nothing, remove nothing.
// REVIEW-1663-r2: a second export used to find zero rows and delete every owner.json.
func exportOwners(ctx context.Context, store *sqlite.Store, state string) (int, error) {
	imported, err := store.LegacyOwnersImported(ctx)
	if err != nil {
		return 0, err
	}
	if !imported {
		fmt.Println("owners export: the store holds no imported owners; owner.json files left as they are")
		return 0, nil
	}
	agent := statelayout.AgentRoot(state)
	base := map[sqlite.OwnerKind]string{sqlite.OwnerDevice: filepath.Join(agent, "devices"), sqlite.OwnerRun: filepath.Join(state, "runs")}
	return store.ReleaseOwners(ctx, func(records []sqlite.OwnerRecord) error {
		has := map[string]bool{}
		for _, r := range records {
			dir := filepath.Join(base[r.Kind], r.Name)
			has[dir] = true
			if err := writeLegacyOwner(dir, r.Owner); err != nil {
				return err
			}
		}
		for _, root := range base {
			entries, err := os.ReadDir(root)
			if errors.Is(err, os.ErrNotExist) {
				continue
			}
			if err != nil {
				return fmt.Errorf("list %s: %w", root, err)
			}
			for _, e := range entries {
				dir := filepath.Join(root, e.Name())
				if has[dir] || !e.IsDir() {
					continue
				}
				if err := os.Remove(filepath.Join(dir, "owner.json")); err != nil && !errors.Is(err, os.ErrNotExist) {
					return fmt.Errorf("remove stale %s/owner.json: %w", dir, err)
				}
			}
		}
		return nil
	})
}

// writeLegacyOwner writes dir/owner.json as an older kit does ({"owner": NAME}, replaced atomically). A device or run
// directory that no longer exists has nothing to hold: it is skipped. A directory that is a link is never followed.
func writeLegacyOwner(dir, owner string) error {
	info, err := os.Lstat(dir)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("inspect %s: %w", dir, err)
	}
	if !info.IsDir() {
		return nil
	}
	body, err := json.Marshal(map[string]string{"owner": owner})
	if err != nil {
		return err
	}
	f, err := os.CreateTemp(dir, ".owner.json.*") // O_EXCL with an unpredictable name: never an existing file or link
	if err != nil {
		return fmt.Errorf("write %s/owner.json: %w", dir, err)
	}
	tmp := f.Name()
	_, werr := f.WriteString(string(body) + "\n")
	cerr := f.Chmod(0o644)
	serr := f.Sync() // durable before the transaction that deletes the rows commits
	if err := errors.Join(werr, cerr, serr, f.Close()); err != nil {
		_ = os.Remove(tmp)
		return fmt.Errorf("write %s: %w", tmp, err)
	}
	if err := os.Rename(tmp, filepath.Join(dir, "owner.json")); err != nil {
		_ = os.Remove(tmp)
		return fmt.Errorf("replace %s/owner.json: %w", dir, err)
	}
	if d, err := os.Open(dir); err == nil { //nolint:gosec // the device or run directory just written
		err = d.Sync()
		if cerr := d.Close(); err == nil {
			err = cerr
		}
		if err != nil {
			return fmt.Errorf("sync %s: %w", dir, err)
		}
	}
	return nil
}
