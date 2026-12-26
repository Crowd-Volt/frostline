package mcp

import (
	"slices"
	"testing"

	"frostline/codemode"
)

// A wrong argument is named, with the right one: an agent whose client does not print the schema can put it right in one call.
func TestAWrongArgumentIsNamedWithTheRightOne(t *testing.T) {
	execute := []string{"script", "file", "lang", "device", "timeout", "wait", "out_tokens"}
	for _, c := range []struct{ tool, key, want string }{
		{"execute", "code", `"code" is not an argument of execute: the text of the script goes into script`},
		{"execute", "scrpt", `"scrpt" is not an argument of execute: the text of the script goes into script`},
		{"execute", "path", `"path" is not an argument of execute: did you mean file?`},
		{"execute", "timeuot", `"timeuot" is not an argument of execute: did you mean timeout?`},
		{"execute", "retries", `"retries" is not an argument of execute: it takes script, file, lang, device, timeout, wait, out_tokens`},
	} {
		if got := wrongArgument(c.tool, c.key, execute); got != c.want {
			t.Errorf("%s: %s", c.key, got)
		}
	}
	surface, err := codemode.Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	for tool, words := range otherWords {
		allowed, _ := surface.MCPToolArguments(tool)
		for word, right := range words {
			if slices.Contains(allowed, word) || !slices.Contains(allowed, right) {
				t.Errorf("%s: %s stands for %s, and the tool takes %v", tool, word, right, allowed)
			}
		}
	}
}
