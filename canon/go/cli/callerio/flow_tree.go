package callerio

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"

	"frostline/api/wire"
	"frostline/schema"
)

// What one flow may bring along: the files of its folder that others may read.
const (
	maxFlowFile    = 1 << 20
	flowTreeBytes  = 64 << 20
	flowTreeFiles  = 10_000
	flowTreeDepths = 32
)

// StageFlowTree copies a flow and the folder it brings along into a new private folder, as the caller, once: the files a flow
// runs are the bytes read here, however the originals change meanwhile. The folder it brings is the enclosing .maestro folder, or
// the flow's own folder when the flow opens files there (other flows, addMedia's); never the filesystem root, the home folder or a parent of it, or a shared
// temporary folder. A link is not followed or kept, .git and .app entries are left out, and so is a file nobody but its owner can
// read (a secret stays out: they go in --env-file). A named root (--flow-root, which `test flow DIR` passes for each of its flows)
// is the folder brought instead, so a flow runs flows anywhere in its suite as Maestro does (`runFlow: ../common/login.yaml`); it
// must hold the flow, and it obeys the same never-list. It returns the staged folder, the caller's folder it stands for, and the
// file's place in both.
func StageFlowTree(ctx context.Context, target, named, home string) (stage, root, rel string, err error) {
	var tree string
	if named != "" { // checked before the flow is read: a root that does not hold it reads nothing
		if tree, err = namedFlowRoot(target, named, home); err != nil {
			return "", "", "", err
		}
		if target, err = filepath.Abs(target); err != nil {
			return "", "", "", fmt.Errorf("the flow %q: %w", target, err)
		}
	}
	data, err := readFlowFile(ctx, target)
	if err != nil {
		return "", "", "", err
	}
	if named == "" {
		tree = flowTreeRoot(target, data, home)
	}
	if tree != "" {
		if resolved, resolveErr := filepath.EvalSymlinks(tree); resolveErr == nil && isHomeOrParent(resolved, home) {
			return "", "", "", fmt.Errorf("the flow's folder %s is a link to your home folder or to one that holds it", tree)
		}
	}
	root = tree
	if root == "" {
		root = filepath.Dir(target)
	}
	rel, err = filepath.Rel(root, target)
	if err != nil {
		return "", "", "", fmt.Errorf("the flow %q is not in its folder: %w", target, err)
	}
	stage, err = os.MkdirTemp("", "frostline-flow-*")
	if err != nil {
		return "", "", "", fmt.Errorf("stage the flow: %w", err)
	}
	fail := func(cause error) (string, string, string, error) {
		_ = os.RemoveAll(stage)
		return "", "", "", cause
	}
	if tree != "" {
		if inside, relErr := filepath.Rel(tree, stage); relErr == nil && !strings.HasPrefix(inside, "..") {
			return fail(fmt.Errorf("refusing to stage the flow inside its own folder (TMPDIR is inside %s); set TMPDIR to a private folder outside it", tree))
		}
		if err = copyFlowTree(ctx, tree, stage); err != nil {
			return fail(err)
		}
	}
	staged := filepath.Join(stage, rel)
	if err = os.MkdirAll(filepath.Dir(staged), 0o755); err != nil { //nolint:gosec // readable by design: the engine's folder
		return fail(fmt.Errorf("stage the flow: %w", err))
	}
	if err = os.WriteFile(staged, data, 0o644); err != nil { //nolint:gosec // readable by design
		return fail(fmt.Errorf("stage the flow: %w", err))
	}
	return stage, root, rel, nil
}

func readFlowFile(ctx context.Context, target string) ([]byte, error) {
	file, err := OpenFile(ctx, target)
	if err != nil {
		return nil, fmt.Errorf("the flow cannot be read: %w", err)
	}
	defer func() { _ = file.Close() }()
	data, err := io.ReadAll(io.LimitReader(file, maxFlowFile+1))
	if err != nil || len(data) > maxFlowFile {
		return nil, fmt.Errorf("the flow file exceeds %d bytes: %s", maxFlowFile, target)
	}
	return data, nil
}

// sharedTemp are the folders every account writes: a flow never brings one along.
var sharedTemp = []string{"/tmp", "/dev/shm", "/var/tmp"}

// systemFolders are the top-level folders of the system and of every account: a named root is never one of them or the folder
// that holds them, only a project's own folder below them.
var systemFolders = []string{"/bin", "/boot", "/dev", "/etc", "/home", "/lib", "/lib64", "/media", "/mnt", "/opt", "/proc", "/root",
	"/run", "/sbin", "/srv", "/sys", "/usr", "/var", "/Users", "/private", "/Volumes"}

