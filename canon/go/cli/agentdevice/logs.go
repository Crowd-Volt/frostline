package agentdevice

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"strconv"
	"strings"
	"unicode/utf8"

	"frostline/domain/lazyre"
)

// The app's log for a client. The core keeps the app's whole log from its start, so nothing has to be started or stopped here: clear
// and start move the place this session reads from, mark tells a place, and read answers pages of it. A client that greps a file (logs
// path) gets a copy, as it gets a screenshot.
const (
	logLines      = 100 // lines of a page, as agent-device has it
	logLinesMost  = 500
	logLineBytes  = 8 << 10   // of one line
	logPageBytes  = 256 << 10 // of one page
	logWindows    = 4         // reads of the core for one page: most of a log can be the runtime's own lines, which the core leaves out
	logCopyLines  = 5000      // of the copy of logs path
	deviceBackend = "ios-simulator"
	cursorExpired = "APP_LOG_CURSOR_EXPIRED" // the client resumes by this reason
)

// logPlace is a place in the log of one launch of the app: lines shown of the part that begins at offset.
type logPlace struct {
	run    string // what cursors call the launch
	offset int64
	lines  int
}

var cursorPattern = lazyre.New(`^([0-9a-f]{12})-([0-9]{1,15})-([0-9]{1,7})$`)

func (p logPlace) cursor() string {
	return p.run + "-" + strconv.FormatInt(p.offset, 10) + "-" + strconv.Itoa(p.lines)
}

func placeOf(cursor string) (logPlace, *rpcError) {
	m := cursorPattern.FindStringSubmatch(cursor)
	if m == nil {
		return logPlace{}, invalid("logs read takes a cursor that a logs command returned", "invalid_cursor")
	}
	offset, _ := strconv.ParseInt(m[2], 10, 64) // the pattern holds digits that fit
	lines, _ := strconv.Atoi(m[3])
	return logPlace{run: m[1], offset: offset, lines: lines}, nil
}

// logReply is the part of `logs` the adapter reads.
type logReply struct {
	Logger string `json:"logger"`
	Source struct {
		Run string `json:"run"`
	} `json:"read_source"`
	Lines  []string `json:"lines"`
	Cursor int64    `json:"cursor"` // after the last whole line of the answer
	Size   int64    `json:"size"`
	Cut    bool     `json:"truncated"`
}

func (a *Adapter) log(ctx context.Context, args map[string]any) (logReply, error) {
	args["native"] = true
	var got logReply
	out, err := a.call(ctx, "logs", args)
	if err != nil {
		return got, err
	}
	if json.Unmarshal(out, &got) != nil {
		return got, &rpcError{Code: codeFailed, Message: "the app's log could not be read"}
	}
	sum := sha256.Sum256([]byte(got.Source.Run))
	got.Source.Run = hex.EncodeToString(sum[:6])
	return got, nil
}

// logEnd is the end of the log as it is now, with what the core says of lines that are missing from it.
func (a *Adapter) logEnd(ctx context.Context) (logPlace, []string, error) {
	got, err := a.log(ctx, map[string]any{"all": true, "tail": 1})
	if err != nil {
		return logPlace{}, nil, err
	}
	notes := []string{}
	if got.Logger != "" {
		notes = []string{got.Logger}
	}
	return logPlace{run: got.Source.Run, offset: got.Cursor}, notes, nil
}

func cmdLogs(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	action, rest := "path", []string(nil)
	if len(p.Positionals) > 0 {
		action, rest = strings.ToLower(p.Positionals[0]), p.Positionals[1:]
	}
	if action != "clear" && flagBool(p, "restart") {
		return nil, invalid("--restart goes with logs clear", "invalid_args")
	}
	switch action {
	case "read":
		return a.logRead(ctx, s, rest)
	case "path":
		return a.logCopy(ctx, s)
	case "start", "stop", "clear", "mark", "doctor":
	default:
		return nil, invalid("logs takes path, start, stop, clear, mark, doctor or read", "invalid_args")
	}
	end, notes, err := a.logEnd(ctx)
	if err != nil {
		return nil, err
	}
	out := map[string]any{"path": "", "cursor": end.cursor(), "active": true, "state": "active", "backend": deviceBackend, "notes": notes}
	switch action {
	case "start":
		out["started"] = true
		out["hint"] = "the app's log is always kept, from its start: logs read shows it, logs read 100 CURSOR what comes after this"
	case "stop":
		out["stopped"] = true
	case "clear":
		s.logFrom = end
		out["cleared"], out["removedRotatedFiles"] = true, 0
		if flagBool(p, "restart") {
			out["restarted"] = true
		}
	case "mark":
		out["marked"] = true
		out["hint"] = "logs read 100 " + end.cursor() + " shows what the app logs after this mark"
	case "doctor":
		out["checks"] = map[string]bool{"appLog": true, "loggerLines": len(notes) == 0}
	}
	return out, nil
}

// logStart is where this session's log begins: at the last clear, or with the app.
func (s *session) logStart(run string) logPlace {
	if s.logFrom.run == run {
		return s.logFrom
	}
	return logPlace{run: run}
}

