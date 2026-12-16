package runverbs

import (
	"errors"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"golang.org/x/sys/unix"

	"frostline/codemode/runjson"
	"frostline/codemode/runpolicy"
	"frostline/session"
)

const (
	// workspaceName is frostline_artifacts.WORKSPACE: the folder of the agent sessions' own outputs under out/.
	workspaceName = ".code"
	// artifactsName is frostline_artifacts.DIRECTORY: the published artifacts' catalog.
	artifactsName = ".artifacts"
	// legacyName holds what sat at a session's name before it was a session's folder; markName marks a folder made for a session.
	legacyName, markName = "_legacy", ".session"
	planMax              = 1 << 20
)

// jsonValue is a decoded JSON value (runjson): nil, bool, json.Number, string, []any or runjson.Object.
type jsonValue = any

// ValueError is Python's ValueError of the verbs: a refused value, its text as the Python broker words it.
type ValueError struct{ Message string }

func (e *ValueError) Error() string { return e.Message }

func valueError(message string) error { return &ValueError{Message: message} }

// pathParts is PurePosixPath(value).parts: the root ("/", or "//" for exactly two leading slashes) first for an absolute path,
// then every part but "" and ".".
func pathParts(value string) []string {
	parts := []string{}
	rest := value
	if strings.HasPrefix(value, "/") {
		root := "/"
		if strings.HasPrefix(value, "//") && !strings.HasPrefix(value, "///") {
			root = "//"
		}
		parts = append(parts, root)
		rest = strings.TrimLeft(value, "/")
	}
	for _, part := range strings.Split(rest, "/") {
		if part != "" && part != "." {
			parts = append(parts, part)
		}
	}
	return parts
}

// pathName is PurePosixPath(value).name: its last part, "" for a root or an empty path.
func pathName(value string) string {
	parts := pathParts(value)
	if len(parts) == 0 || strings.HasPrefix(parts[len(parts)-1], "/") {
		return ""
	}
	return parts[len(parts)-1]
}

// Area is where a run's paths resolve: the caller's artifact area (ArtifactRoot) and the agent session the run acts for, whose
// out/ is its own ("" for a run of no session). The session is the run's own, handed in: `frostline mcp` runs every session's
// scripts in one process, whose environment names none of them.
type Area struct {
	Root    string
	Session string
}

// artifactPath keeps a path an agent names to regular names inside the caller's artifact area, with no link traversal: out/...
// is the run's agent session's own folder (workspace). output: the path must start with out/.
func artifactPath(area Area, value any, output bool) (string, error) {
	root := area.Root
	text, ok := value.(string)
	if !ok || utf8.RuneCountInString(text) > 240 {
		return "", valueError("artifact paths need a relative file name")
	}
	parts := pathParts(text)
	if strings.HasPrefix(text, "/") || len(parts) == 0 || slices.Contains(parts, "..") || strings.HasPrefix(text, "-") || strings.HasPrefix(text, "~") {
		return "", valueError("artifact paths must stay in the caller area")
	}
	if slices.Contains(parts, artifactsName) || slices.Contains(parts, workspaceName) || parts[0] == "out" && len(parts) == 1 {
		return "", valueError("artifact catalog is accessible through artifacts.list and artifacts.read")
	}
	if output && parts[0] != "out" {
		return "", valueError("output paths start with out/")
	}
	// Local output names remain usable as inputs to later script calls of the same agent session. The installed client and
	// HTTP file routes cannot fetch this private workspace.
	dest := filepath.Join(append([]string{root}, parts...)...)
	if parts[0] == "out" {
		mine, err := workspace(area)
		if err != nil {
			return "", err
		}
		dest = filepath.Join(append([]string{mine}, parts[1:]...)...)
	}
	if resolved, err := resolvePath(dest); err != nil || resolved != dest || !relativeTo(dest, root) {
		return "", valueError("artifact paths cannot use symlinks")
	}
	return dest, nil
}

// ArtifactPath is artifact_path(root, value, output=output): see artifactPath. A refused path is a *ValueError.
func ArtifactPath(area Area, value jsonValue, output bool) (string, error) {
	return artifactPath(area, value, output)
}

// relativeTo is PurePath.is_relative_to: path's parts start with base's.
func relativeTo(path, base string) bool {
	p, b := pathParts(path), pathParts(base)
	return len(p) >= len(b) && slices.Equal(p[:len(b)], b)
}

