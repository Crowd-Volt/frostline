package rn

import (
	"bytes"
	"context"
	"encoding/json"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"frostline/internal/metrolog"
)

// consoleWait bounds the question to a session that runs on this machine.
const consoleWait = 2 * time.Second

// AppLog is what a run asks of the apps from Metro: Consoles, Printed and Places.
func AppLog(home func() (string, error)) (console func(context.Context, string) metrolog.Source, printed func(context.Context, string) []metrolog.Own, places func(context.Context, string, []byte) []byte) {
	return Consoles(home), Printed(home), Places(home)
}

// Consoles is Console for each device of the account whose home folder is home.
func Consoles(home func() (string, error)) func(ctx context.Context, device string) metrolog.Source {
	return func(ctx context.Context, device string) metrolog.Source {
		folder, err := home()
		if err != nil {
			return metrolog.Source{}
		}
		return (&Env{Home: folder, Device: device}).Console(ctx)
	}
}

// Printed is OwnErrors for each device of the account whose home folder is home.
func Printed(home func() (string, error)) func(ctx context.Context, device string) []metrolog.Own {
	return func(ctx context.Context, device string) []metrolog.Own {
		folder, err := home()
		if err != nil {
			return nil
		}
		return (&Env{Home: folder, Device: device}).OwnErrors(ctx)
	}
}

// Places is NameLines for each device of the account whose home folder is home.
func Places(home func() (string, error)) func(ctx context.Context, device string, log []byte) []byte {
	return func(ctx context.Context, device string, log []byte) []byte {
		folder, err := home()
		if err != nil {
			return log
		}
		return (&Env{Home: folder, Device: device}).NameLines(ctx, log)
	}
}

// Console is the file in which Metro writes what the app of this device prints with console.log, by the session that `rn up` keeps for it;
// without a path for a device without one.
func (e *Env) Console(ctx context.Context) metrolog.Source {
	live, err := e.controlWithin(ctx, e.sessionFolder(), "status", consoleWait)
	if err != nil || !ok(live) {
		return metrolog.Source{}
	}
	return sourceOf(live)
}

// sessionFolder is where this device's session has its control socket. A read makes no folder.
func (e *Env) sessionFolder() string {
	return filepath.Join(e.accountState(), "frostline", "rn", e.stateName())
}

// sourceOf is Metro's log as a session's status names it. A session of a kit before this one names no phones: it is taken for the only one.
func sourceOf(status map[string]any) metrolog.Source {
	loaded, _ := status["metro_loaded"].(float64)
	return metrolog.Source{Path: text(status, "metro_log"), Phones: words(status["metro_phones"]), Loaded: int64(loaded)}
}

// source is the same in the session itself; without a path when the Metro is the caller's own.
func (s *session) source() metrolog.Source {
	if s.metroLog == "" {
		return metrolog.Source{}
	}
	s.front.logMu.Lock()
	loaded := s.front.loadedFrom
	s.front.logMu.Unlock()
	return metrolog.Source{Path: s.metroLog, Phones: (&metroSeat{dir: filepath.Dir(s.metroLog)}).mark().Phones, Loaded: loaded}
}

// metroEnd is where Metro's log ends now.
func (s *session) metroEnd() int64 {
	if mark := metrolog.MarkOf(s.metroLog, time.Now()); mark != nil {
		return mark.End
	}
	return 0
}

// errorsReply is the control verb "errors": Front.ownErrors.
func (s *session) errorsReply(ctx context.Context) map[string]any {
	rows, err := s.front.ownErrors(ctx)
	if err != nil {
		return map[string]any{"ok": false, "error": "rn", "message": err.Error()}
	}
	return map[string]any{"ok": true, "errors": rows}
}

// OwnErrors are the errors that this device's app printed since it was loaded, the newest first, as the app's own debugger has them; none
// when nobody can ask it.
func (e *Env) OwnErrors(ctx context.Context) []metrolog.Own {
	dir := e.sessionFolder()
	reply, err := e.controlWithin(ctx, dir, "errors", consoleWait)
	if err != nil || !ok(reply) {
		return nil
	}
	var said struct {
		Errors []ownRow `json:"errors"`
	}
	if raw, merr := json.Marshal(reply); merr != nil || json.Unmarshal(raw, &said) != nil {
		return nil
	}
	own := make([]metrolog.Own, len(said.Errors))
	for i, row := range said.Errors {
		own[i] = metrolog.Own{Message: row.Message, When: row.when(), Place: func(ctx context.Context) (at, code string) {
			if len(row.Frames) == 0 {
				return "", ""
			}
			place, perr := e.askPlace(dir)(ctx, row.Frames)
			if perr != nil || len(place.Stack) == 0 {
				return "", ""
			}
			return place.Stack[0], place.Source
		}}
	}
	return own
}

// ownLines is how many of the newest lines of the device's own log are looked through for an error.
const ownLines = "60"

