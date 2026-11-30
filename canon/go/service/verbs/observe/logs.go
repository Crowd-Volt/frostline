package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path"
	"regexp"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/logs"
	"frostline/domain/model"
	"frostline/domain/principal"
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
	// account is the caller's account on a team box, "" for the service and root.
	account string
	// device is the device the call reads: its own, or the caller's default, or "solo".
	device string
	team   bool
	// bare keeps the call's arguments out of its call-log row (a bounded read's cursor is no part of the record).
	bare bool
}

// runCall is a call that reads the box's runs: the caller's account on a team box, and the device it reads.
func (v *Verbs) runCall(c *service.Request, r *run) *logsCall {
	l := &logsCall{Verbs: v, r: r, c: c, team: c.Team, started: v.Clock.Now()}
	if c.Principal.Role == principal.RoleAdmin || c.Principal.Role == principal.RoleMember {
		l.account = c.Principal.Account
	}
	l.device = string(c.Device)
	if l.device == "" {
		l.device = "solo"
		if l.team && l.account != "" {
			l.device = authz.DefaultDevice(l.account, v.Facts)
		}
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
	l.args = args
	if f := logsLimits(args); f != nil {
		return r.failed(f), nil
	}
	out := l.answer(ctx)
	out.RowBare = l.bare
	return out, nil
}

// answer reads the log and renders the call's outcome.
func (l *logsCall) answer(ctx context.Context) service.Reply {
	r, c, args := l.r, l.c, l.args
	var reply *object
	var failed *failure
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
		return service.Reply{Code: 2, Err: &wire.Error{Code: wire.CodeDenied, Message: "logs authorization changed"}}
	}
	if l.Logs.LaunchAlias(ctx) {
		publicLaunch(reply, l.Logs.StateDir())
	}
	return r.finish(reply, nil)
}

// The most a read may ask for: lines, and the pattern's length. A caller that needs more reads the log in windows with --cursor.
const (
	lineLimit    = 1_000_000
	patternLimit = 4096
)

// logsLimits refuses the numbers and the pattern no read can honour or afford.
func logsLimits(a *schema.LogsArgs) *failure {
	for _, limit := range [...]struct {
		n    *int64
		name string
	}{{a.Tail, "--tail"}, {a.Head, "--head"}} {
		if limit.n != nil && (*limit.n < 0 || *limit.n > lineLimit) {
			return fail("usage", fmt.Sprintf("%s is a number of lines from 1 to %d (0 for none)", limit.name, lineLimit)).
				with("next", "frostline logs --help")
		}
	}
	if a.Cursor != nil && *a.Cursor < 0 {
		return fail("usage", "--cursor is a byte offset, 0 or more").with("next", "frostline logs --help")
	}
	if len(deref(a.Grep)) > patternLimit {
		return fail("usage", fmt.Sprintf("--grep is longer than %d characters", patternLimit)).with("next", "frostline logs --help")
	}
	return nil
}

// publicLaunch spells every STATE/demoapp-launch path of an answer STATE/launch, as the CLI's emit does: the runner keeps the app
// runs under the first, and users are shown the second, a link to it.
func publicLaunch(o *object, state string) {
	if o == nil {
		return
	}
	internal, public := state+"/demoapp-launch", state+"/launch"
	for key, raw := range o.values {
		raw = bytes.ReplaceAll(raw, []byte(`"`+internal+`"`), []byte(`"`+public+`"`))
		o.values[key] = bytes.ReplaceAll(raw, []byte(internal+"/"), []byte(public+"/"))
	}
}

// denial is the refusal of a read the read gate does not allow, in the CLI's words.
func denial(d *authz.Denial) *failure {
	f := fail(d.Class(), d.Message)
	f.gate = true
	if d.Next != "" && d.Message == authz.FactErrorMessage {
		f.with("next", d.Next)
	}
	return f
}

// denied says a failure is the read gate's refusal.
func (f *failure) denied() bool { return f != nil && (f.gate || f.kind == "permission") }

