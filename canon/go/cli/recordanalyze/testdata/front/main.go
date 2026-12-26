// Command front is `frostline record analyze` alone, for the Python tests of its callers (record --element, the parity board): the
// same route the front runs, built in seconds. It is never shipped.
package main

import (
	"encoding/json"
	"fmt"
	"os"

	"frostline/cli/recordanalyze"
	"frostline/domain/nextstep"
	"frostline/render"
)

func main() {
	args, asJSON := []string{}, false
	for _, word := range os.Args[1:] {
		if word == "--json" {
			asJSON = true
			continue
		}
		args = append(args, word)
	}
	refuse := func(kind render.ClientErrorKind, message string, next nextstep.Step, code int) int {
		if asJSON {
			said := next.Said("")
			line, _ := json.Marshal(map[string]any{"ok": false, "error": kind, "message": message, "next": said.Next, "hint": said.Hint})
			fmt.Println(string(line))
		}
		fmt.Fprintln(os.Stderr, message)
		return code
	}
	code, handled := recordanalyze.Route(args, os.Stdout, asJSON, refuse, func(err error) int { fmt.Fprintln(os.Stderr, err); return 1 })
	if !handled {
		fmt.Fprintln(os.Stderr, "only record analyze")
		code = 2
	}
	os.Exit(code)
}
