package service

import (
	"cmp"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"slices"
	"strings"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/domain/principal"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service/authz"
)

// Class is the public name of a failure: the "error" of the CLI's JSON object. It is the one thing that decides a failure's exit
// status (ExitFor) and, unless the failure says otherwise, its wire code (Class.Code). frostline_core.EXIT is this table.
type Class string

// The classes the core names. A class this table does not list (a step's own, as cleanup-failed or ownership) exits 1.
const (
	ClassUsage        Class = "usage"
	ClassPermission   Class = "permission"
	ClassNoSession    Class = "no-session"
	ClassSession      Class = "session"
	ClassStaleSession Class = "stale-session"
	ClassBusy         Class = "busy"
	ClassFull         Class = "full"
	ClassTimeout      Class = "timeout"
	ClassGone         Class = "gone"
	ClassNotFound     Class = "not-found"
	ClassLaunchFailed Class = "launch-failed"
	ClassDisk         Class = "disk"
	ClassVerify       Class = "verify"
	ClassUnsupported  Class = "unsupported"
	ClassNoFirstFrame Class = "no-first-frame"
	ClassAmbiguous    Class = "ambiguous"
	ClassAudit        Class = "audit"
	ClassExpectation  Class = "expectation"
	ClassStill        Class = "still"
	ClassNoEffect     Class = "no-effect"
	ClassNotNavigated Class = "not-navigated"
	// ClassFailed is a failure of a kind the table gives no exit of its own (exit 1), whatever name it is answered under.
	ClassFailed Class = "failed"
	// ClassFindings is a check that ran and found something wrong (the doctor's machine check).
	ClassFindings          Class = "findings"
	ClassDeviceFailed      Class = "device-failed"
	ClassOutcomeUnknown    Class = "outcome-unknown"
	ClassToolFailed        Class = "tool-failed"
	ClassEvidence          Class = "evidence-unavailable"
	ClassInternal          Class = "internal"
	ClassServiceRestarting Class = "service_restarting"
	// ClassStage is a caller's input the core could not stage (and ClassCallerIO the I/O of handing a call's files over, whose public
	// name is stage before the call's work began and publication after it): the exit of a refused connection.
	ClassStage    Class = "stage"
	ClassCallerIO Class = "caller-io"
	// ClassRefused is a connection or a call the admission table refuses (principal.RefusedExit).
	ClassRefused Class = "refused"
	// ClassInterrupted is a call the caller ended (SIGINT's 130).
	ClassInterrupted Class = "interrupted"
)

type classRow struct {
	code wire.Code
	exit int
}

// classes is every class with an exit status and a wire code of its own. Written once, here.
var classes = map[Class]classRow{ //nolint:gochecknoglobals // a fixed table
	ClassUsage:             {wire.CodeUsage, 2},
	ClassPermission:        {wire.CodeDenied, 2},
	ClassNoSession:         {wire.CodeNoSession, 3},
	ClassSession:           {wire.CodeNoSession, 3},
	ClassStaleSession:      {wire.CodeStaleSession, 3},
	ClassBusy:              {wire.CodeBusy, 4},
	ClassFull:              {wire.CodeBusy, 4},
	ClassTimeout:           {wire.CodeDeadline, 5},
	ClassGone:              {wire.CodeDeviceFailure, 6},
	ClassNotFound:          {wire.CodeDeviceFailure, 7},
	ClassLaunchFailed:      {wire.CodeDeviceFailure, 8},
	ClassDisk:              {wire.CodeDeviceFailure, 9},
	ClassVerify:            {wire.CodeDeviceFailure, 10},
	ClassUnsupported:       {wire.CodeDeviceFailure, 12},
	ClassNoFirstFrame:      {wire.CodeDeviceFailure, 12},
	ClassAmbiguous:         {wire.CodeDeviceFailure, 13},
	ClassAudit:             {wire.CodeDeviceFailure, 14},
	ClassExpectation:       {wire.CodeDeviceFailure, 16},
	ClassStill:             {wire.CodeDeviceFailure, 17},
	ClassNoEffect:          {wire.CodeDeviceFailure, 18},
	ClassNotNavigated:      {wire.CodeDeviceFailure, 15},
	ClassFailed:            {wire.CodeDeviceFailure, 1},
	ClassFindings:          {wire.CodeDeviceFailure, 1},
	ClassDeviceFailed:      {wire.CodeDeviceFailure, 20},
	ClassOutcomeUnknown:    {wire.CodeOutcomeUnknown, 20},
	ClassToolFailed:        {wire.CodeDeviceFailure, 21},
	ClassEvidence:          {wire.CodeEvidenceUnavailable, 21},
	ClassInternal:          {wire.CodeDeviceFailure, 22},
	ClassServiceRestarting: {wire.CodeServiceRestarting, 22},
	ClassStage:             {wire.CodeUsage, 125},
	ClassCallerIO:          {wire.CodeDeviceFailure, principal.RefusedExit},
	ClassRefused:           {wire.CodeDenied, principal.RefusedExit},
	ClassInterrupted:       {wire.CodeDeviceFailure, 130},
}

