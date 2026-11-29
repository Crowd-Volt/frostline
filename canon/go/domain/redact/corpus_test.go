package redact

import (
	_ "embed"
	"encoding/base64"
	"encoding/json"
	"slices"
	"strings"
	"testing"

	"frostline/domain/redact/redacttest"
)

// testdata/review_corpus.json is REVIEW-1770's corpus (inbox/go-core/review1770-corpus/gen_corpus.py): 143 lines that hold a secret,
// with what Python's scrub_bytes and js_redact made of each. Every field is base64, so no fake token stands in the tree as one.
//
//go:embed testdata/review_corpus.json
var corpusJSON []byte

// notAShape are the corpus lines no shape catches, with why. Everything else must lose its secret.
var notAShape = map[string]string{
	"fullwidth-token":   "a key name spelled in fullwidth letters",
	"zwsp-token":        "a key name with a zero-width space in it",
	"aws-secret-bare":   "40 base64 characters with no name: a path or a hash looks the same",
	"base64-blob-alone": "a bare blob with no name: a digest looks the same (JSRedact takes it in console text)",
	"hex-64-alone":      "a bare hex string with no name: a digest looks the same (JSRedact takes it in console text)",
}

type corpusCase struct {
	Name    string   `json:"name"`
	In      string   `json:"in"`
	Py      string   `json:"py"`
	PyJS    string   `json:"py_js"`
	Marker  string   `json:"marker"`
	Secrets []string `json:"secrets"`
	IPEmail bool     `json:"ip_email"`
}

func decoded(t *testing.T, s string) []byte {
	t.Helper()
	b, err := base64.StdEncoding.DecodeString(s)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func TestReviewCorpusLosesEverySecretAShapeCanName(t *testing.T) {
	t.Parallel()
	var cases []corpusCase
	if err := json.Unmarshal(corpusJSON, &cases); err != nil || len(cases) != 143 {
		t.Fatalf("%d cases, %v", len(cases), err)
	}
	var missed []string
	pythonMissed := 0
	for _, c := range cases {
		marker, python := string(decoded(t, c.Marker)), DecodeReplace(decoded(t, c.Py))
		var secrets [][]byte
		for _, s := range c.Secrets {
			secrets = append(secrets, decoded(t, s))
		}
		got := DecodeReplace(Scrub(decoded(t, c.In), secrets, c.IPEmail))
		if strings.Contains(python, marker) {
			pythonMissed++
		}
		if strings.Contains(got, marker) {
			missed = append(missed, c.Name)
		}
		if !redacttest.Shows(got, python) {
			t.Errorf("%s shows what Python hid:\n go     %q\n python %q", c.Name, got, python)
		}
	}
	t.Logf("corpus misses: Python %d, Go %d: %s", pythonMissed, len(missed), strings.Join(missed, " "))
	for _, name := range missed {
		if notAShape[name] == "" {
			t.Errorf("%s keeps its secret", name)
		}
	}
	for name := range notAShape {
		if !slices.Contains(missed, name) {
			t.Errorf("%s is caught now: take it out of notAShape", name)
		}
	}
}

// A (?i) shape folds the Kelvin sign to k and the long s to s; the literal each shape is asked for first must not lose them. The
// corpus line is caught by chance: its value holds another literal. (Found by the lab 6 re-run, whose values hold none.)
func TestAFoldedKeyNameIsCaughtWhateverItsValueHolds(t *testing.T) {
	t.Parallel()
	for _, line := range []string{"toKen=Zq9abc123x7Kp2Lm4Nw", "paſsword=Zq9abc123x7Kp2Lm4Nw", "CooKie: sid=Zq9abc123x7Kp2Lm4Nw"} {
		if got := string(Scrub([]byte(line), nil, false)); strings.Contains(got, "Zq9abc123") {
			t.Errorf("%q keeps its value: %q", line, got)
		}
	}
}