// record is a session record as the logs verb reads it: the fields it needs, and the record itself.
type record struct {
	Frames model.GuestPath
	AppRun model.GuestPath
	ID     string
	Run    string
	State  string
	Device string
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
	rec := &record{ID: text("id"), Run: text("run"), State: text("state"), Device: text("device"), Frames: model.NewGuestPath(text("frames")),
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

// gate is the read gate: authz.ReadDenial for the device and, when a session record exists, the owner of its run. A Code Mode call
// reads only the device it selected. A refusal is a permission failure; a record the gate could not read is a device failure.
func (l *logsCall) gate(ctx context.Context, device string, rec *record) *failure {
	caller := authz.Caller{Team: l.team, Account: l.account}
	if !caller.Team {
		return nil
	}
	subject := authz.StatusSubject{Device: device}
	if rec != nil {
		subject.HasSession = true
		owner, err := l.runOwner(ctx, rec.Run)
		if err != nil {
			return fail("device-failed", "the run's owner record could not be read; nothing was done")
		}
		subject.RunOwner = owner
	}
	if d := authz.ReadDenial(caller, subject, l.c.RunOwnerOnly, l.Facts); d != nil {
		return denial(d)
	}
	if l.c.RunOwnerOnly && device != l.device {
		return fail("permission", "A code-mode run reads only the selected device and its own run records.")
	}
	return nil
}

// runOwner is the recorded owner of a run folder directly beneath the runs folder, "" for any other path.
func (l *logsCall) runOwner(ctx context.Context, run string) (string, error) {
	if run == "" || path.Dir(path.Clean(run)) != path.Join(l.Logs.StateDir(), "runs") {
		return "", nil
	}
	owner, err := l.Logs.RunOwner(ctx, path.Base(run))
	if err != nil {
		return "", fmt.Errorf("run owner: %w", err)
	}
	return owner, nil
}

// currentSession is the stored record of the device the call reads, with the orphan view a reboot or a dead supervisor needs:
// read_session. alive says its supervisor lives. A device with no record is nil.
func (l *logsCall) currentSession(ctx context.Context) (rec *record, alive bool, f *failure) {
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
	now := float64(l.Clock.Now().UnixNano()) / 1e9
	liveness := l.Logs.Liveness(parsed.PID, parsed.ID)
	alive = status.SupervisorAlive(parsed, liveness, now)
	rec.State, _ = status.EffectiveState(parsed, liveness, alive, now)
	return rec, alive, nil
}

// noSession is live_session's refusal.
func (l *logsCall) noSession(rec *record, alive bool) *failure {
	var raw []byte
	state := ""
	if rec != nil {
		raw, state = rec.raw, rec.State
	}
	message, fields := logs.NoSession(raw, state, alive, l.cmdDevice())
	f := fail("no-session", message)
	have := map[string]bool{}
	for _, field := range fields {
		f.with(field.Key, field.Value)
		have[field.Key] = true
	}
	if !have["state"] {
		f.with("state", nil)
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
func (l *logsCall) live(ctx context.Context) (*object, *failure) {
	a := l.args
	rec, alive, f := l.currentSession(ctx)
	if f != nil {
		return nil, f
	}
	if f := l.gate(ctx, l.device, rec); f != nil {
		return nil, f
	}
	if rec == nil || rec.State == "ended" || rec.State == "failed" || !alive {
		return nil, l.noSession(rec, alive)
	}
	if rec.Frames.IsZero() {
		return nil, fail("no-session", "session has no launch prefix yet").with("state", rec.State)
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
		return l.broker(ctx, rec, dir, name, native, stdout)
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
		return newObject().set("ok", true).set("source", l.Logs.Where(dir, name)).set("lines", []string{}).set("cursor", 0).
			set("read_source", logSource(rec.Run, rec.ID)), nil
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
	if level := deref(a.Level); level != "" {
		rank, known := logs.Level(level)
		if !known {
			return nil, fail("usage", "unknown --level "+level)
		}
		read.Level = rank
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
	if read.Hide { // DOGFOOD-1 #15 (a --cursor read is filtered here; a --tail read was filtered while reading)
		dropped := hidden
		if dropped != 0 {
			out.set("count", countOf(lines)).set("runtime_lines_hidden", dropped).
				set("note", fmt.Sprintf("%d runtime lines (frostline-*, linux-display, darling:) hidden: --all shows them, --grep RE searches them", dropped))
		}
		if got.Hidden != 0 {
			total := got.Hidden + dropped
			out.set("runtime_lines_hidden", total).set("note", fmt.Sprintf(
				"%d runtime lines (frostline-*, linux-display, darling: and their dumps) were skipped: --all shows them, --grep RE searches them", total))
		}
	}
	return out, nil
}

const literalBarNote = `no line matched. This pattern has \| in it, which here means a literal "|": for "a or b" write a|b`

// patternFailure is the refusal of a --grep pattern the dialect does not have.
func patternFailure(err error) *failure {
	var pe *logs.PatternError
	if errors.As(err, &pe) {
		return fail("usage", pe.Message).with("next", pe.Next)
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
	return text
}

// over says the call has read as long as it may, or nobody waits for it any more. A read asks before every line.
func (l *logsCall) over(ctx context.Context) func() bool {
	return func() bool { return ctx.Err() != nil || l.Clock.Now().Sub(l.started).Seconds() > logs.GrepSeconds }
}