// Classes are the classes of the table, sorted: every public error name a failure answers under is one of them or a name a class
// answers under (Failure.Name).
func Classes() []Class {
	out := make([]Class, 0, len(classes))
	for c := range classes {
		out = append(out, c)
	}
	slices.Sort(out)
	return out
}

// ExitFor is the exit status of a failure class. It is the only place an exit status is chosen for a failure: a handler names a
// class, never a number.
func ExitFor(c Class) int {
	if row, ok := classes[c]; ok {
		return row.exit
	}
	return 1
}

// Code is the wire code a class answers with: device_failure for a class the table does not name.
func (c Class) Code() wire.Code {
	if row, ok := classes[c]; ok {
		return row.code
	}
	return wire.CodeDeviceFailure
}

// ClassOf is the class of a wire code, for a failure the core words in a code (and for a code a transport hands back).
func ClassOf(code wire.Code) Class {
	switch code {
	case wire.CodeUsage:
		return ClassUsage
	case wire.CodeDenied:
		return ClassPermission
	case wire.CodeNoSession:
		return ClassNoSession
	case wire.CodeStaleSession:
		return ClassStaleSession
	case wire.CodeBusy:
		return ClassBusy
	case wire.CodeDeadline:
		return ClassTimeout
	case wire.CodeDeviceFailure:
		return ClassDeviceFailed
	case wire.CodeOutcomeUnknown:
		return ClassOutcomeUnknown
	case wire.CodeEvidenceUnavailable:
		return ClassEvidence
	case wire.CodeServiceRestarting:
		return ClassServiceRestarting
	}
	return ClassInternal
}

// Failure is the one shape of a failed call: what a verb refuses, fails or reports as wrong, in the words the CLI says it. A verb
// builds one (Fail, FailWith) and either answers it (Reply: it prints the CLI's object or lines and carries the typed error) or
// returns it as the handler's error (the pipeline prints it when nothing was said). Its exit status is ExitFor(Class), nothing else.
type Failure struct {
	// Human, when set, are the lines a person reads instead of the standard sentence, why and next step (a verb with more to say).
	Human func(status.Marks) []string
	// Fields are the keys of the CLI's object beside ok, cmd, error, message and next.
	Fields map[string]json.RawMessage
	// MS is how long the call took, when the failure says (the "ms" of the object).
	MS *float64
	// Cmd is the verb the object names, when it is not the call's.
	Cmd string
	// Name is the public error name when it is not the class's own (a caller I/O failure is named stage or publication).
	Name    string
	Message string
	// Step is the way on: a command, other commands, words for a person. It names no phone: For puts in the one of the call, and Reply and the
	// pipeline call it. A failure that is printed another way calls it first.
	Step nextstep.Step
	// Next is the way on in the old form, one string, for the callers that build no Step yet. A Step wins over it.
	Next string
	// Why is what the human lines add under the sentence when the message does not say it.
	Why string
	// Phase is the typed error's phase, when the failure names one.
	Phase  string
	Code   wire.Code
	Class  Class
	Effect wire.Effect
	// After is what a human reads below the sentence of a terse failure: the lines of a probe that did not pass.
	After []string
	// Data is the typed error's data when a protocol of its own fixes it (the _session store's transition): the object the CLI prints otherwise.
	Data json.RawMessage
	// Body is the object the CLI prints when it is not the standard one (a probe's own result).
	Body json.RawMessage
	// Started says the call had begun to act when it failed.
	Started bool
	// AsObject is a refusal the CLI prints as its object in every output mode (a call that names no device when it must).
	AsObject bool
	// OnStdout puts the words for a person on stdout, where the input verbs of the releases so far answered: a caller that reads one stream has them.
	OnStdout bool
	// written says that say wrote the way on: a Step's own commands, or those of an answer that was checked before.
	written bool
}

