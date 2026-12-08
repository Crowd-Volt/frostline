package lifecycleverbs

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path"
	"path/filepath"
	"sort"
	"strconv"
	"strings"

	"frostline/ports"
)

// keepCopiesDefault is how many older copies of an app (the same bundle id under other names) an `add` keeps for rollback.
const keepCopiesDefault = 2

// keepAll is --keep all: no older copy is removed.
const keepAll = -1

// keepArg is --keep: a number of older copies, or all. A word that is neither is the caller's to fix.
func keepArg(given *string) (int, string) {
	if given == nil {
		return keepCopiesDefault, ""
	}
	if *given == "all" {
		return keepAll, ""
	}
	n, err := strconv.Atoi(*given)
	if err != nil || n < 0 || n > 1000 {
		return 0, "--keep takes a number of older copies to keep (0 to 1000) or all, not " + strconv.Quote(*given)
	}
	return n, ""
}

// retired is what an add did with the older copies of the app it filed: the ones it removed, the newest it kept for rollback,
// and the ones a live session runs, which are kept whatever --keep says.
type retired struct {
	BundleID        string
	Removed, Kept   []string
	Running, Failed []string
}

// into puts the copies in the add's reply, when there were any.
func (r *retired) into(res map[string]any) {
	if len(r.Removed)+len(r.Kept)+len(r.Running)+len(r.Failed) == 0 {
		return
	}
	res["older_copies"] = map[string]any{"bundle_id": r.BundleID, "removed": names(r.Removed), "kept": names(r.Kept),
		"running": names(r.Running), "not_removed": names(r.Failed)}
}

func names(s []string) []string {
	if s == nil {
		return []string{}
	}
	return s
}

// olderCopy is an app of the same registry folder with the new app's bundle id under another name, filed before it.
type olderCopy struct {
	info os.FileInfo
	// still is asked under the install lock, after the folder check: false leaves the app (nil: no further check).
	still           func() bool
	name, path, rel string
}

// retireCopies replaces the older copies of the app just added: an app of the same registry folder (the caller's own apps) with
// the same bundle id under another name, filed before it, is a copy of it, kept for rollback when it is one of the keep newest,
// removed otherwise. "Filed" is the app folder's own time: an add unpacks a new tree (extraction sets no archive times) and renames
// it in, and nothing writes at the top of a registry app after that (the registry is never written in place). A copy a live
// session runs is kept and said so; a launch still copying one holds the install lock (stage_app, shared), so the remove waits
// for it. A copy that is no longer the folder the listing saw (removed, or filed again since) is left alone. A team member filed a new name for each change
// of one app and held 43 copies (8.5 GB); now an add keeps the new one and the last two unless --keep says more. keep is
// keepAll for none removed.
func (h *Add) retireCopies(ctx context.Context, added *ports.AppAdded, keep int) retired {
	out := retired{}
	if added == nil || added.Info == nil || added.Info.BundleID == nil || *added.Info.BundleID == "" || h.Apps == nil {
		return out
	}
	out.BundleID = *added.Info.BundleID
	mine, err := os.Stat(added.Path)
	if err != nil {
		return out
	}
	// Each folder's identity is taken before its bundle id is read: a folder filed again under a name between the two reads is
	// then not the one the lock finds, and is left alone (sameFolder).
	folders := h.folderIdentities(filepath.Dir(added.Path))
	apps, err := h.Apps()
	if err != nil {
		return out
	}
	var olds []olderCopy
	for i := range apps {
		a := apps[i]
		info, listed := folders[a.Path]
		if !listed || a.Path == added.Path || deref0(a.BundleID) != out.BundleID {
			continue
		}
		rel, ok := relOf(h.AppsDir, a.Path)
		if !ok || !info.IsDir() || !info.ModTime().Before(mine.ModTime()) {
			continue // a link is no copy here, and a copy filed after this one (a concurrent add) is not older
		}
		olds = append(olds, olderCopy{info: info, name: a.Name, path: a.Path, rel: rel})
	}
	sort.SliceStable(olds, func(i, j int) bool { return olds[i].info.ModTime().After(olds[j].info.ModTime()) })
	for i := range olds {
		old := &olds[i]
		if ctx.Err() != nil { // the caller is gone: what is left stays until the next add
			break
		}
		if keep == keepAll || i < keep {
			out.Kept = append(out.Kept, old.name)
			continue
		}
		switch h.removeListed(ctx, *old) {
		case removedIt:
			out.Removed = append(out.Removed, old.name)
		case keptRunning:
			out.Running = append(out.Running, old.name)
		case removeFailed:
			out.Failed = append(out.Failed, old.name)
		case goneSince:
		}
	}
	return out
}

