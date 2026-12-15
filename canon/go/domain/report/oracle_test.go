package report

import (
	_ "embed"
	"encoding/json"
	"strings"
	"testing"
)

//go:embed testdata/report_oracle.json
var oracleJSON []byte

// The pieces of the bundle that read text are frostline_report's own (testdata/report_oracle_gen.py): the tail of a log, the rows of
// the call record, and the tree with its secure fields.
func TestTheBundleReadsTextAsPythonDid(t *testing.T) {
	t.Parallel()
	var oracle struct {
		Tail []struct {
			Want  string `json:"want"`
			Text  []byte `json:"text"`
			Lines int    `json:"lines"`
			Max   int    `json:"max"`
		} `json:"tail"`
		Calls struct {
			In   string `json:"in"`
			Want string `json:"want"`
		} `json:"calls"`
		Trees []struct {
			In   string `json:"in"`
			Want string `json:"want"`
		} `json:"trees"`
	}
	if err := json.Unmarshal(oracleJSON, &oracle); err != nil {
		t.Fatal(err)
	}
	for _, c := range oracle.Tail {
		want := c.Want
		if len(c.Text) > c.Max {
			// a deliberate change from Python: a cut file's first line starts mid-line, and the back half of a token no longer looks
			// like one to the scrubber, so that line is dropped
			_, want, _ = strings.Cut(want, "\n")
		}
		if got := Tail(c.Text, c.Lines, c.Max); got != want {
			t.Errorf("tail(%q, %d, %d) = %q, want %q", c.Text, c.Lines, c.Max, got, want)
		}
	}
	if got := CallsForReport(oracle.Calls.In); got != oracle.Calls.Want {
		t.Errorf("calls:\n%s\nwant\n%s", got, oracle.Calls.Want)
	}
	for _, c := range oracle.Trees {
		if got := string(RedactSecureTree([]byte(c.In))); got != c.Want {
			t.Errorf("tree %s:\n%s\nwant\n%s", c.In, got, c.Want)
		}
	}
}

func TestABundleRefusedByItsAuditIsNotPacked(t *testing.T) {
	t.Parallel()
	b := New([][]byte{[]byte("hunter22")})
	b.Text("run/ok.log", []byte("fine hunter22 token=abcd1234efgh\n"))
	if _, err := b.Pack("r1", timeZero); err != nil {
		t.Fatalf("a scrubbed bundle is refused: %v", err)
	}
	b.put("run/leak.log", []byte("token=abcd1234efgh\n"))
	if _, err := b.Pack("r1", timeZero); err == nil || !strings.Contains(err.Error(), "run/leak.log") {
		t.Fatalf("an unscrubbed file was packed: %v", err)
	}
}
