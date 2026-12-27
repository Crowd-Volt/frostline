// Package calllog keeps the runs' call records, agent-calls.jsonl: what run list, run show, report and autopsy read to say
// what was done to a device. Its rows are the ones the Python CLI's transcript writes for the verbs it serves.
package calllog

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"math"
	"slices"
	"strings"
	"time"

	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
)

// Row is one call, as it is handed to Record. It is written as one line, {"t":…,"argv":[…],"result":{…}}.
type Row struct {
	// Pin, when set, is asked once the run the row goes to is resolved and its folder held open, before the row is written: false
	// drops the row. The service answers false once the call has let its device go, so a late row can only land in the run that
	// was the call's own while it ran, never in one a later `up` made.
	Pin func() bool
	// Began is when the call started: the line's t.
	Began time.Time
	// Device names the device whose session's run takes the row; empty is the box's single session.
	Device model.DeviceID
	// Result is the call's reply object, a failure's too.
	Result json.RawMessage
	// Argv is the verb, then its canonical arguments.
	Argv []string
	// By is who made the call, for the live feed only (the record's line keeps Python's keys): ByAgent for an agent session's
	// call (wire.Call.RunOwnerOnly, the caller the hold refuses), ByPerson for the rest (a shell, a page's controls).
	By string
	// status is "held" on the live feed's row of an agent's call a person's hold refused (Log.Held): it never ran.
	status string
	// hidden is the result's members the log leaves out (a clipboard's text).
	hidden []string
	// Took is how long the call ran: the result's ms, when it carries none of its own.
	Took time.Duration
}

// Who made a call (Row.By).
const (
	ByAgent  = "agent"
	ByPerson = "person"
)

// Runs holds the runs' record files. RecordCall adds the line that line builds, without its newline, from the session's
// time scale to the run of device's session; a device with no run has none. pin (nil: always) is asked once that run's folder
// is held open, before the write; false drops the row (Row.Pin).
type Runs interface {
	RecordCall(ctx context.Context, device model.DeviceID, line func(model.TimeScale) []byte, pin func() bool) error
}

// Log writes the call records into Runs, and hands each to the watchers of its device.
type Log struct {
	runs Runs
	feed *Feed
}

// New returns the call log kept in runs.
func New(runs Runs) *Log { return &Log{runs: runs, feed: NewFeed()} }

// Held sends device's watchers the row of an agent's call a person's hold refused (why: its error's name) before it ran: the
// verb's words, never its arguments (a typed text), by agent, with status held, so the page shows that the agent tried and was
// held. The run's record (agent-calls.jsonl) keeps the calls that ran, so it never gets this row.
func (l *Log) Held(device model.DeviceID, verb, why string, at time.Time) {
	//nolint:govet // the keys keep the order a failure's row has
	result, err := json.Marshal(struct {
		Cmd   string `json:"cmd"`
		OK    bool   `json:"ok"`
		Error string `json:"error"`
	}{verb, false, why})
	if err != nil {
		return
	}
	l.feed.publish(&Row{Device: device, Argv: strings.Fields(verb), Result: result, Began: at, By: ByAgent, status: "held"})
}

// Watch returns the rows of device's calls from now on, as the log keeps them (Feed.Watch).
func (l *Log) Watch(device model.DeviceID) (rows <-chan []byte, stop func()) {
	return l.feed.Watch(device)
}

// Record adds row to the run of its device's session. As in Python, status is not kept; neither are the core's own verbs
// (_blob, _owner). The command lines of flow, open-url, push, clipboard and net calls are never kept (a flow's carries environment values, and a URL
// can carry a token), nor are a result's private members, the ones with a leading underscore (the broker's raw frame).
func (l *Log) Record(ctx context.Context, row *Row) error {
	if len(row.Argv) == 0 {
		return nil
	}
	verb := row.Argv[0]
	if verb == "status" || strings.HasPrefix(verb, "_") {
		return nil
	}
	kept := *row
	// a link may carry a secret, a flow's own words (paths, secrets files) are private and a push payload is the app's user data:
	// only the verb's words are kept
	if (verb == "device" && len(row.Argv) > 1 && (row.Argv[1] == "open-url" || row.Argv[1] == "push")) ||
		(verb == "test" && len(row.Argv) > 1 && row.Argv[1] == "flow") {
		kept.Argv = row.Argv[:2]
	}
	if verb == "type" {
		kept.Argv = withoutSecret(row.Argv)
	}
	// the clipboard holds the user's data, both ways: neither the text put there nor the text read back is kept
	if verb == "device" && len(row.Argv) > 1 && row.Argv[1] == "clipboard" {
		kept.Argv, kept.hidden = row.Argv[:2], []string{"text"}
	}
	// the app's calls are its user's data, and a fake is what its server would say: neither an address nor a body is kept
	if verb == "net" && len(row.Argv) > 1 && (row.Argv[1] == "calls" || row.Argv[1] == "fake" || row.Argv[1] == "clear") {
		kept.Argv, kept.hidden = row.Argv[:2], []string{"calls", "call", "fakes", "cleared", "unmet", "not_seen", "hidden", "for", "gives", "message"}
	}
	// a person's give-back note is their free text (it may hold what they typed for the agent: a code, an address): neither the
	// release's words nor the ask's answer keeps it, so no watcher (a watch-only link too) and no run record sees it
	if verb == "device" && len(row.Argv) > 1 && row.Argv[1] == "release" {
		kept.Argv = row.Argv[:2]
	}
	if verb == "device" && len(row.Argv) > 1 && row.Argv[1] == "ask" {
		kept.hidden = []string{"note"}
	}
	// the live feed gets the row only once its run has taken it (the pin answered true), so a late row of a call that already let
	// its device go never reaches the watchers of the device's next run. A device with no run keeps no row, and its watchers
	// still get it, under the same test (Row.Pin) when the call ends.
	asked := false
	pin := func() bool {
		asked = true
		if row.Pin != nil && !row.Pin() {
			return false
		}
		l.feed.publish(&kept)
		return true
	}
	if err := l.runs.RecordCall(ctx, kept.Device, kept.line, pin); err != nil {
		return fmt.Errorf("record %s call: %w", verb, err)
	}
	if !asked && (row.Pin == nil || row.Pin()) {
		l.feed.publish(&kept)
	}
	return nil
}

