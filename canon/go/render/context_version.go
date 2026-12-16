package render

import (
	"encoding/json"
	"fmt"
	"io"
	"strings"
)

// Front names the front binary on the caller's machine: it has no kit, so its target and digest are all that identify it.
type Front struct {
	Target string `json:"target"`
	SHA256 string `json:"sha256"`
}

// ContextView is a version call through a context: the context's name (in the JSON), the name the terminal lines call the
// box (remote.DisplayName), this machine's front and what to show.
type ContextView struct {
	Context string
	Box     string
	Front   Front
	VersionView
}

// ContextVersion renders the box's answer to `version` for a caller on another machine. The JSON form holds both halves;
// the terminal form is the box's release and name, this machine's client, and the pointer to the source offer.
func ContextVersion(out io.Writer, v *ContextView, boxReply []byte) error {
	var box versionInfo
	if err := json.Unmarshal(boxReply, &box); err != nil || !box.OK {
		return fmt.Errorf("%w: the box answered version with something unreadable", errInvalidKitVersion)
	}
	if v.JSON {
		encoder := json.NewEncoder(out)
		encoder.SetEscapeHTML(false)
		return encoder.Encode(struct {
			Command string          `json:"cmd"`
			Context string          `json:"context"`
			Front   Front           `json:"front"`
			Box     json.RawMessage `json:"box"`
			OK      bool            `json:"ok"`
		}{"version", v.Context, v.Front, json.RawMessage(boxReply), true})
	}
	if v.Licence {
		return licence(out, &box)
	}
	_, err := fmt.Fprintf(out, "frostline %s (box %s, kit %s)%s\n%s: client %.7s · connected\n", release(&box), v.Box,
		pin(box.KitContent, "-"), LicencePointer, machine(v.Front), v.Front.SHA256)
	return err
}

// FrontLine is this machine's half when the box did not answer version.
func FrontLine(out io.Writer, front Front, box string) error {
	_, err := fmt.Fprintf(out, "%s: client %.7s · box %s did not answer\n", machine(front), front.SHA256, box)
	return err
}

func machine(front Front) string {
	if strings.HasPrefix(front.Target, "darwin-") {
		return "this Mac"
	}
	return "this machine"
}
