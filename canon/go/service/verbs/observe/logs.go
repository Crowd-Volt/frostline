package observeverbs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"frostline/api/wire"
	"frostline/domain/logs"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/redact"
	"frostline/domain/status"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

// logsCall is one call of `logs`.
type logsCall struct {
	*Verbs
	r    *run
	c    *service.Request
	args *schema.LogsArgs
	// started is when the call began: its reads stop logs.GrepSeconds after.
	started time.Time
	// device is the device the call reads: its own, or the caller's default, or "solo".
	device string
	// bare keeps the call's arguments out of its call-log row (a bounded read's cursor is no part of the record).
	bare bool
}

// runCall is a call that reads the box's runs: the caller's account on a team box, and the device it reads.
func (v *Verbs) runCall(c *service.Request, r *run) *logsCall {
	l := &logsCall{Verbs: v, r: r, c: c, started: v.Clock.Now()}
	l.device = string(c.Device)
	if l.device == "" {
		l.device = "solo"
	}
	return l
}

// logs serves `frostline logs`: the running device's JS console and app logs, and the logs of a run (--run, --service, --launcher)
// whether or not its device is up.
func (v *Verbs) serveLogs(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "logs")
	args, ok := service.TypedArguments(c.Args).(*schema.LogsArgs)
	if !ok {
		return r.failed(fail("usage", "invalid logs arguments")), nil
	}
	l := v.runCall(c, r)
	l.args = bySource(args)
	if f := logsLimits(args); f != nil {
		return r.failed(f), nil
	}
	out := l.answer(ctx)
	out.RowBare = l.bare
	return out, nil
}

// bySource is the arguments with --source NAME, the word a script uses, as the switch of that name.
func bySource(args *schema.LogsArgs) *schema.LogsArgs {
	named, yes := *args, true
	switch deref(args.Source) {
	case "native":
		named.Native = &yes
	case "app-stdout":
		named.AppStdout = &yes
	}
	return &named
}

// answer reads the log and renders the call's outcome.
func (l *logsCall) answer(ctx context.Context) service.Reply {
	r, c, args := l.r, l.c, l.args
	var reply *object
	var failed *service.Failure
	if deref(args.Run) != "" || args.Service != nil && *args.Service != "" || flag(args.Launcher) {
		if args.BrokerWindow != nil {
			return r.failed(fail("usage", "bounded logs read only the selected device"))
		}
		reply, failed = l.ofRun(ctx)
	} else {
		reply, failed = l.live(ctx)
	}
	if failed == nil && reply == nil {
		failed = fail("device-failed", "the log could not be read")
	}
	if failed != nil {
		return r.failed(failed)
	}
	if err := c.Commit(); err != nil {
		return service.FailCode(wire.CodeDenied, "logs authorization changed").Outcome()
	}
	return r.finish(reply)
}

// The most a read may ask for: lines, and the pattern's length. A caller that needs more reads the log in windows with --cursor.
const (
	lineLimit    = 1_000_000
	patternLimit = 4096
)

// logsLimits refuses the numbers and the pattern no read can honour or afford.
func logsLimits(a *schema.LogsArgs) *service.Failure {
	for _, limit := range [...]struct {
		n    *int64
		name string
	}{{a.Tail, "--tail"}, {a.Head, "--head"}} {
		if limit.n != nil && (*limit.n < 0 || *limit.n > lineLimit) {
			return fail("usage", fmt.Sprintf("%s is a number of lines from 1 to %d (0 for none)", limit.name, lineLimit)).WithStep(nextstep.Help("logs"))
		}
	}
	if a.Cursor != nil && *a.Cursor < 0 {
		return fail("usage", "--cursor is a byte offset, 0 or more").WithStep(nextstep.Help("logs"))
	}
	if len(deref(a.Grep)) > patternLimit {
		return fail("usage", fmt.Sprintf("--grep is longer than %d characters", patternLimit)).WithStep(nextstep.Help("logs"))
	}
	return nil
}

// denial is a permission refusal, in the CLI's words.
func denial(d *authz.Denial) *service.Failure {
	f := service.DenialFailure(d)
	f.Next, f.Step = "", nextstep.Step{}
	return f
}

// record is a session record as the logs verb reads it: the fields it needs, and the record itself.
type record struct {
	Frames model.GuestPath
	AppRun model.GuestPath
	ID     string
	Run    string
	State  string
	Device string
	Unit   string
	boot   string
	raw    []byte
	PID    int
}

