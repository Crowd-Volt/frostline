// Package apptree reads the rows an `add` records of an .app tree (frostline_human._tree_rows), for the caller's side, which
// signs the build it sends, and the box's side, which signs the copy it keeps.
package apptree

import (
	"errors"
	"fmt"
	"io/fs"
	"path"
	"sort"
	"strings"

	"frostline/domain/lifecycle"
)

// Rows is frostline_human._tree_rows: the rows of every entry of an .app tree as `add` copies it (no ._* files, no
// .DS_Store), folder by folder from the top, each folder's entries in name order. It reads fsys, which is the folder itself,
// and returns an error with check_archive_entry's words when the tree is beyond the archive limits.
func Rows(fsys fs.FS) ([]lifecycle.TreeRow, error) {
	var rows []lifecycle.TreeRow
	var total int64
	var visit func(dir string) error
	visit = func(dir string) error {
		entries, err := fs.ReadDir(fsys, dir)
		if err != nil {
			return fmt.Errorf("read %s: %w", dir, err)
		}
		type item struct {
			name  string
			isDir bool
		}
		var items []item
		var dirs []string
		for _, e := range entries {
			name := e.Name()
			if strings.HasPrefix(name, "._") || name == ".DS_Store" {
				continue
			}
			full := path.Join(dir, name)
			isDir := e.IsDir()
			if e.Type()&fs.ModeSymlink != 0 {
				if st, statErr := fs.Stat(fsys, full); statErr == nil {
					isDir = st.IsDir()
				}
			}
			items = append(items, item{name, isDir})
			if e.IsDir() {
				dirs = append(dirs, name)
			}
		}
		sort.Slice(items, func(i, j int) bool { return items[i].name < items[j].name })
		sort.Strings(dirs)
		for _, it := range items {
			full := path.Join(dir, it.name)
			st, lerr := fs.Lstat(fsys, full)
			if lerr != nil {
				return fmt.Errorf("stat %s: %w", full, lerr)
			}
			row := lifecycle.TreeRow{Path: strings.TrimPrefix(full, "./")}
			if st.Mode()&fs.ModeSymlink != 0 {
				target, rerr := fs.ReadLink(fsys, full)
				if rerr != nil {
					return fmt.Errorf("read link %s: %w", full, rerr)
				}
				row.Link = &target
			}
			if !st.IsDir() {
				row.Size, row.MtimeNS = st.Size(), st.ModTime().UnixNano()
			}
			if st.Mode().IsRegular() {
				row.Mode = uint32(st.Mode().Perm()) | specialBits(st.Mode()) //nolint:gosec // permission bits only
				total += st.Size()
			}
			if msg := lifecycle.ArchiveEntryError(row.Path, len(rows)+1, total); msg != "" {
				return errors.New(msg)
			}
			rows = append(rows, row)
		}
		for _, name := range dirs {
			if err := visit(path.Join(dir, name)); err != nil {
				return err
			}
		}
		return nil
	}
	if err := visit("."); err != nil {
		return nil, err
	}
	return rows, nil
}

// specialBits are st_mode's setuid, setgid and sticky bits (the 0o7000 of st_mode & 0o7777).
func specialBits(m fs.FileMode) uint32 {
	var bits uint32
	if m&fs.ModeSetuid != 0 {
		bits |= 0o4000
	}
	if m&fs.ModeSetgid != 0 {
		bits |= 0o2000
	}
	if m&fs.ModeSticky != 0 {
		bits |= 0o1000
	}
	return bits
}
