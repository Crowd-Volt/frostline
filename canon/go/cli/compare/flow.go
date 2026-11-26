package compare

import (
	"bytes"
	"errors"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
)

const (
	maxFlowBytes   = 1 << 20
	flowStageBytes = 64 << 20
	flowStageFiles = 10000
	flowStageDepth = 32
)

// readFlow reads the flow file without following links, at most maxFlowBytes of it.
func readFlow(raw, cwd string) (string, []byte, *Error) {
	target, problem := anchor(raw, "--flow", cwd)
	if problem != nil {
		return "", nil, problem
	}
	if ext := filepath.Ext(target); ext != ".yaml" && ext != ".yml" {
		return "", nil, usage("--flow takes a .yaml or .yml file (got %s)", raw)
	}
	if problem := noLinks(target, "--flow"); problem != nil {
		return "", nil, problem
	}
	file, err := os.Open(target) // #nosec G304 -- the caller's own flow, links refused above
	if err != nil {
		return "", nil, usage("--flow cannot be read (%s): %v", raw, reason(err))
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	switch {
	case err != nil || !info.Mode().IsRegular():
		return "", nil, usage("--flow must be a regular file: %s", raw)
	case info.Size() > maxFlowBytes:
		return "", nil, usage("--flow file exceeds %d bytes: %s", maxFlowBytes, raw)
	}
	data, err := io.ReadAll(io.LimitReader(file, maxFlowBytes+1))
	if err != nil || len(data) > maxFlowBytes {
		return "", nil, usage("--flow file exceeds %d bytes: %s", maxFlowBytes, raw)
	}
	return target, data, nil
}

// flowTreeRoot is the directory a flow brings along: the enclosing .maestro directory, or the flow's own directory when it
// runs other flows. Never the filesystem root, the home directory, a parent of it, or a shared temporary directory.
func flowTreeRoot(target string, data []byte, home string) string {
	isHomeOrParent := func(dir string) bool {
		return home != "" && (dir == home || strings.HasPrefix(home, strings.TrimRight(dir, "/")+"/"))
	}
	for dir := filepath.Dir(target); dir != "/" && dir != "."; dir = filepath.Dir(dir) {
		if filepath.Base(dir) == ".maestro" && !isHomeOrParent(dir) {
			return dir
		}
	}
	if bytes.Contains(data, []byte("runFlow")) {
		parent := filepath.Dir(target)
		if !slices.Contains([]string{"/", "/tmp", "/dev/shm"}, parent) && !isHomeOrParent(parent) {
			return parent
		}
	}
	return ""
}

// StageFlow copies the flow (and its tree) into stage once, so the three passes run the same bytes however the files change
// meanwhile. skip names paths that are never copied (the output directory, the builds). It returns the staged flow path.
func StageFlow(raw, stage, cwd, home string, skip []string) (string, *Error) {
	target, data, problem := readFlow(raw, cwd)
	if problem != nil {
		return "", problem
	}
	staged := filepath.Join(stage, "flow", filepath.Base(target))
	if tree := flowTreeRoot(target, data, home); tree != "" {
		if rel, err := filepath.Rel(tree, stage); err == nil && !strings.HasPrefix(rel, "..") {
			return "", usage("refusing to stage compare inputs inside an input tree (TMPDIR is inside %s); set TMPDIR to a private directory outside the inputs", tree)
		}
		if problem := copyTree(tree, filepath.Join(stage, "flow"), skip); problem != nil {
			return "", problem
		}
		rel, _ := filepath.Rel(tree, target)
		staged = filepath.Join(stage, "flow", rel)
	}
	err := os.MkdirAll(filepath.Dir(staged), 0o755) // #nosec G301 -- staged/fixture files are readable by design
	if err != nil {
		return "", &Error{Kind: "infra", Message: "failed to stage flow input in " + stage + ": " + reason(err).Error(), Code: 40}
	}
	err = os.WriteFile(staged, data, 0o644) // #nosec G306 -- staged/fixture files are readable by design
	if err != nil {
		return "", &Error{Kind: "infra", Message: "failed to stage flow input in " + stage + ": " + reason(err).Error(), Code: 40}
	}
	if err := publishModes(filepath.Join(stage, "flow")); err != nil {
		return "", &Error{Kind: "infra", Message: "failed to stage flow input in " + stage + ": " + reason(err).Error(), Code: 40}
	}
	return staged, nil
}

// publishModes sets the staged tree to 0755 folders and 0644 files (0755 where the source was executable) whatever the umask is. The
// stage itself stays 0700; the files inside must be readable because the box's `flow` stages them again and drops owner-only files.
func publishModes(dir string) error {
	return filepath.WalkDir(dir, func(path string, entry fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		mode := os.FileMode(0o644)
		if entry.IsDir() {
			mode = 0o755
		} else if info, infoErr := entry.Info(); infoErr != nil {
			return infoErr
		} else if info.Mode()&0o111 != 0 {
			mode = 0o755
		}
		return os.Chmod(path, mode) // #nosec G302 -- see above: readable by design
	})
}

// copyTree copies the regular files and directories of tree to dest: no link is followed or kept, .git and .app entries are
// left out, and so is a file nobody else can read.
func copyTree(tree, dest string, skip []string) *Error {
	root, err := os.OpenRoot(tree)
	if err != nil {
		return usage("--flow cannot be read (%s): %v", tree, reason(err))
	}
	defer func() { _ = root.Close() }()
	err = os.MkdirAll(dest, 0o755) // #nosec G301 -- staged/fixture files are readable by design
	if err != nil {
		return &Error{Kind: "infra", Message: "failed to stage flow input: " + reason(err).Error(), Code: 40}
	}
	entries, size := 0, int64(0)
	problem := fs.WalkDir(root.FS(), ".", func(rel string, entry fs.DirEntry, err error) error {
		if err != nil || rel == "." {
			return err
		}
		name := entry.Name()
		if name == ".git" || strings.HasSuffix(name, ".app") || slices.Contains(skip, filepath.Join(tree, rel)) {
			if entry.IsDir() {
				return fs.SkipDir
			}
			return nil
		}
		if entry.Type()&fs.ModeSymlink != 0 {
			return nil
		}
		if strings.Count(rel, "/") >= flowStageDepth {
			return usage("--flow tree exceeds depth limit (%d)", flowStageDepth)
		}
		if entries++; entries > flowStageFiles {
			return usage("--flow tree exceeds %d file limit", flowStageFiles)
		}
		out := filepath.Join(dest, rel)
		if entry.IsDir() {
			err := os.MkdirAll(out, 0o755) // #nosec G301 -- staged files are readable by design
			return err
		}
		info, infoErr := entry.Info()
		if infoErr != nil || !info.Mode().IsRegular() || info.Mode()&0o044 == 0 {
			return nil //nolint:nilerr // a file that cannot be read, or that nobody else can, is left out
		}
		if size += info.Size(); size > flowStageBytes {
			return usage("--flow tree exceeds %d MiB limit", flowStageBytes>>20)
		}
		data, readErr := fs.ReadFile(root.FS(), rel)
		if readErr != nil {
			return nil //nolint:nilerr // a file that cannot be read is left out
		}
		mode := os.FileMode(0o644) // readable by the box's own `flow` staging, which drops owner-only files
		if info.Mode()&0o111 != 0 {
			mode = 0o755
		}
		return os.WriteFile(out, data, mode)
	})
	var usageErr *Error
	switch {
	case errors.As(problem, &usageErr):
		return usageErr
	case problem != nil:
		return &Error{Kind: "infra", Message: "failed to stage flow input: " + reason(problem).Error(), Code: 40}
	}
	return nil
}
