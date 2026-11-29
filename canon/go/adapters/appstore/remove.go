//go:build linux

package appstore

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/ports"
)

// removedPrefix starts the name an app is moved to while it is deleted. It does not end in ".app", so no listing shows it.
const removedPrefix = ".removed-"

// sidecars are the records the registry keeps beside an app, named after its stem (`up` writes the first, add the other two).
func sidecars() []string { return []string{".launch.json", ".source.json", ".added.json"} }

// Remove takes an app out of the registry (frostline_commands.lifecycle.remove). Under the install lock it picks the app,
// asks the caller's two checks, and moves the app, whole, to a name nothing lists, in the folder it was in: that rename is the
// removal, so a reader sees the app or not, and an add of the same name made after it files a new app. The records follow, and
// the folder an owner's last app leaves is taken away. The name it is moved to is the registry folder's own, short, and a dot
// name, which nothing lists. The lock is let go before the moved tree is deleted; the delete never
// follows a link out of the tree, and a link the app itself is only unlinked.
func (s Store) Remove(plan *ports.AppRemoval) (*ports.AppRemoved, error) {
	moved, err := s.takeOut(plan)
	if err != nil {
		return nil, err
	}
	// An app that cannot be deleted from its moved place is gone from the registry all the same; Sweep tries again at the
	// next start.
	_ = os.RemoveAll(moved.old)
	return &ports.AppRemoved{Path: moved.path}, nil
}

type takenOut struct {
	path, old string
}

func (s Store) takeOut(plan *ports.AppRemoval) (takenOut, error) {
	unlock, err := s.lock()
	if err != nil {
		return takenOut{}, err
	}
	defer unlock()
	rel, ok := plan.Pick()
	if !ok {
		return takenOut{}, ports.ErrNoApp
	}
	dest, ok := s.entry(rel)
	if !ok || !isDir(dest) {
		return takenOut{}, ports.ErrNoApp
	}
	if plan.Check != nil {
		if refused := plan.Check(s.installed(dest)); refused != nil {
			return takenOut{}, &ports.AppError{Class: "permission", What: refused.Message, Next: refused.Next}
		}
	}
	if plan.Busy != nil {
		if busy := plan.Busy(sameFolder(dest)); busy != nil {
			return takenOut{}, busy
		}
	}
	var salt [8]byte
	if _, randErr := rand.Read(salt[:]); randErr != nil {
		return takenOut{}, fmt.Errorf("name the removed app: %w", randErr)
	}
	old := filepath.Join(s.apps(), removedPrefix+hex.EncodeToString(salt[:])) // the registry's own folder: same disk, and short
	if renErr := os.Rename(dest, old); renErr != nil {
		return takenOut{}, fmt.Errorf("take the app out of the registry: %w", renErr)
	}
	stem := strings.TrimSuffix(dest, ".app")
	var failed error
	for _, suffix := range sidecars() {
		if rmErr := os.Remove(stem + suffix); rmErr != nil && !errors.Is(rmErr, os.ErrNotExist) {
			failed = errors.Join(failed, fmt.Errorf("remove a record of the app: %w", rmErr))
		}
	}
	if dir := filepath.Dir(dest); dir != s.apps() {
		// an owner's folder with nothing left in it; a folder with anything in it is kept, and so is a link (rmdir never unlinks
		// one; os.Remove would, and the member's other apps behind it would drop out of the registry: REVIEW-1785 B1)
		_ = unix.Rmdir(dir)
	}
	if failed != nil {
		_ = os.RemoveAll(old)
		return takenOut{}, failed
	}
	return takenOut{path: dest, old: old}, nil
}

// sameFolder says whether a path is the folder dest, links resolved on both sides (a path that cannot be resolved is taken as it
// is written).
func sameFolder(dest string) func(string) bool {
	want := resolved(dest)
	return func(other string) bool { return resolved(other) == want }
}

func resolved(p string) string {
	if target, err := filepath.EvalSymlinks(p); err == nil {
		return target
	}
	return filepath.Clean(p)
}

// Locate is the registry entry the folder at the absolute path is, links resolved: an app of the registry's own, one folder or
// two below it (apps/NAME.app, apps/OWNER/NAME.app).
func (s Store) Locate(path string) (string, bool) {
	if !filepath.IsAbs(path) || !strings.HasSuffix(path, ".app") {
		return "", false
	}
	folder, err := filepath.EvalSymlinks(path)
	if err != nil || !isDir(folder) {
		return "", false
	}
	root, err := filepath.EvalSymlinks(s.apps())
	if err != nil {
		return "", false
	}
	rel, err := filepath.Rel(root, folder)
	if err != nil {
		return "", false
	}
	parts := strings.Split(rel, string(filepath.Separator))
	if len(parts) > 2 || slices.Contains(parts, "..") {
		return "", false
	}
	return strings.TrimSuffix(rel, ".app"), true
}

// entry is where the app filed as rel ("NAME" or "OWNER/NAME") lives, false for a name that is no registry entry: empty, a
// dot name, a NUL, or more than one folder.
func (s Store) entry(rel string) (string, bool) {
	parts := strings.Split(rel, "/")
	if len(parts) > 2 {
		return "", false
	}
	for _, p := range parts {
		if p == "" || p == "." || p == ".." || strings.ContainsRune(p, 0) {
			return "", false
		}
	}
	return s.Path(rel), true
}

// sweepRemoved clears what a remove left under removedPrefix in the registry: a core that stopped between the move and the
// delete, or a tree that could not be deleted. A tree keeps the time it had before it was moved, so an old one is a dead
// remove's, never one in flight in the core that sweeps (the sweep runs when the core starts). A link is left alone.
func (s Store) sweepRemoved(age time.Duration) error {
	top, err := os.ReadDir(s.apps())
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("list the app registry: %w", err)
	}
	var failed error
	for _, e := range top {
		if !e.IsDir() || !strings.HasPrefix(e.Name(), removedPrefix) {
			continue
		}
		if info, infoErr := e.Info(); infoErr != nil || time.Since(info.ModTime()) < age {
			continue
		}
		if rmErr := os.RemoveAll(filepath.Join(s.apps(), e.Name())); rmErr != nil {
			failed = errors.Join(failed, fmt.Errorf("remove a stale removed app: %w", rmErr))
		}
	}
	return failed
}
