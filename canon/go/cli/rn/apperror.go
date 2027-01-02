package rn

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/internal/sampler"
)

// An app that runs from Metro can be up and show nothing but an error: the red page of React Native, or the page that Expo Go lays over an
// app that failed at its start. The phone is fine, so `up` alone would call it ready. This says it, with the project's own file and line.

// appError is a JavaScript error that stands on the phone's screen.
type appError struct {
	Message string   // the error's first line, without React Native's own prefix
	At      string   // the project's own file and line, "" when Metro does not know them
	Code    string   // that line of the file
	Stack   []string // the project's own frames, the innermost first
	when    float64  // its time in the app's log
	Started bool     // the project's JavaScript had run once before the error came
}

// jsFrame is a frame of a JavaScript stack: in a bundle as the app wrote it, in a file of the project once Metro named it.
type jsFrame struct {
	Method string `json:"methodName"`
	File   string `json:"file"`
	Line   int    `json:"lineNumber"`
	Column int    `json:"column"`
}

const (
	symbolicateWait = 10 * time.Second
	symbolicateMost = 4 << 20 // Metro's answer
	projectFrames   = 5       // the frames an answer shows
	codeLineMax     = 160
	notReadyPrefix  = "[runtime not ready]: " // React Native's, of an error while the first bundle runs: nothing of the project shows yet
)

// frameRx is a frame as `frostline logs` writes it: method (file:line:column).
var frameRx = lazyre.New(`^(.*) \((.*):([0-9]{1,9}):([0-9]{1,9})\)$`)

// parseFrames reads the frames of a log line's stack; one that names no line is left out.
func parseFrames(stack []any) []jsFrame {
	var frames []jsFrame
	for _, raw := range stack {
		line, _ := raw.(string)
		m := frameRx.FindStringSubmatch(line)
		if m == nil {
			continue
		}
		at, _ := strconv.Atoi(m[3])
		column, _ := strconv.Atoi(m[4])
		frames = append(frames, jsFrame{Method: m[1], File: m[2], Line: at, Column: column})
	}
	return frames
}

// bundleOf is the name of the bundle that a frame's file or a request's path is of: "index.bundle" ("" for neither).
func bundleOf(file string) string {
	at := strings.Index(file, ".bundle")
	if at < 0 {
		return ""
	}
	return path.Base(file[:at]) + ".bundle"
}

// noteBundle keeps the path of a bundle the app asked for, with the options that Metro knows it by. The caller holds logMu.
func (f *Front) noteBundle(asked string) {
	name := bundleOf(asked)
	if name == "" {
		return
	}
	if f.app.bundles == nil || len(f.app.bundles) >= 64 { // a page of its own per screen: few, and a new start asks again
		f.app.bundles = map[string]string{}
	}
	f.app.bundles[name], f.app.lastBundle = asked, asked
}

// symbolicate asks Metro which lines of the project the frames of its bundles are. The frames' files are names only: what is asked for is
// always a bundle that this front has carried, from this session's own Metro.
func (f *Front) symbolicate(ctx context.Context, frames []jsFrame) (named []namedFrame, code string, err error) {
	f.logMu.Lock()
	asked := make([]jsFrame, 0, len(frames))
	for _, frame := range frames {
		name := bundleOf(frame.File)
		bundle := cmp.Or(f.app.bundles[name], f.app.lastBundle)
		if name == "" || bundle == "" { // a frame of no bundle, or one that is named already
			continue
		}
		frame.File = "http://" + f.UpstreamName() + bundle
		asked = append(asked, frame)
	}
	f.logMu.Unlock()
	if len(asked) == 0 {
		return nil, "", errors.New("no frame is of a bundle that this session carried")
	}
	body, err := json.Marshal(map[string]any{"stack": asked})
	if err != nil {
		return nil, "", fmt.Errorf("rn: %w", err)
	}
	ctx, cancel := context.WithTimeout(ctx, symbolicateWait)
	defer cancel()
	request, err := http.NewRequestWithContext(ctx, http.MethodPost, "http://"+f.UpstreamName()+"/symbolicate", bytes.NewReader(body))
	if err != nil {
		return nil, "", fmt.Errorf("rn: %w", err)
	}
	request.Header.Set("Content-Type", "application/json")
	client := http.Client{Transport: &http.Transport{DisableKeepAlives: true}} // no proxy: this machine's own port
	answer, err := client.Do(request)
	if err != nil {
		return nil, "", fmt.Errorf("rn: %w", err)
	}
	defer func() { _ = answer.Body.Close() }()
	if answer.StatusCode != http.StatusOK {
		return nil, "", fmt.Errorf("the packager answered %s to /symbolicate", statusText(answer.StatusCode))
	}
	var said struct {
		CodeFrame struct {
			Content  string `json:"content"`
			FileName string `json:"fileName"`
		} `json:"codeFrame"`
		Stack []namedFrame `json:"stack"`
	}
	if err = json.NewDecoder(io.LimitReader(answer.Body, symbolicateMost)).Decode(&said); err != nil {
		return nil, "", fmt.Errorf("the packager's answer to /symbolicate: %w", err)
	}
	return said.Stack, markedLine(said.CodeFrame.Content), nil
}

