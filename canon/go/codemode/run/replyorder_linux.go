//go:build linux

package run

import (
	"bytes"
	"encoding/json"
	"maps"
	"slices"

	"frostline/codemode/runjson"
)

// What a script prints of a reply is cut at the run's output budget, so a reply does not go to it by letter: an autopsy began with a
// hundred lines that a healthy device writes too (anomalies) and was cut before its verdict.
var (
	replyFirst = []string{"ok", "error", "message", "next", "verdict", "summary", "kind", "severity"}                   //nolint:gochecknoglobals // a constant list
	replyLast  = []string{"trace", "artifacts", "artifact_errors", "anomalies", "threads", "call_ms", "run_elapsed_ms"} //nolint:gochecknoglobals // a constant list
)

// replyLevels is how deep the order goes; what lies deeper is by letter.
const replyLevels = 2

// orderedReply is a reply as JSON in that order, the other fields between them by letter.
func orderedReply(reply jsonValue, levels int) json.RawMessage {
	object, isObject := reply.(map[string]any)
	if !isObject || levels == 0 {
		return runjson.Encode(reply)
	}
	keys := slices.DeleteFunc(slices.Sorted(maps.Keys(object)), func(key string) bool {
		return slices.Contains(replyFirst, key) || slices.Contains(replyLast, key)
	})
	present := func(names []string) []string {
		return slices.DeleteFunc(slices.Clone(names), func(key string) bool { _, has := object[key]; return !has })
	}
	keys = slices.Concat(present(replyFirst), keys, present(replyLast))
	var out bytes.Buffer
	out.WriteByte('{')
	for i, key := range keys {
		if i > 0 {
			out.WriteByte(',')
		}
		out.Write(runjson.Encode(key))
		out.WriteByte(':')
		out.Write(orderedReply(object[key], levels-1))
	}
	out.WriteByte('}')
	return out.Bytes()
}