// Workspace is the run's agent session's own out/ (REVIEW-2008 J1): no session reads, overwrites or publishes another's
// outputs. It is made, and claimed for the session, when it is missing.
func Workspace(area Area) (string, error) { return workspace(area) }

func workspace(area Area) (string, error) {
	folder := filepath.Join(area.Root, "out", workspaceName)
	name := area.Session
	if !session.Valid(name) {
		name = "_none"
	}
	mine := filepath.Join(folder, name)
	if !isFile(filepath.Join(mine, markName)) {
		if err := claimArea(folder, mine); err != nil {
			return "", err
		}
	}
	return mine, nil
}

// claimArea makes a session's folder (REVIEW-2008b L6): a folder this code made for it (it holds the mark). Anything else at its
// name (a flat output from before 0.1, out/NAME, or a person's copy) is no session's: it moves to out/.code/_legacy, which no
// session id can name (ids start with a letter or digit), and a person still reads it there. Under a lock, so two runs make one.
func claimArea(area, mine string) error {
	if err := mkdirParents(area, 0o700); err != nil {
		return err
	}
	lock, err := os.OpenFile(filepath.Join(area, ".area.lock"), os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0o666) // #nosec G302 G304 -- open(..., "a") of the area's own lock
	if err != nil {
		return err
	}
	defer lock.Close() //nolint:errcheck // the lock's descriptor; closing it releases the flock
	if flockErr := unix.Flock(int(lock.Fd()), unix.LOCK_EX); flockErr != nil {
		return flockErr
	}
	if isFile(filepath.Join(mine, markName)) {
		return nil
	}
	if _, lstatErr := os.Lstat(mine); lstatErr == nil {
		legacy := filepath.Join(area, legacyName)
		if mkErr := os.Mkdir(legacy, 0o700); mkErr != nil && !errors.Is(mkErr, fs.ErrExist) {
			return mkErr
		}
		if moveErr := os.Rename(mine, filepath.Join(legacy, filepath.Base(mine)+"."+strconv.FormatInt(time.Now().UnixNano(), 10))); moveErr != nil {
			return moveErr
		}
	}
	if mkErr := os.Mkdir(mine, 0o700); mkErr != nil {
		return mkErr
	}
	mark, err := os.OpenFile(filepath.Join(mine, markName), os.O_CREATE|os.O_WRONLY, 0o600) // #nosec G304 -- the session folder's own mark
	if err != nil {
		return err
	}
	return mark.Close()
}

// mkdirParents is Path.mkdir(mode=mode, parents=True, exist_ok=True): the folder with mode, missing parents with 0777 (less the
// umask).
func mkdirParents(path string, mode fs.FileMode) error {
	err := os.Mkdir(path, mode)
	if errors.Is(err, fs.ErrNotExist) {
		if parentErr := mkdirParents(filepath.Dir(path), 0o777); parentErr != nil {
			return parentErr
		}
		err = os.Mkdir(path, mode)
	}
	if err != nil {
		if st, statErr := os.Stat(path); statErr == nil && st.IsDir() {
			return nil
		}
		return err
	}
	return nil
}

func isFile(path string) bool {
	st, err := os.Stat(path)
	if err != nil {
		return false
	}
	return st.Mode().IsRegular()
}

// resolvePath is Path.resolve() (os.path.realpath, not strict): every link on the path followed, a part that does not exist
// kept as it is written; a link loop leaves the rest unresolved.
func resolvePath(path string) (string, error) {
	abs, err := filepath.Abs(path)
	if err != nil {
		return "", err
	}
	resolved, _, err := joinRealPath("", abs, map[string]*string{})
	if err != nil {
		return "", err
	}
	if resolved == "" {
		resolved = "/"
	}
	return filepath.Clean(resolved), nil
}

// joinRealPath is posixpath._joinrealpath (Python 3.12, strict=False).
func joinRealPath(path, rest string, seen map[string]*string) (string, bool, error) {
	if strings.HasPrefix(rest, "/") {
		rest, path = rest[1:], "/"
	}
	for rest != "" {
		var name string
		name, rest, _ = strings.Cut(rest, "/")
		switch name {
		case "", ".":
			continue
		case "..":
			if path == "" {
				path = ".."
				continue
			}
			var base string
			path, base = splitPath(path)
			if base == ".." {
				path = joinPath(joinPath(path, ".."), "..")
			}
			continue
		}
		newpath := joinPath(path, name)
		st, err := os.Lstat(newpath)
		if err != nil || st.Mode()&fs.ModeSymlink == 0 {
			path = newpath
			continue
		}
		if known, ok := seen[newpath]; ok {
			if known != nil {
				path = *known
				continue
			}
			return joinPath(newpath, rest), false, nil // a link loop
		}
		seen[newpath] = nil
		target, err := os.Readlink(newpath)
		if err != nil {
			return "", false, err
		}
		var ok bool
		if path, ok, err = joinRealPath(path, target, seen); err != nil {
			return "", false, err
		}
		if !ok {
			return joinPath(path, rest), false, nil
		}
		resolved := path
		seen[newpath] = &resolved
	}
	return path, true, nil
}