// withoutSecret is a `type --secret` line without its words that are not options or refs: the secret comes on stdin, and a
// caller who put it on the line was refused, so the log must not keep it either. The core's canonical argv attaches every
// option's value (--into=NAME).
func withoutSecret(argv []string) []string {
	if !slices.Contains(argv, "--secret") {
		return argv
	}
	out := []string{argv[0]}
	options := true // until --, after which every word is a text, whatever it looks like
	for _, word := range argv[1:] {
		if options && strings.HasPrefix(word, "--") || locator.IsReference(word) {
			out = append(out, word)
		}
		options = options && word != "--"
	}
	return out
}

// line is the row's agent-calls.jsonl line, without its newline, or nil when its result is not one JSON object.
func (r *Row) line(scale model.TimeScale) []byte { return r.encode(scale, "", "") }

// encode is the row's line, and by and status (when not empty) after its result: the live feed's row says who made the call,
// and that it was held.
func (r *Row) encode(scale model.TimeScale, by, status string) []byte {
	result := r.result(scale)
	if result == nil {
		return nil
	}
	var line bytes.Buffer
	encoder := json.NewEncoder(&line)
	encoder.SetEscapeHTML(false)
	//nolint:govet // the keys keep the order Python writes them in
	if encoder.Encode(struct {
		T      observe.PyFloat `json:"t"`
		Argv   []string        `json:"argv"`
		Result json.RawMessage `json:"result"`
		By     string          `json:"by,omitempty"`
		Status string          `json:"status,omitempty"`
	}{observe.PyFloat(math.Round(float64(r.Began.UnixNano())/1e6) / 1e3), r.Argv, result, by, status}) != nil {
		return nil
	}
	return bytes.TrimRight(line.Bytes(), "\n")
}

// maxLoggedPicture is the longest inline picture, as JSON, a row keeps: a presented 1x frame is under it.
const maxLoggedPicture = 1 << 20

// result is the reply object as the log keeps it, its keys in order: the private members are left out, ms is added when
// the reply has none, and a scaled device's reply also says its time on the app's clock, as Python's emit does.
func (r *Row) result(scale model.TimeScale) json.RawMessage {
	decoder := json.NewDecoder(bytes.NewReader(r.Result))
	if open, err := decoder.Token(); err != nil || open != json.Delim('{') {
		return nil
	}
	var kept bytes.Buffer
	kept.WriteByte('{')
	add := func(key string, value []byte) {
		if kept.Len() > 1 {
			kept.WriteByte(',')
		}
		name, _ := json.Marshal(key)
		kept.Write(name)
		kept.WriteByte(':')
		kept.Write(value)
	}
	seen := map[string]json.RawMessage{}
	for decoder.More() {
		token, err := decoder.Token()
		key, ok := token.(string)
		var value json.RawMessage
		if err != nil || !ok || decoder.Decode(&value) != nil {
			return nil
		}
		// A 3x picture is megabytes: it would rotate the run's earlier calls out of the log, which keeps the reply without it.
		if strings.HasPrefix(key, "_") || slices.Contains(r.hidden, key) || (key == "png_b64" || key == "image_b64") && len(value) > maxLoggedPicture {
			continue
		}
		seen[key] = value
		add(key, value)
	}
	tenths := func(v float64) []byte {
		text, _ := json.Marshal(observe.PyFloat(math.Round(v*10) / 10))
		return text
	}
	ms := float64(r.Took) / float64(time.Millisecond)
	if value, ok := seen["ms"]; !ok {
		add("ms", tenths(ms))
	} else if own := 0.0; json.Unmarshal(value, &own) == nil {
		ms = own
	}
	if n := float64(scale); n > 1 {
		if _, ok := seen["app_ms"]; !ok {
			add("app_ms", tenths(ms/n))
		}
		if _, ok := seen["time_scale"]; !ok {
			text, _ := json.Marshal(scale)
			add("time_scale", text)
		}
	}
	kept.WriteByte('}')
	return kept.Bytes()
}
