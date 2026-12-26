package observeverbs

import (
	"encoding/json"
	"strings"
	"testing"

	"frostline/domain/observe"
)

// What `look --raw` says of a part of the screen that was not read names the phone of the call.
func TestAnUnreadPartOfTheScreenNamesThePhoneOfTheCall(t *testing.T) {
	t.Parallel()
	reply := map[string]json.RawMessage{}
	SayUnread(reply, &observe.TreeCut{Limits: true, CapNodes: 5000, CapVisited: 30000}, "d1")
	var next string
	_ = json.Unmarshal(reply["truncated_next"], &next)
	if !strings.HasPrefix(next, "frostline --device d1 ") {
		t.Errorf("%s", reply)
	}
}
