//go:build linux

package saveddata

import (
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/ports"
)

// A clone is made beside the store it becomes, as .BUNDLE.fork-new, and renamed into place once it is whole. A process that ends in
// the middle leaves that half. To find the halves without opening every device's folder (a box keeps them by the hundred, and on a
// cold disk each is a read of its own), a clone into the saved data writes its store down first: an empty file
// STATE/appdata/.copies/BUNDLE,KEY, made before the half and removed once no half is left, both under the store's lock (also
// appdata.py's fork). The notes lie in the saved data itself, so a note and its half are on one file system, whose journal keeps
// their order: after a power cut there may be a note without its half, never a half without its note.
const (
	copiesDir = ".copies"
	stageEnd  = ".fork-new"
	// lookedFile's time is when every folder was last looked through to its end for halves without a note: ones made before notes
	// were kept, or by an older frostline that was installed again for a while.
	lookedFile = ".looked"
	lookEvery  = 7 * 24 * time.Hour
)

// stageOf is where the clone that becomes the store dst is made.
func stageOf(dst string) string {
	return filepath.Join(filepath.Dir(dst), "."+filepath.Base(dst)+stageEnd)
}

// noteOf is the note of a clone into the store dst, "" for a snapshot (gc finds the halves of those). A bundle id holds no comma.
func noteOf(dst string) string {
	device := filepath.Dir(dst)
	root := filepath.Dir(device)
	if filepath.Base(root) != "appdata" {
		return ""
	}
	return filepath.Join(root, copiesDir, filepath.Base(dst)+","+filepath.Base(device))
}

// noteCopy writes down that a clone into the store dst begins; the caller holds the store's lock. strike removes the note, unless
// the half is still there.
func noteCopy(dst string) (strike func(), err error) {
	note := noteOf(dst)
	if note == "" {
		return func() {}, nil
	}
	err = writeNote(note)
	if errors.Is(err, unix.ENAMETOOLONG) { // no reason to refuse the clone: the look through every folder finds its half
		return func() {}, nil
	}
	if err != nil {
		return nil, err
	}
	return func() { strikeOut(dst) }, nil
}

func strikeOut(dst string) {
	var st unix.Stat_t
	if note := noteOf(dst); note != "" && errors.Is(unix.Lstat(stageOf(dst), &st), unix.ENOENT) {
		_ = unix.Unlink(note)
	}
}

// writeNote makes the empty file path in the notes' folder, and the folder, or gives the file the time of now.
func writeNote(path string) error {
	folder := filepath.Dir(path)
	if err := unix.Mkdir(folder, 0o700); err != nil && !errors.Is(err, unix.EEXIST) {
		return fmt.Errorf("make %s: %w", copiesDir, err)
	}
	dir, err := openDirAt(unix.AT_FDCWD, folder)
	if err != nil {
		return err
	}
	defer closeFD(dir)
	fd, err := unix.Openat(dir, filepath.Base(path), unix.O_WRONLY|unix.O_CREAT|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return fmt.Errorf("write down a copy: %w", err)
	}
	defer closeFD(fd)
	now := unix.Timespec{Nsec: unix.UTIME_NOW}
	if err := unix.UtimesNanoAt(dir, filepath.Base(path), []unix.Timespec{now, now}, unix.AT_SYMLINK_NOFOLLOW); err != nil {
		return fmt.Errorf("write down a copy: %w", err)
	}
	return nil
}

// dropStage removes the half-made clone of the store dst, if there is one, and its note. It waits for the store's lock, so a clone
// that is still being made is never touched: it is whole, and its half gone, when the lock is had.
func dropStage(ctx context.Context, dst string) (bool, error) {
	release, err := lockStore(ctx, dst, false)
	if err != nil {
		return false, err
	}
	defer release()
	defer strikeOut(dst)
	var st unix.Stat_t
	stage := stageOf(dst)
	if unix.Lstat(stage, &st) != nil {
		return false, nil
	}
	return true, removeTree(stage)
}

// DropStages implements ports.SavedData.
func (d Data) DropStages(ctx context.Context) (int, error) {
	notes, err := os.ReadDir(filepath.Join(d.root(), copiesDir))
	if errors.Is(err, fs.ErrNotExist) {
		return 0, nil
	}
	if err != nil {
		return 0, fmt.Errorf("read which copies were being made: %w", err)
	}
	dropped := 0
	var failed []error
	for _, note := range notes {
		bundle, key, _ := strings.Cut(note.Name(), ",")
		store := d.Store(ports.StoreRef{Key: key, Bundle: bundle})
		if store == "" { // lookedFile, or nothing of ours
			continue
		}
		had, err := dropStage(ctx, store)
		if err != nil {
			failed = append(failed, err)
		} else if had {
			dropped++
		}
	}
	return dropped, errors.Join(failed...)
}

// DropLostStages implements ports.SavedData.
func (d Data) DropLostStages(ctx context.Context) (int, error) {
	looked := filepath.Join(d.root(), copiesDir, lookedFile)
	var st unix.Stat_t
	if unix.Lstat(looked, &st) == nil {
		if since := time.Since(time.Unix(st.Mtim.Unix())); since >= 0 && since < lookEvery {
			return 0, nil
		}
	}
	keys, err := os.ReadDir(d.root())
	if errors.Is(err, fs.ErrNotExist) {
		return 0, nil
	}
	if err != nil {
		return 0, fmt.Errorf("read the saved data: %w", err)
	}
	dropped := 0
	var failed []error
	for _, key := range keys {
		if !key.IsDir() || strings.HasPrefix(key.Name(), ".") {
			continue
		}
		began := time.Now()
		n, err := dropIn(ctx, filepath.Join(d.root(), key.Name()))
		dropped += n
		if err != nil {
			failed = append(failed, err)
		}
		if err := rest(ctx, time.Since(began)); err != nil { // not looked through: the next core begins again
			return dropped, errors.Join(append(failed, err)...)
		}
	}
	if len(failed) == 0 {
		if err := writeNote(looked); err != nil {
			failed = append(failed, err)
		}
	}
	return dropped, errors.Join(failed...)
}

// dropIn removes the half-made clones in one device's folder. A folder that cannot be read has none we could remove.
func dropIn(ctx context.Context, folder string) (int, error) {
	entries, err := os.ReadDir(folder)
	if err != nil {
		return 0, nil //nolint:nilerr // see above
	}
	dropped := 0
	var failed []error
	for _, entry := range entries {
		bundle, isStage := strings.CutSuffix(entry.Name(), stageEnd)
		if !isStage || !strings.HasPrefix(bundle, ".") || len(bundle) < 2 {
			continue
		}
		had, err := dropStage(ctx, filepath.Join(folder, bundle[1:]))
		if err != nil {
			failed = append(failed, err)
		} else if had {
			dropped++
		}
	}
	return dropped, errors.Join(failed...)
}

// rest waits as long as the last folder took, so that the look takes at most half of a slow disk from the devices that run.
func rest(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-t.C:
		return ctx.Err() //nolint:wrapcheck // the core's own end
	case <-ctx.Done():
		return ctx.Err() //nolint:wrapcheck // the core's own end
	}
}
