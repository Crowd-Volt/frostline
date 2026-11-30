package report

import (
	"encoding/json"
)

// Row is one row of a run's call record (agent-calls.jsonl): the command line the call ran and what it answered.
type Row struct{ obj *object }

// ParseRow reads one line of the call record; a line that is no JSON object is none.
func ParseRow(line string) (*Row, bool) {
	o, ok := parseObject([]byte(line))
	if !ok {
		return nil, false
	}
	return &Row{obj: o}, true
}

// Verb is the first word of the row's command line, "" when it has none.
func (r *Row) Verb() string {
	raw, ok := r.obj.get("argv")
	if !ok {
		return ""
	}
	argv, ok := stringList(raw)
	if !ok || len(argv) == 0 {
		return ""
	}
	return argv[0]
}

// Result is the row's answer when it is an object.
func (r *Row) Result() (*Result, bool) {
	raw, ok := r.obj.get("result")
	if !ok {
		return nil, false
	}
	o, ok := parseObject(raw)
	if !ok {
		return nil, false
	}
	return &Result{obj: o, raw: raw}, true
}

// ResultCommand is the "cmd" of the row's answer, "" when it has none.
func (r *Row) ResultCommand() string {
	result, ok := r.Result()
	if !ok {
		return ""
	}
	raw, ok := result.obj.get("cmd")
	if !ok {
		return ""
	}
	var s string
	if json.Unmarshal(raw, &s) != nil {
		return string(raw)
	}
	return s
}

// Result is the answer of a call as an object.
type Result struct {
	obj *object
	raw json.RawMessage
}

// Has says the answer has the key.
func (r *Result) Has(key string) bool { _, ok := r.obj.get(key); return ok }

// Raw is the answer as it was written.
func (r *Result) Raw() json.RawMessage { return r.raw }
