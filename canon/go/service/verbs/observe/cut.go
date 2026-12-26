package observeverbs

import (
	"encoding/json"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

// UnreadTree is what a look says of a screen that was not read whole: a sentence, and the next step.
type UnreadTree struct {
	TreeNote      string   `json:"tree_note,omitempty"`
	TreeNext      string   `json:"tree_next,omitempty"`
	TreeHint      string   `json:"tree_hint,omitempty"`
	TreeOr        []string `json:"tree_or,omitempty"`
	TreeTruncated bool     `json:"tree_truncated,omitempty"`
}

// UnreadOf is that for the device of a call; a screen that was read whole (nil) says nothing.
func UnreadOf(cut *observe.TreeCut, device wire.DeviceID) UnreadTree {
	if cut == nil {
		return UnreadTree{}
	}
	note, step := cut.Words()
	said := step.Said(string(device))
	return UnreadTree{TreeNote: note, TreeNext: said.Next, TreeHint: said.Hint, TreeOr: said.Or, TreeTruncated: true}
}

// SayUnread puts the same into the reply of `look --raw`, which has names of its own for it.
func SayUnread(reply map[string]json.RawMessage, cut *observe.TreeCut, device wire.DeviceID) {
	if cut == nil {
		return
	}
	note, step := cut.Words()
	said := step.Said(string(device))
	reply["truncated_note"] = encode(note)
	if said.Next != "" {
		reply["truncated_next"] = encode(said.Next)
	}
	if said.Hint != "" {
		reply["truncated_hint"] = encode(said.Hint)
	}
	if len(said.Or) != 0 {
		reply["truncated_or"] = encode(said.Or)
	}
}

// RawRows are the lines a person reads of `look --raw`: the nodes, and what SayUnread said.
func RawRows(nodes []observe.Node, reply map[string]json.RawMessage) []string {
	var note string
	var next nextstep.Said
	for key, into := range map[string]any{"truncated_note": &note, "truncated_next": &next.Next, "truncated_hint": &next.Hint, "truncated_or": &next.Or} {
		if raw, said := reply[key]; said {
			_ = json.Unmarshal(raw, into)
		}
	}
	return observe.Rows(nodes, note, next)
}

// StaysBlank is the next step of a look that saw an empty screen.
func StaysBlank(device wire.DeviceID) nextstep.Said {
	return nextstep.Frostline("wait", "--still", "--timeout", "20").Or(nextstep.Frostline("autopsy")).
		Hint("then look again; autopsy says more when it stays blank").Said(string(device))
}
