//go:build linux

package appstore

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"

	"golang.org/x/sys/unix"

	"frostline/adapters/sqlite"
	"frostline/ports"
)

// What a kit from before the app records (alpha-4.38.x and older) kept beside each app: NAME.added.json ({"by": ACCOUNT}, for a shared
// app), NAME.source.json (the build it was copied from) and NAME.launch.json (the stored launch recipe). The core imports them into
// its store when it starts, and removes them (every file it finds is an older kit's: the rows are the truth, and a file is only
// there again after a rollback, whose installer wrote the rows back out first: install.sh's APPS_TO_FILES_PY). Delete this file,
// its tests and APPS_TO_FILES_PY with the last kit that writes the files.

// legacySuffixes are the sidecars' endings, after the app's stem.
const (
	legacyAdded  = ".added.json"
	legacySource = ".source.json"
	legacyLaunch = ".launch.json"
)

func legacySuffixes() []string { return []string{legacyAdded, legacySource, legacyLaunch} }

// ImportLegacy moves the sidecar files of an older kit into the records, once per file: for each app the records take what a file
// set, and the file goes. A sidecar whose app is gone is removed. A file that is not a plain private file of this account, or not
// the JSON it should be, is removed without being read further: it was never written by a kit. It returns how many apps' records
// were taken.
func (s Store) ImportLegacy(ctx context.Context) (int, error) {
	if !isDir(s.apps()) {
		return 0, nil
	}
	unlock, err := s.lock()
	if err != nil {
		return 0, err
	}
	defer unlock()
	done, err := s.Book.LegacyAppsImported(ctx)
	if err != nil {
		return 0, fmt.Errorf("read the import mark: %w", err)
	}
	if done { // a file found after the import is never read: a device that can write here could have planted it
		return 0, nil
	}
	found, err := s.legacyFiles()
	if err != nil {
		return 0, err
	}
	byEntry := map[string]*ports.AppRecord{}
	var files []string
	for _, f := range found {
		files = append(files, f.path)
		if !f.app || f.doc == nil {
			continue
		}
		rec := byEntry[f.entry]
		if rec == nil {
			rec = &ports.AppRecord{Entry: f.entry}
			byEntry[f.entry] = rec
		}
		switch f.suffix {
		case legacyAdded:
			rec.AddedBy = f.by
		case legacySource:
			rec.Source = f.doc
		case legacyLaunch:
			rec.Launch = f.doc
		}
	}
	records := make([]ports.AppRecord, 0, len(byEntry))
	for _, rec := range byEntry {
		records = append(records, *rec)
	}
	if err = s.Book.ImportApps(ctx, records); err != nil {
		return 0, fmt.Errorf("import the app records: %w", err)
	}
	for _, path := range files {
		if err = os.Remove(path); err != nil && !errors.Is(err, os.ErrNotExist) {
			return 0, fmt.Errorf("remove an imported app record: %w", err)
		}
	}
	return len(records), nil
}

// legacyFile is one sidecar found beside the apps. doc is nil for a file that cannot be taken; app is false when the app it names
// is not in the registry.
type legacyFile struct {
	by     *string
	path   string
	entry  string
	suffix string
	doc    []byte
	app    bool
}

func (s Store) legacyFiles() ([]legacyFile, error) {
	var out []legacyFile
	scan := func(dir, owner string) error {
		entries, err := os.ReadDir(dir)
		if err != nil {
			return fmt.Errorf("list the app registry: %w", err)
		}
		for _, e := range entries {
			for _, suffix := range legacySuffixes() {
				stem, ok := strings.CutSuffix(e.Name(), suffix)
				if !ok || stem == "" || strings.HasPrefix(stem, ".") {
					continue
				}
				entry := stem
				if owner != "" {
					entry = owner + "/" + stem
				}
				f := legacyFile{path: filepath.Join(dir, e.Name()), entry: entry, suffix: suffix, app: isDir(filepath.Join(dir, stem+".app"))}
				if f.app && sqlite.ValidAppEntry(entry) == nil {
					f.doc, f.by = readLegacyRecord(f.path, suffix)
				}
				out = append(out, f)
			}
		}
		return nil
	}
	if err := scan(s.apps(), ""); err != nil {
		return nil, err
	}
	top, err := os.ReadDir(s.apps())
	if err != nil {
		return nil, fmt.Errorf("list the app registry: %w", err)
	}
	for _, e := range top {
		if e.IsDir() && !strings.HasPrefix(e.Name(), ".") && !strings.HasSuffix(e.Name(), ".app") {
			if serr := scan(filepath.Join(s.apps(), e.Name()), e.Name()); serr != nil {
				return nil, serr
			}
		}
	}
	return out, nil
}

// readLegacyRecord reads one sidecar the way the registry's own files are read: a plain file of this account, never through a link,
// bounded, one JSON object. For an added record it also returns the account (nil when the record names none, or one that is no
// account name). A file that is none of those gives (nil, nil).
func readLegacyRecord(path, suffix string) ([]byte, *string) {
	fd, err := unix.Open(path, unix.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0)
	if err != nil {
		return nil, nil
	}
	f := os.NewFile(uintptr(fd), path)
	defer func() { _ = f.Close() }()
	var st unix.Stat_t
	if unix.Fstat(fd, &st) != nil || st.Mode&unix.S_IFMT != unix.S_IFREG || st.Nlink != 1 || int(st.Uid) != os.Geteuid() || st.Size > sqlite.MaxAppDoc { //nolint:gosec // a uid
		return nil, nil
	}
	raw, err := io.ReadAll(io.LimitReader(f, sqlite.MaxAppDoc+1))
	if err != nil || len(raw) > sqlite.MaxAppDoc {
		return nil, nil
	}
	var object map[string]json.RawMessage
	if json.Unmarshal(raw, &object) != nil || object == nil {
		return nil, nil
	}
	if suffix != legacyAdded {
		return bytes.TrimSpace(raw), nil
	}
	var by *string
	if json.Unmarshal(object["by"], &by) != nil {
		by = nil
	}
	if by != nil && !sqlite.ValidAccount(*by) { // an account name, as the owner rows hold them
		by = nil
	}
	return bytes.TrimSpace(raw), by
}

// logImport reports what the import of an older kit's records did.
func logImport(n int, err error) {
	if err != nil {
		slog.Error("the older kit's app records were not imported (apps keep their adders unknown until they are)", "err", err)
	} else if n > 0 {
		slog.Info("app records imported from the older kit's files", "apps", n)
	}
}
