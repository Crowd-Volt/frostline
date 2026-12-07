//go:build !unix

package hostfacts

import "io/fs"

// fileID never tells names of one file apart here: every name counts.
func fileID(fs.FileInfo) ([2]uint64, bool) { return [2]uint64{}, false }
