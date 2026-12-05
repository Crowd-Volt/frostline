// Package webgl notices that a running app asked for WebGL in a launch that has it off. The WebKit bridge logs one line in
// the app's stderr when WebKit's WebGL context creation finds no Metal device (runtime/linux-webkit-bridge/webkit_bridge.m);
// the first `look` or `down` to read it files the app, whose every later `up` takes WebGL, and tells the agent once. An
// app a caller's `up --variant nowebgl` set off is left off. The line is the app's to write: a forged one does no more than
// a getContext('webgl') call, which any app can make.
package webgl

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"slices"
	"strings"
	"sync"

	"frostline/domain/model"
	"frostline/ports"
)

const (
	// Mark is the bridge's line for a refused WebGL request.
	Mark = "frostline-webgl-wanted"
	// LookNote is what the one look that tells the agent says.
	LookNote = "this app asked for WebGL, which this launch has off. Run `frostline relaunch`: it restarts the device with WebGL " +
		"on, and every later `up` of the app starts with it (`--variant nowebgl` keeps it off)."
	// DownNote is what `down` says when no look had told the agent.
	DownNote = "this app asked for WebGL, which this launch had off: from its next `up` it starts with WebGL on " +
		"(`--variant nowebgl` keeps it off)."

	chunk    = 256 << 10
	perCall  = 8 << 20 // a longer log is read on by the next call
	remember = 256     // sessions kept; a box runs far fewer at once
)

// Logs is the part of ports.LogHost a watch reads: a device's stored session record and the logs beside it.
type Logs interface {
	Session(ctx context.Context, device string) ([]byte, error)
	Open(ctx context.Context, dir model.GuestPath, name string) (ports.LogFile, error)
}

// Apps files the apps that asked: the box keeps one row per bundle id, which `up` reads. takes is false for an app set
// off, which has nothing to tell.
type Apps interface {
	AskedForWebGL(ctx context.Context, bundleID string) (takes bool, err error)
}

// Watch remembers how far each session's app log has been read. Its zero value with Logs and Apps set is ready.
type Watch struct {
	Logs     Logs
	Apps     Apps
	sessions map[string]*session
	mu       sync.Mutex
}

type session struct {
	log          logIdentity // the log the offset belongs to
	offset       int64
	mu           sync.Mutex
	asked, filed bool
}

// logIdentity names one app log: the app run it is in, and the file's device and inode (a relaunch starts another).
type logIdentity struct {
	dir           model.GuestPath
	device, inode uint64
}

// Check reads what the app of the device's session (a device name, "" for the solo session) logged since the last call. id,
// when given, is the session meant: another one on the device is not read. It is true for the one call of a session that
// files its app, whose answer tells the agent. What cannot be read or filed says nothing; the next call tries again.
func (w *Watch) Check(ctx context.Context, device, id string) bool {
	if w == nil || w.Logs == nil || w.Apps == nil {
		return false
	}
	if device == "" {
		device = "solo"
	}
	raw, err := w.Logs.Session(ctx, device)
	if err != nil {
		return false
	}
	var doc struct {
		AppRun model.GuestPath `json:"app_run"`
		App    struct {
			BundleID string `json:"bundle_id"`
		} `json:"app"`
		ID      string          `json:"id"`
		Variant string          `json:"variant"`
		XCT     json.RawMessage `json:"xct"`
	}
	if json.Unmarshal(raw, &doc) != nil || doc.ID == "" || (id != "" && doc.ID != id) || doc.AppRun.IsZero() || doc.App.BundleID == "" {
		return false
	}
	// a launch with WebGL, or one told to keep it off, has nothing to learn; a UI test cannot take the variant
	words := strings.FieldsFunc(doc.Variant, func(r rune) bool { return r == '+' || r == ',' || r == ' ' })
	if slices.Contains(words, "webgl") || slices.Contains(words, "nowebgl") || (len(doc.XCT) > 0 && string(doc.XCT) != "null") {
		return false
	}
	s := w.session(doc.ID)
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.asked {
		s.asked = s.read(ctx, w.Logs, doc.AppRun)
	}
	if !s.asked || s.filed {
		return false
	}
	takes, err := w.Apps.AskedForWebGL(ctx, doc.App.BundleID)
	s.filed = err == nil
	return s.filed && takes
}

// Note is LookNote for the one look of a device's session that learns its app asked, and "" for every other.
func (w *Watch) Note(ctx context.Context, device string) string {
	if w.Check(ctx, device, "") {
		return LookNote
	}
	return ""
}

func (w *Watch) session(id string) *session {
	w.mu.Lock()
	defer w.mu.Unlock()
	if s := w.sessions[id]; s != nil {
		return s
	}
	if w.sessions == nil || len(w.sessions) >= remember {
		w.sessions = map[string]*session{}
	}
	s := &session{}
	w.sessions[id] = s
	return s
}

// read looks for Mark in what the app's stderr gained, and keeps where it stopped: just short of the end, so a mark whose
// line was still being written is found whole by the next call.
func (s *session) read(ctx context.Context, logs Logs, dir model.GuestPath) bool {
	file, err := logs.Open(ctx, dir, "stderr.log")
	if err != nil {
		return false
	}
	defer func() { _ = file.Close() }()
	device, inode := file.Identity()
	if now := (logIdentity{dir: dir, device: device, inode: inode}); now != s.log || file.Size() < s.offset {
		s.log, s.offset = now, 0
	}
	buffer := make([]byte, chunk)
	for budget := int64(perCall); budget > 0 && ctx.Err() == nil; {
		n, err := file.ReadAt(buffer[:min(int64(len(buffer)), file.Size()-s.offset)], s.offset)
		if bytes.Contains(buffer[:n], []byte(Mark)) {
			return true
		}
		if (err != nil && !errors.Is(err, io.EOF)) || n < len(Mark) {
			return false
		}
		step := int64(n - len(Mark) + 1)
		s.offset, budget = s.offset+step, budget-step
		if s.offset+int64(len(Mark)) > file.Size() {
			return false
		}
	}
	return false
}