// phone is what this phone itself has of an error: what its app printed, its own log, its screen. Each is asked once at most, and only for an
// error that the log leaves open.
func (e *Env) phone(ctx context.Context) (phone metrolog.Phone, own func() []metrolog.Own) {
	own = sync.OnceValue(func() []metrolog.Own { return e.OwnErrors(ctx) })
	logged := sync.OnceValue(func() []string {
		log, err := e.CLI.JSON(ctx, []string{"logs", "--js", "--tail", ownLines}, consoleWait)
		if err != nil {
			return nil
		}
		raw, _ := json.Marshal(log)
		return metrolog.Messages(raw)
	})
	labels := sync.OnceValue(func() []string {
		shown, err := e.labels(ctx)
		if err != nil {
			return nil
		}
		return shown
	})
	phone.Has = func(message string) bool {
		return metrolog.Printed(own(), message) || metrolog.Tells(labels(), message, own)
	}
	phone.Logged = func(message string) bool { return metrolog.InLog(logged(), message) }
	phone.Shows = func(message string) bool { _, shown := metrolog.OnScreen(labels(), message); return shown }
	return phone, own
}

// lastError is the last JavaScript error of this phone's app in a log, with its place where anybody knows it, or one that may be another
// phone's.
func (e *Env) lastError(ctx context.Context, from *metrolog.Source) (last *metrolog.Error, unsure *metrolog.Unsure) {
	phone, own := e.phone(ctx)
	last, unsure, err := from.LastFrom(0, phone)
	if err == nil && last != nil {
		from.Placed(ctx, last, own)
	}
	return last, unsure
}

// Words are the arguments of a call by name, as the front reads them.
type Words = map[string]json.RawMessage

// OfScript says whether a `logs` call reads the app's script log: the default, without a word for another one.
func OfScript(args Words) bool {
	for _, other := range []string{"native", "app_stdout", "run", "service", "launcher"} {
		if word := string(args[other]); word != "" && word != "null" && word != "false" {
			return false
		}
	}
	source := string(args["source"])
	return source == "" || source == "null" || source == `"js"`
}

// Tell is a `logs --js` answer with the project's own files and lines in its errors, and what the packager wrote for the app.
func (e *Env) Tell(ctx context.Context, answer []byte, args Words) []byte {
	grep, tail := "", consoleRows
	_, _ = json.Unmarshal(args["grep"], &grep), json.Unmarshal(args["tail"], &tail)
	return e.addConsole(ctx, e.NameLines(ctx, answer), grep, tail)
}

// consoleRows is how many rows of the packager's log an answer of `logs` has when no --tail is named.
const consoleRows = 40

// addConsole puts what Metro wrote for the app into a `logs --js` answer, when this account's session for the device runs: js_error, the last
// error since the app was loaded (or unsure_js_error, where several phones share the log and this one does not have it), and console, the
// newest rows (0: none) whose text holds grep. An error that the app's router catches is told nowhere else. A failed answer passes as it is.
func (e *Env) addConsole(ctx context.Context, answer []byte, grep string, tail int) []byte {
	var said struct {
		OK bool `json:"ok"`
	}
	body := bytes.TrimRight(answer, " \r\n")
	if json.Unmarshal(body, &said) != nil || !said.OK || !bytes.HasSuffix(body, []byte("}")) {
		return answer
	}
	from := e.Console(ctx)
	if from.Path == "" {
		return answer
	}
	read, err := metrolog.Read(from.Path, 0, grep)
	if err != nil {
		return answer
	}
	rows := append([]metrolog.Row{}, read.Rows[max(0, len(read.Rows)-max(tail, 0)):]...)
	last, unsure := e.lastError(ctx, &from)
	more, err := json.Marshal(struct {
		Last   *metrolog.Error  `json:"js_error,omitempty"`
		Unsure *metrolog.Unsure `json:"unsure_js_error,omitempty"`
		Log    string           `json:"console_log"`
		Phones []string         `json:"console_phones,omitempty"`
		Rows   []metrolog.Row   `json:"console"`
	}{last, unsure, from.Path, from.Several(), rows})
	if err != nil {
		return answer
	}
	out := append(bytes.Clone(body[:len(body)-1]), ',')
	return append(append(out, more[1:]...), answer[len(body):]...)
}

// sayError puts the app's JavaScript error, when Metro's log has one since the app was loaded, into the answer of an `rn up`: an app that
// died of one at its start is up all the same. Metro's log has that one without a place: the answer knows it from the phone's own log.
func (e *Env) sayError(ctx context.Context, result map[string]any, from metrolog.Source) {
	if from.Path == "" || text(result, "metro_log") == "" {
		return
	}
	phone, own := e.phone(ctx)
	dead := func(message string) bool {
		return text(result, "error") == "js-error" && strings.Contains(text(result, "message"), message)
	}
	has := phone.Has
	phone.Has = func(message string) bool { return dead(message) || has(message) }
	last, unsure, err := from.LastFrom(0, phone)
	switch {
	case err != nil:
	case last != nil:
		if at := text(result, "at"); at != "" && (last.At == "" || from.Shared()) && dead(last.Message) {
			last.At, last.Code = at, text(result, "code")
		} else {
			from.Placed(ctx, last, own)
		}
		result["js_error"] = last
	case unsure != nil:
		result["unsure_js_error"] = unsure
	}
}
