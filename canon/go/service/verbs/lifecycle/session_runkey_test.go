package lifecycleverbs

import (
	"errors"
	"testing"
)

// REVIEW-1746b: encoding/json matches struct keys case-insensitively, so a record holding both "run" and "RUN"
// could pass the owner check under one spelling and name another account's run under the other.
func TestRunOfReadsOnlyTheExactRunKey(t *testing.T) {
	for _, tc := range []struct {
		err  error
		doc  string
		want string
	}{
		{nil, `{"run": "/state/runs/abc"}`, "abc"},
		{nil, `{"state": "ready"}`, ""},
		{nil, `{"run": ""}`, ""},
		{nil, `not json`, ""},
		{errSessionRunKey, `{"run": "/state/runs/theirs", "RUN": "/state/runs/mine"}`, ""},
		{errSessionRunKey, `{"Run": "/state/runs/theirs"}`, ""},
	} {
		got, err := runOf([]byte(tc.doc))
		if got != tc.want || !errors.Is(err, tc.err) {
			t.Errorf("runOf(%s) = %q, %v; want %q, %v", tc.doc, got, err, tc.want, tc.err)
		}
	}
}
