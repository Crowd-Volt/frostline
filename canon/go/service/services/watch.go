// Package services notices that a running app asked iOS for a service it did not get. DisplayHost writes one line a name in the launch's
// log (runtime/arm-display/launcher.c linux_display_service_missing), with the framework the app came by and the reason; the first
// `look` to read it tells the agent once. The log is the app's to write too: a forged line does no more than show the app's own words,
// cut to what such a line can hold.
package services

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"regexp"
	"strings"
	"sync"
	"unicode"

	"frostline/domain/model"
	"frostline/domain/observe"
	"frostline/ports"
)

const (
	chunk    = 256 << 10
	perCall  = 8 << 20 // a longer log is read on by the next call
	remember = 256     // sessions kept; a box runs far fewer at once
	perLook  = 8       // names one look tells of; the log has them all
	words    = 200     // of a reason
)

// Logs is the part of ports.LogHost a watch reads: a device's stored session record and the logs beside it.
type Logs interface {
	Session(ctx context.Context, device string) ([]byte, error)
	Open(ctx context.Context, dir model.GuestPath, name string) (ports.LogFile, error)
}

// Watch remembers how far each session's log has been read. Its zero value with Logs set is ready.
type Watch struct {
	Logs     Logs
	sessions map[string]*session
	mu       sync.Mutex
}

type session struct {
	told   map[string]bool
	log    logIdentity // the log the offset belongs to
	offset int64
	mu     sync.Mutex
}

// logIdentity names one log: the app run it is in, and the file's device and inode (a relaunch starts another).
type logIdentity struct {
	dir           model.GuestPath
	device, inode uint64
}

var line = regexp.MustCompile(`^linux-display service-(refused|unknown) name=(com\.apple\.[A-Za-z0-9._@-]{1,117}) sender=[0-9]+ asker=app label=[^ ]* reached="([^"]*)" why="([^"]*)"(?: mono_us=[0-9]+)?$`)

// Learned are the services that the app of the device's session (a device name, "" for the solo session) was refused since the last call.
// What cannot be read says nothing; the next call tries again.
func (w *Watch) Learned(ctx context.Context, device string) []observe.MissingService {
	if w == nil || w.Logs == nil {
		return nil
	}
	if device == "" {
		device = "solo"
	}
	raw, err := w.Logs.Session(ctx, device)
	if err != nil {
		return nil
	}
	var doc struct {
		AppRun model.GuestPath `json:"app_run"`
		ID     string          `json:"id"`
	}
	if json.Unmarshal(raw, &doc) != nil || doc.ID == "" || doc.AppRun.IsZero() {
		return nil
	}
	s := w.session(doc.ID)
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.read(ctx, w.Logs, doc.AppRun)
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
	s := &session{told: map[string]bool{}}
	w.sessions[id] = s
	return s
}

// read takes the whole lines that the log gained, and stops behind the last of them.
func (s *session) read(ctx context.Context, logs Logs, dir model.GuestPath) (found []observe.MissingService) {
	file, err := logs.Open(ctx, dir, "stderr.log")
	if err != nil {
		return nil
	}
	defer func() { _ = file.Close() }()
	device, inode := file.Identity()
	if now := (logIdentity{dir: dir, device: device, inode: inode}); now != s.log || file.Size() < s.offset {
		s.log, s.offset = now, 0
	}
	buffer := make([]byte, min(chunk, max(0, file.Size()-s.offset)))
	for budget := int64(perCall); budget > 0 && ctx.Err() == nil && len(found) < perLook; {
		n, readErr := file.ReadAt(buffer[:min(int64(len(buffer)), file.Size()-s.offset)], s.offset)
		if n == 0 || (readErr != nil && !errors.Is(readErr, io.EOF)) {
			return found
		}
		whole := bytes.LastIndexByte(buffer[:n], '\n') + 1
		if whole == 0 && n < chunk {
			return found // its line is still being written
		}
		if whole == 0 {
			whole = n // no line of ours is as long
		}
		taken := 0
		for text := range bytes.Lines(buffer[:whole]) {
			taken += len(text)
			if m, ok := parse(bytes.TrimSuffix(text, []byte("\n"))); ok && !s.told[m.Name] {
				s.told[m.Name] = true
				if found = append(found, m); len(found) == perLook {
					break
				}
			}
		}
		s.offset, budget = s.offset+int64(taken), budget-int64(taken)
	}
	return found
}

func parse(text []byte) (observe.MissingService, bool) {
	if !bytes.HasPrefix(text, []byte("linux-display service-")) {
		return observe.MissingService{}, false
	}
	m := line.FindSubmatch(text)
	if m == nil {
		return observe.MissingService{}, false
	}
	said := observe.MissingService{Name: string(m[2]), By: clip(m[3]), Why: clip(m[4])}
	if string(m[1]) == "unknown" {
		said.Why = "this iOS has no service of that name"
	}
	return said, true
}

// clip is a field as a line can show it, "" for the "-" of an empty one.
func clip(field []byte) string {
	text := strings.Map(func(r rune) rune {
		if !unicode.IsPrint(r) {
			return -1
		}
		return r
	}, string(field))
	if text == "-" {
		return ""
	}
	if runes := []rune(text); len(runes) > words {
		text = string(runes[:words]) + "..."
	}
	return text
}