// For writes the failure's step for the device of the call it answers ("" when the call named none).
func (f *Failure) For(device wire.DeviceID) *Failure {
	switch {
	case !f.Step.IsZero():
		f.say(f.Step.Said(string(device)))
		f.Step = nextstep.Step{}
	case !f.written:
		f.say(f.Said().On(string(device)))
	}
	return f
}

// say sets the way on as the answer carries it.
func (f *Failure) say(said nextstep.Said) {
	f.Next, f.written = said.Next, true
	for _, key := range []string{"next", "hint", "or"} {
		delete(f.Fields, key)
	}
	if said.Hint != "" {
		f.SetText("hint", said.Hint)
	}
	if len(said.Or) != 0 {
		_ = f.WithStrings("or", said.Or)
	}
}

// Said is the way on as the answer carries it, whichever way it was given. What the old form holds is somebody's text: only a command stays one.
func (f *Failure) Said() nextstep.Said {
	if !f.Step.IsZero() {
		return f.Step.Said("")
	}
	said := nextstep.Said{Next: cmp.Or(f.Text("next"), f.Next), Hint: f.Text("hint")}
	if raw, ok := f.Fields["or"]; ok {
		_ = json.Unmarshal(raw, &said.Or)
	}
	if !f.written {
		return said.Checked()
	}
	return said
}

// named is the typed error of an outcome with the phone of its call in the commands of its data. A reply that is built from an error alone (a
// caller's file that could not be written, a command that did not start) does not know the phone; the call does. A command that names a phone, and
// one about none, stay as they are.
func named(e *wire.Error, device wire.DeviceID) *wire.Error {
	var data map[string]json.RawMessage
	if e == nil || device == "" || json.Unmarshal(e.Data, &data) != nil || data == nil {
		return e
	}
	var said nextstep.Said
	_ = json.Unmarshal(data["next"], &said.Next) // absent, or a word of a protocol of its own
	_ = json.Unmarshal(data["or"], &said.Or)
	on := said.On(string(device))
	if on.Next == said.Next && slices.Equal(on.Or, said.Or) {
		return e
	}
	if on.Next != "" {
		data["next"] = rawOf(on.Next)
	}
	if len(on.Or) != 0 {
		data["or"] = rawOf(on.Or)
	}
	out := *e
	out.Data, _ = json.Marshal(data) //nolint:errchkjson // it was read as JSON
	return &out
}

// WithStep gives the failure its way on, for a chain.
func (f *Failure) WithStep(step nextstep.Step) *Failure {
	f.Step = step
	return f
}

// Default gives a failure that names no way on the step of its kind.
func (f *Failure) Default(step nextstep.Step) {
	if f.Said().IsZero() {
		f.Step = step
	}
}

// Fail is a failure of a class, with the wire code the class answers with.
func Fail(class Class, message string) *Failure {
	return &Failure{Class: class, Code: class.Code(), Message: message, Effect: wire.EffectNone}
}

// FailCode is a failure worded in a wire code: the class is the code's own.
func FailCode(code wire.Code, message string) *Failure {
	return &Failure{Class: ClassOf(code), Code: code, Message: message, Effect: wire.EffectNone}
}

// stepClasses are the classes a launch's step answers with (frostline_core.EXIT as the launch verbs always used it).
var stepClasses = []Class{ClassUsage, ClassPermission, ClassNoSession, ClassSession, ClassBusy, ClassFull, ClassTimeout, ClassGone, ClassNotFound, //nolint:gochecknoglobals // a fixed list
	ClassLaunchFailed, ClassDisk, ClassVerify, ClassUnsupported, ClassNoFirstFrame, ClassStill, ClassStage, ClassDeviceFailed, ClassToolFailed, ClassInternal}