// namedFlowRoot is the folder the caller named for a flow to run other flows from, as an absolute path: an existing folder that
// holds the flow, also once links are resolved (no link leads the flow out of it), and never the filesystem root, the home folder
// or a parent of it, or a shared temporary folder, by its own name or by where it leads.
func namedFlowRoot(target, named, home string) (string, error) {
	root, err := filepath.Abs(named)
	if err != nil {
		return "", fmt.Errorf("--flow-root %s: %w", named, err)
	}
	resolved, err := filepath.EvalSymlinks(root)
	if err != nil {
		return "", fmt.Errorf("--flow-root %s cannot be read: %v", named, err) //nolint:errorlint // not "no such flow": the root is what is missing
	}
	if info, statErr := os.Stat(resolved); statErr != nil || !info.IsDir() {
		return "", fmt.Errorf("--flow-root %s is not a folder", named)
	}
	if home == "" {
		return "", fmt.Errorf("--flow-root needs your home folder to be known (HOME is empty): a flow never brings it along")
	}
	homes := []string{filepath.Clean(home)}
	if resolvedHome, realErr := canonical(home); realErr == nil {
		homes = append(homes, resolvedHome)
	}
	for _, dir := range []string{root, resolved} {
		wide := dir == "/" || slices.Contains(sharedTemp, dir) || slices.Contains(systemFolders, dir)
		for _, h := range homes {
			wide = wide || isHomeOrParent(dir, h)
		}
		if wide {
			return "", fmt.Errorf("--flow-root %s is the filesystem root, your home folder or a folder that holds it, or a shared temporary folder: name the suite's own folder", named)
		}
	}
	file, err := filepath.Abs(target)
	if err != nil {
		return "", fmt.Errorf("the flow %q: %w", target, err)
	}
	if !within(root, file) {
		return "", fmt.Errorf("the flow %s is not inside --flow-root %s", target, named)
	}
	if resolvedFile, realErr := filepath.EvalSymlinks(file); realErr != nil || !within(resolved, resolvedFile) {
		return "", fmt.Errorf("the flow %s leads out of --flow-root %s through a link", target, named)
	}
	return root, nil
}

// within is whether path is dir or inside it (both absolute and clean).
func within(dir, path string) bool {
	rel, err := filepath.Rel(dir, path)
	return err == nil && rel != ".." && !strings.HasPrefix(rel, "../") && !filepath.IsAbs(rel)
}

// isHomeOrParent is the home folder or one that holds it: a flow never brings that along.
func isHomeOrParent(dir, home string) bool {
	return home != "" && (dir == home || strings.HasPrefix(home, strings.TrimRight(dir, "/")+"/"))
}

// flowTreeRoot is the folder a flow brings along, or "" when it brings none.
func flowTreeRoot(target string, data []byte, home string) string {
	for dir := filepath.Dir(target); dir != "/" && dir != "."; dir = filepath.Dir(dir) {
		if filepath.Base(dir) == ".maestro" && !isHomeOrParent(dir, home) {
			return dir
		}
	}
	if opensFiles(data) {
		parent := filepath.Dir(target)
		if parent != "/" && !slices.Contains(sharedTemp, parent) && !isHomeOrParent(parent, home) {
			return parent
		}
	}
	return ""
}

// opensFiles is whether the text of a flow names a command that opens a file beside it: another flow, a script, a saved
// picture, or what addMedia puts on the phone.
func opensFiles(data []byte) bool {
	return bytes.Contains(data, []byte("runFlow")) || bytes.Contains(data, []byte("addMedia")) || bytes.Contains(data, []byte("runScript")) ||
		bytes.Contains(data, []byte("assertScreenshot")) ||
		bytes.Contains(data, []byte("retry")) && bytes.Contains(data, []byte("file"))
}

// copyFlowTree copies the regular files and folders of tree into dest, within the limits.
func copyFlowTree(ctx context.Context, tree, dest string) error {
	root, err := os.OpenRoot(tree)
	if err != nil {
		return fmt.Errorf("the flow's folder cannot be read (%s): %w", tree, err)
	}
	defer func() { _ = root.Close() }()
	entries, size := 0, int64(0)
	walkErr := fs.WalkDir(root.FS(), ".", func(rel string, entry fs.DirEntry, err error) error {
		if err != nil || rel == "." {
			return err
		}
		if ctxErr := ctx.Err(); ctxErr != nil {
			return ctxErr
		}
		name := entry.Name()
		if name == ".git" || strings.HasSuffix(name, ".app") {
			if entry.IsDir() {
				return fs.SkipDir
			}
			return nil
		}
		if entry.Type()&fs.ModeSymlink != 0 {
			return nil
		}
		if strings.Count(rel, "/") >= flowTreeDepths {
			return fmt.Errorf("the flow's folder is deeper than %d levels", flowTreeDepths)
		}
		if entries++; entries > flowTreeFiles {
			return fmt.Errorf("the flow's folder has more than %d files", flowTreeFiles)
		}
		out := filepath.Join(dest, rel)
		info, infoErr := entry.Info()
		if entry.IsDir() {
			if infoErr == nil && info.Mode()&(os.ModeSticky|0o002) != 0 {
				return fs.SkipDir // a folder every account writes (a shared temporary folder) is never brought along
			}
			return os.MkdirAll(out, 0o755) //nolint:gosec // readable by design
		}
		if infoErr != nil || !info.Mode().IsRegular() || info.Mode()&0o044 == 0 {
			return nil //nolint:nilerr // a file that cannot be read, or that nobody else can, is left out
		}
		if size += info.Size(); size > flowTreeBytes {
			return fmt.Errorf("the flow's folder is over %d MiB", flowTreeBytes>>20)
		}
		data, readErr := fs.ReadFile(root.FS(), rel)
		if readErr != nil {
			return nil //nolint:nilerr // a file that cannot be read is left out
		}
		mode := os.FileMode(0o644)
		if info.Mode()&0o111 != 0 {
			mode = 0o755
		}
		return os.WriteFile(out, data, mode) //nolint:gosec // readable by design
	})
	var pathErr *fs.PathError
	if errors.As(walkErr, &pathErr) && errors.Is(walkErr, os.ErrPermission) {
		return fmt.Errorf("the flow's folder cannot be read: %w", walkErr)
	}
	if walkErr != nil {
		return walkErr
	}
	return publishFlowModes(dest)
}

