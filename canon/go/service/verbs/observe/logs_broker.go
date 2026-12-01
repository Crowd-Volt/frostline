package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"frostline/service"
	"io"
	"os"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf8"

	"frostline/domain/logs"
	"frostline/domain/model"
	"frostline/domain/redact"
)

// The bounds of a bounded read (frostline_run: RUN_LOG_LINES and RUN_LOG_BYTES): Code Mode's run broker reads a window of complete,
// scrubbed lines, from a cursor the last read gave.
const (
	brokerLines  = 100
	brokerBytes  = 16 * 1024
	brokerWindow = 4 * brokerBytes
	grepMax      = 256
)

var cursorText = regexp.MustCompile(`^(?:[0-9]{1,20}:){2}[0-9]{1,20}$`)

// brokerRow keeps the keys of a console row the broker shows, the types the ordinary reader accepts: a string, an integer or a bool.
func brokerRow(fields map[string]json.RawMessage) *logs.Row {
	scalar := func(key string) json.RawMessage {
		raw := bytes.TrimSpace(fields[key])
		if len(raw) == 0 {
			return nil
		}
		switch {
		case raw[0] == '"', string(raw) == "true", string(raw) == "false":
			return raw
		case bytes.ContainsAny(raw, ".eE") || raw[0] != '-' && (raw[0] < '0' || raw[0] > '9'):
			return nil
		}
		return raw
	}
	return &logs.Row{Message: fields["message"], Level: scalar("level"), Kind: scalar("kind"), Fatal: scalar("fatal")}
}