// namedFrame is a frame as Metro names it. Collapse marks one that is not the project's own (Metro's runtime, React Native).
type namedFrame struct {
	Method   string `json:"methodName"`
	File     string `json:"file"`
	Line     int    `json:"lineNumber"`
	Column   int    `json:"column"`
	Collapse bool   `json:"collapse"`
}

// markedLine is the line of a code frame that Babel marks with ">": the source without its number and colours.
func markedLine(frame string) string {
	for line := range strings.Lines(ansiRE.ReplaceAllString(frame, "")) {
		if rest, marked := strings.CutPrefix(strings.TrimSpace(line), ">"); marked {
			if _, source, numbered := strings.Cut(rest, "|"); numbered {
				return cut(strings.TrimSpace(source), codeLineMax)
			}
		}
	}
	return ""
}

// words are the strings of a JSON list.
func words(raw any) (out []string) {
	list, _ := raw.([]any)
	for _, item := range list {
		if word, isText := item.(string); isText {
			out = append(out, word)
		}
	}
	return out
}

// ownFrames are the frames of the project's own files, relative to its folder, the innermost first: as file:line, and as a log line has them.
func ownFrames(named []namedFrame, project string) (own, whole []string) {
	for i := range named {
		frame := &named[i]
		if frame.Collapse || frame.Line < 1 || !filepath.IsAbs(frame.File) || strings.Contains(frame.File, "/node_modules/") {
			continue
		}
		file := frame.File
		if rel, err := filepath.Rel(project, file); project != "" && err == nil && filepath.IsLocal(rel) {
			file = rel
		}
		own = append(own, fmt.Sprintf("%s:%d", file, frame.Line))
		whole = append(whole, fmt.Sprintf("%s (%s:%d:%d)", frame.Method, file, frame.Line, frame.Column))
		if len(own) == projectFrames {
			break
		}
	}
	return own, whole
}

// jsPlace is where in the project an error came from, as Metro names it.
type jsPlace struct {
	Source string   // the line of the file, "" when Metro's code frame is of another file
	Stack  []string // the project's own frames, the innermost first
	Rows   []string // the same as a log line has them: method (file:line:column)
}

// placer names the project's own lines of a JavaScript stack: in the session's keeper (session.place), or by asking it (Env.askPlace).
type placer func(ctx context.Context, frames []jsFrame) (*jsPlace, error)

// place is the placer of the process that holds the session's front.
func (s *session) place(ctx context.Context, frames []jsFrame) (*jsPlace, error) {
	named, code, err := s.front.symbolicate(ctx, frames)
	if err != nil {
		return nil, err
	}
	root := s.opts.Project
	if root == "" {
		root, _ = metroAt(ctx, s.opts.Port)
	}
	at := &jsPlace{}
	at.Stack, at.Rows = ownFrames(named, root)
	if len(named) > 0 && !named[0].Collapse && !strings.Contains(named[0].File, "/node_modules/") { // the code frame is of the first frame Metro would show
		at.Source = code
	}
	return at, nil
}

// controlLineMax is the longest line that the control socket takes: the frames of an error.
const controlLineMax = 64 << 10

// placeReply is the control verb "symbolicate FRAMES", FRAMES a JSON list as Metro takes it.
func (s *session) placeReply(ctx context.Context, frames string) map[string]any {
	var asked []jsFrame
	if json.Unmarshal([]byte(frames), &asked) != nil || len(asked) == 0 {
		return map[string]any{"ok": false, "error": "usage"}
	}
	at, err := s.place(ctx, asked)
	if err != nil {
		return map[string]any{"ok": false, "error": "rn", "message": err.Error()}
	}
	return map[string]any{"ok": true, "stack": at.Stack, "rows": at.Rows, "source": at.Source}
}

// askPlace is the placer of a call beside a session that runs: the session's keeper knows Metro and the bundles that the app asked for.
func (e *Env) askPlace(dir string) placer {
	return func(ctx context.Context, frames []jsFrame) (*jsPlace, error) {
		asked, err := json.Marshal(frames)
		if err != nil {
			return nil, fmt.Errorf("rn: %w", err)
		}
		reply, err := e.controlWithin(ctx, dir, "symbolicate "+string(asked), symbolicateWait+5*time.Second)
		if err != nil {
			return nil, err
		}
		if !ok(reply) {
			return nil, errors.New("the session cannot name the lines: " + text(reply, "message"))
		}
		return &jsPlace{Source: text(reply, "source"), Stack: words(reply["stack"]), Rows: words(reply["rows"])}, nil
	}
}

