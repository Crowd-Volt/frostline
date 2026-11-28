package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"frostline/schema"
)

type screenshotReply struct {
	path      string
	output    bytes.Buffer
	published bool
}

func screenshotResult(args schema.RawArgs, cwd, home string) *screenshotReply {
	var path string
	_ = json.Unmarshal(args["path"], &path)
	if path == "-" {
		return nil
	}
	if path == "" {
		const tempDir = "/tmp"
		name := "frostline-" + time.Now().Format("150405") + ".png"
		path = filepath.Join(tempDir, name)
		for _, dir := range []string{cwd, home, tempDir} {
			if syscall.Access(dir, 2) == nil {
				path = filepath.Join(dir, name)
				break
			}
		}
	} else if home != "" && (path == "~" || strings.HasPrefix(path, "~/")) {
		path = filepath.Join(home, strings.TrimPrefix(path, "~"))
	}
	args["path"], _ = json.Marshal(path)
	return &screenshotReply{path: path}
}

func (s *screenshotReply) write(app *frontend, code int, jsonMode bool) {
	if code == 0 {
		path, _ := json.Marshal(s.path)
		if jsonMode {
			_, _ = fmt.Fprintf(app.stdout, `{"ok": true, "cmd": "screenshot", "path": %s, "message": null}`+"\n", path)
		} else {
			_, _ = fmt.Fprintln(app.stdout, "✓ Saved", s.path)
		}
		return
	}
	var failure struct {
		Error   string
		Message string
		Next    string
	}
	raw := bytes.TrimSpace(s.output.Bytes())
	if index := bytes.LastIndexByte(raw, '\n'); index != -1 {
		raw = raw[index+1:]
	}
	if json.Unmarshal(raw, &failure) != nil || failure.Error == "" {
		_, _ = app.stdout.Write(s.output.Bytes())
		return
	}
	if failure.Next == "" {
		failure.Next = "frostline status"
	}
	writeScreenshotFailure(app, jsonMode, failure.Error, failure.Message, failure.Next, code)
}

func writeScreenshotFailure(app *frontend, jsonMode bool, kind, message, next string, code int) {
	if jsonMode {
		writeScreenshotError(app, kind, message, next, code)
	} else {
		_, _ = fmt.Fprintf(app.stderr, "x No screenshot: %s\n  Next:  %s\n", message, next)
	}
}

const screenshotDestinationNext = "frostline screenshot PATH (choose a writable PNG path), or use - for stdout"

// screenshotDestination checks, before anything is captured, that the caller can write the PNG to path. It returns the
// failure class and message, or "" when the path will do.
func screenshotDestination(path string) (kind, message string) {
	const writeAccess, searchAccess = 2, 1
	info, err := os.Stat(path)
	probe, mode := path, uint32(writeAccess)
	switch {
	case err == nil && info.IsDir():
		return "usage", path + " is a directory; provide a file path"
	case err == nil && !info.Mode().IsRegular():
		return "usage", path + " is not a regular file"
	case errors.Is(err, fs.ErrNotExist):
		probe, mode = filepath.Dir(path), writeAccess|searchAccess
		if parent, parentErr := os.Stat(probe); parentErr != nil || !parent.IsDir() {
			return "usage", probe + " is not an existing directory"
		}
	case err != nil:
		return "usage", fmt.Sprintf("invalid screenshot destination %s: %v", path, err)
	}
	if syscall.Access(probe, mode) != nil {
		return "permission", "cannot write screenshot to " + path
	}
	return "", ""
}

func writeScreenshotError(app *frontend, kind, message, next string, code int) {
	kindJSON, _ := json.Marshal(kind)
	messageJSON, _ := json.Marshal(message)
	nextJSON, _ := json.Marshal(next)
	_, _ = fmt.Fprintf(app.stdout, `{"ok": false, "cmd": "screenshot", "path": null, "error": %s, "message": %s, "next": %s, "exit": %d}`+"\n", kindJSON, messageJSON, nextJSON, code)
}
