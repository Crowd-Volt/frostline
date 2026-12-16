//go:build linux

package codemode

import (
	"fmt"
	"os"
	"syscall"
	"time"
)

// fileStamp names a file's version: its device, inode, size, and modification and status change times. A write, a chmod or a
// rename onto the path changes it. A file changed in the last second has none, so a write in the same timestamp tick as a read
// cannot hide.
func fileStamp(path string) (string, bool) {
	info, err := os.Stat(path)
	if err != nil {
		return "", false
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok || time.Since(time.Unix(st.Ctim.Unix())) < settledFor || time.Since(time.Unix(st.Mtim.Unix())) < settledFor {
		return "", false
	}
	return fmt.Sprintf("%d:%d:%d:%d.%d:%d.%d", st.Dev, st.Ino, st.Size, st.Mtim.Sec, st.Mtim.Nsec, st.Ctim.Sec, st.Ctim.Nsec), true
}

// settledFor is how long a file must be unchanged before a read of it is reused.
var settledFor = time.Second //nolint:gochecknoglobals // a test shortens it
