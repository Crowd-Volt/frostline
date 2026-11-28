package render

import (
	"encoding/json"
	"fmt"
	"io"
)

// Front names the front binary on the caller's machine: it has no kit, so its target and digest are all that identify it.
type Front struct {
	Target string `json:"target"`
	SHA256 string `json:"sha256"`
}

// ContextVersion renders the box's answer to `version` for a caller on another machine. The JSON form holds both halves;
// the human form is the box's lines (the caller has printed the front's line already).
func ContextVersion(out io.Writer, contextName string, front Front, boxReply []byte, jsonOutput bool) error {
	var box versionInfo
	if err := json.Unmarshal(boxReply, &box); err != nil || !box.OK {
		return fmt.Errorf("%w: the box answered version with something unreadable", errInvalidKitVersion)
	}
	if jsonOutput {
		encoder := json.NewEncoder(out)
		encoder.SetEscapeHTML(false)
		return encoder.Encode(struct {
			Command string          `json:"cmd"`
			Context string          `json:"context"`
			Front   Front           `json:"front"`
			Box     json.RawMessage `json:"box"`
			OK      bool            `json:"ok"`
		}{"version", contextName, front, json.RawMessage(boxReply), true})
	}
	if _, err := io.WriteString(out, "box: "); err != nil {
		return fmt.Errorf("write the box's version: %w", err)
	}
	return humanVersion(out, &box)
}
