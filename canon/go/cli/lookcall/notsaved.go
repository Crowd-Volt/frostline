package lookcall

import (
	"encoding/json"
	"fmt"
	"io"
	"strings"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
)

// Elsewhere is the way on where the picture cannot go to the path that was given. here says that the folder of the caller takes one: where it does
// not, a command that saves it there would fail as this one did.
func Elsewhere(here bool) nextstep.Step {
	const hint = "--out takes any path that you can write; - is stdout"
	if !here {
		return nextstep.Words(hint)
	}
	return observe.SeeScreen().Hint(hint)
}

// NotSaved says that `look --out` saved no picture: in words on stderr, or for a JSON caller as the object on stdout.
func NotSaved(stdout, stderr io.Writer, asJSON bool, kind, message string, next nextstep.Said, code int) {
	if !asJSON {
		_, _ = fmt.Fprintf(stderr, "x No look: %s\n%s\n", message, strings.Join(next.Lines(), "\n"))
		return
	}
	step := ""
	if next.Next != "" {
		step += `"next": ` + jsonText(next.Next) + ", "
	}
	if next.Hint != "" {
		step += `"hint": ` + jsonText(next.Hint) + ", "
	}
	if len(next.Or) != 0 {
		step += `"or": ` + jsonText(next.Or) + ", "
	}
	_, _ = fmt.Fprintf(stdout, `{"ok": false, "cmd": "look", "path": null, "error": %s, "message": %s, %s"exit": %d}`+"\n",
		jsonText(kind), jsonText(message), step, code)
}

func jsonText[T string | []string](v T) string {
	raw, _ := json.Marshal(v) //nolint:errchkjson // text
	return string(raw)
}
