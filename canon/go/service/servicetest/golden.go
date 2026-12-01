// Package servicetest is what the tests of the verb families share: the golden record of a family's refusals.
package servicetest

import (
	"bytes"
	"encoding/json"
	"flag"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/service"
)

var update = flag.Bool("update-failure-golden", false, "rewrite a family's testdata/failure_golden.json from the code as it is") //nolint:gochecknoglobals // a test flag

// Answer is what one refusal said: the streams, the exit, the wire error and the call-log row.
type Answer struct {
	Name    string          `json:"name"`
	Stdout  string          `json:"stdout"`
	Stderr  string          `json:"stderr"`
	Wire    string          `json:"wire_code"`
	Message string          `json:"wire_message"`
	Effect  string          `json:"wire_effect"`
	Row     string          `json:"row"`
	Data    json.RawMessage `json:"wire_data"`
	Code    int             `json:"exit"`
	Started bool            `json:"started"`
}

// Golden collects the answers of a family's refusals and compares them with the record kept in testdata.
type Golden struct {
	t    *testing.T
	list []Answer
	// WallClock zeroes the "ms" of an object: the family times its answers on the wall clock, which a test cannot fix.
	WallClock bool
}

// NewGolden starts a collection for t.
func NewGolden(t *testing.T) *Golden { t.Helper(); return &Golden{t: t} }

// Run makes a call in the given output mode, lets run answer it and records what it said under name.
func (g *Golden) Run(name string, mode wire.OutputMode, run func(c *service.Request) service.Reply) {
	var out, errOut bytes.Buffer
	c := &service.Request{Output: mode, Stdout: &out, Stderr: &errOut, Reply: wire.ReplyText}
	reply := run(c)
	got := Answer{Name: name + "/" + string(mode), Stdout: g.lines(out.String()), Stderr: g.lines(errOut.String()), Code: reply.Code, Started: reply.Started,
		Row: g.canonical(string(reply.Row))}
	if reply.Err != nil {
		got.Wire, got.Message, got.Effect = string(reply.Err.Code), reply.Err.Message, string(reply.Err.Effect)
		if len(reply.Err.Data) != 0 {
			got.Data = json.RawMessage(g.canonical(string(reply.Err.Data)))
		}
	}
	g.list = append(g.list, got)
}

// canonical is a JSON text with its keys in one order and its numbers as numbers: the contract of an answer is its object, not the
// order its keys were written in (nor "12.0" against "12"). Text that is not JSON is returned as it is.
func (g *Golden) canonical(text string) string {
	var v any
	if text == "" || json.Unmarshal([]byte(text), &v) != nil {
		return text
	}
	if m, ok := v.(map[string]any); ok && g.WallClock {
		if _, has := m["ms"]; has {
			m["ms"] = 0
		}
	}
	out, err := json.Marshal(v)
	if err != nil {
		return text
	}
	return string(out)
}

// lines is canonical for each line of a stream.
func (g *Golden) lines(stream string) string {
	parts := strings.Split(stream, "\n")
	for i, p := range parts {
		parts[i] = g.canonical(p)
	}
	return strings.Join(parts, "\n")
}

// Both records the answer in the JSON mode and in the human one.
func (g *Golden) Both(name string, run func(c *service.Request) service.Reply) {
	g.Run(name, wire.OutputJSON, run)
	g.Run(name, wire.OutputHuman, run)
}

// Check compares the collection with testdata/file (or rewrites it with -update-failure-golden).
func (g *Golden) Check(file string) {
	g.t.Helper()
	got, err := json.MarshalIndent(g.list, "", " ")
	if err != nil {
		g.t.Fatal(err)
	}
	path := filepath.Join("testdata", file)
	if *update {
		if err = os.MkdirAll("testdata", 0o750); err != nil {
			g.t.Fatal(err)
		}
		if err = os.WriteFile(path, append(got, '\n'), 0o600); err != nil {
			g.t.Fatal(err)
		}
		return
	}
	want, err := os.ReadFile(path) //nolint:gosec // a fixed testdata name
	if err != nil {
		g.t.Fatal(err)
	}
	if !bytes.Equal(bytes.TrimSpace(want), got) {
		g.t.Fatalf("a refusal answers differently from %s (rerun with -update-failure-golden and read the git diff):\n%s", file, firstDifference(want, got))
	}
}

// firstDifference names the first answer that differs, so a failure says which refusal changed.
func firstDifference(want, got []byte) string {
	var a, b []Answer
	if json.Unmarshal(want, &a) != nil || json.Unmarshal(got, &b) != nil {
		return string(got)
	}
	for i := 0; i < len(a) && i < len(b); i++ {
		x, _ := json.Marshal(a[i])
		y, _ := json.Marshal(b[i])
		if !bytes.Equal(x, y) {
			return "want " + string(x) + "\n got " + string(y)
		}
	}
	return "the records differ only in their layout"
}
