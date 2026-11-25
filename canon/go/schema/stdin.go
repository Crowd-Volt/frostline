package schema

import (
	"bytes"
	"encoding/json"
)

// StdinWhen permits stdin when any listed argument equals its configured value.
// It is evaluated on the typed argument object after argument validation.
type StdinWhen map[string]json.RawMessage

// Matches reports whether one argument grants stdin.
func (conditions StdinWhen) Matches(raw json.RawMessage) bool {
	if len(conditions) == 0 {
		return false
	}
	var args RawArgs
	if err := json.Unmarshal(raw, &args); err != nil {
		return false
	}
	for name, value := range conditions {
		if bytes.Equal(args[name], value) {
			return true
		}
	}
	return false
}
