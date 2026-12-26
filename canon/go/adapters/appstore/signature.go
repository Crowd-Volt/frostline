//go:build linux

package appstore

import (
	"encoding/binary"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"

	"frostline/domain/observe"
)

// signatureOverrun is frostline_human.signature_overrun: how many bytes a Mach-O file runs past the end its own code
// signature states, per arm64 or thin slice. Nothing is returned for a file that is fine, unsigned, or no Mach-O. Only
// headers are read.
type overrun struct{ signed, real int64 }

func signatureOverrun(path string) []overrun {
	f, err := os.Open(path) //nolint:gosec // a staged bundle file
	if err != nil {
		return nil
	}
	defer func() { _ = f.Close() }()
	st, err := f.Stat()
	if err != nil {
		return nil
	}
	head := make([]byte, 4096)
	n, _ := io.ReadFull(f, head)
	head = head[:n]
	if len(head) < 32 {
		return nil
	}
	type slice struct{ off, length int64 }
	var slices []slice
	switch magic := binary.BigEndian.Uint32(head[:4]); {
	case magic == 0xcafebabe || magic == 0xcafebabf:
		count, wide := binary.BigEndian.Uint32(head[4:8]), magic == 0xcafebabf
		if count > 16 { // a Java class file shares the magic
			return nil
		}
		for i := range int(count) {
			if wide {
				at := 8 + 32*i
				if at+24 > len(head) {
					return nil
				}
				slices = append(slices, slice{int64(binary.BigEndian.Uint64(head[at+8:])), int64(binary.BigEndian.Uint64(head[at+16:]))}) //nolint:gosec // bounded by the file
			} else {
				at := 8 + 20*i
				if at+16 > len(head) {
					return nil
				}
				slices = append(slices, slice{int64(binary.BigEndian.Uint32(head[at+8:])), int64(binary.BigEndian.Uint32(head[at+12:]))})
			}
		}
	case binary.LittleEndian.Uint32(head[:4]) == 0xfeedfacf:
		slices = append(slices, slice{0, st.Size()})
	}
	var out []overrun
	for _, s := range slices {
		h := make([]byte, 32)
		if _, err := f.ReadAt(h, s.off); err != nil || binary.LittleEndian.Uint32(h[:4]) != 0xfeedfacf {
			continue
		}
		ncmds, sizeofcmds := binary.LittleEndian.Uint32(h[16:]), binary.LittleEndian.Uint32(h[20:])
		if ncmds > 4096 || sizeofcmds > 1<<22 {
			continue
		}
		cmds := make([]byte, sizeofcmds)
		got, _ := f.ReadAt(cmds, s.off+32)
		cmds = cmds[:got]
		o := 0
		for range ncmds {
			if o+8 > len(cmds) {
				break
			}
			cmd, size := binary.LittleEndian.Uint32(cmds[o:]), binary.LittleEndian.Uint32(cmds[o+4:])
			if size < 8 {
				break
			}
			if cmd == 0x1d && o+16 <= len(cmds) { // LC_CODE_SIGNATURE: dataoff, datasize (of the slice)
				off, length := int64(binary.LittleEndian.Uint32(cmds[o+8:])), int64(binary.LittleEndian.Uint32(cmds[o+12:]))
				if off != 0 && length != 0 && s.length > off+length {
					out = append(out, overrun{signed: off + length, real: s.length})
				}
			}
			o += int(size)
		}
	}
	return out
}

const signatureScan = 20000

// checkSignatures is frostline_human.check_signatures: refuse a build with a Mach-O file longer than its code signature
// says, naming the file.
func checkSignatures(app string) error {
	type bad struct {
		rel                string
		extra, signed, end int64
	}
	var found []bad
	n := 0
	_ = filepath.WalkDir(app, func(p string, d fs.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return nil //nolint:nilerr // an unreadable entry is not a signature finding
		}
		if n++; n > signatureScan || d.Type()&fs.ModeSymlink != 0 {
			return nil
		}
		if o := signatureOverrun(p); len(o) > 0 {
			rel, _ := filepath.Rel(app, p)
			found = append(found, bad{rel, o[0].real - o[0].signed, o[0].signed, o[0].real})
		}
		return nil
	})
	if len(found) == 0 {
		return nil
	}
	first, more := found[0], ""
	if len(found) > 1 {
		more = fmt.Sprintf("; %d more files like it", len(found)-1)
	}
	return usage(fmt.Sprintf("%s: %s is %d bytes longer than its code signature says (%d bytes on disk, the signature ends at %d)%s.",
		filepath.Base(app), first.rel, first.extra, first.end, first.signed, more),
		"The file was changed or damaged after it was signed (a copy or archive step that pads or rewrites files); "+
			"the loader refuses it (\"code signature invalid\") and the app exits before its first screen.",
		"Export the build again from Xcode or flb and add that copy (compare sizes: stat -c %s "+observe.ShellQuote(first.rel)+").")
}
