//go:build linux

package appstore

import (
	"archive/tar"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strings"

	"frostline/ports"
)

const (
	pushMaxBytes = 64 << 20 // the most `push-file` takes in one call, a file or a whole tar
	pushScratch  = "push-"
)

var (
	bundleIDRE       = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z._-]{0,254}$`) // frostline_core.BUNDLE_ID_RE
	errPushArchive   = errors.New("unsafe or excessive push entry")
	errPushNoInput   = errors.New("no input to push")
	errPushNonRegule = errors.New("push directory contains a nonregular entry")
)

// Pusher puts a caller's files in an app's home: the saved copy under STATE/appdata/KEY/BUNDLE/home and the running session's
// home (frostline_core.cmd_push_file). Private makes a working folder of the core's own, for the unpacked input.
type Pusher struct {
	Private func(pattern string) (string, error)
	State   string
}

// NewPusher is the pusher of the state folder.
func NewPusher(state string, private func(pattern string) (string, error)) Pusher {
	return Pusher{State: state, Private: private}
}

// Store is frostline_core.app_data_store: STATE/appdata/KEY/BUNDLE, or "" when the bundle id cannot name a store.
func (p Pusher) Store(key, bundle string) string {
	if key == "" || key == "." || key == ".." || strings.ContainsAny(key, "/\x00") || !bundleIDRE.MatchString(bundle) || strings.Contains(bundle, "..") {
		return ""
	}
	return filepath.Join(p.State, "appdata", key, bundle)
}

type pushStaged struct {
	state   string
	work    string
	file    string // the one regular file the caller sent, or ""
	tree    string // the unpacked tar, or ""
	folder  string // the name the caller gave the folder the tree is, or ""
	entries []ports.PushEntry
}

// Stage copies the input once into a private folder and, for a tar, unpacks it with the extractor's limits: only regular files
// and folders, no link, device or sparse entry, every path inside the tree, at most 64 MiB, and nothing but zero padding after
// the end (frostline_users.extract_push_archive).
func (p Pusher) Stage(ctx context.Context, in ports.PushInput) (ports.PushStaged, error) {
	if in.Copy == nil {
		return nil, errPushNoInput
	}
	work, err := p.Private(pushScratch)
	if err != nil {
		return nil, fmt.Errorf("make a private folder: %w", err)
	}
	st := &pushStaged{state: p.State, work: work}
	if fillErr := st.fill(ctx, in); fillErr != nil {
		_ = st.Close()
		return nil, fillErr
	}
	return st, nil
}

func (st *pushStaged) fill(ctx context.Context, in ports.PushInput) error {
	input := filepath.Join(st.work, "input")
	out, err := os.OpenFile(input, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscallNoFollow, 0o600) //nolint:gosec // a fixed name in a private folder
	if err != nil {
		return fmt.Errorf("create the private input: %w", err)
	}
	size, copyErr := in.Copy(ctxWriter{ctx, out}, pushMaxBytes)
	if closeErr := out.Close(); copyErr != nil || closeErr != nil {
		return &ports.AppError{Class: "usage", What: "could not take the source: " + strings.TrimSpace(strings.TrimPrefix(fmt.Sprint(copyErr), "refused: ")),
			Next: "frostline help push-file"}
	}
	if !in.Tree {
		st.file = input
		st.entries = []ports.PushEntry{{Name: in.Name}}
		return nil
	}
	if size == 0 {
		return stageFailure()
	}
	tree := filepath.Join(st.work, "tree")
	if mkErr := os.Mkdir(tree, 0o700); mkErr != nil {
		return fmt.Errorf("make the unpack folder: %w", mkErr)
	}
	f, err := os.Open(input) //nolint:gosec // the private copy
	if err != nil {
		return fmt.Errorf("open the private input: %w", err)
	}
	defer func() { _ = f.Close() }()
	roots, err := extractPush(f, size, tree)
	if err != nil {
		return stageFailure()
	}
	st.tree = tree
	if in.Name != "" {
		st.folder = in.Name
		st.entries = []ports.PushEntry{{Name: in.Name, Dir: true}}
		return nil
	}
	for _, name := range roots {
		st.entries = append(st.entries, ports.PushEntry{Name: name})
	}
	listed, err := os.ReadDir(tree)
	if err != nil {
		return fmt.Errorf("list the unpacked input: %w", err)
	}
	var dirs []string
	for _, e := range listed {
		if e.IsDir() {
			dirs = append(dirs, e.Name())
		}
	}
	sort.Strings(dirs)
	for _, name := range dirs {
		st.entries = append(st.entries, ports.PushEntry{Name: name, Dir: true})
	}
	return nil
}

// extractPush is extract_push_archive's reader: the tar's regular files and folders into dst, the names of the files at its
// top answered in the order sent.
func extractPush(f io.ReaderAt, size int64, dst string) ([]string, error) {
	counter := &countingReader{r: io.NewSectionReader(f, 0, size)}
	archive := tar.NewReader(counter)
	paths := newBundlePaths(treeDepth)
	var total, written int64
	var roots []string
	count := 0
	for {
		head, err := archive.Next()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return nil, fmt.Errorf("read the archive: %w", err)
		}
		count++
		total += head.Size
		parts := strings.Split(strings.TrimSuffix(head.Name, "/"), "/")
		dir, reg := head.Typeflag == tar.TypeDir, head.Typeflag == tar.TypeReg
		if head.Typeflag == tar.TypeGNUSparse || head.Typeflag == tar.TypeXGlobalHeader || hasSparseRecord(head.PAXRecords) ||
			head.Size < 0 || count > treeCap || total > size || len(parts) > treeDepth || (!dir && !reg) || (dir && head.Size != 0) {
			return nil, errPushArchive
		}
		if slices.ContainsFunc(parts, func(p string) bool { return p == "" || p == "." || p == ".." }) {
			return nil, errPushArchive
		}
		if _, err = paths.add(strings.Join(parts, "/"), dir, "", false); err != nil {
			return nil, err
		}
		target := filepath.Join(append([]string{dst}, parts...)...)
		if err = os.MkdirAll(filepath.Dir(target), 0o700); err != nil {
			return nil, fmt.Errorf("make folder: %w", err)
		}
		if dir {
			if err = os.Mkdir(target, 0o700); err != nil && !errors.Is(err, os.ErrExist) {
				return nil, fmt.Errorf("make folder: %w", err)
			}
			continue
		}
		n, err := writeEntry(target, archive, head, size-written)
		if err != nil {
			return nil, err
		}
		written += n
		if len(parts) == 1 {
			roots = append(roots, parts[0])
		}
	}
	rest := io.NewSectionReader(f, counter.offsetAfterLast(), size-counter.offsetAfterLast())
	if err := finishArchive(rest, paths, map[string]string{}, dst); err != nil {
		return nil, err
	}
	return roots, nil
}

// Entries are what the input holds, in the order the targets are planned.
func (st *pushStaged) Entries() []ports.PushEntry { return slices.Clone(st.entries) }

// source is the staged file or folder of an entry.
func (st *pushStaged) source(name string) string {
	switch {
	case st.file != "":
		return st.file
	case st.folder != "":
		return st.tree
	}
	return filepath.Join(st.tree, name)
}

// Close removes everything staged.
func (st *pushStaged) Close() error {
	if st.work == "" {
		return nil
	}
	if err := os.RemoveAll(st.work); err != nil {
		return fmt.Errorf("remove the staged input: %w", err)
	}
	return nil
}