// parseRecord reads a stored session record the way the Python CLI's dict access does: a field of another type is none.
func parseRecord(raw []byte) *record {
	var fields map[string]json.RawMessage
	if json.Unmarshal(raw, &fields) != nil {
		return nil
	}
	text := func(key string) string {
		var s string
		_ = json.Unmarshal(fields[key], &s)
		return s
	}
	rec := &record{ID: text("id"), Run: text("run"), State: text("state"), Device: text("device"), Unit: text("unit"), Frames: model.NewGuestPath(text("frames")),
		AppRun: model.NewGuestPath(text("app_run")), boot: text("boot_id"), raw: raw}
	_ = json.Unmarshal(fields["supervisor_pid"], &rec.PID)
	return rec
}

// logSource is frostline_core._log_source: the run and session a read came from.
func logSource(run, id string) any {
	if run == "" {
		return nil
	}
	return newObject().set("run", path.Base(strings.TrimRight(run, "/"))).set("session", nilIfEmpty(id))
}

func nilIfEmpty(s string) any {
	if s == "" {
		return nil
	}
	return s
}

// currentSession is the stored record of the device the call reads, with the orphan view a reboot or a dead supervisor needs:
// read_session. alive says its supervisor lives. A device with no record is nil.
func (l *logsCall) currentSession(ctx context.Context) (rec *record, alive bool, f *service.Failure) {
	raw, err := l.Logs.Session(ctx, l.device)
	switch {
	case errors.Is(err, os.ErrNotExist):
		return nil, false, nil
	case err != nil:
		return nil, false, fail("device-failed", "the device's session record could not be read; nothing was done")
	}
	rec = parseRecord(raw)
	parsed, perr := status.ParseSession(raw)
	if rec == nil || perr != nil {
		return nil, false, fail("device-failed", "the device's session record is malformed; nothing was done")
	}
	if !l.c.ReachesRun(rec.ID) || !l.c.ReachesRun(rec.Run) { // a private device's last session, whose word has ended: there is none to this call
		return nil, false, nil
	}
	now := float64(l.Clock.Now().UnixNano()) / 1e9
	liveness := l.Logs.Liveness(parsed.PID, parsed.Ino)
	alive = status.SupervisorAlive(parsed, liveness)
	rec.State = status.EffectiveState(parsed, liveness, alive, now).Recorded
	return rec, alive, nil
}

// NoSession is why the device of a call has no session that answers it, from its record, in the words of every verb that says so: a message and
// the fields beside it. The message is empty when the record cannot be read.
func (v *Verbs) NoSession(ctx context.Context, c *service.Request) (message string, fields []logs.Field) {
	if v.Logs == nil {
		return "", nil
	}
	l := v.runCall(c, nil)
	rec, alive, f := l.currentSession(ctx)
	if f != nil {
		return "", nil
	}
	return l.whyNone(ctx, rec, alive)
}

// namesUp are the devices with names on which something is up that this call may know of, sorted. None when the records cannot be read.
func (l *logsCall) namesUp(ctx context.Context) []string {
	all, err := l.Logs.Sessions(ctx)
	if err != nil {
		return nil
	}
	var names []string
	for key, raw := range all {
		rec, s := parseRecord(raw), (*status.Session)(nil)
		if rec == nil || rec.Device == "" || slices.Contains(ownDevices, key) || !l.c.Reaches(rec.Device) || !l.c.ReachesRun(rec.ID) || !l.c.ReachesRun(rec.Run) {
			continue
		}
		if s, err = status.ParseSession(raw); err != nil || s.State == "ended" || s.State == "failed" || !status.SupervisorAlive(s, l.Logs.Liveness(s.PID, s.Ino)) || spare(raw) {
			continue
		}
		names = append(names, rec.Device)
	}
	slices.Sort(names)
	return names
}

// ownDevices are the devices of the kit's own background jobs, which are nobody's to use.
var ownDevices = []string{"bgcache", "bgls"} //nolint:gochecknoglobals // a fixed list

// spare is a device kept ready for the next up, which nobody has taken yet.
func spare(raw []byte) bool {
	var s struct {
		Standby *struct {
			ClaimedAt float64 `json:"claimed_at"`
		} `json:"standby"`
	}
	return json.Unmarshal(raw, &s) == nil && s.Standby != nil && s.Standby.ClaimedAt == 0
}

func (l *logsCall) whyNone(ctx context.Context, rec *record, alive bool) (message string, fields []logs.Field) {
	over := rec == nil || !alive || rec.State == "ended" || rec.State == "failed"
	if over && l.cmdDevice() == "" {
		if up := l.namesUp(ctx); len(up) > 0 {
			if rec == nil {
				return logs.NotNamed(up, nil, "", alive)
			}
			return logs.NotNamed(up, rec.raw, rec.State, alive)
		}
	}
	if rec == nil {
		return logs.NoSession(nil, "", alive, l.cmdDevice())
	}
	return logs.NoSession(rec.raw, rec.State, alive, l.cmdDevice())
}

// noSession is live_session's refusal.
func (l *logsCall) noSession(ctx context.Context, rec *record, alive bool) *service.Failure {
	return withFields(l.whyNone(ctx, rec, alive))
}