// broker is broker_logs: a bounded window of complete, scrubbed lines of the live log, read from the cursor of the last window.
func (l *logsCall) broker(ctx context.Context, _ *record, dir model.GuestPath, name string, native, stdout bool) (*object, *service.Failure) {
	a := l.args
	l.bare = true // the cursor is no part of the call's record
	raw := deref(a.BrokerWindow)
	if raw != "" && !cursorText.MatchString(raw) {
		return nil, fail("usage", "invalid log cursor")
	}
	grep := deref(a.Grep)
	if a.Tail == nil || *a.Tail < 1 || *a.Tail > brokerLines || a.Cursor != nil || a.Since != nil || a.Level != nil || a.Head != nil ||
		a.Grep != nil && (grep == "" || utf8.RuneCountInString(grep) > grepMax) {
		return nil, fail("usage", "bounded logs need a tail from 1 to 100 and an optional literal filter")
	}
	tail := int(*a.Tail)
	var previous *[3]uint64
	if raw != "" {
		var cursor [3]uint64
		for i, part := range strings.Split(raw, ":") {
			n, err := strconv.ParseUint(part, 10, 64)
			if err != nil {
				return nil, fail("usage", "invalid log cursor")
			}
			cursor[i] = n
		}
		previous = &cursor
	}
	moved := previous != nil && (previous[0] != 0 || previous[1] != 0 || previous[2] != 0)
	file, err := l.Logs.Open(ctx, dir, name)
	if errors.Is(err, os.ErrNotExist) {
		return newObject().set("ok", true).set("cursor", "0:0:0").set("lines", []string{}).set("truncated", moved), nil
	}
	if err != nil {
		return nil, fail("permission", "could not safely open device log")
	}
	defer func() { _ = file.Close() }()
	size := file.Size()
	device, inode := file.Identity()
	reset := moved && (previous[0] != device || previous[1] != inode || previous[2] > uint64(size)) //nolint:gosec // a size
	start := int64(0)
	if previous != nil && !reset {
		start = int64(min(previous[2], uint64(size))) //nolint:gosec // bounded by the size
	}
	// Include a byte before the window so an exact line boundary stays intact.
	window := max(start, size-brokerWindow)
	offset := max(0, window-1)
	data := make([]byte, size-offset)
	got, rerr := file.ReadAt(data, offset)
	if rerr != nil && !errors.Is(rerr, io.EOF) {
		return nil, fail("device-failed", "the log could not be read")
	}
	data = data[:got]
	end := start
	if window != 0 {
		var boundary byte
		if len(data) != 0 {
			boundary, data = data[0], data[1:]
		}
		if boundary != '\n' {
			skip := bytes.IndexByte(data, '\n') + 1
			if skip != 0 {
				data = data[skip:]
				window += int64(skip)
				end = window
			} else {
				data = []byte{}
			}
		}
	}
	complete, _, found := lastLine(data)
	if found {
		end = window + int64(len(complete)) + 1
	}
	truncated := reset || previous != nil && size-start > brokerWindow
	known := l.Logs.Secrets()
	scrub := func(text string) string { return redact.DecodeReplace(redact.Scrub([]byte(text), known, true)) }
	var lines []string
	if found {
		lines = strings.Split(redact.DecodeReplace(complete), "\n")
	}
	var out any
	var count int
	if !native && !stdout {
		rows := []*object{}
		for _, line := range lines {
			var fields map[string]json.RawMessage
			if json.Unmarshal([]byte(line), &fields) != nil {
				truncated = true
				continue
			}
			if text, _ := stringField(&object{values: fields}, "kind"); text == "http-origin" {
				continue
			}
			var message string
			if json.Unmarshal(fields["message"], &message) != nil || len(bytes.TrimSpace(fields["message"])) == 0 || bytes.TrimSpace(fields["message"])[0] != '"' {
				truncated = true
				continue
			}
			row := brokerRow(fields)
			// whole: key blocks out first, then the scrubber; JSLine filters it again and cuts it last
			joined := scrub(strings.Join(redact.CollapsePEM(logs.SplitLines(message), true), "\n"))
			row.Message, _ = json.Marshal(joined)
			shown := logs.JSLine(row, nil)
			entry := newObject()
			for _, key := range []string{"level", "kind", "message"} {
				for _, f := range shown.Fields {
					var value string
					if f.Key == key && json.Unmarshal(f.Value, &value) == nil && len(bytes.TrimSpace(f.Value)) != 0 && bytes.TrimSpace(f.Value)[0] == '"' {
						entry.set(key, scrub(value))
					}
				}
			}
			if message, _ := stringField(entry, "message"); a.Grep == nil || strings.Contains(message, grep) {
				rows = append(rows, entry)
			}
		}
		count = len(rows)
		if count > tail {
			rows = rows[count-tail:]
		}
		out = nonNilRows(rows)
	} else {
		// the window may start inside a key block: its BEGIN line is before it
		inside, unfinished, oerr := logs.KeyBefore(file, window)
		if oerr != nil {
			return nil, fail("device-failed", "the log could not be read")
		}
		text := redact.Collapse{Loose: true, Open: inside, Unfinished: unfinished, Passes: logs.RuntimeLine}.Lines(lines)
		for i, line := range text {
			if line != redact.Redacted {
				text[i] = scrub(line)
			}
		}
		if a.Grep != nil {
			kept := make([]string, 0, len(text))
			for _, line := range text {
				if strings.Contains(line, grep) {
					kept = append(kept, line)
				}
			}
			text = kept
		}
		count = len(text)
		if count > tail {
			text = text[count-tail:]
		}
		out = nonNil(text)
	}
	if previous != nil && count > tail {
		truncated = true
	}
	if previous == nil && size > brokerWindow && count < tail {
		truncated = true
	}
	return newObject().set("ok", true).set("cursor", fmt.Sprintf("%d:%d:%d", device, inode, end)).set("lines", out).
		set("truncated", truncated), nil
}

func nonNilRows(rows []*object) []*object {
	if rows == nil {
		return []*object{}
	}
	return rows
}

// lastLine is bytes.rpartition("\n") of the data: everything before its last newline, and whether there is one.
func lastLine(data []byte) (complete []byte, rest []byte, found bool) {
	i := bytes.LastIndexByte(data, '\n')
	if i < 0 {
		return nil, data, false
	}
	return data[:i], data[i+1:], true
}