// sentence says the error in one line: what it is, where, and what the phone does.
func (e *appError) sentence(device string) string {
	what := "The app opened and shows an error: "
	if !e.Started {
		what = "The app opened and stopped with an error: "
	}
	what += e.Message
	if e.At != "" {
		what = strings.TrimRight(what, ".") + ", " + e.At
	}
	phone := "the phone"
	if device != "" {
		phone += " " + device
	}
	return strings.TrimRight(what, ".") + ". " + strings.ToUpper(phone[:1]) + phone[1:] + " stays up."
}

// answer is what a call says of an app that shows e. reload is the call that starts the app again once the file is mended.
func (e *appError) answer(device string, reload nextstep.Step) map[string]any {
	mend := "mend the file first"
	if e.At != "" {
		mend = "mend " + e.At + " first"
	}
	out := map[string]any{"ok": false, "error": "js-error", "message": e.sentence(device), "session_kept": true,
		"next": reload.Hint(mend + "; the app then starts again on the same phone")}
	if e.At != "" {
		out["at"], out["stack"] = e.At, e.Stack
	}
	if e.Code != "" {
		out["code"] = e.Code
	}
	return out
}

// labels are what the phone shows now, as `frostline look` reads it, without the clock and the battery of its status bar.
func (e *Env) labels(ctx context.Context) ([]string, error) {
	seen, err := e.CLI.JSON(ctx, []string{"look"}, 30*time.Second)
	if err != nil {
		return nil, err
	}
	if !ok(seen) {
		return nil, errors.New(text(seen, "message"))
	}
	rows, _ := seen["labels"].([]any)
	shown := make([]string, 0, len(rows))
	for _, raw := range rows {
		row, _ := raw.(map[string]any)
		if label := strings.TrimSpace(text(row, "label")); label != "" && !ofStatusBar(row) {
			shown = append(shown, label)
		}
	}
	return shown, nil
}

// The page that Expo Go lays over an app that failed at its start, letter for letter (MEASURED 2026-12-23, Expo Go 58). It stays there when
// the project is mended and Metro has served it anew; its first button asks for the project again.
const (
	expoErrorTitle = `There was a problem running "`
	expoTryAgain   = "Try again"
	expoGoHome     = "Go home"
)

// expoErrorPage says whether labels are that page.
func expoErrorPage(labels []string) bool {
	title, again, home := false, false, false
	for _, label := range labels {
		title = title || strings.HasPrefix(label, expoErrorTitle)
		again = again || label == expoTryAgain
		home = home || label == expoGoHome
	}
	return title && again && home
}

// pageReason is what Expo Go's error page says beside its title and its buttons, "" while it says nothing.
func pageReason(labels []string) string {
	at := slices.IndexFunc(labels, func(label string) bool {
		return !strings.HasPrefix(label, expoErrorTitle) && label != expoTryAgain && label != expoGoHome && !isClock(label)
	})
	if at < 0 {
		return ""
	}
	return labels[at]
}

// shows says whether message, or its beginning, stands in one of labels.
func shows(labels []string, message string) bool {
	message = strings.TrimPrefix(message, notReadyPrefix)
	first, _, _ := strings.Cut(message, "\n")
	if first = cut(strings.TrimSpace(first), 60); len(first) < 8 { // "Error" alone is a label of many screens
		return false
	}
	for _, label := range labels {
		if strings.Contains(label, first) {
			return true
		}
	}
	return false
}

// fatalRows is how many of the newest console lines are looked through for an error.
const fatalRows = "60"

// fatal are the newest JavaScript errors of the app's log that would have ended a release of it, the newest first, later than after.
func (e *Env) fatal(ctx context.Context, after float64) []map[string]any {
	log, err := e.CLI.JSON(ctx, []string{"logs", "--js", "--tail", fatalRows}, 30*time.Second)
	if err != nil || !ok(log) {
		return nil
	}
	rows, _ := log["lines"].([]any)
	var out []map[string]any
	for i := len(rows) - 1; i >= 0; i-- {
		row, _ := rows[i].(map[string]any)
		if when, _ := row["t"].(float64); text(row, "level") == "fatal" && (after == 0 || when > after) {
			out = append(out, row)
		}
	}
	return out
}

// lastFatal is the time of the newest such error, 0 when there is none: what comes after a reload is later.
func (e *Env) lastFatal(ctx context.Context) float64 {
	for _, row := range e.fatal(ctx, 0) {
		when, _ := row["t"].(float64)
		return when
	}
	return 0
}