// StepFailure is a refusal a device step or a verb's own words name by a string: a class of the table when it is one a launch answers
// with, else a failure of no class of its own (exit 1) answered under that name. A string a step makes up never reaches another
// class's exit.
func StepFailure(name, message string) *Failure {
	for _, class := range stepClasses {
		if name == string(class) {
			return Fail(class, message)
		}
	}
	f := Fail(ClassFailed, message)
	f.Name = name
	return f
}

// DenialFailure is an authz refusal as a failure: permission. Its way on is the caller's to give (Denied.Step).
func DenialFailure(d *authz.Denial) *Failure {
	return Fail(ClassPermission, d.Message)
}

// Error is the message the caller reads, as the CLI says it (the class is named by the object, not the text).
func (f *Failure) Error() string { return f.Message }

// With sets one key of the object, given as the JSON it holds, and returns the failure.
func (f *Failure) With(key string, raw json.RawMessage) *Failure {
	if f.Fields == nil {
		f.Fields = map[string]json.RawMessage{}
	}
	f.Fields[key] = raw
	return f
}

// Set is With for a statement: it sets the key and returns nothing.
func (f *Failure) Set(key string, raw json.RawMessage) { _ = f.With(key, raw) }

// SetText is WithText for a statement.
func (f *Failure) SetText(key, text string) { _ = f.WithText(key, text) }

// SetInt is WithInt for a statement.
func (f *Failure) SetInt(key string, n int64) { _ = f.WithInt(key, n) }

// SetMS is Took for a statement.
func (f *Failure) SetMS(ms float64) { _ = f.Took(ms) }

// WithText sets a string key of the object.
func (f *Failure) WithText(key, text string) *Failure { return f.With(key, rawOf(text)) }

// WithInt sets a number key of the object.
func (f *Failure) WithInt(key string, n int64) *Failure { return f.With(key, rawOf(n)) }

// WithStrings sets a list key of the object.
func (f *Failure) WithStrings(key string, items []string) *Failure { return f.With(key, rawOf(items)) }

// WithInts sets a list of numbers as a key of the object.
func (f *Failure) WithInts(key string, items []int64) *Failure { return f.With(key, rawOf(items)) }

// rawOf is the JSON of a value the failure's own helpers hold (text, numbers and lists of them: nothing that cannot encode).
func rawOf[T string | int64 | []string | []int64](v T) json.RawMessage {
	raw, err := json.Marshal(v)
	if err != nil {
		return json.RawMessage("null")
	}
	return raw
}

// Text is a string key of the object ("" when it holds none).
func (f *Failure) Text(key string) string {
	var out string
	if raw, ok := f.Fields[key]; ok {
		_ = json.Unmarshal(raw, &out)
	}
	return out
}

// Took sets the call's time, in milliseconds to one decimal.
func (f *Failure) Took(ms float64) *Failure {
	ms = float64(int64(ms*10+0.5)) / 10
	f.MS = &ms
	return f
}

// Public is the public error name: the class's own unless the failure answers under another.
func (f *Failure) Public() string { return f.name() }

// name is the public error name.
func (f *Failure) name() string {
	switch {
	case f.Name != "":
		return f.Name
	case f.Class == "":
		return string(ClassFailed) // a failure always answers under a class of the table, whatever built it
	}
	return string(f.Class)
}

// Object is the CLI's JSON object of the failure: ok false, the verb, the error name, the message, the next step and the fields.
func (f *Failure) Object(cmd string) map[string]json.RawMessage {
	obj := make(map[string]json.RawMessage, len(f.Fields)+6)
	set := func(k string, v any) { raw, _ := json.Marshal(v); obj[k] = raw }
	set("ok", false)
	set("cmd", cmd)
	if f.name() != "" {
		set("error", f.name())
	}
	set("message", f.Message)
	if f.MS != nil {
		set("ms", *f.MS)
	}
	for k, v := range f.Fields {
		obj[k] = v
	}
	said := f.Said()
	if said.Next != "" {
		set("next", said.Next)
	}
	if said.Hint != "" {
		set("hint", said.Hint)
	}
	if len(said.Or) != 0 {
		set("or", said.Or)
	}
	return obj
}

