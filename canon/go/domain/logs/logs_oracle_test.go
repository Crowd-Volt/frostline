package logs

import (
	"bytes"
	_ "embed"
	"encoding/json"
	"errors"
	"reflect"
	"testing"

	"frostline/domain/redact/redacttest"
)

// testdata/logs_oracle.json is Python's js_log_line and RUNTIME_LINE over generated input (testdata/logs_oracle_gen.py, run from
// canon/stack/tools with OUT set).
//
//go:embed testdata/logs_oracle.json
var oracleJSON []byte

type oracle struct {
	Rows []struct {
		Row     Row      `json:"row"`
		Secrets []string `json:"secrets"`
	} `json:"rows"`
	Want    []json.RawMessage `json:"want"`
	Runtime []struct {
		Line string `json:"line"`
		Want bool   `json:"want"`
	} `json:"runtime"`
}

// keys reads the object's keys in the order they were written.
func keys(t *testing.T, raw []byte) []string {
	t.Helper()
	dec := json.NewDecoder(bytes.NewReader(raw))
	if _, err := dec.Token(); err != nil {
		t.Fatal(err)
	}
	var out []string
	for dec.More() {
		key, err := dec.Token()
		if err != nil {
			t.Fatal(err)
		}
		name, _ := key.(string)
		out = append(out, name)
		var skip json.RawMessage
		if err = dec.Decode(&skip); err != nil {
			t.Fatal(err)
		}
	}
	return out
}

// pythonMore is how many rows hide more than Python's did: the whole scrubber runs on every string of a console row now.
const pythonMore = 54

func TestJSLineHidesAtLeastWhatPythonHides(t *testing.T) {
	var o oracle
	if err := json.Unmarshal(oracleJSON, &o); err != nil {
		t.Fatal(err)
	}
	if len(o.Rows) < 500 {
		t.Fatalf("only %d recorded rows", len(o.Rows))
	}
	failures, more := 0, 0
	for i, c := range o.Rows {
		secrets := make([][]byte, len(c.Secrets))
		for j, s := range c.Secrets {
			secrets[j] = []byte(s)
		}
		got, err := json.Marshal(JSLine(&c.Row, secrets))
		if err != nil {
			t.Fatal(err)
		}
		var gotMap, wantMap map[string]any
		if err = json.Unmarshal(got, &gotMap); err != nil {
			t.Fatalf("case %d: %s: %v", i, got, err)
		}
		if err = json.Unmarshal(o.Want[i], &wantMap); err != nil {
			t.Fatal(err)
		}
		if !reflect.DeepEqual(keys(t, got), keys(t, o.Want[i])) || !redacttest.AtLeast(got, o.Want[i]) {
			failures++
			if failures <= 6 {
				t.Errorf("case %d:\n row  %.400s\n got  %.400s\n want %.400s", i, rowText(&c.Row), got, o.Want[i])
			}
		} else if !reflect.DeepEqual(gotMap, wantMap) {
			more++
		}
	}
	if failures != 0 || more != pythonMore {
		t.Errorf("%d rows show what Python hid; %d hide more than Python's, expected %d", failures, more, pythonMore)
	}
}

func rowText(r *Row) string {
	b, _ := json.Marshal(r)
	return string(b)
}

func TestRuntimeLineEqualsPython(t *testing.T) {
	var o oracle
	if err := json.Unmarshal(oracleJSON, &o); err != nil {
		t.Fatal(err)
	}
	for _, c := range o.Runtime {
		if got := RuntimeLine(c.Line); got != c.Want {
			t.Errorf("%q: runtime line %v, Python says %v", c.Line, got, c.Want)
		}
	}
}

func TestCompileNamesWhatPythonHasAndRE2DoesNot(t *testing.T) {
	for pattern, mention := range map[string]string{"foo(?=bar)": "lookahead", "(?<!x)y": "negative lookbehind", `(a)\1`: "backreference", "a(": "not a valid pattern"} {
		_, err := Compile(pattern)
		var pe *PatternError
		if err == nil || !asPattern(err, &pe) || pe == nil || !bytes.Contains([]byte(pe.Message), []byte(mention)) || pe.Step.IsZero() {
			t.Errorf("%q: %v", pattern, err)
		}
	}
	if rx, err := Compile(`a|b\|c`); err != nil || !rx.MatchString("xb|c") || rx.MatchString("c") {
		t.Errorf("alternation and a literal bar: %v", err)
	}
}

func asPattern(err error, target **PatternError) bool { return errors.As(err, target) }
