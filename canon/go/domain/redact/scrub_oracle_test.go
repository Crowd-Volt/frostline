package redact

import (
	"bytes"
	_ "embed"
	"encoding/base64"
	"encoding/json"
	"slices"
	"strings"
	"testing"

	"frostline/domain/redact/redacttest"
)

// testdata/scrub_oracle.json is Python's frostline_report.scrub_bytes and js_redact and frostline_runs.collapse_pem over generated
// lines (testdata/scrub_oracle_gen.py, run from canon/stack/tools with OUT set).
//
//go:embed testdata/scrub_oracle.json
var oracleJSON []byte

type oracle struct {
	Scrub []struct {
		In      string   `json:"in"`
		Want    string   `json:"want"`
		Secrets []string `json:"secrets"`
		IPEmail bool     `json:"ip_email"`
	} `json:"scrub"`
	JS []struct {
		In   string `json:"in"`
		Want string `json:"want"`
	} `json:"js"`
	PEM []struct {
		Lines []string `json:"lines"`
		Want  []string `json:"want"`
		Loose bool     `json:"loose"`
	} `json:"pem"`
}

func load(t *testing.T) *oracle {
	t.Helper()
	var o oracle
	if err := json.Unmarshal(oracleJSON, &o); err != nil {
		t.Fatal(err)
	}
	return &o
}

// A line must leave the scrubber as Python's does, or with more of it hidden and nothing of it shown that Python hid. How many
// lines differ is pinned, so a new difference is looked at.
func TestScrubHidesAtLeastWhatPythonHides(t *testing.T) {
	o := load(t)
	if len(o.Scrub) < 1000 {
		t.Fatalf("only %d recorded lines", len(o.Scrub))
	}
	more := 0
	for i, c := range o.Scrub {
		in, _ := base64.StdEncoding.DecodeString(c.In)
		in = withInternalName(in)
		want, _ := base64.StdEncoding.DecodeString(c.Want)
		secrets := make([][]byte, len(c.Secrets))
		for j, s := range c.Secrets {
			secrets[j] = []byte(s)
		}
		got := Scrub(in, secrets, c.IPEmail)
		if !bytes.Equal(got, want) {
			more++
			if !redacttest.Shows(DecodeReplace(got), DecodeReplace(want)) {
				t.Errorf("case %d (secrets %q, ip/email %v):\n in   %q\n got  %q\n want %q", i, c.Secrets, c.IPEmail, in, got, want)
			} else if testing.Verbose() && more <= 12 {
				t.Logf("case %d hides more:\n got  %q\n want %q", i, got, want)
			}
		}
	}
	if more != scrubbedMore {
		t.Errorf("%d of %d lines hide more than Python's, expected %d", more, len(o.Scrub), scrubbedMore)
	}
}

const scrubbedMore = 70

// withInternalName puts the launcher's folder name where a recorded line spells {internal}, and a variant with capitals where it
// spells {Internal}: the scrubber matches it in any case.
func withInternalName(line []byte) []byte {
	line = bytes.ReplaceAll(line, []byte("{internal}"), []byte(internalName))
	return bytes.ReplaceAll(line, []byte("{Internal}"), []byte(capitalized(internalName)))
}

// capitalized is name with the first letter of each dash-separated word in capitals.
func capitalized(name string) string {
	words := strings.Split(name, "-")
	for i, w := range words {
		if w != "" {
			words[i] = strings.ToUpper(w[:1]) + w[1:]
		}
	}
	return strings.Join(words, "-")
}

func TestJSRedactEqualsPython(t *testing.T) {
	for i, c := range load(t).JS {
		if got := JSRedact(c.In); got != c.Want {
			t.Errorf("case %d:\n in   %q\n got  %q\n want %q", i, c.In, got, c.Want)
		}
	}
}

// A block collapses as Python's does, or hides more: every line Go keeps is one Python keeps, in the same order.
func TestCollapsePEMHidesAtLeastWhatPythonHides(t *testing.T) {
	more := 0
	for i, c := range load(t).PEM {
		got := CollapsePEM(c.Lines, c.Loose)
		if slices.Equal(got, c.Want) {
			continue
		}
		more++
		at := 0
		for _, line := range got {
			if line == Redacted {
				continue
			}
			j := slices.Index(c.Want[at:], line)
			if j < 0 {
				t.Errorf("case %d (loose %v) keeps %q, which Python hid:\n in   %q\n got  %q\n want %q", i, c.Loose, line, c.Lines, got, c.Want)
				break
			}
			at += j + 1
		}
	}
	if more != collapsedMore {
		t.Errorf("%d blocks hide more than Python's, expected %d", more, collapsedMore)
	}
}

const collapsedMore = 69