// pageWait is how long an error in the app's log has to come on its screen: the red page gives way to Expo Go's own, and for a moment
// neither is there (MEASURED 2026-12-24: 3 of 5 starts that failed were looked at just then). A variable so a test can lower it.
var pageWait = 5 * time.Second

// errorOnScreen is shownError for an app that has just started or reloaded: when its log has an error of that start, the screen gets a moment
// to show it. An app that goes on with another screen has none.
func (e *Env) errorOnScreen(ctx context.Context, after float64, place placer) (shown *appError) {
	ctx, over := context.WithTimeout(ctx, pageWait)
	defer over()
	_ = sampler.Until(ctx, sampler.Retry, 500*time.Millisecond, func(ctx context.Context) (bool, error) {
		shown = e.shownError(ctx, after, place)
		return shown != nil || len(e.fatal(ctx, after)) == 0, nil
	})
	return shown
}

// shownError is the newest error later than after that the phone shows now, on React Native's red page or behind the page of Expo Go, with
// the project's own lines: nil when nothing of that kind is on the screen. An error of the log that is not on the screen is none: somebody
// closed its page, or the app went on.
func (e *Env) shownError(ctx context.Context, after float64, place placer) *appError {
	rows := e.fatal(ctx, after)
	if len(rows) == 0 {
		return nil
	}
	labels, err := e.labels(ctx)
	if err != nil {
		return nil
	}
	page, why := expoErrorPage(labels), ""
	if page && after == 0 { // the log's error may be an old one, long mended: the page itself says why it is there, a moment after it came
		why = pageReason(labels)
	}
	for _, row := range rows {
		message := text(row, "message")
		if (!page || why != "") && !shows(labels, message) {
			continue
		}
		plain, early := strings.CutPrefix(message, notReadyPrefix)
		first, _, _ := strings.Cut(plain, "\n")
		shown := &appError{Message: cut(observe.TerminalText(strings.TrimSpace(first)), 300), Started: !early}
		shown.when, _ = row["t"].(float64)
		stack, _ := row["stack"].([]any)
		shown.placed(ctx, row, parseFrames(stack), place)
		return shown
	}
	if why != "" {
		return &appError{Message: cut(observe.TerminalText(why), 300)}
	}
	return nil
}

// placed fills in where in the project the error came from: as the log line says it when `logs --js` named it already (Env.NameLines), else
// as place finds it.
func (e *appError) placed(ctx context.Context, row map[string]any, frames []jsFrame, place placer) {
	if at := text(row, "at"); at != "" {
		e.At, e.Code = at, text(row, "code")
		for _, frame := range frames {
			e.Stack = append(e.Stack, fmt.Sprintf("%s:%d", frame.File, frame.Line))
		}
		return
	}
	if len(frames) == 0 || place == nil {
		return
	}
	if at, err := place(ctx, frames); err == nil && len(at.Stack) > 0 {
		e.At, e.Code, e.Stack = at.Stack[0], at.Source, at.Stack
	}
}

// namedMost is how many different stacks of one answer are asked for.
const namedMost = 8

// NameLines puts the project's own files and lines into the errors of a `logs --js` answer, when this account's session for the device runs:
// the app names lines of the bundle, which only Metro can read, and Metro answers on this machine alone. Any other answer passes as it is.
func (e *Env) NameLines(ctx context.Context, answer []byte) []byte {
	var log struct {
		Lines []struct {
			Stack []string `json:"stack"`
		} `json:"lines"`
	}
	if json.Unmarshal(answer, &log) != nil {
		return answer
	}
	asked := map[string]bool{}
	place := placer(nil)
	for i := range log.Lines {
		stack := log.Lines[i].Stack
		written, err := json.Marshal(stack)
		if err != nil || len(stack) == 0 || asked[string(written)] || len(asked) == namedMost {
			continue
		}
		asked[string(written)] = true
		if place == nil {
			dir, derr := e.stateDirectory()
			if derr != nil {
				return answer
			}
			if _, derr = os.Lstat(filepath.Join(dir, "control")); derr != nil {
				return answer // no session: nobody knows the lines
			}
			place = e.askPlace(dir)
		}
		raw := make([]any, len(stack))
		for n := range stack {
			raw[n] = stack[n]
		}
		at, err := place(ctx, parseFrames(raw))
		if err != nil || len(at.Stack) == 0 {
			continue
		}
		answer = bytes.ReplaceAll(answer, append([]byte(`"stack":`), written...), at.row())
	}
	return answer
}

// row are the keys of a log line that take the place of its stack.
func (p *jsPlace) row() []byte {
	first, _ := json.Marshal(p.Stack[0])
	frames, _ := json.Marshal(p.Rows)
	out := append([]byte(`"at":`), first...)
	if p.Source != "" {
		code, _ := json.Marshal(p.Source)
		out = append(append(out, `,"code":`...), code...)
	}
	return append(append(out, `,"stack":`...), frames...)
}