// removal is what removeListed did with one app.
type removal int

const (
	removedIt    removal = iota
	keptRunning          // a live session runs it
	goneSince            // gone or filed again since the listing: not this app any more
	removeFailed         // anything else
)

// removeListed takes old out of the registry under the install lock, only when its folder is still the one listed, old.still
// (when set) still holds and no live session runs it.
func (h *Add) removeListed(ctx context.Context, old olderCopy) removal {
	remover := &Remove{Reads: h.Reads, Store: h.Store}
	busy := false
	_, err := h.Store.Remove(&ports.AppRemoval{
		Pick: func() (string, bool) {
			return old.rel, sameFolder(old.path, old.info) && (old.still == nil || old.still())
		},
		Busy: func(isApp func(string) bool) *ports.AppError {
			refusal, loadErr := remover.running(ctx, isApp, path.Base(old.rel))
			if loadErr != nil {
				return &ports.AppError{Class: "device-failed", What: "the session records could not be read"}
			}
			busy = refusal != nil
			return refusal
		},
	})
	switch {
	case err == nil:
		return removedIt
	case busy:
		return keptRunning
	case errors.Is(err, ports.ErrNoApp):
		return goneSince
	default:
		return removeFailed
	}
}

// relOf is the registry entry ("NAME" or "OWNER/NAME") of the app folder at p, false when p is not in the registry folder.
func relOf(appsDir, p string) (string, bool) {
	rel, ok := strings.CutPrefix(p, appsDir+"/")
	return strings.TrimSuffix(rel, ".app"), ok
}

// folderIdentities is the identity (lstat) of every app of the registry folder dir that the registry lists now, by path.
func (h *Add) folderIdentities(dir string) map[string]os.FileInfo {
	apps, err := h.Apps()
	if err != nil {
		return nil
	}
	ids := map[string]os.FileInfo{}
	for i := range apps {
		if filepath.Dir(apps[i].Path) != dir {
			continue
		}
		if info, statErr := os.Lstat(apps[i].Path); statErr == nil && info != nil {
			ids[apps[i].Path] = info
		}
	}
	return ids
}

// sameFolder says, under the install lock, that the folder at appPath is still the one listed: the same file and the same time.
// An add of the same name made since files a new folder there (a rename), whatever its bundle id.
func sameFolder(appPath string, listed os.FileInfo) bool {
	now, err := os.Lstat(appPath)
	if err != nil || now == nil {
		return false
	}
	return os.SameFile(listed, now) && now.ModTime().Equal(listed.ModTime())
}

// copiesLines says what an add did with the app's older copies, with the command that keeps more.
func copiesLines(o map[string]any) []string {
	copies, _ := o["older_copies"].(map[string]any)
	if copies == nil {
		return nil
	}
	removed, _ := copies["removed"].([]string)
	kept, _ := copies["kept"].([]string)
	running, _ := copies["running"].([]string)
	failed, _ := copies["not_removed"].([]string)
	bundle, _ := copies["bundle_id"].(string)
	var lines []string
	if len(removed) > 0 {
		lines = append(lines, fmt.Sprintf("  Replaced %s of %s: removed %s", plural(len(removed), "older copy", "older copies"), bundle, listed(removed)))
	}
	if len(kept) > 0 {
		lines = append(lines, "  Kept for rollback: "+listed(kept))
	}
	if len(running) > 0 {
		lines = append(lines, "  Kept while running: "+listed(running)+"   (frostline app remove NAME once it is down)")
	}
	if len(failed) > 0 {
		lines = append(lines, "  Not removed: "+listed(failed)+"   (frostline app remove NAME)")
	}
	if len(removed) > 0 {
		lines = append(lines, "  To keep more copies next time: frostline app add PATH --name NAME --keep 5   (or --keep all)")
	}
	return lines
}

func plural(n int, one, many string) string {
	if n == 1 {
		return "1 " + one
	}
	return strconv.Itoa(n) + " " + many
}

// listed is names joined, the first six and how many more.
func listed(names []string) string {
	const shown = 6
	if len(names) <= shown {
		return strings.Join(names, ", ")
	}
	return strings.Join(names[:shown], ", ") + fmt.Sprintf(" and %d more", len(names)-shown)
}