// withFields is the refusal in the words of logs.NoSession.
func withFields(message string, fields []logs.Field) *service.Failure {
	f := fail("no-session", message)
	have := map[string]bool{}
	for _, field := range fields {
		f.Set(field.Key, encode(field.Value))
		have[field.Key] = true
	}
	if !have["state"] {
		f.Set("state", encode(nil))
	}
	return f
}

// cmdDevice is the device a refusal's next step names: none for the solo session.
func (l *logsCall) cmdDevice() string {
	if l.device == "solo" {
		return ""
	}
	return l.device
}

// live reads the running device's log: the JS console (the default), the app's stderr (--native) or stdout (--app-stdout).
func (l *logsCall) live(ctx context.Context) (*object, *service.Failure) {
	a := l.args
	rec, alive, f := l.currentSession(ctx)
	if f != nil {
		return nil, f
	}
	if rec == nil || rec.State == "ended" || rec.State == "failed" || !alive {
		return nil, l.noSession(ctx, rec, alive)
	}
	if rec.Frames.IsZero() {
		return nil, fail("no-session", "session has no launch prefix yet").With("state", encode(rec.State))
	}
	native, stdout := flag(a.Native), flag(a.AppStdout)
	dir, name := rec.Frames, "frostline-js-console.log"
	if native || stdout {
		if rec.AppRun.IsZero() {
			return nil, fail("no-session", "app run directory not known yet")
		}
		dir, name = rec.AppRun, "stderr.log"
		if stdout {
			name = "stdout.log"
		}
	}
	if a.BrokerWindow != nil {
		out, f := l.broker(ctx, rec, dir, name, native, stdout)
		if f != nil {
			return nil, f
		}
		if native && *a.BrokerWindow == "" {
			rec.tellLogger(out)
		}
		return l.withRefused(ctx, rec, out), nil
	}
	source := "js"
	switch {
	case stdout:
		source = "app-stdout"
	case native:
		source = "native"
	}
	file, err := l.Logs.Open(ctx, dir, name)
	if errors.Is(err, os.ErrNotExist) {
		return l.withRefused(ctx, rec, newObject().set("ok", true).set("source", l.Logs.Where(dir, name)).set("lines", []string{}).set("cursor", 0).
			set("read_source", logSource(rec.Run, rec.ID))), nil
	}
	if err != nil {
		return nil, fail("permission", "could not safely open device log")
	}
	defer func() { _ = file.Close() }()
	var rx *regexp.Regexp
	if pattern := deref(a.Grep); pattern != "" {
		if rx, err = logs.Compile(pattern); err != nil {
			return nil, patternFailure(err)
		}
	}
	secrets := l.Logs.Secrets()
	js := !native && !stdout
	read := &logs.Live{Grep: rx, Cursor: a.Cursor, Since: a.Since, Secrets: secrets, Now: float64(l.Clock.Now().UnixNano()) / 1e9, Level: -1,
		JS: js, Hide: native && rx == nil && !flag(a.All), Over: l.over(ctx)}
	if a.Tail != nil {
		read.Tail = *a.Tail
	}
	if !js { // the live device's app logs leave through the same scrubber as logs --run; --grep sees the scrubbed text
		read.Scrub = func(b []byte) []byte { return redact.Scrub(b, secrets, false) }
	}
	got, err := logs.ReadLive(file, file.Size(), read)
	if err != nil {
		return nil, fail("device-failed", "the log could not be read")
	}
	lines, hidden := liveLines(&got, read)
	out := newObject().set("ok", true).set("source", source).set("path", l.Logs.Where(dir, name)).set("cursor", got.End).
		set("count", countOf(lines)).set("read_source", logSource(rec.Run, rec.ID)).set("start", got.Start).set("size", file.Size()).
		set("truncated", got.Truncated).set("lines", lines)
	if rx != nil { // wishlist (lab 5): one stated dialect, and the usual slip named when nothing matched
		out.set("pattern", logs.Dialect)
		if countOf(lines) == 0 && strings.Contains(deref(a.Grep), `\|`) {
			out.set("note", literalBarNote)
		}
	}
	if native && a.Cursor == nil {
		rec.tellLogger(out)
	}
	if read.Hide { // DOGFOOD-1 #15 (a --cursor read is filtered here; a --tail read was filtered while reading)
		dropped := hidden
		if dropped != 0 {
			out.set("count", countOf(lines)).set("runtime_lines_hidden", dropped).
				set("note", fmt.Sprintf("%d runtime lines (frostline-*, linux-display, darling:) hidden: --all shows them, --grep RE searches them", dropped))
		}
		if got.Hidden != 0 {
			total := got.Hidden + dropped
			out.set("runtime_lines_hidden", total).set("note", logs.HiddenNote(total, got.Lookups))
		}
	}
	return l.withRefused(ctx, rec, out), nil
}

