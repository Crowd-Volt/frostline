package callerio

import (
	"archive/tar"
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

const tarBlock = 512

var errTarFraming = errors.New("invalid artifact tar framing")

// Check the physical records before archive/tar consumes extended headers.
// A successful Next loop alone does not establish a clean end of archive.
func checkTarFraming(ctx context.Context, source *os.File, size int64) error {
	var block, zero [tarBlock]byte
	var extensionBytes int64
	extensions, members := 0, 0
	var offset int64
	for offset+tarBlock <= size {
		if err := ctx.Err(); err != nil {
			return err
		}
		if _, err := source.ReadAt(block[:], offset); err != nil {
			return err
		}
		offset += tarBlock
		if block == zero {
			if extensions != 0 || size-offset < tarBlock {
				return errTarFraming
			}
			return checkTarPadding(ctx, source, offset, size)
		}
		length, err := strconv.ParseInt(strings.Trim(string(block[124:136]), " \x00"), 8, 64)
		if err != nil || length < 0 || length > size-offset {
			return errTarFraming
		}
		kind := block[156]
		switch kind {
		case tar.TypeGNUSparse, tar.TypeXGlobalHeader:
			return errTarFraming
		case tar.TypeXHeader, tar.TypeGNULongName, tar.TypeGNULongLink:
			extensions++
			extensionBytes += length
			if length > 64<<10 || extensions > 4 || extensionBytes > 16<<20 {
				return errTarFraming
			}
			if kind == tar.TypeXHeader {
				payload := make([]byte, length)
				if _, err := source.ReadAt(payload, offset); err != nil {
					return err
				}
				if !plainPAX(payload) {
					return errTarFraming
				}
			}
		default:
			extensions = 0
			members++
			if members > MaxTreeEntries {
				return errTarFraming
			}
		}
		offset += (length + tarBlock - 1) / tarBlock * tarBlock
	}
	return errTarFraming
}

// Check record boundaries directly because archive/tar interprets sparse and
// size records before it returns the logical header.
func plainPAX(payload []byte) bool {
	for len(payload) != 0 {
		space := bytes.IndexByte(payload, ' ')
		if space < 1 {
			return false
		}
		length, err := strconv.Atoi(string(payload[:space]))
		if err != nil || length <= space+2 || length > len(payload) || payload[length-1] != '\n' {
			return false
		}
		key, _, ok := bytes.Cut(payload[space+1:length-1], []byte("="))
		if !ok || bytes.HasPrefix(key, []byte("GNU.sparse.")) || string(key) == "SCHILY.realsize" || string(key) == "size" {
			return false
		}
		payload = payload[length:]
	}
	return true
}

func checkTarPadding(ctx context.Context, source *os.File, offset, size int64) error {
	var buffer, zero [32 << 10]byte
	for offset < size {
		if err := ctx.Err(); err != nil {
			return err
		}
		n := min(int64(len(buffer)), size-offset)
		if _, err := source.ReadAt(buffer[:n], offset); err != nil {
			return err
		}
		if !bytes.Equal(buffer[:n], zero[:n]) {
			return errTarFraming
		}
		offset += n
	}
	return nil
}

type archiveEntry struct {
	header *tar.Header
	name   string
	offset int64
}

func planArchive(ctx context.Context, source *os.File, size, limit int64, allowLinks bool) ([]archiveEntry, map[string]*tar.Header, error) {
	stream := io.NewSectionReader(source, 0, size)
	reader := tar.NewReader(stream)
	paths := make(map[string]*tar.Header)
	prefixes := make(map[string]string)
	var entries []archiveEntry
	var total int64
	for {
		if err := ctx.Err(); err != nil {
			return nil, nil, err
		}
		header, err := reader.Next()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return nil, nil, fmt.Errorf("read artifact header: %w", err)
		}
		name := strings.TrimSuffix(header.Name, "/")
		if pathErr := checkRelative(name); pathErr != nil {
			return nil, nil, pathErr
		}
		switch header.Typeflag {
		case tar.TypeReg:
		case tar.TypeDir:
			if header.Size != 0 {
				return nil, nil, errTarFraming
			}
		case tar.TypeSymlink:
			if !allowLinks || header.Size != 0 {
				return nil, nil, errTarFraming
			}
			if linkErr := checkLink(name, header.Linkname); linkErr != nil {
				return nil, nil, linkErr
			}
			if !validArchiveName(header.Linkname) {
				return nil, nil, errArtifactPath
			}
		default:
			return nil, nil, errTarFraming
		}
		if header.Size < 0 || header.Size > limit-total {
			return nil, nil, errArtifactSize
		}
		total += header.Size
		if paths[name] != nil {
			return nil, nil, fmt.Errorf("%w: duplicate or excessive tar entries", errArtifactPath)
		}
		for prefix := name; prefix != "."; prefix = filepath.Dir(prefix) {
			folded := strings.ToLower(prefix)
			if previous, ok := prefixes[folded]; ok {
				if prefix != previous {
					return nil, nil, fmt.Errorf("%w: colliding paths %q and %q", errArtifactPath, prefix, previous)
				}
				break
			}
			prefixes[folded] = prefix
			if len(prefixes) > MaxTreeEntries {
				return nil, nil, errArtifactPath
			}
		}
		offset, err := stream.Seek(0, io.SeekCurrent)
		if err != nil {
			return nil, nil, err
		}
		paths[name] = header
		entries = append(entries, archiveEntry{header: header, name: name, offset: offset})
	}
	for _, entry := range entries {
		for parent := filepath.Dir(entry.name); parent != "."; parent = filepath.Dir(parent) {
			if header := paths[parent]; header != nil && header.Typeflag != tar.TypeDir {
				return nil, nil, fmt.Errorf("%w: %q is not a directory", errArtifactPath, parent)
			}
		}
	}
	return entries, paths, nil
}

func validArchiveName(name string) bool {
	return len(name) <= 4096 && !strings.ContainsFunc(name, func(c rune) bool {
		return c < 32 || c == 127 || c == '\\'
	})
}

func validateArchiveLink(root *os.Root, paths map[string]*tar.Header, entry archiveEntry) error {
	var resolved []string
	parent := filepath.Dir(entry.name)
	if parent != "." {
		resolved = strings.Split(parent, "/")
	}
	pending := strings.Split(entry.header.Linkname, "/")
	hops := 0
	for len(pending) != 0 {
		part := pending[0]
		pending = pending[1:]
		switch part {
		case "", ".":
			continue
		case "..":
			if len(resolved) == 0 {
				return fmt.Errorf("%w: %q escapes the directory", errArtifactPath, entry.name)
			}
			resolved = resolved[:len(resolved)-1]
			continue
		}
		name := strings.Join(append(resolved, part), "/")
		header := paths[name]
		if header != nil && header.Typeflag == tar.TypeSymlink {
			hops++
			if hops > 40 {
				return fmt.Errorf("%w: too many links resolving %q", errArtifactPath, entry.name)
			}
			pending = append(strings.Split(header.Linkname, "/"), pending...)
			continue
		}
		if header == nil {
			info, err := root.Lstat(name)
			if (err != nil && !errors.Is(err, os.ErrNotExist)) || (err == nil && info.Mode()&os.ModeSymlink != 0) {
				return fmt.Errorf("%w: unsafe existing target %q", errArtifactPath, name)
			}
		}
		resolved = append(resolved, part)
	}
	return nil
}