// Lines are the human words of the failure: the sentence, why when the message does not say it, the next step.
func (f *Failure) Lines(m status.Marks) []string {
	if f.Human != nil {
		return f.Human(m)
	}
	return FailureLines(m, f.Message, f.Why, f.Said())
}

// FailureLines is frostline_human.failure: the sentence, why when the message does not say it, and the next step.
func FailureLines(m status.Marks, message, why string, next nextstep.Said) []string {
	text := strings.TrimSpace(message)
	if text == "" {
		text = "Something went wrong"
	}
	text = capital(text)
	if !strings.HasSuffix(text, ".") && !strings.HasSuffix(text, "?") && !strings.HasSuffix(text, "!") && !strings.HasSuffix(text, ")") {
		text += "."
	}
	lines := []string{m.Fail + " " + text}
	if why != "" && !strings.Contains(message, strings.TrimSuffix(why, ".")) {
		lines = append(lines, "  "+why)
	}
	return append(lines, next.Lines()...)
}

// Printed is the object the CLI prints for the failure: its own body, else the standard object of the verb cmd. A body that
// says no message of its own carries the failure's: every failed answer says why (canary b29b0da07, `type --via hid`: a
// verify answer printed its check and no message).
func (f *Failure) Printed(cmd string) json.RawMessage {
	if f.Body != nil {
		return withMessage(f.Body, f.Message)
	}
	body, err := json.Marshal(f.Object(cmd))
	if err != nil {
		return nil
	}
	return body
}

// withMessage is the object BODY with "message": MESSAGE when its own message is missing or blank. A body that is no object, or
// a blank MESSAGE, stays as it is. A missing message goes last, so the body keeps its order.
func withMessage(body json.RawMessage, message string) json.RawMessage {
	var obj map[string]json.RawMessage
	if strings.TrimSpace(message) == "" || json.Unmarshal(body, &obj) != nil || obj == nil {
		return body
	}
	var said string
	raw, has := obj["message"]
	if has && json.Unmarshal(raw, &said) == nil && strings.TrimSpace(said) != "" {
		return body
	}
	text, err := json.Marshal(message)
	if err != nil {
		return body
	}
	if has {
		obj["message"] = text
		out, err := json.Marshal(obj)
		if err != nil {
			return body
		}
		return out
	}
	open := strings.TrimRight(string(body), " \t\r\n")
	open = strings.TrimSuffix(open, "}")
	if len(obj) != 0 {
		open += ","
	}
	return json.RawMessage(open + `"message":` + string(text) + "}")
}

// Reply answers the call with the failure: the CLI's one JSON object on stdout (the human lines on stderr), then the reply that
// carries the exit of its class, the typed error and the call-log row (what the CLI printed). A typed caller reads the error and
// is told nothing on the streams.
func (f *Failure) Reply(c *Request, marks status.Marks) Reply {
	cmd := f.Cmd
	if cmd == "" {
		cmd = string(c.Verb)
	}
	body := f.For(c.Device).Printed(cmd)
	if c.Reply != wire.ReplyTyped {
		out, text := c.Stdout, string(body)+"\n"
		if c.Output != wire.OutputJSON && !f.AsObject {
			text = strings.Join(f.Lines(marks), "\n") + "\n"
			if !f.OnStdout {
				out = c.Stderr
			}
		}
		if out != nil {
			_, _ = fmt.Fprint(out, text)
		}
	}
	data := f.Data
	if data == nil {
		data = body
	}
	return Reply{Code: ExitFor(f.Class), Started: f.Started, Row: body, Err: f.wire(data)}
}

// Wire is the typed error of the failure, for a reply the pipeline prints when nothing was said: its data names the error and the
// next step where the code alone would not.
func (f *Failure) Wire() *wire.Error {
	data := f.Data
	if data == nil && (f.name() != string(ClassOf(f.Code)) || !f.Said().IsZero() || len(f.Fields) != 0) {
		data, _ = json.Marshal(f.detail())
	}
	return f.wire(data)
}

func (f *Failure) wire(data json.RawMessage) *wire.Error {
	effect := f.Effect
	if effect == "" {
		effect = wire.EffectNone
	}
	return &wire.Error{Code: f.Code, Message: f.Message, Phase: f.Phase, Effect: effect, Data: data}
}