// loggerOff is what the app's stderr cannot say itself: its Logger and os_log lines are missing because of how the phone was started, not
// because the app said nothing.
const loggerOff = "the app's Logger and os_log lines are off in this launch: start it with frostline up APP --app-logs to have them here"

// tellLogger says it on the first read of the app's stderr, unless the launch asked for the app's system log (up --app-logs, the token
// applogs of its variant). A record that names no variant says nothing about it, and neither does the answer.
func (r *record) tellLogger(out *object) {
	var launched struct{ Variant *string }
	if json.Unmarshal(r.raw, &launched) != nil || launched.Variant == nil || slices.Contains(strings.Split(*launched.Variant, "+"), "applogs") {
		return
	}
	out.set("logger", loggerOff)
}

const literalBarNote = `no line matched. This pattern has \| in it, which here means a literal "|": for "a or b" write a|b`

// patternFailure is the refusal of a --grep pattern the dialect does not have.
func patternFailure(err error) *service.Failure {
	var pe *logs.PatternError
	if errors.As(err, &pe) {
		return fail("usage", pe.Message).WithStep(pe.Step)
	}
	return fail("usage", err.Error())
}

// liveLines is the lines of a live read as the answer shows them, the runtime's own left out of an app log that hides them
// (drop_runtime_lines); hidden counts the ones it dropped now.
func liveLines(got *logs.LiveLines, read *logs.Live) (lines any, hidden int64) {
	if read.JS {
		rows := got.Rows
		if rows == nil {
			rows = []*logs.Line{}
		}
		return rows, 0
	}
	text := got.Text
	if read.Hide {
		kept := make([]string, 0, len(text))
		for _, line := range text {
			if !logs.RuntimeLine(line) {
				kept = append(kept, line)
			}
		}
		hidden, text = int64(len(text)-len(kept)), kept
	}
	if text == nil {
		text = []string{}
	}
	return text, hidden
}

func countOf(lines any) int {
	switch l := lines.(type) {
	case []string:
		return len(l)
	case []*logs.Line:
		return len(l)
	}
	return 0
}

// pyText is Python's str() of a JSON scalar, for the human line.
func pyText(raw json.RawMessage) string {
	var s string
	if json.Unmarshal(raw, &s) == nil {
		return s
	}
	switch t := strings.TrimSpace(string(raw)); t {
	case "null":
		return "None"
	case "true":
		return "True"
	case "false":
		return "False"
	default:
		return t
	}
}

// logsHuman is frostline_human.render's fallback for a command with no renderer of its own: the command and its first four keys that
// hold no list or object.
func logsHuman(reply *object) string {
	if reply == nil {
		return "✓ logs"
	}
	var keys []string
	for _, key := range reply.keys {
		if key != "ok" && key != "cmd" && key != "ms" {
			keys = append(keys, key)
		}
	}
	if len(keys) > 4 {
		keys = keys[:4]
	}
	var parts []string
	for _, key := range keys {
		raw := reply.values[key]
		if t := strings.TrimSpace(string(raw)); strings.HasPrefix(t, "[") || strings.HasPrefix(t, "{") {
			continue
		}
		parts = append(parts, key+" "+pyText(raw))
	}
	text := "✓ logs"
	if len(keys) != 0 {
		text += " · " + strings.Join(parts, ", ")
	}
	// the lines themselves (dogfood 12-14: a person saw only the path and the count, never a line), each with its control
	// characters shown as escapes so an app's log cannot drive the terminal; then the note on what was left out
	var lines []string
	if json.Unmarshal(reply.values["lines"], &lines) == nil {
		for _, line := range lines {
			text += "\n" + shownLine(line)
		}
	}
	var note string
	if json.Unmarshal(reply.values["note"], &note) == nil && note != "" && !slices.Contains(keys, "note") {
		text += "\n  " + shownLine(note)
	}
	var logger string
	if json.Unmarshal(reply.values["logger"], &logger) == nil && logger != "" {
		text += "\n  " + shownLine(logger)
	}
	return text + refusedHuman(reply)
}

// shownLine is a log line as a terminal may print it: every control character but a tab as its Go escape.
func shownLine(line string) string {
	var b strings.Builder
	for _, r := range line {
		if r != '\t' && (unicode.IsControl(r) || r == utf8.RuneError) {
			q := strconv.QuoteRune(r)
			b.WriteString(q[1 : len(q)-1])
			continue
		}
		b.WriteRune(r)
	}
	return b.String()
}

// over says the call has read as long as it may, or nobody waits for it any more. A read asks before every line.
func (l *logsCall) over(ctx context.Context) func() bool {
	return func() bool { return ctx.Err() != nil || l.Clock.Now().Sub(l.started).Seconds() > logs.GrepSeconds }
}