// logRead is one page, oldest line first.
func (a *Adapter) logRead(ctx context.Context, s *session, words []string) (any, error) {
	limit := logLines
	if len(words) > 2 {
		return nil, invalid("logs read takes a number of lines and a cursor", "invalid_args")
	}
	if len(words) > 0 && strings.TrimSpace(words[0]) != "" {
		n, err := strconv.Atoi(strings.TrimSpace(words[0]))
		if err != nil || n < 1 || n > logLinesMost {
			return nil, invalid("logs read takes 1 to 500 lines", "invalid_args")
		}
		limit = n
	}
	at, notes := logPlace{}, []string{}
	if len(words) == 2 && strings.TrimSpace(words[1]) != "" {
		place, refused := placeOf(strings.TrimSpace(words[1]))
		if refused != nil {
			return nil, refused
		}
		at = place
	} else {
		end, said, err := a.logEnd(ctx)
		if err != nil {
			return nil, err
		}
		at, notes = s.logStart(end.run), said
	}
	from := at
	entries, next, err := a.logPage(ctx, s, &at, limit)
	if err != nil {
		return nil, err
	}
	out := map[string]any{"path": "", "active": true, "state": "active", "backend": deviceBackend, "cursor": from.cursor(), "limit": limit,
		"entries": entries, "endCursor": at.cursor(), "notes": notes}
	if next {
		out["nextCursor"] = at.cursor()
	}
	return out, nil
}

// logPage reads up to limit lines from at on, and leaves at behind the last of them; more reports whether lines follow.
func (a *Adapter) logPage(ctx context.Context, s *session, at *logPlace, limit int) (entries []map[string]any, more bool, err error) {
	entries = []map[string]any{}
	size := 0
	for range logWindows {
		got, err := a.log(ctx, map[string]any{"cursor": at.offset})
		if err != nil {
			return nil, false, err
		}
		if got.Source.Run != at.run || at.offset > got.Size {
			first := s.logStart(got.Source.Run).cursor()
			return nil, false, &rpcError{Code: codeFailed, Message: "the app was started again since this cursor: its log is a new one", Reason: cursorExpired,
				Hint: "go on with cursor " + first + ", the new log's first line", Details: map[string]any{"cursor": at.cursor(), "earliestCursor": first}}
		}
		for at.lines < len(got.Lines) {
			line := got.Lines[at.lines]
			if strings.TrimSpace(line) != "" {
				if size += min(len(line), logLineBytes); len(entries) == limit || len(entries) > 0 && size > logPageBytes {
					return entries, true, nil
				}
				entries = append(entries, logEntry(line))
			}
			at.lines++
		}
		if got.Cursor <= at.offset { // no whole line after the place
			return entries, false, nil
		}
		at.offset, at.lines = got.Cursor, 0
		if got.Cursor >= got.Size {
			return entries, false, nil
		}
	}
	return entries, true, nil
}

// nslogPattern is a line of NSLog: its time, the process, and the message.
var nslogPattern = lazyre.New(`^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{1,6})\S* ([^\[]{1,200})\[(\d{1,9}):[0-9a-f]{1,12}\] (.*)$`)

func logEntry(line string) map[string]any {
	entry := map[string]any{"kind": "raw"}
	if len(line) > logLineBytes {
		line = cutText(line, logLineBytes)
		entry["clipped"] = true
	}
	entry["raw"] = line
	if m := nslogPattern.FindStringSubmatch(line); m != nil {
		pid, _ := strconv.Atoi(m[3])
		entry["kind"], entry["timestamp"], entry["process"], entry["pid"], entry["message"] = "log", m[1], m[2], pid, m[4]
	}
	return entry
}

// cutText is the first n bytes of s, without half a character at the end.
func cutText(s string, n int) string {
	if len(s) <= n {
		return s
	}
	for n > 0 && !utf8.RuneStart(s[n]) {
		n--
	}
	return s[:n]
}

// logCopy hands the client the log as a file: its CLI writes an artifact beside the caller and prints that path.
func (a *Adapter) logCopy(ctx context.Context, s *session) (any, error) {
	end, notes, err := a.logEnd(ctx)
	if err != nil {
		return nil, err
	}
	args := map[string]any{"tail": logCopyLines}
	if from := s.logStart(end.run); from.offset > 0 {
		args = map[string]any{"cursor": from.offset}
	}
	got, err := a.log(ctx, args)
	if err != nil {
		return nil, err
	}
	text := strings.Join(got.Lines, "\n") + "\n"
	if over := len(text) - maxArtifact; over > 0 { // the newest lines are kept, from the start of a line
		text = text[over:]
		text = text[strings.IndexByte(text, '\n')+1:]
		got.Cut = true
	}
	if got.Cut {
		notes = append(notes, "the copy holds the newest lines only: logs read shows the log from its start")
	}
	id, ok := a.artifacts.put([]byte(text))
	if !ok {
		return nil, &rpcError{Code: codeFailed, Message: "the app's log could not be handed over"}
	}
	name := "app-" + a.device + ".log"
	return map[string]any{"path": name, "active": true, "state": "active", "backend": deviceBackend, "sizeBytes": len(text), "notes": notes,
		"cursor": end.cursor(), "hint": "the file is a copy of the app's log as it is now; logs read follows it without a file",
		"artifacts": []any{map[string]any{"field": "path", "artifactId": id, "fileName": name, "artifactType": "log"}}}, nil
}
