package callerio

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"strings"
)

// A Bundle is a directory prepared for a remote call: the manifest the box assembles the tree from, and the files it
// names. The tree is the one Snapshot sends a local call in strict mode (home and / refused, mode-0600 files skipped),
// with every file normalised to 0644 or 0755 and every directory to 0755, so a local call and a remote one send the
// same tree (design W2-serve §2, REVIEW-1552-r1 L3). Nothing is copied: a file is read once to name it and again, only
// if the box lacks it, to send it.
type Bundle struct {
	root *os.Root
	// Manifest is the strict JSON the core's `_blob need` and `_blob assemble` read.
	Manifest []byte
	// Files are the manifest's file entries that carry bytes, in entry order. An empty file has no blob.
	Files []BundleFile
}

// BundleFile is one file entry of a manifest.
type BundleFile struct {
	Path string
	// Entry is the file's index in the manifest's entries, which is how the box's `need` names a missing file.
	Entry  int
	SHA256 [sha256.Size]byte
	Size   int64
}

// ErrEmptyBundle is returned for a directory with nothing to send.
var ErrEmptyBundle = errors.New("the directory has nothing to send")

type manifestJSON struct {
	Entries []manifestEntryJSON `json:"entries"`
	V       int                 `json:"v"`
}

type manifestEntryJSON struct {
	Mode   *int64 `json:"mode,omitempty"`
	Size   *int64 `json:"size,omitempty"`
	Path   string `json:"path"`
	Link   string `json:"link,omitempty"`
	SHA256 string `json:"sha256,omitempty"`
	Dir    bool   `json:"dir,omitempty"`
}

// PrepareBundle walks path and builds its manifest. Entries are in fs.WalkDir order, with the entry, depth and size
// limits Snapshot applies.
func PrepareBundle(ctx context.Context, path, home string) (*Bundle, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	path, err := canonical(path)
	if err != nil {
		return nil, err
	}
	if treeErr := checkTree(path, home); treeErr != nil {
		return nil, treeErr
	}
	root, err := openOutputRoot(path, false)
	if err != nil {
		return nil, fmt.Errorf("open input tree: %w", err)
	}
	b := &Bundle{root: root}
	manifest := manifestJSON{V: 1, Entries: []manifestEntryJSON{}}
	remaining := int64(maxTreeBytes)
	count := 0
	readers := readersFrom(ctx)
	walkErr := fs.WalkDir(root.FS(), ".", func(name string, entry fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		if cerr := ctx.Err(); cerr != nil {
			return cerr
		}
		if name == "." {
			return nil
		}
		count++
		if count > maxTreeEntries || strings.Count(name, "/")+1 > maxTreeDepth {
			return errInputLimit
		}
		if readers != nil && !readers.opens(name, entry.IsDir()) {
			count--
			if entry.IsDir() {
				return fs.SkipDir
			}
			return nil // a capture folder goes by what its readers open
		}
		switch {
		case entry.Type()&os.ModeSymlink != 0:
			target, lerr := root.Readlink(name)
			if lerr != nil {
				return lerr
			}
			if linkErr := checkLink(name, target); linkErr != nil {
				return linkRefusal(ctx, name, linkErr)
			}
			if _, statErr := root.Stat(name); statErr != nil && !errors.Is(statErr, os.ErrNotExist) {
				return fmt.Errorf("verify input link %q: %w", name, statErr)
			}
			manifest.Entries = append(manifest.Entries, manifestEntryJSON{Path: name, Link: target})
		case entry.IsDir():
			manifest.Entries = append(manifest.Entries, manifestEntryJSON{Path: name, Dir: true})
		case entry.Type().IsRegular():
			file, herr := b.hashFile(ctx, name, &remaining)
			if herr != nil {
				return herr
			}
			if file == nil {
				count-- // a skipped private file is not an entry
				return nil
			}
			mode := int64(0o644)
			if file.exec {
				mode = 0o755
			}
			size := file.Size
			file.Entry = len(manifest.Entries)
			manifest.Entries = append(manifest.Entries, manifestEntryJSON{Path: name, Mode: &mode, Size: &size, SHA256: hex.EncodeToString(file.SHA256[:])})
			if size > 0 {
				b.Files = append(b.Files, file.BundleFile)
			}
		default:
			return fmt.Errorf("%w: %q", errInputType, name)
		}
		return nil
	})
	if walkErr != nil {
		b.Close()
		return nil, fmt.Errorf("read input tree: %w", walkErr)
	}
	if len(manifest.Entries) == 0 {
		b.Close()
		if readers != nil && readers.none != nil {
			return nil, readers.none(path)
		}
		return nil, ErrEmptyBundle
	}
	if b.Manifest, err = json.Marshal(manifest); err != nil {
		b.Close()
		return nil, fmt.Errorf("encode manifest: %w", err)
	}
	return b, nil
}

type hashedFile struct {
	BundleFile
	exec bool
}

// hashFile names one file: its size and sha256, read through the pinned root without following a link. A file of mode
// 0600 is skipped, as Snapshot skips it in strict mode (nil result).
func (b *Bundle) hashFile(ctx context.Context, name string, remaining *int64) (*hashedFile, error) {
	file, err := openRegular(ctx, name, b.root.OpenFile)
	if err != nil {
		return nil, err
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil {
		return nil, err
	}
	if info.Mode().Perm() == 0o600 && readersFrom(ctx) == nil {
		if refusal := privateRefusal(ctx, name); refusal != nil {
			return nil, refusal
		}
		return nil, nil //nolint:nilnil // a skipped file is not an error and has no entry
	}
	if info.Size() > *remaining {
		return nil, errInputLimit
	}
	h := sha256.New()
	n, err := io.Copy(h, contextReader{ctx: ctx, reader: io.LimitReader(file, info.Size())})
	if err != nil {
		return nil, fmt.Errorf("hash %q: %w", name, err)
	}
	if n != info.Size() {
		return nil, fmt.Errorf("%q changed while it was read", name)
	}
	*remaining -= n
	out := &hashedFile{BundleFile: BundleFile{Path: name, Size: n}, exec: info.Mode().Perm()&0o111 != 0}
	h.Sum(out.SHA256[:0])
	return out, nil
}

// Open reopens a file the manifest names, without following a link, and checks it still has the size the manifest
// recorded. A file whose bytes changed since it was hashed is caught by the box's digest check when it is sent.
func (b *Bundle) Open(ctx context.Context, f BundleFile) (*os.File, error) {
	file, err := openRegular(ctx, f.Path, b.root.OpenFile)
	if err != nil {
		return nil, err
	}
	info, err := file.Stat()
	if err != nil || info.Size() != f.Size {
		_ = file.Close()
		return nil, fmt.Errorf("%q changed while it was prepared", f.Path)
	}
	return file, nil
}

// Close releases the tree.
func (b *Bundle) Close() {
	if b.root != nil {
		_ = b.root.Close()
	}
}
