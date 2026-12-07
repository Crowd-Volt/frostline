//go:build unix

package hostfacts

import (
	"io/fs"
	"syscall"
)

// fileID is the file's device and inode, and whether it has more than one name.
func fileID(info fs.FileInfo) ([2]uint64, bool) {
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok || st.Nlink < 2 {
		return [2]uint64{}, false
	}
	return [2]uint64{uint64(st.Dev), st.Ino}, true //nolint:unconvert,gosec // Dev's type differs by system
}