// publishModes sets the staged folder to 0755 folders and 0644 files (0755 where the source ran) whatever the umask is.
func publishFlowModes(dir string) error {
	return filepath.WalkDir(dir, func(path string, entry fs.DirEntry, err error) error {
		if err != nil || path == dir { // the stage's own folder stays private to the caller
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
		return os.Chmod(path, mode) //nolint:gosec // readable by design
	})
}

// failurePictures is how many of them stay.
const failurePictures = 50

// localFailurePicture is where a failed flow's picture goes when the caller named no folder: flow-failure-DAY-TIME.png in the caller's own state
// folder (state is XDG_STATE_HOME, "" for the usual one), which keeps the last ones, or in /tmp. Never in the working folder: that is mostly a
// project, and an agent commits what it finds there.
func localFailurePicture(state, home string, now time.Time) string {
	name := "flow-failure-" + now.Format("20060102-150405") + ".png"
	if state == "" && home != "" {
		state = filepath.Join(home, ".local", "state")
	}
	dir := filepath.Join(state, "frostline", "flow-failures")
	if state == "" || os.MkdirAll(dir, 0o700) != nil || !writableDir(dir) {
		return "/tmp/" + name
	}
	if old, _ := filepath.Glob(filepath.Join(dir, "flow-failure-*.png")); len(old) >= failurePictures { // sorted by name, so by time
		for _, file := range old[:len(old)-failurePictures+1] {
			_ = os.Remove(file)
		}
	}
	return filepath.Join(dir, name)
}

func writableDir(dir string) bool {
	return syscall.Access(dir, 0x2|0x1) == nil // W_OK|X_OK, as the caller's own account
}

var errFlowKind = errors.New("flow takes a .yaml or .yml file (a .json flow runs on your machine)")

// prepareFlowTree stages the flow and the folder it brings along and takes them as the call's one folder input.
func (t *Transfer) prepareFlowTree(ctx context.Context, name, target, suffix, home string, strict bool) (string, error) {
	if ext := strings.ToLower(filepath.Ext(target)); ext != ".yaml" && ext != ".yml" {
		return "", &InputRefusal{Message: errFlowKind.Error()}
	}
	if len(t.Specs) >= wire.MaxFDs {
		return "", errInputLimit
	}
	stage, root, _, err := StageFlowTree(ctx, target, t.flowRootNamed, home)
	if errors.Is(err, os.ErrNotExist) {
		// frostline_errors.flow_read_error's words: check 5 (#942) holds "no such file" and where a flow path lives
		return "", &InputRefusal{Message: "cannot read flow " + filepath.Base(target) + ": no such file (a flow path is a file on the Frostline machine, in your own " +
			"folder when the box is shared; to run a check file on your machine: frostline run FILE, or MCP execute({file: PATH}))"}
	}
	if err != nil {
		return "", &InputRefusal{Message: err.Error()}
	}
	t.cleanups = append(t.cleanups, func() { _ = os.RemoveAll(stage) })
	var file *os.File
	var bundle *Bundle
	if t.bundles {
		bundle, err = PrepareBundle(ctx, stage, home)
	} else {
		file, err = Snapshot(ctx, stage, home, strict)
	}
	if err != nil {
		return "", err
	}
	t.flowRoot = root
	t.called(filepath.Base(target))
	t.Specs = append(t.Specs, wire.FDSpec{Name: wire.SlotName(name), Kind: wire.FDInDir})
	t.Files = append(t.Files, file)
	t.Bundles = append(t.Bundles, bundle)
	return target + suffix, nil
}

// flowDefaults names where a failed flow's picture goes when the caller named no folder for the flow's output: a file of the
// caller's own, which the call fills only if a step fails.
func flowDefaults(args schema.RawArgs, home string) {
	if raw := args["output"]; len(raw) != 0 && string(raw) != "null" {
		return
	}
	if raw := args["dry_run"]; string(bytes.TrimSpace(raw)) == "true" {
		return
	}
	if raw := args["failure_as"]; len(raw) != 0 && string(raw) != "null" {
		return
	}
	args["failure_as"], _ = json.Marshal(localFailurePicture(os.Getenv("XDG_STATE_HOME"), home, time.Now()))
}
