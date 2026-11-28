package rn

import (
	"os"
	"syscall"
	"unicode/utf8"
)

// ownedByCaller says whether the file belongs to this process's effective user.
func ownedByCaller(info os.FileInfo) bool {
	stat, ok := info.Sys().(*syscall.Stat_t)
	return ok && int(stat.Uid) == os.Geteuid()
}

func isUTF8(data []byte) bool { return utf8.Valid(data) }
