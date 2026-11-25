package main

import (
	"bytes"
	"encoding/json"
	"fmt"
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
	if jsonMode {
		writeScreenshotError(app, failure.Error, failure.Message, failure.Next, code)
	} else {
		_, _ = fmt.Fprintf(app.stderr, "x No screenshot: %s\n  Next:  %s\n", failure.Message, failure.Next)
	}
}

func writeScreenshotError(app *frontend, kind, message, next string, code int) {
	kindJSON, _ := json.Marshal(kind)
	messageJSON, _ := json.Marshal(message)
	nextJSON, _ := json.Marshal(next)
	_, _ = fmt.Fprintf(app.stdout, `{"ok": false, "cmd": "screenshot", "path": null, "error": %s, "message": %s, "next": %s, "exit": %d}`+"\n", kindJSON, messageJSON, nextJSON, code)
}
