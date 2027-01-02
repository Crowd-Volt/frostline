// Package answer is how the front prints the answers of the commands that start, end and describe a device.
//
// They are long: the launch's receipts, mounts and timings. A reader who cuts them must not cut the result, so it stands first; and an
// agent that typed the command itself, asked for no form of the answer, and got no terminal, gets the short one: what it needs for its
// next command, and where the rest is. A script gets every field it ever had, also a script of the agent's: `--json`, `--verbose` and
// FROSTLINE_OUTPUT=json say so for a typed command.
package answer

import (
	"bytes"
	"cmp"
	"encoding/json"
	"io"
	"slices"
	"strings"

	"frostline/api/wire"
	"frostline/domain/nextstep"
)

// goodHead and badHead are the fields that stand first in every form of an answer, of a good one and of a failure.
var (
	goodHead = []string{"ok", "verdict", "state", "message", "app", "device", "session"}                            //nolint:gochecknoglobals // a fixed list
	badHead  = []string{"ok", "error", "message", "why", "next", "hint", "or", "state", "app", "device", "session"} //nolint:gochecknoglobals // a fixed list
)

// bulky are the fields the short form of a good answer leaves out, by command. A field that is not here stays, so that one added
// later (a warning, say) is never lost without a word.
var bulky = map[string][]string{ //nolint:gochecknoglobals // a fixed table
	"up": {"app_cpus", "app_data", "app_seconds", "boot", "cmd", "context", "cpu_budget", "device_type", "disk_free_gb", "exec_host", "lifetime",
		"mcp", "metal", "ms", "ns_prune", "order_record", "phases", "ready_by", "ready_reason", "ready_wait_ms", "recipe", "run", "schema",
		"shared_cache", "storage", "transient_reads", "ui", "warm"},
	"rn up": {"app_cpus", "app_data", "app_seconds", "boot", "cmd", "context", "cpu_budget", "device_type", "disk_free_gb", "exec_host", "forwards",
		"front_log", "keeper_pid", "lifetime", "mcp", "metal", "ms", "ns_prune", "order_record", "phases", "prewarm", "ready_by", "ready_reason",
		"ready_wait_ms", "recipe", "run", "schema", "shared_cache", "storage", "transient_reads", "ui", "warm"},
	"status": {"app_cpus", "app_pid", "background", "boot", "capture", "cmd", "config", "context", "dev", "device_type", "limits", "ms", "profile", "ready_by",
		"run", "runner_park", "runtime_base", "runtime_base_in_use", "schema", "screen", "shared_cache", "supervisor_alive",
		"up_s", "url_schemes", "variant"},
	"down":    {"cmd", "darling_procs_on_host", "down_s", "ms", "reaped", "reason", "schema", "warm_pool"},
	"rn down": {"cmd", "darling_procs_on_host", "down_s", "ms", "reaped", "reason", "schema", "warm_pool"},
	"autopsy": {"artifacts", "cmd", "ms", "redacted", "schema", "schema_version"},
}

// partsOf are the objects of an answer that the short form keeps by a few of their fields: the app by what names it (a command takes
// one of them), the label that `--wait-for` waited for, and how many oddities of which kind a run's files hold. quietWhile are those it
// leaves out while they hold this text: all is well.
var (
	partsOf    = map[string][]string{"app": {"display", "bundle_id", "version"}, "app_ready": {"ok", "label", "ms"}, "anomalies": {"total_seen", "counts_by_kind"}} //nolint:gochecknoglobals // a fixed table
	quietWhile = map[string]string{"shutdown_resources": `"errors":[]`, "frame_budget": `"active":false`, "limits_hit": "0", "rn_session": `"ended"`}               //nolint:gochecknoglobals // a fixed table
)

// newsOfReady are the values of ready_by with which the app's own first screen is not what stands there. The short form then keeps ready_reason,
// the one field that says so.
var newsOfReady = []string{`"js-error"`, `"no-window"`, `"system-alert"`} //nolint:gochecknoglobals // a fixed table

// Writer passes on what one of those commands prints, line by line as it comes (`rn up --attach` answers and goes on), each
// answer in its form.
type Writer struct {
	Out     io.Writer
	command string
	device  wire.DeviceID // the device the command went to
	line    []byte        // the last line so far, still without its end
	short   bool
}

func (a *Writer) Write(data []byte) (int, error) {
	a.line = append(a.line, data...)
	for {
		end := bytes.IndexByte(a.line, '\n')
		if end < 0 {
			return len(data), nil
		}
		if _, err := a.Out.Write(append(a.shown(a.line[:end]), '\n')); err != nil {
			return 0, err //nolint:wrapcheck // the output's own error, as without this writer
		}
		a.line = a.line[end+1:]
	}
}

// Flush passes on a last line without its end.
func (a *Writer) Flush() {
	if len(a.line) > 0 {
		_, _ = a.Out.Write(a.line)
		a.line = nil
	}
}

// For is the writer of the command's answer to out, nil for a command whose answer is printed as it comes. short says that the agent which
// typed the command reads it, and asked for no form.
func For(out io.Writer, tokens []string, device wire.DeviceID, short bool) *Writer {
	if len(tokens) == 0 {
		return nil
	}
	command := ""
	for name := range bulky {
		if words := strings.Fields(name); len(tokens) >= len(words) && slices.Equal(tokens[:len(words)], words) {
			command = name
		}
	}
	if command == "" {
		return nil
	}
	return &Writer{Out: out, command: command, device: device, short: short}
}

