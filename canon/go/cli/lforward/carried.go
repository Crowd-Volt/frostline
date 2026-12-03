package lforward

import (
	"bytes"
	"encoding/json"
	"fmt"
)

// WithCarried adds what this machine's daemons carry to the box's reply of `net status`: as "carried" in a JSON object, as lines
// after the text otherwise. A reply that is not a JSON object (or no reply) goes out as it came.
func WithCarried(box []byte, rows []Row, jsonMode bool) []byte {
	trimmed := bytes.TrimRight(box, " \r\n")
	if jsonMode && len(trimmed) > 0 && trimmed[len(trimmed)-1] == '}' {
		if rows == nil {
			rows = []Row{}
		}
		encoded, err := json.Marshal(rows)
		if err != nil {
			return box
		}
		return append(append(append(trimmed[:len(trimmed)-1:len(trimmed)-1], []byte(`,"carried":`)...), encoded...), []byte("}\n")...)
	}
	var out bytes.Buffer
	out.Write(box)
	for i := range rows {
		r := &rows[i]
		fmt.Fprintf(&out, "carried here: %s %s %s -> %s, open %d, connections %d, reconnects %d", Clean(r.ID), Clean(r.Health), Clean(r.Reach), Clean(r.To), r.Open, r.Connections, r.Reconnects)
		if r.LastError != "" {
			fmt.Fprintf(&out, "   %s", Clean(r.LastError))
		}
		out.WriteByte('\n')
	}
	return out.Bytes()
}