// RefusedFailure is a connection or a call the admission table refuses: named permission, exiting principal.RefusedExit.
func RefusedFailure() *Failure {
	f := Fail(ClassRefused, principal.RefusedMessage)
	f.Name = string(ClassPermission)
	return f
}

// Interrupted is the reply of a call the caller ended before its work began: the exit of an interrupt, no answer to print (the
// pipeline reports it).
func Interrupted() Reply { return Reply{Code: ExitFor(ClassInterrupted)} }

// Outcome is the reply of a failure the pipeline prints (the handler's error, or a reply built without the call's streams).
func (f *Failure) Outcome() Reply {
	return Reply{Code: ExitFor(f.Class), Started: f.Started, Err: f.Wire()}
}

// CoreLog is where an account reads the full detail of a failure its answer only names: its own core's log, in its journal.
const CoreLog = "journalctl --user -u frostline-core -n 50"

// InCoreLog are the words of a hint that say where the detail of such a failure is.
const InCoreLog = "the detail is in your core's log: " + CoreLog

// Cause is what failed in verb's call, in words that name no private folder: a *ports.PrivateError's What, else fallback. The full
// error, whose detail can name the core's private folders, goes to the core's own log (CoreLog) only.
func Cause(verb string, err error, fallback string) string {
	slog.Warn(verb+": the host's part failed", "err", err)
	var named *ports.PrivateError
	if errors.As(err, &named) {
		return named.What
	}
	return fallback
}

// WhyHostBusy is the `why` of a call that never began for what another device was doing at that moment (ports.HostBusy): the same
// call may be let through a little later. A suite of flows reads it (cli/suite).
const WhyHostBusy = "host-busy"

// NotStarted is the answer of a call whose command could not be started: nothing ran, and the answer says why (a
// *ports.PrivateError's What, else the error's text) and what to do, not only stderr (canary-r22: `test flow` answered "test ended
// with exit 22 and no answer" under 8 devices). The full error is the core's log's, and the next step says where that is.
func NotStarted(err error) Reply {
	f := Fail(ClassInternal, "could not start the command: "+Cause("command", err, err.Error()))
	f.Effect = wire.EffectNone
	if busy := (*ports.HostBusy)(nil); errors.As(err, &busy) {
		f.SetText("why", WhyHostBusy)
	}
	f.Step = nextstep.Frostline("status").Or(nextstep.Frostline("doctor")).
		Hint("nothing ran: try again. status shows what is running, and doctor checks the machine if it repeats; " + InCoreLog)
	return f.Outcome()
}

// detail is what the typed error's data says of the failure when the handler printed nothing: the public name, the next step and the
// few members a read's failure adds (the pipeline's answer prints them).
func (f *Failure) detail() FailureDetail {
	said := f.Said()
	d := FailureDetail{Error: f.name(), Next: said.Next, Hint: said.Hint, Or: said.Or, ReadState: f.Text("read_state"), Why: f.Text("why")}
	for key, into := range map[string]**int64{"queued_ms": &d.QueuedMS, "waited_ms": &d.WaitedMS} {
		var n int64
		if raw, ok := f.Fields[key]; ok && json.Unmarshal(raw, &n) == nil {
			*into = &n
		}
	}
	return d
}

// FailureOf is the failure a typed error carries, read back from its data: the inverse of Wire, for an outcome whose caller prints it.
func FailureOf(verb wire.VerbName, e *wire.Error) *Failure {
	_, detail := failureReply(verb, e, nextstep.Said{})
	name := string(ClassOf(e.Code))
	f := &Failure{Class: ClassOf(e.Code), Code: e.Code, Message: e.Message, Effect: e.Effect, Phase: e.Phase}
	f.say(nextstep.Said{Next: detail.Next, Hint: detail.Hint, Or: detail.Or})
	if detail.Error != "" && detail.Error != name {
		f.Name = detail.Error
	}
	for key, text := range map[string]string{"why": detail.Why, "read_state": detail.ReadState} {
		if text != "" {
			f.SetText(key, text)
		}
	}
	if detail.QueuedMS != nil {
		f.SetInt("queued_ms", *detail.QueuedMS)
	}
	if detail.WaitedMS != nil {
		f.SetInt("waited_ms", *detail.WaitedMS)
	}
	return f
}
