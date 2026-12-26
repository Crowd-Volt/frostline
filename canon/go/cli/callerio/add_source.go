package callerio

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"frostline/domain/lifecycle"
	"frostline/internal/apptree"
	"frostline/schema"
)

// What `frostline app add` asks of its caller's side that no other verb does: an archive file is a source (the box unpacks it),
// a file the tree cannot carry is refused rather than left out, and the build's identity is sent so an unchanged build is
// kept as it is.

type privateRefusalKey struct{}

// withPrivateRefusal makes the tree walks under ctx refuse an owner-only file instead of leaving it out; root names the
// folder in the refusal.
func withPrivateRefusal(ctx context.Context, root string) context.Context {
	return context.WithValue(ctx, privateRefusalKey{}, root)
}

// privateRefusal is the refusal of an owner-only file in a tree under ctx, nil when owner-only files are left out.
func privateRefusal(ctx context.Context, name string) error {
	root, ok := ctx.Value(privateRefusalKey{}).(string)
	if !ok {
		return nil
	}
	return &InputRefusal{Message: fmt.Sprintf("The input contains a special or owner-only file: %s/%s", root, name)}
}

// InputRefusal is a refusal of what the caller handed over, in the caller's words: it is shown as it is, without the name of
// the step that found it.
type InputRefusal struct{ Message string }

func (r *InputRefusal) Error() string { return r.Message }

// linkRefusal is a link that leaves the tree, in an add's own words when this is an add.
func linkRefusal(ctx context.Context, name string, err error) error {
	if root, ok := ctx.Value(privateRefusalKey{}).(string); ok {
		return &InputRefusal{Message: fmt.Sprintf("The bundle link %s/%s must stay inside the app.", root, name)}
	}
	return err
}

// isArchiveFile is a source that is one regular file: an archive for the box to unpack, never a folder.
func isArchiveFile(path string) bool {
	st, err := os.Stat(path)
	if err != nil {
		return false
	}
	return st.Mode().IsRegular()
}

// refuseName is the add's refusal of a name the registry cannot hold, made before the source is looked at.
func refuseName(args schema.RawArgs) error {
	var name string
	if json.Unmarshal(args["name"], &name) == nil && name != "" {
		if problem := lifecycle.AppNameError(name); problem != "" {
			return &InputRefusal{Message: problem}
		}
	}
	return nil
}

// refuseMissing is the add's refusal of a source that is not there, in stock's words.
func refuseMissing(args schema.RawArgs) error {
	var source string
	if json.Unmarshal(args["source"], &source) == nil && source != "" && source != "-" {
		_, err := os.Lstat(source)
		absolute, absErr := filepath.Abs(source)
		if err != nil && absErr == nil && registryPath(absolute) {
			// `frostline app list` prints this path, which the caller cannot read: another account's folder on a team box, a path of
			// the device namespace on a one-person box.
			name := strings.TrimSuffix(filepath.Base(absolute), ".app")
			return &InputRefusal{Message: source + " is in the app registry: an added app needs no add. Launch it by name: `frostline up " + lifecycle.ShellQuote(name) + "` (frostline app list)"}
		}
		if errors.Is(err, os.ErrNotExist) {
			return &InputRefusal{Message: "no file or folder at " + source}
		}
	}
	return nil
}

// namespaceApps is the registry as `frostline app list` names it on a one-person box (the state's path inside its namespace).
const namespaceApps = "/var/lib/frostline/apps/"

// registryPath reports whether path names an app of the registry.
func registryPath(path string) bool {
	return installedAppPath(path) || strings.HasPrefix(path, namespaceApps) && strings.HasSuffix(path, ".app")
}

// signSource sets the hidden source_sig argument of an add from the build's own files (frostline_human.source_sig): a folder
// by its tree, an archive by its size, time and first and last MiB. A build whose identity cannot be told, or an add that
// asks to copy again, sends none.
func signSource(args schema.RawArgs) {
	var force bool
	if raw, ok := args["force"]; ok && json.Unmarshal(raw, &force) == nil && force {
		return
	}
	var source string
	if json.Unmarshal(args["source"], &source) != nil || source == "" || source == "-" {
		return
	}
	if sig := SourceSig(source); sig != "" {
		args["source_sig"], _ = json.Marshal(sig)
	}
}

// SourceSig is frostline_human.source_sig: "" when the build's identity cannot be told.
func SourceSig(src string) string {
	st, err := os.Stat(src)
	if err != nil {
		return ""
	}
	if st.IsDir() {
		if !strings.HasSuffix(src, ".app") {
			entries, readErr := os.ReadDir(src)
			if readErr != nil {
				return ""
			}
			var inner []string
			for _, e := range entries {
				if strings.HasSuffix(e.Name(), ".app") && e.IsDir() {
					inner = append(inner, e.Name())
				}
			}
			if len(inner) != 1 {
				return ""
			}
			src = filepath.Join(src, inner[0])
		}
		rows, rowsErr := apptree.Rows(os.DirFS(src))
		if rowsErr != nil {
			return ""
		}
		return lifecycle.SourceTreeSig(filepath.Base(src), rows)
	}
	if !st.Mode().IsRegular() {
		return ""
	}
	f, err := os.Open(src) //nolint:gosec // the caller's own archive
	if err != nil {
		return ""
	}
	defer func() { _ = f.Close() }()
	h := sha256.New()
	h.Write([]byte(strconv.FormatInt(st.Size(), 10) + " " + strconv.FormatInt(st.ModTime().UnixNano(), 10) + " "))
	first := make([]byte, 1<<20)
	n, _ := io.ReadFull(f, first)
	h.Write(first[:n])
	if st.Size() > 2<<20 {
		last := make([]byte, 1<<20)
		m, _ := f.ReadAt(last, st.Size()-1<<20)
		h.Write(last[:m])
	}
	return "file:" + hex.EncodeToString(h.Sum(nil))[:32]
}