// splitPath is posixpath.split.
func splitPath(p string) (head, tail string) {
	i := strings.LastIndex(p, "/") + 1
	head, tail = p[:i], p[i:]
	if trimmed := strings.TrimRight(head, "/"); trimmed != "" {
		head = trimmed
	}
	return head, tail
}

// joinPath is posixpath.join of two parts.
func joinPath(a, b string) string {
	switch {
	case strings.HasPrefix(b, "/"):
		return b
	case a == "" || strings.HasSuffix(a, "/"):
		return a + b
	}
	return a + "/" + b
}

// CallerPath is caller_path: a path an agent writes the way it would on its own machine (/tmp/motion, motion) names the same
// file in its area: out/motion. Only the last part of an absolute path is kept; the area check in artifactPath still applies.
func CallerPath(kind string, value jsonValue) jsonValue {
	text, ok := value.(string)
	if kind != "PI" && kind != "PO" && kind != "PO-" || !ok || text == "" {
		return value
	}
	if strings.HasPrefix(text, "/") {
		if tail := pathName(text); tail != "" && tail != ".." && tail != "." {
			return "out/" + tail
		}
		return text
	}
	if kind != "PI" && !strings.HasPrefix(text, "out/") && !strings.HasPrefix(text, "-") && !strings.HasPrefix(text, "~") && !strings.HasPrefix(text, ".") {
		return "out/" + text
	}
	return text
}

// ArtifactRoot is where a run's files live: the member's own folder for no authority (nil) or an unpinned administrator, else
// the token's own area. A delegated authority with no valid name and id is refused, never given the member's folder
// (REVIEW-goru-jail finding 1).
func ArtifactRoot(rec runjson.Object, state string) (string, error) {
	if err := runpolicy.RequireIdentity(rec); err != nil {
		return "", err
	}
	if _, named := rec["name"]; rec == nil || !runpolicy.Delegated(rec) && !named {
		return resolvePath(filepath.Join(state, "code-mode-files"))
	}
	area, err := runpolicy.Area(rec)
	if err != nil {
		return "", err
	}
	return resolvePath(area)
}

// ReadPlan reads a staged plan file: a regular file (no link) of at most 1 MiB. A file that is not one is a *ValueError; a
// file that cannot be opened is the open's error.
func ReadPlan(path string) ([]byte, error) {
	source, err := os.OpenFile(path, os.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK, 0) // #nosec G304 -- a plan in the caller's area (artifactPath)
	if err != nil {
		return nil, err
	}
	defer source.Close() //nolint:errcheck // read only
	st, err := source.Stat()
	if err != nil {
		return nil, err
	}
	if !st.Mode().IsRegular() {
		return nil, valueError("expected a regular plan file")
	}
	data, err := io.ReadAll(io.LimitReader(source, planMax+1))
	if err != nil {
		return nil, err
	}
	if len(data) > planMax {
		return nil, valueError("plan exceeds 1 MiB")
	}
	return data, nil
}

// GenericOutputs derives a call's output paths from the checked manifest, never from a device reply: its PO and PO- positionals
// and flags.
func GenericOutputs(route *Route, options runjson.Object, area Area) ([]string, error) {
	flags, _ := options["flags"].(runjson.Object)
	pos, _ := options["pos"].([]any)
	var sources []any
	for i, kind := range route.Pos {
		if i < len(pos) && (kind == "PO" || kind == "PO-") {
			sources = append(sources, pos[i])
		}
	}
	for _, key := range sortedKeys(flags) {
		if kind := route.Flags["--"+key]; kind == "PO" || kind == "PO-" {
			sources = append(sources, flags[key])
		}
	}
	out := make([]string, 0, len(sources))
	for _, value := range sources {
		path, err := artifactPath(area, value, true)
		if err != nil {
			return nil, err
		}
		out = append(out, path)
	}
	return out, nil
}
