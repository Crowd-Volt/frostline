package redacttest

import (
	"encoding/json"
	"testing"
)

// AtLeast is what the redaction oracles judge with: a key or an item one side has and the other has not is never "at least".
func TestAtLeastComparesTheWholeValue(t *testing.T) {
	t.Parallel()
	for _, c := range []struct {
		got, want string
		ok        bool
	}{
		{`{"a":"<redacted>"}`, `{"a":"a secret"}`, true},
		{`{"a":"x","b":"a secret"}`, `{"a":"x"}`, false}, // a key more is a value nobody compared
		{`{"a":"x"}`, `{"a":"x","b":"y"}`, false},
		{`{"b":"x"}`, `{"a":"x"}`, false},
		{`"a secret"`, `{}`, false},
		{`["x","a secret"]`, `["x"]`, false},
		{`["x"]`, `["x"]`, true},
		{`"x"`, `[]`, false},
		{`1`, `1`, true},
		{`1`, `2`, false},
	} {
		if AtLeast(json.RawMessage(c.got), json.RawMessage(c.want)) != c.ok {
			t.Errorf("AtLeast(%s, %s) = %v", c.got, c.want, !c.ok)
		}
	}
}
