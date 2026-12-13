package waitcond

import (
	_ "embed"
	"encoding/json"
	"testing"
)

//go:embed testdata/spellings.json
var spellingsJSON []byte

// spelling is one row of testdata/spellings.json: the words a `wait --for` puts in cond, and what the core waits for
// (["usage"] when it refuses them). The code mode broker's tests use the same rows: no spelling the core runs as a ruled
// condition is admitted there.
type spelling struct {
	Words []string `json:"words"`
	Core  []string `json:"core"`
}

func TestParseGivesEverySpellingsCoreVerdict(t *testing.T) {
	t.Parallel()
	var rows []spelling
	if err := json.Unmarshal(spellingsJSON, &rows); err != nil {
		t.Fatal(err)
	}
	if len(rows) < 150 {
		t.Fatalf("%d rows: the table is cut short", len(rows))
	}
	for _, r := range rows {
		cond, arg, _, refusal := Parse(r.Words)
		got := []string{cond, arg}
		if refusal != "" {
			got = []string{"usage"}
		}
		if len(got) != len(r.Core) || got[0] != r.Core[0] || (len(got) == 2 && got[1] != r.Core[1]) {
			t.Errorf("%q: Parse gives %q, the core %q", r.Words, got, r.Core)
		}
	}
}
