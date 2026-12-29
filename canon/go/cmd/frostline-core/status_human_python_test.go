package main

import (
	"bytes"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"unicode/utf8"

	"frostline/domain/status"
)

type humanCase struct {
	Sentence *string `json:"sentence,omitempty"`
}

// humanOracle renders the cases with the real frostline_human.
func humanOracle(t *testing.T, cases []humanCase) [][]string {
	t.Helper()
	in, err := json.Marshal(cases)
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), "python3", "-I", filepath.Join("testdata", "status_human_oracle.py"), //nolint:gosec // the kit's own oracle
		filepath.Join("..", "..", "..", "stack", "tools"))
	cmd.Stdin = bytes.NewReader(in)
	cmd.Env = append(os.Environ(), "TMPDIR="+t.TempDir())
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	raw, err := cmd.Output()
	if err != nil {
		t.Fatalf("oracle: %v\n%s", err, stderr.String())
	}
	var py [][]string
	if jerr := json.Unmarshal(raw, &py); jerr != nil || len(py) != len(cases) {
		t.Fatalf("oracle output: %v", jerr)
	}
	return py
}

// The refusal's sentence is frostline_human._sentence: first letter up, a full stop unless it ends in . ? ! or ), the
// message stripped of Python's whitespace (REVIEW-1596 S3: never compared before).
func TestSentenceMatchesThePythonOne(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	inputs := []string{"device x is private to its owner", "ends with a bracket (x)", "a question?", "loud!", "done.",
		"", "\x1c\x1dlead and trail\x1e\x1f", "  spaced  ", "Already capital", "élan vital", "\u00a0nbsp", "x", "9 lives",
		"\u3000wide space", "ends with a colon:", "ßtraße", "ﬁx", "ǆemal", "iOS 27.2 is not set up", "iPhone"}
	cases := make([]humanCase, len(inputs))
	for i := range inputs {
		cases[i] = humanCase{Sentence: &inputs[i]}
	}
	py := humanOracle(t, cases)
	for i, in := range inputs {
		if got := status.Sentence(in); len(py[i]) != 1 || got != py[i][0] {
			t.Errorf("%q: go %q, py %q", in, got, py[i])
		}
	}
}

// The first letter a refusal's sentence starts with is upper-cased as Python's str.upper does it, for every character
// that has an upper case (the generated table holds the ones that become longer).
func TestUpperTableIsPythons(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	cmd := exec.CommandContext(t.Context(), "python3", "-I", "-c",
		"import sys,json;print(json.dumps([chr(c) for c in range(sys.maxunicode+1) if 0xd800>c or c>0xdfff if chr(c).upper()!=chr(c)]))")
	raw, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	var chars []string
	if err := json.Unmarshal(raw, &chars); err != nil || len(chars) < 1000 {
		t.Fatalf("%v %d", err, len(chars))
	}
	cases := make([]humanCase, len(chars))
	for i := range chars {
		s := chars[i] + "x"
		cases[i] = humanCase{Sentence: &s}
	}
	py := humanOracle(t, cases)
	bad := 0
	for i := range chars {
		if got := status.Sentence(*cases[i].Sentence); len(py[i]) != 1 || got != py[i][0] {
			bad++
			if bad < 10 {
				r, _ := utf8.DecodeRuneInString(chars[i])
				t.Errorf("%U: go %q, py %q", r, got, py[i])
			}
		}
	}
	if bad > 0 {
		t.Errorf("%d of %d characters differ", bad, len(chars))
	}
}
