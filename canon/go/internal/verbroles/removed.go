package verbroles

import (
	"encoding/json"
	"maps"
	"slices"
	"strconv"
	"strings"
)

// RemovedKeys is, for removed_verbs.json, the Go declaration of its verb keys (sorted, one per line): the front reads them, not
// the table, to see whether a command can be an old name at all. ok is false for another file; a table that does not decode
// gives no keys, so the front's check of it fails closed to "maybe old" and parses it.
func RemovedKeys(file string, source []byte) (string, bool) {
	if file != "removed_verbs.json" {
		return "", false
	}
	var table struct {
		Verbs map[string]json.RawMessage `json:"verbs"`
	}
	if json.Unmarshal(source, &table) != nil {
		return "\nconst removedVerbKeys = \"\"\n", true
	}
	return "\nconst removedVerbKeys = " + strconv.Quote(strings.Join(slices.Sorted(maps.Keys(table.Verbs)), "\n")+"\n") + "\n", true
}
