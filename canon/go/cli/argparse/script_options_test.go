package argparse

import (
	"encoding/json"
	"errors"
	"os"
	"regexp"
	"slices"
	"strings"
	"testing"

	"frostline/schema"
)

// scriptOnly are the options of a script's call that its command does not have, each with what a shell writes in its place. The agent
// skill says that an option fooBar is --foo-bar: where that is not so, the refusal must say these words, so that an agent that follows
// the rule is put right in one call. "" is an option that means nothing in a shell.
var scriptOnly = map[string]string{
	"up appArgs":             "--app-arg",
	"up park":                "",
	"tap target":             "",
	"gesture center":         "positional",
	"gesture degrees":        "positional",
	"gesture durationMs":     "--ms",
	"gesture fromPoint":      "positional",
	"gesture plan":           "--plan-json",
	"gesture planFile":       "--plan-json",
	"gesture scale":          "positional",
	"gesture to":             "positional",
	"logs sinceLast":         "--cursor",
	"net probe timeout":      "--deadline",
	"net fake json":          "", // --json is the form of every command's answer; the JSON behind it is refused as an address, with --body named (domain/netcalls)
	"net fake headers":       "--header",
	"state push destination": "positional",
	"test xctest project":    "positional",
	"test xctest timeout":    "--deadline",
	"artifacts read range":   "--offset",
	"app remove name":        "positional",
	"record analyze":         "record analyze",
	"record during":          "",
	"record expectedEnd":     "",
	"record frames":          "",
	"record keep":            "",
	"record target":          "--element",
	"type check":             "",
	"type verify":            "",
}

var upper = regexp.MustCompile(`([a-z])([A-Z0-9])`)

// Every option of every script call is an option of its command by the skill's own rule (fooBar is --foo-bar, expect: {visible} is
// --expect-visible), or the refusal of the command says what to write.
func TestEveryScriptOptionIsAnOptionOfItsCommand(t *testing.T) {
	raw, err := os.ReadFile("../../../stack/tools/verbs.json")
	if err != nil {
		t.Fatal(err)
	}
	var book struct {
		Operations map[string]struct {
			Agent *struct {
				Options map[string]json.RawMessage `json:"options"`
				Path    string                     `json:"path"`
				Args    json.RawMessage            `json:"args"`
			} `json:"agent"`
			Parser string `json:"parser"`
		} `json:"operations"`
	}
	if err = json.Unmarshal(raw, &book); err != nil {
		t.Fatal(err)
	}
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	seen := map[string]bool{}
	for verb, op := range book.Operations {
		spec := catalog.Parser(verb)
		if op.Agent == nil || spec == nil {
			continue
		}
		var forms []map[string]json.RawMessage
		if json.Unmarshal(op.Agent.Args, &forms) != nil {
			var one map[string]json.RawMessage
			_ = json.Unmarshal(op.Agent.Args, &one)
			forms = []map[string]json.RawMessage{one}
		}
		var flags, positional []string
		for _, a := range spec.Arguments {
			if len(a.Flags) == 0 {
				positional = append(positional, a.Name)
			}
			flags = append(flags, a.Flags...)
		}
		for _, form := range forms {
			for option := range form {
				option = strings.TrimSuffix(option, "?")
				flag := "--" + strings.ToLower(upper.ReplaceAllString(option, "$1-$2"))
				name := strings.ReplaceAll(strings.TrimPrefix(flag, "--"), "-", "_")
				if slices.Contains(flags, flag) || slices.Contains(positional, name) || slices.Contains(positional, option) || option == "expect" && slices.Contains(flags, "--expect-visible") {
					continue
				}
				key := verb + " " + option
				words, known := scriptOnly[key]
				seen[key] = true
				if !known {
					t.Errorf("%s: a script's option %s is no %s of the command: give the command that option, or name what a shell writes in scriptOnly", verb, option, flag)
					continue
				}
				_, err := Parse(&catalog, append(strings.Fields(verb), flag, "x"), Options{})
				var refused *UsageError
				if !errors.As(err, &refused) {
					if words != "" {
						t.Errorf("%s %s: %v", verb, flag, err)
					}
				} else if said := refused.Next.Said(""); !strings.Contains(refused.Message+" "+said.Next+" "+said.Hint, words) {
					t.Errorf("%s %s is answered with %q, next %+v: neither says %s", verb, flag, refused.Message, said, words)
				}
			}
		}
	}
	for key := range scriptOnly {
		if !seen[key] {
			t.Errorf("%s: the command has it now, take it out of scriptOnly", key)
		}
	}
}