// field is one field of an answer, as it was printed.
type field struct {
	name  string
	value json.RawMessage
}

// shown is a line as it is printed: an answer with its result first, and the short form of a good one when the agent typed the command.
// A line that is not one JSON object is shown as it is.
func (a *Writer) shown(line []byte) []byte {
	fields, ok := readFields(line)
	if !ok {
		return slices.Clone(line)
	}
	head := badHead
	if slices.ContainsFunc(fields, func(f field) bool { return f.name == "ok" && string(f.value) == "true" }) {
		head = goodHead
		if a.short {
			fields = a.shorten(fields)
		}
	}
	rank := func(f field) int {
		if i := slices.Index(head, f.name); i >= 0 {
			return i
		}
		return len(head)
	}
	slices.SortStableFunc(fields, func(x, y field) int { return rank(x) - rank(y) })
	return writeFields(fields)
}

// shorten leaves out the bulk and what says nothing (null, an empty text, list or object), and adds the commands that go on from here.
// Every field that stays has its name, place and value of the whole answer.
func (a *Writer) shorten(fields []field) []field {
	bulk := bulky[a.command]
	if slices.ContainsFunc(fields, func(f field) bool { return f.name == "ready_by" && slices.Contains(newsOfReady, string(f.value)) }) {
		bulk = slices.DeleteFunc(slices.Clone(bulk), func(name string) bool { return name == "ready_reason" })
	}
	var short []field
	said := map[string]string{} // the texts among them
	is := map[string]bool{}     // the fields that are true
	var run struct{ Name string }
	for _, f := range fields {
		empty := slices.Contains([]string{"null", `""`, "[]", "{}"}, string(f.value))
		quiet, known := quietWhile[f.name]
		if empty || slices.Contains(bulk, f.name) || known && strings.Contains(string(f.value), quiet) {
			continue
		}
		if names, known := partsOf[f.name]; known {
			f.value = parts(f.value, names)
		}
		is[f.name] = string(f.value) == "true"
		var text string
		if json.Unmarshal(f.value, &text) == nil {
			said[f.name] = text
		} else if f.name == "run" {
			_ = json.Unmarshal(f.value, &run) // another shape names no run, and the answer then no command for the rest
		}
		short = append(short, f)
	}
	add := func(name string, command nextstep.Step) {
		if _, has := said[name]; !has {
			short = append(short, field{name: name, value: encodeText(command.Said("").Next)})
		}
	}
	name := cmp.Or(said["device"], string(a.device), "solo") // solo is the one started without a name
	switch {
	case strings.HasSuffix(a.command, "down"):
		if run := said["session"]; run != "" {
			add("full", nextstep.Frostline("run", "show", run, "--json"))
		}
		return short
	case a.command == "autopsy":
		if run.Name != "" {
			add("full", nextstep.Frostline("autopsy", "--run", run.Name, "--verbose"))
		}
		return short
	case a.command == "status" && said["state"] != "ready":
	default:
		add("next", nextstep.Frostline("--device", name, "look"))
		if a.command == "status" && is["mine"] || a.command != "status" && !is["already"] { // nobody is shown how to end a phone of another
			add("end", nextstep.Frostline("--device", name, "down"))
		}
	}
	add("full", nextstep.Frostline("--device", name, "status", "--verbose"))
	return short
}

// parts is an object with only the fields of these names that say something; any other value as it is.
func parts(value json.RawMessage, names []string) json.RawMessage {
	fields, ok := readFields(value)
	if !ok {
		return value
	}
	return writeFields(slices.DeleteFunc(fields, func(f field) bool { return !slices.Contains(names, f.name) || string(f.value) == "null" }))
}

func encodeText(text string) json.RawMessage {
	var out bytes.Buffer
	enc := json.NewEncoder(&out)
	enc.SetEscapeHTML(false) // a command with & or < is copied as it stands
	_ = enc.Encode(text)
	return bytes.TrimSpace(out.Bytes())
}

// readFields are the fields of the one JSON object that text is, in its order; false for anything else.
func readFields(text []byte) ([]field, bool) {
	dec := json.NewDecoder(bytes.NewReader(text))
	if token, err := dec.Token(); err != nil || token != json.Delim('{') {
		return nil, false
	}
	var fields []field
	for dec.More() {
		name, err := dec.Token()
		text, isText := name.(string)
		if err != nil || !isText {
			return nil, false
		}
		f := field{name: text}
		if dec.Decode(&f.value) != nil {
			return nil, false
		}
		fields = append(fields, f)
	}
	if _, err := dec.Token(); err != nil {
		return nil, false
	}
	_, err := dec.Token()
	return fields, err == io.EOF //nolint:errorlint // the decoder's own end, never wrapped
}

func writeFields(fields []field) []byte {
	out := []byte{'{'}
	for i, f := range fields {
		if i > 0 {
			out = append(out, ',')
		}
		out = append(append(append(out, encodeText(f.name)...), ':'), f.value...)
	}
	return append(out, '}')
}
