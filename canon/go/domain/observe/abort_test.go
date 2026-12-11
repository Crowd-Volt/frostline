package observe

import (
	_ "embed"
	"encoding/json"
	"strings"
	"testing"
)

// abortedTextsJSON is testdata/aborted-texts.json, the words Go and Python say about an aborted app (Python's test_error_texts reads it too).
//
//go:embed testdata/aborted-texts.json
var abortedTextsJSON []byte

type abortedTexts struct {
	Reasons []struct {
		Reason string          `json:"reason"`
		Says   string          `json:"says"`
		Also   string          `json:"also"`
		Record json.RawMessage `json:"record"`
	} `json:"reasons"`
	Messages []struct {
		Site, Reason, Want string
	} `json:"messages"`
}

// density-5, SEC-2608 F4: the abort's reason a step that met an aborted app says is the supervisor's record, shown as Python shows it (a
// control or format character as '?', at most 240 characters, nothing when the record names none) and said as the log's claim, quoted.
func TestAbortReasonIsBoundedShowsNoControlAndIsSaidAsTheLogsClaim(t *testing.T) {
	t.Parallel()
	var table abortedTexts
	if err := json.Unmarshal(abortedTextsJSON, &table); err != nil || len(table.Reasons) == 0 {
		t.Fatalf("aborted-texts.json: %v", err)
	}
	for _, c := range table.Reasons {
		got := AbortReason(c.Record)
		if got != c.Reason || AbortedText(got) != c.Says || AbortedAlsoText(got) != c.Also {
			t.Errorf("%s: %q, %q, %q; want %q, %q, %q", c.Record, got, AbortedText(got), AbortedAlsoText(got), c.Reason, c.Says, c.Also)
		}
	}
	// every whole reply of the table says its reason in these words (Go has no flow runner; open-url and tap check theirs whole)
	for _, m := range table.Messages {
		if said := AbortedText(m.Reason); m.Reason != "" && !strings.Contains(m.Want, said) || m.Reason == "" && strings.Contains(m.Want, "aborted") {
			t.Errorf("%s row %q does not say %q", m.Site, m.Want, said)
		}
	}
	for _, c := range []struct{ record, want string }{
		{`not json`, ""},
		{``, ""},
	} {
		if got := AbortReason([]byte(c.record)); got != c.want {
			t.Errorf("%s: %q, want %q", c.record, got, c.want)
		}
	}
}
